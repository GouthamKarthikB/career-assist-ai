"""Big companies' own career boards, read directly every run (openings that rarely surface in
LinkedIn/Naukri searches).

Every board below answers plain JSON requests:
  greenhouse  boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true   (descriptions included)
  lever       api.lever.co/v0/postings/<token>?mode=json                      (descriptions included)
  ashby       api.ashbyhq.com/posting-api/job-board/<token>                    (descriptions included)
  smartrecruiters  api.smartrecruiters.com/v1/companies/<id>/postings?country=in  (+ detail call)
  workday     <host>/wday/cxs/<tenant>/<site>/jobs (POST, keyword search)      (+ detail call)
  amazon      www.amazon.jobs/en/search.json                                   (descriptions included)
  microsoft   apply.careers.microsoft.com/api/pcsx/search                      (+ detail call)

Greenhouse / Lever / Ashby / SmartRecruiters applications are filled by the company-site applier.
Workday, Amazon and Microsoft need an account on their site, so those jobs are listed for you to
apply to yourself (status needs_review with the link).
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from . import JobPosting, SourceBlocked, html_to_text

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/157.0.0.0 Safari/537.36")

# Verified 2026-11-24: each returned openings in India.
DEFAULT_COMPANIES = [
    *[{"name": n, "ats": "greenhouse", "token": t} for n, t in [
        ("Okta", "okta"), ("Zscaler", "zscaler"), ("Databricks", "databricks"), ("MongoDB", "mongodb"),
        ("Pure Storage", "purestorage"), ("Rubrik", "rubrik"), ("Stripe", "stripe"), ("Sigmoid", "sigmoid"),
        ("GitLab", "gitlab"), ("Celonis", "celonis"), ("Toast", "toast"), ("Razorpay", "razorpaysoftwareprivatelimited"),
        ("Netskope", "netskope"), ("HackerRank", "hackerrank"), ("Twilio", "twilio"), ("Elastic", "elastic"),
        ("Agoda", "agoda"), ("Sumo Logic", "sumologic"), ("Airbnb", "airbnb"), ("Druva", "druva"),
        ("Coinbase", "coinbase"), ("Datadog", "datadog"), ("Groww", "groww"), ("Anthropic", "anthropic"),
        ("New Relic", "newrelic"), ("Observe.AI", "observeai"), ("Samsara", "samsara"), ("Yugabyte", "yugabyte"),
        ("Figma", "figma"), ("Scale AI", "scaleai")]],
    *[{"name": n, "ats": "lever", "token": t} for n, t in [
        ("Paytm", "paytm"), ("Meesho", "meesho"), ("FamPay", "fampay"), ("CRED", "cred"), ("Spotify", "spotify")]],
    *[{"name": n, "ats": "ashby", "token": t} for n, t in [
        ("Sarvam AI", "sarvam"), ("ElevenLabs", "elevenlabs"), ("Snowflake", "snowflake"), ("Commure", "Commure"),
        ("Notion", "notion")]],
    *[{"name": n, "ats": "smartrecruiters", "token": t} for n, t in [
        ("NielsenIQ", "NielsenIQ"), ("ServiceNow", "ServiceNow"), ("Experian", "Experian"), ("Freshworks", "Freshworks")]],
    *[{"name": n, "ats": "workday", "token": t} for n, t in [
        ("Adobe", "adobe.wd5.myworkdayjobs.com|adobe|external_experienced"),
        ("NVIDIA", "nvidia.wd5.myworkdayjobs.com|nvidia|NVIDIAExternalCareerSite"),
        ("Salesforce", "salesforce.wd12.myworkdayjobs.com|salesforce|External_Career_Site")]],
    {"name": "Amazon", "ats": "amazon", "token": "amazon"},
    {"name": "Microsoft", "ats": "microsoft", "token": "microsoft"},
]
NEEDS_ACCOUNT_ATS = {"workday", "amazon", "microsoft"}
SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head|architect|vp|"
                    r"distinguished|fellow)\b|\b(iii|iv|v)\b|\b[3-9]\b", re.I)
SEARCH_ATS = {"workday", "amazon", "microsoft"}       # boards that need a keyword search (too big to list)

_CITY_ALIASES = {"bangalore": "bangalore|bengaluru", "bengaluru": "bangalore|bengaluru",
                 "gurgaon": "gurgaon|gurugram", "remote": r"remote|work from home|anywhere"}


def location_ok(text: str, cities: list[str]) -> bool:
    """In one of your cities, remote-in-India, or just 'India'."""
    t = (text or "").lower()
    if not t:
        return False
    for c in cities:
        pat = _CITY_ALIASES.get(c.lower(), re.escape(c.lower()))
        if re.search(rf"\b({pat})\b", t):
            if c.lower() == "remote" and "india" not in t and \
                    not re.fullmatch(r"\s*(remote|anywhere|work from home)[\s,.-]*", t):
                continue                                      # "Remote - Washington D.C." etc.
            return True
    return bool(re.fullmatch(r"\s*(india|in|remote[ ,-]*india|india[ ,-]*remote)\s*", t))


def _ts(value) -> float:
    """Unix seconds from ISO strings, epoch ms or epoch s; 0 if unknown."""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    s = str(value).strip()
    for fmt in ("%B %d, %Y", "%Y-%m-%d"):              # Amazon: "November 20, 2026"
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""


# ---- parsers (pure: JSON in, postings out) ---------------------------------------------------------
def parse_greenhouse(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in data.get("jobs") or []:
        out.append(JobPosting(
            source="careers", external_id=f"gh:{company['token']}:{j['id']}", url=j.get("absolute_url", ""),
            title=j.get("title", ""), company=company["name"], location=(j.get("location") or {}).get("name", ""),
            posted_at=_date(_ts(j.get("first_published") or j.get("updated_at"))),
            description=html_to_text(_unescape(j.get("content") or "")), easy_apply=False,
            apply_url=j.get("absolute_url", ""), extra={"ats": "greenhouse"}))
    return out


def parse_lever(data: list, company: dict) -> list[JobPosting]:
    out = []
    for j in data or []:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location") or ""]
        lists = "\n".join(f"{l.get('text', '')}\n{html_to_text(l.get('content', ''))}" for l in j.get("lists") or [])
        desc = "\n\n".join(x for x in (j.get("descriptionPlain"), lists, j.get("additionalPlain")) if x)
        out.append(JobPosting(
            source="careers", external_id=f"lv:{company['token']}:{j['id']}", url=j.get("hostedUrl", ""),
            title=j.get("text", ""), company=company["name"], location=", ".join(l for l in locs if l),
            posted_at=_date(_ts(j.get("createdAt"))), description=desc.strip(), easy_apply=False,
            apply_url=j.get("applyUrl") or j.get("hostedUrl", ""), extra={"ats": "lever"}))
    return out


def parse_ashby(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in data.get("jobs") or []:
        locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
        if j.get("isRemote"):
            locs.append("Remote")
        out.append(JobPosting(
            source="careers", external_id=f"ab:{company['token']}:{j['id']}", url=j.get("jobUrl", ""),
            title=j.get("title", ""), company=company["name"], location=", ".join(l for l in locs if l),
            posted_at=_date(_ts(j.get("publishedAt"))),
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")), easy_apply=False,
            apply_url=j.get("applyUrl") or (j.get("jobUrl", "") + "/application"), extra={"ats": "ashby"}))
    return out


def parse_smartrecruiters(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in data.get("content") or []:
        loc = j.get("location") or {}
        where = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country", "").upper()) if x)
        if loc.get("remote"):
            where += ", Remote"
        url = f"https://jobs.smartrecruiters.com/{company['token']}/{j['id']}"
        out.append(JobPosting(
            source="careers", external_id=f"sr:{company['token']}:{j['id']}", url=url, title=j.get("name", ""),
            company=company["name"], location=where, posted_at=_date(_ts(j.get("releasedDate"))),
            experience_text=(j.get("experienceLevel") or {}).get("label", ""), easy_apply=False, apply_url=url,
            extra={"ats": "smartrecruiters"}))
    return out


def parse_workday(data: dict, company: dict) -> list[JobPosting]:
    host, tenant, site = company["token"].split("|")
    out = []
    for j in data.get("jobPostings") or []:
        if not j.get("externalPath"):
            continue
        url = f"https://{host}/en-US/{site}{j['externalPath']}"
        out.append(JobPosting(
            source="careers", external_id=f"wd:{company['token']}:{j['externalPath']}", url=url,
            title=j.get("title", ""), company=company["name"], location=j.get("locationsText", ""),
            posted_at=j.get("postedOn", ""), easy_apply=False, apply_url=url, extra={"ats": "workday"}))
    return out


def parse_amazon(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in data.get("jobs") or []:
        url = "https://www.amazon.jobs" + (j.get("job_path") or "")
        desc = "\n\n".join(html_to_text(j.get(k) or "") for k in ("description", "basic_qualifications",
                                                                    "preferred_qualifications"))
        out.append(JobPosting(
            source="careers", external_id=f"az:{j.get('id_icims') or j.get('id')}", url=url,
            title=j.get("title", ""), company="Amazon", location=j.get("normalized_location") or j.get("location", ""),
            posted_at=_date(_ts(j.get("posted_date"))), description=desc.strip(), easy_apply=False,
            apply_url=url, extra={"ats": "amazon"}))
    return out


def parse_microsoft(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in (data.get("data") or {}).get("positions") or []:
        url = j.get("positionUrl") or f"https://apply.careers.microsoft.com/careers/job/{j['id']}"
        if url.startswith("/"):
            url = "https://apply.careers.microsoft.com" + url
        out.append(JobPosting(
            source="careers", external_id=f"ms:{j['id']}", url=url, title=j.get("name", ""), company="Microsoft",
            location="; ".join(j.get("locations") or []), posted_at=_date(_ts(j.get("postedTs"))),
            easy_apply=False, apply_url=url, extra={"ats": "microsoft"}))
    return out


def _unescape(s: str) -> str:
    import html
    return html.unescape(s)


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby,
           "smartrecruiters": parse_smartrecruiters, "workday": parse_workday, "amazon": parse_amazon,
           "microsoft": parse_microsoft}


# ---- network ------------------------------------------------------------------------------------
def _get(url: str, body: dict | None = None, timeout: int = 30):
    headers = {"User-Agent": _UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace") or "null")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise SourceBlocked(f"career board rate limit (HTTP 429) at {urllib.parse.urlparse(url).netloc}") from e
        raise


def board_requests(company: dict, keywords: list[str]) -> list[tuple[str, dict | None]]:
    ats, t = company["ats"], company["token"]
    if ats == "greenhouse":
        return [(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs?content=true", None)]
    if ats == "lever":
        return [(f"https://api.lever.co/v0/postings/{t}?mode=json", None)]
    if ats == "ashby":
        return [(f"https://api.ashbyhq.com/posting-api/job-board/{t}", None)]
    if ats == "smartrecruiters":
        return [(f"https://api.smartrecruiters.com/v1/companies/{t}/postings?country=in&limit=100&offset={o}", None)
                for o in (0, 100)]
    if ats == "workday":
        host, tenant, site = t.split("|")
        return [(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                 {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": f"{kw} India"}) for kw in keywords]
    if ats == "amazon":
        return [("https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
            {"base_query": kw, "loc_query": "India", "result_limit": 50, "sort": "recent"}), None) for kw in keywords]
    if ats == "microsoft":
        return [("https://apply.careers.microsoft.com/api/pcsx/search?" + urllib.parse.urlencode(
            {"domain": "microsoft.com", "query": kw, "location": "India", "start": 0, "num": 20}), None)
            for kw in keywords]
    return []


class CareersSource:
    """Not query-driven: `fetch_all` reads every configured board once per run."""
    name = "careers"

    def __init__(self, settings: dict, fetch=_get, sleep=time.sleep):
        cfg = settings.get("careers") or {}
        self.companies = cfg.get("companies") or DEFAULT_COMPANIES
        self.max_age_days = int(cfg.get("max_age_days", 30))
        self.cities = (settings.get("search") or {}).get("locations") or ["Bangalore", "Remote"]
        self.keywords = cfg.get("keywords") or ["software engineer", "machine learning", "full stack", "python",
                                                "react", "AI engineer"]
        self.skip_senior = bool(cfg.get("skip_senior_titles", True))
        self._fetch, self._sleep = fetch, sleep

    def fetch_all(self, log=print) -> list[JobPosting]:
        out, seen = [], set()
        cutoff = time.time() - self.max_age_days * 86400
        for c in self.companies:
            got = 0
            for url, body in board_requests(c, self.keywords):
                try:
                    data = self._fetch(url, body)
                except Exception as e:              # one board failing (incl. a 429) skips only that company
                    log(f"[careers] {c['name']}: {str(e).splitlines()[0][:80]}")
                    break
                for p in PARSERS[c["ats"]](data, c):
                    if p.external_id in seen or not location_ok(p.location, self.cities):
                        continue
                    if self.skip_senior and SENIOR.search(p.title):
                        continue                    # boards rarely state years; these need 5+ (you have ~1.5)
                    ts = _ts(p.posted_at)
                    if (ts and ts < cutoff) or "30+ days" in p.posted_at.lower():
                        continue
                    seen.add(p.external_id)
                    out.append(p)
                    got += 1
                self._sleep(3 if c["ats"] in SEARCH_ATS else 0.5)   # keyword-search boards rate-limit quickly
            if got:
                log(f"[careers] {c['name']}: {got} openings in your cities")
        return out

    def search(self, keywords: str, location: str, page: int = 0) -> list[JobPosting]:
        return []                                   # discovery calls fetch_all() instead

    def details(self, p: JobPosting) -> JobPosting:
        kind, _, rest = p.external_id.partition(":")
        if kind == "sr":
            token, pid = rest.rsplit(":", 1)
            d = self._fetch(f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{pid}", None)
            secs = ((d.get("jobAd") or {}).get("sections") or {})
            p.description = "\n\n".join(html_to_text((secs.get(k) or {}).get("text", ""))
                                        for k in ("jobDescription", "qualifications", "additionalInformation")).strip()
            p.apply_url = d.get("applyUrl") or p.apply_url
        elif kind == "wd":
            token, path = rest.split(":", 1)
            host, tenant, site = token.split("|")
            d = self._fetch(f"https://{host}/wday/cxs/{tenant}/{site}{path}", None)
            info = d.get("jobPostingInfo") or {}
            p.description = html_to_text(info.get("jobDescription", ""))
            p.posted_at = info.get("startDate", p.posted_at)
        elif kind == "ms":
            d = self._fetch("https://apply.careers.microsoft.com/api/pcsx/position_details?"
                            + urllib.parse.urlencode({"position_id": rest, "domain": "microsoft.com"}), None)
            d = d.get("data") or {}
            p.description = html_to_text(d.get("jobDescription", ""))
            if d.get("publicUrl"):
                p.url = p.apply_url = d["publicUrl"]
        return p
