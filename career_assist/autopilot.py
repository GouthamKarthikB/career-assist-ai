"""Unattended end-to-end run:  discover -> score -> auto-approve -> tailor -> apply -> daily report.

Safety rails (all configurable under `apply:` in settings):
  * exclusion list checked again right before every application
  * daily application cap (limits.applications_per_day), counted across runs
  * random pause between applications (apply.delay_seconds)
  * only truthful answers - unanswerable required questions => needs_review, never a guess
  * stops everything on a security check / restriction page, stops a site on logout
  * stops after N consecutive errors (likely a site change)
  * apply.auto_submit: false => dry run (forms filled, screenshots taken, nothing submitted)
"""
from __future__ import annotations

import json
import re
import sys
import random
import time
import traceback
from datetime import date, datetime
from pathlib import Path

from .answers import AnswerBank, save_pending
from .blocklist import Blocklist
from .config import OUTPUT
from .tracker import BlockedCompanyError, Tracker

APPLY_DEFAULTS = {
    "auto_approve_min_score": 75,
    "auto_submit": False,
    "sources": ["linkedin", "naukri"],
    "delay_seconds": [60, 180],
    "tailor_resume": True,
    "company_sites": True,          # also apply on company career sites (Greenhouse, Lever, ...)
    "max_errors_in_row": 3,
}
REPORTS = OUTPUT / "reports"


def apply_settings(settings: dict) -> dict:
    return {**APPLY_DEFAULTS, **(settings.get("apply") or {})}


def auto_approve(tracker: Tracker, settings: dict, log=print) -> int:
    cfg = apply_settings(settings)
    blocklist = Blocklist.from_settings(settings)
    n = 0
    for row in tracker.jobs(status="shortlisted", min_score=int(cfg["auto_approve_min_score"]), limit=1000):
        if row["salary_ok"] == 0:
            continue
        if hit := blocklist.match(row["company"]) or next(iter(blocklist.scan_text(row["description"])), None):
            tracker.set_status(row["id"], "blocked", f"exclusion list '{hit}'")
            continue
        try:
            tracker.set_status(row["id"], "approved", f"auto-approved (score {row['score']})")
            n += 1
        except BlockedCompanyError as e:
            tracker.set_status(row["id"], "blocked", str(e))
    if n:
        log(f"auto-approved {n} jobs (score >= {cfg['auto_approve_min_score']})")
    return n


def park_account_only(tracker: Tracker, portal_accounts: bool) -> int:
    """Approved jobs on portals the bot can't open an account on (Google, Goldman Sachs, Amazon, Microsoft,
    Oracle, ...) go to the review list with their link, so they don't sit in the apply queue."""
    from .apply.company import NEEDS_ACCOUNT, detect_ats
    n = 0
    for r in tracker.jobs(status="approved", limit=1000):
        url = r["apply_url"] or (r["url"] if r["source"] in ("careers", "manual") else "")
        ats = detect_ats(url)
        if ats in NEEDS_ACCOUNT and not (ats == "workday" and portal_accounts):
            tracker.set_status(r["id"], "needs_review", f"apply yourself ({ats} needs your account): {url}")
            n += 1
    return n


# Product companies / MNCs known to pay well above the market for 1-3 years of experience (used when the
# posting doesn't disclose a salary). Matched as a word inside the company name.
HIGH_PAY_COMPANIES = [
    "google", "microsoft", "amazon", "meta", "apple", "netflix", "uber", "atlassian", "salesforce", "adobe",
    "oracle", "intuit", "nvidia", "qualcomm", "cisco", "vmware", "servicenow", "snowflake", "databricks",
    "stripe", "linkedin", "paypal", "visa", "mastercard", "american express", "goldman sachs", "morgan stanley",
    "jpmorgan", "jp morgan", "walmart", "flipkart", "phonepe", "razorpay", "cred", "swiggy", "zomato", "meesho",
    "zepto", "groww", "zerodha", "rubrik", "nutanix", "palo alto", "zscaler", "okta", "twilio", "mongodb",
    "elastic", "gitlab", "booking.com", "expedia", "sarvam", "glean", "atlan", "postman", "browserstack",
    "freshworks", "zoho", "hp", "dell", "intel", "amd", "micron", "texas instruments", "samsung", "thoughtspot",
    "coinbase", "wise", "celonis", "deutsche bank", "barclays", "chubb",
]
_HIGH_PAY_RES = [re.compile(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])") for c in HIGH_PAY_COMPANIES]


def pay_tier(row) -> int:
    """3 = disclosed 20+ LPA, 2 = disclosed 15+ LPA or a known high-paying company, 1 = undisclosed, 0 = low."""
    top = 0.0
    try:
        a = json.loads(row["analysis_json"] or "{}")
        top = float(a.get("salary_max_lpa") or a.get("salary_min_lpa") or 0)
    except (ValueError, TypeError):
        pass
    if top >= 20:
        return 3
    if top >= 15:
        return 2
    company = (row["company"] or "").lower()
    if row["source"] == "careers" or any(rx.search(company) for rx in _HIGH_PAY_RES):
        return 2
    return 1 if not top else 0


def age_days(row) -> float:
    try:
        return (datetime.now() - datetime.fromisoformat(row["discovered_at"][:19])).total_seconds() / 86400
    except (TypeError, ValueError):
        return 99.0


def apply_queue(tracker: Tracker, cfg: dict, limit: int):
    """Order: in-platform first (most reliable) -> AI roles (user's focus) -> high-paying -> fresh postings
    (early applicants get far more recruiter views) -> sites where recruiters respond (learned) -> best score."""
    rows = tracker.jobs(status="approved", limit=1000)
    ok = [r for r in rows if (r["source"] in cfg["sources"] or r["source"] == "manual") and (r["easy_apply"] != 0 or cfg["company_sites"])]
    from .discover import is_ai_title
    try:
        from .outcomes import source_weights
        weight = source_weights(tracker.db)
    except Exception:
        weight = {}

    def fresh(r) -> int:
        d = age_days(r)
        return 0 if d <= 3 else 1 if d <= 7 else 2

    return sorted(ok, key=lambda r: (r["easy_apply"] == 0, not is_ai_title(r["title"]), -pay_tier(r), fresh(r),
                                     -round(weight.get(r["source"], 0), 2), -(r["score"] or 0)))[:limit]


def skip_excluded_titles(tracker: Tracker, words: list[str] | None = None) -> int:
    """Re-check approved jobs against the title filter (it may have grown since they were approved)."""
    from .discover import DEFAULT_TITLE_EXCLUDE
    pats = [(w, re.compile(rf"(?<![a-z0-9]){re.escape(w.lower())}(?![a-z0-9])")) for w in (words or DEFAULT_TITLE_EXCLUDE)]
    n = 0
    for r in tracker.jobs(status="approved", limit=2000):
        title = (r["title"] or "").lower()
        if r["source"] != "manual" and (hit := next((w for w, p in pats if p.search(title)), None)):
            tracker.set_status(r["id"], "skipped", f"title contains '{hit}'")
            n += 1
    return n


def expire_stale(tracker: Tracker, max_age_days: int = 21) -> int:
    """Approved jobs found more than 3 weeks ago are usually filled - stop spending applications on them."""
    n = 0
    for r in tracker.jobs(status="approved", limit=2000):
        if r["source"] != "manual" and age_days(r) > max_age_days:
            tracker.set_status(r["id"], "skipped", f"posting older than {max_age_days} days")
            n += 1
    return n


def adaptive_site_caps(tracker: Tracker, per_site: int) -> dict[str, int]:
    """Learned from outcomes: a site whose recruiters respond more than average gets up to 1.6x the per-site
    cap, one that doesn't respond gets as little as 0.4x (never 0, so it keeps being measured)."""
    try:
        from .outcomes import source_weights
        w = source_weights(tracker.db)
    except Exception:
        return {}
    if len(w) < 2:
        return {}
    mean = sum(w.values()) / len(w)
    if mean <= 0:
        return {}
    return {s: max(2, round(per_site * min(1.6, max(0.4, v / mean)))) for s, v in w.items() if s != "careers"}


def run_apply(tracker: Tracker, profile: dict, settings: dict, submit: bool | None = None,
              limit: int | None = None, log=print, sleep=time.sleep, context=None,
              appliers: dict | None = None) -> dict:
    """Apply to approved jobs within today's remaining cap."""
    cfg = apply_settings(settings)
    submit = cfg["auto_submit"] if submit is None else submit
    cap = int((settings.get("limits") or {}).get("applications_per_day", 20))
    remaining = max(0, cap - tracker.count_today("status:applied"))
    if limit is not None:
        remaining = min(remaining, limit)
    if parked := park_account_only(tracker, bool(cfg.get("portal_accounts"))):
        log(f"{parked} jobs need your own account on the company portal - listed for you to apply")
    if stale := expire_stale(tracker):
        log(f"{stale} approved jobs older than 3 weeks skipped (probably filled)")
    if off := skip_excluded_titles(tracker, (settings.get("search") or {}).get("title_exclude")):
        log(f"{off} approved jobs skipped: title is a level or stack outside your profile")
    queue = apply_queue(tracker, cfg, 10_000)
    # per-site daily cap: no single platform gets hammered (a LinkedIn account was banned on 2026-11-27)
    per_site = int((settings.get("limits") or {}).get("applications_per_site_per_day", 0) or 0)
    if per_site:
        day = date.today().isoformat()
        site_of = "CASE WHEN j.easy_apply = 0 THEN 'company' ELSE j.source END"   # company websites: own bucket
        used = dict(tracker.db.execute(
            f"SELECT {site_of}, COUNT(*) FROM events e JOIN jobs j ON j.id = e.job_id WHERE e.kind = 'status:applied' "
            "AND e.at >= ? AND e.at < ? GROUP BY 1", (day, day + "T99")).fetchall())
        site_cap = adaptive_site_caps(tracker, per_site)
        # fixed safety ceilings per site (limits.site_caps), e.g. {linkedin: 15} - never exceeded by learning
        for site, ceiling in ((settings.get("limits") or {}).get("site_caps") or {}).items():
            site_cap[site] = min(site_cap.get(site, per_site), int(ceiling))
        if site_cap:
            log("per-site caps from recruiter response rates: " + ", ".join(f"{k} {v}" for k, v in site_cap.items()))
        kept = []
        for r in queue:
            site = "company" if r["easy_apply"] == 0 else r["source"]
            if used.get(site, 0) < site_cap.get(site, per_site):
                kept.append(r)
                used[site] = used.get(site, 0) + 1
        queue = kept
    queue = queue[:remaining]
    res = {"mode": "submit" if submit else "dry-run", "cap_left": remaining, "attempted": 0, "applied": [],
           "dry_run": [], "needs_review": [], "external": 0, "closed": 0, "already": 0, "errors": [],
           "stopped": ""}
    if not queue:
        log("nothing to apply to" if remaining else f"daily cap reached ({cap})")
        return res

    from .apply import AccountWarning, SessionExpired

    blocklist = Blocklist.from_settings(settings)
    bank = AnswerBank(profile, settings)
    shots = OUTPUT / "apply_screens" / date.today().isoformat()
    if appliers is None:
        from .apply.linkedin import apply_linkedin
        from .apply.naukri import apply_naukri
        from .apply.company import apply_company
        from .apply.boards import apply_hirist, apply_instahyre
        appliers = {"linkedin": apply_linkedin, "naukri": apply_naukri, "company": apply_company,
                    "hirist": apply_hirist, "instahyre": apply_instahyre}

    # Tailor resumes BEFORE opening the browser: PDF rendering starts its own Playwright, which
    # can't run inside the already-running sync browser session.
    resumes = {}
    for row in queue:
        if not blocklist.match(row["company"]):
            resumes[row["id"]] = _resume_for(tracker, row, profile, cfg, log)

    def _run(ctx):
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        dead_sources: set[str] = set()
        try:                            # newer boards: never click Apply while logged out
            from .browser import logged_in
            status = logged_in(ctx)
            for site in ("hirist", "instahyre"):
                if any(r["source"] == site and r["easy_apply"] != 0 for r in queue) and not status.get(site):
                    dead_sources.add(site)
                    res["errors"].append(f"{site}: not logged in - run `login --site {site}`")
                    log(f"[{site}] not logged in - skipping it for this run")
        except Exception:
            pass
        errors_in_row = 0
        for i, row in enumerate(queue):
            if row["source"] in dead_sources:
                continue
            if hit := blocklist.match(row["company"]) or next(iter(blocklist.scan_text(row["description"])), None):
                tracker.set_status(row["id"], "blocked", f"exclusion list '{hit}' (checked before applying)")
                continue
            if i:
                sleep(random.uniform(*map(float, cfg["delay_seconds"])))
            resume = resumes.get(row["id"])
            bank.current_job = dict(row)
            label = f"#{row['id']} {row['title'][:40]} @ {row['company'][:25]} [{row['source']}]"
            res["attempted"] += 1
            try:
                # in-platform apply only on job boards; career-site and manual jobs go to the company applier
                kind = row["source"] if row["easy_apply"] != 0 and row["source"] in appliers else "company"
                r = appliers[kind](page, row, resume, bank, submit, shots)
            except AccountWarning as e:
                res["stopped"] = f"security check on {row['source']}: {e} - all automation stopped"
                log(res["stopped"])
                tracker.log_event(row["id"], "apply_stopped", str(e))
                break
            except SessionExpired as e:
                dead_sources.add(row["source"])
                res["errors"].append(f"{row['source']}: logged out - run `login` ({e})")
                log(f"[{row['source']}] logged out - skipping it for this run")
                continue
            except Exception as e:
                r = None
                err = f"{type(e).__name__}: {str(e).splitlines()[0][:160]}"
                tracker.log_event(row["id"], "apply_error", err)
                res["errors"].append(f"{label}: {err}")
                log(f"{label} -> error {err}")
                if tracker.count_events(row["id"], "apply_error") >= 2:
                    tracker.set_status(row["id"], "needs_review", f"apply failed twice: {err}")
                errors_in_row += 1
                if errors_in_row >= int(cfg["max_errors_in_row"]):
                    res["stopped"] = f"{errors_in_row} errors in a row - stopped (site may have changed)"
                    log(res["stopped"])
                    break
                continue
            errors_in_row = 0 if r.outcome != "error" else errors_in_row + 1
            _record(tracker, row, r, res, label, log)
            if errors_in_row >= int(cfg["max_errors_in_row"]):
                res["stopped"] = f"{errors_in_row} errors in a row - stopped (site may have changed)"
                break

    if context is not None:
        _run(context)
    else:
        from .browser import browser_context
        with browser_context() as ctx:
            _run(ctx)
    save_pending(sorted({q for item in res["needs_review"] for q in item["questions"]}), date.today().isoformat())
    return res


def _resume_for(tracker: Tracker, row, profile: dict, cfg: dict, log) -> str | None:
    if row["resume_path"] and Path(row["resume_path"]).exists():
        return row["resume_path"]
    # Naukri/Hirist/Instahyre apply with the resume stored on your profile there - no upload
    naukri_native = row["source"] in ("naukri", "hirist", "instahyre") and row["easy_apply"] != 0
    if naukri_native:
        return None                                   # Naukri applies with your Naukri profile resume
    base = OUTPUT / "base" / "resume.pdf"             # untailored resume: better than uploading nothing
    base_pdf = str(base) if base.exists() else None
    if not cfg["tailor_resume"] or not row["analysis_json"]:
        return base_pdf
    from .matcher import JDAnalysis
    from .tailor import write_tailored_resume
    import threading
    box: dict = {}

    def work():
        try:
            box["out"] = write_tailored_resume(profile, row["description"],
                                               JDAnalysis.model_validate(json.loads(row["analysis_json"])),
                                               {"job_id": row["id"], "score": row["score"], "url": row["url"]})
        except Exception as e:                        # noqa: BLE001 - reported below
            box["err"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(TAILOR_DEADLINE_S)                        # Gemini can stall for minutes; never hold the browser idle
    try:
        if "out" not in box:
            raise box.get("err") or TimeoutError(f"took over {TAILOR_DEADLINE_S}s")
        pdf, audit = box["out"]
    except Exception as e:
        log(f"#{row['id']} resume tailoring failed ({str(e)[:80]}) - using your standard resume")
        return base_pdf
    tracker.set_resume(row["id"], str(pdf))
    return str(pdf)


TAILOR_DEADLINE_S = 90


def _record(tracker: Tracker, row, r, res: dict, label: str, log) -> None:
    jid = row["id"]
    tracker.log_event(jid, f"apply:{r.outcome}", f"{r.detail} {r.screenshot}".strip())
    if r.outcome == "applied":
        tracker.set_status(jid, "applied", r.detail)
        res["applied"].append(label)
    elif r.outcome == "dry_run":
        res["dry_run"].append({"job": label, "screenshot": r.screenshot})
    elif r.outcome == "needs_review":
        tracker.set_status(jid, "needs_review", f"{r.detail}: {'; '.join(r.questions)[:300]}")
        res["needs_review"].append({"job": label, "questions": r.questions, "screenshot": r.screenshot})
    elif r.outcome == "already_applied":
        tracker.set_status(jid, "applied", "already applied earlier")
        res["already"] += 1
    elif r.outcome == "external":
        tracker.set_easy_apply(jid, False)
        res["external"] += 1
    elif r.outcome == "closed":
        tracker.set_status(jid, "skipped", "posting closed")
        res["closed"] += 1
    elif r.outcome == "skipped":
        tracker.set_status(jid, "skipped", r.detail)
        res["closed"] += 1
    else:
        res["errors"].append(f"{label}: {r.detail}")
    log(f"{label} -> {r.outcome} {r.detail}")


def _keep_awake(on: bool) -> None:
    """Ask Windows not to sleep while a run is in progress (a sleeping laptop froze a run mid-way)."""
    if sys.platform != "win32":
        return
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def run_autopilot(tracker: Tracker, profile: dict, settings: dict, log=print, skip_discovery: bool = False) -> Path:
    _keep_awake(True)
    try:
        return _run_autopilot(tracker, profile, settings, log, skip_discovery)
    finally:
        _keep_awake(False)


def _run_autopilot(tracker: Tracker, profile: dict, settings: dict, log, skip_discovery: bool) -> Path:
    from .discover import run_discovery, score_pending

    started = datetime.now()
    log(f"autopilot started {started:%Y-%m-%d %H:%M}")
    sections: dict = {}
    if not skip_discovery:
        try:
            sections["discovery"] = run_discovery(tracker, settings, profile, log=log)
        except Exception as e:
            sections["discovery"] = {"error": f"{type(e).__name__}: {e}"}
            log(traceback.format_exc())
    try:
        limit = int((settings.get("scoring") or {}).get("max_per_run", 25))
        sections["scoring"] = score_pending(tracker, profile, settings, limit=limit, log=log)
    except (Exception, SystemExit) as e:
        sections["scoring"] = {"error": str(e)}
    sections["auto_approved"] = auto_approve(tracker, settings, log)
    try:
        sections["apply"] = run_apply(tracker, profile, settings, log=log)
    except Exception as e:
        sections["apply"] = {"error": f"{type(e).__name__}: {e}"}
        log(traceback.format_exc())
    try:
        sections["outcomes"] = run_outcomes(tracker, settings, log=log)
    except Exception as e:
        sections["outcomes"] = {"error": f"{type(e).__name__}: {e}"}
        log(traceback.format_exc())
    from .outreach import run_outreach, settings_of
    if settings_of(settings)["enabled"]:
        try:
            sections["outreach"] = run_outreach(tracker, profile, settings, log=log)
        except Exception as e:
            sections["outreach"] = {"error": f"{type(e).__name__}: {e}"}
            log(traceback.format_exc())
    return write_report(tracker, settings, sections, started)


def refresh_naukri_profile(ctx, tracker: Tracker, settings: dict, log=print) -> str:
    """Once a day, re-upload the profile resume on Naukri. Naukri ranks recently updated profiles at the top of
    recruiter searches ("updating any information on your profile will put you on the top of recruiter
    searches" - Naukri's own advice), so this keeps the profile fresh without changing its content."""
    path = (settings.get("apply") or {}).get("platform_resume") or ""
    if not path or not Path(path).exists():
        return "no platform_resume set"
    today = date.today().isoformat()
    if tracker.db.execute("SELECT 1 FROM events WHERE kind = 'profile:naukri_refresh' AND at >= ?", (today,)).fetchone():
        return "already refreshed today"
    page = ctx.new_page()
    try:
        page.goto("https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(6000)
        if not page.locator("#attachCV").count():
            return "Naukri profile page not available (logged out?)"
        page.set_input_files("#attachCV", path)
        page.wait_for_timeout(8000)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(6000)
        stamp = f"Uploaded on {datetime.now():%b %d, %Y}"
        if stamp not in page.inner_text("body"):
            return "upload not confirmed"
        tracker.log_event(None, "profile:naukri_refresh", Path(path).name)
        log("[naukri] profile resume refreshed (keeps the profile at the top of recruiter searches)")
        return "refreshed"
    except Exception as e:                           # noqa: BLE001 - never block a cycle on this
        return f"{type(e).__name__}: {str(e)[:80]}"
    finally:
        page.close()


def run_outcomes(tracker: Tracker, settings: dict, log=print, context=None) -> dict:
    """Read recruiter responses (viewed / shortlisted / contacted / rejected) from the job sites, and keep the
    Naukri profile fresh once a day."""
    from .outcomes import check_outcomes, notify_positive
    sources = [s for s in (settings.get("apply") or {}).get("sources", []) if s in ("naukri", "hirist", "instahyre")]

    def go(ctx):
        r = check_outcomes(ctx, tracker.db, sources, log=log)
        r["naukri_refresh"] = refresh_naukri_profile(ctx, tracker, settings, log) if "naukri" in sources else "-"
        return r

    if context is not None:
        res = go(context)
    else:
        from .browser import browser_context
        with browser_context() as ctx:
            res = go(ctx)
    new = res["new"]
    positive = [n for n in new if n["stage"] in ("shortlisted", "contacted")]
    if positive:
        notify_positive(positive)
    return {"new": len(new), "positive": [f"{n['stage']}: {n['title']} @ {n['company']} ({n['source']})"
                                          for n in positive],
            "errors": res["errors"], "naukri_refresh": res["naukri_refresh"]}


def write_report(tracker: Tracker, settings: dict, sections: dict, started: datetime) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / f"{started:%Y-%m-%d_%H%M}.md"
    a = sections.get("apply") or {}
    cap = (settings.get("limits") or {}).get("applications_per_day", 20)
    lines = [f"# Autopilot report - {started:%Y-%m-%d %H:%M}", "",
             f"Mode: **{a.get('mode', '-')}** - applied today: {tracker.count_today('status:applied')}/{cap}", ""]
    if a.get("stopped"):
        lines += [f"> **STOPPED:** {a['stopped']}", ""]
    for key in ("discovery", "scoring", "outreach"):
        if key in sections:
            lines.append(f"- **{key}:** " + ", ".join(f"{k}={v}" for k, v in (sections[key] or {}).items()))
    lines.append(f"- **auto-approved:** {sections.get('auto_approved', 0)}")
    oc = sections.get("outcomes") or {}
    if oc:
        lines.append(f"- **recruiter responses:** {oc.get('new', 0)} new" +
                     (f", errors: {oc['errors']}" if oc.get("errors") else "") + (f", error: {oc['error']}" if oc.get("error") else ""))
        for p_ in oc.get("positive") or []:
            lines.append(f"  - **{p_}** - check your email / site messages")
    if "error" in a:
        lines.append(f"- **apply error:** {a['error']}")
    else:
        lines.append(f"- **apply:** attempted={a.get('attempted', 0)}, applied={len(a.get('applied', []))}, "
                     f"dry-run={len(a.get('dry_run', []))}, needs review={len(a.get('needs_review', []))}, "
                     f"company-site={a.get('external', 0)}, closed={a.get('closed', 0)}, "
                     f"already applied={a.get('already', 0)}")
    if a.get("applied"):
        lines += ["", "## Applied"] + [f"- {x}" for x in a["applied"]]
    if a.get("dry_run"):
        lines += ["", "## Dry run (filled, not submitted)"] + [f"- {x['job']} - {x['screenshot']}" for x in a["dry_run"]]
    if a.get("needs_review"):
        lines += ["", "## Needs review (add answers to private/answers.yaml)"]
        for x in a["needs_review"]:
            lines.append(f"- {x['job']}: {'; '.join(x['questions'])}")
    if a.get("errors"):
        lines += ["", "## Errors"] + [f"- {x}" for x in a["errors"]]
    stats = tracker.stats()
    lines += ["", "## Tracker", ", ".join(f"{k}={v}" for k, v in stats.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
