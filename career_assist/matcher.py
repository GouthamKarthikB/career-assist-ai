"""Job-description analysis and an explainable, deterministic match score."""
from __future__ import annotations

from pydantic import BaseModel, Field

from .llm import generate_structured
from .profile_text import profile_as_text

TRACKS = ("ai", "fullstack", "backend", "other")


class JDAnalysis(BaseModel):
    job_title: str
    company: str = Field(description="Hiring company named IN THE JOB DESCRIPTION (never the candidate's employer). If posted by a recruiter for a client, the client company.")
    location: str
    track: str = Field(description="One of: ai, fullstack, backend, other")
    min_years_experience: float = Field(description="Minimum years required; 0 if not stated")
    salary_min_lpa: float = Field(description="Disclosed minimum salary in INR lakhs per annum; 0 if not disclosed")
    salary_max_lpa: float = Field(description="Disclosed maximum salary in INR lakhs per annum; 0 if not disclosed")
    required_skills: list[str]
    nice_to_have_skills: list[str]
    matched_required: list[str] = Field(description="Subset of required_skills the candidate profile clearly evidences")
    missing_required: list[str] = Field(description="Subset of required_skills NOT evidenced in the profile")
    matched_nice: list[str] = Field(description="Subset of nice_to_have_skills evidenced in the profile")
    ats_keywords: list[str] = Field(description="Important keywords/phrases an ATS would scan for")
    summary: str = Field(description="2-3 sentence summary of the role")


SYSTEM = """You are a precise technical recruiter. You analyse a job description against a
candidate's verified profile. Rules:
- A skill is 'matched' ONLY if the profile clearly evidences it (in skills, experience or projects).
- Accept true equivalents (e.g. 'RESTful services' == 'REST APIs', 'ReactJS' == 'React').
- Do NOT accept generalisations (Docker does not imply Kubernetes; MySQL does not imply PostgreSQL;
  OpenAI API usage does not imply model fine-tuning).
- Every required skill must appear in exactly one of matched_required / missing_required.
- Keep skill names short (1-4 words).
- List only concrete, checkable skills (languages, frameworks, tools, platforms, domains). Do NOT list
  generic fundamentals or soft skills as skills: data structures, algorithms, problem solving, OOP,
  CS fundamentals, communication, teamwork, ownership, SDLC, Agile/Scrum, debugging, code review,
  Git/version control, "strong coding skills". Every engineer is assumed to have these.
- When the JD accepts alternatives ("Java, C++ or Python", "React or Angular", "any cloud: AWS/GCP/Azure"),
  record ONE combined skill (e.g. "Java/C++/Python") and count it matched if the profile evidences any one.
- Mark a skill nice-to-have (not required) when the JD says preferred, plus, bonus, good to have, exposure to."""


def analyze_jd(jd_text: str, profile: dict) -> JDAnalysis:
    prompt = (f"CANDIDATE PROFILE:\n{profile_as_text(profile)}\n\n"
              f"JOB DESCRIPTION:\n{jd_text}\n\nAnalyse the job description against the profile.")
    result = generate_structured(prompt, JDAnalysis, system=SYSTEM)
    if result.track not in TRACKS:
        result.track = "other"
    return result


def compute_score(a: JDAnalysis, candidate_years: float) -> int:
    """70% required-skill coverage, 15% nice-to-have coverage, 15% experience fit."""
    req = len(a.required_skills)
    req_cov = min(1.0, len(a.matched_required) / req) if req else 1.0
    nice = len(a.nice_to_have_skills)
    nice_cov = min(1.0, len(a.matched_nice) / nice) if nice else 1.0
    gap = a.min_years_experience - candidate_years
    exp_fit = 1.0 if gap <= 0 else max(0.0, 1 - gap / 3)
    return round(100 * (0.70 * req_cov + 0.15 * nice_cov + 0.15 * exp_fit))


def salary_check(a: JDAnalysis, min_lpa: float, allow_undisclosed: bool = True) -> tuple[bool, str]:
    """Return (ok, reason). Rejects only when the posting's disclosed max is below the floor."""
    top = a.salary_max_lpa or a.salary_min_lpa
    if not top:
        return allow_undisclosed, "salary not disclosed"
    if top < min_lpa:
        return False, f"pays up to {top:g} LPA (< {min_lpa:g} LPA floor)"
    return True, f"pays up to {top:g} LPA"
