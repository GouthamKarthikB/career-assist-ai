"""Naukri apply through the logged-in persistent profile.

Naukri applies with the resume stored on your Naukri profile. Some jobs then ask screening questions
in a chat-style drawer; those are answered from the answer bank, or the job is left for review.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..answers import AnswerBank, Question
from . import ApplyResult, check_page_health, safe_click, screenshot

_SUCCESS = re.compile(r"successfully applied|you have applied|applied successfully|applied to\b|application (has been )?sent", re.I)
MAX_QUESTIONS = 12


def _visible(loc) -> bool:
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


def apply_naukri(page, job, resume_pdf: str | None, bank: AnswerBank, submit: bool,
                 shots: Path, wait=lambda ms: None) -> ApplyResult:
    page.goto(job["url"], wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    check_page_health(page)

    if _visible(page.get_by_role("button", name=re.compile(r"login to apply|register to apply", re.I))):
        from . import SessionExpired
        raise SessionExpired("Naukri shows 'Login to apply'")
    if _visible(page.locator("#already-applied")) or \
       _visible(page.get_by_role("button", name=re.compile(r"^applied$", re.I))):
        return ApplyResult("already_applied", "Naukri shows Applied")
    if _visible(page.get_by_role("button", name=re.compile(r"company site", re.I))) or _visible(page.locator("#company-site-button")):
        return ApplyResult("external", "applies on the company site")
    if re.search(r"no longer (accepting|available)|job (has )?expired", page.locator("body").inner_text()[:4000], re.I):
        return ApplyResult("closed", "posting expired")

    btn = page.locator("#apply-button")
    if not _visible(btn):
        btn = page.get_by_role("button", name=re.compile(r"^apply$", re.I))
    if not _visible(btn):
        return ApplyResult("error", "Apply button not found", screenshot(page, shots, f"nk_{job['id']}_nobutton"))
    if not submit:
        return ApplyResult("dry_run", "Apply button found (Naukri applies in one click - not clicked)",
                           screenshot(page, shots, f"nk_{job['id']}_final"))
    safe_click(btn.first)
    page.wait_for_timeout(4000)

    bank.unanswered = []
    bank.flags = set()
    for i in range(MAX_QUESTIONS):
        check_page_health(page)
        if _SUCCESS.search(page.locator("body").inner_text()[:6000]):
            return ApplyResult("applied", "Naukri apply submitted", screenshot(page, shots, f"nk_{job['id']}_applied"))
        drawer = page.locator('[class*="chatbot_Drawer"], [class*="chatbot-drawer"], [class*="chatbot_MessageContainer"]').first
        if not _visible(drawer):
            page.wait_for_timeout(2000)
            if _SUCCESS.search(page.locator("body").inner_text()[:6000]):
                return ApplyResult("applied", "Naukri apply submitted")
            return ApplyResult("error", "no confirmation after Apply", screenshot(page, shots, f"nk_{job['id']}_unknown"))
        res = _answer_chat_question(page, drawer, bank)
        if "location_mismatch" in bank.flags:
            return ApplyResult("skipped", "asks about a location outside your preferred cities (answered honestly)",
                               screenshot(page, shots, f"nk_{job['id']}_location"))
        if res is not None:
            return ApplyResult("needs_review", res, screenshot(page, shots, f"nk_{job['id']}_needs_review"),
                               bank.unanswered or [res])
        page.wait_for_timeout(2500)
    return ApplyResult("needs_review", f"more than {MAX_QUESTIONS} screening questions")


def _answer_chat_question(page, drawer, bank: AnswerBank) -> str | None:
    """Answer the latest chatbot question. Returns an error string if it couldn't be answered."""
    msgs = drawer.locator('[class*="botMsg"], [class*="bot-msg"], li[class*="bot"]')
    question = msgs.last.inner_text().strip() if msgs.count() else ""
    if not question:
        return "could not read the screening question"
    chips = drawer.locator('[class*="chatbot_Chip"], [class*="chip"], label:has(input[type=radio]), label:has(input[type=checkbox])')
    options = [c.inner_text().strip() for c in chips.all() if c.is_visible() and c.inner_text().strip()]
    q = Question(label=question, kind="radio" if options else "text", options=options, required=True)
    ans = bank.answer(q)
    if ans is None:
        return f"unanswerable: {question[:120]}"
    if options:
        chips.filter(has_text=ans).first.click()
    else:
        box = drawer.locator('[contenteditable="true"], textarea, input[type=text]').last
        if not _visible(box):
            return "no input box for the screening question"
        box.click()
        box.fill(ans) if box.evaluate("e => e.tagName !== 'DIV'") else page.keyboard.type(ans)
    send = drawer.locator('[class*="sendMsg"], [class*="send-btn"]').first
    if _visible(send):
        send.click()
    else:
        try:
            drawer.get_by_role("button", name=re.compile(r"^(save|send|submit|next)", re.I)).first.click(timeout=3000)
        except Exception:
            page.keyboard.press("Enter")
    return None
