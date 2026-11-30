"""CLI:  python -m career_assist <command>

  analyze <jd.txt>          score a job description against your profile
  tailor  <jd.txt>          analyze + generate a tailored resume (HTML + PDF)
  check-company "<name>"    is this company on the blocklist?
  base-resume               render your untailored master resume to PDF

  login                     log in to LinkedIn / Naukri once in the persistent Chrome profile
  discover                  search LinkedIn + Naukri, pre-filter, store new listings in the tracker
  score                     run JD analysis + match score on discovered listings
  jobs                      list tracked jobs (filter by --status / --source / --min-score)
  show <id>                 full details of one tracked job
  set-status <id> <status>  move a job through the pipeline (e.g. approved, applied, rejected)
  stats                     counts per status + today's activity
  dashboard                 open the review dashboard in your browser (Streamlit)

  apply                     apply to approved jobs now (respects the daily cap; --submit / --dry-run)
  autopilot                 full unattended run: discover, score, auto-approve, tailor, apply, report
  schedule install|remove|status   run the autopilot daily via Windows Task Scheduler
  outreach                  find people at companies you applied to + draft referral messages
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .blocklist import Blocklist
from .config import OUTPUT, load_profile, load_settings

SITES = ["linkedin", "naukri", "hirist", "instahyre", "careers"]
LOGIN_SITES = ["linkedin", "naukri", "hirist", "instahyre"]


def _read_jd(path: str) -> str:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    if len(text.strip()) < 50:
        raise SystemExit("Job description looks empty - paste the full JD text into the file.")
    return text


def _analyze(jd_text: str, profile: dict, settings: dict):
    from .evaluate import evaluate

    ev = evaluate(jd_text, profile, settings)
    if ev.verdict == "BLOCKED":
        raise SystemExit(f"BLOCKED: {ev.reason}. Skipping.")
    a = ev.analysis
    print(f"\n{a.job_title} @ {a.company}  ({a.location})  track={a.track}")
    print(f"Match score : {ev.score}/100  (threshold {ev.min_score}; your experience {ev.years} yrs, "
          f"JD asks {a.min_years_experience:g}+)")
    print(f"Salary      : {'OK' if ev.salary_ok else 'REJECT'} - {ev.salary_reason}")
    print(f"Matched     : {', '.join(a.matched_required) or '-'}")
    print(f"Missing     : {', '.join(a.missing_required) or '-'}")
    print(f"Verdict     : {ev.verdict}\n")
    return a, ev.score, ev.salary_ok, ev.verdict


def cmd_analyze(args) -> None:
    _analyze(_read_jd(args.jd), load_profile(), load_settings())


def cmd_tailor(args) -> None:
    from .tailor import write_tailored_resume

    profile, settings = load_profile(), load_settings()
    jd_text = _read_jd(args.jd)
    analysis, score, sal_ok, verdict = _analyze(jd_text, profile, settings)
    if verdict == "SKIP" and not args.force:
        print("Not tailoring (verdict SKIP). Use --force to tailor anyway.")
        return
    pdf, audit = write_tailored_resume(profile, jd_text, analysis,
                                       {"score": score, "salary_ok": sal_ok, "verdict": verdict})
    if audit:
        print("Guardrail corrections (AI tried to add things not in your profile):")
        for line in audit:
            print(f"  - {line}")
    print(f"Resume written to: {pdf}")


def cmd_check_company(args) -> None:
    hit = Blocklist.from_settings(load_settings()).match(args.name)
    print(f"BLOCKED (matches '{hit}')" if hit else "OK - not on blocklist")


def cmd_base_resume(args) -> None:
    from .render import html_to_pdf, render_html

    p = load_profile()
    resume = {**p, "headline": "", "audit": [],
              "skill_groups": [{"category": c, "skills": s} for c, s in (p.get("skills") or {}).items()]}
    out = OUTPUT / "base"
    out.mkdir(parents=True, exist_ok=True)
    html = render_html(resume)
    (out / "resume.html").write_text(html, encoding="utf-8")
    html_to_pdf(html, out / "resume.pdf")
    print(f"Base resume written to: {out / 'resume.pdf'}")


def _tracker():
    from .tracker import Tracker
    return Tracker(blocklist=Blocklist.from_settings(load_settings()))


def cmd_login(args) -> None:
    from .browser import login
    login(args.sites or LOGIN_SITES)


def cmd_add_job(args) -> None:
    from .discover import score_pending
    from .sources.manual import fetch_posting

    settings, profile = load_settings(), load_profile()
    t = _tracker()
    blocklist = Blocklist.from_settings(settings)
    p = fetch_posting(args.url, company=args.company or "")
    if hit := blocklist.match(p.company) or next(iter(blocklist.scan_text(p.description)), None):
        print(f"Not added: matches exclusion list ('{hit}').")
        return
    job_id, created = t.add_posting(p, track="manual", query="added by link")
    t.save_details(job_id, p)
    print(f"#{job_id} {p.title} @ {p.company} ({p.location or 'location n/a'}) - {'added' if created else 'already tracked'}")
    if created and not args.no_score:
        score_pending(t, profile, settings, limit=1, prioritize=False)   # newest unscored job = this one
        row = t.get(job_id)
        print(f"status: {row['status']} (score {row['score']}) - {row['status_reason']}")


def cmd_discover(args) -> None:
    from .discover import run_discovery

    tracker = _tracker()
    totals = run_discovery(tracker, load_settings(), load_profile(), sources=args.source,
                           max_queries=args.max_queries, fetch_details=not args.no_details,
                           headless=args.headless)
    print("\nDiscovery: " + ", ".join(f"{k}={v}" for k, v in totals.items()))
    print("Next: python -m career_assist score")


def cmd_score(args) -> None:
    from .discover import score_pending

    counts = score_pending(_tracker(), load_profile(), load_settings(), limit=args.limit)
    print("\nScoring: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


def cmd_jobs(args) -> None:
    rows = _tracker().jobs(status=args.status, source=args.source, min_score=args.min_score, limit=args.limit)
    if not rows:
        print("No jobs match.")
        return
    print(f"{'id':>5}  {'src':<3} {'score':>5}  {'status':<11} {'title':<42} {'company':<24} {'location':<18} salary")
    for r in rows:
        score = "" if r["score"] is None else r["score"]
        print(f"{r['id']:>5}  {r['source'][:2]:<3} {score:>5}  {r['status']:<11} {r['title'][:42]:<42} "
              f"{r['company'][:24]:<24} {r['location'][:18]:<18} {r['salary_text'][:20]}")


def cmd_show(args) -> None:
    r = _tracker().get(args.id)
    if r is None:
        raise SystemExit(f"No job #{args.id}")
    print(f"#{r['id']}  {r['title']} @ {r['company']}")
    for k in ("source", "url", "location", "posted_at", "salary_text", "experience_text", "skills",
              "easy_apply", "apply_url", "track", "query", "status", "status_reason", "score", "verdict"):
        if r[k] not in (None, ""):
            print(f"  {k:<16}: {r[k]}")
    if r["analysis_json"]:
        a = json.loads(r["analysis_json"])
        print(f"  {'matched':<16}: {', '.join(a.get('matched_required', []))}")
        print(f"  {'missing':<16}: {', '.join(a.get('missing_required', []))}")
        print(f"  {'summary':<16}: {a.get('summary', '')}")
    if args.full and r["description"]:
        print("\n" + r["description"])


def cmd_set_status(args) -> None:
    from .tracker import BlockedCompanyError

    try:
        _tracker().set_status(args.id, args.status, args.note)
    except (ValueError, KeyError, BlockedCompanyError) as e:
        raise SystemExit(f"Not changed: {e}")
    print(f"#{args.id} -> {args.status}")


def cmd_stats(args) -> None:
    t = _tracker()
    for status, n in t.stats().items():
        print(f"  {status:<12} {n}")
    lim = load_settings().get("limits") or {}
    print(f"Today: applied {t.count_today('status:applied')}/{lim.get('applications_per_day', 20)}")


def cmd_dashboard(args) -> None:
    import subprocess
    from pathlib import Path

    app = Path(__file__).with_name("dashboard.py")
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port),
           "--browser.gatherUsageStats", "false"]
    if args.no_browser:
        cmd += ["--server.headless", "true"]
    raise SystemExit(subprocess.call(cmd))


def cmd_apply(args) -> None:
    from .autopilot import auto_approve, run_apply

    settings = load_settings()
    t = _tracker()
    if args.auto_approve:
        auto_approve(t, settings)
    submit = True if args.submit else False if args.dry_run else None
    res = run_apply(t, load_profile(), settings, submit=submit, limit=args.limit)
    print(f"\nApply ({res['mode']}): attempted={res['attempted']}, applied={len(res['applied'])}, "
          f"dry-run={len(res['dry_run'])}, needs review={len(res['needs_review'])}, errors={len(res['errors'])}")
    if res["stopped"]:
        print(f"STOPPED: {res['stopped']}")


def _start_watchdog(hours: float) -> None:
    """Hard stop for a run that hangs (a frozen network call once blocked all runs for three days)."""
    import os
    import threading
    from datetime import datetime

    def _kill():
        print(f"{datetime.now():%Y-%m-%d %H:%M} WATCHDOG: run exceeded {hours:g} h - terminating", flush=True)
        try:
            from .tracker import Tracker
            Tracker().log_event(None, "autopilot:watchdog", f"killed after {hours:g} h")
        finally:
            os._exit(3)

    timer = threading.Timer(hours * 3600, _kill)
    timer.daemon = True
    timer.start()


def cmd_autopilot(args) -> None:
    from datetime import datetime, timedelta

    from .autopilot import run_autopilot

    if args.forever:                      # nonstop while plugged in; each cycle is its own process
        from .forever import run_forever
        cfg = load_settings().get("autopilot") or {}
        run_forever(pause_minutes=float(cfg.get("pause_minutes", 5)), log=lambda m: print(m, flush=True))
        return
    t = _tracker()
    if args.if_due:
        last = t.db.execute("SELECT MAX(at) FROM events WHERE kind = 'autopilot:start'").fetchone()[0]
        if last and datetime.fromisoformat(last) > datetime.now() - timedelta(hours=args.if_due):
            print(f"{datetime.now():%Y-%m-%d %H:%M} autopilot not due (last run {last})")
            return
    t.log_event(None, "autopilot:start")
    _start_watchdog(float((load_settings().get("autopilot") or {}).get("max_hours", 2.5)))
    report = run_autopilot(t, load_profile(), load_settings(), skip_discovery=args.skip_discovery)
    print(f"\nReport: {report}")


def cmd_schedule(args) -> None:
    from . import schedule

    if args.action == "install":
        nxt = schedule.install(args.start, args.end, args.every)
        print(f"Scheduled '{schedule.TASK_NAME}': nonstop mode (back-to-back runs while plugged in), started at "
              f"logon and re-checked hourly. Next check: {nxt}")
        print(f"Logs: {schedule.LOG_DIR / 'autopilot.log'}   Reports: output/reports/")
    elif args.action == "remove":
        schedule.remove()
        print("Scheduled task removed.")
    else:
        print(schedule.status())


def cmd_outreach(args) -> None:
    from .outreach import run_outreach

    settings = load_settings()
    if args.send:
        settings = {**settings, "outreach": {**(settings.get("outreach") or {}), "auto_send": True}}
    res = run_outreach(_tracker(), load_profile(), settings)
    print("Outreach: " + ", ".join(f"{k}={v}" for k, v in res.items()))


def cmd_outcomes(args) -> None:
    from .autopilot import run_outcomes
    from .outcomes import response_rates

    t = _tracker()
    res = run_outcomes(t, load_settings())
    print(f"New recruiter actions: {res['new']}")
    for p in res["positive"]:
        print("  ***", p)
    print("Response rates (bot applications, last 45 days):")
    for src, r in sorted(response_rates(t.db).items(), key=lambda x: -x[1]["rate"]):
        print(f"  {src:10} applied {r['applied']:4}  responded {r['responded']:3} ({r['rate']:.0%})  "
              f"shortlisted/contacted {r['positive']:3} ({r['positive_rate']:.0%})")


def main() -> None:
    parser = argparse.ArgumentParser(prog="career_assist", description="AI resume-JD matching assistant")
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze", help="score a JD against your profile")
    a.add_argument("jd", help="path to a .txt file with the JD, or - for stdin")
    a.set_defaults(func=cmd_analyze)
    t = sub.add_parser("tailor", help="analyze + generate a tailored resume PDF")
    t.add_argument("jd")
    t.add_argument("--force", action="store_true", help="tailor even if the verdict is SKIP")
    t.set_defaults(func=cmd_tailor)
    c = sub.add_parser("check-company", help="check a company against the blocklist")
    c.add_argument("name")
    c.set_defaults(func=cmd_check_company)
    b = sub.add_parser("base-resume", help="render the untailored master resume")
    b.set_defaults(func=cmd_base_resume)

    from .tracker import STATUSES
    lg = sub.add_parser("login", help="log in once in the persistent Chrome profile")
    lg.add_argument("--site", dest="sites", action="append", choices=LOGIN_SITES,
                    help="repeatable; default: both")
    lg.set_defaults(func=cmd_login)
    aj = sub.add_parser("add-job", help="add one job by link (company career page / Ashby / Greenhouse / Lever)")
    aj.add_argument("url")
    aj.add_argument("--company", help="company name if the page doesn't make it clear")
    aj.add_argument("--no-score", action="store_true")
    aj.set_defaults(func=cmd_add_job)
    d = sub.add_parser("discover", help="search job sites and store new listings")
    d.add_argument("--source", nargs="+", choices=SITES, help="default: discovery.sources")
    d.add_argument("--max-queries", type=int, help="searches per source this run")
    d.add_argument("--no-details", action="store_true", help="skip fetching full descriptions")
    d.add_argument("--headless", action="store_true", help="hide the Chrome window (Naukri may block this)")
    d.set_defaults(func=cmd_discover)
    sc = sub.add_parser("score", help="analyze + score discovered listings (uses Gemini)")
    sc.add_argument("--limit", type=int, default=20)
    sc.set_defaults(func=cmd_score)
    j = sub.add_parser("jobs", help="list tracked jobs")
    j.add_argument("--status", choices=STATUSES)
    j.add_argument("--source", choices=SITES)
    j.add_argument("--min-score", type=int)
    j.add_argument("--limit", type=int, default=40)
    j.set_defaults(func=cmd_jobs)
    sh = sub.add_parser("show", help="details of one tracked job")
    sh.add_argument("id", type=int)
    sh.add_argument("--full", action="store_true", help="print the full description")
    sh.set_defaults(func=cmd_show)
    ss = sub.add_parser("set-status", help="change a job's status")
    ss.add_argument("id", type=int)
    ss.add_argument("status", choices=STATUSES)
    ss.add_argument("--note", default="")
    ss.set_defaults(func=cmd_set_status)
    st = sub.add_parser("stats", help="pipeline counts")
    st.set_defaults(func=cmd_stats)
    db = sub.add_parser("dashboard", help="open the review dashboard")
    db.add_argument("--port", type=int, default=8501)
    db.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    db.set_defaults(func=cmd_dashboard)
    ap = sub.add_parser("apply", help="apply to approved jobs now")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--submit", action="store_true", help="really submit (overrides apply.auto_submit)")
    mode.add_argument("--dry-run", action="store_true", help="fill forms but don't submit")
    ap.add_argument("--limit", type=int, help="max applications this run")
    ap.add_argument("--auto-approve", action="store_true", help="first approve shortlisted jobs above the score bar")
    ap.set_defaults(func=cmd_apply)
    au = sub.add_parser("autopilot", help="full unattended run with a report")
    au.add_argument("--skip-discovery", action="store_true")
    au.add_argument("--if-due", type=float, metavar="HOURS",
                    help="only run if the last run started more than HOURS ago (used by the hourly schedule)")
    au.add_argument("--forever", action="store_true",
                    help="run back to back for as long as the laptop is plugged in (pauses on battery)")
    au.set_defaults(func=cmd_autopilot)
    sc2 = sub.add_parser("schedule", help="daily Windows scheduled task for the autopilot")
    sc2.add_argument("action", choices=["install", "remove", "status"])
    sc2.add_argument("--start", default="00:00", help="first hourly check of the day")
    sc2.add_argument("--end", default="23:59", help="last hourly check of the day")
    sc2.add_argument("--every", type=float, default=6, help="minimum hours between runs")
    sc2.set_defaults(func=cmd_schedule)
    ou = sub.add_parser("outreach", help="find contacts + draft referral messages for applied jobs")
    ou.add_argument("--send", action="store_true", help="also send connection requests (daily cap applies)")
    ou.set_defaults(func=cmd_outreach)
    oc = sub.add_parser("outcomes", help="read recruiter responses (viewed/shortlisted/contacted) from the job sites")
    oc.set_defaults(func=cmd_outcomes)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
