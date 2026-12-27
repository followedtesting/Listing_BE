import asyncio
import json
import logging
import re
import ssl
import urllib.request
from typing import Any, Dict, List, Set

from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class ObserveAIPortalAdapter(BaseJobAdapter):
    """
    Adapter for Observe.AI Careers Portal (backed by Greenhouse).
    Target URL: https://www.observe.ai/careers#open

    Network & Platform Architecture:
      - The careers page embeds Greenhouse via `https://boards.greenhouse.io/embed/job_board/js?for=observeai`.
      - Primary Endpoint: GET `https://boards-api.greenhouse.io/v1/boards/observeai/jobs`
        returns all live openings in a single JSON call.
      - Primary: `curl_cffi` AsyncSession with Chrome impersonation.
      - Fallback: SSL-tolerant `urllib` GET request.
    """

    TARGET_URL = "https://www.observe.ai/careers#open"
    API_URL = "https://boards-api.greenhouse.io/v1/boards/observeai/jobs"
    BASE_JOB_URL = "https://www.observe.ai/position?gh_jid="

    HEADERS = {
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.observe.ai/careers",
    }

    @property
    def portal_id(self) -> str:
        return "observe_ai_careers"

    @property
    def portal_name(self) -> str:
        return "Observe.AI Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _parse_jobs(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for job in jobs:
            if not isinstance(job, dict):
                continue

            job_id = str(job.get("id") or "").strip()
            title = self._clean_text(job.get("title"))
            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            loc_obj = job.get("location") or {}
            location = self._clean_text(loc_obj.get("name")) if isinstance(loc_obj, dict) else ""
            if not location:
                location = "Multiple Locations"

            link = str(job.get("absolute_url") or f"{self.BASE_JOB_URL}{job_id}").strip()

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
        async with AsyncSession(impersonate="chrome124", timeout=25) as session:
            resp = await session.get(self.API_URL, headers=self.HEADERS)
            if resp.status_code != 200:
                logger.warning(f"Observe.AI Greenhouse API returned HTTP {resp.status_code}")
                return []
            jobs = (resp.json() or {}).get("jobs") or []
            return self._parse_jobs(jobs, set())

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        req = urllib.request.Request(self.API_URL, headers=self.HEADERS)
        with urllib.request.urlopen(req, context=ctx, timeout=25) as response:
            if response.status != 200:
                logger.warning(f"Observe.AI urllib fallback returned HTTP {response.status}")
                return []
            data = json.loads(response.read().decode("utf-8"))
            jobs = (data or {}).get("jobs") or []
            return self._parse_jobs(jobs, set())

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Observe.AI Careers Portal...")

        # 1. Primary: curl_cffi on Greenhouse API
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Observe.AI via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Observe.AI: {e}")

        # 2. Fallback: urllib on Greenhouse API
        try:
            logger.info("Attempting Observe.AI scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Observe.AI via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Observe.AI: {e}")

        return []
