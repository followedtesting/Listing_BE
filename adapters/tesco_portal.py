import asyncio
import logging
import re
import ssl
import urllib.request
from typing import List, Optional, Set

from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class TescoPortalAdapter(BaseJobAdapter):
    """
    Adapter for Tesco Careers Portal (Avature).
    Target URL: https://careers.tesco.com/en_GB/careers/SearchJobs/Engineer?12328=%5B587056%5D&59964=%5B4196244%5D

    Note: Avature rewrites filter params 12328 / 59964 into 3_444_3 / 3_478_3
    (with corresponding _format params) for offset pagination links, capped at 10 results/page.
    """

    TARGET_URL = (
        "https://careers.tesco.com/en_GB/careers/SearchJobs/Engineer"
        "?12328=%5B587056%5D&59964=%5B4196244%5D"
    )
    BASE_SEARCH_URL = (
        "https://careers.tesco.com/en_GB/careers/SearchJobs/Engineer/"
        "?3_444_3=%5B587056%5D&3_444_3_format=25911"
        "&3_478_3=%5B4196244%5D&3_478_3_format=26080"
        "&jobRecordsPerPage=10"
    )
    BASE_URL = "https://careers.tesco.com"
    RECORDS_PER_PAGE = 10

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-GB,en;q=0.9",
        "Referer": "https://careers.tesco.com/en_GB/careers/SearchJobs/Engineer",
    }

    @property
    def portal_id(self) -> str:
        return "tesco_careers"

    @property
    def portal_name(self) -> str:
        return "Tesco Careers Portal"

    def _extract_total_count(self, soup: BeautifulSoup) -> Optional[int]:
        legend = soup.select_one(".list-controls__text__legend, .list-controls__legend")
        if legend:
            text = re.sub(r"\s+", " ", legend.get_text(" ", strip=True))
            m = re.search(r"of\s+(\d[\d,]*)\s+results?", text, re.I)
            if m:
                return int(m.group(1).replace(",", ""))
            m = re.search(r"(\d[\d,]*)\s*(?:jobs?|results?)", text, re.I)
            if m:
                return int(m.group(1).replace(",", ""))
        return None

    def _parse_cards(self, html: str, seen_ids: Set[str]) -> tuple:
        soup = BeautifulSoup(html, "html.parser")
        total_count = self._extract_total_count(soup)
        cards = soup.select("article.article--result")
        listings: List[JobListing] = []

        for card in cards:
            title_el = card.select_one("h3.article__header__text__title a, .article__header a.link")
            if not title_el:
                continue

            title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
            href = (title_el.get("href") or "").strip()
            if not title or not href:
                continue

            m = re.search(r"/(\d+)/?(?:\?.*)?$", href)
            if m:
                job_id = m.group(1).strip()
            else:
                job_id = href.split("?")[0].rstrip("/").split("/")[-1].strip()

            if not job_id or job_id in seen_ids:
                continue

            seen_ids.add(job_id)

            loc_el = card.select_one("span.list-item-location")
            location = re.sub(r"\s+", " ", loc_el.get_text(" ", strip=True)).strip() if loc_el else "India"
            if not location:
                location = "India"

            full_link = href if href.startswith("http") else f"{self.BASE_URL}{href}"

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=full_link,
                    location=location,
                )
            )

        return listings, len(cards), total_count

    async def _scrape_curl(self) -> List[JobListing]:
        seen_ids: Set[str] = set()
        listings: List[JobListing] = []

        async with AsyncSession(impersonate="chrome124", headers=self.HEADERS, timeout=30) as session:
            resp = await session.get(f"{self.BASE_SEARCH_URL}&jobOffset=0")
            if resp.status_code != 200:
                logger.warning(f"Tesco careers returned HTTP {resp.status_code} for offset=0")
                return []

            p1_listings, p1_raw_count, total_count = self._parse_cards(resp.text, seen_ids)
            if p1_raw_count == 0:
                return []

            listings.extend(p1_listings)
            logger.info(f"Tesco total search results reported: {total_count}")

            if total_count is None:
                offset = self.RECORDS_PER_PAGE
                while offset < 1000:
                    r = await session.get(f"{self.BASE_SEARCH_URL}&jobOffset={offset}")
                    if r.status_code != 200:
                        break
                    batch, raw_count, _ = self._parse_cards(r.text, seen_ids)
                    if raw_count == 0:
                        break
                    listings.extend(batch)
                    offset += self.RECORDS_PER_PAGE
                return listings

            offsets = list(range(self.RECORDS_PER_PAGE, total_count, self.RECORDS_PER_PAGE))
            if offsets:
                sem = asyncio.Semaphore(4)

                async def fetch_offset(off: int) -> str:
                    url = f"{self.BASE_SEARCH_URL}&jobOffset={off}"
                    async with sem:
                        for attempt in range(2):
                            try:
                                r = await session.get(url)
                                if r.status_code == 200:
                                    return r.text
                                logger.warning(f"Tesco careers HTTP {r.status_code} at offset={off}")
                            except Exception as e:
                                if attempt == 0:
                                    await asyncio.sleep(0.5)
                                else:
                                    logger.warning(f"Error fetching Tesco offset={off}: {e}")
                    return ""

                pages_html = await asyncio.gather(*[fetch_offset(off) for off in offsets])
                for html in pages_html:
                    if html:
                        batch, _, _ = self._parse_cards(html, seen_ids)
                        listings.extend(batch)

        logger.info(f"Tesco curl_cffi scraped {len(listings)} listings (total: {total_count}).")
        return listings

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        seen_ids: Set[str] = set()
        listings: List[JobListing] = []
        offset = 0
        total_count: Optional[int] = None

        while True:
            req = urllib.request.Request(f"{self.BASE_SEARCH_URL}&jobOffset={offset}", headers=self.HEADERS)
            with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                if response.status != 200:
                    logger.warning(f"Tesco urllib fallback returned HTTP {response.status} at offset={offset}")
                    break
                html = response.read().decode("utf-8", errors="ignore")

            batch, raw_count, page_total = self._parse_cards(html, seen_ids)
            if total_count is None and page_total is not None:
                total_count = page_total

            if raw_count == 0:
                break

            listings.extend(batch)
            offset += self.RECORDS_PER_PAGE

            if total_count is not None and offset >= total_count:
                break
            if offset >= 1000:
                break

        logger.info(f"Tesco urllib scraped {len(listings)} listings (total: {total_count}).")
        return listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Tesco Careers Portal...")

        # 1. Primary: curl_cffi with bounded concurrent pagination
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Tesco via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Tesco: {e}")

        # 2. Fallback: urllib
        try:
            logger.info("Attempting Tesco scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Tesco via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Tesco: {e}")

        return []
