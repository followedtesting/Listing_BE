import html as html_lib
import logging
import re
from typing import Any, Dict, List, Set
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class UBSPortalAdapter(BaseJobAdapter):
    """
    Adapter for UBS Careers Portal (IBM Kenexa BrassRing TGnewUI).
    Target URL:
      https://jobs.ubs.com/TGnewUI/Search/home/HomeWithPreLoad
      ?partnerid=25008&siteid=5012&PageType=searchResults&SearchType=linkquery&LinkID=15231
      #keyWordSearch=&locationSearch=&City=Hyderabad_or_Pune
      &Function%20Category=Information%20Technology%20(IT)_or_Product%20management%20and%20development

    Filters:
      - City (`formtext2`): `Hyderabad` OR `Pune`
      - Function Category (`formtext21`):
        - `Information Technology` (label: `Information Technology (IT)`)
        - `Product Management and Development` (label: `Product management and development`)

    Network & Platform Architecture:
      - Step 1 (Session & tokens): GET `HomeWithPreLoad` to establish BrassRing session
        cookies (`tg_rft`, `tg_session_25008_5012`) and extract `__RequestVerificationToken`
        (sent as `RFT` header) and `#CookieValue` (`EncryptedSessionValue`).
      - Step 2 (Filtered AJAX search):
        POST `https://jobs.ubs.com/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs`
        with `FacetFilterFields` matching `formtext2` and `formtext21`.
      - Pagination: Increments `pageNumber` (50 jobs/page) until `JobsCount` is reached.
      - Job Detail URL: Uses `job["Link"]` directly (`...&PageType=JobDetails&jobid={reqid}`).
    """

    BASE_URL = "https://jobs.ubs.com"
    PARTNER_ID = 25008
    SITE_ID = 5012
    LINK_ID = 15231

    PRELOAD_URL = (
        f"{BASE_URL}/TGnewUI/Search/home/HomeWithPreLoad"
        f"?partnerid={PARTNER_ID}&siteid={SITE_ID}&PageType=searchResults"
        f"&SearchType=linkquery&LinkID={LINK_ID}"
    )
    AJAX_URL = f"{BASE_URL}/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs"

    TARGET_CITIES = ["Hyderabad", "Pune"]
    TARGET_FUNCTIONS = ["Information Technology", "Product Management and Development"]
    PAGE_SIZE = 50
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "ubs_careers"

    @property
    def portal_name(self) -> str:
        return "UBS Careers Portal"

    def _clean(self, value: Any) -> str:
        text = html_lib.unescape(str(value or ""))
        return re.sub(r"\s+", " ", text).strip()

    def _extract_input_value(self, html_text: str, *, element_id: str = "", name: str = "") -> str:
        if element_id:
            m = re.search(rf'id="{re.escape(element_id)}"[^>]*value="([^"]+)"', html_text)
            if not m:
                m = re.search(rf'value="([^"]+)"[^>]*id="{re.escape(element_id)}"', html_text)
            if m:
                return html_lib.unescape(m.group(1))
        if name:
            m = re.search(rf'name="{re.escape(name)}"[^>]*value="([^"]+)"', html_text)
            if not m:
                m = re.search(rf'value="([^"]+)"[^>]*name="{re.escape(name)}"', html_text)
            if m:
                return html_lib.unescape(m.group(1))
        return ""

    def _parse_jobs(self, jobs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for job in jobs:
            if not isinstance(job, dict):
                continue

            q_map: Dict[str, str] = {}
            for q in job.get("Questions") or []:
                if isinstance(q, dict) and q.get("QuestionName"):
                    q_map[q["QuestionName"]] = self._clean(q.get("Value"))

            job_id = q_map.get("reqid") or ""
            title = q_map.get("jobtitle") or ""
            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)

            city = q_map.get("formtext2") or ""
            country = q_map.get("formtext23") or "India"
            if city and country and country.lower() not in city.lower():
                location = f"{city}, {country}"
            else:
                location = city or country or "India"

            link = str(job.get("Link") or "").strip()
            if not link:
                link = (
                    f"{self.BASE_URL}/TGnewUI/Search/home/HomeWithPreLoad"
                    f"?partnerid={self.PARTNER_ID}&siteid={self.SITE_ID}"
                    f"&PageType=JobDetails&jobid={job_id}"
                )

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
        html_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_jobs = None

        try:
            async with AsyncSession(impersonate="chrome") as session:
                warmup = await session.get(self.PRELOAD_URL, headers=html_headers, timeout=60)
                if warmup.status_code != 200:
                    logger.warning(f"UBS BrassRing preload GET returned HTTP {warmup.status_code}")
                    return []

                rft_token = self._extract_input_value(warmup.text, name="__RequestVerificationToken")
                enc_session = self._extract_input_value(warmup.text, element_id="CookieValue")
                if not rft_token or not enc_session:
                    logger.warning("UBS BrassRing preload missing RFT token or CookieValue session")
                    return []

                ajax_headers = {
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Content-Type": "application/json;charset=UTF-8",
                    "Origin": self.BASE_URL,
                    "Referer": self.PRELOAD_URL,
                    "RFT": rft_token,
                    "X-Requested-With": "XMLHttpRequest",
                }
                facet_filter_fields = {
                    "Facet": [
                        {
                            "name": "formtext2",
                            "options": [{"OptionValue": c, "Selected": True} for c in self.TARGET_CITIES],
                        },
                        {
                            "name": "formtext21",
                            "options": [{"OptionValue": f, "Selected": True} for f in self.TARGET_FUNCTIONS],
                        },
                    ]
                }

                for page_num in range(1, self.MAX_PAGES + 1):
                    body = {
                        "partnerId": self.PARTNER_ID,
                        "siteId": self.SITE_ID,
                        "keyword": "",
                        "location": "",
                        "keywordCustomSolrFields": "FORMTEXT2,FORMTEXT21,AutoReq,Department,JobTitle",
                        "locationCustomSolrFields": "FORMTEXT2,FORMTEXT23,Location",
                        "linkId": self.LINK_ID,
                        "EncryptedSessionValue": enc_session,
                        "pageNumber": page_num,
                        "sortType": "LastUpdated",
                        "FacetFilterFields": facet_filter_fields,
                    }

                    resp = await session.post(self.AJAX_URL, json=body, headers=ajax_headers, timeout=30)
                    if resp.status_code != 200:
                        logger.warning(f"UBS BrassRing AJAX returned HTTP {resp.status_code} on page {page_num}")
                        break

                    data = resp.json() or {}
                    if total_jobs is None and isinstance(data.get("JobsCount"), int):
                        total_jobs = data["JobsCount"]

                    job_list = ((data.get("Jobs") or {}).get("Job")) or []
                    if not isinstance(job_list, list) or not job_list:
                        break

                    parsed = self._parse_jobs(job_list, seen_ids)
                    listings.extend(parsed)

                    if isinstance(total_jobs, int) and len(listings) >= total_jobs:
                        break
                    if len(job_list) < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished UBS Careers (BrassRing) API scrape. Found {len(listings)} listings (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping UBS Careers portal: {e}", exc_info=True)
            return listings
