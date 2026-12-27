import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class QuantiphiPortalAdapter(BaseJobAdapter):
    """
    Adapter for Quantiphi Careers Portal (Workday CXS platform).
    Target URL:
      https://quantiphi.wd1.myworkdayjobs.com/Careers_at_Quantiphi
      ?locations=004c6095ba3b100115771dfc7b6f0000
      &locations=6d53e33cae7b1000bb3394b224680000
      &locations=004c6095ba3b100115771fcae6340000
      &locations=004c6095ba3b100115771a5d467d0000
      &locations=004c6095ba3b100115771c2cfdde0000
      &jobFamilyGroup=27d87f61818d100105fc865d5b440000

    Filters:
      - Locations: 5 India location IDs specified in URL
      - Job Family Group: Delivery Tech (`27d87f61818d100105fc865d5b440000`)

    Network & Platform Architecture:
      - Platform: Workday CXS API
      - Endpoint: POST `https://quantiphi.wd1.myworkdayjobs.com/wday/cxs/quantiphi/Careers_at_Quantiphi/jobs`
      - Pagination: `limit=20`, incrementing `offset` until `total` (from offset 0) is reached.
      - Job Detail URL: `https://quantiphi.wd1.myworkdayjobs.com/en-US/Careers_at_Quantiphi{externalPath}`
    """

    TARGET_URL = (
        "https://quantiphi.wd1.myworkdayjobs.com/Careers_at_Quantiphi"
        "?locations=004c6095ba3b100115771dfc7b6f0000"
        "&locations=6d53e33cae7b1000bb3394b224680000"
        "&locations=004c6095ba3b100115771fcae6340000"
        "&locations=004c6095ba3b100115771a5d467d0000"
        "&locations=004c6095ba3b100115771c2cfdde0000"
        "&jobFamilyGroup=27d87f61818d100105fc865d5b440000"
    )
    BASE_URL = "https://quantiphi.wd1.myworkdayjobs.com"
    API_URL = f"{BASE_URL}/wday/cxs/quantiphi/Careers_at_Quantiphi/jobs"

    LOCATION_IDS = [
        "004c6095ba3b100115771dfc7b6f0000",
        "6d53e33cae7b1000bb3394b224680000",
        "004c6095ba3b100115771fcae6340000",
        "004c6095ba3b100115771a5d467d0000",
        "004c6095ba3b100115771c2cfdde0000",
    ]
    JOB_FAMILY_GROUP_IDS = ["27d87f61818d100105fc865d5b440000"]

    LIMIT = 20
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "quantiphi_careers"

    @property
    def portal_name(self) -> str:
        return "Quantiphi Careers Portal"

    def _normalize_location(self, raw_loc: str) -> str:
        loc = re.sub(r"\s+", " ", raw_loc).strip()
        if not loc:
            return "India"
        if "india" not in loc.lower():
            return f"{loc}, India"
        return loc

    def _parse_job_postings(self, postings: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for job in postings:
            if not isinstance(job, dict):
                continue

            title = re.sub(r"\s+", " ", str(job.get("title") or "")).strip()
            external_path = str(job.get("externalPath") or "").strip()
            bullet_fields = job.get("bulletFields") or []
            req_id = str(bullet_fields[0]).strip() if bullet_fields else ""

            job_id = req_id or (external_path.split("/")[-1] if external_path else title)
            if job_id in seen_ids and external_path:
                job_id = external_path.split("/")[-1]

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            full_link = (
                f"{self.BASE_URL}/en-US/Careers_at_Quantiphi{external_path}"
                if external_path
                else self.TARGET_URL
            )
            location = self._normalize_location(str(job.get("locationsText") or ""))

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=full_link,
                    location=location,
                )
            )
        return listings

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": self.BASE_URL,
            "Referer": self.TARGET_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        offset = 0
        total_jobs = None

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for _ in range(self.MAX_PAGES):
                    payload = {
                        "appliedFacets": {
                            "locations": self.LOCATION_IDS,
                            "jobFamilyGroup": self.JOB_FAMILY_GROUP_IDS,
                        },
                        "limit": self.LIMIT,
                        "offset": offset,
                        "searchText": "",
                    }

                    resp = await session.post(self.API_URL, json=payload, headers=headers, timeout=25)
                    if resp.status_code != 200:
                        logger.warning(f"Quantiphi Workday API returned HTTP {resp.status_code} at offset {offset}")
                        break

                    data = resp.json()
                    if total_jobs is None:
                        total_jobs = data.get("total", 0)

                    postings = data.get("jobPostings") or []
                    if not isinstance(postings, list) or not postings:
                        break

                    parsed = self._parse_job_postings(postings, seen_ids)
                    listings.extend(parsed)

                    offset += len(postings)
                    if isinstance(total_jobs, int) and offset >= total_jobs:
                        break

            logger.info(
                f"Finished Quantiphi Careers Workday scrape. Found {len(listings)} listings (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Quantiphi Careers portal: {e}", exc_info=True)
            return listings
