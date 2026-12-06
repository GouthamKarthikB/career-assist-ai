"""Tailor the master profile to one job description - a full rewrite, never an invention.

What changes per job:
  * headline and summary written for the target role
  * skills regrouped and ordered by what the job asks for; irrelevant skills dropped
  * every experience bullet rewritten in the job's own terminology (facts from the work bullets and the
    platform bullets may be merged into stronger bullets)
  * the 2-4 most relevant projects chosen from the whole project pool and rewritten
  * section order chosen for the role (e.g. AI projects above work experience for AI roles)

What can never change (enforced by `validate`, not just by the prompt):
  * every rewritten bullet cites the profile bullets it is based on; technologies or numbers that are not in
    those sources make the bullet fall back to the original wording
  * skills must exist in the profile; job titles, companies, dates and education are copied, not generated
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from .llm import generate_structured
from .matcher import JDAnalysis
from .profile_text import all_skills, profile_as_text

# Technology vocabulary used to detect fabricated tech in rewritten text.
TECH_TERMS = [
    "python", "java", "javascript", "typescript", "kotlin", "swift", "golang", "rust", "c++", "c#",
    "scala", "ruby", "php", "dart", "flutter", "django", "django rest framework", "flask", "fastapi",
    "spring", "spring boot", "hibernate", "node.js", "nodejs", "express", "nestjs", "react",
    "react native", "expo", "redux", "next.js", "nextjs", "angular", "vue", "svelte", "tailwind",
    "bootstrap", "ant design", "material ui", "mysql", "postgresql", "postgres", "mongodb", "redis",
    "sqlite", "oracle", "dynamodb", "cassandra", "elasticsearch", "kafka", "rabbitmq", "celery",
    "aws", "azure", "gcp", "google cloud", "docker", "kubernetes", "terraform", "jenkins",
    "github actions", "graphql", "grpc", "microservices", "tensorflow", "keras", "pytorch",
    "scikit-learn", "sklearn", "pandas", "numpy", "langchain", "langgraph", "llamaindex",
    "hugging face", "transformers", "openai", "gemini", "llm", "llms", "rag", "vector database",
    "pinecone", "faiss", "chromadb", "nlp", "computer vision", "opencv", "cnn", "lstm", "librosa",
    "streamlit", "mlops", "mlflow", "airflow", "spark", "hadoop", "jest", "pytest", "selenium",
    "playwright", "cypress", "firebase", "nginx", "websocket", "websockets", "jwt", "oauth",
    "zoho", "wati", "whatsapp", "figma", "fine-tuning", "fine-tuned", "prompt engineering",
    "assemblyai", "pymupdf", "pydantic", "django channels", "agents", "agentic", "embeddings",
    "ci/cd", "linux", "power bi", "tableau", "snowflake", "databricks",
]
_TERM_RES = [(t, re.compile(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])")) for t in TECH_TERMS]
_NUM = re.compile(r"\d+(?:\.\d+)?")
# Claim words that add facts (quality, scale, process) - allowed only if the cited sources say them.
CLAIM_TERMS = ["real-time", "realtime", "scalable", "scalability", "secure", "security", "robust", "complex",
               "high-performance", "high performance", "performant", "comprehensive", "peer review", "peer reviews",
               "code review", "code reviews", "production-grade", "mission-critical", "enterprise-grade", "led",
               "mentored", "mentoring", "architected", "optimised", "optimized", "reduced", "improved", "increased",
               "thousands", "millions", "large-scale", "distributed", "low-latency", "end-to-end testing",
               "unit tests", "ci/cd", "deployed", "deployment", "cloud-native", "seamless", "efficient"]
_CLAIM_RES = [(t, re.compile(rf"(?<![a-z0-9-]){re.escape(t)}(?![a-z0-9-])")) for t in CLAIM_TERMS]
_WEAK_START = re.compile(r"^(worked|contributed|responsible|helped|assisted|involved|participated)\b", re.I)
# Weak openings -> the strongest verb that still says exactly the same thing (shared work stays "Co-").
_STRONGER = [
    (r"^Contributed to the development and maintenance of (the )?", "Co-developed and maintained the "),
    (r"^Contributed to (the )?frontend and backend development of (the )?", "Co-developed the frontend and backend of the "),
    (r"^Contributed to (the )?development of (the )?", "Co-developed the "),
    (r"^Contributed to ", "Co-developed "),
    (r"^Worked on (the )?", "Developed "),
    (r"^Worked with (\S+) for ", r"Used \1 for "),
    (r"^Worked with ", "Used "),
    (r"^Responsible for ", "Owned "),
]


def strengthen(text: str) -> str:
    """Replace a weak opening ("Worked on", "Contributed to") with an equally truthful strong verb."""
    for pat, rep in _STRONGER:
        new = re.sub(pat, rep, text, count=1, flags=re.I)
        if new != text:
            return new[0].upper() + new[1:]
    return text


def unsupported_terms(text: str, source_text: str) -> list[str]:
    """Tech terms present in `text` but absent from `source_text`."""
    low, src = text.lower(), source_text.lower()
    singular = {t: t[:-1] for t in TECH_TERMS if t.endswith("s") and t[:-1] in TECH_TERMS}   # llms -> llm
    out = []
    for t, rx in _TERM_RES:
        if rx.search(low) and not rx.search(src):
            if t in singular and re.search(rf"(?<![a-z0-9]){re.escape(singular[t])}(?![a-z0-9])", src):
                continue
            out.append(t)
    return out


def unsupported_claims(text: str, source_text: str) -> list[str]:
    low, src = text.lower(), source_text.lower()
    return [t for t, rx in _CLAIM_RES if rx.search(low) and not rx.search(src)]


def unsupported_numbers(text: str, source_text: str) -> list[str]:
    allowed = set(_NUM.findall(source_text))
    return [n for n in _NUM.findall(text) if n not in allowed]


def experience_phrase(profile: dict, today: date | None = None) -> str:
    """'1.5+ years' style phrase computed from the experience dates (never typed by the model)."""
    from .config import experience_years
    years = experience_years(profile, today)
    if years < 1:
        return f"{round(years * 12)} months"
    return f"{int(years * 2) / 2:g}+ years"


# ---------------------------------------------------------------- LLM output model

class SkillGroup(BaseModel):
    category: str = Field(description="Short group label, e.g. 'AI / LLM', 'Backend', 'Frontend', 'Databases'")
    skills: list[str] = Field(description="Skills copied verbatim from PROFILE SKILLS, most relevant first")


class OutBullet(BaseModel):
    text: str = Field(description="One rewritten bullet, 16-32 words, starting with a strong past-tense verb")
    sources: list[str] = Field(description="Ids of the profile bullets this bullet is based on, e.g. ['exp0.b1', 'plat0.b4']")


class ExperienceOut(BaseModel):
    id: str = Field(description="Experience id, e.g. exp0")
    bullets: list[OutBullet] = Field(description="5-7 bullets, most relevant to the job first. May merge facts from this "
                                                 "job's bullets and from the platform bullets (plat*)")


class ProjectOut(BaseModel):
    id: str = Field(description="Project id, e.g. proj3")
    bullets: list[OutBullet] = Field(description="2-3 bullets; sources must be bullets of this same project")


class TailoredResume(BaseModel):
    headline: str = Field(description="Line under the name: role family + 3-4 strongest matching skills, e.g. "
                                      "'Python Developer | AI & LLM Applications | Django · React'")
    summary: str = Field(description="2-3 sentences written for this role")
    skill_groups: list[SkillGroup] = Field(description="4-6 groups, the job's must-have skills first")
    experience: list[ExperienceOut]
    projects: list[ProjectOut] = Field(description="The 2-4 most relevant projects, most relevant first")
    projects_first: bool = Field(description="True ONLY when the candidate has no professional experience; "
                                             "real work experience always goes first")


SYSTEM = """You are an expert technical resume writer for software and AI roles in India. You rewrite a
candidate's resume for ONE specific job so it passes ATS keyword screening and impresses a recruiter in a
6-second scan - while staying 100% truthful.

TRUTH RULES (a violation is a failure):
1. Use ONLY facts in the candidate profile. Never add a technology, tool, metric, number, user count,
   percentage, team size, title or responsibility that the cited source bullets do not state.
2. Every bullet lists `sources`: the ids of the profile bullets it is based on. A bullet may combine facts
   from several sources, but must not say anything those sources don't.
3. Skills are copied verbatim from PROFILE SKILLS. Do not list a skill the profile lacks, even if the job wants it.
4. The candidate's experience is exactly the phrase given as EXPERIENCE - use it as written, never another number.

WRITING RULES:
- Every bullet starts with a strong past-tense verb (Built, Engineered, Designed, Developed, Integrated,
  Automated, Implemented, Delivered, Created, Extended). Never start with Worked, Contributed,
  Responsible, Helped or Assisted.
- Pattern: what you built + how (technologies) + why it mattered (the business purpose stated in the source).
- Mirror the job description's own terminology wherever it truthfully describes the work (e.g. if the JD
  says "RESTful microservices" and the source says "REST APIs", write "RESTful APIs"; if it says
  "third-party integrations", use that phrase).
- Put the bullets that match the job's must-have skills first. Drop bullets irrelevant to this job.
- SPECIFICITY BEATS GENERALITY. Recruiters skip generic bullets ("Developed backend functionality using
  Python and Django"). Every bullet must keep the concrete specifics its sources state: the named
  integrations (e.g. Zoho Books, WATI/WhatsApp, OpenAI), the business objects handled (e.g. sales orders,
  invoices, purchase orders, payments, credit notes), the named features (e.g. offline-capable survey
  submission and sync, dynamic question rendering, session scheduling with meeting links) and the domain
  (learning platform, coaching platform, CSR portal). Prefer a source's specifics over its generic lines.
    BAD : "Integrated third-party APIs to automate business operations across platforms."
    GOOD: "Integrated the Zoho Books API into a Django finance module to sync customers, sales orders,
           invoices, purchase orders, payments and credit notes for a learning platform."
- Experience: 6-7 bullets, each about ONE concrete piece of work. Build them mostly from the platform
  bullets (plat*), which hold the specifics, naming the platform domain (learning platform, coaching
  platform, CSR portal) - not the platform brand names. Never spend a bullet on Git/GitHub usage or
  "collaborated with the team".
- Projects: pick the 2-4 most relevant to THIS job (for AI/ML/LLM roles prefer the AI projects; for
  full-stack roles prefer full-stack ones). 2-3 bullets each.
- Summary: 2-3 crisp sentences: role family + EXPERIENCE + the job's top matched skills + the kind of
  systems built. No clichés (passionate, hardworking, team player, dynamic, results-driven).
- Headline and summary use a GENERIC role family (Software Engineer, Software Developer, Python Developer,
  Full-Stack Developer, Backend Developer, AI/ML Engineer, Python & AI Developer) - never copy the target job's
  exact title and never a seniority/level word (Associate, Junior, Senior, Lead, II, SDE-1) the candidate's
  own title doesn't have. Headline = role family + 3-4 strongest matching skills.
- Skills: 4-6 groups; the job's must-have skills first; drop skills irrelevant to this job.
- No embellishing adjectives or process claims the sources don't state: real-time, scalable, secure, robust,
  complex, comprehensive, high-performance, efficient, seamless, optimised, peer/code reviews, deployed, led,
  architected, improved/reduced/increased. Strength comes from precise verbs and the job's keywords, not adjectives.
- Project bullets: what the project does end to end + the exact libraries/APIs used + the hardest part
  (e.g. validation guardrails, fallback chain, WebSocket consumers, confidence scoring).
- Concise: the whole resume must fit on one page: at most 7 experience bullets and 8 project bullets in total."""


# ---------------------------------------------------------------- profile indexing

def _indexed_profile(profile: dict) -> tuple[str, dict[str, dict], dict[str, str]]:
    """Render the profile with ids; return (text, sections_by_id, bullets_by_id)."""
    sections: dict[str, dict] = {}
    bullets: dict[str, str] = {}
    lines: list[str] = []
    for prefix, key in (("exp", "experience"), ("plat", "platforms"), ("proj", "projects")):
        for i, item in enumerate(profile.get(key, [])):
            sid = f"{prefix}{i}"
            sections[sid] = {"kind": key, "item": item}
            if key == "experience":
                head = f"{item['title']} at {item['company']}"
            else:
                head = item["name"] + (f"  [tech: {', '.join(item['tech'])}]" if item.get("tech") else "")
            lines.append(f"[{sid}] ({key}) {head}")
            for j, b in enumerate(item.get("bullets", [])):
                bid = f"{sid}.b{j}"
                bullets[bid] = b
                lines.append(f"   [{bid}] {b}")
    return "\n".join(lines), sections, bullets


def tailor_resume(profile: dict, jd_text: str, analysis: JDAnalysis) -> dict:
    indexed, sections, bullets = _indexed_profile(profile)
    skills_txt = "\n".join(f"{c}: {', '.join(s)}" for c, s in (profile.get("skills") or {}).items())
    years = experience_phrase(profile)
    prompt = (
        f"EXPERIENCE: {years}\n\n"
        f"PROFILE SUMMARY (original):\n{profile.get('summary', '')}\n\nPROFILE SKILLS:\n{skills_txt}\n\n"
        f"PROFILE SECTIONS AND BULLETS:\n{indexed}\n\n"
        f"TARGET ROLE: {analysis.job_title} at {analysis.company} (track: {analysis.track})\n"
        f"MUST-HAVE SKILLS THE CANDIDATE HAS: {', '.join(analysis.matched_required)}\n"
        f"NICE-TO-HAVE SKILLS THE CANDIDATE HAS: {', '.join(analysis.matched_nice)}\n"
        f"ATS KEYWORDS IN THE JOB: {', '.join(analysis.ats_keywords)}\n"
        f"(Skills the job wants that the candidate LACKS - never claim these: {', '.join(analysis.missing_required)})\n\n"
        f"JOB DESCRIPTION:\n{jd_text[:9000]}"
    )
    draft = generate_structured(prompt, TailoredResume, system=SYSTEM, temperature=0.4)
    resume = validate(draft, profile, sections, bullets, years)
    resume["keyword_coverage"] = keyword_coverage(resume, analysis)
    return resume


# ---------------------------------------------------------------- grounding

def _check_bullet(b: OutBullet, allowed_prefixes: tuple[str, ...], bullets: dict[str, str],
                  extra_source: str, audit: list[str], tech_pool: str = "") -> str | None:
    """Return the validated bullet text, the original wording if the rewrite isn't grounded, or None.
    `tech_pool` = the stack of the same job/project: technologies may come from it, while numbers and
    claims must still be stated by the cited bullets."""
    srcs = [s for s in b.sources if s in bullets and s.startswith(allowed_prefixes)]
    if not srcs:
        audit.append(f"bullet dropped (no valid source): {b.text[:60]}")
        return None
    source = "\n".join(bullets[s] for s in srcs) + "\n" + extra_source
    text = re.sub(r"\s+", " ", b.text).strip().rstrip(";")
    problems = []
    if bad := unsupported_terms(text, source + "\n" + tech_pool):
        problems.append(f"unsupported tech {bad}")
    if bad := unsupported_numbers(text, source):
        problems.append(f"unsupported numbers {bad}")
    if bad := unsupported_claims(text, source):
        problems.append(f"unsupported claims {bad}")
    if len(text) > 300 or len(text.split()) < 6:
        problems.append("length")
    if problems:
        audit.append(f"{'+'.join(srcs)} reverted to original ({'; '.join(problems)})")
        return strengthen(bullets[srcs[0]])
    text = strengthen(text)
    if _WEAK_START.match(text):
        audit.append(f"weak verb kept: {text[:40]}")
    return text


def validate(draft: TailoredResume, profile: dict, sections: dict[str, dict], bullets: dict[str, str],
             years: str | None = None) -> dict:
    """Ground the LLM draft in the profile and build the final render model + an audit log."""
    source = profile_as_text(profile)
    years = years or experience_phrase(profile)
    audit: list[str] = []

    headline = re.sub(r"\s+", " ", draft.headline).strip()
    if re.search(r"\b(associate|junior|senior|sr\.?|lead|principal|staff|intern|ii|iii)\b", headline, re.I):
        audit.append(f"headline seniority word removed: {headline}")
        headline = re.sub(r"\b(associate|junior|senior|sr\.?|lead|principal|staff|intern|ii|iii)\b\s*", "", headline, flags=re.I).strip()
    if bad := unsupported_terms(headline, source):
        audit.append(f"headline reverted (unsupported: {bad})")
        headline = ""
    def _summary_problems(text: str) -> list[str]:
        return (unsupported_terms(text, source) + unsupported_numbers(text, source + " " + years)
                + unsupported_claims(text, source))

    summary = re.sub(r"\s+", " ", draft.summary).strip()
    if bad := _summary_problems(summary):
        # keep the tailored sentences that are clean; drop only the ones with unsupported content
        kept = [x for x in re.split(r"(?<=[.!?])\s+", summary) if x and not _summary_problems(x)]
        audit.append(f"summary: dropped sentence(s) with {bad}")
        summary = " ".join(kept)
    if len(summary.split()) < 12:
        audit.append("summary reverted (too short after checks)")
        summary = profile.get("summary", "").strip()

    # skills: verbatim profile skills only
    known = {s.lower(): s for s in all_skills(profile)}
    skill_groups, used = [], set()
    for g in draft.skill_groups:
        kept = []
        for s in g.skills:
            canon = known.get(s.strip().lower())
            if canon is None:
                audit.append(f"skill dropped (not in profile): {s}")
            elif canon.lower() not in used:
                kept.append(canon)
                used.add(canon.lower())
        if kept:
            skill_groups.append({"category": g.category.strip(), "skills": kept})
    if sum(len(g["skills"]) for g in skill_groups) < 6:
        audit.append("skills reverted (too few valid)")
        skill_groups = [{"category": c, "skills": s} for c, s in (profile.get("skills") or {}).items()]

    # experience: rewritten bullets grounded in exp*/plat* bullets; titles/dates copied from the profile
    experience = []
    exp_ids = [sid for sid, s in sections.items() if s["kind"] == "experience"]
    drafted = {e.id: e for e in draft.experience}
    for sid in exp_ids:
        item = dict(sections[sid]["item"])
        texts: list[str] = []
        job_stack = "\n".join(v for k, v in bullets.items() if k.startswith((sid + ".", "plat")))
        for b in (drafted[sid].bullets if sid in drafted else []):
            t = _check_bullet(b, (sid + ".", "plat"), bullets, "", audit, tech_pool=job_stack)
            if t and t not in texts:
                texts.append(t)
        if len(texts) < 3:
            audit.append(f"{sid}: too few grounded bullets - original bullets used")
            texts = [strengthen(x) for x in item.get("bullets", [])]
        item["bullets"] = texts[:7]
        experience.append(item)

    # projects: chosen from the pool, bullets grounded in that project's bullets (+ its tech list)
    projects = []
    for p in draft.projects:
        sec = sections.get(p.id)
        if not sec or sec["kind"] != "projects" or any(x["_id"] == p.id for x in projects):
            continue
        item = dict(sec["item"])
        tech = ", ".join(item.get("tech") or [])
        texts = []
        for b in p.bullets:
            t = _check_bullet(b, (p.id + ".",), bullets, tech, audit)
            if t and t not in texts:
                texts.append(t)
        item["bullets"] = texts or list(item.get("bullets", []))
        item["_id"] = p.id
        projects.append(item)
        if len(projects) == 4:
            break
    if not projects:
        audit.append("projects: none chosen - first two used")
        projects = [dict(s["item"], _id=sid) for sid, s in sections.items() if s["kind"] == "projects"][:2]

    return {
        "name": profile["name"],
        "contact": profile.get("contact", {}),
        "headline": headline,
        "summary": summary,
        "skill_groups": skill_groups,
        "experience": experience,
        "platforms": [],                       # folded into the experience bullets
        "projects": projects,
        "projects_first": bool(draft.projects_first) and not experience,   # a real job always leads
        "education": profile.get("education", []),
        "audit": audit,
    }


def keyword_coverage(resume: dict, analysis: JDAnalysis) -> dict:
    """Which of the job's matched skills / ATS keywords actually appear in the final resume text."""
    text = json.dumps({k: resume[k] for k in ("headline", "summary", "skill_groups", "experience", "projects")}).lower()
    wanted = list(dict.fromkeys(analysis.matched_required + analysis.matched_nice))
    hit = [k for k in wanted if k.lower() in text]
    return {"matched_skills_shown": len(hit), "matched_skills_total": len(wanted),
            "missing_from_resume": [k for k in wanted if k not in hit]}


def write_tailored_resume(profile: dict, jd_text: str, analysis: JDAnalysis, meta: dict | None = None,
                          out_root: Path | None = None) -> tuple[Path, list[str]]:
    """Tailor, validate and write resume.html / resume PDF / jd.txt / analysis.json. Returns (pdf, audit)."""
    from .config import OUTPUT, slug
    from .render import html_to_pdf, render_html

    resume = tailor_resume(profile, jd_text, analysis)
    out_dir = (out_root or OUTPUT) / f"{date.today()}_{slug(analysis.company)}_{slug(analysis.job_title)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    html = render_html(resume)
    (out_dir / "resume.html").write_text(html, encoding="utf-8")
    (out_dir / "jd.txt").write_text(jd_text, encoding="utf-8")
    (out_dir / "analysis.json").write_text(json.dumps(
        {**(meta or {}), **analysis.model_dump(), "guardrail_audit": resume["audit"],
         "keyword_coverage": resume.get("keyword_coverage")}, indent=2), encoding="utf-8")
    pdf = out_dir / f"{slug(profile['name']).replace('-', '_').title()}_Resume.pdf"
    html_to_pdf(html, pdf)
    return pdf, resume["audit"]
