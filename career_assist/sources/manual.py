"""A single job added by link (`add-job <url>`): company career pages, Ashby/Greenhouse/Lever postings.

The posting goes through the same pipeline as discovered jobs (blocklist, scoring, auto-approve) and is
applied to on the company site.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

from . import JobPosting, html_to_text

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/157.0.0.0 Safari/537.36")


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def _ashby(org: str, job_id: str, fetch) -> JobPosting | None:
    data = json.loads(fetch(f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true"))
    for j in data.get("jobs") or []:
        if j.get("id") == job_id or job_id in (j.get("jobUrl") or ""):
            locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
            return JobPosting(source="manual", external_id=f"ashby:{job_id}", url=j["jobUrl"],
                              title=j["title"], company=org.split("-")[0], location=" / ".join(l for l in locs if l),
                              posted_at=(j.get("publishedAt") or "")[:10],
                              description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
                              easy_apply=False, apply_url=j.get("applyUrl") or j["jobUrl"] + "/application")
    return None


def fetch_posting(url: str, company: str = "", fetch=_get) -> JobPosting:
    u = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(u.query)
    m = re.match(r"/([^/]+)/([0-9a-f-]{36})", u.path)
    if "ashbyhq.com" in u.netloc and m:
        p = _ashby(m.group(1), m.group(2), fetch)
        if p:
            p.company = company or p.company
            return p
    html = fetch(url)
    soup = BeautifulSoup(html, "html.parser")
    if (jid := (qs.get("ashby_jid") or [""])[0]) and (org := re.search(r"jobs\.ashbyhq\.com/([^/\"'?]+)", html)):
        p = _ashby(org.group(1), jid, fetch)
        if p:
            p.company = company or p.company
            return p
    title = (soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else "") or \
            (soup.title.get_text(strip=True) if soup.title else url)
    main = soup.find("main") or soup.body or soup
    host = u.netloc.removeprefix("www.").split(".")[0]
    return JobPosting(source="manual", external_id="url:" + hashlib.sha1(url.encode()).hexdigest()[:16], url=url,
                      title=title[:150], company=company or host.capitalize(),
                      description=html_to_text(str(main))[:20000], easy_apply=False, apply_url=url)
