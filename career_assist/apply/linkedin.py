"""LinkedIn Easy Apply through the logged-in persistent profile.

Walks the Easy Apply dialog step by step: fill fields from the answer bank, upload the tailored
resume, Next / Review, and finally Submit (or stop before Submit in dry-run mode).
"""
from __future__ import annotations

import re
from pathlib import Path

from ..answers import AnswerBank
from . import ApplyResult, check_page_health, screenshot
from .form import fill_form

_EASY = re.compile(r"easy apply", re.I)
_NEXT = re.compile(r"^(next|continue|continue to next step)\b", re.I)
_REVIEW = re.compile(r"^review\b", re.I)
_SUBMIT = re.compile(r"^submit application\b", re.I)
_FOLLOW = re.compile(r"follow\b", re.I)
_SENT = re.compile(r"application (was )?sent|application submitted|you applied|applied to", re.I)
_DIALOG_TITLE = re.compile(r"apply to|easy apply|submit application|contact info", re.I)
MAX_STEPS = 12


def _visible(loc) -> bool:
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


_ERROR_LINE = re.compile(r"^(this field is required|invalid input|please (enter|select|make) .*|"
                         r"enter a (valid|whole|decimal) .*|required)\.?$", re.I)


def _blocking_questions(dialog_text: str) -> list[str]:
    """Questions shown with a validation error: the nearest non-error line above each error message."""
    lines = [ln.strip() for ln in dialog_text.splitlines() if ln.strip()]
    out = []
    for i, ln in enumerate(lines):
        if _ERROR_LINE.match(ln):
            prev = next((lines[j] for j in range(i - 1, -1, -1) if not _ERROR_LINE.match(lines[j])), "")
            out.append(f"{prev[:120]} ({ln})")
    return out


def _discard(page) -> None:
    """Close the Easy Apply dialog without saving a draft."""
    try:
        page.get_by_role("button", name=re.compile(r"^dismiss", re.I)).first.click(timeout=3000)
    except Exception:
        page.keyboard.press("Escape")
    try:
        page.get_by_role("button", name=re.compile(r"^discard", re.I)).first.click(timeout=4000)
    except Exception:
        pass
    page.wait_for_timeout(1000)


def apply_linkedin(page, job, resume_pdf: str | None, bank: AnswerBank, submit: bool,
                   shots: Path, wait=lambda ms: None) -> ApplyResult:
    page.goto(f"https://www.linkedin.com/jobs/view/{job['external_id']}/", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    check_page_health(page)
    body = page.locator("main").first.inner_text(timeout=10_000) if _visible(page.locator("main")) else ""
    if re.search(r"no longer accepting applications", body, re.I):
        return ApplyResult("closed", "no longer accepting applications")
    if re.search(r"\bapplied\b.{0,20}\bago\b|application submitted", body, re.I):
        return ApplyResult("already_applied", "LinkedIn shows you already applied")

    easy = page.get_by_role("button", name=_EASY)
    if not _visible(easy):
        if _visible(page.get_by_role("button", name=re.compile(r"^apply\b", re.I))) or \
           _visible(page.get_by_role("link", name=re.compile(r"^apply\b", re.I))):
            return ApplyResult("external", "applies on the company site")
        return ApplyResult("error", "Easy Apply button not found", screenshot(page, shots, f"li_{job['id']}_nobutton"))
    easy.first.click()
    page.wait_for_timeout(2500)
    # The Easy Apply modal is a native <dialog> (older layouts: role=dialog) titled "Apply to <company>".
    dialog = page.get_by_role("dialog").filter(has_text=_DIALOG_TITLE).filter(visible=True).last
    if not _visible(dialog):
        return ApplyResult("error", "Easy Apply dialog not found", screenshot(page, shots, f"li_{job['id']}_nodialog"))

    last_text = ""
    bank.unanswered = []
    bank.flags = set()
    for step in range(MAX_STEPS):
        check_page_health(page)
        missing = fill_form(dialog, bank, resume_pdf, step, uncheck=_FOLLOW)
        if "location_mismatch" in bank.flags:
            shot = screenshot(page, shots, f"li_{job['id']}_location")
            _discard(page)
            return ApplyResult("skipped", "asks about a location outside your preferred cities", shot)
        if missing:
            shot = screenshot(page, shots, f"li_{job['id']}_needs_review")
            _discard(page)
            return ApplyResult("needs_review", "unanswered required questions", shot, missing)
        page.wait_for_timeout(800)

        submit_btn = dialog.get_by_role("button", name=_SUBMIT)
        if _visible(submit_btn):
            fill_form(dialog, bank, None, step + 100, uncheck=_FOLLOW)     # untick "follow company"
            shot = screenshot(page, shots, f"li_{job['id']}_final")
            if not submit:
                _discard(page)
                return ApplyResult("dry_run", "filled to final step (not submitted)", shot)
            submit_btn.first.click()
            page.wait_for_timeout(4000)
            text = page.locator("body").inner_text(timeout=5000)
            done = _SENT.search(text)
            try:
                page.get_by_role("button", name=re.compile(r"^(done|dismiss)", re.I)).first.click(timeout=3000)
            except Exception:
                pass
            if done:
                return ApplyResult("applied", "Easy Apply submitted", shot)
            return ApplyResult("error", "clicked Submit but no confirmation seen",
                               screenshot(page, shots, f"li_{job['id']}_after_submit"))

        btn = dialog.get_by_role("button", name=_REVIEW)
        if not _visible(btn):
            btn = dialog.get_by_role("button", name=_NEXT)
        if not _visible(btn):
            shot = screenshot(page, shots, f"li_{job['id']}_stuck")
            _discard(page)
            return ApplyResult("needs_review", "unexpected Easy Apply step", shot)
        btn.first.click()
        page.wait_for_timeout(2000)
        wait(0)

        text = dialog.inner_text(timeout=5000)[:4000]
        err_text = " | ".join(_blocking_questions(text))[:300]
        if err_text or text == last_text:
            shot = screenshot(page, shots, f"li_{job['id']}_validation")
            _discard(page)
            blocking = _blocking_questions(text)
            return ApplyResult("needs_review", f"form did not advance: {err_text or 'same step twice'}", shot,
                               blocking or bank.unanswered)
        last_text = text
    _discard(page)
    return ApplyResult("needs_review", f"more than {MAX_STEPS} steps")
