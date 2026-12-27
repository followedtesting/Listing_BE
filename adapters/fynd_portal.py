import json
import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class FyndPortalAdapter(BaseJobAdapter):
    """
    Adapter for Fynd Careers Portal.
    Target URL: https://www.fynd.com/careers#open-positions

    Filter Criteria:
      - Department = "Engineering"

    Network & Platform Architecture:
      - `https://www.fynd.com/careers#open-positions` embeds an iframe pointing to
        `https://hiring.fynd.com/careers/gofynd` (Orion / Fynd hiring portal).
      - A single GET to `https://hiring.fynd.com/careers/gofynd` returns server-rendered
        HTML containing `window.__INITIAL_DATA__` with all active `jobs` and `filters`.
      - Filtering: Filters directly on `department == "Engineering"`.
      - Job Detail URL: `https://hiring.fynd.com/careers/gofynd/jobs/{publicToken}`
    """

    BASE_URL = "https://hiring.fynd.com"
    CAREERS_URL = f"{BASE_URL}/careers/gofynd"
    INITIAL_DATA_MARKER = "window.__INITIAL_DATA__="
    TARGET_DEPARTMENT = "Engineering"

    @property
    def portal_id(self) -> str:
        return "fynd_careers"

    @property
    def portal_name(self) -> str:
        return "Fynd Careers Portal"

    def _extract_initial_data(self, html: str) -> Dict[str, Any]:
        pos = html.find(self.INITIAL_DATA_MARKER)
        if pos == -1:
            return {}
        start = pos + len(self.INITIAL_DATA_MARKER)
        while start < len(html) and html[start].isspace():
            start += 1
        data, _ = json.JSONDecoder().raw_decode(html, start)
        return data if isinstance(data, dict) else {}

    def _matches_target_department(self, job: Dict[str, Any]) -> bool:
        dept = job.get("department")
        if isinstance(dept, dict):
            dept_name = str(dept.get("name") or dept.get("title") or "")
        else:
            dept_name = str(dept or "")
        return dept_name.strip().lower() == self.TARGET_DEPARTMENT.lower()

    def _clean_text(self, value: Any, default: str = "") -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        return text or default

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.fynd.com/",
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(self.CAREERS_URL, headers=headers, timeout=20)
                if resp.status_code != 200:
                    logger.warning(f"Fynd hiring portal returned HTTP {resp.status_code}")
                    return []

                data = self._extract_initial_data(resp.text)
                jobs = data.get("jobs") or []
                if not isinstance(jobs, list):
                    logger.warning("Fynd __INITIAL_DATA__ missing jobs list")
                    return []

                for job in jobs:
                    if not isinstance(job, dict):
                        continue
                    if not self._matches_target_department(job):
                        continue

                    public_token = str(job.get("publicToken") or "").strip()
                    job_id = str(job.get("id") or public_token or "").strip()
                    title = self._clean_text(job.get("title"))

                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    link = (
                        f"{self.BASE_URL}/careers/gofynd/jobs/{public_token}"
                        if public_token
                        else self.CAREERS_URL
                    )
                    location = self._clean_text(job.get("location"), default="India")

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(
                f"Finished Fynd Careers scrape. Found {len(listings)} listings for Department '{self.TARGET_DEPARTMENT}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Fynd Careers portal: {e}", exc_info=True)
            return []
