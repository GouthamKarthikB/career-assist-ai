"""Outreach: parsing people results, company check, honest drafts, exclusion list."""
from career_assist.blocklist import Blocklist
from career_assist.outreach import draft_messages, parse_people, works_at

RAW = [
    {"url": "https://www.linkedin.com/in/a", "lines": ["Asha Rao", "• 2nd", "Talent Acquisition at Acme Labs", "Bengaluru", "Connect"]},
    {"url": "https://www.linkedin.com/in/b", "lines": ["LinkedIn Member", "3rd+", "Recruiter"]},
    {"url": "https://www.linkedin.com/in/c", "lines": ["Ravi K (He/Him)", "1st", "Senior Software Engineer @ Acme Labs | Django"]},
]


def test_parse_people():
    people = parse_people(RAW)
    assert [p["name"] for p in people] == ["Asha Rao", "Ravi K"]
    assert people[0]["degree"] == "2nd" and people[0]["headline"] == "Talent Acquisition at Acme Labs"
    assert people[1]["degree"] == "1st" and people[1]["headline"].startswith("Senior Software Engineer")


def test_works_at_and_blocklist():
    assert works_at("Talent Acquisition at Acme Labs Pvt Ltd", "Acme Labs")
    assert not works_at("Recruiter at Initech", "Acme Labs")
    bl = Blocklist(["Globex"])
    assert bl.scan_text("Engineer at Globex | ex-Acme")


def test_draft_fallback_is_grounded():
    profile = {"name": "T U", "skills": {"Backend": ["Python", "Django"]}, "experience": [{"company": "Globex"}]}
    job = {"title": "Python Developer", "company": "Acme Labs"}
    d = draft_messages({"name": "Asha Rao", "headline": "", "kind": "recruiter"}, job, profile, use_llm=False)
    assert len(d.note) <= 200 and "Python Developer" in d.note and "Asha" in d.note
    assert "Globex" not in d.note + d.message           # never names the current employer
    assert "Python, Django" in d.message


def test_follow_up_messages_only_accepted_contacts():
    from career_assist.outreach import _follow_up, ensure_schema, settings_of
    from career_assist.sources import JobPosting
    from career_assist.tracker import Tracker
    t = Tracker(":memory:")
    ensure_schema(t)
    jid, _ = t.add_posting(JobPosting(source="linkedin", external_id="1", url="u", title="SDE", company="Acme",
                                      description="x"))
    for i, url in enumerate(["p/accepted", "p/pending"]):
        t.db.execute("INSERT INTO contacts (job_id, name, profile_url, status, message, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (jid, f"P{i}", url, "requested", "hi, referral?", "2026-01-01", "2026-01-01"))
    t.db.commit()
    sent = []

    def sender(page, c, msg):
        sent.append(c["profile_url"])
        return "messaged" if c["profile_url"] == "p/accepted" else "pending"
    cfg = {**settings_of({}), "delay_seconds": [0, 0]}
    _follow_up(t, None, cfg, Blocklist([]), {}, lambda *a: None, sender=sender)
    status = dict(t.db.execute("SELECT profile_url, status FROM contacts").fetchall())
    assert status == {"p/accepted": "messaged", "p/pending": "requested"} and len(sent) == 2
    _follow_up(t, None, cfg, Blocklist([]), {}, lambda *a: None, sender=sender)   # pending: not re-checked today
    assert len(sent) == 2
