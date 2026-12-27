import logging
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class WalmartPortalAdapter(BaseJobAdapter):
    """
    Adapter for Walmart Careers Portal (Workday CXS platform).
    Target URL:
      https://walmart.wd504.myworkdayjobs.com/WalmartExternal
      ?locationCountry=c4f78be1a8f14da0ab49ce1162348a5e
      &jobFamilyGroup=e83ebdbd2a0a01e7e1477a8948e904c6

    Filters:
      - Country: India (`locationCountry=c4f78be1a8f14da0ab49ce1162348a5e`)
      - Job Family Group: Technology (`jobFamilyGroup=e83ebdbd2a0a01e7e1477a8948e904c6`)

    Network & Platform Architecture:
      - Platform: Workday CXS API
      - Endpoint: POST `https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs`
      - Pagination: `limit=20`, incrementing `offset` until `total` (from offset 0) is reached.
      - Job Detail URL: `https://walmart.wd504.myworkdayjobs.com/en-US/WalmartExternal{externalPath}`
    """

    TARGET_URL = (
        "https://walmart.wd504.myworkdayjobs.com/WalmartExternal"
        "?locationCountry=c4f78be1a8f14da0ab49ce1162348a5e"
        "&jobFamilyGroup=e83ebdbd2a0a01e7e1477a8948e904c6"
    )
    BASE_URL = "https://walmart.wd504.myworkdayjobs.com"
    API_URL = f"{BASE_URL}/wday/cxs/walmart/WalmartExternal/jobs"

    LOCATION_COUNTRY_ID = "c4f78be1a8f14da0ab49ce1162348a5e"
    JOB_FAMILY_GROUP_ID = "e83ebdbd2a0a01e7e1477a8948e904c6"
    LIMIT = 20
    MAX_PAGES = 50

    @property
    def portal_id(self) -> str:
        return "walmart_careers"

    @property
    def portal_name(self) -> str:
        return "Walmart Careers Portal"

    def _normalize_location(self, raw_loc: str) -> str:
        loc = raw_loc.strip()
        if not loc:
            return "India"
        # Clean Walmart Workday prefixes like "IN KA BANGALORE ..." -> keep readable + India
        if "india" not in loc.lower():
            return f"{loc}, India"
        return loc

    def _parse_job_postings(self, postings: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for job in postings:
            if not isinstance(job, dict):
                continue

            title = str(job.get("title") or "").strip()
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
                f"{self.BASE_URL}/en-US/WalmartExternal{external_path}"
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
                            "locationCountry": [self.LOCATION_COUNTRY_ID],
                            "jobFamilyGroup": [self.JOB_FAMILY_GROUP_ID],
                        },
                        "limit": self.LIMIT,
                        "offset": offset,
                        "searchText": "",
                    }

                    resp = await session.post(self.API_URL, json=payload, headers=headers, timeout=25)
                    if resp.status_code != 200:
                        logger.warning(f"Walmart Workday API returned HTTP {resp.status_code} at offset {offset}")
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
                f"Finished Walmart Careers Workday scrape. Found {len(listings)} listings (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Walmart Careers portal: {e}", exc_info=True)
            return listings
