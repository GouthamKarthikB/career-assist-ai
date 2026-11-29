"""Instahyre: search through its public JSON API, job descriptions through the browser.

Search:  www.instahyre.com/api/v1/job_search?skills=<title>&years=<n>&limit=..&offset=..
         (the API ignores location filters, so cities are filtered here)
Detail:  the job page is behind a Cloudflare check that only a real browser passes; the page embeds
         the job as JSON in <script id="initial-brand-page"> ("public_job": description, workex_min..).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

from . import JobPosting, SourceBlocked, html_to_text, read_url

BASE = "https://www.instahyre.com"
PAGE_SIZE = 35
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/157.0.0.0 Safari/537.36")
_REMOTE = re.compile(r"work from home|remote|anywhere", re.I)


def search_url(keywords: str, years: int, page: int = 0) -> str:
    params = {"skills": keywords, "years": years, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE}
    return f"{BASE}/api/v1/job_search?{urllib.parse.urlencode(params)}"


def location_matches(locations: str, wanted: str) -> bool:
    wanted = wanted.strip().lower()
    if wanted == "remote":
        return bool(_REMOTE.search(locations))
    alias = {"bangalore": "bangalore|bengaluru", "bengaluru": "bangalore|bengaluru"}.get(wanted, re.escape(wanted))
    return bool(re.search(rf"\b({alias})\b", locations, re.I))


def parse_search(data: dict, location: str | None = None) -> list[JobPosting]:
    out = []
    for o in data.get("objects") or []:
        locs = o.get("locations") or ""
        if location and not location_matches(locs, location):
            continue
        url = o.get("public_url") or f"{BASE}/job-{o['id']}/"
        out.append(JobPosting(source="instahyre", external_id=str(o["id"]), url=url,
                              title=(o.get("title") or "").strip(),
                              company=((o.get("employer") or {}).get("company_name") or "").strip(),
                              location=locs, skills=list(o.get("keywords") or []), easy_apply=True))
    return out


def parse_detail_html(html: str, p: JobPosting) -> JobPosting:
    soup = BeautifulSoup(html or "", "html.parser")
    node = soup.select_one("script#initial-brand-page")
    job = {}
    if node and node.string:
        try:
            job = json.loads(node.string).get("public_job") or {}
        except ValueError:
            job = {}
    if job:
        if not job.get("is_active", True):
            p.description = ""
            return p
        text = html_to_text(job.get("description") or "")
        if job.get("workex_max"):
            p.experience_text = f"{job.get('workex_min') or 0}-{job['workex_max']} Yrs"
        if job.get("locations"):
            p.location = ", ".join(job["locations"])
        p.company = job.get("hiring_company_name") or p.company
        p.skills = list(job.get("keywords") or p.skills)
    else:                                          # fall back to the rendered description block
        block = soup.select_one("#job-description")
        text = html_to_text(str(block)) if block else ""
    if text and p.skills:
        text += "\n\nKey skills: " + ", ".join(p.skills)
    p.description = text.strip()
    return p


def _get(url: str, timeout: int = 25) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    try:
        return json.loads(read_url(req, timeout) or "{}")
    except urllib.error.HTTPError as e:
        if e.code in (429, 403):
            raise SourceBlocked(f"Instahyre returned HTTP {e.code} - pausing Instahyre for this run") from e
        raise


def wait_for_cloudflare(page, seconds: int = 30) -> None:
    for _ in range(seconds // 2):
        if "just a moment" not in (page.title() or "").lower():
            return
        page.wait_for_timeout(2000)
    raise SourceBlocked("Instahyre's Cloudflare check did not clear - solve it in the Chrome window")


class InstahyreSource:
    name = "instahyre"

    def __init__(self, settings: dict, candidate_years: float, context_factory=None, fetch=_get):
        self._fetch = fetch
        self.years = max(0, int(candidate_years))
        self._context_factory = context_factory    # opens the shared browser only when details are needed
        self._page = None
        self._cache: dict[tuple, dict] = {}

    def search(self, keywords: str, location: str, page: int = 0) -> list[JobPosting]:
        key = (keywords.lower(), page)             # one request per keyword; each city filters the same list
        if key not in self._cache:
            self._cache[key] = self._fetch(search_url(keywords, self.years, page))
        return parse_search(self._cache[key], location)

    def details(self, p: JobPosting) -> JobPosting:
        if self._page is None:
            self._ctx = getattr(self, "_ctx", None) or self._context_factory()
            self._page = self._ctx.new_page()
        try:
            self._page.goto(p.url, wait_until="domcontentloaded", timeout=60_000)
            wait_for_cloudflare(self._page)
            self._page.wait_for_timeout(1500)
            return parse_detail_html(self._page.content(), p)
        finally:
            try:                                   # don't leave a tab frozen on a job page while other sites run
                self._page.close()
            except Exception:
                pass
            self._page = None
