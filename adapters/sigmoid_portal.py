import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class SigmoidPortalAdapter(BaseJobAdapter):
    """
    Adapter for Sigmoid Careers Portal (backed by Greenhouse).
    Target URL: https://www.sigmoid.com/careers/current-openings/

    Network & Platform Architecture:
      - The Sigmoid WordPress openings page links directly to Greenhouse job postings
        (`https://job-boards.greenhouse.io/sigmoid/jobs/{id}`).
      - Primary Endpoint: GET `https://boards-api.greenhouse.io/v1/boards/sigmoid/jobs`
        returns all live openings in a single JSON call.
      - Note: The WordPress page only surfaces 4 featured cards (several stale);
        querying the Greenhouse board API directly captures all live openings.
    """

    API_URL = "https://boards-api.greenhouse.io/v1/boards/sigmoid/jobs"
    BASE_JOB_URL = "https://job-boards.greenhouse.io/sigmoid/jobs"

    @property
    def portal_id(self) -> str:
        return "sigmoid_careers"

    @property
    def portal_name(self) -> str:
        return "Sigmoid Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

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
                    logger.warning(f"Sigmoid Greenhouse API returned HTTP {resp.status_code}")
                    return []

                jobs: List[Dict[str, Any]] = (resp.json() or {}).get("jobs") or []
                for job in jobs:
                    if not isinstance(job, dict):
                        continue

                    job_id = str(job.get("id") or "").strip()
                    title = self._clean_text(job.get("title"))

                    if not job_id or not title or job_id in seen_ids:
                        continue
                    # Skip generic "Don't see what you're looking for?" talent pool entry
                    if "don't see what you're looking for" in title.lower():
                        continue

                    seen_ids.add(job_id)
                    loc_obj = job.get("location") or {}
                    location = self._clean_text(loc_obj.get("name")) if isinstance(loc_obj, dict) else ""
                    if not location:
                        location = "Bengaluru, Karnataka, India"

                    link = str(job.get("absolute_url") or f"{self.BASE_JOB_URL}/{job_id}").strip()

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(f"Finished Sigmoid Careers Greenhouse API scrape. Found {len(listings)} listings.")
            return listings
        except Exception as e:
            logger.error(f"Error scraping Sigmoid Careers portal: {e}", exc_info=True)
            return []
