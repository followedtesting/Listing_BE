import asyncio
import json
import logging
import ssl
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Set

from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class DeutscheBankPortalAdapter(BaseJobAdapter):
    """
    Adapter for Deutsche Bank Careers Portal (Beesite Search API).
    Target URL: https://careers.db.com/professionals/search-roles/#/professional/results/?profession=1330&category=1328&searchType=profession&divisionProf=undefined&country=81

    Filters:
      - Profession.Code: 1330 (Engineering)
      - ProfessionCategory.Code: 1328 (Technology)
      - PositionLocation.Country: 81 (India)
    """

    TARGET_URL = (
        "https://careers.db.com/professionals/search-roles/#/professional/results/"
        "?profession=1330&category=1328&searchType=profession&divisionProf=undefined&country=81"
    )
    API_URL = "https://api-deutschebank.beesite.de/search/"
    BASE_JOB_URL = "https://careers.db.com/professionals/search-roles/#/professional/job/"
    PAGE_SIZE = 50

    SEARCH_CRITERIA = [
        {"CriterionName": "Profession.Code", "CriterionValue": 1330},
        {"CriterionName": "ProfessionCategory.Code", "CriterionValue": 1328},
        {"CriterionName": "PositionLocation.Country", "CriterionValue": 81},
    ]

    HEADERS = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://careers.db.com",
        "Referer": "https://careers.db.com/",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
    }

    @property
    def portal_id(self) -> str:
        return "deutsche_bank_careers"

    @property
    def portal_name(self) -> str:
        return "Deutsche Bank Careers Portal"

    def _build_api_url(self, first_item: int) -> str:
        query = {
            "LanguageCode": "en",
            "SearchParameters": {
                "FirstItem": first_item,
                "CountItem": self.PAGE_SIZE,
                "MatchedObjectDescriptor": [
                    "PositionID",
                    "PositionTitle",
                    "PositionURI",
                    "PositionLocation.CountryName",
                    "PositionLocation.CountrySubDivisionName",
                    "PositionLocation.CityName",
                    "JobCategory.Name",
                    "CareerLevel.Name",
                    "PublicationStartDate",
                ],
                "Sort": [{"Criterion": "PublicationStartDate", "Direction": "DESC"}],
            },
            "SearchCriteria": self.SEARCH_CRITERIA,
        }
        return f"{self.API_URL}?data={urllib.parse.quote(json.dumps(query))}"

    def _format_location(self, raw_locs: Any) -> str:
        if not isinstance(raw_locs, list) or not raw_locs:
            return "India"

        parts: List[str] = []
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            city = (loc.get("CityName") or "").strip()
            country = (loc.get("CountryName") or "").strip()
            # Beesite sometimes returns German country label "Indien"
            if country.lower() == "indien":
                country = "India"
            if city and country:
                label = f"{city}, {country}"
            else:
                label = city or country
            if label and label not in parts:
                parts.append(label)

        return " | ".join(parts) if parts else "India"

    def _parse_items(self, items: List[Dict[str, Any]], seen_ids: Set[str]) -> List[JobListing]:
        listings: List[JobListing] = []
        for item in items:
            if not isinstance(item, dict):
                continue

            desc = item.get("MatchedObjectDescriptor") or {}
            job_id = str(item.get("MatchedObjectId") or desc.get("PositionID") or "").strip()
            title = str(desc.get("PositionTitle") or "").strip()
            if not job_id or not title or job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            location = self._format_location(desc.get("PositionLocation"))
            link = f"{self.BASE_JOB_URL}{job_id}"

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
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        first_item = 1
        total_count: Optional[int] = None

        async with AsyncSession(impersonate="chrome124", timeout=30) as session:
            while True:
                resp = await session.get(self._build_api_url(first_item), headers=self.HEADERS)
                if resp.status_code != 200:
                    logger.warning(
                        f"Deutsche Bank Beesite API returned HTTP {resp.status_code} at FirstItem={first_item}"
                    )
                    break

                sr = (resp.json() or {}).get("SearchResult") or {}
                if total_count is None and sr.get("SearchResultCountAll") is not None:
                    total_count = int(sr["SearchResultCountAll"])

                items = sr.get("SearchResultItems") or []
                if not items:
                    break

                listings.extend(self._parse_items(items, seen_ids))
                first_item += len(items)

                if total_count is not None and len(seen_ids) >= total_count:
                    break
                if len(items) < self.PAGE_SIZE:
                    break

        logger.info(f"Deutsche Bank curl_cffi scraped {len(listings)} listings (total: {total_count}).")
        return listings

    def _scrape_urllib(self) -> List[JobListing]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        listings: List[JobListing] = []
        seen_ids: Set[str] = set()
        first_item = 1
        total_count: Optional[int] = None

        while True:
            req = urllib.request.Request(self._build_api_url(first_item), headers=self.HEADERS)
            with urllib.request.urlopen(req, context=ctx, timeout=30) as response:
                if response.status != 200:
                    logger.warning(
                        f"Deutsche Bank urllib fallback returned HTTP {response.status} at FirstItem={first_item}"
                    )
                    break
                sr = (json.loads(response.read().decode("utf-8")) or {}).get("SearchResult") or {}

            if total_count is None and sr.get("SearchResultCountAll") is not None:
                total_count = int(sr["SearchResultCountAll"])

            items = sr.get("SearchResultItems") or []
            if not items:
                break

            listings.extend(self._parse_items(items, seen_ids))
            first_item += len(items)

            if total_count is not None and len(seen_ids) >= total_count:
                break
            if len(items) < self.PAGE_SIZE:
                break

        logger.info(f"Deutsche Bank urllib scraped {len(listings)} listings (total: {total_count}).")
        return listings

    async def scrape(self) -> List[JobListing]:
        logger.info("Fetching jobs from Deutsche Bank Careers Portal...")

        # 1. Primary: curl_cffi on Beesite API
        try:
            listings = await self._scrape_curl()
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Deutsche Bank via curl_cffi")
                return listings
        except Exception as e:
            logger.warning(f"curl_cffi scraping failed for Deutsche Bank: {e}")

        # 2. Fallback: urllib on Beesite API
        try:
            logger.info("Attempting Deutsche Bank scrape via urllib fallback...")
            loop = asyncio.get_running_loop()
            listings = await loop.run_in_executor(None, self._scrape_urllib)
            if listings:
                logger.info(f"Successfully scraped {len(listings)} jobs from Deutsche Bank via urllib")
                return listings
        except Exception as e:
            logger.error(f"urllib fallback scraping failed for Deutsche Bank: {e}")

        return []
