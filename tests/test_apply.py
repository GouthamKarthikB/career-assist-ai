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
    assert a("How many years of total work experience do you have?") == "1"
    assert a("Do you have experience with Django?", options=["Yes", "No"], kind="radio") == "Yes"
    assert a("Do you have experience with Golang?", options=["Yes", "No"], kind="radio") == "No"
    assert a("Are you comfortable relocating to Pune?", options=["Yes", "No"]) == "Yes"
    assert a("Do you require visa sponsorship?", options=["Yes", "No"]) == "No"
    assert a("Are you okay with rotational shifts?", options=["Yes", "No"]) == "Yes"   # custom rule
    assert a("Have you completed your Bachelor's degree?", options=["Yes", "No"]) == "Yes"
    assert a("Describe your experience leading a 50-person team", required=True) is None
    assert a("Please enter your Annual Current CTC in INR:*", kind="number") == "960000"
    assert a("What type of Degree did you graduate from?*", options=["Select", "Diploma", "B.E / B.Tech", "M.Tech"]) == "B.E / B.Tech"
    assert a("Have you worked with Globex in the past ?*", options=["Yes", "No"], kind="radio") == "No"
    assert a("Have you worked with React in the past?", options=["Yes", "No"], kind="radio") == "Yes"
    assert a("Have you worked for X before?", options=["Yes", "No"], kind="radio") == "Yes"       # own employer
    assert a("Are you comfortable in travelling to Noida ?*", options=["Yes", "No"]) == "No"      # not your city
    assert a("Are you willing to relocate to Bengaluru?", options=["Yes", "No"]) == "Yes"         # alias
    assert a("Please select your citizenship status", options=["Citizen (India)", "Non-Citizen (India)"]) is None
    bands = ["Select an option", "0 to 200000 INR", "5,00,000 to 8,00,000 INR", "8,00,000 to 11,00,000 INR",
             "11,00,000 to 15,00,000 INR", "15,00,000 to 20,00,000 INR", "More than 20,00,000 INR"]
    assert a("Please enter your Annual Current CTC in INR:*", options=bands) == "8,00,000 to 11,00,000 INR"
    assert a("Please enter your Annual Expected CTC in INR:*", options=bands) == "15,00,000 to 20,00,000 INR"
    assert a("Expected CTC", options=["Below 10 LPA", "10-15 LPA", "15-20 LPA", "20+ LPA"]) == "15-20 LPA"
    assert a("Years of total experience", options=["0-1 years", "1-3 years", "3-5 years", "5+ years"]) == "1-3 years"
    assert a("What type of Degree did you graduate from?*", options=["Select an option", "UG", "PG", "Diploma"]) == "UG"
    assert a("If you are not an Immediate Joiner, What is your Notice Period (In days)?*") == "0"
    assert a("How many years of experience do you have in AI/ML Engineer?", kind="number") == "0"   # not in PROFILE
    assert a("How many years of experience do you have in Django Developer?", kind="number") == "1"
    assert "location_mismatch" in bank.flags                                   # set by the Noida question
    eeo = ("All applicants are invited to complete this section ... you consent to the information given below "
           "to be used for monitoring the effectiveness of equal opportunities policies.*")
    assert a(eeo, options=["Select an option", "Male", "Female", "I do not wish to answer"]) == "I do not wish to answer"
    assert a("Have you completed BE/B.tech?*", options=["Yes", "No"]) == "Yes"
    assert a("Enter your name") == "Test User"
    assert a("Location (City)*") == "Bangalore, Karnataka"
    assert a("Current location", options=["Bangalore, Tamil Nadu, India", "Bangalore, Karnataka, India"]) == "Bangalore, Karnataka, India"
    assert a("Company name") is None
    assert a("Postal Code *", required=True) is None                          # not in facts -> never invented
    assert a("What is your favourite colour?", required=True) is None
    assert "What is your favourite colour?" in bank.unanswered


def test_pick_option():
    assert pick_option(["Immediate", "0"], ["Select", "0-15 days", "1 month"]) == "0-15 days"
    assert pick_option("yes", ["Yes", "No"]) == "Yes"
    assert pick_option("Maybe", ["Yes", "No"]) is None


FAKE_EASY_APPLY = """
<html><body><main><h1>Python Developer</h1>
<button id="ea" aria-label="Easy Apply to Python Developer">Easy Apply</button></main>
<dialog id="dlg"><h2>Apply to Acme Labs</h2>
  <div class="step" id="s0">
    <label for="ph">Mobile phone number</label><input id="ph" required>
    <label for="em">Email address</label><input id="em" value="t@example.com">
    <button onclick="go(1)">Next</button>
  </div>
  <div class="step" id="s1" style="display:none">
    <label for="cv">Upload resume</label><input type="file" id="cv" accept=".pdf">
    <label for="yrs">How many years of experience do you have with Python?</label>
    <input id="yrs" type="number" required>
    <style>.sr{position:absolute;opacity:0;width:1px;height:1px;pointer-events:none}</style>
    <fieldset><legend>Are you comfortable relocating to Pune?*</legend>
      <input class="sr" type="radio" name="rel" id="r1" value="Yes"><label for="r1">Yes</label>
      <input class="sr" type="radio" name="rel" id="r2" value="No"><label for="r2">No</label></fieldset>
    <div><p>We must fill this position urgently. Can you start immediately?*</p>
      <fieldset role="radiogroup">
        <div><div><input id="i1" class="sr" aria-label="We must fill this position urgently. Can you start immediately?"
              type="radio" name="imm"><label for="i1" style="display:inline-block;width:16px;height:16px;border:1px solid"></label></div>
             <div><p>Yes</p></div></div>
        <div><div><input id="i2" class="sr" aria-label="We must fill this position urgently. Can you start immediately?"
              type="radio" name="imm"><label for="i2" style="display:inline-block;width:16px;height:16px;border:1px solid"></label></div>
             <div><p>No</p></div></div>
      </fieldset></div>
    <label for="np">Notice period</label>
    <select id="np" required><option value="">Select an option</option><option>Immediate</option><option>30 days</option></select>
    QUESTION_SLOT
    <button onclick="check()">Review</button>
  </div>
  <div class="step" id="s2" style="display:none">
    <input type="checkbox" id="fol" checked><label for="fol">Follow Acme Labs to stay up to date</label>
    <button onclick="submitApp()">Submit application</button>
  </div>
  <button aria-label="Dismiss" onclick="document.getElementById('dlg').close()">x</button>
</dialog>
<div id="sent" style="display:none">Your application was sent to Acme Labs</div>
<script>
  window.submitted = null;
  document.getElementById('ea').onclick = () => document.getElementById('dlg').showModal();
  function go(n){ document.querySelectorAll('.step').forEach((s,i)=> s.style.display = i===n ? 'block':'none'); }
  function check(){ if (!document.getElementById('cv').files.length || !r1.checked || !i1.checked) return; go(2); }
  function submitApp(){
    window.submitted = {phone: ph.value, yrs: yrs.value, rel: r1.checked, imm: i1.checked, np: np.value,
                        follow: fol.checked, cv: cv.files[0] && cv.files[0].name};
    document.getElementById('dlg').close(); document.getElementById('sent').style.display='block';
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
    assert got == {"phone": "9876543210", "yrs": "1", "rel": True, "imm": True, "np": "Immediate",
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


def test_blocking_questions():
    from career_assist.apply.linkedin import _blocking_questions
    text = "Work authorization\nI declare the above is true.*\nConfirmed\nThis field is required\nNotice (days)*\nInvalid input\nNext"
    assert _blocking_questions(text) == ["Confirmed (This field is required)", "Notice (days)* (Invalid input)"]


TERMS_PAGE = """
<form id="f">
  <label><input type="checkbox" id="t" required> I agree with the terms and conditions</label>
</form>
<div id="m" style="display:none"><p>Terms ...</p><button type="button" id="ok">AGREE</button></div>
<script>
  const box = document.getElementById('t');
  box.addEventListener('click', e => {              // ticks only after AGREE in the popup
    if (!box.dataset.agreed) { e.preventDefault(); document.getElementById('m').style.display = 'block'; }
  });
  document.getElementById('ok').onclick = () => {
    box.dataset.agreed = '1'; box.checked = true; document.getElementById('m').style.display = 'none';
  };
</script>
"""


def test_consent_checkbox_with_terms_popup(browser, bank):
    from career_assist.apply.form import fill_form
    page = browser.new_page()
    page.set_content(TERMS_PAGE)
    assert fill_form(page.locator("#f"), bank) == []
    assert page.locator("#t").is_checked()


ENQUIRY_PAGE = """
<form><input placeholder="Name" required><input placeholder="Email" type="email" required>
<input placeholder="Phone"><textarea placeholder="Message"></textarea>
<button type="submit">Send Enquiry</button></form>
"""


def test_company_link_to_enquiry_form_is_not_filled(browser, bank, tmp_path):
    from career_assist.apply.company import apply_company
    page = browser.new_page()
    page.route("https://corp.example/**", lambda route: route.fulfill(body=ENQUIRY_PAGE, content_type="text/html"))
    job = {"id": 7, "apply_url": "https://corp.example/contact", "source": "naukri"}
    r = apply_company(page, job, None, bank, True, tmp_path)
    assert r.outcome == "needs_review" and "enquiry" in r.detail
    assert page.locator("input[type=email]").input_value() == ""


UNLINKED_LABELS = """
<form id="f"><h3>Basic information</h3>
  <div><label>Full Name</label><input placeholder="Jane Doe" required></div>
  <div><label>Email Address</label><input type="email" placeholder="jane@example.com" required></div>
  <div><label>Skills / Tech Stack</label><input placeholder="React, Node.js, PostgreSQL, Figma..." required></div>
</form>
"""


def test_labels_above_fields_beat_placeholders(browser, bank):
    from career_assist.apply.form import _COLLECT_JS
    page = browser.new_page()
    page.set_content(UNLINKED_LABELS)
    labels = [f["label"] for f in page.locator("#f").evaluate(_COLLECT_JS, "t_")]
    assert labels == ["Full Name", "Email Address", "Skills / Tech Stack"]


def test_company_closed_posting(browser, bank, tmp_path):
    from career_assist.apply.company import apply_company
    page = browser.new_page()
    page.route("https://jobs.example/**", lambda route: route.fulfill(
        body="<h1>Position no longer available</h1><a href='/'>Back to careers</a>", content_type="text/html"))
    r = apply_company(page, {"id": 8, "apply_url": "https://jobs.example/j/1", "source": "naukri"}, None, bank, True, tmp_path)
    assert r.outcome == "closed"


BOARD_PAGE = """
<div id="job"><h1>AI Engineer</h1><button id="apply">Apply</button></div>
<div id="screen" style="display:none">
  <p>Before you submit your application, tell the recruiter more about yourself</p>
  <form onsubmit="return false">
    <p>1. What is your notice period? (in days)*</p><textarea id="q1"></textarea>
    <button type="button" id="send">Submit</button>
  </form>
  <div class="similar"><span>Other job</span><button onclick="window.wrong=1">Apply</button></div>
</div>
<div id="done" style="display:none">Your application has been submitted successfully!</div>
<script>
  document.getElementById('apply').onclick = () => {
    document.getElementById('job').style.display = 'none';
    document.getElementById('screen').style.display = 'block'; };
  document.getElementById('send').onclick = () => {
    if (!document.getElementById('q1').value) return;
    document.getElementById('screen').style.display = 'none';
    document.getElementById('done').style.display = 'block'; };
</script>
"""


def test_board_full_page_screening_form(browser, bank, tmp_path):
    from career_assist.apply.boards import apply_board
    page = browser.new_page()
    page.route("https://board.example/**", lambda route: route.fulfill(body=BOARD_PAGE, content_type="text/html"))
    r = apply_board(page, {"id": 9, "url": "https://board.example/j/9"}, None, bank, True, tmp_path, "hirist")
    assert r.outcome == "applied", r
    assert not page.evaluate("window.wrong")


TERMS_DIV_PAGE = """
<form id="f"><label><input type="checkbox" id="t" required> I agree with the terms and conditions</label></form>
<div id="m" style="display:none;position:fixed;top:0;left:0;right:0;height:300px;overflow-y:auto">
  <div style="height:2000px">Terms ...</div><div id="ok" class="btn">AGREE</div></div>
<script>
  const box = document.getElementById('t'), m = document.getElementById('m');
  box.addEventListener('click', e => { if (!box.dataset.agreed) { e.preventDefault(); m.style.display = 'block'; } });
  document.getElementById('ok').onclick = () => {
    if (m.scrollTop + m.clientHeight < m.scrollHeight - 5) return;      // must read to the end
    box.dataset.agreed = '1'; box.checked = true; m.style.display = 'none'; };
</script>
"""


def test_consent_popup_with_div_agree_after_scrolling(browser, bank):
    from career_assist.apply.form import fill_form
    page = browser.new_page()
    page.set_content(TERMS_DIV_PAGE)
    assert fill_form(page.locator("#f"), bank) == []
    assert page.locator("#t").is_checked()


CAREERS_LIST = """
<h1>Careers</h1>
<div class="card"><h3>Backend Developer Intern</h3><p>Remote. Build APIs and services.</p>
  <button onclick="open_('intern')">Apply</button></div>
<div class="card"><h3>Agentic AI Engineer</h3><p>Remote. Design multi-agent systems.</p>
  <button onclick="open_('ai')">Apply</button></div>
<form id="f" style="display:none"><h2 id="h"></h2>
  <input placeholder="Name"><input placeholder="Email" type="email"><input placeholder="Phone">
  <button type="submit">Submit</button></form>
<script>function open_(w){ window.opened = w; document.getElementById('h').innerText = 'Apply - ' + w;
  document.getElementById('f').style.display = 'block'; }</script>
"""


def test_company_careers_list_picks_this_jobs_apply_button(browser, bank, tmp_path):
    from career_assist.apply.company import apply_company
    page = browser.new_page()
    page.route("https://careers.example/**", lambda route: route.fulfill(body=CAREERS_LIST, content_type="text/html"))
    job = {"id": 10, "apply_url": "https://careers.example/", "source": "naukri", "title": "Agentic AI Engineer"}
    apply_company(page, job, None, bank, False, tmp_path)
    assert page.evaluate("window.opened") == "ai"
    page2 = browser.new_page()
    page2.route("https://careers.example/**", lambda route: route.fulfill(body=CAREERS_LIST, content_type="text/html"))
    other = {**job, "id": 11, "title": "Data Engineer"}
    r = apply_company(page2, other, None, bank, False, tmp_path)
    assert r.outcome == "needs_review" and "which Apply button" in r.detail
    assert page2.evaluate("window.opened") is None


def test_employer_questions_and_contact_fields(bank):
    yn = ["Yes", "No"]
    ask = lambda label, kind="radio", opts=yn: bank.answer(Question(label=label, kind=kind, options=opts, required=True))
    assert ask("Have you previously been employed by HP? If you are currently employed by HP, use the internal site.") == "No"
    assert ask("Are you a current or former employee of Initech?", "select") == "No"
    assert ask("What was your HP email address?", "text", []) is None
    assert ask("Phone Extension", "text", []) is None
    assert ask("Phone Device Type", "select", ["Landline", "Mobile"]) == "Mobile"


def test_career_site_jobs_go_to_company_applier(tmp_path, monkeypatch):
    from career_assist.apply import ApplyResult
    monkeypatch.setattr("career_assist.answers.PENDING_FILE", tmp_path / "pending.yaml")
    t = Tracker(":memory:")
    jid, _ = t.add_posting(JobPosting(source="careers", external_id="c1", url="u", title="Software Engineer",
                                      company="Acme", description="Python role", easy_apply=True))
    t.save_evaluation(jid, status="shortlisted", reason="", score=90, verdict="APPLY", salary_ok=True, analysis=None)
    t.set_status(jid, "approved")
    seen = []

    class Ctx:
        pages = [object()]
    settings = {**SETTINGS, "apply": {**SETTINGS["apply"], "sources": ["careers"], "company_sites": True}}
    res = run_apply(t, PROFILE, settings, submit=True, context=Ctx(), sleep=lambda s: None, log=lambda *a: None,
              appliers={"company": lambda *a: seen.append("company") or ApplyResult("applied", "ok")})
    assert seen == ["company"], res
    assert t.get(jid)["status"] == "applied", (t.get(jid)["status"], t.get(jid)["notes"])


def test_address_city_and_accented_state():
    b = AnswerBank(PROFILE, SETTINGS, answers={"facts": {"address": "1 Main Rd", "state": "Karnataka"}}, use_llm=False)
    ask = lambda label: b.answer(Question(label=label, kind="text", required=False))   # noqa: E731
    assert ask("Address Line 1") == "1 Main Rd"
    assert ask("Address Line 2") is None and ask("Address Line 3") is None     # never repeat the address
    assert ask("City") == "Bangalore"                                          # a plain City box: city only
    assert pick_option("Karnataka", ["Kerala", "Karnātaka", "Goa"]) == "Karnātaka"


def test_short_answers_never_match_a_word_prefix():
    opts = ["Below Upper-Secondary Education (ISCED 0-2)", "Upper-Secondary Education",
            "Bachelor's Degree or Equivalent (ISCED 6)", "Master's Degree or Equivalent"]
    assert pick_option(["B.E", "BE", "Bachelor of Engineering", "Bachelor's", "Bachelor"], opts) == opts[2]
    assert pick_option("Immediate", ["Immediately", "30 days"]) == "Immediately"


def test_account_only_portals_leave_the_queue():
    from career_assist.autopilot import park_account_only
    t = Tracker(":memory:")
    ids = {}
    for name, url in [("g", "https://www.google.com/about/careers/applications/jobs/results/1"),
                      ("wd", "https://acme.wd5.myworkdayjobs.com/en-US/X/job/1"), ("gh", "https://boards.greenhouse.io/acme/jobs/1")]:
        jid, _ = t.add_posting(JobPosting(source="careers", external_id=name, url=url, title="SDE", company=name.upper(),
                                          description="x"))
        t.set_status(jid, "approved")
        ids[name] = jid
    assert park_account_only(t, portal_accounts=True) == 1
    assert t.get(ids["g"])["status"] == "needs_review" and "google" in t.get(ids["g"])["status_reason"]
    assert t.get(ids["wd"])["status"] == "approved" and t.get(ids["gh"])["status"] == "approved"
