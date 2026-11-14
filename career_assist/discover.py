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
                         "intern", "internship", "trainee", "vp"]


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
    out = {}
    for name in names:
        if name == "linkedin":
            from .sources.linkedin import LinkedInSource
            out[name] = LinkedInSource(settings)
        elif name == "naukri":
            from .browser import browser_context
            from .sources.naukri import NaukriSource
            ctx = stack.enter_context(browser_context(headless=headless))
            out[name] = NaukriSource(settings, ctx, years)
        else:
            raise SystemExit(f"unknown source '{name}' (use linkedin or naukri)")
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
            try:
                _search_source(name, src, tracker, settings, cfg, years, blocklist, pacer, max_q, totals, log)
                if fetch_details:
                    _fetch_details(name, src, tracker, blocklist, pacer, int(cfg["max_details_per_run"]), totals, log)
            except SourceBlocked as e:
                log(f"[{name}] stopped: {e}")
    return totals


def _search_source(name, src, tracker, settings, cfg, years, blocklist, pacer, max_q, totals, log):
    queries = sorted(build_queries(settings), key=lambda q: tracker.last_searched(name, q.keywords, q.location))
    for q in queries[:max_q]:
        found = 0
        for page in range(int(cfg["pages_per_query"])):
            pacer.wait()
            postings = src.search(q.keywords, q.location, page)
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


def score_pending(tracker: Tracker, profile: dict, settings: dict, limit: int = 20, log=print,
                  sleep=time.sleep) -> dict:
    """Run the Gemini JD analysis + deterministic score on discovered jobs that have a description."""
    import json

    from .evaluate import evaluate

    delay = float((settings.get("scoring") or {}).get("delay_seconds", 7))
    rows = tracker.needing_score(limit)
    counts = {"shortlisted": 0, "skipped": 0, "blocked": 0, "failed": 0}
    failures_in_row = 0
    for i, row in enumerate(rows):
        if i:
            sleep(delay)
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
