import logging
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class EPAMPortalAdapter(BaseJobAdapter):
    """
    Adapter for EPAM Systems India Careers Portal.
    Target URL: https://careers.epam.com/en/jobs/india

    Network & Platform Architecture:
      - Platform: Next.js SPA backed by EPAM's public jobs v2 search API.
      - Primary Endpoint:
        GET `https://careers.epam.com/api/jobs/v2/search/careers-i18n`
        with query params:
          - `lang=en-us`
          - `websiteLocale=en-us`
          - `facets=country=4060741400035606931` (India country ID)
          - `sortBy=relevance;relocation=asc`
          - `size=50` (API cap per page)
          - `from={offset}` (0, 50, 100, ...)
      - Job Detail URL: `https://careers.epam.com/en/vacancy/{uid}`
        (verified to return HTTP 200 directly with the job posting).
    """

    BASE_URL = "https://careers.epam.com"
    TARGET_URL = f"{BASE_URL}/en/jobs/india"
    API_URL = f"{BASE_URL}/api/jobs/v2/search/careers-i18n"
    INDIA_COUNTRY_ID = "4060741400035606931"

    PAGE_SIZE = 50
    MAX_PAGES = 30

    @property
    def portal_id(self) -> str:
        return "epam_careers"

    @property
    def portal_name(self) -> str:
        return "EPAM India Careers Portal"

    def _format_location(self, job: Dict[str, Any]) -> str:
        city_entries = job.get("city") or []
        cities: List[str] = []
        if isinstance(city_entries, list):
            for c in city_entries:
                if not isinstance(c, dict):
                    continue
                country_obj = c.get("country") or {}
                country_name = str(country_obj.get("name") or "").strip() if isinstance(country_obj, dict) else ""
                if country_name and country_name.lower() != "india":
                    continue
                city_name = str(c.get("name") or "").strip()
                if city_name and city_name not in cities:
                    cities.append(city_name)

        if cities:
            return f"{', '.join(cities)}, India"
        return "India"

    def _parse_jobs(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for j in jobs:
            if not isinstance(j, dict):
                continue

            uid = str(j.get("uid") or "").strip()
            title = str(j.get("name") or "").strip()

            if not uid or not title or uid in seen_ids:
                continue

            seen_ids.add(uid)
            listings.append(
                JobListing(
                    jobid=uid,
                    role_name=title,
                    job_listing_link=f"{self.BASE_URL}/en/vacancy/{uid}",
                    location=self._format_location(j),
                )
            )
        return listings

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.TARGET_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_jobs = None

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for page_idx in range(self.MAX_PAGES):
                    offset = page_idx * self.PAGE_SIZE
                    params = {
                        "lang": "en-us",
                        "websiteLocale": "en-us",
                        "facets": f"country={self.INDIA_COUNTRY_ID}",
                        "sortBy": "relevance;relocation=asc",
                        "size": self.PAGE_SIZE,
                        "from": offset,
                    }

                    resp = await session.get(self.API_URL, params=params, headers=headers, timeout=25)
                    if resp.status_code != 200:
                        logger.warning(f"EPAM jobs API returned HTTP {resp.status_code} at offset {offset}")
                        break

                    data = (resp.json() or {}).get("data") or {}
                    if total_jobs is None:
                        total_jobs = data.get("total", 0)

                    jobs = data.get("jobs") or []
                    if not isinstance(jobs, list) or not jobs:
                        break

                    parsed = self._parse_jobs(jobs, seen_ids)
                    listings.extend(parsed)

                    if isinstance(total_jobs, int) and offset + len(jobs) >= total_jobs:
                        break
                    if len(jobs) < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished EPAM India Careers API scrape. Found {len(listings)} listings (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping EPAM India Careers portal: {e}", exc_info=True)
            return listings
