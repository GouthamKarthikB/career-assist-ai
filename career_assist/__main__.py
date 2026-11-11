"""CLI:  python -m career_assist <command>

  analyze <jd.txt>          score a job description against your profile
  tailor  <jd.txt>          analyze + generate a tailored resume (HTML + PDF)
  check-company "<name>"    is this company on the blocklist?
  base-resume               render your untailored master resume to PDF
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
    from .matcher import analyze_jd, compute_score, salary_check

    blocklist = Blocklist.from_settings(settings)
    if hits := blocklist.scan_text(jd_text):
        raise SystemExit(f"BLOCKED: job description mentions blocklisted company {hits}. Skipping.")

    analysis = analyze_jd(jd_text, profile)
    if hit := blocklist.match(analysis.company):
        raise SystemExit(f"BLOCKED: '{analysis.company}' matches blocklist entry '{hit}'. Skipping.")

    years = experience_years(profile)
    score = compute_score(analysis, years)
    sal = settings.get("salary") or {}
    sal_ok, sal_reason = salary_check(analysis, sal.get("min_lpa", 0), sal.get("allow_undisclosed", True))
    min_score = (settings.get("search") or {}).get("min_match_score", 70)

    print(f"\n{analysis.job_title} @ {analysis.company}  ({analysis.location})  track={analysis.track}")
    print(f"Match score : {score}/100  (threshold {min_score}; your experience {years} yrs, "
          f"JD asks {analysis.min_years_experience:g}+)")
    print(f"Salary      : {'OK' if sal_ok else 'REJECT'} - {sal_reason}")
    print(f"Matched     : {', '.join(analysis.matched_required) or '-'}")
    print(f"Missing     : {', '.join(analysis.missing_required) or '-'}")
    verdict = "APPLY" if score >= min_score and sal_ok else "SKIP"
    print(f"Verdict     : {verdict}\n")
    return analysis, score, sal_ok, verdict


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
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
