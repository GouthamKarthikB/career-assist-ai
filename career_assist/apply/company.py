"""Applications on company career sites (Greenhouse, Lever, Ashby, BambooHR, SmartRecruiters, others).

Flow: resolve the real application URL (for LinkedIn listings, by clicking "Apply" in the logged-in
session), open it, reveal the form, fill it with the answer bank + tailored resume, then submit.

Never guesses: sites that need an account/password, show a captcha, ask for an emailed code, or have no
application form at all (a plain careers page) go to needs_review for you to finish by hand.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..answers import AnswerBank
from . import ApplyResult, safe_click, screenshot
from .form import fill_form

ATS = {
    "greenhouse": r"greenhouse\.io",
    "lever": r"jobs\.lever\.co",
    "ashby": r"ashbyhq\.com",
    "bamboohr": r"bamboohr\.com",
    "smartrecruiters": r"smartrecruiters\.com",
    "workable": r"apply\.workable\.com|workable\.com",
    "workday": r"myworkdayjobs\.com|workday\.com",
    "icims": r"icims\.com",
    "successfactors": r"successfactors|sapsf",
    "taleo": r"taleo\.net",
    "amazon": r"amazon\.jobs|account\.amazon\.jobs",
    "microsoft": r"careers\.microsoft\.com",
    "eightfold": r"eightfold\.ai",
    "oracle": r"oraclecloud\.com|enterpriseplatform\.dell\.com",
    "google": r"google\.com/about/careers",
    "goldman": r"higher\.gs\.com",
    "ibm": r"careers\.ibm\.com|ibm\.com/careers",
    "apple": r"jobs\.apple\.com",
}
NEEDS_ACCOUNT = {"workday", "icims", "successfactors", "taleo", "amazon", "microsoft", "eightfold", "oracle",
                 "google", "goldman", "ibm", "apple"}

_OPEN_FORM = re.compile(r"^(apply( now| for this (job|position|role))?|i'?m interested|submit (your )?application|"
                        r"start (your )?application|apply online)\b", re.I)
_SUBMIT = re.compile(r"^(submit( (your )?application)?|send( application)?|apply( now)?|finish|complete application)\b", re.I)
_DONE = re.compile(r"thank(s| you) for (applying|your (application|interest))|application (has been |was )?"
                   r"(received|submitted|sent)|we('ve| have) received your application|successfully (applied|submitted)",
                   re.I)
_UNTICK = re.compile(r"newsletter|marketing|subscribe|job alert|talent (community|pool)|future (roles|opportunities)|"
                     r"sms|whatsapp", re.I)
_OTP = re.compile(r"verification code|one[- ]time (password|code)|\botp\b|verify your email", re.I)


def detect_ats(url: str) -> str:
    for name, rx in ATS.items():
        if re.search(rx, url or "", re.I):
            return name
    return "generic"


def _visible(loc) -> bool:
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


def resolve_linkedin_apply_url(page, job) -> str:
    """Click the (non-Easy) Apply button on the logged-in LinkedIn job page and capture where it leads."""
    page.goto(f"https://www.linkedin.com/jobs/view/{job['external_id']}/", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    btn = page.get_by_role("button", name=re.compile(r"^apply\b(?!.*easy)", re.I))
    if not _visible(btn):
        btn = page.get_by_role("link", name=re.compile(r"^apply\b", re.I))
    if not _visible(btn):
        return ""
    try:
        with page.context.expect_page(timeout=15_000) as info:
            btn.first.click()
            page.wait_for_timeout(1500)
            cont = page.get_by_role("button", name=re.compile(r"^continue\b", re.I))   # "share profile?" step
            if _visible(cont):
                cont.first.click()
        new = info.value
        new.wait_for_load_state("domcontentloaded", timeout=30_000)
        new.wait_for_timeout(2500)
        url = new.url
        new.close()
        return url
    except Exception:
        return ""


_CLOSED = re.compile(r"(position|job|role|posting|opening|vacancy) (is )?no longer (available|open|active|accepting)|"
                     r"no longer accepting applications|(job|position|posting) (has )?(expired|been filled|closed)|"
                     r"this (job|position|role) (has been|is) (filled|closed|removed)", re.I)

# Sales / contact / newsletter forms that company "apply" links sometimes land on - never fill these.
_NOT_APPLICATION = re.compile(r"enquir|inquir|contact (us|sales|our team)|get in touch|how can we help|"
                              r"subscribe|newsletter|request (a )?(demo|quote|call)|talk to (sales|an expert|us)|"
                              r"book a (demo|call|meeting|conversation)|tell us how we can help|request (early )?access|"
                              r"what are you building|work email|join (the )?waitlist|start (your )?free trial", re.I)


def _is_non_application(form) -> bool:
    try:
        buttons = " ".join(form.locator('button, input[type=submit]').all_inner_texts()) + " " +                   " ".join(v or "" for v in form.locator("input[type=submit]").evaluate_all("els => els.map(e => e.value)"))
        text = form.inner_text(timeout=3000)[:1500]
    except Exception:
        return False
    return bool(_NOT_APPLICATION.search(buttons) or _NOT_APPLICATION.search(text))


def _form_container(page):
    """The element holding the application form: a <form> with inputs, else the page body."""
    forms = page.locator("form").filter(has=page.locator("input:not([type=hidden]), textarea, select"))
    best, best_n = None, 0
    for i in range(min(forms.count(), 8)):
        f = forms.nth(i)
        try:
            if not f.is_visible() or _is_non_application(f):
                continue
            n = f.locator("input:not([type=hidden]), textarea, select").count()
        except Exception:
            continue
        if n > best_n:
            best, best_n = f, n
    return best if best is not None and best_n >= 3 else None


class AmbiguousOpening(RuntimeError):
    """A careers list with several Apply buttons and none clearly belonging to this job."""


def _title_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _pick_opener(page, title: str):
    """The Apply button for THIS job. On a careers list with several Apply buttons, only the one
    whose card contains the job title - never just the first (it applied to the wrong role)."""
    openers = []
    for role in ("button", "link"):
        loc = page.get_by_role(role, name=_OPEN_FORM)
        for i in range(min(loc.count(), 30)):
            try:
                if loc.nth(i).is_visible():
                    openers.append(loc.nth(i))
            except Exception:
                continue
    if not openers:
        return None
    if len(openers) == 1:
        return openers[0]
    full = _title_key(title)
    core = _title_key(re.split(r"\s[-|(–]\s?|\(", title or "")[0])
    matches = []
    for o in openers:
        try:
            card = o.evaluate("""e => { let p = e;
                for (let i = 0; i < 8 && p.parentElement; i++) { p = p.parentElement;
                    const t = p.innerText || ''; if (t.length > 40) return t.length < 1500 ? t : ''; }
                return ''; }""")
        except Exception:
            continue
        k = _title_key(card)
        if (full and full in k) or (len(core) >= 6 and core in k):
            matches.append(o)
    if len(matches) == 1:
        return matches[0]
    raise AmbiguousOpening(f"{len(openers)} Apply buttons on the page and {len(matches)} match '{title}'")


def _reveal_form(page, title: str = ""):
    form = _form_container(page)
    for _ in range(2):
        if form is not None:
            return form
        opener = _pick_opener(page, title)
        if opener is None:
            return None
        try:
            with page.context.expect_page(timeout=4000) as info:
                safe_click(opener)
            new = info.value                       # opened in a new tab: continue there
            new.wait_for_load_state("domcontentloaded")
            page.goto(new.url, wait_until="domcontentloaded")
            new.close()
        except Exception:
            pass                                   # same-tab navigation or in-page reveal
        page.wait_for_timeout(3500)
        form = _form_container(page)
    return form


def _captcha_challenge(page) -> bool:
    for sel in ('iframe[src*="recaptcha"][src*="bframe"]', 'iframe[src*="hcaptcha"]', 'iframe[title*="challenge" i]',
                'iframe[src*="recaptcha"][src*="anchor"]:not([src*="size=invisible"])',   # "I'm not a robot" box
                'iframe[src*="challenges.cloudflare.com"]', '.cf-turnstile', '.h-captcha'):
        if _visible(page.locator(sel)):
            return True
    return False


def apply_company(page, job, resume_pdf: str | None, bank: AnswerBank, submit: bool, shots: Path,
                  wait=lambda ms: None) -> ApplyResult:
    url = job["apply_url"] or ""
    if not url and job["source"] in ("careers", "manual"):
        url = job["url"] or ""                     # the company's own job page is where you apply
    if not url and job["source"] == "linkedin":
        url = resolve_linkedin_apply_url(page, job)
    if not url:
        return ApplyResult("needs_review", "could not find the company application link")
    if detect_ats(url) == "workday" and bank.settings.get("apply", {}).get("portal_accounts"):
        from .workday import apply_workday               # signs in / creates your account, then applies
        return apply_workday(page, job, resume_pdf, bank, submit, shots)
    if detect_ats(url) in NEEDS_ACCOUNT:            # known account-only portals: list it for you, no browser
        return ApplyResult("needs_review", f"apply yourself ({detect_ats(url)} needs your account): {url}")
    page.goto(url, wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(4000)
    ats = detect_ats(page.url)
    tag = f"co_{job['id']}_{ats}"

    if ats in NEEDS_ACCOUNT or _visible(page.locator("input[type=password]")):
        return ApplyResult("needs_review", f"{ats} site requires an account - apply manually: {page.url}",
                           screenshot(page, shots, f"{tag}_account"))
    try:
        head = page.locator("body").inner_text(timeout=5000)[:3000]
    except Exception:
        head = ""
    if _CLOSED.search(head) and not _form_container(page):
        return ApplyResult("closed", f"posting closed on {ats}", screenshot(page, shots, f"{tag}_closed"))
    try:
        form = _reveal_form(page, job["title"] if "title" in job.keys() else "")
    except AmbiguousOpening as e:
        return ApplyResult("needs_review", f"careers list - could not tell which Apply button is this job ({e}) - {page.url}",
                           screenshot(page, shots, f"{tag}_ambiguous"))
    if form is None and page.locator("form").filter(has_text=_NOT_APPLICATION).count():
        return ApplyResult("needs_review", f"link leads to a contact/enquiry form, not a job application - {page.url}",
                           screenshot(page, shots, f"{tag}_enquiry"))
    if form is None:
        return ApplyResult("needs_review", f"no application form found (careers page?) - {page.url}",
                           screenshot(page, shots, f"{tag}_noform"))
    if _visible(page.locator("input[type=password]")):
        return ApplyResult("needs_review", f"site requires an account - {page.url}", screenshot(page, shots, f"{tag}_account"))

    bank.unanswered, bank.flags = [], set()
    missing = fill_form(form, bank, resume_pdf, step=0, uncheck=_UNTICK)
    if "location_mismatch" in bank.flags:
        return ApplyResult("skipped", "asks about a location outside your preferred cities",
                           screenshot(page, shots, f"{tag}_location"))
    if missing:
        return ApplyResult("needs_review", f"unanswered required questions ({ats})",
                           screenshot(page, shots, f"{tag}_needs_review", full_page=True), missing)
    if _captcha_challenge(page):
        return ApplyResult("needs_review", f"captcha on {ats} form", screenshot(page, shots, f"{tag}_captcha"))

    btn = form.get_by_role("button", name=_SUBMIT)
    if not _visible(btn):
        btn = form.locator("input[type=submit], button[type=submit]")
    if not _visible(btn):
        return ApplyResult("needs_review", f"no submit button found ({ats})", screenshot(page, shots, f"{tag}_nosubmit"))
    shot = screenshot(page, shots, f"{tag}_final", full_page=True)
    if not submit:
        return ApplyResult("dry_run", f"{ats} form filled (not submitted)", shot)

    safe_click(btn.first)
    page.wait_for_timeout(6000)
    body = page.locator("body").inner_text(timeout=10_000)[:8000]
    if _DONE.search(body):
        return ApplyResult("applied", f"submitted on {ats}", screenshot(page, shots, f"{tag}_applied"))
    if _OTP.search(body):
        return ApplyResult("needs_review", f"{ats} asks for an emailed verification code - finish manually",
                           screenshot(page, shots, f"{tag}_otp"))
    if _captcha_challenge(page):
        return ApplyResult("needs_review", f"captcha after submit on {ats}", screenshot(page, shots, f"{tag}_captcha"))
    from .linkedin import _blocking_questions
    blocking = _blocking_questions(body)
    if blocking:
        return ApplyResult("needs_review", f"{ats} form rejected some answers",
                           screenshot(page, shots, f"{tag}_validation"), blocking)
    return ApplyResult("needs_review", f"clicked Submit on {ats} but saw no confirmation - check your email / the site (not retried, to avoid applying twice)",
                       screenshot(page, shots, f"{tag}_after_submit"))
