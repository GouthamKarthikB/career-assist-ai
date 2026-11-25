"""Job-portal accounts created on your behalf (Workday sites etc.).

Stored ONLY in private/accounts.yaml (git-ignored). One strong random password is generated once and
reused for every portal; it is never printed or logged. Delete the file to forget everything.
"""
from __future__ import annotations

import secrets
import string
from datetime import datetime

import yaml

from .config import ROOT

ACCOUNTS = ROOT / "private" / "accounts.yaml"


def _load() -> dict:
    if ACCOUNTS.exists():
        return yaml.safe_load(ACCOUNTS.read_text(encoding="utf-8")) or {}
    return {}


def _save(data: dict) -> None:
    ACCOUNTS.parent.mkdir(exist_ok=True)
    ACCOUNTS.write_text("# PRIVATE - git-ignored. Job-portal logins created by the bot.\n"
                        + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _new_password() -> str:
    # Workday rules: 8+ chars, upper, lower, digit, special. 20 random chars covers every portal.
    while True:
        pw = "".join(secrets.choice(string.ascii_letters + string.digits + "!@#$%^*_-") for _ in range(20))
        if (any(c.isupper() for c in pw) and any(c.islower() for c in pw) and any(c.isdigit() for c in pw)
                and any(c in "!@#$%^*_-" for c in pw)):
            return pw


def password() -> str:
    data = _load()
    if not data.get("password"):
        data["password"] = _new_password()
        _save(data)
    return data["password"]


def get(site: str) -> dict | None:
    return (_load().get("sites") or {}).get(site)


def record(site: str, email: str, status: str) -> None:
    """status: created | verified | needs_email_verification | exists"""
    data = _load()
    data.setdefault("sites", {})[site] = {"email": email, "status": status,
                                          "updated": datetime.now().strftime("%Y-%m-%d %H:%M")}
    if not data.get("password"):
        data["password"] = _new_password()
    _save(data)
