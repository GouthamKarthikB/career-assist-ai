"""Outcome tracking: what happened to each application after it was sent.

Every cycle reads the application-status data the job sites already show you (with the logged-in browser
profile) and stores each new stage once:

    viewed       recruiter opened the application / viewed or downloaded the resume
    shortlisted  recruiter shortlisted you
    contacted    recruiter emailed / messaged you  -> act on these!
    rejected     not shortlisted / not suitable

Sources: Naukri ("My applies" history API), Hirist (applied-jobs API), Instahyre (employer activity + inbox).
The response rates per site are then used to order the apply queue (see `source_weights`), so the bot puts
more of each day's applications where recruiters actually respond.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

STAGES = ("viewed", "shortlisted", "contacted", "rejected")

_NAUKRI_STAGE = {"application viewed": "viewed", "resume viewed": "viewed", "shortlisted": "shortlisted",
                 "contacted by email": "contacted", "contacted by phone": "contacted", "contacted": "contacted",
                 "not shortlisted": "rejected", "rejected": "rejected"}
_HIRIST_STAGE = {2: "rejected", 4: "viewed", 5: "viewed"}          # 2 Not suitable, 4 Viewed, 5 Downloaded
_HIRIST_LABEL = {2: "Not suitable", 4: "Viewed", 5: "Resume downloaded"}
_INSTAHYRE_FACETS = {0: "viewed", 1: "contacted", 2: "rejected"}   # Viewed / Contacted / Not Shortlisted

SCHEMA = """CREATE TABLE IF NOT EXISTS outcomes (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    label TEXT,
    company TEXT,
    title TEXT,
    job_id INTEGER,
    at TEXT,
    seen_at TEXT NOT NULL,
    UNIQUE(source, external_id, stage)
)"""


def ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(SCHEMA)
    db.commit()


# ---------------------------------------------------------------- readers (one per site)

def read_naukri(request, days: int = 90, max_pages: int = 30, token: str = "") -> list[dict]:
    out = []
    headers = {"appid": "105", "systemid": "Naukri", "accept": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    for pn in range(1, max_pages + 1):
        r = request.get("https://www.naukri.com/cloudgateway-apply/whtma-services/v0/applyapi/v5/history"
                        f"?pageSize=10&days={days}&filterInfo=2&pageNumber={pn}",
                        headers=headers)
        if not r.ok:
            raise RuntimeError(f"Naukri history HTTP {r.status}")
        rows = (r.json() or {}).get("applyDetails") or []
        if not rows:
            break
        for a in rows:
            for s in a.get("status") or []:
                stage = _NAUKRI_STAGE.get((s.get("statusValue") or "").strip().lower())
                if stage:
                    out.append({"source": "naukri", "external_id": str(a.get("jobId")), "stage": stage,
                                "label": s.get("statusValue"), "company": a.get("company") or "",
                                "title": a.get("jobTitle") or "", "at": s.get("dateTime") or s.get("modifiedDate")})
    return out


def read_hirist(request, max_pages: int = 20) -> list[dict]:
    out = []
    for pn in range(max_pages):
        r = request.get(f"https://gladiator.hirist.tech/job/applied-jobs?page={pn}&status=")
        if not r.ok:
            raise RuntimeError(f"Hirist applied-jobs HTTP {r.status}")
        jobs = ((r.json() or {}).get("data") or {}).get("jobs") or []
        if not jobs:
            break
        for j in jobs:
            code = j.get("app_status") or 0
            stage = _HIRIST_STAGE.get(code)
            if not stage:
                continue
            d = j.get("jobDetail") or {}
            when = max((a.get("date") or 0 for a in j.get("recruiterAction") or []), default=0)
            out.append({"source": "hirist", "external_id": str(d.get("id")), "stage": stage,
                        "label": _HIRIST_LABEL.get(code, f"status {code}"),
                        "company": ((j.get("recruiterDetail") or {}).get("organisationName") or ""),
                        "title": d.get("title") or "",
                        "at": datetime.fromtimestamp(when / 1000).isoformat(timespec="seconds") if when else None})
    return out


_IH_JOB = re.compile(r"/job-(\d+)-")


def read_instahyre(request) -> list[dict]:
    out = []
    for facet, stage in _INSTAHYRE_FACETS.items():
        offset = 0
        while True:
            r = request.get("https://www.instahyre.com/api/v1/candidate_misc/activity/employer_activity"
                            f"?activity_facet={facet}&offset={offset}&limit=20")
            if not r.ok:
                raise RuntimeError(f"Instahyre activity HTTP {r.status}")
            data = r.json() or {}
            for o in data.get("objects") or []:
                job = o.get("job") or {}
                m = _IH_JOB.search(job.get("url") or "")
                if not m:
                    continue
                out.append({"source": "instahyre", "external_id": m.group(1), "stage": stage,
                            "label": {"viewed": "Resume viewed", "contacted": "Contacted",
                                      "rejected": "Not shortlisted"}[stage],
                            "company": job.get("hiring_company_name") or (o.get("employer") or {}).get("company_name") or "",
                            "title": job.get("title") or "", "at": o.get("action_date")})
            nxt = (data.get("meta") or {}).get("next")
            offset += 20
            if not nxt or offset > 400:
                break
    return out


READERS = {"naukri": read_naukri, "hirist": read_hirist, "instahyre": read_instahyre}


# ---------------------------------------------------------------- storing

def store(db: sqlite3.Connection, items: list[dict]) -> list[dict]:
    """Insert unseen (source, job, stage) rows; return the new ones."""
    ensure_schema(db)
    new = []
    now = datetime.now().isoformat(timespec="seconds")
    for it in items:
        row = db.execute("SELECT id FROM jobs WHERE source = ? AND external_id = ?",
                         (it["source"], it["external_id"])).fetchone()
        job_id = row[0] if row else None
        cur = db.execute("INSERT OR IGNORE INTO outcomes (source, external_id, stage, label, company, title, job_id, at,"
                         " seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (it["source"], it["external_id"], it["stage"], it.get("label"), it.get("company"),
                          it.get("title"), job_id, it.get("at"), now))
        if cur.rowcount:
            new.append({**it, "job_id": job_id})
            if job_id:
                db.execute("INSERT INTO events (job_id, kind, detail, at) VALUES (?,?,?,?)",
                           (job_id, f"outcome:{it['stage']}", it.get("label") or "", now))
    db.commit()
    return new


def _naukri_warmup(ctx) -> str:
    """Load the 'My applies' page so Naukri refreshes its access token, and return that token."""
    page = ctx.new_page()
    try:
        page.goto("https://www.naukri.com/myapply/historypage", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(6000)
    except Exception:
        pass
    finally:
        page.close()
    return next((c["value"] for c in ctx.cookies("https://www.naukri.com") if c["name"] == "nauk_at"), "")


def check_outcomes(ctx, db: sqlite3.Connection, sources: list[str], log=print) -> dict:
    """Read every site's status data with the logged-in browser context and store what's new."""
    summary: dict = {"new": [], "errors": {}}
    for src in sources:
        reader = READERS.get(src)
        if not reader:
            continue
        try:
            if src == "naukri":
                items = reader(ctx.request, token=_naukri_warmup(ctx))
            else:
                items = reader(ctx.request)
        except Exception as e:                       # noqa: BLE001 - one site failing must not stop the others
            summary["errors"][src] = f"{type(e).__name__}: {str(e)[:120]}"
            log(f"[outcomes] {src}: {summary['errors'][src]}")
            continue
        new = store(db, items)
        summary["new"] += new
        log(f"[outcomes] {src}: {len(items)} recruiter actions, {len(new)} new")
    for n in summary["new"]:
        if n["stage"] in ("shortlisted", "contacted"):
            log(f"[outcomes] *** {n['stage'].upper()}: {n['title']} @ {n['company']} ({n['source']}) - check your email/messages")
    return summary


def notify_positive(items: list[dict]) -> None:
    """Windows desktop notification for shortlists / recruiter contact - replying fast matters (candidates who
    answer an employer within 24h are far more likely to get an interview)."""
    import subprocess
    import sys
    if sys.platform != "win32" or not items:
        return
    title = f"{len(items)} recruiter response(s) - reply today!"
    body = "; ".join(f"{i['stage']}: {i['title'][:40]} @ {i['company'][:25]}" for i in items[:3])
    esc = lambda x: x.replace("'", "''").replace("&", "and").replace("<", "").replace(">", "")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          f"$x = $t.GetElementsByTagName('text'); $x.Item(0).AppendChild($t.CreateTextNode('{esc(title)}')) > $null;"
          f"$x.Item(1).AppendChild($t.CreateTextNode('{esc(body)}')) > $null;"
          r"$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($t))")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=30, capture_output=True)
    except Exception:
        pass


# ---------------------------------------------------------------- learning

def response_rates(db: sqlite3.Connection, days: int = 45, min_applied: int = 0) -> dict[str, dict]:
    """Per source: applications sent by the bot in the window and how many got any recruiter response
    (viewed or better) / a positive one (shortlisted or contacted)."""
    ensure_schema(db)
    since = (datetime.now() - timedelta(days=days)).isoformat()
    applied = dict(db.execute("SELECT j.source, COUNT(DISTINCT j.id) FROM events e JOIN jobs j ON j.id = e.job_id "
                              "WHERE e.kind = 'status:applied' AND e.at >= ? GROUP BY 1", (since,)).fetchall())
    out = {}
    for src, n in applied.items():
        if n < min_applied:
            continue
        resp = db.execute("SELECT COUNT(DISTINCT o.job_id) FROM outcomes o JOIN events e ON e.job_id = o.job_id "
                          "AND e.kind = 'status:applied' WHERE o.source = ? AND e.at >= ? AND o.stage != 'rejected'",
                          (src, since)).fetchone()[0]
        pos = db.execute("SELECT COUNT(DISTINCT o.job_id) FROM outcomes o JOIN events e ON e.job_id = o.job_id "
                         "AND e.kind = 'status:applied' WHERE o.source = ? AND e.at >= ? AND o.stage IN "
                         "('shortlisted','contacted')", (src, since)).fetchone()[0]
        out[src] = {"applied": n, "responded": resp, "positive": pos,
                    "rate": resp / n if n else 0.0, "positive_rate": pos / n if n else 0.0}
    return out


def source_weights(db: sqlite3.Connection, min_applied: int = 15) -> dict[str, float]:
    """Response rate per site (smoothed), used to order the apply queue. Sites with too little data get the
    average, so a new site is still tried."""
    rates = response_rates(db, min_applied=min_applied)
    if not rates:
        return {}
    total_a = sum(r["applied"] for r in rates.values())
    total_r = sum(r["responded"] + 2 * r["positive"] for r in rates.values())
    prior = total_r / total_a if total_a else 0.0
    # Bayesian smoothing: 10 pseudo-applications at the overall rate
    return {s: (r["responded"] + 2 * r["positive"] + 10 * prior) / (r["applied"] + 10) for s, r in rates.items()}


def recent_positive(db: sqlite3.Connection, days: int = 14) -> list[sqlite3.Row]:
    ensure_schema(db)
    since = (datetime.now() - timedelta(days=days)).isoformat()
    return db.execute("SELECT * FROM outcomes WHERE stage IN ('shortlisted','contacted') AND seen_at >= ? "
                      "ORDER BY seen_at DESC", (since,)).fetchall()
