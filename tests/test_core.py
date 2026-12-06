"""Offline tests (no API calls)."""
from datetime import date

from career_assist.blocklist import Blocklist
from career_assist.config import experience_years
from career_assist.matcher import JDAnalysis, compute_score, salary_check
from career_assist.tailor import (ExperienceOut, OutBullet, ProjectOut, SkillGroup, TailoredResume, _indexed_profile,
                                  experience_phrase, unsupported_claims, unsupported_terms, validate)

BL = Blocklist(["Acme Consulting Private Limited", "Globex", "Blue Sky Widgets"])


def test_blocklist_variants():
    assert BL.is_blocked("ACME Consulting Pvt. Ltd.")
    assert BL.is_blocked("acme")
    assert BL.is_blocked("BlueSkyWidgets")
    assert BL.is_blocked("Blue Sky Widgets India")
    assert BL.is_blocked("Globex Technologies")
    assert not BL.is_blocked("Initech")
    assert not BL.is_blocked("Blue Sky Analytics")
    assert not BL.is_blocked("")


def test_blocklist_scan_text():
    assert BL.scan_text("We are hiring for our client Globex in Pune") == ["Globex"]
    assert BL.scan_text("Great startup in Bangalore") == []


PROFILE = {
    "name": "Test User",
    "summary": "Developer using Python and Django.",
    "skills": {"Backend": ["Python", "Django"], "Frontend": ["React"]},
    "experience": [{"company": "X", "title": "SDE", "start": "2025-05", "end": "present",
                    "bullets": ["Built REST APIs with Django.", "Built React pages."]}],
    "platforms": [],
    "projects": [{"name": "P1", "bullets": ["Made a Django app."]}],
    "education": [],
}


def test_experience_years():
    assert experience_years(PROFILE, today=date(2026, 11, 1)) == 1.5


def test_unsupported_terms():
    assert unsupported_terms("Built APIs with Django and Kubernetes", "django") == ["kubernetes"]
    assert unsupported_terms("Used JavaScript", "java") == ["javascript"]
    assert unsupported_terms("Used Java", "javascript") == ["java"]


PROFILE_BIG = {**PROFILE,
               "experience": [{**PROFILE["experience"][0], "bullets": ["Built REST APIs with Django.", "Built React pages.",
                                                                       "Wrote MySQL queries for reports."]}],
               "skills": {"Backend": ["Python", "Django", "REST APIs", "MySQL"], "Frontend": ["React", "HTML", "CSS"]},
               "projects": [{"name": "P1", "tech": ["Django"], "bullets": ["Made a Django app with 3 pages."]},
                            {"name": "P2", "bullets": ["Built a React dashboard."]}]}


def test_validate_strips_fabrications():
    _, sections, bullets = _indexed_profile(PROFILE_BIG)
    ob = OutBullet
    draft = TailoredResume(
        headline="Senior Backend Engineer | Python, Kubernetes",
        summary="Developer using Python and Django.",
        skill_groups=[SkillGroup(category="Backend", skills=["Django", "Kubernetes", "python", "REST APIs", "MySQL"]),
                      SkillGroup(category="Frontend", skills=["React", "HTML"])],
        experience=[ExperienceOut(id="exp0", bullets=[
            ob(text="Engineered RESTful APIs with Django and Kafka for the platform.", sources=["exp0.b0"]),
            ob(text="Developed React user interfaces for the product pages.", sources=["exp0.b1"]),
            ob(text="Built scalable Django REST APIs powering React pages end to end.", sources=["exp0.b0", "exp0.b1"]),
            ob(text="Wrote MySQL queries powering the reporting module.", sources=["exp0.b2"]),
            ob(text="Invented a whole new system nobody asked about.", sources=["exp9.b0"]),
        ])],
        projects=[ProjectOut(id="proj1", bullets=[ob(text="Built an interactive React dashboard for users.",
                                                     sources=["proj1.b0"])]),
                  ProjectOut(id="proj0", bullets=[ob(text="Created a Django app with 12 pages for clients.",
                                                     sources=["proj0.b0"])])],
        projects_first=True,
    )
    out = validate(draft, PROFILE_BIG, sections, bullets, "1.5+ years")
    assert out["headline"] == ""                                   # Kubernetes -> reverted (seniority stripped too)
    assert out["skill_groups"][0] == {"category": "Backend", "skills": ["Django", "Python", "REST APIs", "MySQL"]}
    exp = out["experience"][0]["bullets"]
    assert exp[0] == "Built REST APIs with Django."                 # Kafka -> original wording
    assert exp[1] == "Developed React user interfaces for the product pages."   # honest rewrite kept
    assert exp[2] == "Wrote MySQL queries powering the reporting module."   # 'scalable' bullet -> original = dup, dropped
    assert len(exp) == 3                                            # unknown source dropped
    assert [p["name"] for p in out["projects"]] == ["P2", "P1"]     # chosen order kept
    assert out["projects"][1]["bullets"] == ["Made a Django app with 3 pages."]   # invented number -> original
    assert out["projects_first"] is False                           # real work experience always leads


def test_strengthen_weak_openings():
    from career_assist.tailor import strengthen
    assert strengthen("Worked on survey builder flows.") == "Developed survey builder flows."
    assert strengthen("Worked with MySQL for data modeling.") == "Used MySQL for data modeling."
    assert strengthen("Contributed to the development and maintenance of the LXP.").startswith("Co-developed and maintained the LXP")
    assert strengthen("Built APIs.") == "Built APIs."


def test_claims_and_phrase():
    assert unsupported_claims("Built secure, scalable APIs", "built apis") == ["scalable", "secure"]
    assert unsupported_claims("Built real-time chat", "real-time chat rooms") == []
    assert experience_phrase(PROFILE, today=date(2026, 12, 1)) == "1.5+ years"


def _analysis(**kw):
    base = dict(job_title="Dev", company="C", location="Bangalore", track="backend",
                min_years_experience=0, salary_min_lpa=0, salary_max_lpa=0,
                required_skills=["a", "b", "c", "d"], nice_to_have_skills=["x", "y"],
                matched_required=["a", "b", "c"], missing_required=["d"], matched_nice=["x"],
                ats_keywords=[], summary="")
    base.update(kw)
    return JDAnalysis(**base)


def test_score():
    assert compute_score(_analysis(), 1.5) == round(100 * (0.7 * 0.75 + 0.15 * 0.5 + 0.15))
    assert compute_score(_analysis(min_years_experience=4.5), 1.5) == round(100 * (0.7 * 0.75 + 0.15 * 0.5))


def test_salary():
    assert salary_check(_analysis(salary_max_lpa=12), 15)[0] is False
    assert salary_check(_analysis(salary_min_lpa=14, salary_max_lpa=20), 15)[0] is True
    assert salary_check(_analysis(), 15) == (True, "salary not disclosed")
    assert salary_check(_analysis(), 15, allow_undisclosed=False)[0] is False


def test_evaluate_ignores_company_copied_from_profile(monkeypatch):
    import career_assist.matcher as m
    from career_assist.evaluate import evaluate

    monkeypatch.setattr(m, "analyze_jd", lambda jd, profile: _analysis(company="Globex"))   # LLM confusion
    settings = {"blocklist": {"companies": ["Globex"]}, "search": {"min_match_score": 0}}
    profile = {**PROFILE, "experience": [{**PROFILE["experience"][0], "company": "Globex"}]}
    ev = evaluate("Initech is hiring a Python developer to build REST APIs.", profile, settings, company_hint="Initech")
    assert ev.verdict != "BLOCKED" and ev.analysis.company == "Initech"
    ev = evaluate("Initech is hiring for its client Globex.", profile, settings, company_hint="Initech")
    assert ev.verdict == "BLOCKED"                                   # real mention -> still blocked
