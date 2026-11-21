import json
import time

from career_assist.sources import JobPosting
from career_assist.sources.hirist import parse_detail, parse_search, search_url
from career_assist.sources.instahyre import location_matches, parse_detail_html
from career_assist.sources.instahyre import parse_search as ih_search
from career_assist.sources.manual import fetch_posting

NOW_MS = int(time.time() * 1000)


def _hirist_job(**kw):
    j = {"id": 11, "title": "React Developer", "status": 1, "min": 1, "max": 4, "hideSal": 0, "minSal": 12,
         "maxSal": 18, "createdTimeMs": NOW_MS, "applyUrl": "", "jobDetailUrl": "https://www.hirist.tech/j/x-11",
         "companyData": {"companyName": "Acme Labs"}, "locations": [{"name": "Bangalore"}],
         "tags": [{"name": "React"}, {"name": "Redux"}]}
    j.update(kw)
    return j


def test_hirist_search_and_detail():
    assert "loc=3" in search_url("React Developer", "Bangalore")
    assert "loc=132" in search_url("React Developer", "Remote")
    old = _hirist_job(id=12, createdTimeMs=NOW_MS - 40 * 86400 * 1000)
    ext = _hirist_job(id=13, applyUrl="https://acme.example/apply")
    posts = parse_search({"data": [_hirist_job(), old, ext]}, max_age_days=10)
    assert [p.external_id for p in posts] == ["11", "13"]
    p = posts[0]
    assert (p.company, p.location, p.experience_text, p.salary_text, p.easy_apply) == \
        ("Acme Labs", "Bangalore", "1-4 Yrs", "12-18 LPA", True)
    assert posts[1].easy_apply is False
    p = parse_detail({"data": {**_hirist_job(), "introText": "<p>Build UIs</p><ul><li>React</li></ul>"}}, p)
    assert "Build UIs" in p.description and "- React" in p.description and "Key skills: React, Redux" in p.description
    gone = parse_detail({"data": {**_hirist_job(), "hasExpired": True}}, posts[0])
    assert gone.description == ""


def test_instahyre_location_filter_and_detail():
    assert location_matches("Bangalore, Mumbai", "Bangalore")
    assert location_matches("Bengaluru", "Bangalore")
    assert location_matches("Work From Home", "Remote")
    assert not location_matches("Mumbai", "Pune")
    data = {"objects": [
        {"id": 1, "title": "Python Developer", "locations": "Bangalore", "employer": {"company_name": "A"},
         "public_url": "https://www.instahyre.com/job-1-x/", "keywords": ["Django"]},
        {"id": 2, "title": "Python Developer", "locations": "Mumbai", "employer": {"company_name": "B"}}]}
    assert [p.external_id for p in ih_search(data, "Bangalore")] == ["1"]
    job = {"public_job": {"description": "<p>Django APIs</p>", "workex_min": 1, "workex_max": 3,
                          "locations": ["Bangalore"], "hiring_company_name": "Arise", "keywords": ["Django"],
                          "is_active": True}}
    html = f'<html><script id="initial-brand-page" type="application/json">{json.dumps(job)}</script></html>'
    p = parse_detail_html(html, JobPosting("instahyre", "1", "u", "Python Developer", "A"))
    assert p.description.startswith("Django APIs") and p.experience_text == "1-3 Yrs" and p.company == "Arise"
    job["public_job"]["is_active"] = False
    html = f'<html><script id="initial-brand-page" type="application/json">{json.dumps(job)}</script></html>'
    assert parse_detail_html(html, JobPosting("instahyre", "1", "u", "t", "c")).description == ""


def test_manual_ashby_link():
    board = {"jobs": [{"id": "b7f99d0b-e511-41ba-a585-ce636f454e99", "title": "Software Engineer (India)",
                       "location": "Bengaluru, India", "publishedAt": "2026-09-23T10:00:00Z",
                       "jobUrl": "https://jobs.ashbyhq.com/Acme/b7f99d0b-e511-41ba-a585-ce636f454e99",
                       "descriptionPlain": "Build things"}]}
    p = fetch_posting("https://jobs.ashbyhq.com/Acme/b7f99d0b-e511-41ba-a585-ce636f454e99",
                      fetch=lambda url: json.dumps(board))
    assert (p.source, p.title, p.company, p.easy_apply) == ("manual", "Software Engineer (India)", "Acme", False)
    assert p.apply_url.endswith("/application") and p.description == "Build things"
