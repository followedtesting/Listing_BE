import logging
import re
from typing import List, Set
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class WhatfixPortalAdapter(BaseJobAdapter):
    """
    Adapter for Whatfix Careers Portal (hosted on Trakstar Hire).
    Target URL:
      https://whatfix101.hire.trakstar.com/?loc=&rsu=mile&country=India&team_id=11805&q=&limit=25#content

    Filters:
      - Country: India (`country=India`)
      - Team: Engineering (`team_id=11805`)

    Network & Platform Architecture:
      - Server-rendered HTML accessible via `curl_cffi` (`impersonate="chrome"`).
      - Job card selector: `div.js-careers-page-job-list-item`
        - Link & ID: `a[href*='/jobs/']` (fallback `data-href`), ID from `/jobs/{id}/`
        - Title: `h3.js-job-list-opening-name`
        - Location: `.meta-job-location-city`, `.meta-job-location-state`, `.meta-job-location-country`
      - Supports pagination via `limit=25` and `page` query parameter if more than 25 results exist.
    """

    BASE_URL = "https://whatfix101.hire.trakstar.com"
    COUNTRY = "India"
    TEAM_ID = "11805"
    PAGE_LIMIT = 25
    MAX_PAGES = 10

    @property
    def portal_id(self) -> str:
        return "whatfix_careers"

    @property
    def portal_name(self) -> str:
        return "Whatfix Careers Portal"

    def _clean(self, text: str) -> str:
        return re.sub(r"\s+", " ", (text or "")).strip()

    def _extract_location(self, card) -> str:
        parts: List[str] = []
        for cls in (".meta-job-location-city", ".meta-job-location-state", ".meta-job-location-country"):
            el = card.select_one(cls)
            if el:
                val = self._clean(el.get_text(" ", strip=True))
                if val:
                    parts.append(val)
        if parts:
            return ", ".join(parts)

        loc_el = card.select_one(".js-job-list-opening-loc")
        if loc_el:
            raw = self._clean(loc_el.get_text(" ", strip=True))
            raw = re.sub(r"\s*,\s*", ", ", raw)
            if raw:
                return raw
        return "India"

    def _parse_page(self, html: str, seen_ids: Set[str]) -> tuple:
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select("div.js-careers-page-job-list-item")
        listings: List[JobListing] = []

        for card in cards:
            link_el = card.select_one("a[href*='/jobs/']")
            href = (
                (link_el.get("href") if link_el else None)
                or card.get("data-href")
                or ""
            ).strip()
            if not href:
                continue

            m = re.search(r"/jobs/([A-Za-z0-9_\-]+)", href)
            job_id = m.group(1) if m else href

            title_el = card.select_one("h3.js-job-list-opening-name")
            title = self._clean(title_el.get_text(" ", strip=True) if title_el else "")
            if not title and title_el:
                title = self._clean(title_el.get("title") or "")

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            full_link = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            location = self._extract_location(card)

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=full_link,
                    location=location,
                )
            )

        return listings, len(cards)

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for page in range(1, self.MAX_PAGES + 1):
                    params = {
                        "loc": "",
                        "rsu": "mile",
                        "country": self.COUNTRY,
                        "team_id": self.TEAM_ID,
                        "q": "",
                        "limit": self.PAGE_LIMIT,
                    }
                    if page > 1:
                        params["page"] = page

                    resp = await session.get(self.BASE_URL, params=params, headers=headers, timeout=20)
                    if resp.status_code != 200:
                        logger.warning(f"Whatfix Trakstar returned HTTP {resp.status_code} on page {page}")
                        break

                    batch, card_count = self._parse_page(resp.text, seen_ids)
                    listings.extend(batch)

                    if card_count == 0 or not batch or card_count < self.PAGE_LIMIT:
                        break

            logger.info(
                f"Finished Whatfix Careers scrape. Found {len(listings)} listings for country='{self.COUNTRY}', team_id='{self.TEAM_ID}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Whatfix Careers portal: {e}", exc_info=True)
            return listings
