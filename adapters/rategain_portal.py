import logging
import re
from typing import Any, Dict, List, Optional, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class RateGainPortalAdapter(BaseJobAdapter):
    """
    Adapter for RateGain Careers Portal (hosted on Darwinbox).
    Target URL: https://rategain.darwinbox.com/ms/candidatev2/main/careers/allJobs

    Filter Criteria:
      - Sub-department = "Technology"

    Network & Platform Architecture:
      - Platform: Darwinbox Candidate V2 ATS (behind Cloudflare bot protection)
      - Step 1 (Session warmup): GET `/ms/candidatev2/main/careers/allJobs` to acquire
        the `__cf_bm` session cookie.
      - Step 2 (Dynamic filter resolution): POST `/ms/candidateapi/job/newfilters?companyId=main`
        returns `message.department`, where each entry represents a Sub-department (l1)
        containing its active child department IDs (`child`).
        For example: `name: "Technology"` -> `child: ["a689fd8ef7b05e", "a689fd8ee7ed06"]`.
      - Step 3 (Filtered job fetch): POST `/ms/candidateapi/job/alljobs?companyId=main`
        with payload `{"department": child_ids, "page": page, "limit": 100}` returns
        only jobs matching Sub-department = "Technology" server-side.
      - Fallback: If the `newfilters` call fails (non-200 or unexpected schema), fetches
        all jobs from `/ms/candidateapi/job/alljobs?companyId=main` and filters client-side
        on `department_name_only` / `department_name`.
      - Note: Headless Chromium is blocked by Cloudflare on this host, while `curl_cffi`
        with `impersonate="chrome"` works reliably.
    """

    BASE_URL = "https://rategain.darwinbox.com"
    ALL_JOBS_PAGE_URL = f"{BASE_URL}/ms/candidatev2/main/careers/allJobs"
    FILTERS_API_URL = f"{BASE_URL}/ms/candidateapi/job/newfilters?companyId=main"
    ALL_JOBS_API_URL = f"{BASE_URL}/ms/candidateapi/job/alljobs?companyId=main"

    TARGET_SUB_DEPARTMENT = "Technology"
    PAGE_LIMIT = 100
    MAX_PAGES = 10

    @property
    def portal_id(self) -> str:
        return "rategain_careers"

    @property
    def portal_name(self) -> str:
        return "RateGain Careers Portal"

    def _clean_location(self, job: Dict[str, Any]) -> str:
        raw_loc = ""
        loc_list = job.get("officelocation_show_arr_list")
        if isinstance(loc_list, list) and loc_list:
            raw_loc = str(loc_list[0] or "")
        if not raw_loc:
            raw_loc = str(job.get("locations") or job.get("country") or "India")
        cleaned = re.sub(r"[\r\n]+", " ", raw_loc)
        cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned or "India"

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

    def _matches_target_sub_department(self, job: Dict[str, Any]) -> bool:
        dept = str(job.get("department_name_only") or job.get("department_name") or "").strip()
        return dept.lower() == self.TARGET_SUB_DEPARTMENT.lower()

    async def _resolve_sub_department_ids(
        self, session: AsyncSession, headers: Dict[str, str]
    ) -> Optional[List[str]]:
        """
        Resolves the active child IDs for TARGET_SUB_DEPARTMENT from `job/newfilters`.
        Returns:
          - List[str]: child IDs if found (may be empty if the filter exists with no children).
          - []: if `newfilters` succeeded and TARGET_SUB_DEPARTMENT currently has 0 open jobs.
          - None: if `newfilters` failed or returned an unexpected shape (triggers fallback).
        """
        try:
            resp = await session.post(self.FILTERS_API_URL, json={}, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning(f"RateGain newfilters API returned status {resp.status_code}")
                return None

            data = resp.json()
            if data.get("status") != "success":
                logger.warning(f"RateGain newfilters API returned unexpected status: {data.get('status')}")
                return None

            departments = (data.get("message") or {}).get("department")
            if not isinstance(departments, list):
                logger.warning("RateGain newfilters API response missing message.department list")
                return None

            child_ids: List[str] = []
            for entry in departments:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if name.lower() == self.TARGET_SUB_DEPARTMENT.lower():
                    children = entry.get("child") or []
                    child_ids.extend(str(c).strip() for c in children if str(c).strip())

            return list(dict.fromkeys(child_ids))
        except Exception as e:
            logger.warning(f"Failed to resolve RateGain sub-department IDs via newfilters: {e}")
            return None

    async def _fetch_paginated_jobs(
        self,
        session: AsyncSession,
        headers: Dict[str, str],
        department_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        all_jobs: List[Dict[str, Any]] = []
        for page in range(1, self.MAX_PAGES + 1):
            payload: Dict[str, Any] = {"page": page, "limit": self.PAGE_LIMIT}
            if department_ids is not None:
                payload["department"] = department_ids

            resp = await session.post(self.ALL_JOBS_API_URL, json=payload, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning(f"RateGain alljobs API returned status {resp.status_code} on page {page}")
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
                # Warm up session cookies (Cloudflare __cf_bm) before API POSTs
                warmup = await session.get(self.ALL_JOBS_PAGE_URL, timeout=20)
                if warmup.status_code != 200:
                    logger.warning(f"RateGain warmup GET returned status {warmup.status_code}")

                child_ids = await self._resolve_sub_department_ids(session, headers)

                if child_ids is not None:
                    if not child_ids:
                        logger.info(
                            f"RateGain Sub-department '{self.TARGET_SUB_DEPARTMENT}' currently has 0 active openings."
                        )
                        return []
                    logger.info(
                        f"Resolved RateGain Sub-department '{self.TARGET_SUB_DEPARTMENT}' to department IDs: {child_ids}"
                    )
                    raw_jobs = await self._fetch_paginated_jobs(session, headers, department_ids=child_ids)
                else:
                    logger.info(
                        f"Falling back to fetching all RateGain jobs and filtering client-side for '{self.TARGET_SUB_DEPARTMENT}'."
                    )
                    all_jobs = await self._fetch_paginated_jobs(session, headers, department_ids=None)
                    raw_jobs = [j for j in all_jobs if self._matches_target_sub_department(j)]

                listings = self._parse_jobs(raw_jobs, seen_ids)
                logger.info(
                    f"Finished RateGain Careers API scrape. Found {len(listings)} listings for Sub-department '{self.TARGET_SUB_DEPARTMENT}'."
                )
                return listings
        except Exception as e:
            logger.error(f"Error scraping RateGain Careers portal: {e}", exc_info=True)
            return []
