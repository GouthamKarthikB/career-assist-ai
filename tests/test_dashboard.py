"""Dashboard smoke tests using Streamlit's headless AppTest (no browser, no API calls)."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from career_assist.sources import JobPosting
from career_assist.tracker import Tracker

APP = str(Path(__file__).resolve().parent.parent / "career_assist" / "dashboard.py")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    t = Tracker(path)
    jid, _ = t.add_posting(JobPosting(source="linkedin", external_id="1", url="https://example.com/1",
                                      title="Python Developer", company="Acme Labs", location="Bengaluru",
                                      description="Build Django APIs."))
    t.save_evaluation(jid, status="shortlisted", reason="score 82", score=82, verdict="APPLY", salary_ok=True,
                      analysis={"job_title": "Python Developer", "company": "Acme Labs", "min_years_experience": 1,
                                "matched_required": ["Python", "Django"], "missing_required": ["Kafka"],
                                "matched_nice": [], "summary": "Backend role."})
    t.close()
    monkeypatch.setenv("CAREER_ASSIST_DB", str(path))
    return path


def test_dashboard_renders_and_approves(db):
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("Python Developer" in s.value for s in at.subheader)
    approve = next(b for b in at.button if b.key == "approve-1")
    approve.click().run()
    assert not at.exception
    assert Tracker(db).get(1)["status"] == "approved"


def test_dashboard_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("CAREER_ASSIST_DB", str(tmp_path / "empty.db"))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("No jobs match" in i.value for i in at.info)


def test_analytics_tab_renders(db):
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any(m.label == "Discovered" for m in at.metric)
