"""Paths, environment and YAML loading."""
from __future__ import annotations

import os
import re
import sys
from datetime import date
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
PRIVATE = ROOT / "private"
OUTPUT = ROOT / "output"
TEMPLATES = ROOT / "templates"

load_dotenv(ROOT / ".env")


def _load_yaml(private_name: str, fallback: str) -> dict:
    path = PRIVATE / private_name
    if not path.exists():
        path = ROOT / fallback
        print(f"[warn] private/{private_name} not found - using sample {fallback}", file=sys.stderr)
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_settings() -> dict:
    return _load_yaml("settings.yaml", "config/settings.example.yaml")


def load_profile() -> dict:
    """Load the master profile, dropping any entries still marked `todo: true`."""
    profile = _load_yaml("profile.yaml", "data/sample_profile.yaml")
    for key in ("experience", "platforms", "projects"):
        profile[key] = [e for e in (profile.get(key) or []) if not e.get("todo")]
    return profile


def experience_years(profile: dict, today: date | None = None) -> float:
    """Total professional experience in years, computed from experience start/end (YYYY-MM)."""
    today = today or date.today()
    months = 0
    for exp in profile.get("experience", []):
        sy, sm = (int(x) for x in str(exp["start"]).split("-")[:2])
        end = str(exp.get("end", "present"))
        ey, em = (today.year, today.month) if end.lower() == "present" else (int(x) for x in end.split("-")[:2])
        months += max(0, (ey - sy) * 12 + (em - sm))
    return round(months / 12, 1)


def gemini_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise SystemExit("GEMINI_API_KEY is missing. Copy .env.example to .env and add your key.")
    return key


def gemini_model() -> str:
    return os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()


def gemini_models() -> list[str]:
    """Primary model followed by fallbacks used when it is overloaded or retired."""
    fallbacks = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite")
    out: list[str] = []
    for m in [gemini_model(), *fallbacks.split(",")]:
        if (m := m.strip()) and m not in out:
            out.append(m)
    return out


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:40] or "x"
