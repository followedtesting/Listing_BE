import json
import logging
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class InfoEdgePortalAdapter(BaseJobAdapter):
    """
    Adapter for Info Edge Careers Portal (hosted on Zwayam).
    Target URL: https://careers.infoedge.com/infoedge/jobslist

    Search Criteria:
      - Keyword search: "Software" (`anyOfTheseWords: "Software"`)

    Network & Platform Architecture:
      - Platform: Angular SPA backed by Zwayam public search API (`https://public.zwayam.com`)
      - Primary Endpoint: POST `https://public.zwayam.com/jobs/search`
        with form fields:
          - `filterCri`: JSON string with `paginationStartNo`, `selectedCall: "sort"`,
            `sortCriteria: {"name": "modifiedDate", "isAscending": false}`,
            and `anyOfTheseWords: "Software"`.
          - `domain`: `"careers.infoedge.com"`
          - `companyId`: `"MTU1Nzg="` (base64-encoded tenant ID `15578`, required by Zwayam)
      - Pagination: Offset-based via `paginationStartNo` (12 items per page), stopping
        when `hasMoreData` is `False` or `totalCount` is reached.
      - Job Detail URL: `https://careers.infoedge.com/infoedge/jobview/{jobUrl}`
    """

    API_URL = "https://public.zwayam.com/jobs/search"
    CAREER_SITE_URL = "https://careers.infoedge.com/infoedge/jobslist"
    JOB_VIEW_BASE = "https://careers.infoedge.com/infoedge/jobview"

    DOMAIN = "careers.infoedge.com"
    COMPANY_ID = "MTU1Nzg="
    SEARCH_KEYWORD = "Software"
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "infoedge_careers"

    @property
    def portal_name(self) -> str:
        return "Info Edge Careers Portal"

    def _normalize_location(self, src: Dict[str, Any]) -> str:
        raw_loc = str(src.get("location") or src.get("city") or "").strip()
        if not raw_loc:
            return "India"
        if "india" not in raw_loc.lower():
            return f"{raw_loc}, India"
        return raw_loc

    def _parse_hits(self, hits: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            src = hit.get("_source") or hit
            if not isinstance(src, dict):
                continue

            job_id = str(src.get("id") or src.get("referenceNumber") or src.get("jobUrl") or "").strip()
            title = str(src.get("jobTitle") or "").strip()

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
            "Origin": "https://careers.infoedge.com",
            "Referer": self.CAREER_SITE_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        pagination_start = 0

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for page_idx in range(self.MAX_PAGES):
                    filter_criteria = {
                        "paginationStartNo": pagination_start,
                        "selectedCall": "sort",
                        "sortCriteria": {"name": "modifiedDate", "isAscending": False},
                        "anyOfTheseWords": self.SEARCH_KEYWORD,
                    }
                    form_data = {
                        "filterCri": json.dumps(filter_criteria),
                        "domain": self.DOMAIN,
                        "companyId": self.COMPANY_ID,
                    }

                    resp = await session.post(self.API_URL, data=form_data, headers=headers, timeout=20)
                    if resp.status_code != 200:
                        logger.warning(f"Info Edge Zwayam API returned HTTP {resp.status_code} on offset {pagination_start}")
                        break

                    payload = resp.json()
                    if payload.get("code") != 200:
                        logger.warning(
                            f"Info Edge Zwayam API error code={payload.get('code')} message={payload.get('message')}"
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
                f"Finished Info Edge Careers API scrape. Found {len(listings)} listings for keyword '{self.SEARCH_KEYWORD}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Info Edge Careers portal: {e}", exc_info=True)
            return listings
