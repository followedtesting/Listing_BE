import asyncio
import json
import logging
import ssl
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Set

from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class QualcommPortalAdapter(BaseJobAdapter):
    """
    Adapter for Qualcomm Careers Portal (Eightfold AI / PCSX).
    Target URL: https://careers.qualcomm.com/careers?start=0&location=India&pid=446718146936&sort_by=distance&filter_include_remote=0&filter_include_relocation=0&filter_job_family=software+engineering%2Csoftware+applications+engineering%2Cmachine+learning+engineering

    Filters:
      - Location: India
      - Job Families (repeated `filter_job_family` query parameters in PCSX API):
        - software engineering
        - software applications engineering
        - machine learning engineering
      - Include remote: 0
      - Include relocation: 0
    """

    TARGET_URL = (
        "https://careers.qualcomm.com/careers"
        "?start=0&location=India&sort_by=distance"
        "&filter_include_remote=0&filter_include_relocation=0"
        "&filter_job_family=software+engineering%2Csoftware+applications+engineering%2Cmachine+learning+engineering"
    )
    API_URL = "https://careers.qualcomm.com/api/pcsx/search"
    BASE_URL = "https://careers.qualcomm.com"
    PAGE_SIZE = 10

    JOB_FAMILIES = (
        "software engineering",
        "software applications engineering",
        "machine learning engineering",
    )

    HEADERS = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://careers.qualcomm.com/careers",
    }

    @property
    def portal_id(self) -> str:
        return "qualcomm_careers"

    @property
    def portal_name(self) -> str:
        return "Qualcomm Careers Portal"

    def _build_api_url(self, start: int) -> str:
        params = [
            ("domain", "qualcomm.com"),
            ("query", ""),
            ("location", "India"),
            ("start", str(start)),
            ("sort_by", "distance"),
            ("filter_include_remote", "0"),
            ("filter_include_relocation", "0"),
        ]
        for family in self.JOB_FAMILIES:
            params.append(("filter_job_family", family))
        return f"{self.API_URL}?{urllib.parse.urlencode(params)}"

    def _parse_positions(self, positions: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for pos in positions:
            if not isinstance(pos, dict):
                continue

            job_id = str(pos.get("displayJobId") or pos.get("id") or "").strip()
            title = str(pos.get("name") or "").strip()
            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)

            raw_locs = pos.get("locations") or pos.get("standardizedLocations") or []
            if isinstance(raw_locs, list) and raw_locs:
                location = " | ".join(str(loc).strip() for loc in raw_locs if loc)
            elif pos.get("location"):
                location = str(pos.get("location")).strip()
            else:
                location = "India"

            pos_url = str(pos.get("positionUrl") or "").strip()
            if pos_url.startswith("http"):
                link = pos_url
            elif pos_url:
                link = f"{self.BASE_URL}{pos_url}"
            else:
                raw_id = pos.get("id")
                link = f"{self.BASE_URL}/careers/job/{raw_id}" if raw_id else self.TARGET_URL

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )
        return listings

    async def _scrape_curl(self) -> List[JobListing]:
        seen_ids: Set[str] = set()
        listings: List[JobListing] = []

        async with AsyncSession(impersonate="chrome124", timeout=30) as session:
            resp = await session.get(self._build_api_url(0), headers=self.HEADERS)
            if resp.status_code != 200:
                logger.warning(f"Qualcomm PCSX API returned HTTP {resp.status_code} at start=0")
                return []

            data = (resp.json() or {}).get("data") or {}
            total_count: Optional[int] = data.get("count")
            first_positions = data.get("positions") or []
            if not first_positions:
                return []

            listings.extend(self._parse_positions(first_positions, seen_ids))
            logger.info(f"Qualcomm total search results reported: {total_count}")

            if total_count is None:
                start = self.PAGE_SIZE
                while start < 1000:
                    r = await session.get(self._build_api_url(start), headers=self.HEADERS)
                    if r.status_code != 200:
                        break
                    pos = ((r.json() or {}).get("data") or {}).get("positions") or []
                    if not pos:
                        break
                    listings.extend(self._parse_positions(pos, seen_ids))
                    start += self.PAGE_SIZE
                return listings

            offsets = list(range(self.PAGE_SIZE, int(total_count), self.PAGE_SIZE))
            if offsets:
                sem = asyncio.Semaphore(4)

                async def fetch_page(start: int) -> List[Dict[str, Any]]:
                    url = self._build_api_url(start)
                    async with sem:
                        for attempt in range(2):
                            try:
                                r = await session.get(url, headers=self.HEADERS)
                                if r.status_code == 200:
                                    return ((r.json() or {}).get("data") or {}).get("positions") or []
                                logger.warning(f"Qualcomm API HTTP {r.status_code} at start={start}")
                            except Exception as e:
                                if attempt == 0:
                                    await asyncio.sleep(0.5)
                                else:
                                    logger.warning(f"Error fetching Qualcomm start={start}: {e}")
                    return []

                batches = await asyncio.gather(*[fetch_page(start) for start in offsets])
                for pos_batch in batches:
                    if pos_batch:
                        listings.extend(self._parse_positions(pos_batch, seen_ids))

        logger.info(f"Qualcomm curl_cffi scraped {len(listings)} listings (total: {total_count}).")
        return listings

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        seen_ids: Set[str] = set()
        listings: List[JobListing] = []
        start = 0
        total_count: Optional[int] = None

        while True:
            req = urllib.request.Request(self._build_api_url(start), headers=self.HEADERS)
            with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                if response.status != 200:
                    logger.warning(f"Qualcomm urllib fallback returned HTTP {response.status} at start={start}")
                    break
                data = (json.loads(response.read().decode("utf-8")) or {}).get("data") or {}

            if total_count is None and data.get("count") is not None:
                total_count = int(data["count"])

            positions = data.get("positions") or []
            if not positions:
                break

            listings.extend(self._parse_positions(positions, seen_ids))
            start += self.PAGE_SIZE
            if total_count is not None and start >= total_count:
                break
            if start >= 1000:
                break

        logger.info(f"Qualcomm urllib scraped {len(listings)} listings (total: {total_count}).")
        return listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Qualcomm Careers Portal...")

        # 1. Primary: curl_cffi with bounded concurrent pagination
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Qualcomm via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Qualcomm: {e}")

        # 2. Fallback: urllib
        try:
            logger.info("Attempting Qualcomm scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Qualcomm via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Qualcomm: {e}")

        return []
