"""Automated application submitters (LinkedIn Easy Apply, Naukri apply)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# applied          application submitted
# dry_run          form filled to the final step, NOT submitted (apply.auto_submit is off)
# needs_review     a required question couldn't be answered truthfully, or the form was unexpected
# already_applied  the site says you applied before
# external         the posting only accepts applications on the company site
# closed           no longer accepting applications
# skipped          not worth submitting (e.g. requires a city outside your preferred locations)
# error            something went wrong (retried on a later run)
OUTCOMES = ("applied", "dry_run", "needs_review", "already_applied", "external", "closed", "skipped", "error")


@dataclass
class ApplyResult:
    outcome: str
    detail: str = ""
    screenshot: str = ""
    questions: list[str] = field(default_factory=list)


class SessionExpired(RuntimeError):
    """Logged out - needs a manual `login`. Stops applying on that site for this run."""


class AccountWarning(RuntimeError):
    """The site shows a security check / restriction - stop ALL automation immediately."""


_WARNING = re.compile(r"unusual activity|security verification|verify you are (a )?human|"
                      r"account (has been )?restricted|temporarily restricted|captcha|let'?s do a quick security check",
                      re.I)


def check_page_health(page) -> None:
    url = page.url.lower()
    if "/checkpoint/" in url or "captcha" in url:
        raise AccountWarning(f"security checkpoint at {page.url}")
    if "/login" in url or "/authwall" in url or "nlogin" in url:
        raise SessionExpired(f"redirected to login ({page.url})")
    try:
        body = page.locator("body").inner_text(timeout=3000)[:5000]
    except Exception:
        return
    if _WARNING.search(body):
        raise AccountWarning(_WARNING.search(body).group(0))


def screenshot(page, folder: Path, name: str, full_page: bool = False) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{re.sub(r'[^A-Za-z0-9_-]+', '_', name)[:80]}.png"
    try:
        page.screenshot(path=str(path), full_page=full_page)
        return str(path)
    except Exception:
        return ""


def safe_click(loc, timeout: int = 8000) -> None:
    """Click like a person. Some sites wrap the button in a link or overlay that Playwright's hit-test
    sees as 'covering' it, so fall back to a forced click, then a DOM click."""
    try:
        loc.click(timeout=timeout)
        return
    except Exception:
        pass
    try:
        loc.click(force=True, timeout=timeout)
        return
    except Exception:
        pass
    loc.evaluate("e => e.click()")
