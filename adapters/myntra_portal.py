import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class MyntraPortalAdapter(BaseJobAdapter):
    """
    Adapter for Myntra Careers Portal (Flutter Web SPA backed by Spire2Grow / iExchange API).
    Target URL: https://jobs.myntra.com/jobs

    Filter Criteria:
      - Department = "Technology" (`jobGroup=technology`)

    Network & Platform Architecture:
      - `https://jobs.myntra.com/jobs` is a Flutter Web app (`main.dart.js` is ~14MB),
        so querying the underlying REST API directly is far faster and more reliable.
      - Step 1 (Workspace ID): GET `https://io.spire2grow.com/ies/v1/p/workspaceId?domain=jobs.myntra.com`
        (returns `"MYNTRA-93as3"`, used as fallback).
      - Step 2 (Filtered job search):
        GET `https://io.spire2grow.com/ies/v1/p/requisition/_search`
        with header `workspaceId: MYNTRA-93as3` and query params:
          - `page={n}` (1-based)
          - `size=100`
          - `selectedSortOrder=desc`
          - `selectedSortField=postedOn`
          - `jobGroup=technology`
      - Job Detail URL: `https://jobs.myntra.com/jobs/{id}`
    """

    BASE_URL = "https://jobs.myntra.com"
    API_BASE = "https://io.spire2grow.com/ies/v1/p"
    WORKSPACE_ID_URL = f"{API_BASE}/workspaceId?domain=jobs.myntra.com"
    SEARCH_API_URL = f"{API_BASE}/requisition/_search"

    DEFAULT_WORKSPACE_ID = "MYNTRA-93as3"
    TARGET_JOB_GROUP = "technology"
    PAGE_SIZE = 100
    MAX_PAGES = 10

    @property
    def portal_id(self) -> str:
        return "myntra_careers"

    @property
    def portal_name(self) -> str:
        return "Myntra Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _format_location(self, entity: Dict[str, Any]) -> str:
        locs = entity.get("jobLocation") or []
        parts: List[str] = []
        if isinstance(locs, list):
            for loc in locs:
                if not isinstance(loc, dict):
                    continue
                fq = self._clean_text(loc.get("fqLocationName"))
                if fq:
                    if fq not in parts:
                        parts.append(fq)
                else:
                    city = self._clean_text(loc.get("city"))
                    state = self._clean_text(loc.get("state"))
                    country = self._clean_text(loc.get("country")) or "India"
                    joined = ", ".join(p for p in (city, state, country) if p)
                    if joined and joined not in parts:
                        parts.append(joined)
        return " | ".join(parts) if parts else "Bengaluru, Karnataka, India"

    async def _resolve_workspace_id(self, session: AsyncSession, headers: Dict[str, str]) -> str:
        try:
            resp = await session.get(self.WORKSPACE_ID_URL, headers=headers, timeout=15)
            if resp.status_code == 200:
                ws = resp.text.strip().strip('"')
                if ws:
                    return ws
        except Exception as e:
            logger.warning(f"Failed to resolve Myntra workspaceId dynamically: {e}")
        return self.DEFAULT_WORKSPACE_ID

    def _parse_entities(self, entities: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for entity in entities:
            if not isinstance(entity, dict):
                continue

            internal_id = str(entity.get("id") or "").strip()
            display_id = str(entity.get("displayId") or "").strip()
            title = self._clean_text(entity.get("jobTitle"))

            job_id = display_id or internal_id
            if job_id in seen_ids and internal_id:
                job_id = internal_id

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            link_id = internal_id or display_id
            link = f"{self.BASE_URL}/jobs/{link_id}" if link_id else f"{self.BASE_URL}/jobs"
            location = self._format_location(entity)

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
        base_headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_jobs = None

        try:
            async with AsyncSession(impersonate="chrome") as session:
                workspace_id = await self._resolve_workspace_id(session, base_headers)
                headers = {**base_headers, "workspaceId": workspace_id}

                for page in range(1, self.MAX_PAGES + 1):
                    params = {
                        "page": page,
                        "size": self.PAGE_SIZE,
                        "selectedSortOrder": "desc",
                        "selectedSortField": "postedOn",
                        "jobGroup": self.TARGET_JOB_GROUP,
                    }
                    resp = await session.get(self.SEARCH_API_URL, params=params, headers=headers, timeout=20)
                    if resp.status_code != 200:
                        logger.warning(f"Myntra spire2grow API returned HTTP {resp.status_code} on page {page}")
                        break

                    data = resp.json() or {}
                    if total_jobs is None and isinstance(data.get("total"), int):
                        total_jobs = data["total"]

                    entities = data.get("entities") or []
                    if not isinstance(entities, list) or not entities:
                        break

                    parsed = self._parse_entities(entities, seen_ids)
                    listings.extend(parsed)

                    if isinstance(total_jobs, int) and len(listings) >= total_jobs:
                        break
                    if len(entities) < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished Myntra Careers API scrape. Found {len(listings)} listings for Department 'Technology' (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Myntra Careers portal: {e}", exc_info=True)
            return listings
