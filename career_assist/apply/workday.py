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

import os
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
    if accounts.get(site) and _vis(page.locator(A("verifyPassword"))):    # Create Account form, but we have one
        if not _click_aid(page, "signInLink", "utilityButtonSignIn"):
            link = page.get_by_role("button", name=re.compile(r"^sign in$", re.I))
            if _vis(link):
                safe_click(link.first)
                page.wait_for_timeout(2500)
        _wait_any(page, ["signInSubmitButton", "password"], 15_000)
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
    lab = re.sub(r"\s*(select one|required|\*)\s*", " ", lab, flags=re.I).strip()
    current = (btn.inner_text() or "").strip()
    if current and lab.endswith(current):          # aria label = question + the current value
        lab = lab[: -len(current)].strip()
    if lab:
        return lab
    try:        # Application Questions: the question is the formField's <label>, or the text block above it
        lab = btn.evaluate("""b => { const f = b.closest('[data-automation-id^="formField"]');
            const l = f && (f.querySelector('label') || f.querySelector('legend'));
            if (l && l.innerText.trim()) return l.innerText;
            let p = f || b.parentElement;
            for (let i = 0; i < 3 && p; i++, p = p.parentElement) {
                const s = p.previousElementSibling; if (s && s.innerText && s.innerText.trim()) return s.innerText; }
            return ''; }""")
    except Exception:
        lab = ""
    return re.sub(r"\s*(select one|required)\s*", " ", lab or "", flags=re.I).strip()


def _fill_dropdowns(page, bank: AnswerBank) -> list[str]:
    """Workday single-select dropdowns (<button aria-haspopup="listbox">).

    Every dropdown is answered from the bank - including ones already showing a value, because a
    saved draft may hold an old answer. If a pre-filled one can't be confirmed, it goes to review.
    """
    missing, done = [], set()
    for _ in range(40):
        btns = [b for b in page.locator('[data-automation-id^="formField"] button[aria-haspopup="listbox"]').all()
                if b.is_visible()]                          # form fields only (not the site's header menus)
        pending = [(i, b) for i, b in enumerate(btns) if i not in done]
        if not pending:
            break
        i, btn = pending[0]
        done.add(i)
        current = (btn.inner_text() or "").strip()
        label = _label_of_button(btn)
        if current and label.endswith(current):        # aria label = question + current value
            label = label[: -len(current)].strip()
        if not label:
            missing.append(f"(unreadable question, currently '{current}')")
            continue
        if not re.fullmatch(r"select one", current, re.I):   # already set: keep it only if it's our answer
            want = bank._custom(Question(label=label, kind="select")) or bank._rules(Question(label=label, kind="select"))
            if want and pick_option(want if isinstance(want, list) else [want], [current]):
                continue
        in_languages = btn.evaluate("b => !!b.closest('[aria-labelledby^=Languages]')")
        page.keyboard.press("Escape")               # close any pick-list still open (phone country code)
        page.wait_for_timeout(300)
        safe_click(btn)
        page.wait_for_timeout(1000)
        own = btn.get_attribute("aria-controls")
        listbox = page.locator(f'[id="{own}"]') if own and page.locator(f'[id="{own}"]').count()             else page.locator('[role="listbox"]:visible').last
        opts = [o for o in (listbox if listbox.count() else page).get_by_role("option").all() if o.is_visible()]
        texts = [o.inner_text().strip() for o in opts]
        if in_languages and re.fullmatch(r"language", label, re.I):
            ans = pick_option(["English"], texts)
        elif in_languages:               # Overall / Reading / Writing / Speaking proficiency in English
            ans = pick_option(["4 - Fluent", "Fluent", "Native", "Advanced", "Proficient", "Expert"], texts)
        else:
            ans = bank.answer(Question(label=label, kind="select", options=texts, required=True))
        if ans is None and len(texts) >= 10:
            # long lists (countries) are virtualised: type the wanted value so Workday scrolls to it
            raw = bank._custom(Question(label=label, kind="select")) or bank._rules(Question(label=label, kind="text"))
            first = (raw[0] if isinstance(raw, list) else raw) if raw else None
            if first:
                page.keyboard.type(str(first)[:12], delay=80)
                page.wait_for_timeout(1200)
                opts = [o for o in page.get_by_role("option").all() if o.is_visible()]
                texts = [o.inner_text().strip() for o in opts]
                ans = pick_option(raw if isinstance(raw, list) else [raw], texts)
        if os.environ.get("WD_DEBUG"):
            print("[workday] dropdown", ascii(label if "personal data" in label else label[:70]), "now", ascii(current), "->", ascii(ans), "" if ans else ascii(texts[:40]))
        if ans is None or ans not in texts:
            page.keyboard.press("Escape")
            required = btn.evaluate("""b => { const f = b.closest('[data-automation-id^="formField"]');
                return !!(f && (f.querySelector('abbr') || f.querySelector('[aria-required="true"]'))); }""")
            if required or not re.fullmatch(r"select one", current, re.I):    # optional & empty: leave it
                missing.append(label if re.fullmatch(r"select one", current, re.I) else f"{label} (pre-filled '{current}')")
            continue
        if ans == current:
            page.keyboard.press("Escape")
            continue
        safe_click(opts[texts.index(ans)])
        page.wait_for_timeout(800)
    return missing


def _remove_selected(page, item) -> bool:
    """Remove a chosen entry from a Workday pick-list (its small x)."""
    for sel in (A("DELETE_charm"), '[aria-label*="emove" i]', '[aria-label*="elete" i]', '[role="button"]', 'svg'):
        x = item.locator(sel)
        if x.count():
            try:
                safe_click(x.first)
                page.wait_for_timeout(1000)
                if not item.is_visible():
                    return True
            except Exception:
                continue
    return False


def _fill_multiselects(page, bank: AnswerBank) -> list[str]:
    """Searchable prompts such as 'How Did You Hear About Us?'."""
    missing = []
    for box in page.locator(A("multiselectInputContainer")).all():
        try:
            if not box.is_visible():
                continue
            label = box.evaluate("""e => { const f = e.closest('[data-automation-id^="formField"]');
                const l = f && f.querySelector('label'); return l ? l.innerText : ''; }""")
            selected = box.locator(A("selectedItem"))
            if selected.count():
                # a saved draft: keep the pick only if it is one of our answers (or Workday's "Other");
                # otherwise remove it - an earlier attempt once saved "Arabic" as Field of Study
                cur = selected.first.inner_text().strip()
                want = bank._custom(Question(label=label, kind="text")) or bank._rules(Question(label=label, kind="text"))
                if not want or pick_option((want if isinstance(want, list) else [want]) + ["Other"], [cur]):
                    continue
                if not _remove_selected(page, selected.first):
                    missing.append(f"{label} (saved '{cur}', could not change it)")
                    continue
            if "*" not in (label or ""):
                continue                    # optional pick-lists: leave empty, never guess
            ans = bank.answer(Question(label=label or "How did you hear about us", kind="text", required=True))
            if not ans:
                missing.append(label)
                continue
            raw = bank._custom(Question(label=label, kind="text")) or bank._rules(Question(label=label, kind="text"))
            answers = list(raw) if isinstance(raw, list) else [ans] if isinstance(ans, str) else list(ans)
            heard = bool(re.search(r"hear about|source|referr", label, re.I))
            inp = box.locator("input").first
            if heard:
                queries = [answers[0].split()[0]]
                prefs = answers + ["LinkedIn", "Job Board", "Company Website", "Other"]
            else:
                # school / field of study: search your own value (full, then shorter), then Workday's own
                # "Other" entry - never a different school or subject
                # ("Other" sits at the top of every list, so it is only tried after all real searches fail)
                queries = list(dict.fromkeys([" ".join(a.split()[:2]) for a in answers] + [answers[0].split()[0]]))[:6]
                prefs = answers
            choice, opts, texts = None, [], []
            stages = [(q, prefs) for q in queries] + [("Other", ["Other"])]
            uni = ((bank.profile.get("education") or [{}])[0].get("university") or "").strip()
            if uni and not heard and re.search(r"school|university|college|institut", label, re.I):
                stages.append((" ".join(uni.split()[:2]), [uni]))   # no college, no "Other": the awarding university
            for q, accept in stages:
                page.keyboard.press("Escape")
                inp.evaluate("e => { e.scrollIntoView({block: 'center'}); e.focus(); }")
                inp.fill(q)
                page.keyboard.press("Enter")
                page.wait_for_timeout(2000)
                opts = [o for o in page.locator(A("promptOption")).all() if o.is_visible()]
                texts = [o.inner_text().strip() for o in opts]
                if choice := pick_option(accept, texts):
                    break
                if heard:
                    break
            if os.environ.get("WD_DEBUG"):
                print("[workday] prompt", ascii(label[:60]), "->", ascii(choice), "" if choice else ascii(texts[:15]))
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


def _panel(page, section: str, i: int):
    return page.locator(f'[role="group"][aria-labelledby="{section}-{i}-panel"]')


def _ensure_panel(page, section: str, i: int):
    """Panel i of a repeatable section ('Work-Experience', 'Education', 'Languages'), adding it if needed."""
    panel = _panel(page, section, i)
    if not _vis(panel):
        add = page.locator(f'[role="group"][aria-labelledby="{section}-section"] {A("add-button")}')
        if not _vis(add):
            return None
        safe_click(add.first)
        page.wait_for_timeout(1500)
        panel = _panel(page, section, i)
    return panel if _vis(panel) else None


def _set_text(panel, field: str, value: str) -> None:
    box = panel.locator(f'{A("formField-" + field)} input, {A("formField-" + field)} textarea')
    if value and _vis(box) and not box.first.input_value():
        box.first.fill(value)


def _set_date(panel, field: str, ym: str) -> None:
    """ym: '2025-05', '2025' or 'present'. Workday date widgets take typed digits."""
    m = re.match(r"(\d{4})(?:-(\d{1,2}))?", str(ym or ""))
    if not m:
        return
    sec = panel.locator(A("formField-" + field))
    month, year = sec.locator(A("dateSectionMonth-input")), sec.locator(A("dateSectionYear-input"))
    def type_into(loc, text):        # inputs sit under a 'display' overlay: focus them directly, then type
        loc.first.evaluate("e => { e.scrollIntoView({block: 'center'}); e.focus(); }")
        loc.page.keyboard.type(text, delay=80)
        loc.page.wait_for_timeout(300)

    if m.group(2) and month.count():
        type_into(month, f"{int(m.group(2)):02d}")
    if year.count():
        type_into(year, m.group(1))


_EXPERIENCE_GROUPS = ('[role="group"][aria-labelledby^="Work-Experience"], '
                      '[role="group"][aria-labelledby^="Education"]')


def _fill_my_experience(page, profile: dict) -> None:
    """Work history, education and language exactly as in your profile (never invented)."""
    if not _vis(page.locator('[role="group"][aria-labelledby^="Work-Experience"], '
                             '[role="group"][aria-labelledby^="Education"]')):
        return
    for i, e in enumerate((profile.get("experience") or [])[:4], start=1):
        panel = _ensure_panel(page, "Work-Experience", i)
        if panel is None:
            break
        _set_text(panel, "jobTitle", e.get("title", ""))
        _set_text(panel, "companyName", e.get("company", ""))
        _set_text(panel, "location", e.get("location", ""))
        current = str(e.get("end", "")).lower() in ("present", "current", "now", "")
        box = panel.locator(f'{A("formField-currentlyWorkHere")} input[type="checkbox"]')
        if current and _vis(box) and not box.first.is_checked():
            safe_click(box.first)
            page.wait_for_timeout(600)
        _set_date(panel, "startDate", e.get("start"))
        if not current:
            _set_date(panel, "endDate", e.get("end"))
        bullets = e.get("bullets") or []
        _set_text(panel, "roleDescription", "\n".join(f"- {b}" for b in bullets)[:2000])
    for i, ed in enumerate((profile.get("education") or [])[:2], start=1):
        panel = _ensure_panel(page, "Education", i)
        if panel is None:
            break
        _set_text(panel, "schoolName", ed.get("institution", ""))
        _set_date(panel, "firstYearAttended", ed.get("start"))
        _set_date(panel, "lastYearAttended", ed.get("end"))
    panel = _panel(page, "Languages", 1)
    if _vis(panel):
        box = panel.locator(f'{A("formField-native")} input[type="checkbox"]')
        if _vis(box) and not box.first.is_checked():
            safe_click(box.first)                       # English: the language of your degree and work
            page.wait_for_timeout(600)


_START_DATE = re.compile(r"earliest (date|start)|start date|date (you )?(can|could) (start|join)|available (to start|start date)|"
                         r"availability date|joining date", re.I)


def _fill_question_dates(page) -> list[str]:
    """Workday month/day/year boxes outside work history. Only start/availability dates are answered
    (today: you can join immediately); any other required date is reported, never guessed."""
    from datetime import date
    missing = []
    for f in page.locator('[data-automation-id^="formField"]').all():
        try:
            if not f.is_visible() or not f.locator(A("dateSectionMonth-input")).count():
                continue
            if f.evaluate(f"e => !!e.closest({_EXPERIENCE_GROUPS!r})"):
                continue
            cap = f.locator("legend, label").first           # questionnaires put the question in a <legend>
            label = cap.inner_text().strip() if cap.count() else (f.inner_text().strip().splitlines() or [""])[0]
            if not _START_DATE.search(label):
                if "*" in label:
                    missing.append(label)
                continue
            today = date.today()
            for sec, text in (("dateSectionMonth-input", f"{today.month:02d}"), ("dateSectionDay-input", f"{today.day:02d}"),
                              ("dateSectionYear-input", str(today.year))):
                loc = f.locator(A(sec))
                if loc.count():
                    loc.first.evaluate("e => { e.scrollIntoView({block: 'center'}); e.focus(); }")
                    page.keyboard.press("Control+A")
                    page.keyboard.type(text, delay=80)
                    page.wait_for_timeout(300)
        except Exception as e:
            missing.append(f"date ({str(e).splitlines()[0][:60]})")
    return missing


def _one_resume(page, resume_pdf: str | None) -> None:
    """Exactly one resume attached: upload if none, delete duplicates left by earlier attempts."""
    upload = page.locator(A("file-upload-input-ref"))
    if not upload.count():
        return
    deletes = [d for d in page.locator(A("delete-file")).all() if d.is_visible()]
    for d in deletes[:-1]:                          # keep the newest one
        try:
            safe_click(d)
            page.wait_for_timeout(1200)
        except Exception:
            break
    if not deletes and resume_pdf:
        upload.first.set_input_files(resume_pdf)
        page.wait_for_timeout(5000)


def _errors(page) -> list[str]:
    out = []
    for e in page.locator(f'{A("errorMessage")}, {A("inputAlert")}, [role="alert"]').all():
        try:
            t = e.inner_text().strip() if e.is_visible() else ""
            if t and not re.search(r"successfully|saved|uploaded", t, re.I):   # alerts also carry success notes
                out.append(t[:150])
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
        _fill_my_experience(page, bank.profile)
        _one_resume(page, resume_pdf)
        missing = fill_form(page.locator("body"), bank, None, step=step, refill=True,   # drafts re-checked
                            skip_within=_EXPERIENCE_GROUPS + ', [data-automation-id^="dateSection"]')
        missing += _fill_question_dates(page)            # month/day/year boxes: start date = today
        missing += _fill_multiselects(page, bank)
        dd = _fill_dropdowns(page, bank)
        if dd:                                           # a pick sometimes doesn't stick on the first pass
            page.wait_for_timeout(1500)
            dd = _fill_dropdowns(page, bank)
        missing += dd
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
        if is_submit:                    # keep a record of exactly what is being sent
            shots.mkdir(parents=True, exist_ok=True)
            try:
                (shots / f"{tag}_review.txt").write_text(page.locator("body").inner_text(timeout=10_000),
                                                          encoding="utf-8")
            except Exception:
                pass
            review_shot = screenshot(page, shots, f"{tag}_review", full_page=True)
        if is_submit and not submit:
            return ApplyResult("dry_run", f"{site} form complete (not submitted)", review_shot)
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
