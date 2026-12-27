import json
import logging
import re
from typing import Any, Dict, List, Set
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class GridDynamicsPortalAdapter(BaseJobAdapter):
    """
    Adapter for Grid Dynamics Careers Portal.
    Target URL:
      https://www.griddynamics.com/careers/discover-openings
      ?city=Bangalore%2C+India&city=Chennai%2C+India&city=Hyderabad%2C+India
      &category=delivery_and_engineering

    Filters:
      - Cities: `Bangalore, India`, `Chennai, India`, `Hyderabad, India`
      - Category area: `delivery_and_engineering`

    Network & Platform Architecture:
      - Single server-rendered HTML GET via `curl_cffi` (`impersonate="chrome"`).
      - Embeds complete JSON datasets on `<div id="careers-vacancies-data">` in
        `data-areas` (area -> category list) and `data-vacancies` (all active openings).
      - Filters dynamically using the exact frontend semantics: vacancy `category`
        in `data-areas["delivery_and_engineering"]` (exact case-insensitive match)
        and `relatedLocations` intersecting the target India cities.
      - Job Detail URL: `https://www.griddynamics.com/careers/vacancy/{id}`
    """

    BASE_URL = "https://www.griddynamics.com"
    TARGET_URL = (
        f"{BASE_URL}/careers/discover-openings"
        "?city=Bangalore%2C+India&city=Chennai%2C+India&city=Hyderabad%2C+India"
        "&category=delivery_and_engineering"
    )
    TARGET_AREA = "delivery_and_engineering"
    TARGET_CITIES = {
        "bangalore, india",
        "chennai, india",
        "hyderabad, india",
    }

    @property
    def portal_id(self) -> str:
        return "griddynamics_careers"

    @property
    def portal_name(self) -> str:
        return "Grid Dynamics Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(self.TARGET_URL, headers=headers, timeout=30)
                if resp.status_code != 200:
                    logger.warning(f"Grid Dynamics page returned HTTP {resp.status_code}")
                    return []

                soup = BeautifulSoup(resp.text, "html.parser")
                data_el = soup.find(id="careers-vacancies-data")
                if not data_el:
                    logger.warning("Grid Dynamics HTML missing #careers-vacancies-data element")
                    return []

                areas_raw = data_el.get("data-areas") or "{}"
                vacs_raw = data_el.get("data-vacancies") or "[]"
                areas: Dict[str, List[Dict[str, Any]]] = json.loads(areas_raw)
                vacancies: List[Dict[str, Any]] = json.loads(vacs_raw)

                allowed_categories = {
                    self._clean_text(item.get("category")).lower()
                    for item in (areas.get(self.TARGET_AREA) or [])
                    if isinstance(item, dict) and item.get("category")
                }
                if not allowed_categories:
                    logger.warning(f"No categories found for area '{self.TARGET_AREA}' on Grid Dynamics")
                    return []

                for vac in vacancies:
                    if not isinstance(vac, dict):
                        continue

                    category = self._clean_text(vac.get("category")).lower()
                    if category not in allowed_categories:
                        continue

                    rel_locs = [self._clean_text(loc) for loc in (vac.get("relatedLocations") or []) if loc]
                    if not any(loc.lower() in self.TARGET_CITIES for loc in rel_locs):
                        continue

                    job_id = str(vac.get("id") or "").strip()
                    title = self._clean_text(vac.get("title"))
                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    location = " | ".join(rel_locs) if rel_locs else "India"
                    link = f"{self.BASE_URL}/careers/vacancy/{job_id}"

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(
                f"Finished Grid Dynamics Careers scrape. Found {len(listings)} listings for area '{self.TARGET_AREA}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Grid Dynamics Careers portal: {e}", exc_info=True)
            return []
