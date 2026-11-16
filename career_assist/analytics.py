"""Pipeline analytics computed from the tracker (pure functions - used by the dashboard and the CLI)."""
from __future__ import annotations

from datetime import date, timedelta

from .tracker import Tracker

FUNNEL = ("discovered", "scored", "shortlisted (70+)", "approved", "applied")


def funnel(t: Tracker) -> list[tuple[str, int]]:
    q = lambda sql: t.db.execute(sql).fetchone()[0]  # noqa: E731
    return [
        ("discovered", q("SELECT COUNT(*) FROM jobs")),
        ("scored", q("SELECT COUNT(*) FROM jobs WHERE score IS NOT NULL")),
        ("shortlisted (70+)", q("SELECT COUNT(*) FROM jobs WHERE verdict = 'APPLY'")),
        ("approved", q("SELECT COUNT(DISTINCT job_id) FROM events WHERE kind = 'status:approved'")),
        ("applied", q("SELECT COUNT(*) FROM jobs WHERE status IN ('applied', 'interviewing', 'offer', 'rejected')")),
    ]


def applications_per_day(t: Tracker, days: int = 30, today: date | None = None) -> list[tuple[str, int]]:
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    rows = dict(t.db.execute(
        "SELECT substr(at, 1, 10) d, COUNT(DISTINCT job_id) FROM events WHERE kind = 'status:applied' "
        "AND at >= ? GROUP BY d", (start.isoformat(),)).fetchall())
    return [((start + timedelta(days=i)).isoformat(), rows.get((start + timedelta(days=i)).isoformat(), 0))
            for i in range(days)]


def score_histogram(t: Tracker) -> list[tuple[str, int]]:
    rows = dict(t.db.execute("SELECT MIN(score / 10, 9) b, COUNT(*) FROM jobs WHERE score IS NOT NULL "
                             "GROUP BY b").fetchall())
    return [(f"{b * 10}-{b * 10 + 9 if b < 9 else 100}", rows.get(b, 0)) for b in range(10)]


def applied_breakdown(t: Tracker) -> list[dict]:
    """How applications were made: platform and route (in-platform vs company site)."""
    rows = t.db.execute(
        "SELECT source, CASE WHEN easy_apply = 0 THEN 'company site' ELSE 'in-platform' END route, COUNT(*) n "
        "FROM jobs WHERE status IN ('applied', 'interviewing', 'offer', 'rejected') GROUP BY source, route "
        "ORDER BY n DESC").fetchall()
    return [dict(r) for r in rows]


def applied_jobs(t: Tracker, limit: int = 200) -> list[dict]:
    rows = t.db.execute(
        "SELECT j.id, j.title, j.company, j.source, j.score, j.url, "
        "(SELECT MAX(at) FROM events e WHERE e.job_id = j.id AND e.kind = 'status:applied') applied_at "
        "FROM jobs j WHERE j.status IN ('applied', 'interviewing', 'offer', 'rejected') "
        "ORDER BY applied_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def skip_reasons(t: Tracker, limit: int = 8) -> list[tuple[str, int]]:
    """Why listings were filtered out, grouped into readable buckets."""
    buckets = {"score below threshold": "score %<%", "title not related": "title not related%",
               "excluded title word": "title contains%", "salary below floor": "salary%",
               "experience gap": "needs %yrs%", "duplicate": None, "company-site / closed": "posting closed%",
               "other country": "role appears restricted%"}
    out = []
    for label, like in buckets.items():
        if like is None:
            n = t.db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'duplicate'").fetchone()[0]
        else:
            n = t.db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'skipped' AND status_reason LIKE ?",
                             (like,)).fetchone()[0]
        out.append((label, n))
    return sorted(out, key=lambda x: -x[1])[:limit]
