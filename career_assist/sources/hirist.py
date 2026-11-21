"""hirist.tech (tech-only job board) through its public JSON API - no login needed to search.

Search:  gladiator.hirist.tech/job/search?query=..&loc=<city id>&page=..&size=..
Detail:  gladiator.hirist.tech/job/detail?jobcode=<id>   (full JD as HTML in `introText`)
Applying happens on the site with the logged-in browser profile (apply/hirist.py).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import JobPosting, SourceBlocked, html_to_text

API = "https://gladiator.hirist.tech"
PAGE_SIZE = 30
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/157.0.0.0 Safari/537.36")

# Hirist's own location ids (checked against live search results).
LOCATION_IDS = {"bangalore": 3, "bengaluru": 3, "hyderabad": 4, "chennai": 6, "pune": 7, "mumbai": 2,
                "delhi": 1, "delhi ncr": 1, "remote": 132}


def search_url(keywords: str, location: str, page: int = 0) -> str:
    params = {"query": keywords, "page": page, "posting": 0, "industry": "", "size": PAGE_SIZE}
    loc = LOCATION_IDS.get(location.strip().lower())
    if loc:
        params["loc"] = loc
    return f"{API}/job/search?{urllib.parse.urlencode(params)}"


def _company(j: dict) -> str:
    c = (j.get("companyData") or {}).get("companyName") or ""
    return c.strip() or (j.get("careerCompanyName") or "").strip()


def _locations(j: dict) -> str:
    return ", ".join(l.get("name", "") for l in j.get("locations") or [] if l.get("name"))


def _common(j: dict) -> dict:
    sal = ""
    if not j.get("hideSal") and j.get("maxSal"):
        sal = f"{j.get('minSal') or 0}-{j['maxSal']} LPA"
    posted = ""
    if j.get("createdTimeMs"):
        posted = time.strftime("%Y-%m-%d", time.localtime(j["createdTimeMs"] / 1000))
    return dict(title=(j.get("title") or "").strip(), company=_company(j), location=_locations(j),
                posted_at=posted, salary_text=sal,
                experience_text=f"{j.get('min', 0)}-{j.get('max', 0)} Yrs" if j.get("max") else "",
                skills=[t["name"] for t in j.get("tags") or [] if t.get("name")])


def parse_search(data: dict, max_age_days: int | None = None) -> list[JobPosting]:
    out = []
    cutoff = (time.time() - max_age_days * 86400) * 1000 if max_age_days else 0
    for j in data.get("data") or []:
        if not j.get("id") or not j.get("title") or j.get("status", 1) != 1:
            continue
        if cutoff and (j.get("createdTimeMs") or 0) < cutoff:
            continue
        url = j.get("jobDetailUrl") or f"https://www.hirist.tech/j/{j['id']}"
        out.append(JobPosting(source="hirist", external_id=str(j["id"]), url=url,
                              easy_apply=not j.get("applyUrl"), apply_url=j.get("applyUrl") or "",
                              **_common(j)))
    return out


def parse_detail(data: dict, p: JobPosting) -> JobPosting:
    j = data.get("data") or {}
    if not j or j.get("hasExpired") or j.get("permanentlyRemoved") or j.get("active") == 0:
        p.description = ""
        return p
    for k, v in _common(j).items():
        if v and not getattr(p, k):
            setattr(p, k, v)
    text = html_to_text(j.get("introText") or j.get("jobJdContent") or "")
    if p.skills:
        text += "\n\nKey skills: " + ", ".join(p.skills)
    p.description = text.strip()
    p.apply_url = j.get("applyUrl") or ""
    p.easy_apply = not p.apply_url
    return p


def _get(url: str, timeout: int = 25) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json",
                                               "Origin": "https://www.hirist.tech",
                                               "Referer": "https://www.hirist.tech/"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace") or "{}")
    except urllib.error.HTTPError as e:
        if e.code in (429, 403):
            raise SourceBlocked(f"Hirist returned HTTP {e.code} - pausing Hirist for this run") from e
        if e.code == 404:
            return {}
        raise


class HiristSource:
    name = "hirist"

    def __init__(self, settings: dict, fetch=_get):
        self._fetch = fetch
        d = settings.get("discovery") or {}
        # Hirist sorts by relevance, not date, and has fewer listings - allow a wider window.
        self.max_age = int(d.get("hirist_max_age_days", max(10, int(d.get("posted_within_days", 3)))))

    def search(self, keywords: str, location: str, page: int = 0) -> list[JobPosting]:
        return parse_search(self._fetch(search_url(keywords, location, page)), self.max_age)

    def details(self, p: JobPosting) -> JobPosting:
        return parse_detail(self._fetch(f"{API}/job/detail?jobcode={p.external_id}"), p)
