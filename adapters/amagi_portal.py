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


class AmagiPortalAdapter(BaseJobAdapter):
    """
    Adapter for Amagi Careers Portal (backed by MyNextHire).
    Target URL: https://www.amagi.com/careers/open-roles

    Network & Platform Architecture:
      - The careers page embeds MyNextHire (`https://amagi.mynexthire.com/employer/jobs/careers`).
      - Primary Endpoint: POST `https://amagi.mynexthire.com/employer/careers/reqlist/get`
        with JSON body `{"source": "careers", "code": "", "filterByBuId": -1}` returns all
        open requisitions in `reqDetailsBOList` in a single request.
      - Job Detail URL: `https://www.amagi.com/job-description?src=careers&page=careers&reqId={reqId}`
      - Primary: `curl_cffi` AsyncSession with Chrome impersonation.
      - Fallback: SSL-tolerant `urllib` POST request.
    """

    TARGET_URL = "https://www.amagi.com/careers/open-roles"
    API_URL = "https://amagi.mynexthire.com/employer/careers/reqlist/get"
    BASE_JOB_URL = "https://www.amagi.com/job-description"
    PAYLOAD = {"source": "careers", "code": "", "filterByBuId": -1}

    HEADERS = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://amagi.mynexthire.com",
        "Referer": "https://amagi.mynexthire.com/employer/jobs/careers",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
    }

    @property
    def portal_id(self) -> str:
        return "amagi_careers"

    @property
    def portal_name(self) -> str:
        return "Amagi Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _parse_jobs(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for job in jobs:
            if not isinstance(job, dict):
                continue

            req_id = str(job.get("reqId") or "").strip()
            title = self._clean_text(job.get("reqTitle") or job.get("designation"))
            if not req_id or not title or req_id in seen_ids:
                continue

            seen_ids.add(req_id)

            raw_loc = self._clean_text(job.get("location") or job.get("locationAddress"))
            loc_groups = [str(g).lower() for g in (job.get("locationGroup") or []) if g]
            if not raw_loc:
                location = "India" if "india" in loc_groups else "Multiple Locations"
            elif "india" in loc_groups and "india" not in raw_loc.lower():
                location = f"{raw_loc}, India"
            else:
                location = raw_loc

            link = f"{self.BASE_JOB_URL}?src=careers&page=careers&reqId={req_id}"

            listings.append(
                JobListing(
                    jobid=req_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )
        return listings

    async def _scrape_curl(self) -> List[JobListing]:
        async with AsyncSession(impersonate="chrome124", timeout=30) as session:
            resp = await session.post(self.API_URL, json=self.PAYLOAD, headers=self.HEADERS)
            if resp.status_code != 200:
                logger.warning(f"Amagi MyNextHire API returned HTTP {resp.status_code}")
                return []
            data = resp.json() or {}
            jobs = data.get("reqDetailsBOList") or []
            return self._parse_jobs(jobs, set())

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        body = json.dumps(self.PAYLOAD).encode("utf-8")
        req = urllib.request.Request(self.API_URL, data=body, headers=self.HEADERS)
        with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
            if response.status != 200:
                logger.warning(f"Amagi urllib fallback returned HTTP {response.status}")
                return []
            data = json.loads(response.read().decode("utf-8")) or {}
            jobs = data.get("reqDetailsBOList") or []
            return self._parse_jobs(jobs, set())

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Amagi Careers Portal...")

        # 1. Primary: curl_cffi on MyNextHire reqlist API
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Amagi via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Amagi: {e}")

        # 2. Fallback: urllib on MyNextHire reqlist API
        try:
            logger.info("Attempting Amagi scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Amagi via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Amagi: {e}")

        return []
