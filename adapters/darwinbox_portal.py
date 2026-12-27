import logging
import re
from typing import Any, Dict, List, Optional, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class DarwinboxPortalAdapter(BaseJobAdapter):
    """
    Adapter for Darwinbox Careers Portal (dbx.darwinbox.in).
    Target URL: https://dbx.darwinbox.in/ms/candidatev2/main/careers/allJobs

    Filter Criteria:
      - Department = "Engineering"
      - Country = "India"

    Network & Platform Architecture:
      - Platform: Darwinbox Candidate V2 ATS (behind Cloudflare bot protection)
      - Step 1 (Session warmup): GET `/ms/candidatev2/main/careers/allJobs` to acquire
        the `__cf_bm` session cookie.
      - Step 2 (Dynamic filter resolution): POST `/ms/candidateapi/job/newfilters?companyId=main`
        returns `message.department`, where the entry with `name == "Engineering"` holds
        its active child department IDs (`child`).
      - Step 3 (Filtered job fetch): POST `/ms/candidateapi/job/alljobs?companyId=main`
        with payload `{"department": child_ids, "country": ["India"], "page": page, "limit": 100}`
        returns matching jobs server-side.
      - Fallback: If `newfilters` fails, fetches all India jobs and filters client-side on
        `department_name_only` / `department_name`.
    """

    BASE_URL = "https://dbx.darwinbox.in"
    ALL_JOBS_PAGE_URL = f"{BASE_URL}/ms/candidatev2/main/careers/allJobs"
    FILTERS_API_URL = f"{BASE_URL}/ms/candidateapi/job/newfilters?companyId=main"
    ALL_JOBS_API_URL = f"{BASE_URL}/ms/candidateapi/job/alljobs?companyId=main"

    TARGET_DEPARTMENT = "Engineering"
    TARGET_COUNTRY = "India"
    PAGE_LIMIT = 100
    MAX_PAGES = 10

    @property
    def portal_id(self) -> str:
        return "darwinbox_careers"

    @property
    def portal_name(self) -> str:
        return "Darwinbox Careers Portal"

    def _clean_location(self, job: Dict[str, Any]) -> str:
        raw_loc = ""
        loc_list = job.get("officelocation_show_arr_list")
        if isinstance(loc_list, list) and loc_list:
            raw_loc = str(loc_list[0] or "")
        if not raw_loc:
            raw_loc = str(job.get("locations") or job.get("country") or self.TARGET_COUNTRY)
        cleaned = re.sub(r"[\r\n]+", " ", raw_loc)
        cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned or self.TARGET_COUNTRY

    def _parse_jobs(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for j in jobs:
            if not isinstance(j, dict):
                continue

            job_id = str(j.get("id") or j.get("_id") or "").strip()
            title = str(j.get("title") or j.get("designation_name") or "").strip()

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            location = self._clean_location(j)
            link = f"{self.BASE_URL}/ms/candidatev2/main/careers/jobDetails/{job_id}"

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )
        return listings

    def _matches_target(self, job: Dict[str, Any]) -> bool:
        dept = str(job.get("department_name_only") or job.get("department_name") or "").strip()
        country = str(job.get("country") or "").strip()
        return (
            dept.lower() == self.TARGET_DEPARTMENT.lower()
            and (not country or self.TARGET_COUNTRY.lower() in country.lower())
        )

    async def _resolve_department_ids(
        self, session: AsyncSession, headers: Dict[str, str]
    ) -> Optional[List[str]]:
        try:
            resp = await session.post(self.FILTERS_API_URL, json={}, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning(f"Darwinbox newfilters API returned HTTP {resp.status_code}")
                return None

            data = resp.json()
            if data.get("status") != "success":
                logger.warning(f"Darwinbox newfilters returned status={data.get('status')}")
                return None

            departments = (data.get("message") or {}).get("department")
            if not isinstance(departments, list):
                logger.warning("Darwinbox newfilters response missing message.department list")
                return None

            child_ids: List[str] = []
            for entry in departments:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if name.lower() == self.TARGET_DEPARTMENT.lower():
                    children = entry.get("child") or []
                    child_ids.extend(str(c).strip() for c in children if str(c).strip())

            return list(dict.fromkeys(child_ids))
        except Exception as e:
            logger.warning(f"Failed to resolve Darwinbox department IDs via newfilters: {e}")
            return None

    async def _fetch_paginated_jobs(
        self,
        session: AsyncSession,
        headers: Dict[str, str],
        department_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        all_jobs: List[Dict[str, Any]] = []
        for page in range(1, self.MAX_PAGES + 1):
            payload: Dict[str, Any] = {
                "page": page,
                "limit": self.PAGE_LIMIT,
                "country": [self.TARGET_COUNTRY],
            }
            if department_ids is not None:
                payload["department"] = department_ids

            resp = await session.post(self.ALL_JOBS_API_URL, json=payload, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning(f"Darwinbox alljobs API returned HTTP {resp.status_code} on page {page}")
                break

            data = resp.json()
            batch = data.get("data") or []
            if not isinstance(batch, list) or not batch:
                break

            all_jobs.extend(batch)
            total = data.get("job_counts")
            if isinstance(total, int) and len(all_jobs) >= total:
                break
            if len(batch) < self.PAGE_LIMIT:
                break

        return all_jobs

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.BASE_URL,
            "Referer": self.ALL_JOBS_PAGE_URL,
            "Content-Type": "application/json",
        }
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                warmup = await session.get(self.ALL_JOBS_PAGE_URL, timeout=20)
                if warmup.status_code != 200:
                    logger.warning(f"Darwinbox warmup GET returned HTTP {warmup.status_code}")

                child_ids = await self._resolve_department_ids(session, headers)

                if child_ids is not None:
                    if not child_ids:
                        logger.info(
                            f"Darwinbox Department '{self.TARGET_DEPARTMENT}' currently has 0 active openings."
                        )
                        return []
                    logger.info(
                        f"Resolved Darwinbox Department '{self.TARGET_DEPARTMENT}' to IDs: {child_ids}"
                    )
                    raw_jobs = await self._fetch_paginated_jobs(session, headers, department_ids=child_ids)
                else:
                    logger.info(
                        f"Falling back to client-side filtering for '{self.TARGET_DEPARTMENT}' in '{self.TARGET_COUNTRY}'."
                    )
                    all_jobs = await self._fetch_paginated_jobs(session, headers, department_ids=None)
                    raw_jobs = [j for j in all_jobs if self._matches_target(j)]

                listings = self._parse_jobs(raw_jobs, seen_ids)
                logger.info(
                    f"Finished Darwinbox Careers API scrape. Found {len(listings)} listings for '{self.TARGET_DEPARTMENT}' in '{self.TARGET_COUNTRY}'."
                )
                return listings
        except Exception as e:
            logger.error(f"Error scraping Darwinbox Careers portal: {e}", exc_info=True)
            return []
