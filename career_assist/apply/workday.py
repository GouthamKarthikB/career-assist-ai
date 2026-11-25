"""Workday (<tenant>.wdN.myworkdayjobs.com) applications, with an account created on your behalf.

Every Workday site shares the same widgets, addressed by data-automation-id:
  Apply -> "Autofill with Resume" / "Use My Last Application" -> Sign In / Create Account
  -> steps (My Information, My Experience, Application Questions, Voluntary Disclosures, ...)
  -> Review -> Submit.
Workday dropdowns are buttons that open a listbox, and "How did you hear about us" is a searchable
multi-select; both are handled here. Text fields, radios and checkboxes use the generic filler.
Anything unanswerable or unexpected -> needs_review (never guessed).
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from .. import accounts
from ..answers import AnswerBank, Question, pick_option
from . import ApplyResult, check_page_health, safe_click, screenshot
from .form import fill_form

A = lambda aid: f'[data-automation-id="{aid}"]'          # noqa: E731
_VERIFY = re.compile(r"verify (your )?(email|account)|verification (email|link)|check your email|activate your account",
                     re.I)
_EXISTS = re.compile(r"already (exists|in use|registered)|account with this email", re.I)
_BAD_LOGIN = re.compile(r"(wrong|invalid|incorrect) (email|password|credentials)|sign in failed|account (is )?locked",
                        re.I)
_DONE = re.compile(r"application (was |has been )?submitted|thank you for (applying|your application)|congratulations",
                   re.I)
MAX_STEPS = 10


def _vis(loc) -> bool:
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


def _body(page) -> str:
    try:
        return page.locator("body").inner_text(timeout=5000)[:6000]
    except Exception:
        return ""


def _wait_any(page, aids: list[str], timeout_ms: int = 25_000) -> str | None:
    """Workday renders each step after the page loads; wait until one of these widgets shows."""
    sel = ", ".join(A(a) for a in aids)
    try:
        page.locator(sel).first.wait_for(state="visible", timeout=timeout_ms)
    except Exception:
        return None
    page.wait_for_timeout(1000)
    for a in aids:
        if _vis(page.locator(A(a))):
            return a
    return None


def _dismiss_cookies(page) -> None:
    for name in (r"^decline$", r"^reject( all)?$", r"^accept( all)?( cookies)?$"):
        btn = page.get_by_role("button", name=re.compile(name, re.I))
        if _vis(btn):
            safe_click(btn.first)
            page.wait_for_timeout(800)
            return


def _click_aid(page, *aids) -> bool:
    for aid in aids:
        loc = page.locator(A(aid))
        if _vis(loc):
            safe_click(loc.first)
            page.wait_for_timeout(2500)
            return True
    return False


def _fill_aid(page, aid: str, value: str) -> bool:
    loc = page.locator(A(aid))
    if not _vis(loc):
        return False
    loc.first.fill(value)
    return True


def _submit_auth(page, aid: str) -> None:
    """Workday covers its auth buttons with a transparent 'click_filter' div - click that."""
    btn = page.locator(A(aid))
    overlay = btn.locator("xpath=..").locator(A("click_filter"))
    safe_click(overlay.first if _vis(overlay) else btn.first)
    page.wait_for_timeout(5000)


def _sign_in_or_create(page, site: str, email: str) -> str | None:
    """Returns None when signed in, else a needs_review reason."""
    pw = accounts.password()
    known = accounts.get(site)
    if not (_vis(page.locator(A("signInContent"))) or _vis(page.locator(A("createAccountLink")))
            or _vis(page.locator(A("email")))):
        return None                                              # already signed in (session cookie)
    if not known or known.get("status") == "needs_email_verification":
        if _vis(page.locator(A("createAccountLink"))) and not known:
            _click_aid(page, "createAccountLink")
        if _vis(page.locator(A("verifyPassword"))):              # on the Create Account form
            _fill_aid(page, "email", email)
            _fill_aid(page, "password", pw)
            _fill_aid(page, "verifyPassword", pw)
            box = page.locator(A("createAccountCheckbox"))
            if _vis(box) and not box.first.is_checked():
                safe_click(box.first)
            _submit_auth(page, "createAccountSubmitButton")
            text = _body(page)
            if _EXISTS.search(text):
                accounts.record(site, email, "exists")
                _click_aid(page, "signInLink")
            elif _VERIFY.search(text):
                accounts.record(site, email, "needs_email_verification")
                return f"account created on {site} - click the verification link Workday emailed you, then it applies"
            else:
                accounts.record(site, email, "created")
    if _vis(page.locator(A("email"))) and _vis(page.locator(A("password"))) and not _vis(page.locator(A("verifyPassword"))):
        _fill_aid(page, "email", email)
        _fill_aid(page, "password", pw)
        _submit_auth(page, "signInSubmitButton")
        text = _body(page)
        if _VERIFY.search(text):
            accounts.record(site, email, "needs_email_verification")
            return f"{site}: verify your email (link from Workday), then it applies"
        if _BAD_LOGIN.search(text):
            return f"{site}: sign-in failed - an older account with your email may use another password"
    if _vis(page.locator(A("signInSubmitButton"))) or _vis(page.locator(A("createAccountSubmitButton"))):
        return f"{site}: could not get past sign-in"
    if accounts.get(site) and accounts.get(site).get("status") != "verified":
        accounts.record(site, email, "verified")
    return None


def _label_of_button(btn) -> str:
    try:
        lab = btn.evaluate("""b => { const id = b.getAttribute('aria-labelledby');
            const t = id ? id.split(/\\s+/).map(i => document.getElementById(i)).filter(Boolean)
                              .map(n => n.innerText).join(' ') : '';
            return t || b.getAttribute('aria-label') || '';}""")
    except Exception:
        lab = ""
    return re.sub(r"\s*(select one|required|\*)\s*", " ", lab, flags=re.I).strip()


def _fill_dropdowns(page, bank: AnswerBank) -> list[str]:
    """Workday single-select dropdowns: <button aria-haspopup="listbox"> showing 'Select One'."""
    missing = []
    for _ in range(25):
        todo = [b for b in page.locator('button[aria-haspopup="listbox"]').all()
                if b.is_visible() and re.fullmatch(r"\s*select one\s*", b.inner_text() or "", re.I)]
        todo = [b for b in todo if _label_of_button(b) not in missing]
        if not todo:
            break
        btn = todo[0]
        label = _label_of_button(btn)
        safe_click(btn)
        page.wait_for_timeout(800)
        opts = [o for o in page.get_by_role("option").all() if o.is_visible()]
        texts = [o.inner_text().strip() for o in opts]
        ans = bank.answer(Question(label=label, kind="select", options=texts, required=True))
        if ans is None or ans not in texts:
            page.keyboard.press("Escape")
            missing.append(label)
            continue
        safe_click(opts[texts.index(ans)])
        page.wait_for_timeout(800)
    return missing


def _fill_multiselects(page, bank: AnswerBank) -> list[str]:
    """Searchable prompts such as 'How Did You Hear About Us?'."""
    missing = []
    for box in page.locator(A("multiselectInputContainer")).all():
        try:
            if not box.is_visible() or box.locator(A("selectedItem")).count():
                continue
            label = box.evaluate("""e => { const f = e.closest('[data-automation-id^="formField"]');
                const l = f && f.querySelector('label'); return l ? l.innerText : ''; }""")
            ans = bank.answer(Question(label=label or "How did you hear about us", kind="text", required=True))
            if not ans:
                missing.append(label)
                continue
            inp = box.locator("input").first
            inp.click()
            inp.fill(ans.split()[0])
            page.keyboard.press("Enter")
            page.wait_for_timeout(1500)
            opts = [o for o in page.locator(A("promptOption")).all() if o.is_visible()]
            texts = [o.inner_text().strip() for o in opts]
            choice = pick_option([ans, "LinkedIn", "Job Board", "Company Website", "Other"], texts)
            if choice is None:
                page.keyboard.press("Escape")
                missing.append(label)
                continue
            safe_click(opts[texts.index(choice)])
            page.wait_for_timeout(800)
            page.keyboard.press("Escape")
        except Exception as e:
            missing.append(f"multiselect ({str(e).splitlines()[0][:60]})")
    return missing


def _errors(page) -> list[str]:
    out = []
    for e in page.locator(f'{A("errorMessage")}, {A("inputAlert")}, [role="alert"]').all():
        try:
            if e.is_visible() and e.inner_text().strip():
                out.append(e.inner_text().strip()[:150])
        except Exception:
            continue
    return out


def apply_workday(page, job, resume_pdf: str | None, bank: AnswerBank, submit: bool, shots: Path,
                  wait=lambda ms: None) -> ApplyResult:
    url = job["apply_url"] or job["url"]
    site = urlparse(url).netloc
    tag = f"wd_{job['id']}"
    email = (bank.profile.get("contact") or {}).get("email") or ""
    if not email:
        return ApplyResult("needs_review", "no email in your profile for the Workday account")
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(5000)
    check_page_health(page)
    if re.search(r"no longer (accepting|available)|job (posting )?(is )?(closed|filled)|page (you're|you are) looking for",
                 _body(page), re.I) and not _vis(page.locator(A("adventureButton"))):
        return ApplyResult("closed", "Workday posting closed")
    if not _click_aid(page, "adventureButton"):
        btn = page.get_by_role("button", name=re.compile(r"^apply$", re.I))
        if not _vis(btn):
            return ApplyResult("needs_review", f"no Apply button on {site}", screenshot(page, shots, f"{tag}_noapply"))
        safe_click(btn.first)
        page.wait_for_timeout(2500)
    if re.search(r"already applied", _body(page), re.I):
        return ApplyResult("already_applied", f"{site} says already applied")
    used_last = _click_aid(page, "useMyLastApplication")
    if not used_last:
        _click_aid(page, "autofillWithResume", "applyManually")
    _dismiss_cookies(page)
    _wait_any(page, ["signInContent", "createAccountLink", "email", "signInSubmitButton",
                     "pageFooterNextButton", "bottom-navigation-next-button", "file-upload-input-ref"])

    reason = _sign_in_or_create(page, site, email)
    if reason:
        return ApplyResult("needs_review", reason, screenshot(page, shots, f"{tag}_auth"))

    upload = page.locator(A("file-upload-input-ref"))
    if resume_pdf and upload.count():
        upload.first.set_input_files(resume_pdf)
        page.wait_for_timeout(6000)                       # Workday parses the resume into the form
        _click_aid(page, "pageFooterNextButton", "bottom-navigation-next-button")

    bank.unanswered, bank.flags = [], set()
    for step in range(MAX_STEPS):
        check_page_health(page)
        _wait_any(page, ["pageFooterNextButton", "bottom-navigation-next-button"], 20_000)
        text = _body(page)
        if _DONE.search(text):
            return ApplyResult("applied", f"submitted on {site}", screenshot(page, shots, f"{tag}_applied"))
        missing = fill_form(page.locator("body"), bank, resume_pdf, step=step)
        missing += _fill_multiselects(page, bank)
        missing += _fill_dropdowns(page, bank)
        if "location_mismatch" in bank.flags:
            return ApplyResult("skipped", "asks about a location outside your preferred cities",
                               screenshot(page, shots, f"{tag}_location"))
        if missing:
            return ApplyResult("needs_review", f"unanswered questions on {site}",
                               screenshot(page, shots, f"{tag}_needs_review", full_page=True), missing)
        nxt = page.locator(f'{A("pageFooterNextButton")}, {A("bottom-navigation-next-button")}')
        if not _vis(nxt):
            return ApplyResult("needs_review", f"no Next/Submit button on {site}", screenshot(page, shots, f"{tag}_stuck"))
        is_submit = re.search(r"^\s*submit\s*$", nxt.first.inner_text() or "", re.I)
        if is_submit and not submit:
            return ApplyResult("dry_run", f"{site} form complete (not submitted)", screenshot(page, shots, f"{tag}_final"))
        safe_click(nxt.first)
        page.wait_for_timeout(5000)
        if is_submit:
            if _DONE.search(_body(page)):
                return ApplyResult("applied", f"submitted on {site}", screenshot(page, shots, f"{tag}_applied"))
            return ApplyResult("needs_review", f"clicked Submit on {site} but saw no confirmation (not retried)",
                               screenshot(page, shots, f"{tag}_after_submit"))
        if errs := _errors(page):
            return ApplyResult("needs_review", f"{site} rejected the step", screenshot(page, shots, f"{tag}_errors",
                                                                                     full_page=True), errs)
    return ApplyResult("needs_review", f"more than {MAX_STEPS} steps on {site}", screenshot(page, shots, f"{tag}_steps"))
