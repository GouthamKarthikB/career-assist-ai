"""Offline tests for listing parsers, pre-filters, discovery orchestration and the tracker."""
from datetime import date

import pytest

from career_assist.blocklist import Blocklist
from career_assist.discover import build_queries, prefilter, run_discovery
from career_assist.sources import JobPosting, experience_min_years, html_to_text, salary_max_lpa
from career_assist.sources import linkedin, naukri
from career_assist.tracker import BlockedCompanyError, Tracker

LI_SEARCH = """
<li><div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:4000000001">
  <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/python-developer-at-acme-labs-4000000001?position=1">
    <span class="sr-only">Python Developer</span></a>
  <div class="base-search-card__info">
    <h3 class="base-search-card__title"> Python Developer </h3>
    <h4 class="base-search-card__subtitle"><a class="hidden-nested-link">Acme Labs</a></h4>
    <div class="base-search-card__metadata">
      <span class="job-search-card__location">Bengaluru, Karnataka, India</span>
      <span class="job-search-card__salary-info">&#8377;1,200,000.00/yr - &#8377;1,800,000.00/yr</span>
      <time class="job-search-card__listdate" datetime="2026-11-12">2 days ago</time>
    </div></div></div></li>
<li><div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:4000000002">
  <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/x-4000000002"></a>
  <h3 class="base-search-card__title">React Developer</h3>
  <h4 class="base-search-card__subtitle">Initech</h4>
  <span class="job-search-card__location">Pune, Maharashtra, India</span></div></li>
"""

LI_DETAIL = """
<h2 class="top-card-layout__title topcard__title">Python Developer</h2>
<a class="topcard__org-name-link">Acme Labs</a>
<span class="topcard__flavor topcard__flavor--bullet">Bengaluru, Karnataka, India</span>
<span class="num-applicants__caption topcard__flavor--bullet">57 applicants</span>
<button data-tracking-control-name="public_jobs_apply-link-onsite">Easy Apply</button>
<div class="description__text description__text--rich"><section class="show-more-less-html">
  <div class="show-more-less-html__markup"><p><strong>About</strong> the role</p>
  <ul><li>Build APIs with <b>Django</b></li><li>Work with React</li></ul></div>
  <button class="show-more-less-html__button">Show more</button></section></div>
<ul><li><h3 class="description__job-criteria-subheader">Seniority level</h3>
<span class="description__job-criteria-text">Associate</span></li></ul>
"""


def test_html_to_text():
    assert html_to_text("<p><b>Hi</b> there</p><ul><li>a</li><li>b</li></ul><button>x</button>") == "Hi there\n- a\n- b"


def test_linkedin_parse_search_and_detail():
    jobs = linkedin.parse_search(LI_SEARCH)
    assert [j.external_id for j in jobs] == ["4000000001", "4000000002"]
    j = jobs[0]
    assert (j.title, j.company, j.location, j.posted_at) == (
        "Python Developer", "Acme Labs", "Bengaluru, Karnataka, India", "2026-11-12")
    assert j.url == "https://www.linkedin.com/jobs/view/4000000001/"
    assert salary_max_lpa(j.salary_text) == 18
    linkedin.parse_detail(LI_DETAIL, j)
    assert j.description == "About the role\n- Build APIs with Django\n- Work with React"
    assert j.easy_apply is True
    assert j.extra == {"applicants": "57 applicants", "seniority_level": "Associate"}
    offsite = '<a data-tracking-control-name="public_jobs_apply-link-offsite_contextual-sign-in-modal_join-link">'
    assert linkedin.parse_detail(offsite, _p()).easy_apply is False


def test_linkedin_search_url():
    url = linkedin.search_url("AI Engineer", "Remote", 10, 1, [2, 3])
    assert "location=India" in url and "f_WT=2" in url and "f_TPR=r86400" in url and "start=10" in url
    assert "Bengaluru" in linkedin.search_url("x", "Bangalore")


NK_SEARCH = {"jobDetails": [
    {"jobId": "131124000001", "title": "Django Developer", "companyName": "Acme Labs",
     "jdURL": "/job-listings-django-developer-acme-labs-bengaluru-1-to-4-years-131124000001",
     "placeholders": [{"type": "experience", "label": "1-4 Yrs"}, {"type": "salary", "label": "12-20 Lacs PA"},
                      {"type": "location", "label": "Bengaluru"}],
     "tagsAndSkills": "Python,Django,REST", "footerPlaceholderLabel": "1 Day Ago"},
    {"title": "no id"},
]}
NK_DETAIL = {"jobDetails": {"description": "<p>We need <b>Django</b> skills.</p>",
                            "applyRedirectUrl": "https://careers.example.com/apply/1",
                            "keySkills": {"preferred": [{"label": "Django"}], "other": [{"label": "AWS"}]}}}


def test_naukri_parsers():
    jobs = naukri.parse_search_json(NK_SEARCH)
    assert len(jobs) == 1
    j = jobs[0]
    assert j.url.startswith("https://www.naukri.com/job-listings-")
    assert (j.experience_text, j.salary_text, j.location) == ("1-4 Yrs", "12-20 Lacs PA", "Bengaluru")
    assert j.skills == ["Python", "Django", "REST"]
    naukri.parse_detail_json(NK_DETAIL, j)
    assert j.description == "We need Django skills.\n\nKey skills: Django, AWS"
    assert j.easy_apply is False and j.apply_url.endswith("/apply/1")
    assert j.skills == ["Django", "AWS"]
    assert naukri.search_url("AI/ML Engineer", "Bangalore", 1, 1, 3).startswith(
        "https://www.naukri.com/ai-ml-engineer-jobs-in-bangalore-2?")
    remote = naukri.search_url("AI Engineer", "Remote")
    assert remote.startswith("https://www.naukri.com/ai-engineer-jobs-in-remote?") and "l=remote" in remote


def test_salary_and_experience_parsing():
    assert salary_max_lpa("12-20 Lacs PA") == 20
    assert salary_max_lpa("Not disclosed") is None
    assert salary_max_lpa("15 LPA") == 15
    assert salary_max_lpa("₹50,000/month") is None
    assert experience_min_years("3-6 Yrs") == 3
    assert experience_min_years("5+ years") == 5
    assert experience_min_years("") is None


SETTINGS = {
    "search": {"tracks": {"ai": ["AI Engineer"], "backend": ["Django Developer"],
                          "fullstack": ["React Developer"]},
               "locations": ["Bangalore", "Remote"], "max_experience_gap": 1.5},
    "salary": {"min_lpa": 15},
    "blocklist": {"companies": ["Globex Private Limited"]},
}
PROFILE = {"experience": [{"start": "2025-05", "end": "2026-11"}]}


def _p(**kw):
    base = dict(source="naukri", external_id="1", url="u", title="Python Developer", company="Acme")
    base.update(kw)
    return JobPosting(**base)


def test_prefilter():
    bl = Blocklist.from_settings(SETTINGS)
    assert prefilter(_p(), bl, SETTINGS, 1.5) == ("new", "")
    assert prefilter(_p(company="GLOBEX Pvt Ltd"), bl, SETTINGS, 1.5)[0] == "blocked"
    assert prefilter(_p(title="Lead Python Developer"), bl, SETTINGS, 1.5)[0] == "skipped"
    assert prefilter(_p(title="Python Developer (Leadership team)"), bl, SETTINGS, 1.5)[0] == "new"
    assert prefilter(_p(salary_text="6-10 Lacs PA"), bl, SETTINGS, 1.5)[0] == "skipped"
    assert prefilter(_p(experience_text="5-8 Yrs"), bl, SETTINGS, 1.5)[0] == "skipped"
    assert prefilter(_p(experience_text="3-5 Yrs"), bl, SETTINGS, 1.5)[0] == "new"


def test_title_relevance():
    bl = Blocklist([])
    for title in ("Software Engineer : AI", "AI/ML Engineer", "Data Scientist", "LLMOps Engineer",
                  "Django Developer", "React Native Developer", "Full Stack Developer", "Front End Engineer",
                  "Software Development Engineer", "Software Engineer", "SDE 2"):
        assert prefilter(_p(title=title), bl, SETTINGS, 1.5)[0] == "new", title
    assert prefilter(_p(title="Associate Sales Representative (Full Time)"), bl, SETTINGS, 1.5)[0] == "skipped"
    for title in ("Counsellor", "Instrumentation Engineer", "Business Development Executive",
                  "Distinguished Engineer", "Site Reliability Engineer",
                  "Associate Developer (Full Time)"):
        assert prefilter(_p(title=title), bl, SETTINGS, 1.5) == ("skipped", "title not related to your tracks"), title
    for title in ("PHP Laravel Developer", "Application Developer - Microsoft .NET Stack", "Salesforce and AI Developer"):
        assert prefilter(_p(title=title), bl, SETTINGS, 1.5)[0] == "skipped", title   # stack outside the profile
    assert prefilter(_p(title="Counsellor"), bl, {**SETTINGS, "search": {**SETTINGS["search"],
                     "require_relevant_title": False}}, 1.5)[0] == "new"


def test_build_queries():
    qs = build_queries(SETTINGS)
    assert len(qs) == 6 and {q.location for q in qs} == {"Bangalore", "Remote"}


def test_tracker_dedupe_and_status_guard():
    t = Tracker(":memory:", blocklist=Blocklist.from_settings(SETTINGS))
    a, created = t.add_posting(_p(source="linkedin", external_id="9", company="Acme Pvt Ltd"))
    assert created
    assert t.add_posting(_p(source="linkedin", external_id="9")) == (a, False)
    b, _ = t.add_posting(_p(source="naukri", external_id="9", company="ACME Private Limited"))
    assert t.get(b)["status"] == "duplicate" and t.get(b)["duplicate_of"] == a

    c, _ = t.add_posting(_p(external_id="10", title="Backend Dev", company="Some Staffing Co"))
    t.save_details(c, _p(external_id="10", title="Backend Dev", company="Some Staffing Co",
                         description="Hiring for our client Globex in Pune."))
    with pytest.raises(BlockedCompanyError):
        t.set_status(c, "approved")
    t.set_status(a, "applied", "test")
    assert t.count_today("status:applied") == 1
    assert t.count_today("status:applied", today=date(2000, 1, 1)) == 0
    assert t.stats()["applied"] == 1


class FakeSource:
    def __init__(self):
        self.detail_calls = 0

    def search(self, keywords, location, page=0):
        return [_p(source="fake", external_id=f"{keywords}-{location}", title=keywords, company="Acme"),
                _p(source="fake", external_id=f"g-{keywords}-{location}", title=keywords, company="Globex")]

    def details(self, p):
        self.detail_calls += 1
        p.description = f"Role: {p.title}"
        return p


def test_run_discovery_with_fake_source():
    t = Tracker(":memory:", blocklist=Blocklist.from_settings(SETTINGS))
    src = FakeSource()
    totals = run_discovery(t, SETTINGS, PROFILE, max_queries=10, sleep=lambda s: None,
                           source_objects={"fake": src}, log=lambda *a: None)
    assert totals["searched"] == 6 and totals["blocked"] == 6
    # Same title+company from two locations -> the second is a duplicate, no detail fetch.
    assert totals["new"] == 3 and totals["duplicates"] == 3
    assert src.detail_calls == 3
    assert len(t.needing_score()) == 3
    assert t.last_searched("fake", "AI Engineer", "Remote")


def test_looks_foreign_only():
    from career_assist.discover import looks_foreign_only
    assert looks_foreign_only("Remote. United States Wage Range: $100,000 - $130,000")
    assert looks_foreign_only("Candidates must reside in the United States.")
    assert not looks_foreign_only("Remote (India). Must reside in the United States or India.")
    assert not looks_foreign_only("Bangalore office. Salary 15-20 LPA")


class FlakySource(FakeSource):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def search(self, keywords, location, page=0):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("net::ERR_NETWORK_CHANGED")
        return super().search(keywords, location, page)


def test_one_failed_search_does_not_stop_discovery():
    t = Tracker(":memory:", blocklist=Blocklist.from_settings(SETTINGS))
    totals = run_discovery(t, SETTINGS, PROFILE, max_queries=10, sleep=lambda s: None,
                           source_objects={"fake": FlakySource()}, log=lambda *a: None)
    assert totals["search_failures"] == 1 and totals["searched"] == 5


def test_rate_limit_cooldown():
    from career_assist.discover import _cooldown_until
    t = Tracker(":memory:")
    assert _cooldown_until(t, "linkedin") == ""
    t.log_event(None, "ratelimit:linkedin", "HTTP 429")
    assert _cooldown_until(t, "linkedin") != ""


def test_prefit_orders_by_skill_overlap_and_top_companies():
    from career_assist.discover import prefit
    profile = {"skills": {"Backend": ["Python", "Django"], "Frontend": ["React"]}}
    strong = {"title": "Software Engineer", "description": "Python, Django and React", "source": "naukri"}
    weak = {"title": "Sales Manager", "description": "B2B sales", "source": "naukri"}
    big = {"title": "SDE2 - Full Stack", "description": "React", "source": "careers"}
    assert prefit(strong, profile) > prefit(weak, profile)
    assert prefit(big, profile) > prefit(strong, profile) - 3
