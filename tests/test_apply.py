"""Answer bank rules, the generic form filler and the Easy Apply flow against a local fake page."""
from pathlib import Path

import pytest

from career_assist.answers import AnswerBank, Question, pick_option
from career_assist.autopilot import auto_approve, run_apply
from career_assist.sources import JobPosting
from career_assist.tracker import Tracker

PROFILE = {
    "name": "Test User",
    "contact": {"email": "t@example.com", "phone": "+91 98765 43210", "location": "Bangalore, India"},
    "summary": "Developer using Python and Django.",
    "skills": {"Backend": ["Python", "Django", "REST APIs"], "Frontend": ["React"]},
    "experience": [{"company": "X", "title": "SDE", "start": "2025-05", "end": "2026-11", "bullets": ["Built APIs."]}],
    "education": [{"degree": "B.E.", "institution": "Y"}],
}
SETTINGS = {"candidate": {"current_ctc_lpa": 9.6, "expected_ctc_lpa": 15, "notice_period": "Immediate"},
            "search": {"locations": ["Bangalore", "Remote", "Pune"]},
            "limits": {"applications_per_day": 2},
            "apply": {"auto_approve_min_score": 75, "delay_seconds": [0, 0], "tailor_resume": False},
            "blocklist": {"companies": ["Globex"]}}


@pytest.fixture
def bank():
    return AnswerBank(PROFILE, SETTINGS, answers={"custom": [{"match": "shift", "answer": "Yes"}]}, use_llm=False)


def test_answer_rules(bank):
    a = lambda label, **kw: bank.answer(Question(label=label, **kw))  # noqa: E731
    assert a("First name") == "Test" and a("Last name") == "User"
    assert a("Mobile phone number") == "9876543210"
    assert a("Current CTC (in LPA)") == "9.6"
    assert a("What is your current CTC?", kind="number") == "960000"
    assert a("Expected CTC in lakhs") == "15"
    assert a("Notice period", options=["Select an option", "Immediate", "30 days"]) == "Immediate"
    assert a("Notice period (days)", kind="number") == "0"
    assert a("How many years of experience do you have with Python?", kind="number") == "1"
    assert a("How many years of experience do you have with Kubernetes?", kind="number") == "0"
    assert a("How many years of total work experience do you have?") == "1.5"
    assert a("Do you have experience with Django?", options=["Yes", "No"], kind="radio") == "Yes"
    assert a("Do you have experience with Golang?", options=["Yes", "No"], kind="radio") == "No"
    assert a("Are you comfortable relocating to Pune?", options=["Yes", "No"]) == "Yes"
    assert a("Do you require visa sponsorship?", options=["Yes", "No"]) == "No"
    assert a("Are you okay with rotational shifts?", options=["Yes", "No"]) == "Yes"   # custom rule
    assert a("Have you completed your Bachelor's degree?", options=["Yes", "No"]) == "Yes"
    assert a("Describe your experience leading a 50-person team", required=True) is None
    assert a("What is your favourite colour?", required=True) is None
    assert "What is your favourite colour?" in bank.unanswered


def test_pick_option():
    assert pick_option(["Immediate", "0"], ["Select", "0-15 days", "1 month"]) == "0-15 days"
    assert pick_option("yes", ["Yes", "No"]) == "Yes"
    assert pick_option("Maybe", ["Yes", "No"]) is None


FAKE_EASY_APPLY = """
<html><body><main><h1>Python Developer</h1>
<button id="ea" aria-label="Easy Apply to Python Developer">Easy Apply</button></main>
<div role="dialog" id="dlg" style="display:none">
  <div class="step" id="s0">
    <label for="ph">Mobile phone number</label><input id="ph" required>
    <label for="em">Email address</label><input id="em" value="t@example.com">
    <button onclick="go(1)">Next</button>
  </div>
  <div class="step" id="s1" style="display:none">
    <label for="cv">Upload resume</label><input type="file" id="cv" accept=".pdf">
    <label for="yrs">How many years of experience do you have with Python?</label>
    <input id="yrs" type="number" required>
    <fieldset><legend>Are you comfortable relocating to Pune?</legend>
      <input type="radio" name="rel" id="r1" value="Yes" required><label for="r1">Yes</label>
      <input type="radio" name="rel" id="r2" value="No"><label for="r2">No</label></fieldset>
    <label for="np">Notice period</label>
    <select id="np" required><option value="">Select an option</option><option>Immediate</option><option>30 days</option></select>
    QUESTION_SLOT
    <button onclick="check()">Review</button>
  </div>
  <div class="step" id="s2" style="display:none">
    <input type="checkbox" id="fol" checked><label for="fol">Follow Acme Labs to stay up to date</label>
    <button onclick="submitApp()">Submit application</button>
  </div>
  <button aria-label="Dismiss" onclick="document.getElementById('dlg').style.display='none'">x</button>
</div>
<div id="sent" style="display:none">Your application was sent to Acme Labs</div>
<script>
  window.submitted = null;
  document.getElementById('ea').onclick = () => document.getElementById('dlg').style.display = 'block';
  function go(n){ document.querySelectorAll('.step').forEach((s,i)=> s.style.display = i===n ? 'block':'none'); }
  function check(){ if (!document.getElementById('cv').files.length) return; go(2); }
  function submitApp(){
    window.submitted = {phone: ph.value, yrs: yrs.value, rel: r1.checked, np: np.value,
                        follow: fol.checked, cv: cv.files[0] && cv.files[0].name};
    document.getElementById('dlg').style.display='none'; document.getElementById('sent').style.display='block';
  }
</script></body></html>
"""


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _page(browser, html):
    page = browser.new_page()
    page.route("https://www.linkedin.com/**", lambda route: route.fulfill(body=html, content_type="text/html"))
    return page


def _job():
    return {"id": 1, "external_id": "123", "url": "https://www.linkedin.com/jobs/view/123/"}


def test_easy_apply_submits(browser, bank, tmp_path):
    from career_assist.apply.linkedin import apply_linkedin
    pdf = tmp_path / "Test_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    page = _page(browser, FAKE_EASY_APPLY.replace("QUESTION_SLOT", ""))
    r = apply_linkedin(page, _job(), str(pdf), bank, submit=True, shots=tmp_path)
    assert r.outcome == "applied", r
    got = page.evaluate("window.submitted")
    assert got == {"phone": "9876543210", "yrs": "1", "rel": True, "np": "Immediate",
                   "follow": False, "cv": "Test_Resume.pdf"}


def test_easy_apply_dry_run_does_not_submit(browser, bank, tmp_path):
    from career_assist.apply.linkedin import apply_linkedin
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF")
    page = _page(browser, FAKE_EASY_APPLY.replace("QUESTION_SLOT", ""))
    r = apply_linkedin(page, _job(), str(pdf), bank, submit=False, shots=tmp_path)
    assert r.outcome == "dry_run" and Path(r.screenshot).exists()
    assert page.evaluate("window.submitted") is None


def test_easy_apply_unknown_question_goes_to_review(browser, bank, tmp_path):
    from career_assist.apply.linkedin import apply_linkedin
    slot = '<label for="q">Describe your experience leading a 50-person team</label><input id="q" required>'
    page = _page(browser, FAKE_EASY_APPLY.replace("QUESTION_SLOT", slot))
    r = apply_linkedin(page, _job(), None, bank, submit=True, shots=tmp_path)
    assert r.outcome == "needs_review"
    assert any("50-person team" in q for q in r.questions)
    assert page.evaluate("window.submitted") is None


def test_run_apply_caps_blocklist_and_statuses(tmp_path, monkeypatch):
    import career_assist.autopilot as ap
    from career_assist.apply import ApplyResult
    monkeypatch.setattr(ap, "OUTPUT", tmp_path)
    monkeypatch.setattr("career_assist.answers.PENDING_FILE", tmp_path / "pending.yaml")
    t = Tracker(":memory:")
    ids = []
    for i, company in enumerate(["Acme", "Globex", "Initech", "Umbrella", "Hooli"]):
        jid, _ = t.add_posting(JobPosting(source="linkedin", external_id=str(i), url="u", title=f"Python Dev {i}",
                                          company=company, description="Django role", easy_apply=True))
        t.save_evaluation(jid, status="shortlisted", reason="", score=90 - i, verdict="APPLY", salary_ok=True,
                          analysis=None)
        ids.append(jid)
    t.save_evaluation(ids[4], status="shortlisted", reason="", score=60, verdict="APPLY", salary_ok=True, analysis=None)
    assert auto_approve(t, SETTINGS) == 3          # Globex blocked by the guard, Hooli below 75
    assert t.get(ids[1])["status"] == "blocked"

    outcomes = iter([ApplyResult("applied", "ok"), ApplyResult("needs_review", "q", questions=["Why us?"])])
    calls = []

    def fake(page, row, resume, bank, submit, shots):
        calls.append(row["company"])
        return next(outcomes)

    class Ctx:
        pages = [object()]
    res = run_apply(t, PROFILE, SETTINGS, submit=True, context=Ctx(), appliers={"linkedin": fake},
                    sleep=lambda s: None, log=lambda *a: None)
    assert calls == ["Acme", "Initech"]            # cap = 2, highest score first, blocked never attempted
    assert t.get(ids[0])["status"] == "applied" and t.get(ids[2])["status"] == "needs_review"
    assert t.count_today("status:applied") == 1
    assert "Why us?" in (tmp_path / "pending.yaml").read_text()
    res2 = run_apply(t, PROFILE, SETTINGS, submit=True, context=Ctx(),
                     appliers={"linkedin": lambda *a: ApplyResult("applied", "ok")}, sleep=lambda s: None,
                     log=lambda *a: None)
    assert len(res2["applied"]) == 1 and res2["cap_left"] == 1     # Umbrella; then the cap of 2 is reached
    assert res["mode"] == "submit"
