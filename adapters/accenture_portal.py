import json
import logging
from typing import Any, Dict, List, Set
from urllib.parse import quote_plus
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class AccenturePortalAdapter(BaseJobAdapter):
    """
    Adapter for Accenture India Careers Portal.
    Target URL:
      https://www.accenture.com/in-en/careers/jobsearch
      ?jt=Experience%3A%200-2%20years
      &aoi=Technology%7CSoftware%20Engineering%7CArtificial%20Intelligence%20(AI)%20%26%20Data%20Science

    Filters:
      - Country: India (`jobCountry="India"`, `countrySite="in-en"`)
      - Experience (`jt`): `Experience: 0-2 years` (`yearsOfExperience.keyword`)
      - Area of Interest (`aoi`):
        - `Technology`
        - `Software Engineering`
        - `Artificial Intelligence (AI) & Data Science`
        (`areaOfInterestTitle.keyword`, OR semantics matching frontend multi-filter)

    Network & Platform Architecture:
      - Primary Endpoint: POST `https://www.accenture.com/api/accenture/elastic/findjobs`
        with FormData fields (`startIndex`, `maxResultSize`, `jobFilters`, etc.).
      - Pagination: Increments `startIndex` by `PAGE_SIZE` until `totalHits.total` is reached.
      - Job Detail URL: Replaces `{0}` placeholder in `jobDetailUrl` with `in-en`.
    """

    BASE_URL = "https://www.accenture.com"
    API_URL = f"{BASE_URL}/api/accenture/elastic/findjobs"
    COUNTRY_SITE = "in-en"
    JOB_COUNTRY = "India"
    JOB_LANGUAGE = "en"
    TARGET_URL = (
        "https://www.accenture.com/in-en/careers/jobsearch"
        "?jt=Experience%3A%200-2%20years"
        "&aoi=Technology%7CSoftware%20Engineering%7CArtificial%20Intelligence%20(AI)%20%26%20Data%20Science"
    )

    EXPERIENCE_FILTERS = ["Experience: 0-2 years"]
    AOI_FILTERS = [
        "Technology",
        "Software Engineering",
        "Artificial Intelligence (AI) & Data Science",
    ]

    PAGE_SIZE = 50
    MAX_PAGES = 20

    @property
    def portal_id(self) -> str:
        return "accenture_careers"

    @property
    def portal_name(self) -> str:
        return "Accenture India Careers Portal"

    def _format_location(self, doc: Dict[str, Any]) -> str:
        locs = doc.get("location")
        cities: List[str] = []
        if isinstance(locs, list):
            cities = [str(x).strip() for x in locs if str(x).strip()]
        elif isinstance(locs, str) and locs.strip():
            cities = [locs.strip()]

        if not cities:
            feed_city = str(doc.get("feedCity") or "").strip()
            if feed_city:
                cities = [feed_city]

        country = str(doc.get("country") or "India").strip() or "India"
        if cities:
            joined = ", ".join(dict.fromkeys(cities))
            if country.lower() not in joined.lower():
                return f"{joined}, {country}"
            return joined
        return country

    def _build_job_link(self, doc: Dict[str, Any], guid: str, title: str) -> str:
        raw_url = str(doc.get("jobDetailUrl") or "").strip()
        if raw_url:
            return raw_url.replace("{0}", self.COUNTRY_SITE)
        return (
            f"{self.BASE_URL}/{self.COUNTRY_SITE}/careers/jobdetails"
            f"?id={quote_plus(guid)}&title={quote_plus(title)}"
        )

    def _parse_docs(self, docs: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue

            req_id = str(doc.get("requisitionId") or "").strip()
            guid = str(doc.get("guid") or "").strip()
            title = str(doc.get("title") or "").strip()

            job_id = req_id or guid
            if job_id in seen_ids and guid:
                job_id = guid

            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            link = self._build_job_link(doc, guid or job_id, title)
            location = self._format_location(doc)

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
            "Origin": self.BASE_URL,
            "Referer": self.TARGET_URL,
            "CSRF-Token": "",
        }
        job_filters = [
            {
                "fieldName": "yearsOfExperience.keyword",
                "items": self.EXPERIENCE_FILTERS,
                "multiSelect": False,
            },
            {
                "fieldName": "areaOfInterestTitle.keyword",
                "items": self.AOI_FILTERS,
                "multiSelect": False,
            },
        ]

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        total_jobs = None

        try:
            async with AsyncSession(impersonate="chrome") as session:
                for page_idx in range(self.MAX_PAGES):
                    start_index = page_idx * self.PAGE_SIZE
                    form_data = {
                        "startIndex": str(start_index),
                        "maxResultSize": str(self.PAGE_SIZE),
                        "jobKeyword": "",
                        "jobCountry": self.JOB_COUNTRY,
                        "jobLanguage": self.JOB_LANGUAGE,
                        "countrySite": self.COUNTRY_SITE,
                        "sortBy": "1",
                        "searchType": "vectorSearch",
                        "enableQueryBoost": "true",
                        "minScore": "0.6",
                        "getFeedbackJudgmentEnabled": "true",
                        "useCleanEmbedding": "true",
                        "score": "true",
                        "totalHits": "true",
                        "debugQuery": "false",
                        "jobFilters": json.dumps(job_filters),
                    }

                    resp = await session.post(self.API_URL, data=form_data, headers=headers, timeout=25)
                    if resp.status_code != 200:
                        logger.warning(
                            f"Accenture findjobs API returned HTTP {resp.status_code} at startIndex={start_index}"
                        )
                        break

                    payload = resp.json() or {}
                    if total_jobs is None:
                        th = payload.get("totalHits")
                        if isinstance(th, dict) and isinstance(th.get("total"), int):
                            total_jobs = th["total"]
                        elif isinstance(th, int):
                            total_jobs = th

                    docs = payload.get("data") or []
                    if not isinstance(docs, list) or not docs:
                        break

                    parsed = self._parse_docs(docs, seen_ids)
                    listings.extend(parsed)

                    if isinstance(total_jobs, int) and start_index + len(docs) >= total_jobs:
                        break
                    if len(docs) < self.PAGE_SIZE:
                        break

            logger.info(
                f"Finished Accenture India Careers API scrape. Found {len(listings)} listings (total={total_jobs})."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping Accenture India Careers portal: {e}", exc_info=True)
            return listings
