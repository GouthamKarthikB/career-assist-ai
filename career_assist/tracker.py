"""SQLite application tracker: every discovered posting, its evaluation and its status history."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from .blocklist import Blocklist, normalize
from .config import PRIVATE
from .sources import JobPosting

DEFAULT_DB = PRIVATE / "tracker.db"

# new          discovered, waiting for description fetch and/or scoring
# shortlisted  scored APPLY - waiting for your review
# skipped      filtered out (pre-filter or score/salary), reason in status_reason
# blocked      blocklisted company - never apply / contact
# duplicate    same company + title already tracked from another source
# approved     approved (by you or the autopilot rule) - queued for applying
# needs_review the bot couldn't finish the application truthfully - see status_reason
# applied / interviewing / offer / rejected / withdrawn   - outcome tracking
STATUSES = ("new", "shortlisted", "skipped", "blocked", "duplicate", "approved", "needs_review",
            "applied", "interviewing", "offer", "rejected", "withdrawn")
ACTION_STATUSES = {"approved", "applied"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    url             TEXT NOT NULL,
    title           TEXT NOT NULL,
    company         TEXT NOT NULL,
    location        TEXT NOT NULL DEFAULT '',
    posted_at       TEXT NOT NULL DEFAULT '',
    salary_text     TEXT NOT NULL DEFAULT '',
    experience_text TEXT NOT NULL DEFAULT '',
    skills          TEXT NOT NULL DEFAULT '',
    description     TEXT,
    easy_apply      INTEGER,
    apply_url       TEXT NOT NULL DEFAULT '',
    extra_json      TEXT NOT NULL DEFAULT '{}',
    track           TEXT NOT NULL DEFAULT '',
    query           TEXT NOT NULL DEFAULT '',
    dedupe_key      TEXT NOT NULL DEFAULT '',
    duplicate_of    INTEGER,
    status          TEXT NOT NULL DEFAULT 'new',
    status_reason   TEXT NOT NULL DEFAULT '',
    score           INTEGER,
    verdict         TEXT,
    salary_ok       INTEGER,
    analysis_json   TEXT,
    notes           TEXT NOT NULL DEFAULT '',
    resume_path     TEXT NOT NULL DEFAULT '',
    discovered_at   TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs (status);
CREATE INDEX IF NOT EXISTS ix_jobs_dedupe ON jobs (dedupe_key);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id  INTEGER,
    kind    TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT '',
    at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_kind_at ON events (kind, at);

CREATE TABLE IF NOT EXISTS searches (
    source     TEXT NOT NULL,
    keywords   TEXT NOT NULL,
    location   TEXT NOT NULL,
    last_run   TEXT NOT NULL,
    last_found INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, keywords, location)
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def dedupe_key(company: str, title: str) -> str:
    return f"{normalize(company)}|{''.join(re.findall(r'[a-z0-9]+', title.lower()))}"


class BlockedCompanyError(RuntimeError):
    pass


class Tracker:
    def __init__(self, path: Path | str = DEFAULT_DB, blocklist: Blocklist | None = None):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        self._migrate()
        self.blocklist = blocklist or Blocklist([])

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}
        if "resume_path" not in cols:
            self.db.execute("ALTER TABLE jobs ADD COLUMN resume_path TEXT NOT NULL DEFAULT ''")
            self.db.commit()

    # ---- jobs -------------------------------------------------------------------------------
    def find(self, source: str, external_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM jobs WHERE source=? AND external_id=?",
                               (source, external_id)).fetchone()

    def get(self, job_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def add_posting(self, p: JobPosting, track: str = "", query: str = "",
                    status: str = "new", reason: str = "") -> tuple[int, bool]:
        """Insert a posting. Returns (job_id, created). Existing postings are left untouched."""
        if row := self.find(p.source, p.external_id):
            return row["id"], False
        key = dedupe_key(p.company, p.title)
        dup = None
        if status == "new":
            dup = self.db.execute("SELECT id FROM jobs WHERE dedupe_key=? AND status != 'duplicate' "
                                  "ORDER BY id LIMIT 1", (key,)).fetchone()
            if dup:
                status, reason = "duplicate", f"same company+title as job #{dup['id']}"
        now = _now()
        cur = self.db.execute(
            """INSERT INTO jobs (source, external_id, url, title, company, location, posted_at,
                   salary_text, experience_text, skills, description, easy_apply, apply_url, extra_json,
                   track, query, dedupe_key, duplicate_of, status, status_reason, discovered_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (p.source, p.external_id, p.url, p.title, p.company, p.location, p.posted_at,
             p.salary_text, p.experience_text, ", ".join(p.skills), p.description or None,
             None if p.easy_apply is None else int(p.easy_apply), p.apply_url, json.dumps(p.extra),
             track, query, key, dup["id"] if dup else None, status, reason, now, now))
        job_id = cur.lastrowid
        self._event(job_id, "discovered", f"{p.source}: {query}")
        if status != "new":
            self._event(job_id, f"status:{status}", reason)
        self.db.commit()
        return job_id, True

    def save_details(self, job_id: int, p: JobPosting) -> None:
        self.db.execute(
            """UPDATE jobs SET description=?, title=?, company=?, location=?, salary_text=?,
                   experience_text=?, skills=?, easy_apply=?, apply_url=?, extra_json=?, updated_at=?
               WHERE id=?""",
            (p.description or "", p.title, p.company, p.location, p.salary_text, p.experience_text,
             ", ".join(p.skills), None if p.easy_apply is None else int(p.easy_apply), p.apply_url,
             json.dumps(p.extra), _now(), job_id))
        self.db.commit()

    def set_status(self, job_id: int, status: str, reason: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown status '{status}' (use one of: {', '.join(STATUSES)})")
        row = self.get(job_id)
        if row is None:
            raise KeyError(f"no job #{job_id}")
        if status in ACTION_STATUSES:
            hit = self.blocklist.match(row["company"]) or next(iter(self.blocklist.scan_text(row["description"])), None)
            if hit:
                raise BlockedCompanyError(f"job #{job_id} ({row['company']}) matches blocklist entry '{hit}'")
        self.db.execute("UPDATE jobs SET status=?, status_reason=?, updated_at=? WHERE id=?",
                        (status, reason, _now(), job_id))
        self._event(job_id, f"status:{status}", reason)
        self.db.commit()

    def save_evaluation(self, job_id: int, *, status: str, reason: str, score: int | None,
                        verdict: str, salary_ok: bool | None, analysis: dict | None) -> None:
        self.db.execute(
            """UPDATE jobs SET status=?, status_reason=?, score=?, verdict=?, salary_ok=?,
                   analysis_json=?, updated_at=? WHERE id=?""",
            (status, reason, score, verdict, None if salary_ok is None else int(salary_ok),
             json.dumps(analysis) if analysis else None, _now(), job_id))
        self._event(job_id, "scored", f"{verdict} {score if score is not None else ''} {reason}".strip())
        self.db.commit()

    def needing_details(self, source: str | None = None, limit: int = 50) -> list[sqlite3.Row]:
        q = "SELECT * FROM jobs WHERE status='new' AND description IS NULL"
        args: list = []
        if source:
            q += " AND source=?"
            args.append(source)
        return self.db.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()

    def needing_score(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM jobs WHERE status='new' AND description IS NOT NULL AND description != '' "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def jobs(self, status: str | list[str] | None = None, source: str | None = None,
             min_score: int | None = None, track: str | None = None, text: str = "",
             limit: int = 50) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM jobs WHERE 1=1", []
        if isinstance(status, str):
            status = [status]
        if status:
            q += f" AND status IN ({','.join('?' * len(status))})"
            args += list(status)
        if source:
            q += " AND source=?"
            args.append(source)
        if min_score is not None:
            q += " AND score >= ?"
            args.append(min_score)
        if track:
            q += " AND track=?"
            args.append(track)
        if text.strip():
            q += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
            args += [f"%{text.strip()}%"] * 3
        q += " ORDER BY COALESCE(score, -1) DESC, id DESC LIMIT ?"
        return self.db.execute(q, (*args, limit)).fetchall()

    def set_notes(self, job_id: int, notes: str) -> None:
        self.db.execute("UPDATE jobs SET notes=?, updated_at=? WHERE id=?", (notes, _now(), job_id))
        self.db.commit()

    def set_resume(self, job_id: int, path: str) -> None:
        self.db.execute("UPDATE jobs SET resume_path=?, updated_at=? WHERE id=?", (path, _now(), job_id))
        self._event(job_id, "resume_tailored", path)
        self.db.commit()

    def set_easy_apply(self, job_id: int, value: bool) -> None:
        self.db.execute("UPDATE jobs SET easy_apply=?, updated_at=? WHERE id=?", (int(value), _now(), job_id))
        self.db.commit()

    def count_events(self, job_id: int, kind: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events WHERE job_id=? AND kind=?", (job_id, kind)).fetchone()[0]

    def recent_events(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT e.at, e.kind, e.detail, e.job_id, j.title, j.company FROM events e "
            "LEFT JOIN jobs j ON j.id = e.job_id ORDER BY e.id DESC LIMIT ?", (limit,)).fetchall()

    def stats(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in
                self.db.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status ORDER BY n DESC")}

    # ---- events & daily caps ----------------------------------------------------------------
    def _event(self, job_id: int | None, kind: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO events (job_id, kind, detail, at) VALUES (?,?,?,?)",
                        (job_id, kind, detail, _now()))

    def log_event(self, job_id: int | None, kind: str, detail: str = "") -> None:
        self._event(job_id, kind, detail)
        self.db.commit()

    def count_today(self, kind: str, today: date | None = None) -> int:
        """How many `kind` events happened today - used to enforce daily caps."""
        day = (today or date.today()).isoformat()
        return self.db.execute("SELECT COUNT(*) FROM events WHERE kind=? AND at >= ? AND at < ?",
                               (kind, day, day + "T99")).fetchone()[0]

    # ---- search rotation --------------------------------------------------------------------
    def last_searched(self, source: str, keywords: str, location: str) -> str:
        row = self.db.execute("SELECT last_run FROM searches WHERE source=? AND keywords=? AND location=?",
                              (source, keywords, location)).fetchone()
        return row["last_run"] if row else ""

    def record_search(self, source: str, keywords: str, location: str, found: int) -> None:
        self.db.execute(
            """INSERT INTO searches (source, keywords, location, last_run, last_found) VALUES (?,?,?,?,?)
               ON CONFLICT (source, keywords, location) DO UPDATE SET last_run=excluded.last_run,
               last_found=excluded.last_found""", (source, keywords, location, _now(), found))
        self.db.commit()
