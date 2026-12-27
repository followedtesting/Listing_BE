import json
import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class ImpetusPortalAdapter(BaseJobAdapter):
    """
    Adapter for Impetus Technologies Careers Portal (hosted on Zwayam / openings.co).
    Target URL: https://impetus.openings.co/impetus/#!/

    Filter Criteria:
      - Country = "India" (`facetSelectionString: {"Country": ["India"]}`)

    Network & Platform Architecture:
      - Platform: Angular SPA backed by Zwayam public search API (`https://public.zwayam.com`)
      - Primary Endpoint: POST `https://public.zwayam.com/jobs/search`
        with form fields:
          - `filterCri`: JSON string with `paginationStartNo`, `selectedCall: "sort"`,
            `sortCriteria: {"name": "modifiedDate", "isAscending": false}`,
            `anyOfTheseWords: ""`, and `facetSelectionString: {"Country": ["India"]}`.
          - `domain`: `"impetus.openings.co"`
          - `companyId`: `"MTUxNjY="` (base64-encoded tenant ID `15166`, required by Zwayam)
      - Pagination: Offset-based via `paginationStartNo`, stopping when `hasMoreData`
        is `False` or `totalCount` is reached.
      - Job Detail URL: `https://impetus.openings.co/impetus/jobview/{jobUrl}`
    """

    API_URL = "https://public.zwayam.com/jobs/search"
    CAREER_SITE_URL = "https://impetus.openings.co/impetus/"
    JOB_VIEW_BASE = "https://impetus.openings.co/impetus/jobview"

    DOMAIN = "impetus.openings.co"
    COMPANY_ID = "MTUxNjY="
    TARGET_COUNTRY = "India"
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "impetus_careers"

    @property
    def portal_name(self) -> str:
        return "Impetus Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _normalize_location(self, src: Dict[str, Any]) -> str:
        raw_loc = str(src.get("location") or src.get("city") or "").strip()
        if not raw_loc:
            return self.TARGET_COUNTRY
        parts = [self._clean_text(p) for p in raw_loc.split(";") if self._clean_text(p)]
        if parts:
            joined = " | ".join(dict.fromkeys(parts))
            if self.TARGET_COUNTRY.lower() not in joined.lower():
                return f"{joined}, {self.TARGET_COUNTRY}"
            return joined
        return self.TARGET_COUNTRY

    def _parse_hits(self, hits: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            src = hit.get("_source") or hit
            if not isinstance(src, dict):
                continue

            job_id = str(src.get("id") or src.get("referenceNumber") or src.get("jobUrl") or "").strip()
            title = self._clean_text(src.get("jobTitle"))

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            job_url_slug = str(src.get("jobUrl") or "").strip()
            link = f"{self.JOB_VIEW_BASE}/{job_url_slug}" if job_url_slug else self.CAREER_SITE_URL
            location = self._normalize_location(src)

            listings.append(
                JobListing(
                    jobid=job_id,
                    role_name=title,
                    job_listing_link=link,
                    location=location,
                )
            )
        return listings

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": "https://impetus.openings.co",
            "Referer": self.CAREER_SITE_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        pagination_start = 0

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for _ in range(self.MAX_PAGES):
                    filter_criteria = {
                        "paginationStartNo": pagination_start,
                        "selectedCall": "sort",
                        "sortCriteria": {"name": "modifiedDate", "isAscending": False},
                        "anyOfTheseWords": "",
                        "facetSelectionString": {"Country": [self.TARGET_COUNTRY]},
                    }
                    form_data = {
                        "filterCri": json.dumps(filter_criteria),
                        "domain": self.DOMAIN,
                        "companyId": self.COMPANY_ID,
                    }

                    resp = await session.post(self.API_URL, data=form_data, headers=headers, timeout=20)
                    if resp.status_code != 200:
                        logger.warning(
                            f"Impetus Zwayam API returned HTTP {resp.status_code} on offset {pagination_start}"
                        )
                        break

                    payload = resp.json()
                    if payload.get("code") != 200:
                        logger.warning(
                            f"Impetus Zwayam API error code={payload.get('code')} message={payload.get('message')}"
                        )
                        break

                    data_obj = payload.get("data") or {}
                    hits = data_obj.get("data") or []
                    if not isinstance(hits, list) or not hits:
                        break

                    parsed = self._parse_hits(hits, seen_ids)
                    listings.extend(parsed)

                    pagination_start += len(hits)
                    has_more = data_obj.get("hasMoreData")
                    total_count = data_obj.get("totalCount")

                    if has_more is False:
                        break
                    if isinstance(total_count, int) and pagination_start >= total_count:
                        break

            logger.info(
                f"Finished Impetus Careers API scrape. Found {len(listings)} listings for Country '{self.TARGET_COUNTRY}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Impetus Careers portal: {e}", exc_info=True)
            return listings
