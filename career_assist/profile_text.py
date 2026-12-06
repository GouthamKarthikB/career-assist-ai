"""Helpers to flatten the master profile into text / skill sets."""
from __future__ import annotations


def all_skills(profile: dict) -> list[str]:
    out: list[str] = []
    for skills in (profile.get("skills") or {}).values():
        out.extend(skills)
    return out


def profile_as_text(profile: dict) -> str:
    """The whole profile as plain text - used as LLM context and for grounding checks."""
    lines = [profile.get("summary", "")]
    for cat, skills in (profile.get("skills") or {}).items():
        lines.append(f"{cat}: {', '.join(skills)}")
    for exp in profile.get("experience", []):
        lines.append(f"{exp['title']} at {exp['company']} ({exp['start']} - {exp.get('end', 'present')})")
        lines.extend(f"- {b}" for b in exp.get("bullets", []))
    for section in ("platforms", "projects"):
        for item in profile.get(section, []):
            lines.append(item["name"] + (f" (tech: {', '.join(item['tech'])})" if item.get("tech") else ""))
            lines.extend(f"- {b}" for b in item.get("bullets", []))
    for edu in profile.get("education", []):
        lines.append(f"{edu['degree']}, {edu['institution']}")
    return "\n".join(lines)
