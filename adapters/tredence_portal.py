import asyncio
import json
import logging
import ssl
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Set

from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class TredencePortalAdapter(BaseJobAdapter):
    """
    Adapter for Tredence Careers Portal (hosted on RippleHire).
    Target URL: https://tredence.ripplehire.com/candidate/?token=rzuz0vttMaz0VxxVzDiY&source=CAREERSITE#list/location=Bangalore%2BGurgaon%2BKolkata%2BPune

    Search Criteria:
      - Locations: Bangalore, Gurgaon, Kolkata, Pune (location=Bangalore+Gurgaon+Kolkata+Pune)
      - Search wildcard: "*:*" (required by RippleHire Solr backend)

    Network & Platform Architecture:
      - Platform: RippleHire ATS Candidate Portal
      - Primary Endpoint: POST `https://tredence.ripplehire.com/candidate/candidatejobsearch`
      - Primary: `curl_cffi` AsyncSession with Chrome impersonation
      - Fallback: SSL-tolerant `urllib` POST requests
    """

    TARGET_URL = (
        "https://tredence.ripplehire.com/candidate/"
        "?token=rzuz0vttMaz0VxxVzDiY&source=CAREERSITE"
        "#list/location=Bangalore%2BGurgaon%2BKolkata%2BPune"
    )
    BASE_URL = "https://tredence.ripplehire.com"
    API_URL = "https://tredence.ripplehire.com/candidate/candidatejobsearch"

    TOKEN = "rzuz0vttMaz0VxxVzDiY"
    SOURCE = "CAREERSITE"
    LOCATION_FILTER = "Bangalore+Gurgaon+Kolkata+Pune"
    SEARCH_WILDCARD = "*:*"
    PAGE_SIZE = 50
    MAX_PAGES = 10

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": TARGET_URL,
        "Origin": BASE_URL,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    }

    @property
    def portal_id(self) -> str:
        return "tredence_careers"

    @property
    def portal_name(self) -> str:
        return "Tredence Careers Portal"

    def _normalize_location(self, raw_loc: str) -> str:
        loc = (raw_loc or "").strip()
        if not loc:
            return "India"
        if "india" not in loc.lower():
            return f"{loc}, India"
        return loc

    def _build_payload(self, page_idx: int) -> Dict[str, str]:
        params = {
            "page": page_idx,
            "search": self.SEARCH_WILDCARD,
            "token": self.TOKEN,
            "source": self.SOURCE,
            "pagesize": self.PAGE_SIZE,
            "location": self.LOCATION_FILTER,
        }
        return {
            "careerSiteUrlParams": json.dumps(params),
            "lang": "en",
        }

    def _parse_job_items(self, job_list: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for j in job_list:
            if not isinstance(j, dict):
                continue

            job_seq = str(j.get("jobSeq") or j.get("jobId") or j.get("jobCode") or "").strip()
            title = (j.get("jobTitle") or "").strip()
            if not job_seq or not title or job_seq in seen_ids:
                continue

            seen_ids.add(job_seq)
            raw_loc = (j.get("locations") or j.get("jobLocation") or "India").strip()
            location = self._normalize_location(raw_loc)
            link = (
                f"{self.BASE_URL}/candidate/?token={self.TOKEN}&source={self.SOURCE}#detail/job/{job_seq}"
            )

            listings.append(
                JobListing(
                    jobid=job_seq,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )
        return listings

    async def _scrape_curl(self) -> List[JobListing]:
        all_listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        async with AsyncSession(impersonate="chrome124", timeout=30) as session:
            for page_idx in range(self.MAX_PAGES):
                payload = self._build_payload(page_idx)
                response = await session.post(self.API_URL, data=payload, headers=self.HEADERS)
                if response.status_code != 200:
                    logger.warning(
                        f"[{self.portal_id}] candidatejobsearch returned HTTP {response.status_code} on page {page_idx}"
                    )
                    break

                data = response.json()
                job_list = data.get("jobVoList", [])
                total_count = data.get("totalJobCount", 0)
                if not job_list:
                    break

                all_listings.extend(self._parse_job_items(job_list, seen_ids))

                if total_count and len(seen_ids) >= total_count:
                    break
                if len(job_list) < self.PAGE_SIZE:
                    break

                await asyncio.sleep(0.2)

        logger.info(f"[{self.portal_id}] curl_cffi scraped {len(all_listings)} listings.")
        return all_listings

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        all_listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        for page_idx in range(self.MAX_PAGES):
            encoded_data = urllib.parse.urlencode(self._build_payload(page_idx)).encode("utf-8")
            req = urllib.request.Request(self.API_URL, data=encoded_data, headers=self.HEADERS)
            with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                if response.status != 200:
                    logger.warning(
                        f"[{self.portal_id}] urllib returned HTTP {response.status} on page {page_idx}"
                    )
                    break
                data = json.loads(response.read().decode("utf-8"))

            job_list = data.get("jobVoList", [])
            total_count = data.get("totalJobCount", 0)
            if not job_list:
                break

            all_listings.extend(self._parse_job_items(job_list, seen_ids))

            if total_count and len(seen_ids) >= total_count:
                break
            if len(job_list) < self.PAGE_SIZE:
                break

        logger.info(f"[{self.portal_id}] urllib scraped {len(all_listings)} listings.")
        return all_listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Tredence Careers Portal...")

        # 1. Primary: curl_cffi on RippleHire candidatejobsearch API
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Tredence via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Tredence: {e}")

        # 2. Fallback: urllib on RippleHire candidatejobsearch API
        try:
            logger.info("Attempting Tredence scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Tredence via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Tredence: {e}")

        return []
