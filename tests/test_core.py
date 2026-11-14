"""Offline tests (no API calls)."""
from datetime import date

from career_assist.blocklist import Blocklist
from career_assist.config import experience_years
from career_assist.matcher import JDAnalysis, compute_score, salary_check
from career_assist.tailor import Bullet, Section, SkillGroup, TailoredResume, _indexed_profile, unsupported_terms, validate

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


def test_validate_strips_fabrications():
    _, sections, bullets = _indexed_profile(PROFILE)
    draft = TailoredResume(
        headline="Backend Engineer | Python, Kubernetes",
        summary="Developer using Python and Django.",
        skill_groups=[SkillGroup(category="Backend", skills=["Django", "Kubernetes", "python"])],
        sections=[Section(id="exp0", bullets=[
            Bullet(id="exp0.b0", text="Built scalable REST APIs with Django and Kafka."),
            Bullet(id="exp0.b1", text="Developed React user interfaces."),
            Bullet(id="exp9.b0", text="Invented bullet."),
        ])],
    )
    out = validate(draft, PROFILE, sections, bullets)
    assert out["headline"] == ""
    assert out["skill_groups"] == [{"category": "Backend", "skills": ["Django", "Python"]}]
    exp_bullets = out["experience"][0]["bullets"]
    assert exp_bullets[0] == "Built REST APIs with Django."      # Kafka -> reverted
    assert exp_bullets[1] == "Developed React user interfaces."  # honest rephrase kept
    assert len(exp_bullets) == 2
    assert out["projects"][0]["name"] == "P1"                    # no projects chosen -> keep all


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
