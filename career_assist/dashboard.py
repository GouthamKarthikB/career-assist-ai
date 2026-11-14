"""Streamlit review dashboard:  python -m career_assist dashboard

Review scored listings, read the match analysis, tailor a resume, and approve / skip / mark applied.
Nothing is ever submitted from here - approval only queues a job for the assisted apply step.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

if __package__ in (None, ""):          # executed by `streamlit run <file>`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import streamlit as st

from career_assist.blocklist import Blocklist
from career_assist.config import load_profile, load_settings
from career_assist.tracker import DEFAULT_DB, STATUSES, BlockedCompanyError, Tracker

REVIEW_DEFAULT = ["shortlisted", "approved", "needs_review"]
STATUS_ICON = {"new": "🆕", "shortlisted": "⭐", "skipped": "⏭️", "blocked": "⛔", "duplicate": "♊",
               "approved": "✅", "needs_review": "🔎", "applied": "📨", "interviewing": "🗣️", "offer": "🎉",
               "rejected": "❌", "withdrawn": "↩️"}


def open_tracker(settings: dict) -> Tracker:
    return Tracker(os.getenv("CAREER_ASSIST_DB") or DEFAULT_DB, blocklist=Blocklist.from_settings(settings))


def _sidebar(t: Tracker, settings: dict) -> dict:
    sb = st.sidebar
    sb.title("Career Assist")
    stats = t.stats()
    lim = settings.get("limits") or {}
    applied_today = t.count_today("status:applied")
    cap = int(lim.get("applications_per_day", 20))
    sb.metric("Applied today", f"{applied_today} / {cap}")
    sb.progress(min(1.0, applied_today / cap) if cap else 0.0)
    c1, c2, c3 = sb.columns(3)
    c1.metric("To review", stats.get("shortlisted", 0))
    c2.metric("Approved", stats.get("approved", 0))
    c3.metric("Ready to score", len(t.needing_score(10_000)))

    sb.subheader("Filters")
    tracks = [""] + sorted((settings.get("search") or {}).get("tracks", {}).keys())
    f = {
        "status": sb.multiselect("Status", STATUSES, default=REVIEW_DEFAULT,
                                 format_func=lambda s: f"{STATUS_ICON.get(s, '')} {s} ({stats.get(s, 0)})"),
        "source": sb.selectbox("Source", ["", "linkedin", "naukri"], format_func=lambda s: s or "all") or None,
        "track": sb.selectbox("Track", tracks, format_func=lambda s: s or "all") or None,
        "min_score": sb.slider("Minimum score", 0, 100, 0) or None,
        "text": sb.text_input("Search title / company / location"),
    }

    sb.subheader("Scoring")
    pending = len(t.needing_score(10_000))
    n = sb.number_input("Listings to score", 1, 100, min(20, max(pending, 1)))
    if sb.button(f"Score pending ({pending})", disabled=pending == 0, use_container_width=True):
        _run_scoring(t, settings, int(n))
    return f


def _run_scoring(t: Tracker, settings: dict, limit: int) -> None:
    from career_assist.discover import score_pending

    with st.status(f"Scoring up to {limit} listings with Gemini...", expanded=True) as box:
        try:
            counts = score_pending(t, load_profile(), settings, limit=limit, log=box.write)
        except SystemExit as e:              # e.g. missing API key
            box.update(label=str(e), state="error")
            return
        box.update(label="Scoring: " + ", ".join(f"{k}={v}" for k, v in counts.items()), state="complete")


def _table(rows) -> pd.DataFrame:
    return pd.DataFrame([{
        "id": r["id"],
        "score": r["score"],
        "status": f"{STATUS_ICON.get(r['status'], '')} {r['status']}",
        "title": r["title"],
        "company": r["company"],
        "location": r["location"],
        "salary": r["salary_text"],
        "src": r["source"],
        "easy": {1: "yes", 0: "no"}.get(r["easy_apply"], ""),
        "resume": "📄" if r["resume_path"] else "",
    } for r in rows])


def _chips(items, color: str) -> str:
    return " ".join(f":{color}-background[{x}]" for x in items) or "–"


def _details(t: Tracker, row, settings: dict) -> None:
    jid = row["id"]
    analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else None

    st.subheader(f"{row['title']} · {row['company']}")
    st.caption(f"#{jid} · {row['source']} · {row['location']} · posted {row['posted_at'] or '?'} · "
               f"{STATUS_ICON.get(row['status'], '')} {row['status']}"
               + (f" — {row['status_reason']}" if row["status_reason"] else ""))

    m = st.columns(4)
    m[0].metric("Match score", "–" if row["score"] is None else row["score"])
    m[1].metric("Salary", row["salary_text"] or "not disclosed")
    m[2].metric("Experience", row["experience_text"] or (
        f"{analysis['min_years_experience']:g}+ yrs" if analysis else "–"))
    m[3].metric("Apply via", {1: "Easy Apply", 0: "Company site"}.get(row["easy_apply"], "–"))

    if analysis:
        st.markdown(f"**Matched:** {_chips(analysis.get('matched_required', []), 'green')}")
        st.markdown(f"**Missing:** {_chips(analysis.get('missing_required', []), 'red')}")
        if analysis.get("matched_nice"):
            st.markdown(f"**Nice-to-have matched:** {_chips(analysis['matched_nice'], 'blue')}")
        st.info(analysis.get("summary") or "")
    else:
        st.warning("Not scored yet - use 'Score pending' in the sidebar.")

    _actions(t, row, analysis, settings)

    notes = st.text_area("Notes", row["notes"], key=f"notes-{jid}", height=80)
    if notes != row["notes"] and st.button("Save notes", key=f"save-notes-{jid}"):
        t.set_notes(jid, notes)
        st.rerun()

    with st.expander("Job description", expanded=False):
        st.text(row["description"] or "(description not fetched yet)")


def _actions(t: Tracker, row, analysis: dict | None, settings: dict) -> None:
    jid, status = row["id"], row["status"]
    blocked = status == "blocked"
    c = st.columns([1, 1, 1, 1, 1.3])
    c[0].link_button("Open posting", row["url"], use_container_width=True)
    if c[1].button("✅ Approve", key=f"approve-{jid}", disabled=blocked or status in ("approved", "applied"),
                   use_container_width=True, type="primary"):
        _set(t, jid, "approved")
    if c[2].button("⏭️ Skip", key=f"skip-{jid}", disabled=status == "skipped", use_container_width=True):
        _set(t, jid, "skipped", "skipped in review")
    if c[3].button("📨 Applied", key=f"applied-{jid}", disabled=blocked or status == "applied",
                   use_container_width=True):
        _set(t, jid, "applied", "marked applied in dashboard")
    with c[4].popover("More", use_container_width=True):
        new = st.selectbox("Set status", STATUSES, index=STATUSES.index(status), key=f"status-{jid}")
        if st.button("Update", key=f"update-{jid}") and new != status:
            _set(t, jid, new, "set in dashboard")

    if blocked:
        st.error("This company is on your exclusion list - it can't be approved or applied to.")
        return

    resume = Path(row["resume_path"]) if row["resume_path"] else None
    r1, r2 = st.columns([1, 2])
    if r1.button("📝 Tailor resume" if not resume else "📝 Re-tailor resume", key=f"tailor-{jid}",
                 disabled=analysis is None or not row["description"], use_container_width=True):
        _tailor(t, row, analysis)
        st.rerun()
    if resume and resume.exists():
        r2.download_button(f"⬇️ {resume.name}", resume.read_bytes(), file_name=resume.name,
                           mime="application/pdf", key=f"dl-{jid}")
    audit = st.session_state.get(f"audit-{jid}")
    if audit:
        st.warning("Guardrail corrections (AI tried to add things not in your profile):\n\n"
                   + "\n".join(f"- {a}" for a in audit))


def _set(t: Tracker, jid: int, status: str, reason: str = "") -> None:
    try:
        t.set_status(jid, status, reason)
    except BlockedCompanyError as e:
        st.error(str(e))
        return
    st.toast(f"#{jid} → {status}")
    st.rerun()


def _tailor(t: Tracker, row, analysis: dict) -> None:
    from career_assist.matcher import JDAnalysis
    from career_assist.tailor import write_tailored_resume

    with st.spinner("Tailoring resume (Gemini) and rendering PDF..."):
        pdf, audit = write_tailored_resume(
            load_profile(), row["description"], JDAnalysis.model_validate(analysis),
            {"job_id": row["id"], "score": row["score"], "url": row["url"]})
    t.set_resume(row["id"], str(pdf))
    st.session_state[f"audit-{row['id']}"] = audit


def _activity(t: Tracker) -> None:
    rows = t.recent_events(200)
    if not rows:
        st.info("No activity yet.")
        return
    st.dataframe(pd.DataFrame([dict(r) for r in rows]), hide_index=True, use_container_width=True)


def main() -> None:
    st.set_page_config(page_title="Career Assist", page_icon="🎯", layout="wide")
    settings = load_settings()
    t = open_tracker(settings)
    filters = _sidebar(t, settings)

    review, activity = st.tabs(["Review", "Activity"])
    with review:
        rows = t.jobs(limit=500, **filters)
        if not rows:
            other = ", ".join(f"{n} {s}" for s, n in t.stats().items() if s not in filters["status"])
            st.info("No jobs match these filters. "
                    + (f"Elsewhere in the tracker: {other} - change the Status filter to see them."
                       if other else "Run `python -m career_assist discover` and then score them."))
        else:
            st.caption(f"{len(rows)} jobs · click a row to open it")
            event = st.dataframe(
                _table(rows), hide_index=True, use_container_width=True, on_select="rerun",
                selection_mode="single-row", key="jobs-table", height=min(38 * len(rows) + 40, 420),
                column_config={"score": st.column_config.ProgressColumn("score", min_value=0, max_value=100,
                                                                        format="%d"),
                               "id": st.column_config.NumberColumn(width="small")})
            picked = event.selection.rows if event and event.selection else []
            row = rows[picked[0]] if picked and picked[0] < len(rows) else rows[0]
            st.divider()
            _details(t, row, settings)
    with activity:
        _activity(t)


if __name__ == "__main__":
    main()
