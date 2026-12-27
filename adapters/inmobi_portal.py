import asyncio
import json
import logging
import re
import ssl
import urllib.request
from typing import Any, Dict, List, Set

from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class InMobiPortalAdapter(BaseJobAdapter):
    """
    Adapter for InMobi Careers Portal.
    Target URL: https://www.inmobi.com/company/careers?country=india

    Network & Platform Architecture:
      - The Next.js careers page embeds all live openings in `__NEXT_DATA__` under
        `props.pageProps.allCareersData[0].jobArr`, including exact `jobCountry` tags.
      - Individual postings are hosted on Greenhouse:
        `https://job-boards.greenhouse.io/inmobi/jobs/{jobId}`
      - Primary: `curl_cffi` AsyncSession parsing `__NEXT_DATA__` (filtered to `India`).
      - Fallback 1: SSL-tolerant `urllib` fetching `__NEXT_DATA__`.
      - Fallback 2: Greenhouse public API (`boards-api.greenhouse.io/v1/boards/inmobi/jobs`).
    """

    TARGET_URL = "https://www.inmobi.com/company/careers?country=india"
    GREENHOUSE_API_URL = "https://boards-api.greenhouse.io/v1/boards/inmobi/jobs"
    BASE_JOB_URL = "https://job-boards.greenhouse.io/inmobi/jobs"

    INDIA_LOCATION_KEYWORDS = (
        "india",
        "bangalore",
        "bengaluru",
        "mumbai",
        "delhi",
        "gurgaon",
        "gurugram",
        "noida",
        "hyderabad",
        "pune",
        "chennai",
        "kolkata",
        "ahmedabad",
        "jaipur",
        "kochi",
        "chandigarh",
    )

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    @property
    def portal_id(self) -> str:
        return "inmobi_careers"

    @property
    def portal_name(self) -> str:
        return "InMobi Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _format_india_location(self, raw_loc: str) -> str:
        loc = self._clean_text(raw_loc)
        if not loc:
            return "India"
        if "india" not in loc.lower():
            return f"{loc}, India"
        return loc

    def _parse_next_data(self, html: str) -> List[JobListing]:
        soup = BeautifulSoup(html, "html.parser")
        script_tag = soup.find("script", id="__NEXT_DATA__")
        if not script_tag or not script_tag.string:
            return []

        data = json.loads(script_tag.string)
        careers_blocks = ((data.get("props") or {}).get("pageProps") or {}).get("allCareersData") or []
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        for block in careers_blocks:
            if not isinstance(block, dict):
                continue
            for job in block.get("jobArr") or []:
                if not isinstance(job, dict):
                    continue

                countries = [str(c).strip().lower() for c in (job.get("jobCountry") or []) if c]
                raw_loc = self._clean_text(job.get("jobLocation"))
                is_india = "india" in countries or any(
                    kw in raw_loc.lower() for kw in self.INDIA_LOCATION_KEYWORDS
                )
                if not is_india:
                    continue

                job_id = str(job.get("jobId") or "").strip()
                title = self._clean_text(job.get("jobTitle"))
                if not job_id or not title or job_id in seen_ids:
                    continue

                seen_ids.add(job_id)
                location = self._format_india_location(raw_loc)
                link = f"{self.BASE_JOB_URL}/{job_id}"

                listings.append(
                    JobListing(
                        jobid=job_id,
                        role_name=title,
                        job_listing_link=link,
                        location=location,
                    )
                )

        return listings

    def _parse_greenhouse_jobs(self, jobs: List[Dict[str, Any]]) -> List[JobListing]:
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        for job in jobs:
            if not isinstance(job, dict):
                continue

            loc_obj = job.get("location") or {}
            raw_loc = self._clean_text(loc_obj.get("name")) if isinstance(loc_obj, dict) else ""
            if not any(kw in raw_loc.lower() for kw in self.INDIA_LOCATION_KEYWORDS):
                continue

            job_id = str(job.get("id") or "").strip()
            title = self._clean_text(job.get("title"))
            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            location = self._format_india_location(raw_loc)
            link = str(job.get("absolute_url") or f"{self.BASE_JOB_URL}/{job_id}").strip()

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )

        return listings

    async def _scrape_curl_next_data(self) -> List[JobListing]:
        async with AsyncSession(impersonate="chrome124", headers=self.HEADERS, timeout=30) as session:
            resp = await session.get(self.TARGET_URL)
            if resp.status_code != 200:
                logger.warning(f"InMobi careers page returned HTTP {resp.status_code}")
                return []
            return self._parse_next_data(resp.text)

    def _scrape_urllib_next_data(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        req = urllib.request.Request(self.TARGET_URL, headers=self.HEADERS)
        with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
            if response.status != 200:
                logger.warning(f"InMobi urllib fallback returned HTTP {response.status}")
                return []
            html = response.read().decode("utf-8", errors="ignore")
            return self._parse_next_data(html)

    async def _scrape_greenhouse_api(self) -> List[JobListing]:
        async with AsyncSession(impersonate="chrome124", timeout=25) as session:
            resp = await session.get(self.GREENHOUSE_API_URL, headers={"Accept": "application/json"})
            if resp.status_code != 200:
                logger.warning(f"InMobi Greenhouse API returned HTTP {resp.status_code}")
                return []
            jobs = (resp.json() or {}).get("jobs") or []
            return self._parse_greenhouse_jobs(jobs)

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from InMobi Careers Portal...")

        # 1. Primary: curl_cffi parsing __NEXT_DATA__ (exact match for ?country=india)
        try:
            listings = await self._scrape_curl_next_data()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} India jobs from InMobi via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi __NEXT_DATA__ scrape failed for InMobi: {e}")

        # 2. Fallback 1: urllib parsing __NEXT_DATA__
        try:
            logger.info("Attempting InMobi scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib_next_data)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} India jobs from InMobi via urllib")
                return listings
        except Exception as e:
            logger.warning(f"urllib __NEXT_DATA__ fallback failed for InMobi: {e}")

        # 3. Fallback 2: Greenhouse board API
        try:
            logger.info("Attempting InMobi scrape via Greenhouse API fallback...")
            listings = await self._scrape_greenhouse_api()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} India jobs from InMobi via Greenhouse API")
                return listings
        except Exception as e:
            logger.error(f"Greenhouse API fallback failed for InMobi: {e}")

        return []
