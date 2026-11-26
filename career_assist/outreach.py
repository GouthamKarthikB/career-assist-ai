"""Referral outreach: find people at companies you applied to, draft honest messages, optionally send
connection requests (capped, off by default).

Hard rules:
  * nobody at a blocklisted company is ever contacted (checked on company AND the person's headline)
  * messages only use facts from the master profile (validated like the resume tailoring)
  * at most outreach.max_requests_per_day (default = limits.connection_requests_per_day, 12)
  * sending is OFF unless outreach.auto_send: true
"""
from __future__ import annotations

import random
import re
import time
import urllib.parse
from datetime import date, datetime

from pydantic import BaseModel, Field

from .blocklist import Blocklist, normalize
from .profile_text import profile_as_text
from .tracker import Tracker

DEFAULTS = {"enabled": True, "auto_send": False, "contacts_per_job": 2, "jobs_per_run": 5,
            "delay_seconds": [40, 120], "send_without_note": False,
            "follow_up": True, "messages_per_day": 10}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL,
    name        TEXT NOT NULL,
    headline    TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '',          -- recruiter | engineer
    degree      TEXT NOT NULL DEFAULT '',          -- 1st | 2nd | 3rd
    status      TEXT NOT NULL DEFAULT 'found',     -- found | drafted | requested | messaged | skipped
    note        TEXT NOT NULL DEFAULT '',          -- connection-request note (<= 200 chars)
    message     TEXT NOT NULL DEFAULT '',          -- follow-up message after they accept
    reason      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (job_id, profile_url)
);
"""


def settings_of(settings: dict) -> dict:
    cfg = {**DEFAULTS, **(settings.get("outreach") or {})}
    cfg.setdefault("max_requests_per_day",
                   int((settings.get("limits") or {}).get("connection_requests_per_day", 12)))
    return cfg


def ensure_schema(t: Tracker) -> None:
    t.db.executescript(_SCHEMA)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---- finding people --------------------------------------------------------------------------------
_PEOPLE_JS = r"""
() => {
  const out = []; const seen = new Set();
  for (const a of document.querySelectorAll('main a[href*="/in/"]')) {
    const url = (a.href || '').split('?')[0].replace(/\/$/, '');
    if (!/linkedin\.com\/in\//.test(url) || seen.has(url)) continue;
    let item = a;
    for (let i = 0; i < 8 && item.parentElement; i++) {
      item = item.parentElement;
      if (item.tagName === 'LI' || item.getAttribute('role') === 'listitem') break;
    }
    const lines = (item.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    if (!lines.length) continue;
    seen.add(url);
    out.push({url, lines: lines.slice(0, 8)});
  }
  return out;
}
"""

_NOISE = re.compile(r"^(view .*profile|connect|follow|message|pending|status is|•|·|\d+(st|nd|rd|th)\+?|"
                    r"degree connection|mutual connections?|.*followers?)$", re.I)


def parse_people(raw: list[dict]) -> list[dict]:
    """Turn search-result text blocks into {name, degree, headline, url}. Pure (tested offline)."""
    people = []
    for r in raw:
        lines = [ln for ln in r["lines"] if ln]
        if not lines:
            continue
        name = re.sub(r"\s*[•·].*$", "", lines[0]).strip()
        name = re.sub(r"\s*\(.*?\)\s*$", "", name)
        if not name or name.lower() == "linkedin member":
            continue
        joined = " ".join(lines[:3])
        m = re.search(r"\b(1st|2nd|3rd)\b", joined)
        degree = m.group(1) if m else ""
        rest = [ln for ln in lines[1:] if not _NOISE.match(ln) and not re.fullmatch(r"[•·]?\s*(1st|2nd|3rd\+?)", ln)
                and ln != name]
        headline = rest[0] if rest else ""
        people.append({"name": name, "degree": degree, "headline": headline, "url": r["url"]})
    return people


def works_at(headline: str, company: str) -> bool:
    key = normalize(company)
    return len(key) >= 3 and key in normalize(headline)


def find_contacts(page, company: str, role: str, blocklist: Blocklist, per_kind: int = 1) -> list[dict]:
    """LinkedIn people search (logged in): one recruiter and one engineer currently at the company."""
    found: list[dict] = []
    for kind, words in (("recruiter", "recruiter OR \"talent acquisition\""),
                        ("engineer", re.sub(r"[^A-Za-z ]+", " ", role).strip() or "software engineer")):
        q = urllib.parse.quote(f'"{company}" {words}')
        page.goto(f"https://www.linkedin.com/search/results/people/?keywords={q}&origin=GLOBAL_SEARCH_HEADER",
                  wait_until="domcontentloaded")
        page.wait_for_timeout(4500)
        people = parse_people(page.evaluate(_PEOPLE_JS))
        picked = 0
        for p in sorted(people, key=lambda p: {"1st": 0, "2nd": 1}.get(p["degree"], 2)):
            if blocklist.match(p["headline"]) or blocklist.scan_text(p["headline"]):
                continue                                     # never contact the employer group
            if not works_at(p["headline"], company) or any(f["url"] == p["url"] for f in found):
                continue
            found.append({**p, "kind": kind})
            picked += 1
            if picked >= per_kind:
                break
        time.sleep(random.uniform(3, 7))
    return found


# ---- drafting ----------------------------------------------------------------------------------------
class Draft(BaseModel):
    note: str = Field(description="Connection request note, at most 190 characters")
    message: str = Field(description="Follow-up message after they accept, 3-5 sentences, under 600 characters")


SYSTEM = """You write short, polite LinkedIn outreach for a job seeker asking about a referral.
Rules: use ONLY facts from the candidate profile - never invent skills, numbers, employers or
achievements. Mention the exact job title. Be specific, warm and brief; no flattery, no emojis,
no hashtags. Never claim to know the person. Never mention the candidate's current employer by name.
The note must be at most 190 characters."""


def _fallback(contact: dict, job, profile: dict) -> Draft:
    first = contact["name"].split()[0]
    skills = ", ".join([s for group in (profile.get("skills") or {}).values() for s in group][:3])
    note = f"Hi {first}, I applied for the {job['title']} role at {job['company']} and would value connecting."[:190]
    msg = (f"Hi {first}, thanks for connecting. I recently applied for the {job['title']} role at {job['company']}. "
           f"I'm a software engineer working with {skills}. If you think my profile fits, I'd be grateful for a "
           f"referral or any pointers on the team. Thank you!")
    return Draft(note=note, message=msg)


def draft_messages(contact: dict, job, profile: dict, use_llm: bool = True) -> Draft:
    from .tailor import unsupported_terms

    if not use_llm:
        return _fallback(contact, job, profile)
    from .llm import generate_structured
    prompt = (f"CANDIDATE PROFILE:\n{profile_as_text(profile)}\n\n"
              f"JOB: {job['title']} at {job['company']}\n"
              f"PERSON: {contact['name']} - {contact['headline']} ({contact['kind']})\n")
    try:
        d = generate_structured(prompt, Draft, system=SYSTEM, temperature=0.4)
    except Exception:
        return _fallback(contact, job, profile)
    source = profile_as_text(profile) + " " + job["title"] + " " + job["company"]
    employers = [e.get("company", "") for e in profile.get("experience") or []]
    bad = unsupported_terms(d.note + " " + d.message, source) or \
        any(e and normalize(e) and normalize(e) in normalize(d.note + d.message) for e in employers)
    if bad or len(d.note) > 200:
        return _fallback(contact, job, profile)
    return d


# ---- sending -----------------------------------------------------------------------------------------
class InviteLimit(RuntimeError):
    pass


def send_request(page, contact: dict, note: str, allow_without_note: bool) -> str:
    """Send a connection request. Returns 'requested' / 'already' / 'skipped:<why>'."""
    page.goto(contact["profile_url"], wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    main = page.locator("main").first
    if main.get_by_role("button", name=re.compile(r"^pending\b", re.I)).count():
        return "already"
    btn = main.get_by_role("button", name=re.compile(r"(^connect$|invite .* to connect)", re.I))
    if not (btn.count() and btn.first.is_visible()):
        more = main.get_by_role("button", name=re.compile(r"^more( actions)?$", re.I))
        if more.count():
            more.first.click()
            page.wait_for_timeout(1000)
            btn = page.get_by_role("button", name=re.compile(r"connect", re.I)).or_(
                page.get_by_role("menuitem", name=re.compile(r"connect", re.I)))
    if not (btn.count() and btn.first.is_visible()):
        return "skipped:no connect button (maybe already connected or follow-only)"
    btn.first.click()
    page.wait_for_timeout(1500)
    body = page.locator("body").inner_text()[:4000]
    if re.search(r"weekly invitation limit|reached the limit|too many invitations", body, re.I):
        raise InviteLimit("LinkedIn invitation limit reached")
    add = page.get_by_role("button", name=re.compile(r"add a note", re.I))
    if add.count() and add.first.is_visible():
        add.first.click()
        page.wait_for_timeout(1000)
        box = page.locator("textarea").last
        if box.count() and box.is_visible():
            box.fill(note[:200])
            send = page.get_by_role("button", name=re.compile(r"^send", re.I))
            if send.count() and send.first.is_enabled():
                send.first.click()
                page.wait_for_timeout(2500)
                return "requested"
        # free accounts get few notes per month - LinkedIn then asks to upgrade
        page.keyboard.press("Escape")
    if allow_without_note:
        send = page.get_by_role("button", name=re.compile(r"send without a note|^send$", re.I))
        if send.count() and send.first.is_visible():
            send.first.click()
            page.wait_for_timeout(2500)
            return "requested"
    page.keyboard.press("Escape")
    return "skipped:could not add a note (LinkedIn free-account limit) - copy the message from the dashboard"


def send_referral_message(page, contact: dict, message: str) -> str:
    """After they accept: send the drafted referral message. Returns 'messaged' / 'pending' / 'skipped:<why>'."""
    page.goto(contact["profile_url"], wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    main = page.locator("main").first
    if main.get_by_role("button", name=re.compile(r"^pending\b", re.I)).count():
        return "pending"
    top = main.inner_text()[:800]
    if not re.search(r"(^|\W)1st(\W|$)", top):
        return "pending"                       # not connected yet (no 1st-degree badge)
    btn = main.get_by_role("button", name=re.compile(r"^message\b", re.I)).or_(
        main.get_by_role("link", name=re.compile(r"^message\b", re.I)))
    if not (btn.count() and btn.first.is_visible()):
        return "skipped:no Message button"
    btn.first.click()
    page.wait_for_timeout(2500)
    if re.search(r"inmail|try premium|upgrade to", page.locator("body").inner_text()[:6000], re.I) and             not page.locator(".msg-form__contenteditable").count():
        page.keyboard.press("Escape")
        return "skipped:LinkedIn asks for Premium to message"
    box = page.locator(".msg-form__contenteditable, div[role='textbox'][contenteditable='true']").last
    if not (box.count() and box.is_visible()):
        page.keyboard.press("Escape")
        return "skipped:message box not found"
    box.click()
    page.keyboard.type(message, delay=15)
    page.wait_for_timeout(800)
    send = page.locator("button.msg-form__send-button, button.msg-form__send-btn").or_(
        page.get_by_role("button", name=re.compile(r"^send$", re.I)))
    if not (send.count() and send.last.is_enabled()):
        page.keyboard.press("Escape")
        return "skipped:send button disabled"
    send.last.click()
    page.wait_for_timeout(2500)
    for close in page.locator("button[data-control-name='overlay.close_conversation_window'], "
                              "button.msg-overlay-bubble-header__control--close").all()[:1]:
        try:
            close.click()
        except Exception:
            pass
    return "messaged"


def _follow_up(t: Tracker, page, cfg: dict, blocklist: Blocklist, res: dict, log, sender=send_referral_message) -> None:
    """Referral asks: message people who accepted a request (checked at most once a day each)."""
    left = int(cfg["messages_per_day"]) - t.count_today("outreach:message")
    today = date.today().isoformat()
    rows = t.db.execute("SELECT c.*, j.company, j.title FROM contacts c JOIN jobs j ON j.id = c.job_id "
                        "WHERE c.status = 'requested' AND c.message != '' AND substr(c.updated_at, 1, 10) < ? "
                        "ORDER BY c.updated_at LIMIT ?", (today, max(0, left) * 3)).fetchall()
    sent = 0
    for c in rows:
        if sent >= left:
            break
        if blocklist.match(c["company"]) or blocklist.scan_text(c["headline"]):
            continue
        try:
            out = sender(page, dict(c), c["message"])
        except Exception as e:
            out = f"skipped:{str(e).splitlines()[0][:80]}"
        if out == "messaged":
            t.db.execute("UPDATE contacts SET status='messaged', updated_at=? WHERE id=?", (_now(), c["id"]))
            t.log_event(c["job_id"], "outreach:message", c["profile_url"])
            sent += 1
            res["messaged"] = res.get("messaged", 0) + 1
            time.sleep(random.uniform(*map(float, cfg["delay_seconds"])))
        else:                                  # still pending: look again tomorrow
            t.db.execute("UPDATE contacts SET updated_at=?, reason=? WHERE id=?",
                         (_now(), "" if out == "pending" else out.split(":", 1)[-1], c["id"]))
        t.db.commit()
        log(f"[outreach] {c['name']} ({c['company']}): referral message {out}")


# ---- orchestration -----------------------------------------------------------------------------------
def run_outreach(t: Tracker, profile: dict, settings: dict, log=print, context=None, use_llm: bool = True) -> dict:
    cfg = settings_of(settings)
    ensure_schema(t)
    blocklist = Blocklist.from_settings(settings)
    res = {"jobs": 0, "found": 0, "drafted": 0, "requested": 0, "stopped": ""}
    jobs = t.db.execute(
        "SELECT * FROM jobs WHERE status IN ('applied', 'interviewing') AND id NOT IN (SELECT job_id FROM contacts) "
        "ORDER BY score DESC LIMIT ?", (int(cfg["jobs_per_run"]),)).fetchall()
    if not jobs and not cfg["auto_send"]:
        return res

    def _run(ctx):
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for job in jobs:
            if blocklist.match(job["company"]):
                continue
            res["jobs"] += 1
            try:
                people = find_contacts(page, job["company"], job["title"], blocklist,
                                       per_kind=max(1, int(cfg["contacts_per_job"]) // 2))
            except Exception as e:
                log(f"[outreach] #{job['id']} search failed: {e}")
                continue
            for p in people:
                d = draft_messages(p, job, profile, use_llm)
                now = _now()
                t.db.execute("INSERT OR IGNORE INTO contacts (job_id, name, headline, profile_url, kind, degree, "
                             "status, note, message, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (job["id"], p["name"], p["headline"], p["url"], p["kind"], p["degree"], "drafted",
                              d.note, d.message, now, now))
                t.db.commit()
                res["found"] += 1
                res["drafted"] += 1
            log(f"[outreach] {job['company']}: {len(people)} contacts drafted")
        if cfg["auto_send"]:
            _send(t, page, cfg, blocklist, res, log)
            if cfg["follow_up"] and not res["stopped"]:
                _follow_up(t, page, cfg, blocklist, res, log)

    if context is not None:
        _run(context)
    else:
        from .browser import browser_context
        with browser_context() as ctx:
            _run(ctx)
    return res


def _send(t: Tracker, page, cfg: dict, blocklist: Blocklist, res: dict, log) -> None:
    left = int(cfg["max_requests_per_day"]) - t.count_today("outreach:request")
    rows = t.db.execute("SELECT c.*, j.company FROM contacts c JOIN jobs j ON j.id = c.job_id "
                        "WHERE c.status = 'drafted' ORDER BY c.degree, c.id LIMIT ?", (max(0, left),)).fetchall()
    for i, c in enumerate(rows):
        if blocklist.match(c["company"]) or blocklist.scan_text(c["headline"]):
            t.db.execute("UPDATE contacts SET status='skipped', reason='exclusion list' WHERE id=?", (c["id"],))
            t.db.commit()
            continue
        if i:
            time.sleep(random.uniform(*map(float, cfg["delay_seconds"])))
        try:
            out = send_request(page, dict(c), c["note"], bool(cfg["send_without_note"]))
        except InviteLimit as e:
            res["stopped"] = str(e)
            log(f"[outreach] {e} - stopping")
            return
        status, reason = (out, "") if not out.startswith("skipped") else ("skipped", out.split(":", 1)[1])
        t.db.execute("UPDATE contacts SET status=?, reason=?, updated_at=? WHERE id=?",
                     ("requested" if out in ("requested", "already") else status, reason, _now(), c["id"]))
        if out == "requested":
            t.log_event(c["job_id"], "outreach:request", c["profile_url"])
            res["requested"] += 1
        t.db.commit()
        log(f"[outreach] {c['name']} ({c['company']}): {out}")
