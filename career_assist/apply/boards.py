"""In-platform apply on smaller job boards (Hirist, Instahyre) with the logged-in browser profile.

Both apply with the resume/profile already stored on the site: click Apply, answer any screening
form from the answer bank, and confirm the site shows the job as applied. Anything unexpected is left
for review (never retried blindly, so nothing is submitted twice).
"""
from __future__ import annotations

import re
from pathlib import Path

from ..answers import AnswerBank
from . import ApplyResult, SessionExpired, check_page_health, screenshot
from .form import fill_form

_SUCCESS = re.compile(r"applied successfully|successfully applied|application (has been )?(sent|submitted)|"
                      r"you have (already )?applied|thank you for applying|applied for this job", re.I)
_APPLIED_BTN = re.compile(r"^\s*((already\s+)?applied|application sent)\s*[✓!]?\s*$", re.I)
_APPLY_BTN = re.compile(r"^\s*(easy\s+|quick\s+)?apply(\s+now)?\s*$", re.I)
_LOGIN_BTN = re.compile(r"(login|log in|sign ?in|register|sign ?up) to apply", re.I)
_CLOSED = re.compile(r"no longer (accepting|available|active)|job (has )?(expired|closed)|position (is )?closed|"
                     r"this job is (not active|inactive)", re.I)
_EXTERNAL = re.compile(r"apply on company (site|website)|apply on (the )?employer", re.I)
_NEXT = re.compile(r"^\s*(submit|apply|send application|continue|next|save (and|&) (continue|apply)|done|confirm)\s*$", re.I)
_SIMILAR = re.compile(r"similar (jobs|roles|openings)|more jobs like|also apply|apply to (all|these|more)", re.I)
MAX_STEPS = 6


def _visible(loc) -> bool:
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


def _body(page, n: int = 8000) -> str:
    try:
        return page.locator("body").inner_text(timeout=5000)[:n]
    except Exception:
        return ""


def _button(scope, pattern):
    for role in ("button", "link"):
        loc = scope.get_by_role(role, name=pattern)
        try:
            for i in range(min(loc.count(), 6)):
                if loc.nth(i).is_visible():
                    return loc.nth(i)
        except Exception:
            continue
    return None


_PAGE_NEXT = re.compile(r"^\s*(submit( (application|form|answers))?|send application|continue|next|"
                        r"save (and|&) (continue|submit))\s*$", re.I)
_PAGE_FORM_TEXT = re.compile(r"before you submit|mandatory question|submit a form|screening question|"
                             r"answer (the|these|a few) questions", re.I)


def _page_form(page):
    """A screening questionnaire shown as a whole page after clicking Apply."""
    if not _PAGE_FORM_TEXT.search(_body(page, 4000)):
        return None
    for sel in ("form", "main", "body"):
        loc = page.locator(sel)
        try:
            for i in range(min(loc.count(), 5)):
                c = loc.nth(i)
                if c.is_visible() and c.locator("textarea, input:not([type=hidden]), select").count():
                    return c
        except Exception:
            continue
    return None


def _click(loc) -> None:
    """Click like a person. Some sites wrap the button in a link that Playwright's hit-test sees as
    'covering' it (Instahyre), so fall back to a forced click, then a DOM click."""
    try:
        loc.click(timeout=8000)
        return
    except Exception:
        pass
    try:
        loc.click(force=True, timeout=8000)
        return
    except Exception:
        pass
    loc.evaluate("e => e.click()")


def _dialog(page):
    loc = page.locator('[role="dialog"], dialog[open], .modal.in, .modal.show, [class*="modal" i][class*="open" i], '
                       '[class*="Modal" i][class*="content" i], [class*="drawer" i][class*="open" i]')
    try:
        for i in range(min(loc.count(), 8)):
            if loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    return None


def _untick_similar_jobs(dialog) -> int:
    """Untick 'also apply to similar jobs' boxes - those jobs were never checked against the
    exclusion list or scored, so they must not be applied to."""
    if not _SIMILAR.search(dialog.inner_text()[:3000]):
        return 0
    n = 0
    for box in dialog.locator('input[type="checkbox"]').all():
        try:
            if box.is_checked():
                box.uncheck(force=True, timeout=3000)
                n += 1
        except Exception:
            continue
    return n


def _applied_now(page) -> bool:
    if _SUCCESS.search(_body(page)):
        return True
    return _button(page, _APPLIED_BTN) is not None


def apply_board(page, job, resume_pdf: str | None, bank: AnswerBank, submit: bool, shots: Path,
                site: str, before=None) -> ApplyResult:
    tag = f"{site[:2]}_{job['id']}"
    page.goto(job["url"], wait_until="domcontentloaded", timeout=60_000)
    if before:
        before(page)
    page.wait_for_timeout(4000)
    check_page_health(page)

    body = _body(page)
    if _button(page, _LOGIN_BTN) is not None:
        raise SessionExpired(f"{site} shows 'login to apply'")
    if _button(page, _APPLIED_BTN) is not None:
        return ApplyResult("already_applied", f"{site} shows Applied")
    if _CLOSED.search(body):
        return ApplyResult("closed", "posting closed")
    btn = _button(page, _APPLY_BTN)
    if btn is None:
        if _button(page, _EXTERNAL) is not None or _EXTERNAL.search(body):
            return ApplyResult("external", "applies on the company site")
        if re.search(r"\b(login|sign in)\b", body[:1500], re.I) and not re.search(r"logout|my profile", body, re.I):
            raise SessionExpired(f"{site}: no Apply button and the page offers Login")
        return ApplyResult("error", "Apply button not found", screenshot(page, shots, f"{tag}_nobutton"))
    if not submit:
        return ApplyResult("dry_run", f"Apply button found on {site} (not clicked)", screenshot(page, shots, f"{tag}_final"))

    _click(btn)
    page.wait_for_timeout(4000)
    bank.unanswered = []
    bank.flags = set()
    for step in range(MAX_STEPS):
        check_page_health(page)
        dialog = _dialog(page)
        next_pattern = _NEXT
        if dialog is None:
            if _applied_now(page):
                return ApplyResult("applied", f"{site} apply submitted", screenshot(page, shots, f"{tag}_applied"))
            page.wait_for_timeout(3000)
            if _applied_now(page):
                return ApplyResult("applied", f"{site} apply submitted", screenshot(page, shots, f"{tag}_applied"))
            dialog = _page_form(page)            # screening questions on a full page (Hirist "Submit a Form")
            next_pattern = _PAGE_NEXT            # never "Apply" here - similar-job cards have Apply buttons
            if dialog is None:
                return ApplyResult("needs_review", f"clicked Apply on {site} but saw no confirmation - check it",
                                   screenshot(page, shots, f"{tag}_unknown"))
        if _SUCCESS.search(dialog.inner_text()[:3000]):
            shot = screenshot(page, shots, f"{tag}_applied")
            close = _button(dialog, re.compile(r"^(close|ok|okay|done|got it)$", re.I))
            if close is not None:
                _click(close)
            return ApplyResult("applied", f"{site} apply submitted", shot)
        _untick_similar_jobs(dialog)
        missing = fill_form(dialog, bank, resume_pdf, step=step)
        if "location_mismatch" in bank.flags:
            return ApplyResult("skipped", "asks about a location outside your preferred cities",
                               screenshot(page, shots, f"{tag}_location"))
        if missing:
            return ApplyResult("needs_review", "unanswered required questions",
                               screenshot(page, shots, f"{tag}_needs_review"), missing)
        _untick_similar_jobs(dialog)            # the form may have re-rendered
        nxt = _button(dialog, next_pattern)
        if nxt is None:
            return ApplyResult("needs_review", f"unexpected popup on {site} (no Submit/Next button)",
                               screenshot(page, shots, f"{tag}_popup"))
        _click(nxt)
        page.wait_for_timeout(3500)
    return ApplyResult("needs_review", f"more than {MAX_STEPS} steps on {site}", screenshot(page, shots, f"{tag}_steps"))


def apply_hirist(page, job, resume_pdf, bank, submit, shots, wait=lambda ms: None) -> ApplyResult:
    return apply_board(page, job, resume_pdf, bank, submit, shots, "hirist")


def apply_instahyre(page, job, resume_pdf, bank, submit, shots, wait=lambda ms: None) -> ApplyResult:
    from ..sources.instahyre import wait_for_cloudflare
    return apply_board(page, job, resume_pdf, bank, submit, shots, "instahyre", before=wait_for_cloudflare)
