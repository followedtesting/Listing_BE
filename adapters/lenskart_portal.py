import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class LenskartPortalAdapter(BaseJobAdapter):
    """
    Adapter for Lenskart HO Careers Portal (hosted on ainterviews.com).
    Target URL: https://ainterviews.com/job_board/lenskart_ho/#open-positions

    Filter Criteria:
      - Department = "Technology" (`category=Technology`)

    Network & Platform Architecture:
      - Primary Endpoint: GET `https://ainterviews.com/api/job_board/lenskart_ho/jobs/?category=Technology`
        returns all matching jobs in a single JSON response.
      - Job Detail URL: `https://ainterviews.com{apply_url}` (fallback `/job_board/lenskart_ho/job/{id}/`).
    """

    BASE_URL = "https://ainterviews.com"
    PAGE_URL = f"{BASE_URL}/job_board/lenskart_ho/"
    API_URL = f"{BASE_URL}/api/job_board/lenskart_ho/jobs/"
    TARGET_CATEGORY = "Technology"

    @property
    def portal_id(self) -> str:
        return "lenskart_careers"

    @property
    def portal_name(self) -> str:
        return "Lenskart Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _normalize_location(self, raw_loc: Any) -> str:
        loc = self._clean_text(raw_loc)
        if not loc:
            return "India"
        low = loc.lower()
        # Preserve non-India locations as-is (e.g. "Tokyo, Japan")
        if any(c in low for c in ("japan", "singapore", "dubai", "uae", "usa", "united states", "uk", "vietnam", "thailand")):
            return loc
        if "india" not in low:
            return f"{loc}, India"
        return loc

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.PAGE_URL,
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(
                    self.API_URL,
                    params={"category": self.TARGET_CATEGORY},
                    headers=headers,
                    timeout=25,
                )
                if resp.status_code != 200:
                    logger.warning(f"Lenskart ainterviews API returned HTTP {resp.status_code}")
                    return []

                jobs: List[Dict[str, Any]] = (resp.json() or {}).get("jobs") or []
                for job in jobs:
                    if not isinstance(job, dict):
                        continue

                    category = self._clean_text(job.get("category"))
                    if category.lower() != self.TARGET_CATEGORY.lower():
                        continue

                    job_id = str(job.get("id") or "").strip()
                    title = self._clean_text(job.get("title"))
                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    apply_url = str(job.get("apply_url") or f"/job_board/lenskart_ho/job/{job_id}/").strip()
                    link = apply_url if apply_url.startswith("http") else f"{self.BASE_URL}{apply_url}"
                    location = self._normalize_location(job.get("location"))

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(
                f"Finished Lenskart Careers API scrape. Found {len(listings)} listings for Department '{self.TARGET_CATEGORY}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Lenskart Careers portal: {e}", exc_info=True)
            return []
