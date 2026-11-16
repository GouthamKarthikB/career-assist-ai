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
