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
    # added 2026-11-26 (verified: India openings, public endpoints)
    *[{"name": n, "ats": "smartrecruiters", "token": t} for n, t in [
        ("Swiggy", "swiggy"), ("PhonePe", "PHONEPELIMITED"), ("Wise", "wise")]],
    *[{"name": n, "ats": "greenhouse", "token": t} for n, t in [("Glean", "gleanwork"), ("Zeta Global", "zetaglobal")]],
    {"name": "Atlan", "ats": "ashby", "token": "atlan"},
    *[{"name": n, "ats": "workday", "token": t} for n, t in [
        ("Cisco", "cisco.wd5.myworkdayjobs.com|cisco|Cisco_Careers"),
        ("Intel", "intel.wd1.myworkdayjobs.com|intel|External"),
        ("Visa", "visa.wd5.myworkdayjobs.com|visa|Visa"),
        ("Mastercard", "mastercard.wd1.myworkdayjobs.com|mastercard|CorporateCareers"),
        ("PayPal", "paypal.wd1.myworkdayjobs.com|paypal|jobs"),
        ("HP", "hp.wd5.myworkdayjobs.com|hp|ExternalCareerSite"),
        ("Expedia", "expedia.wd108.myworkdayjobs.com|expedia|search"),
        ("BrowserStack", "browserstack.wd3.myworkdayjobs.com|browserstack|External")]],
    *[{"name": n, "ats": "eightfold", "token": t} for n, t in [
        ("Qualcomm", "qualcomm.eightfold.ai|qualcomm.com"), ("Micron", "micron.eightfold.ai|micron.com"),
        ("Morgan Stanley", "morganstanley.eightfold.ai|morganstanley.com")]],
    *[{"name": n, "ats": "oracle", "token": t} for n, t in [
        ("JPMorgan Chase", "jpmc.fa.oraclecloud.com|CX_1001|300000000289360"),
        ("Oracle", "eeho.fa.us2.oraclecloud.com|CX_45001|300000000106947"),
        ("Texas Instruments", "edbz.fa.us2.oraclecloud.com|CX|300000000361484"),
        ("American Express", "egug.fa.us2.oraclecloud.com|CX_1|300000000228786"),
        ("Dell", "enterpriseplatform.dell.com|careers|300000000471053")]],
    *[{"name": n, "ats": "jibe", "token": t} for n, t in [("AMD", "careers.amd.com"), ("Booking.com", "jobs.booking.com")]],
    {"name": "Goldman Sachs", "ats": "goldman", "token": "goldman"},
    {"name": "IBM", "ats": "ibm", "token": "ibm"},
    {"name": "Google", "ats": "google", "token": "google"},
    {"name": "Atlassian", "ats": "atlassian", "token": "atlassian"},
]
NEEDS_ACCOUNT_ATS = {"workday", "amazon", "microsoft", "eightfold", "oracle", "goldman", "ibm", "google"}
SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head|architect|vp|"
                    r"distinguished|fellow)\b|\b(iii|iv|v)\b|\b[3-9]\b", re.I)
SEARCH_ATS = {"workday", "amazon", "microsoft", "eightfold", "oracle", "google", "ibm"}       # boards that need a keyword search (too big to list)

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
    return bool(re.fullmatch(r"\s*(india|in|remote[ ,-]*india|india[ ,-]*remote|india \(multiple locations\))\s*", t))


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


def parse_eightfold(data: dict, company: dict) -> list[JobPosting]:
    """Eightfold PCSX boards (Qualcomm, Micron, Morgan Stanley; token 'host|domain')."""
    host, _domain = company["token"].split("|")
    out = []
    for j in (data.get("data") or {}).get("positions") or []:
        url = j.get("positionUrl") or f"/careers/job/{j['id']}"
        if url.startswith("/"):
            url = f"https://{host}{url}"
        out.append(JobPosting(
            source="careers", external_id=f"ef:{company['token']}:{j['id']}", url=url, title=j.get("name", ""),
            company=company["name"], location="; ".join(j.get("locations") or []),
            posted_at=_date(_ts(j.get("postedTs"))), easy_apply=False, apply_url=url, extra={"ats": "eightfold"}))
    return out


def parse_oracle(data: dict, company: dict) -> list[JobPosting]:
    """Oracle Cloud HCM candidate sites (JPMorgan Chase, Oracle, TI, American Express, Dell)."""
    host, site, _loc = company["token"].split("|")
    out = []
    for item in data.get("items") or []:
        for j in item.get("requisitionList") or []:
            url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}"
            out.append(JobPosting(
                source="careers", external_id=f"or:{host}|{site}:{j['Id']}", url=url, title=j.get("Title", ""),
                company=company["name"], location=j.get("PrimaryLocation") or "India",
                posted_at=(j.get("PostedDate") or "")[:10], easy_apply=False, apply_url=url, extra={"ats": "oracle"}))
    return out


def parse_jibe(data: dict, company: dict) -> list[JobPosting]:
    """Jibe boards (AMD, Booking Holdings): descriptions included."""
    host = company["token"]
    out = []
    for item in data.get("jobs") or []:
        j = item.get("data") or item
        slug = j.get("slug") or j.get("req_id") or ""
        url = f"https://{host}/jobs/{slug}"
        out.append(JobPosting(
            source="careers", external_id=f"jb:{host}:{slug}", url=url, title=j.get("title", ""),
            company=company["name"], location=j.get("full_location") or ", ".join(
                x for x in (j.get("city"), j.get("country")) if x),
            posted_at=(j.get("posted_date") or "")[:10], description=html_to_text(j.get("description") or ""),
            easy_apply=False, apply_url=j.get("apply_url") or url, extra={"ats": "jibe"}))
    return out


def parse_goldman(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for j in (((data.get("data") or {}).get("roleSearch") or {}).get("items")) or []:
        src = (j.get("externalSource") or {}).get("sourceId") or j.get("roleId")
        url = f"https://higher.gs.com/roles/{src}"
        locs = ", ".join(x for l in j.get("locations") or [] for x in (l.get("city"), l.get("country")) if x)
        out.append(JobPosting(
            source="careers", external_id=f"gs:{j.get('roleId')}", url=url, title=j.get("jobTitle", ""),
            company="Goldman Sachs", location=locs, posted_at=(j.get("lastPostedDate") or "")[:10],
            description=html_to_text(j.get("descriptionHtml") or ""), easy_apply=False, apply_url=url,
            extra={"ats": "goldman"}))
    return out


def parse_ibm(data: dict, company: dict) -> list[JobPosting]:
    out = []
    for h in ((data.get("hits") or {}).get("hits")) or []:
        j = h.get("_source") or {}
        if not j.get("url"):
            continue
        out.append(JobPosting(
            source="careers", external_id=f"ibm:{j['url']}", url=j["url"], title=j.get("title", ""), company="IBM",
            location=(j.get("field_keyword_19") or "India").replace(", IN", ", India"),
            posted_at=(j.get("dcdate") or "")[:10], easy_apply=False, apply_url=j["url"], extra={"ats": "ibm"}))
    return out


def parse_google(html_text: str, company: dict) -> list[JobPosting]:
    """careers.google.com results page: the job list is embedded as AF_initDataCallback 'ds:1'."""
    m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel:", html_text or "", re.S)
    if not m:
        return []
    try:
        jobs = json.loads(m.group(1))[0] or []
    except ValueError:
        return []
    out = []
    for j in jobs:
        try:
            jid, title = j[0], j[1]
            desc = "\n\n".join(html_to_text((j[k] or [None, ""])[1] or "") for k in (3, 4, 10) if len(j) > k and j[k])
            locs = "; ".join(l[0] for l in (j[9] or []) if l)
            created = (j[12] or [0])[0] if len(j) > 12 and j[12] else 0
        except (IndexError, TypeError):
            continue
        url = f"https://www.google.com/about/careers/applications/jobs/results/{jid}"
        out.append(JobPosting(source="careers", external_id=f"gg:{jid}", url=url, title=title, company="Google",
                              location=locs, posted_at=_date(_ts(created)), description=desc.strip(),
                              easy_apply=False, apply_url=url, extra={"ats": "google"}))
    return out


def parse_atlassian(data, company: dict) -> list[JobPosting]:
    out = []
    for j in (data if isinstance(data, list) else data.get("postings") or data.get("jobs") or []):
        locs = "; ".join(j.get("locations") or [])
        if "india" not in locs.lower():
            continue
        portal = (j.get("portalJobPost") or {})
        url = portal.get("portalUrl") or "https://www.atlassian.com/company/careers/all-jobs"
        desc = "\n\n".join(html_to_text(j.get(k) or "") for k in ("overview", "responsibilities", "qualifications"))
        out.append(JobPosting(source="careers", external_id=f"at:{j.get('id')}", url=url, title=j.get("title", ""),
                              company="Atlassian", location=locs, posted_at=(portal.get("updatedDate") or "")[:10],
                              description=desc.strip(), easy_apply=False, apply_url=url, extra={"ats": "atlassian"}))
    return out


def _unescape(s: str) -> str:
    import html
    return html.unescape(s)


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby,
           "smartrecruiters": parse_smartrecruiters, "workday": parse_workday, "amazon": parse_amazon,
           "microsoft": parse_microsoft, "eightfold": parse_eightfold, "oracle": parse_oracle, "jibe": parse_jibe,
           "goldman": parse_goldman, "ibm": parse_ibm, "google": parse_google, "atlassian": parse_atlassian}

_GS_QUERY = ("query GetRoles($searchQueryInput: RoleSearchQueryInput!) { roleSearch(searchQueryInput: $searchQueryInput)"
             " { totalCount items { roleId jobTitle jobFunction division locations { city state country } "
             "lastPostedDate descriptionHtml externalSource { sourceId } } } }")


# ---- network ------------------------------------------------------------------------------------
_ORIGINS = {"api-higher.gs.com": "https://higher.gs.com", "www-api.ibm.com": "https://www.ibm.com"}


def _decode(raw: str):
    try:
        return json.loads(raw or "null")
    except ValueError:
        return raw                                  # HTML pages (Google) are parsed by their parser


def _curl(url: str, body: dict | None, headers: dict, timeout: int):
    """Workday answers urllib with 429/maintenance pages after a few calls but serves curl fine."""
    import subprocess
    cmd = ["curl", "-s", "-m", str(timeout), "-A", _UA]
    for k, v in headers.items():
        if k != "User-Agent":
            cmd += ["-H", f"{k}: {v}"]
    if body is not None:
        cmd += ["-X", "POST", "--data", json.dumps(body)]
    r = subprocess.run(cmd + [url], capture_output=True, timeout=timeout + 5)
    return _decode(r.stdout.decode("utf-8", errors="replace"))


def _get(url: str, body: dict | None = None, timeout: int = 30):
    host = urllib.parse.urlparse(url).netloc
    headers = {"User-Agent": _UA, "Accept": "application/json, text/html;q=0.8"}
    if host in _ORIGINS:
        headers["Origin"] = _ORIGINS[host]
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _decode(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 429 and "myworkdayjobs.com" in host:
            out = _curl(url, body, headers, timeout)
            if isinstance(out, dict):
                return out
        if e.code == 429:
            raise SourceBlocked(f"career board rate limit (HTTP 429) at {host}") from e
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
    if ats == "eightfold":
        host, domain = t.split("|")
        return [(f"https://{host}/api/pcsx/search?" + urllib.parse.urlencode(
            {"domain": domain, "query": kw, "location": "India", "start": 0}), None) for kw in keywords]
    if ats == "oracle":
        host, site, loc = t.split("|")
        return [(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                 f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},"
                 f"facetsList=LOCATIONS,limit=25,offset=0,locationId={loc},sortBy=POSTING_DATES_DESC,"
                 f"keyword={urllib.parse.quote(kw)}", None) for kw in keywords]
    if ats == "jibe":
        return [(f"https://{t}/api/jobs?location=India&page={p}&limit=100", None) for p in (1, 2, 3)]
    if ats == "goldman":
        return [("https://api-higher.gs.com/gateway/api/v1/graphql", {
            "operationName": "GetRoles", "query": _GS_QUERY, "variables": {"searchQueryInput": {
                "page": {"pageSize": 100, "pageNumber": 0}, "sort": {"sortStrategy": "POSTED_DATE", "sortOrder": "DESC"},
                "filters": [{"filterCategoryType": "LOCATION", "filters": [{"filter": "India", "subFilters": []}]}],
                "experiences": ["EARLY_CAREER", "PROFESSIONAL"], "searchTerm": ""}}})]
    if ats == "ibm":
        return [("https://www-api.ibm.com/search/api/v2", {
            "appId": "careers", "scopes": ["careers2"], "query": {"bool": {"must": []}},
            "post_filter": {"bool": {"must": [{"term": {"field_keyword_05": "India"}}]}}, "size": 100, "from": f,
            "sort": [{"dcdate": "desc"}], "lang": "zz", "localeSelector": {}, "sm": {"query": "", "lang": "zz"},
            "_source": ["title", "url", "description", "dcdate", "field_keyword_05", "field_keyword_08",
                        "field_keyword_17", "field_keyword_19"]}) for f in (0, 100)]
    if ats == "google":
        return [("https://www.google.com/about/careers/applications/jobs/results/?location=India&q=&sort_by=date"
                 f"&page={p}", None) for p in (1, 2, 3)]
    if ats == "atlassian":
        return [("https://www.atlassian.com/endpoint/careers/listings", None)]
    return []


def workday_india_facets(fetch, company: dict) -> dict:
    """Workday's own India location ids (searchText 'India' also matches description text)."""
    host, tenant, site = company["token"].split("|")
    data = fetch(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                 {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    country, cities = None, []
    for f in (data or {}).get("facets") or []:
        values = f.get("values") or []
        for v in values:                                         # facets can be nested one level
            values += v.get("values") or []
        hits = [v["id"] for v in values if v.get("id") and re.search(r"\bindia\b", v.get("descriptor", ""), re.I)
                and "indiana" not in v.get("descriptor", "").lower()]
        if not hits:
            continue
        if re.search(r"country", f.get("facetParameter", ""), re.I):
            country = (f["facetParameter"], hits)
        elif f.get("facetParameter") == "locations":
            cities = hits
    if country:
        return {country[0]: country[1]}
    return {"locations": cities} if cities else {}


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
            reqs = board_requests(c, self.keywords)
            india_facet = False
            if c["ats"] == "workday":
                try:
                    facets = workday_india_facets(self._fetch, c)
                except Exception as e:
                    log(f"[careers] {c['name']}: {str(e).splitlines()[0][:80]}")
                    continue
                if facets:
                    india_facet = True
                    reqs = [(u, {**b, "appliedFacets": facets, "searchText": b["searchText"].replace(" India", "")})
                            for u, b in reqs]
                self._sleep(3)
            for url, body in reqs:
                try:
                    data = self._fetch(url, body)
                except Exception as e:              # one board failing (incl. a 429) skips only that company
                    log(f"[careers] {c['name']}: {str(e).splitlines()[0][:80]}")
                    break
                for p in PARSERS[c["ats"]](data, c):
                    if india_facet and re.fullmatch(r"\d+ locations", p.location.strip(), re.I):
                        p.location = "India (multiple locations)"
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
        try:
            return self._details(p)
        except SourceBlocked as e:      # one company's rate limit must not pause all ~80 boards for a day
            raise RuntimeError(str(e)) from e

    def _details(self, p: JobPosting) -> JobPosting:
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
        elif kind == "ef":
            token, pid = rest.rsplit(":", 1)
            host, domain = token.split("|")
            d = self._fetch(f"https://{host}/api/pcsx/position_details?"
                            + urllib.parse.urlencode({"position_id": pid, "domain": domain, "hl": "en"}), None)
            d = d.get("data") or {}
            p.description = html_to_text(d.get("jobDescription", ""))
            if d.get("publicUrl"):
                p.url = p.apply_url = d["publicUrl"]
        elif kind == "or":
            token, rid = rest.rsplit(":", 1)
            host, site = token.split("|")
            d = self._fetch(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?"
                            f'expand=all&onlyData=true&finder=ById;Id="{rid}",siteNumber={site}', None)
            item = (d.get("items") or [{}])[0]
            p.description = "\n\n".join(html_to_text(item.get(k) or "") for k in (
                "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")).strip()
        elif kind == "ibm":                                  # search gives only a snippet: read the job page
            page = self._fetch(p.url, None)
            if isinstance(page, str):
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(page, "html.parser")
                main = soup.find("main") or soup.find(attrs={"class": re.compile("job|description", re.I)}) or soup.body
                p.description = html_to_text(str(main))[:15000] if main else ""
        return p
