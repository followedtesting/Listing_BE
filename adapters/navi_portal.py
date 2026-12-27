import json
import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class NaviPortalAdapter(BaseJobAdapter):
    """
    Adapter for Navi Careers Portal (hosted on TurboHire).
    Target URL: https://navi.turbohire.co/dashboardv2?orgId=3e818601-0baa-429c-b6f8-4b21903ae0e6&type=0

    Network & Platform Architecture:
      - Step 1 (Public guest token): GET `https://api.turbohire.co/api/token/noauth`
        with `Origin: https://navi.turbohire.co` returns an unauthenticated Bearer token.
      - Step 2 (Fetch all published jobs):
        POST `https://api.turbohire.co/api/careerpagev2/filteredjobs?orgId={ORG_ID}&pageType=0`
        with `Authorization: Bearer {token}` and body `{}`.
        Returns `{ "Result": [...] }` containing all live openings (48 total across Navi).
      - Location field is a JSON-encoded list of `{"Address": "..."}` objects.
      - Job Detail URL: `https://navi.turbohire.co/job/publicjobs/{JobIdObfuscated}`
        (fallback to `dashboardv2` URL if obfuscated ID is absent).
    """

    BASE_URL = "https://navi.turbohire.co"
    API_BASE = "https://api.turbohire.co"
    ORG_ID = "3e818601-0baa-429c-b6f8-4b21903ae0e6"
    PAGE_TYPE = "0"

    TARGET_URL = f"{BASE_URL}/dashboardv2?orgId={ORG_ID}&type={PAGE_TYPE}"
    TOKEN_URL = f"{API_BASE}/api/token/noauth"
    FILTERED_JOBS_URL = f"{API_BASE}/api/careerpagev2/filteredjobs"

    @property
    def portal_id(self) -> str:
        return "navi_careers"

    @property
    def portal_name(self) -> str:
        return "Navi Careers Portal"

    def _clean_text(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _parse_location(self, raw_loc: Any) -> str:
        locs: List[str] = []
        if isinstance(raw_loc, str) and raw_loc.strip().startswith("["):
            try:
                parsed = json.loads(raw_loc)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict):
                            addr = self._clean_text(item.get("Address"))
                            if addr and addr not in locs:
                                locs.append(addr)
                        elif isinstance(item, str) and item.strip():
                            addr = self._clean_text(item)
                            if addr not in locs:
                                locs.append(addr)
            except Exception:
                pass
        elif isinstance(raw_loc, str) and raw_loc.strip():
            locs.append(self._clean_text(raw_loc))

        return " | ".join(locs) if locs else "Bengaluru, Karnataka, India"

    async def scrape(self) -> List[JobListing]:
        origin_headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.BASE_URL,
            "Referer": self.TARGET_URL,
        }

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                token_resp = await session.get(self.TOKEN_URL, headers=origin_headers, timeout=20)
                if token_resp.status_code != 200:
                    logger.warning(f"TurboHire token/noauth returned HTTP {token_resp.status_code}")
                    return []

                token_data = token_resp.json()
                if isinstance(token_data, str):
                    token_data = json.loads(token_data)
                token = (token_data or {}).get("access_token") if isinstance(token_data, dict) else None
                if not token:
                    logger.warning("TurboHire token/noauth response missing access_token")
                    return []

                api_headers = {
                    **origin_headers,
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                }
                resp = await session.post(
                    self.FILTERED_JOBS_URL,
                    params={"orgId": self.ORG_ID, "pageType": self.PAGE_TYPE},
                    json={},
                    headers=api_headers,
                    timeout=25,
                )
                if resp.status_code != 200:
                    logger.warning(f"TurboHire filteredjobs returned HTTP {resp.status_code}")
                    return []

                items = (resp.json() or {}).get("Result") or []
                if not isinstance(items, list):
                    logger.warning("TurboHire filteredjobs response missing Result list")
                    return []

                for job in items:
                    if not isinstance(job, dict):
                        continue

                    job_code = self._clean_text(job.get("JobCode"))
                    internal_id = self._clean_text(job.get("JobId"))
                    obfuscated = self._clean_text(job.get("JobIdObfuscated"))
                    title = self._clean_text(job.get("JobTitle"))

                    job_id = job_code or internal_id
                    if job_id in seen_ids and internal_id:
                        job_id = internal_id
                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    link = (
                        f"{self.BASE_URL}/job/publicjobs/{obfuscated}"
                        if obfuscated
                        else self.TARGET_URL
                    )
                    location = self._parse_location(job.get("Location"))

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(f"Finished Navi Careers (TurboHire) API scrape. Found {len(listings)} listings.")
            return listings
        except Exception as e:
            logger.error(f"Error scraping Navi Careers portal: {e}", exc_info=True)
            return []
