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


class FidelityPortalAdapter(BaseJobAdapter):
    """
    Adapter for Fidelity Careers India Portal.
    Target URL: https://jobs.fidelity.com/in/jobs/?search=&team=Technology&pagesize=20&origin=filtered#results

    Filters:
      - Country site: India (`/in/jobs/`)
      - Team: Technology (`team=Technology`)
    """

    TARGET_URL = (
        "https://jobs.fidelity.com/in/jobs/"
        "?search=&team=Technology&pagesize=20&origin=filtered#results"
    )
    BASE_URL = "https://jobs.fidelity.com"
    SEARCH_URL = "https://jobs.fidelity.com/in/jobs/"
    PAGE_SIZE = 20
    MAX_PAGES = 20

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://jobs.fidelity.com/in/jobs/",
    }

    @property
    def portal_id(self) -> str:
        return "fidelity_careers"

    @property
    def portal_name(self) -> str:
        return "Fidelity Careers Portal (India)"

    def _build_page_url(self, page: int) -> str:
        return (
            f"{self.SEARCH_URL}?search=&team=Technology"
            f"&pagesize={self.PAGE_SIZE}&origin=filtered&page={page}"
        )

    def _extract_total_count(self, soup: BeautifulSoup) -> Optional[int]:
        count_el = soup.select_one("[class*='count']")
        if count_el:
            m = re.search(r"(\d[\d,]*)\s*(?:open\s*)?(?:roles?|jobs?|results?)", count_el.get_text(" ", strip=True), re.I)
            if m:
                return int(m.group(1).replace(",", ""))
        return None

    def _extract_location(self, card: BeautifulSoup) -> str:
        for li in card.select("ul.job-meta li.list-inline-item"):
            classes = li.get("class") or []
            if "work-pattern" in classes:
                continue
            # First metadata item holds nested <span> tags for team and posted date
            if li.find("span"):
                continue
            loc = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
            if loc:
                if "india" not in loc.lower():
                    return f"{loc}, India"
                return loc
        return "India"

    def _parse_cards(self, html: str, seen_ids: Set[str]) -> tuple:
        soup = BeautifulSoup(html, "html.parser")
        total_count = self._extract_total_count(soup)
        cards = soup.select("div.card-job")
        listings: List[JobListing] = []

        for card in cards:
            title_el = card.select_one("h2.card-title a, a.js-view-job")
            if not title_el:
                continue

            title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
            href = (title_el.get("href") or "").strip()
            if not title or not href:
                continue

            job_id = str(card.get("data-id") or "").strip()
            if not job_id:
                m = re.search(r"/jobs/(\d+)", href)
                job_id = m.group(1) if m else href.rstrip("/").split("/")[-1]

            if not job_id or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            location = self._extract_location(card)
            link = href if href.startswith("http") else f"{self.BASE_URL}{href}"

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )

        return listings, len(cards), total_count

    async def _scrape_curl(self) -> List[JobListing]:
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_count: Optional[int] = None

        async with AsyncSession(impersonate="chrome124", headers=self.HEADERS, timeout=30) as session:
            for page in range(1, self.MAX_PAGES + 1):
                resp = await session.get(self._build_page_url(page))
                if resp.status_code != 200:
                    logger.warning(f"Fidelity careers returned HTTP {resp.status_code} on page {page}")
                    break

                batch, raw_count, page_total = self._parse_cards(resp.text, seen_ids)
                if total_count is None and page_total is not None:
                    total_count = page_total

                if raw_count == 0:
                    break

                listings.extend(batch)

                if total_count is not None and len(seen_ids) >= total_count:
                    break
                if raw_count < self.PAGE_SIZE:
                    break

        logger.info(f"Fidelity curl_cffi scraped {len(listings)} listings (total: {total_count}).")
        return listings

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_count: Optional[int] = None

        for page in range(1, self.MAX_PAGES + 1):
            req = urllib.request.Request(self._build_page_url(page), headers=self.HEADERS)
            with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                if response.status != 200:
                    logger.warning(f"Fidelity urllib fallback returned HTTP {response.status} on page {page}")
                    break
                html = response.read().decode("utf-8", errors="ignore")

            batch, raw_count, page_total = self._parse_cards(html, seen_ids)
            if total_count is None and page_total is not None:
                total_count = page_total

            if raw_count == 0:
                break

            listings.extend(batch)

            if total_count is not None and len(seen_ids) >= total_count:
                break
            if raw_count < self.PAGE_SIZE:
                break

        logger.info(f"Fidelity urllib scraped {len(listings)} listings (total: {total_count}).")
        return listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Fidelity Careers Portal (India)...")

        # 1. Primary: curl_cffi
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Fidelity via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Fidelity: {e}")

        # 2. Fallback: urllib
        try:
            logger.info("Attempting Fidelity scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Fidelity via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Fidelity: {e}")

        return []
