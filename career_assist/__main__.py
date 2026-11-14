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
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

from .blocklist import Blocklist
from .config import OUTPUT, experience_years, load_profile, load_settings


def _read_jd(path: str) -> str:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    if len(text.strip()) < 50:
        raise SystemExit("Job description looks empty - paste the full JD text into the file.")
    return text


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "x"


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
    from .render import html_to_pdf, render_html
    from .tailor import tailor_resume

    profile, settings = load_profile(), load_settings()
    jd_text = _read_jd(args.jd)
    analysis, score, sal_ok, verdict = _analyze(jd_text, profile, settings)
    if verdict == "SKIP" and not args.force:
        print("Not tailoring (verdict SKIP). Use --force to tailor anyway.")
        return

    resume = tailor_resume(profile, jd_text, analysis)
    out_dir = OUTPUT / f"{date.today()}_{_slug(analysis.company)}_{_slug(analysis.job_title)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    html = render_html(resume)
    (out_dir / "resume.html").write_text(html, encoding="utf-8")
    (out_dir / "jd.txt").write_text(jd_text, encoding="utf-8")
    (out_dir / "analysis.json").write_text(json.dumps(
        {"score": score, "salary_ok": sal_ok, "verdict": verdict, **analysis.model_dump(),
         "guardrail_audit": resume["audit"]}, indent=2), encoding="utf-8")
    pdf = out_dir / f"{_slug(profile['name']).replace('-', '_').title()}_Resume.pdf"
    html_to_pdf(html, pdf)

    if resume["audit"]:
        print("Guardrail corrections (AI tried to add things not in your profile):")
        for line in resume["audit"]:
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
    login(args.sites or ["linkedin", "naukri"])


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
    lg.add_argument("--site", dest="sites", action="append", choices=["linkedin", "naukri"],
                    help="repeatable; default: both")
    lg.set_defaults(func=cmd_login)
    d = sub.add_parser("discover", help="search job sites and store new listings")
    d.add_argument("--source", nargs="+", choices=["linkedin", "naukri"], help="default: discovery.sources")
    d.add_argument("--max-queries", type=int, help="searches per source this run")
    d.add_argument("--no-details", action="store_true", help="skip fetching full descriptions")
    d.add_argument("--headless", action="store_true", help="hide the Chrome window (Naukri may block this)")
    d.set_defaults(func=cmd_discover)
    sc = sub.add_parser("score", help="analyze + score discovered listings (uses Gemini)")
    sc.add_argument("--limit", type=int, default=20)
    sc.set_defaults(func=cmd_score)
    j = sub.add_parser("jobs", help="list tracked jobs")
    j.add_argument("--status", choices=STATUSES)
    j.add_argument("--source", choices=["linkedin", "naukri"])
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
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
