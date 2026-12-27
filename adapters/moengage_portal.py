import json
import logging
import re
from typing import Any, Dict, List, Set
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from adapters.base import BaseJobAdapter, JobListing

logger = logging.getLogger(__name__)


class MoEngagePortalAdapter(BaseJobAdapter):
    """
    Adapter for MoEngage Careers Portal (hosted on Kula).
    Target URL: https://careers.kula.ai/moengage

    Filter Criteria:
      - Department = "Engineering" (including all descendant sub-departments)

    Network & Platform Architecture:
      - Next.js App Router SSR page (`GET https://careers.kula.ai/moengage`).
      - Embeds complete `jobs` list and nested-set `departments` tree (`id`, `name`,
        `parent_id`, `lft`, `rgt`) inside `self.__next_f.push([1, "..."])` RSC payload.
      - Matches `Department = "Engineering"` (with `.strip()` because MoEngage's root
        department name carries a trailing space: `"Engineering "`) and includes all
        descendant sub-departments via `root.lft <= dept.lft and dept.rgt <= root.rgt`
        (e.g., `Database`, `IT & Security`, `Segmentation`).
      - Uses exact `<a href="/moengage/{id}-{slug}">` URLs from the rendered HTML
        (with a slugified fallback).
    """

    BASE_URL = "https://careers.kula.ai"
    CAREERS_URL = f"{BASE_URL}/moengage"
    TARGET_DEPARTMENT = "Engineering"

    @property
    def portal_id(self) -> str:
        return "moengage_careers"

    @property
    def portal_name(self) -> str:
        return "MoEngage Careers Portal"

    def _slugify(self, title: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        return slug or "role"

    def _extract_rsc_payload(self, html: str) -> str:
        chunks: List[str] = []
        for m in re.finditer(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"])*)"\]\)', html):
            try:
                chunks.append(json.loads('"' + m.group(1) + '"'))
            except Exception:
                continue
        return "".join(chunks)

    def _extract_json_array(self, rsc: str, key: str, required_field: str) -> List[Dict[str, Any]]:
        dec = json.JSONDecoder()
        for m in re.finditer(rf'"{re.escape(key)}"\s*:\s*\[', rsc):
            try:
                arr, _ = dec.raw_decode(rsc, m.end() - 1)
                if (
                    isinstance(arr, list)
                    and arr
                    and isinstance(arr[0], dict)
                    and required_field in arr[0]
                ):
                    return arr
            except Exception:
                continue
        return []

    def _get_target_dept_ids(self, departments: List[Dict[str, Any]]) -> Set[Any]:
        roots = [
            d for d in departments
            if str(d.get("name") or "").strip().lower() == self.TARGET_DEPARTMENT.lower()
        ]
        target_ids: Set[Any] = set()
        for root in roots:
            r_lft, r_rgt = root.get("lft"), root.get("rgt")
            if isinstance(r_lft, int) and isinstance(r_rgt, int):
                for d in departments:
                    d_lft, d_rgt = d.get("lft"), d.get("rgt")
                    if isinstance(d_lft, int) and isinstance(d_rgt, int):
                        if r_lft <= d_lft and d_rgt <= r_rgt:
                            target_ids.add(d.get("id"))
            else:
                target_ids.add(root.get("id"))
        return target_ids

    def _extract_href_map(self, html: str) -> Dict[str, str]:
        soup = BeautifulSoup(html, "html.parser")
        href_map: Dict[str, str] = {}
        for a in soup.select('a[href^="/moengage/"]'):
            href = (a.get("href") or "").strip()
            m = re.match(r"^/moengage/(\d+)-", href)
            if m and m.group(1) not in href_map:
                href_map[m.group(1)] = f"{self.BASE_URL}{href}"
        return href_map

    def _format_location(self, job: Dict[str, Any]) -> str:
        offices = (job.get("ats_job") or {}).get("offices") or []
        locs: List[str] = []
        if isinstance(offices, list):
            for o in offices:
                if not isinstance(o, dict):
                    continue
                loc = str(o.get("location") or o.get("name") or "").strip()
                if loc and loc not in locs:
                    locs.append(loc)
        if locs:
            return " | ".join(locs)
        return "India"

    async def scrape(self) -> List[JobListing]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        listings: List[JobListing] = []
        seen_ids: Set[str] = set()

        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(self.CAREERS_URL, headers=headers, timeout=25)
                if resp.status_code != 200:
                    logger.warning(f"MoEngage Kula page returned HTTP {resp.status_code}")
                    return []

                html = resp.text
                href_map = self._extract_href_map(html)
                rsc = self._extract_rsc_payload(html)

                departments = self._extract_json_array(rsc, "departments", "lft")
                jobs = self._extract_json_array(rsc, "jobs", "ats_job")
                target_dept_ids = self._get_target_dept_ids(departments)

                if not target_dept_ids:
                    logger.warning(
                        f"Could not locate '{self.TARGET_DEPARTMENT}' department tree in MoEngage Kula payload"
                    )
                    return []

                for job in jobs:
                    if not isinstance(job, dict):
                        continue

                    dept = (job.get("ats_job") or {}).get("ats_department") or {}
                    dept_id = dept.get("id") if isinstance(dept, dict) else None
                    if dept_id not in target_dept_ids:
                        continue

                    job_id = str(job.get("id") or "").strip()
                    title = re.sub(r"\s+", " ", str(job.get("title") or "")).strip()
                    if not job_id or not title or job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)
                    link = href_map.get(job_id) or f"{self.BASE_URL}/moengage/{job_id}-{self._slugify(title)}"
                    location = self._format_location(job)

                    listings.append(
                        JobListing(
                            jobid=job_id,
                            role_name=title,
                            job_listing_link=link,
                            location=location,
                        )
                    )

            logger.info(
                f"Finished MoEngage Careers (Kula) scrape. Found {len(listings)} listings for Department '{self.TARGET_DEPARTMENT}'."
            )
            return listings
        except Exception as e:
            logger.error(f"Error scraping MoEngage Careers portal: {e}", exc_info=True)
            return []
