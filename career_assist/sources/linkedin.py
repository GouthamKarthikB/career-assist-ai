"""LinkedIn listings via the public (logged-out) jobs pages.

Discovery deliberately does NOT use the logged-in account: reading public listings carries no risk to
the account, which is kept for the later human-approved apply / outreach steps.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

from . import JobPosting, SourceBlocked, html_to_text, text_of

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
PAGE_SIZE = 10
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

# Friendly city name -> LinkedIn location string
LOCATIONS = {
    "bangalore": "Bengaluru, Karnataka, India", "bengaluru": "Bengaluru, Karnataka, India",
    "hyderabad": "Hyderabad, Telangana, India", "chennai": "Chennai, Tamil Nadu, India",
    "pune": "Pune, Maharashtra, India", "mumbai": "Mumbai, Maharashtra, India",
    "delhi": "Delhi, India", "noida": "Noida, Uttar Pradesh, India", "gurgaon": "Gurugram, Haryana, India",
}


def search_url(keywords: str, location: str, start: int = 0, posted_days: int = 3,
               experience_levels: list[int] | None = None) -> str:
    remote = location.strip().lower() == "remote"
    params = {
        "keywords": keywords,
        "location": "India" if remote else LOCATIONS.get(location.strip().lower(), f"{location}, India"),
        "f_TPR": f"r{int(posted_days) * 86400}",
        "sortBy": "DD",
        "start": start,
    }
    if remote:
        params["f_WT"] = "2"
    if experience_levels:
        params["f_E"] = ",".join(str(e) for e in experience_levels)
    return f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"


def parse_search(html: str) -> list[JobPosting]:
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[JobPosting] = []
    for card in soup.select(".base-search-card"):
        link = card.select_one("a.base-card__full-link")
        href = link.get("href", "") if link else ""
        m = re.search(r"jobPosting:(\d+)", card.get("data-entity-urn", "")) or re.search(r"-(\d{6,})(?:[?/]|$)", href)
        if not m:
            continue
        jid = m.group(1)
        posted = card.select_one("time")
        out.append(JobPosting(
            source="linkedin", external_id=jid, url=f"https://www.linkedin.com/jobs/view/{jid}/",
            title=text_of(card.select_one(".base-search-card__title")) or text_of(card.select_one(".sr-only")),
            company=text_of(card.select_one(".base-search-card__subtitle")),
            location=text_of(card.select_one(".job-search-card__location")),
            salary_text=text_of(card.select_one(".job-search-card__salary-info")),
            posted_at=posted.get("datetime", "") if posted else "",
        ))
    return out


def parse_detail(html: str, p: JobPosting) -> JobPosting:
    soup = BeautifulSoup(html or "", "html.parser")
    desc = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
    p.description = html_to_text(str(desc)) if desc else ""
    p.title = p.title or text_of(soup.select_one(".top-card-layout__title"))
    p.company = p.company or text_of(soup.select_one(".topcard__org-name-link"))
    p.location = p.location or text_of(soup.select_one(".topcard__flavor--bullet:not(.num-applicants__caption)"))
    if applicants := text_of(soup.select_one(".num-applicants__caption")):
        p.extra["applicants"] = applicants
    for head, val in zip(soup.select(".description__job-criteria-subheader"),
                         soup.select(".description__job-criteria-text")):
        p.extra[text_of(head).lower().replace(" ", "_")] = text_of(val)
    if soup.select_one('[data-tracking-control-name^="public_jobs_apply-link-onsite"]'):
        p.easy_apply = True        # LinkedIn Easy Apply
    elif (soup.select_one('[data-tracking-control-name^="public_jobs_apply-link-offsite"]')
          or soup.select_one(".apply-button__offsite-apply-icon-svg")):
        p.easy_apply = False       # applies on the company's site
    return p


def _get(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept-Language": "en-IN,en;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (429, 999, 403):
            raise SourceBlocked(f"LinkedIn returned HTTP {e.code} - pausing LinkedIn for this run") from e
        if e.code == 404:          # posting removed / closed
            return ""
        raise


class LinkedInSource:
    name = "linkedin"

    def __init__(self, settings: dict, fetch=_get):
        self._fetch = fetch
        d = settings.get("discovery") or {}
        self.posted_days = int(d.get("posted_within_days", 3))
        self.levels = d.get("linkedin_experience_levels", [2, 3])

    def search(self, keywords: str, location: str, page: int = 0) -> list[JobPosting]:
        url = search_url(keywords, location, page * PAGE_SIZE, self.posted_days, self.levels)
        return parse_search(self._fetch(url))

    def details(self, p: JobPosting) -> JobPosting:
        return parse_detail(self._fetch(DETAIL_URL.format(id=p.external_id)), p)
