import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class HighRadiusPortalAdapter(BaseJobAdapter):
    """
    Adapter for HighRadius Careers Portal (backed by Greenhouse).
    Target URL: https://www.highradius.com/about/career/

    Filters:
      - Department = "Product & Engineering"
      - Location = "Hyderabad, Telangana, India"

    Network & Platform Architecture:
      - HighRadius embeds Greenhouse (`boards.greenhouse.io/embed/job_board/js?for=highradius`).
      - Primary Endpoint: GET `https://boards-api.greenhouse.io/v1/boards/highradius/departments`
        returns all departments and their jobs in a single JSON response.
      - Filtering: Matches `Product & Engineering` (and any recursive child departments)
        and `Location` containing `"Hyderabad, Telangana, India"`.
      - Job Detail URL: Uses `absolute_url` from Greenhouse (fallback to HighRadius
        `?gh_jid={id}` detail link).
    """

    API_URL = "https://boards-api.greenhouse.io/v1/boards/highradius/departments"
    FALLBACK_JOB_URL = "https://www.highradius.com/about/careers-list/?gh_jid={job_id}"

    TARGET_DEPARTMENT = "Product & Engineering"
    TARGET_LOCATION = "Hyderabad, Telangana, India"

    @property
    def portal_id(self) -> str:
        return "highradius_careers"

    @property
    def portal_name(self) -> str:
        return "HighRadius Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _get_target_dept_ids(self, departments: List[Dict[str, Any]]) -> Set[Any]:
        target_ids: Set[Any] = set()
        for dept in departments:
            if not isinstance(dept, dict):
                continue
            name = self._clean_text(dept.get("name")).lower()
            if name == self.TARGET_DEPARTMENT.lower():
                target_ids.add(dept.get("id"))

        # Expand recursively in case sub-departments are added under Product & Engineering
        changed = True
        while changed:
            changed = False
            for dept in departments:
                if not isinstance(dept, dict):
                    continue
                if dept.get("id") in target_ids:
                    for cid in dept.get("child_ids") or []:
                        if cid not in target_ids:
                            target_ids.add(cid)
                            changed = True
        return target_ids

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(self.API_URL, headers=headers, timeout=20)
                if resp.status_code != 200:
                    logger.warning(f"HighRadius Greenhouse API returned HTTP {resp.status_code}")
                    return []

                departments = (resp.json() or {}).get("departments") or []
                if not isinstance(departments, list):
                    logger.warning("HighRadius Greenhouse API response missing departments list")
                    return []

                target_dept_ids = self._get_target_dept_ids(departments)
                if not target_dept_ids:
                    logger.warning(
                        f"Department '{self.TARGET_DEPARTMENT}' not found in HighRadius Greenhouse API"
                    )
                    return []

                target_loc_lower = self.TARGET_LOCATION.lower()
                for dept in departments:
                    if not isinstance(dept, dict) or dept.get("id") not in target_dept_ids:
                        continue
                    for job in dept.get("jobs") or []:
                        if not isinstance(job, dict):
                            continue

                        job_id = str(job.get("id") or "").strip()
                        title = self._clean_text(job.get("title"))
                        loc_obj = job.get("location") or {}
                        location = self._clean_text(loc_obj.get("name")) if isinstance(loc_obj, dict) else ""

                        if not job_id or not title or job_id in seen_ids:
                            continue
                        if target_loc_lower not in location.lower():
                            continue

                        seen_ids.add(job_id)
                        link = str(
                            job.get("absolute_url") or self.FALLBACK_JOB_URL.format(job_id=job_id)
                        ).strip()

                        listings.append(
                            JobListing(
                                jobid=job_id,
                                role_name=title,
                                job_listing_link=link,
                                location=location,
                            )
                        )

            logger.info(
                f"Finished HighRadius Careers Greenhouse API scrape. Found {len(listings)} listings for '{self.TARGET_DEPARTMENT}' in '{self.TARGET_LOCATION}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping HighRadius Careers portal: {e}", exc_info=True)
            return []
