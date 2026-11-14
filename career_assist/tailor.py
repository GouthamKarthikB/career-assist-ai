"""Tailor the master profile to a job description - select, reorder, rephrase. Never invent.

The LLM output is validated against the master profile:
  * skills must already exist in the profile
  * bullets are referenced by id; rephrased text may not introduce technologies the profile lacks
  * anything that fails validation falls back to the original profile wording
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

# Technology vocabulary used to detect fabricated tech in rephrased text.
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
    "pinecone", "faiss", "chromadb", "nlp", "computer vision", "opencv", "cnn", "librosa",
    "streamlit", "mlops", "mlflow", "airflow", "spark", "hadoop", "jest", "pytest", "selenium",
    "playwright", "cypress", "firebase", "nginx", "websocket", "websockets", "jwt", "oauth",
    "zoho", "wati", "whatsapp", "figma", "fine-tuning", "fine-tuned", "prompt engineering",
]
_TERM_RES = [(t, re.compile(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])")) for t in TECH_TERMS]


def unsupported_terms(text: str, source_text: str) -> list[str]:
    """Tech terms present in `text` but absent from `source_text`."""
    low, src = text.lower(), source_text.lower()
    return [t for t, rx in _TERM_RES if rx.search(low) and not rx.search(src)]


class SkillGroup(BaseModel):
    category: str
    skills: list[str]


class Bullet(BaseModel):
    id: str = Field(description="Bullet id from the profile, e.g. exp0.b2")
    text: str = Field(description="Rephrased bullet, using ONLY facts from the original bullet")


class Section(BaseModel):
    id: str = Field(description="Section id from the profile, e.g. exp0, plat1, proj0")
    bullets: list[Bullet]


class TailoredResume(BaseModel):
    headline: str = Field(description="Short headline under the name, e.g. 'Software Developer | Python, Django, React'")
    summary: str
    skill_groups: list[SkillGroup]
    sections: list[Section] = Field(description="Most relevant first. Include every exp/plat section; projects only if relevant")


SYSTEM = """You tailor a candidate's resume to a job description.
ABSOLUTE RULES - violating them is a failure:
1. Use ONLY facts in the candidate profile. Never add a skill, tool, metric, number, responsibility
   or title that is not explicitly in the profile.
2. Skills in skill_groups must be copied verbatim from the profile skills list.
3. Bullets are referenced by their id. You may reorder bullets, drop weak ones, and rephrase a bullet
   to use the job's terminology - but the rephrased bullet must say nothing the original doesn't.
4. Never invent percentages, user counts or other numbers.
Goal: maximise honest relevance - put the most relevant skills, bullets and sections first, and use
the job's own wording where it truthfully describes the candidate's work."""


def _indexed_profile(profile: dict) -> tuple[str, dict[str, dict], dict[str, str]]:
    """Render the profile with ids; return (text, sections_by_id, bullets_by_id)."""
    sections: dict[str, dict] = {}
    bullets: dict[str, str] = {}
    lines: list[str] = []
    for prefix, key, label in (("exp", "experience", "title"), ("plat", "platforms", "name"),
                               ("proj", "projects", "name")):
        for i, item in enumerate(profile.get(key, [])):
            sid = f"{prefix}{i}"
            sections[sid] = {"kind": key, "item": item}
            head = f"{item['title']} at {item['company']}" if key == "experience" else item[label]
            lines.append(f"[{sid}] ({key}) {head}")
            for j, b in enumerate(item.get("bullets", [])):
                bid = f"{sid}.b{j}"
                bullets[bid] = b
                lines.append(f"   [{bid}] {b}")
    return "\n".join(lines), sections, bullets


def tailor_resume(profile: dict, jd_text: str, analysis: JDAnalysis) -> dict:
    indexed, sections, bullets = _indexed_profile(profile)
    skills_txt = "\n".join(f"{c}: {', '.join(s)}" for c, s in (profile.get("skills") or {}).items())
    prompt = (
        f"PROFILE SUMMARY:\n{profile.get('summary', '')}\n\nPROFILE SKILLS:\n{skills_txt}\n\n"
        f"PROFILE SECTIONS AND BULLETS:\n{indexed}\n\n"
        f"TARGET ROLE: {analysis.job_title} at {analysis.company}\n"
        f"ATS KEYWORDS: {', '.join(analysis.ats_keywords)}\n"
        f"MATCHED SKILLS: {', '.join(analysis.matched_required + analysis.matched_nice)}\n\n"
        f"JOB DESCRIPTION:\n{jd_text}"
    )
    draft = generate_structured(prompt, TailoredResume, system=SYSTEM, temperature=0.3)
    return validate(draft, profile, sections, bullets)


def validate(draft: TailoredResume, profile: dict, sections: dict[str, dict],
             bullets: dict[str, str]) -> dict:
    """Ground the LLM draft in the profile and build the final render model + an audit log."""
    source = profile_as_text(profile)
    audit: list[str] = []

    # Headline & summary
    headline, summary = draft.headline.strip(), draft.summary.strip()
    if bad := unsupported_terms(headline, source):
        audit.append(f"headline reverted (unsupported: {bad})")
        headline = ""
    bad = unsupported_terms(summary, source)
    if bad or not summary:
        audit.append(f"summary reverted (unsupported: {bad or 'empty'})")
        summary = profile.get("summary", "").strip()

    # Skills: only verbatim profile skills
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
            skill_groups.append({"category": g.category, "skills": kept})
    if not skill_groups:
        skill_groups = [{"category": c, "skills": s} for c, s in (profile.get("skills") or {}).items()]

    # Sections & bullets
    chosen: dict[str, list[str]] = {}
    order: list[str] = []
    for sec in draft.sections:
        if sec.id not in sections or sec.id in chosen:
            continue
        texts = []
        for b in sec.bullets:
            original = bullets.get(b.id)
            if original is None or not b.id.startswith(sec.id + "."):
                audit.append(f"bullet ignored (unknown id): {b.id}")
                continue
            text = b.text.strip() or original
            if bad := unsupported_terms(text, original + "\n" + source):
                audit.append(f"{b.id} reverted (unsupported: {bad})")
                text = original
            texts.append(text)
        chosen[sec.id] = texts
        order.append(sec.id)

    def build(kind: str) -> list[dict]:
        ids = [sid for sid, s in sections.items() if s["kind"] == kind]
        if kind == "experience":           # experience stays chronological and is never dropped
            ranked = ids
        else:
            ranked = [sid for sid in order if sid in ids]
            if kind == "platforms":          # platforms are real work - never dropped
                ranked += [sid for sid in ids if sid not in ranked]
            elif not ranked:
                ranked = ids
        out = []
        for sid in ranked:
            item = dict(sections[sid]["item"])
            item["bullets"] = chosen.get(sid) or item.get("bullets", [])
            out.append(item)
        return out

    return {
        "name": profile["name"],
        "contact": profile.get("contact", {}),
        "headline": headline,
        "summary": summary,
        "skill_groups": skill_groups,
        "experience": build("experience"),
        "platforms": build("platforms"),
        "projects": build("projects"),
        "education": profile.get("education", []),
        "audit": audit,
    }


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
        {**(meta or {}), **analysis.model_dump(), "guardrail_audit": resume["audit"]}, indent=2), encoding="utf-8")
    pdf = out_dir / f"{slug(profile['name']).replace('-', '_').title()}_Resume.pdf"
    html_to_pdf(html, pdf)
    return pdf, resume["audit"]
