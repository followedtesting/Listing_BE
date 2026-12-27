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


class DeloitteUSIPortalAdapter(BaseJobAdapter):
    """
    Adapter for Deloitte USI (India Offices of the US) Careers Portal (Avature).
    Target URL: https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs/Engineer?listFilterMode=1&jobSort=relevancy&jobRecordsPerPage=10&
    """

    TARGET_URL = (
        "https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs/Engineer"
        "?listFilterMode=1&jobSort=relevancy&jobRecordsPerPage=10&"
    )
    BASE_SEARCH_URL = (
        "https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs/Engineer/"
        "?listFilterMode=1&jobSort=relevancy&jobRecordsPerPage=10"
    )
    BASE_URL = "https://usijobs.deloitte.com"
    RECORDS_PER_PAGE = 10

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs/Engineer",
    }

    @property
    def portal_id(self) -> str:
        return "deloitte_usi_careers"

    @property
    def portal_name(self) -> str:
        return "Deloitte USI Careers Portal"

    def _extract_total_count(self, soup: BeautifulSoup) -> Optional[int]:
        """Extracts total matching jobs count from Avature result controls or data-total."""
        first_card = soup.select_one("article.article--result[data-total]")
        if first_card:
            raw_total = (first_card.get("data-total") or "").strip()
            if raw_total.isdigit():
                return int(raw_total)

        legend = soup.select_one(".list-controls__legend, .list-controls__text__legend")
        if legend:
            text = legend.get_text(" ", strip=True)
            m = re.search(r"(\d[\d,]*)\s*jobs?", text, re.I)
            if m:
                return int(m.group(1).replace(",", ""))
            m = re.search(r"of\s+(\d[\d,]*)\s+results?", text, re.I)
            if m:
                return int(m.group(1).replace(",", ""))

        return None

    def _parse_cards(self, html: str, seen_ids: Set[str]) -> List[JobListing]:
        """Parses `article.article--result` cards from a Deloitte USI Avature HTML page."""
        listings: List[JobListing] = []
        soup = BeautifulSoup(html, "html.parser")

        for card in soup.select("article.article--result"):
            title_el = card.select_one("h3.article__header__text__title a, .article__header a.link")
            if not title_el:
                continue

            title = title_el.get_text(" ", strip=True)
            href = (title_el.get("href") or "").strip()
            if not title or not href:
                continue

            # Extract numeric job ID from URL path (e.g. .../JobDetail/<slug>/368483)
            m = re.search(r"/(\d+)/?(?:\?.*)?$", href)
            if m:
                job_id = m.group(1).strip()
            else:
                job_id = href.split("?")[0].rstrip("/").split("/")[-1].strip()

            if not job_id or job_id in seen_ids:
                continue

            # Subtitle spans typically contain: [Office Label, Legal Entity, Location]
            spans = [
                s.get_text(" ", strip=True)
                for s in card.select(".article__header__text__subtitle span")
                if s.get_text(" ", strip=True)
            ]
            if spans:
                raw_loc = spans[-1]
                if "india" in raw_loc.lower():
                    location = raw_loc
                else:
                    location = f"{raw_loc}, India"
            else:
                location = "India"

            full_link = href if href.startswith("http") else f"{self.BASE_URL}{href}"

            seen_ids.add(job_id)
            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=full_link,
                    location=location,
                )
            )

        return listings

    async def _scrape_curl(self) -> List[JobListing]:
        """Scrapes Deloitte USI search results using curl_cffi with bounded concurrency."""
        seen_ids: Set[str] = set()
        listings: List[JobListing] = []

        async with AsyncSession(impersonate="chrome124", headers=self.HEADERS, timeout=30) as session:
            page1_url = f"{self.BASE_SEARCH_URL}&jobOffset=0"
            resp = await session.get(page1_url)
            if resp.status_code != 200:
                logger.warning(f"Deloitte USI returned HTTP {resp.status_code} for page 1")
                return []

            soup = BeautifulSoup(resp.text, "html.parser")
            total_count = self._extract_total_count(soup)
            p1_listings = self._parse_cards(resp.text, seen_ids)
            listings.extend(p1_listings)

            if not p1_listings:
                return []

            if total_count is None:
                # Fallback: sequentially advance offset until an empty page is returned
                offset = self.RECORDS_PER_PAGE
                while offset < 1000:
                    url = f"{self.BASE_SEARCH_URL}&jobOffset={offset}"
                    r = await session.get(url)
                    if r.status_code != 200:
                        break
                    batch = self._parse_cards(r.text, seen_ids)
                    if not batch:
                        break
                    listings.extend(batch)
                    offset += self.RECORDS_PER_PAGE
                return listings

            logger.info(f"Deloitte USI total search results reported: {total_count}")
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
                                logger.warning(
                                    f"Deloitte USI returned HTTP {r.status_code} at offset {off}"
                                )
                            except Exception as e:
                                if attempt == 0:
                                    await asyncio.sleep(0.5)
                                else:
                                    logger.warning(f"Error fetching Deloitte USI offset {off}: {e}")
                    return ""

                pages_html = await asyncio.gather(*[fetch_offset(off) for off in offsets])
                for html in pages_html:
                    if html:
                        listings.extend(self._parse_cards(html, seen_ids))

        logger.info(f"Deloitte USI curl_cffi scraped {len(listings)} listings (total: {total_count}).")
        return listings

    def _scrape_urllib(self) -> List[JobListing]:
        """Synchronous urllib fallback with SSL-tolerant context."""
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        seen_ids: Set[str] = set()
        listings: List[JobListing] = []
        offset = 0
        total_count: Optional[int] = None

        while True:
            url = f"{self.BASE_SEARCH_URL}&jobOffset={offset}"
            req = urllib.request.Request(url, headers=self.HEADERS)
            try:
                with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                    if response.status != 200:
                        logger.warning(f"Deloitte USI urllib returned HTTP {response.status} at offset {offset}")
                        break
                    html = response.read().decode("utf-8", errors="ignore")
            except Exception as e:
                logger.warning(f"Deloitte USI urllib error at offset {offset}: {e}")
                break

            if total_count is None:
                soup = BeautifulSoup(html, "html.parser")
                total_count = self._extract_total_count(soup)

            page_cards = BeautifulSoup(html, "html.parser").select("article.article--result")
            if not page_cards:
                break

            batch = self._parse_cards(html, seen_ids)
            listings.extend(batch)

            offset += self.RECORDS_PER_PAGE
            if total_count is not None and offset >= total_count:
                break
            if offset >= 1000:
                break

        logger.info(f"Deloitte USI urllib scraped {len(listings)} listings (total: {total_count}).")
        return listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Deloitte USI Careers Portal...")

        # 1. Primary: curl_cffi with bounded concurrent pagination
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Deloitte USI via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Deloitte USI: {e}")

        # 2. Fallback: urllib
        try:
            logger.info("Attempting Deloitte USI scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Deloitte USI via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Deloitte USI: {e}")

        return []
