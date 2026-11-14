"""Naukri listings, read through the persistent (manually logged-in) Chrome profile.

Naukri renders results client-side from its own JSON API, so we load the normal search / job pages
in the browser and read the API responses the page itself requests (/jobapi/v3/search and
/jobapi/v4/job/<id>). If those can't be captured we fall back to parsing the rendered page.

NOTE: Naukri's markup and API change without notice. If a run returns 0 results while the browser
window clearly shows jobs, the parsers here are the place to update.
"""
from __future__ import annotations

import json
import re
import urllib.parse

from bs4 import BeautifulSoup

from . import JobPosting, SourceBlocked, html_to_text, text_of

BASE = "https://www.naukri.com"


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def search_url(keywords: str, location: str, page: int = 0, experience: int | None = None,
               posted_days: int = 3) -> str:
    # "Remote" is treated as a normal Naukri location (its wfhType filter drops the keyword).
    loc = location.strip().lower()
    path = f"{_slug(keywords)}-jobs-in-{_slug(loc)}"
    if page > 0:
        path += f"-{page + 1}"
    params: dict = {"k": keywords, "l": loc}
    if experience is not None:
        params["experience"] = experience
    if posted_days:
        params["jobAge"] = posted_days
    return f"{BASE}/{path}?{urllib.parse.urlencode(params)}"


def _abs(url: str) -> str:
    return url if url.startswith("http") else BASE + "/" + url.lstrip("/")


def parse_search_json(data: dict) -> list[JobPosting]:
    out: list[JobPosting] = []
    for j in (data or {}).get("jobDetails") or []:
        jid = str(j.get("jobId") or "").strip()
        if not jid or not j.get("jdURL"):
            continue
        ph = {x.get("type"): x.get("label", "") for x in j.get("placeholders") or []}
        tags = j.get("tagsAndSkills") or ""
        out.append(JobPosting(
            source="naukri", external_id=jid, url=_abs(j["jdURL"]),
            title=(j.get("title") or "").strip(), company=(j.get("companyName") or "").strip(),
            location=ph.get("location", ""), salary_text=ph.get("salary", ""),
            experience_text=ph.get("experience", ""),
            posted_at=j.get("footerPlaceholderLabel") or "",
            skills=[t.strip() for t in tags.split(",") if t.strip()],
        ))
    return out


def parse_search_dom(html: str) -> list[JobPosting]:
    """Fallback: parse rendered result cards."""
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[JobPosting] = []
    for card in soup.select("[data-job-id]"):
        a = card.select_one("a.title")
        if not a or not a.get("href"):
            continue
        out.append(JobPosting(
            source="naukri", external_id=str(card["data-job-id"]), url=_abs(a["href"]),
            title=text_of(a), company=text_of(card.select_one(".comp-name")),
            location=text_of(card.select_one(".locWdth, .loc-wrap")),
            salary_text=text_of(card.select_one(".sal-wrap, .sal")),
            experience_text=text_of(card.select_one(".expwdth, .exp-wrap")),
            posted_at=text_of(card.select_one(".job-post-day")),
            skills=[text_of(li) for li in card.select(".tags-gt li")],
        ))
    return out


def parse_detail_json(data: dict, p: JobPosting) -> JobPosting:
    d = (data or {}).get("jobDetails") or {}
    p.description = html_to_text(d.get("description") or "")
    p.title = p.title or (d.get("title") or "").strip()
    p.company = p.company or ((d.get("companyDetail") or {}).get("name") or "").strip()
    if not p.location:
        p.location = ", ".join(x.get("label", "") for x in d.get("locations") or [] if x.get("label"))
    if not p.experience_text and d.get("minimumExperience") is not None:
        p.experience_text = f"{d.get('minimumExperience')}-{d.get('maximumExperience')} Yrs"
    sal = d.get("salaryDetail") or {}
    if not p.salary_text and sal and not sal.get("hideSalary") and sal.get("maximumSalary"):
        p.salary_text = f"{sal.get('minimumSalary', 0) / 1e5:g}-{sal['maximumSalary'] / 1e5:g} Lacs PA"
    ks = d.get("keySkills") or {}
    skills = [s.get("label", "") for grp in ("preferred", "other") for s in ks.get(grp) or []]
    p.skills = [s for s in skills if s] or p.skills
    extra = []
    for key in ("jobHighlights", "highlights", "keyHighlights"):
        for h in d.get(key) or []:
            text = h if isinstance(h, str) else (h.get("label") or h.get("value") or h.get("text") or "")
            if text.strip():
                extra.append(f"- {html_to_text(text)}")
    if extra:
        p.description += "\n\nJob highlights:\n" + "\n".join(extra)
    if p.skills:
        p.description += "\n\nKey skills: " + ", ".join(p.skills)
    p.description = p.description.strip()
    p.apply_url = d.get("applyRedirectUrl") or ""
    p.easy_apply = not p.apply_url
    if d.get("consultant"):
        p.extra["consultant"] = True
    return p


def parse_detail_dom(html: str, p: JobPosting) -> JobPosting:
    """Fallback: JSON-LD JobPosting if present, else the rendered description block."""
    soup = BeautifulSoup(html or "", "html.parser")
    for s in soup.select('script[type="application/ld+json"]'):
        try:
            ld = json.loads(s.string or "")
        except ValueError:
            continue
        for item in ld if isinstance(ld, list) else [ld]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                p.description = html_to_text(item["description"])
                return p
    node = soup.select_one('[class*="dang-inner-html"]') or soup.select_one('[class*="job-desc"]')
    p.description = html_to_text(str(node)) if node else ""
    return p


def _check_blocked(page) -> None:
    title = (page.title() or "").lower()
    if "access denied" in title or "captcha" in title:
        raise SourceBlocked("Naukri is showing a block/challenge page - solve it in the Chrome window "
                            "or try again later")


class NaukriSource:
    name = "naukri"

    def __init__(self, settings: dict, context, candidate_years: float):
        d = settings.get("discovery") or {}
        self.posted_days = int(d.get("posted_within_days", 3))
        self.experience = int(candidate_years)
        self.page = context.pages[0] if context.pages else context.new_page()

    def _goto_capture(self, url: str, marker: str):
        """Navigate and return the parsed JSON of the first API response whose URL contains marker."""
        from playwright.sync_api import TimeoutError as PWTimeout

        try:
            with self.page.expect_response(lambda r: marker in r.url and r.request.method == "GET",
                                           timeout=30_000) as info:
                self.page.goto(url, wait_until="domcontentloaded")
            resp = info.value
            return resp.json() if resp.ok else None
        except PWTimeout:
            return None
        except ValueError:
            return None
        finally:
            _check_blocked(self.page)

    def search(self, keywords: str, location: str, page: int = 0) -> list[JobPosting]:
        url = search_url(keywords, location, page, self.experience, self.posted_days)
        data = self._goto_capture(url, "/jobapi/v3/search")
        if data is not None:
            return parse_search_json(data)
        self.page.wait_for_timeout(3000)
        return parse_search_dom(self.page.content())

    def details(self, p: JobPosting) -> JobPosting:
        data = self._goto_capture(p.url, "/jobapi/v4/job/")
        if data is not None and (data.get("jobDetails") or {}).get("description"):
            return parse_detail_json(data, p)
        self.page.wait_for_timeout(2000)
        return parse_detail_dom(self.page.content(), p)
