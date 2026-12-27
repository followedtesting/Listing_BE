import logging
import re
from typing import List, Optional, Set
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class SAPPortalAdapter(BaseJobAdapter):
    """
    Adapter for SAP Careers Portal (Next.js / HappyDance).
    Target URL: https://jobs.sap.com/en/jobs/?team=Engineering&country=India

    Network & Platform Architecture:
      - Server-rendered HTML with HTTP 200 via `curl_cffi` (`impersonate="chrome"`).
      - Supports `?team=Engineering&country=India&pageSize=100&page={n}` directly,
        returning all matching cards in 1 request (and paginating automatically if
        more than 100 roles exist).
      - Job card selector: `article.card-job[data-id]`
        - Job ID: `data-id` attribute (fallback to regex `/en/jobs/(\\d+)/`)
        - Title & link: `h2 a[href*='/en/jobs/']`
        - Location: `ul li` item whose `.sr-only` label contains `"Locations"`
    """

    BASE_URL = "https://jobs.sap.com"
    SEARCH_BASE_URL = f"{BASE_URL}/en/jobs/"
    TEAM_FILTER = "Engineering"
    COUNTRY_FILTER = "India"
    PAGE_SIZE = 100
    MAX_PAGES = 10

    @property
    def portal_id(self) -> str:
        return "sap_careers"

    @property
    def portal_name(self) -> str:
        return "SAP Careers Portal"

    def _extract_location(self, article) -> str:
        for li in article.select("ul li"):
            sr = li.select_one("span.sr-only")
            if sr and "location" in sr.get_text(" ", strip=True).lower():
                sr_text = sr.get_text(" ", strip=True)
                full = li.get_text(" ", strip=True)
                loc = full.replace(sr_text, "", 1).lstrip(":").strip()
                loc = re.sub(r"\s+", " ", loc).strip()
                if loc:
                    return loc
        return "India"

    def _extract_total_count(self, soup: BeautifulSoup) -> Optional[int]:
        for s in soup.find_all(string=re.compile(r"\b\d+\s+jobs?\s+found\b", re.I)):
            m = re.search(r"(\d+)\s+jobs?\s+found", str(s), re.I)
            if m and len(str(s).strip()) < 80:
                return int(m.group(1))
        return None

    def _parse_page(self, html: str, seen_ids: Set[str]) -> tuple:
        soup = BeautifulSoup(html, "html.parser")
        total_count = self._extract_total_count(soup)
        articles = soup.select("article.card-job")
        listings: List[JobListing] = []

        for art in articles:
            link_el = art.select_one("h2 a[href*='/en/jobs/']")
            if not link_el:
                continue

            href = (link_el.get("href") or "").strip()
            title = re.sub(r"\s+", " ", link_el.get_text(" ", strip=True)).strip()
            job_id = str(art.get("data-id") or "").strip()
            if not job_id and href:
                m = re.search(r"/jobs/(\d+)/", href)
                if m:
                    job_id = m.group(1)

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            full_link = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            location = self._extract_location(art)

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=full_link,
                    location=location,
                )
            )

        return listings, len(articles), total_count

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
                        "team": self.TEAM_FILTER,
                        "country": self.COUNTRY_FILTER,
                        "pageSize": self.PAGE_SIZE,
                        "page": page,
                    }
                    resp = await session.get(self.SEARCH_BASE_URL, params=params, headers=headers, timeout=30)
                    if resp.status_code != 200:
                        logger.warning(f"SAP careers returned HTTP {resp.status_code} on page {page}")
                        break

                    batch, card_count, total_count = self._parse_page(resp.text, seen_ids)
                    listings.extend(batch)

                    if card_count == 0 or not batch:
                        break
                    if total_count is not None and len(listings) >= total_count:
                        break
                    if card_count < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished SAP Careers scrape. Found {len(listings)} listings for team='{self.TEAM_FILTER}', country='{self.COUNTRY_FILTER}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping SAP Careers portal: {e}", exc_info=True)
            return listings
