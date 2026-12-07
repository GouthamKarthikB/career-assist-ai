"""Listing discovery: run searches, pre-filter cheaply, store in the tracker, fetch full descriptions.

Politeness rules (keep the accounts and IP in good standing):
  * a random pause between EVERY request (discovery.delay_seconds)
  * a cap on searches and description fetches per run
  * searches rotate - the least recently run (keywords, location) pairs go first
  * a source that rate-limits or challenges us is dropped for the rest of the run
"""
from __future__ import annotations

import random
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass

from .blocklist import Blocklist
from .config import experience_years
from .sources import JobPosting, SourceBlocked, experience_min_years, salary_max_lpa
from .tracker import Tracker

DEFAULTS = {
    "sources": ["linkedin", "naukri"],
    "posted_within_days": 3,
    "pages_per_query": 1,
    "max_queries_per_run": 12,       # per source
    "max_details_per_run": 60,       # per source
    "delay_seconds": [4, 9],
    "linkedin_experience_levels": [2, 3],
}
DEFAULT_TITLE_EXCLUDE = ["lead", "principal", "architect", "manager", "director", "head", "staff",
                         "intern", "internship", "trainee", "fresher", "freshers", "vp", "sales", "representative",
                         "trainer", "mentor", "faculty", "instructor", "teacher", "tutor", "apprentice",
                         "senior", "sr", "tester", "testing", "evaluator", "annotator", "qa",
                         # roles built on a stack the profile doesn't have (data: a .NET and a Salesforce role
                         # scored 65+ on React/MySQL overlap alone and were applied to)
                         ".net", "dotnet", "c#", "php", "salesforce", "sap", "abap", "servicenow", "golang",
                         "ruby", "ios", "android", "flutter", "kotlin", "swift", "embedded", "firmware", "bsp",
                         "cpu", "mainframe", "cobol", "magento", "wordpress", "unity"]


# Words that say nothing about the kind of role - ignored when deciding if a title is relevant.
_GENERIC_TITLE_WORDS = {"engineer", "engineers", "developer", "developers", "senior", "junior", "sr", "jr",
                        "software", "app", "application", "and", "with", "the", "of", "i", "ii", "iii", "sde"}
# Extra role words per track, on top of the words in your track titles.
TRACK_EXTRA_WORDS = {
    "ai": ["ai", "ml", "aiml", "artificial", "intelligence", "llm", "llms", "llmops", "mlops", "genai",
           "nlp", "deep", "scientist", "vision", "rag"],
    "fullstack": ["fullstack", "full", "stack", "frontend", "front", "react", "reactjs", "native", "mern",
                  "javascript", "typescript", "nextjs"],
    "backend": ["backend", "back", "python", "django", "java", "spring", "springboot", "fastapi", "flask"],
}


def _title_words(title: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#]+", title.lower()))


def relevance_words(settings: dict) -> set[str]:
    """Role words from every track: a listing title must contain at least one of them."""
    search = settings.get("search") or {}
    words: set[str] = set(search.get("relevance_keywords") or [])
    for track, titles in (search.get("tracks") or {}).items():
        words.update(TRACK_EXTRA_WORDS.get(track, []))
        for t in titles:
            words.update(_title_words(t))
    return {w.lower() for w in words} - _GENERIC_TITLE_WORDS


def is_relevant_title(title: str, settings: dict) -> bool:
    if not (settings.get("search") or {}).get("require_relevant_title", True):
        return True
    words = relevance_words(settings)
    # "(Full Time)" is the job type, not "Full Stack": it let a sales role through (2026-11-27)
    tw = _title_words(re.sub(r"full[\s-]*time|part[\s-]*time", " ", title, flags=re.I))
    # Generic SDE / software engineer titles are your core role - let the JD scoring decide.
    if "sde" in tw or ("software" in tw and tw & {"engineer", "developer", "development", "engineering"}):
        return True
    # web / app / platform engineers are your kind of role too (scoring decides). Widened 2026-11-27.
    if "engineer" in tw and tw & {"web", "application", "applications", "backend", "frontend", "platform",
                                  "product", "founding", "api", "applied", "forward"}:
        return True
    return not words or bool(tw & words)


MIN_DESCRIPTION_CHARS = 250   # below this a score would be a guess from the title

_FOREIGN_ONLY = re.compile(
    r"united states (wage|salary|pay) range|(must|should) (be )?(reside|located|based|live) in the "
    r"(u\.?s\.?a?|united states|uk|united kingdom|eu|europe|canada)|\bu\.?s\.? citizens?(hip)? (only|required)|"
    r"(authorized|eligible) to work in the (u\.?s\.?a?|united states|uk|canada)\b(?! or india)|"
    r"\$\s?\d{2,3},\d{3}\s*(-|–|to)\s*\$\s?\d{2,3},\d{3}", re.I)


def looks_foreign_only(description: str) -> bool:
    """Remote roles that are really limited to another country (US pay bands, 'must reside in the US')."""
    return bool(_FOREIGN_ONLY.search(description)) and not re.search(r"\bindia\b|bengaluru|bangalore|hyderabad|"
                                                                     r"chennai|pune|\binr\b|\blpa\b|lakhs?", description, re.I)


def discovery_settings(settings: dict) -> dict:
    return {**DEFAULTS, **(settings.get("discovery") or {})}


@dataclass(frozen=True)
class Query:
    track: str
    keywords: str
    location: str


def build_queries(settings: dict) -> list[Query]:
    search = settings.get("search") or {}
    return [Query(track, kw, loc)
            for track, titles in (search.get("tracks") or {}).items()
            for kw in titles
            for loc in search.get("locations") or ["Bangalore"]]


def prefilter(p: JobPosting, blocklist: Blocklist, settings: dict, years: float) -> tuple[str, str]:
    """Cheap checks on the search card, before spending a request/LLM call. Returns (status, reason)."""
    if hit := blocklist.match(p.company) or next(iter(blocklist.scan_text(p.title)), None):
        return "blocked", f"blocklist entry '{hit}'"
    search = settings.get("search") or {}
    title = p.title.lower()
    for word in search.get("title_exclude", DEFAULT_TITLE_EXCLUDE):
        if re.search(rf"(?<![a-z0-9]){re.escape(word.lower())}(?![a-z0-9])", title):
            return "skipped", f"title contains '{word}'"
    if not is_relevant_title(p.title, settings):
        return "skipped", "title not related to your tracks"
    floor = (settings.get("salary") or {}).get("min_lpa", 0)
    top = salary_max_lpa(p.salary_text)
    if top is not None and top < floor:
        return "skipped", f"salary up to {top:g} LPA < {floor:g}"
    gap = float(search.get("max_experience_gap", 1.5))
    need = experience_min_years(p.experience_text)
    if need is not None and need > years + gap:
        return "skipped", f"needs {need:g}+ yrs (you have {years:g})"
    return "new", ""


class Pacer:
    def __init__(self, delay_range, sleep=time.sleep):
        self.lo, self.hi = (float(x) for x in delay_range)
        self._sleep = sleep
        self._first = True

    def wait(self) -> None:
        if not self._first:
            self._sleep(random.uniform(self.lo, self.hi))
        self._first = False


def _open_sources(names, settings, years, stack: ExitStack, headless: bool) -> dict:
    shared = {}

    def browser():                     # one persistent profile can only be opened once - share it
        if "ctx" not in shared:
            from .browser import browser_context
            shared["ctx"] = stack.enter_context(browser_context(headless=headless))
        return shared["ctx"]

    out = {}
    for name in names:
        if name == "linkedin":
            from .sources.linkedin import LinkedInSource
            out[name] = LinkedInSource(settings)
        elif name == "naukri":
            from .sources.naukri import NaukriSource
            out[name] = NaukriSource(settings, browser(), years)
        elif name == "hirist":
            from .sources.hirist import HiristSource
            out[name] = HiristSource(settings)
        elif name == "instahyre":
            from .sources.instahyre import InstahyreSource
            out[name] = InstahyreSource(settings, years, context_factory=browser)
        elif name == "careers":
            from .sources.careers import CareersSource
            out[name] = CareersSource(settings)
        else:
            raise SystemExit(f"unknown source '{name}' (use linkedin, naukri, hirist or instahyre)")
    return out


def run_discovery(tracker: Tracker, settings: dict, profile: dict, sources: list[str] | None = None,
                  max_queries: int | None = None, fetch_details: bool = True, headless: bool = False,
                  log=print, sleep=time.sleep, source_objects: dict | None = None) -> dict:
    cfg = discovery_settings(settings)
    names = sources or cfg["sources"]
    years = experience_years(profile)
    blocklist = Blocklist.from_settings(settings)
    pacer = Pacer(cfg["delay_seconds"], sleep)
    max_q = max_queries or int(cfg["max_queries_per_run"])
    totals = {"searched": 0, "found": 0, "new": 0, "prefiltered": 0, "duplicates": 0, "details": 0, "blocked": 0}

    with ExitStack() as stack:
        srcs = source_objects or _open_sources(names, settings, years, stack, headless)
        for name, src in srcs.items():
            cooldown = _cooldown_until(tracker, name)
            if cooldown:
                log(f"[{name}] skipped: rate-limited earlier, cooling down until {cooldown}")
                continue
            try:
                if hasattr(src, "fetch_all"):          # company career boards: read whole boards once
                    _ingest_all(name, src, tracker, settings, years, blocklist, totals, log)
                else:
                    _search_source(name, src, tracker, settings, cfg, years, blocklist, pacer,
                                   int((cfg.get("max_queries_per_source") or {}).get(name, max_q)), totals, log)
                if fetch_details:
                    _fetch_details(name, src, tracker, blocklist, pacer, int(cfg["max_details_per_run"]), totals, log)
            except SourceBlocked as e:
                log(f"[{name}] stopped: {e}")
                if "429" in str(e) or "999" in str(e):
                    tracker.log_event(None, f"ratelimit:{name}", str(e))   # back off for COOLDOWN_HOURS
    return totals


COOLDOWN_HOURS = 24


def _cooldown_until(tracker, name: str) -> str:
    """After a rate-limit response, leave that source alone for a day instead of hammering it again."""
    from datetime import datetime, timedelta

    last = tracker.db.execute("SELECT MAX(at) FROM events WHERE kind = ?", (f"ratelimit:{name}",)).fetchone()[0]
    if not last:
        return ""
    until = datetime.fromisoformat(last) + timedelta(hours=COOLDOWN_HOURS)
    return until.strftime("%d %b %H:%M") if until > datetime.now() else ""


def guess_track(title: str, settings: dict) -> str:
    """The search track whose titles share the most words with this job title."""
    words = _title_words(title)
    best, best_n = "", 0
    for track, titles in ((settings.get("search") or {}).get("tracks") or {}).items():
        n = len(words & set().union(*(_title_words(t) for t in titles))) if titles else 0
        if n > best_n:
            best, best_n = track, n
    return best


def _ingest_all(name, src, tracker, settings, years, blocklist, totals, log):
    postings = src.fetch_all(log=log)
    totals["searched"] += 1
    totals["found"] += len(postings)
    for p in postings:
        status, reason = prefilter(p, blocklist, settings, years)
        if status == "new" and p.description and (hits := blocklist.scan_text(p.description)):
            status, reason = "blocked", f"mentions blocklisted company {hits}"
        if status == "new" and p.description and looks_foreign_only(p.description):
            status, reason = "skipped", "role appears restricted to another country (e.g. US-only)"
        job_id, created = tracker.add_posting(p, track=guess_track(p.title, settings), query="career boards",
                                              status=status, reason=reason)
        if not created:
            continue
        final = tracker.get(job_id)["status"]
        totals["new"] += final == "new"
        totals["prefiltered"] += final in ("skipped", "blocked")
        totals["blocked"] += final == "blocked"
        totals["duplicates"] += final == "duplicate"
    tracker.record_search(name, "career boards", "all", len(postings))
    log(f"[{name}] {len(postings)} openings on company career boards")


def _search_source(name, src, tracker, settings, cfg, years, blocklist, pacer, max_q, totals, log):
    queries = sorted(build_queries(settings), key=lambda q: tracker.last_searched(name, q.keywords, q.location))
    for q in queries[:max_q]:
        found = 0
        for page in range(int(cfg["pages_per_query"])):
            pacer.wait()
            try:
                postings = src.search(q.keywords, q.location, page)
            except SourceBlocked:
                raise
            except Exception as e:      # one failed page (network blip, timeout) must not end discovery
                log(f"[{name}] {q.keywords} @ {q.location}: search failed ({str(e).splitlines()[0][:100]})")
                failures = totals.setdefault("search_failures", 0) + 1
                totals["search_failures"] = failures
                if failures >= 4:
                    raise SourceBlocked(f"{failures} failed searches - network or site problem") from e
                break
            totals["searched"] += 1
            found += len(postings)
            for p in postings:
                status, reason = prefilter(p, blocklist, settings, years)
                job_id, created = tracker.add_posting(p, track=q.track, query=f"{q.keywords} @ {q.location}",
                                                      status=status, reason=reason)
                if not created:
                    continue
                final = tracker.get(job_id)["status"]
                totals["new"] += final == "new"
                totals["prefiltered"] += final in ("skipped", "blocked")
                totals["blocked"] += final == "blocked"
                totals["duplicates"] += final == "duplicate"
            if not postings:
                break
        totals["found"] += found
        tracker.record_search(name, q.keywords, q.location, found)
        log(f"[{name}] {q.keywords} @ {q.location}: {found} listings")


def _fetch_details(name, src, tracker, blocklist, pacer, limit, totals, log):
    rows = tracker.needing_details(name, limit)
    if rows:
        log(f"[{name}] fetching {len(rows)} job descriptions...")
    for row in rows:
        p = JobPosting(source=row["source"], external_id=row["external_id"], url=row["url"],
                       title=row["title"], company=row["company"], location=row["location"],
                       posted_at=row["posted_at"], salary_text=row["salary_text"],
                       experience_text=row["experience_text"],
                       skills=[s for s in row["skills"].split(", ") if s])
        pacer.wait()
        try:
            p = src.details(p)
        except SourceBlocked:
            raise
        except Exception as e:  # one bad page shouldn't kill the run
            log(f"[{name}] #{row['id']} detail fetch failed: {e}")
            continue
        tracker.save_details(row["id"], p)
        totals["details"] += 1
        if not p.description:
            tracker.set_status(row["id"], "skipped", "no description (posting closed or unreadable)")
        elif hits := blocklist.scan_text(p.description) or ([h] if (h := blocklist.match(p.company)) else []):
            tracker.set_status(row["id"], "blocked", f"mentions blocklisted company {hits}")
            totals["blocked"] += 1


def profile_skills(profile: dict) -> list[str]:
    out = []
    for v in (profile.get("skills") or {}).values():
        for x in (v if isinstance(v, list) else str(v).split(",")):
            x = str(x).strip().lower()
            if len(x) >= 2 and x not in out:
                out.append(x)
    return out


def prefit(row, profile: dict) -> float:
    """Cheap, LLM-free estimate of fit: share of the profile's skills the job text mentions, plus a
    bonus for title words of your tracks. Only used to ORDER the scoring queue."""
    text = f"{row['title']} {row['description'] or ''}".lower()
    skills = profile_skills(profile)
    hits = sum(1 for s in skills if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", text))
    title_bonus = 3 if re.search(r"\b(sde\d?|software|developer|engineer)\b", row["title"].lower()) else 0
    top_company = 6 if row["source"] == "careers" else 0       # big companies' own boards go first
    ai = 10 if is_ai_title(row["title"]) else 0                 # user's focus (2026-11-27): AI roles first
    return hits + title_bonus + top_company + ai


_AI_TITLE = re.compile(r"(?<![a-z])(ai|ml|llm|genai|gen ai|nlp|mlops|llmops|machine learning|artificial intelligence|"
                       r"generative|deep learning|data scien\w*|computer vision|agentic|applied scientist)(?![a-z])", re.I)


def is_ai_title(title: str) -> bool:
    return bool(_AI_TITLE.search(title or ""))


def score_pending(tracker: Tracker, profile: dict, settings: dict, limit: int = 20, log=print,
                  sleep=time.sleep, prioritize: bool = True) -> dict:
    """Run the Gemini JD analysis + deterministic score on discovered jobs that have a description."""
    import json

    from .evaluate import evaluate

    delay = float((settings.get("scoring") or {}).get("delay_seconds", 7))
    if prioritize:      # the free LLM quota is small: spend it on the likeliest matches first
        rows = sorted(tracker.needing_score(1000), key=lambda r: -prefit(r, profile))[:limit]
    else:
        rows = tracker.needing_score(limit)
    counts = {"shortlisted": 0, "skipped": 0, "blocked": 0, "failed": 0}
    failures_in_row = 0
    first = True
    for row in rows:
        if not is_relevant_title(row["title"], settings):     # listings stored before this filter existed
            tracker.set_status(row["id"], "skipped", "title not related to your tracks")
            counts["skipped"] += 1
            continue
        if looks_foreign_only(row["description"] or ""):
            tracker.set_status(row["id"], "skipped", "role appears restricted to another country (e.g. US-only)")
            counts["skipped"] += 1
            continue
        if len((row["description"] or "").strip()) < MIN_DESCRIPTION_CHARS:
            tracker.set_status(row["id"], "needs_review", "description too short to score reliably - check manually")
            counts["skipped"] += 1
            continue
        if not first:
            sleep(delay)
        first = False
        try:
            ev = evaluate(row["description"], profile, settings, company_hint=row["company"])
        except SystemExit:
            raise
        except Exception as e:
            counts["failed"] += 1
            failures_in_row += 1
            log(f"#{row['id']} scoring failed: {e}")
            if failures_in_row >= 3:
                log("3 failures in a row - stopping (check your API key / quota).")
                break
            continue
        failures_in_row = 0
        analysis = json.loads(ev.analysis.model_dump_json()) if ev.analysis is not None else None
        tracker.save_evaluation(row["id"], status=ev.status, reason=ev.reason, score=ev.score,
                                verdict=ev.verdict, salary_ok=ev.salary_ok, analysis=analysis)
        counts[ev.status] += 1
        log(f"#{row['id']:<5} {ev.verdict:<7} {'' if ev.score is None else ev.score:>3}  "
            f"{row['title'][:45]} @ {row['company'][:25]}  ({ev.reason})")
    return counts
