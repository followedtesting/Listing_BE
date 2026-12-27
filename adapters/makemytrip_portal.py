import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class MakeMyTripPortalAdapter(BaseJobAdapter):
    """
    Adapter for MakeMyTrip Careers Portal.
    Target URL: https://careers.makemytrip.com/prod/jobs

    Filter Criteria:
      - Department = "Technology"

    Network & Platform Architecture:
      - Platform: React SPA with direct JSON backend API
      - Primary Endpoint: GET `https://careers.makemytrip.com/api/jobs`
        Returns `{ "allJobs": [...], "businessUnits": [...], "locations": [...] }`
        in a single call. Each job includes `department`, `parent_department`,
        `business_unit`, `job_id`, `job_title`, and `location`.
      - Filtering: Filters directly on `department == "Technology"` (also matches
        `parent_department` and `business_unit` in the live payload).
      - Job Detail URL: Matches the frontend route pattern
        `https://careers.makemytrip.com/prod/opportunity/{job_id}/{slug}`
        where `slug = re.sub(r"[/\\s]", "-", job_title.lower())`.
    """

    BASE_URL = "https://careers.makemytrip.com"
    API_URL = f"{BASE_URL}/api/jobs"
    JOBS_PAGE_URL = f"{BASE_URL}/prod/jobs"
    TARGET_DEPARTMENT = "Technology"

    @property
    def portal_id(self) -> str:
        return "makemytrip_careers"

    @property
    def portal_name(self) -> str:
        return "MakeMyTrip Careers Portal"

    def _clean_location(self, job: Dict[str, Any]) -> str:
        locs = job.get("location")
        raw = ""
        if isinstance(locs, list) and locs:
            cleaned_items = [re.sub(r"\s*\([^)]*\)\s*$", "", str(x)).strip() for x in locs if str(x).strip()]
            raw = " | ".join(cleaned_items)
        elif isinstance(locs, str):
            raw = re.sub(r"\s*\([^)]*\)\s*$", "", locs).strip()

        if not raw:
            cities = job.get("location_city") or []
            country = str(job.get("location_country") or "India").strip()
            if isinstance(cities, list) and cities:
                raw = ", ".join(str(c).strip() for c in cities if str(c).strip())
                if country and country.lower() not in raw.lower():
                    raw = f"{raw}, {country}"
            else:
                raw = country or "India"

        return re.sub(r"\s+", " ", raw).strip() or "India"

    def _build_job_link(self, job_id: str, title: str) -> str:
        slug = re.sub(r"[/\s]", "-", title.lower())
        return f"{self.BASE_URL}/prod/opportunity/{job_id}/{slug}"

    def _is_target_department(self, job: Dict[str, Any]) -> bool:
        dept = str(job.get("department") or "").strip().lower()
        return dept == self.TARGET_DEPARTMENT.lower()

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.JOBS_PAGE_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(self.API_URL, headers=headers, timeout=20)
                if resp.status_code != 200:
                    logger.warning(f"MakeMyTrip jobs API returned HTTP {resp.status_code}")
                    return []

                data = resp.json()
                all_jobs = data.get("allJobs") or []
                if not isinstance(all_jobs, list):
                    logger.warning("MakeMyTrip jobs API response missing allJobs list")
                    return []

                for job in all_jobs:
                    if not isinstance(job, dict):
                        continue
                    if not self._is_target_department(job):
                        continue

                    job_id = str(job.get("job_id") or "").strip()
                    title = str(job.get("job_title") or "").strip()
                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=self._build_job_link(job_id, title),
                            location=self._clean_location(job),
                        )
                    )

            logger.info(
                f"Finished MakeMyTrip Careers API scrape. Found {len(listings)} listings for Department '{self.TARGET_DEPARTMENT}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping MakeMyTrip Careers portal: {e}", exc_info=True)
            return []
