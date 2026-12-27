import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class LowesPortalAdapter(BaseJobAdapter):
    """
    Adapter for Lowe's India Careers Portal (Phenom People platform).
    Target URL: https://talent.lowes.com/in/en/search-results

    Filter Criteria:
      - Category = "Technology"

    Network & Platform Architecture:
      - Platform: Phenom People
      - Step 1 (Session warmup): GET `https://talent.lowes.com/in/en/search-results`
        to establish cookies and dynamically extract `pageId` (fallback `"page16"`).
      - Step 2 (Filtered job fetch): POST `https://talent.lowes.com/widgets`
        with `ddoKey: "refineSearch"` and `selected_fields: {"category": ["Technology"]}`,
        paginating via `from` / `size` until `totalHits` is reached.
      - Job Detail URL: `https://talent.lowes.com/in/en/job/{reqId}`
    """

    TARGET_URL = "https://talent.lowes.com/in/en/search-results"
    BASE_URL = "https://talent.lowes.com"
    WIDGETS_URL = f"{BASE_URL}/widgets"
    BASE_JOB_URL = f"{BASE_URL}/in/en/job"

    SELECTED_FIELDS = {
        "category": ["Technology"],
    }
    DEFAULT_PAGE_ID = "page16"
    PAGE_SIZE = 50
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "lowes_careers"

    @property
    def portal_name(self) -> str:
        return "Lowe's India Careers Portal"

    def _parse_job_items(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for j in jobs:
            if not isinstance(j, dict):
                continue

            job_id = str(j.get("reqId") or j.get("jobId") or j.get("jobSeqNo") or "").strip()
            title = str(j.get("title") or "").strip()

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)

            loc = str(j.get("cityStateCountry") or "").strip()
            if not loc:
                city = str(j.get("city") or "").strip()
                state = str(j.get("state") or "").strip()
                country = str(j.get("country") or "").strip() or "India"
                loc_parts = [p for p in [city, state, country] if p]
                loc = ", ".join(loc_parts) if loc_parts else "India"

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=f"{self.BASE_JOB_URL}/{job_id}",
                    location=loc,
                )
            )
        return listings

    def _build_payload(self, page_id: str, offset: int) -> Dict[str, Any]:
        return {
            "lang": "en_in",
            "deviceType": "desktop",
            "country": "in",
            "pageName": "search-results",
            "ddoKey": "refineSearch",
            "sortBy": "",
            "subsearch": "",
            "from": offset,
            "jobs": True,
            "counts": True,
            "all_fields": ["category", "country", "state", "city", "type", "location"],
            "size": self.PAGE_SIZE,
            "clearAll": False,
            "jdsource": "facets",
            "isSliderEnable": False,
            "pageId": page_id,
            "siteType": "external",
            "keywords": "",
            "global": True,
            "selected_fields": self.SELECTED_FIELDS,
            "locationData": {},
        }

    async def scrape(self) -> List[JobListing]:
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                html_headers = {
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                }
                warmup = await session.get(self.TARGET_URL, headers=html_headers, timeout=25)
                page_id = self.DEFAULT_PAGE_ID
                if warmup.status_code == 200:
                    m = re.search(r'"pageId"\s*:\s*"([^"]+)"', warmup.text)
                    if m:
                        page_id = m.group(1)

                api_headers = {
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Content-Type": "application/json",
                    "Origin": self.BASE_URL,
                    "Referer": self.TARGET_URL,
                }

                for page_idx in range(self.MAX_PAGES):
                    offset = page_idx * self.PAGE_SIZE
                    payload = self._build_payload(page_id, offset)
                    resp = await session.post(self.WIDGETS_URL, json=payload, headers=api_headers, timeout=25)
                    if resp.status_code != 200:
                        logger.warning(f"Lowe's /widgets API returned HTTP {resp.status_code} at offset {offset}")
                        break

                    refine = resp.json().get("refineSearch") or {}
                    jobs = (refine.get("data") or {}).get("jobs") or []
                    if not isinstance(jobs, list) or not jobs:
                        break

                    parsed = self._parse_job_items(jobs, seen_ids)
                    listings.extend(parsed)

                    total_hits = refine.get("totalHits")
                    if isinstance(total_hits, int) and offset + len(jobs) >= total_hits:
                        break
                    if len(jobs) < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished Lowe's India Careers API scrape. Found {len(listings)} listings for Category 'Technology'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Lowe's India Careers portal: {e}", exc_info=True)
            return listings
