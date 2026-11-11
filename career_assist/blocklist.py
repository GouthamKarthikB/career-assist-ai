"""Company blocklist: companies we never apply to and whose employees we never contact."""
from __future__ import annotations

import re

# Generic words stripped before comparing names, so "Acme Pvt Ltd" == "ACME Private Limited".
_GENERIC = {
    "pvt", "private", "ltd", "limited", "llp", "inc", "llc", "corp", "corporation",
    "co", "company", "technologies", "technology", "solutions", "consulting", "india", "the",
}
_MIN_KEY_LEN = 4  # ignore very short keys - they would cause false positives


def normalize(name: str | None) -> str:
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    return "".join(w for w in words if w not in _GENERIC)


def _squash(text: str | None) -> str:
    return "".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


class Blocklist:
    def __init__(self, companies: list[str] | None):
        self._entries = []
        for name in companies or []:
            key = normalize(name)
            if len(key) >= _MIN_KEY_LEN:
                self._entries.append((name, key))

    @classmethod
    def from_settings(cls, settings: dict) -> "Blocklist":
        return cls((settings.get("blocklist") or {}).get("companies"))

    def match(self, company: str | None) -> str | None:
        """Return the blocklist entry matching this company name, or None."""
        key = normalize(company)
        if not key:
            return None
        for original, blocked in self._entries:
            if blocked in key:
                return original
        return None

    def is_blocked(self, company: str | None) -> bool:
        return self.match(company) is not None

    def scan_text(self, text: str | None) -> list[str]:
        """Blocklisted names mentioned anywhere in free text (e.g. a JD naming its client)."""
        squashed = _squash(text)
        return sorted({orig for orig, key in self._entries if key in squashed})
