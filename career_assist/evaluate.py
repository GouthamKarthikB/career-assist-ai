"""One place that decides APPLY / SKIP / BLOCKED for a job description (used by the CLI and tracker)."""
from __future__ import annotations

from dataclasses import dataclass

from .blocklist import Blocklist
from .config import experience_years


@dataclass
class Evaluation:
    verdict: str                      # APPLY | SKIP | BLOCKED
    reason: str
    analysis: object | None = None    # matcher.JDAnalysis
    score: int | None = None
    salary_ok: bool | None = None
    salary_reason: str = ""
    years: float = 0.0
    min_score: int = 70

    @property
    def status(self) -> str:
        return {"APPLY": "shortlisted", "SKIP": "skipped", "BLOCKED": "blocked"}[self.verdict]


def _mentions(text: str, company: str) -> bool:
    from .blocklist import _squash, normalize
    key = normalize(company)
    return len(key) >= 3 and key in _squash(text)


def evaluate(jd_text: str, profile: dict, settings: dict, company_hint: str = "") -> Evaluation:
    blocklist = Blocklist.from_settings(settings)
    if hit := blocklist.match(company_hint):
        return Evaluation("BLOCKED", f"company matches blocklist entry '{hit}'")
    if hits := blocklist.scan_text(jd_text):
        return Evaluation("BLOCKED", f"job description mentions blocklisted company {hits}")

    from .matcher import analyze_jd, compute_score, salary_check

    analysis = analyze_jd(jd_text, profile)
    # The LLM sometimes copies the candidate's own employer from the profile into `company`.
    # Trust the listing's company unless the LLM's company really appears in the job description.
    if company_hint and not _mentions(jd_text, analysis.company):
        analysis.company = company_hint
    if hit := blocklist.match(analysis.company):
        return Evaluation("BLOCKED", f"'{analysis.company}' matches blocklist entry '{hit}'", analysis)

    years = experience_years(profile)
    score = compute_score(analysis, years)
    sal = settings.get("salary") or {}
    sal_ok, sal_reason = salary_check(analysis, sal.get("min_lpa", 0), sal.get("allow_undisclosed", True))
    min_score = (settings.get("search") or {}).get("min_match_score", 70)

    problems = []
    if score < min_score:
        problems.append(f"score {score} < {min_score}")
    if not sal_ok:
        problems.append(f"salary: {sal_reason}")
    verdict = "SKIP" if problems else "APPLY"
    reason = "; ".join(problems) or f"score {score}, {sal_reason}"
    return Evaluation(verdict, reason, analysis, score, sal_ok, sal_reason, years, min_score)
