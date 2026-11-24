from career_assist.sources.careers import (CareersSource, location_ok, parse_amazon, parse_ashby,
                                           parse_greenhouse, parse_lever, parse_microsoft,
                                           parse_smartrecruiters, parse_workday)
from career_assist.discover import guess_track

CITIES = ["Bangalore", "Remote", "Hyderabad", "Chennai", "Pune"]
CO = {"name": "Acme", "token": "acme"}


def test_location_filter():
    assert location_ok("Bengaluru, Karnataka, India", CITIES)
    assert location_ok("India", CITIES)
    assert location_ok("Remote - India", CITIES)
    assert not location_ok("Remote - US", CITIES)
    assert not location_ok("Gurugram, India", CITIES)
    assert not location_ok("", CITIES)


def test_parsers():
    gh = parse_greenhouse({"jobs": [{"id": 1, "title": "SWE", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                                     "location": {"name": "Bangalore"}, "content": "&lt;p&gt;Build&lt;/p&gt;",
                                     "updated_at": "2026-11-20T10:00:00Z"}]}, CO)[0]
    assert (gh.external_id, gh.description, gh.posted_at, gh.easy_apply) == ("gh:acme:1", "Build", "2026-11-20", False)
    lv = parse_lever([{"id": "x", "text": "ML Engineer", "hostedUrl": "https://jobs.lever.co/acme/x",
                       "applyUrl": "https://jobs.lever.co/acme/x/apply", "categories": {"location": "Pune"},
                       "descriptionPlain": "Models", "lists": [{"text": "Must", "content": "<li>Python</li>"}],
                       "createdAt": 1795000000000}], CO)[0]
    assert lv.location == "Pune" and "Python" in lv.description and lv.apply_url.endswith("/apply")
    ab = parse_ashby({"jobs": [{"id": "u", "title": "AI Eng", "jobUrl": "https://jobs.ashbyhq.com/acme/u",
                                "location": "Remote", "isRemote": True, "descriptionPlain": "LLMs"}]}, CO)[0]
    assert ab.apply_url == "https://jobs.ashbyhq.com/acme/u/application"
    sr = parse_smartrecruiters({"content": [{"id": "9", "name": "Dev", "location": {"city": "Hyderabad", "country": "in"},
                                             "releasedDate": "2026-11-22T00:00:00Z"}]}, CO)[0]
    assert sr.location == "Hyderabad, IN" and sr.description == ""
    wd = parse_workday({"jobPostings": [{"title": "SWE", "externalPath": "/job/Bangalore/SWE_R1",
                                         "locationsText": "Bangalore", "postedOn": "Posted Today"}]},
                       {"name": "Adobe", "token": "adobe.wd5.myworkdayjobs.com|adobe|ext"})[0]
    assert wd.url == "https://adobe.wd5.myworkdayjobs.com/en-US/ext/job/Bangalore/SWE_R1"
    az = parse_amazon({"jobs": [{"id_icims": "123", "title": "SDE", "job_path": "/en/jobs/123",
                                 "normalized_location": "Bengaluru, KA, IND", "posted_date": "November 20, 2026",
                                 "description": "Build", "basic_qualifications": "- 1+ years"}]}, CO)[0]
    assert az.posted_at == "2026-11-20" and "1+ years" in az.description
    ms = parse_microsoft({"data": {"positions": [{"id": 7, "name": "SWE II", "locations": ["India, Karnataka, Bangalore"],
                                                  "positionUrl": "/careers/job/7", "postedTs": 1795000000}]}}, CO)[0]
    assert ms.url == "https://apply.careers.microsoft.com/careers/job/7"


def test_fetch_all_filters_city_and_age():
    old = 1000000000000
    boards = {"https://api.lever.co/v0/postings/acme?mode=json": [
        {"id": "a", "text": "SWE", "hostedUrl": "h", "categories": {"location": "Bangalore"}, "createdAt": 1795000000000},
        {"id": "b", "text": "SWE", "hostedUrl": "h", "categories": {"location": "London"}, "createdAt": 1795000000000},
        {"id": "c", "text": "SWE", "hostedUrl": "h", "categories": {"location": "Pune"}, "createdAt": old}]}
    src = CareersSource({"careers": {"companies": [{"name": "Acme", "ats": "lever", "token": "acme"}],
                                     "max_age_days": 100000}, "search": {"locations": CITIES}},
                        fetch=lambda url, body: boards[url], sleep=lambda s: None)
    src.max_age_days = 30
    import time
    src_now = [p.external_id for p in src.fetch_all(log=lambda *a: None)]
    assert src_now == (["lv:acme:a"] if time.time() < 1795000000 + 30 * 86400 else [])


def test_guess_track():
    s = {"search": {"tracks": {"ai_ml": ["AI Engineer", "Machine Learning Engineer"],
                               "fullstack": ["Full Stack Developer", "React Developer"]}}}
    assert guess_track("Senior Machine Learning Engineer", s) == "ai_ml"
    assert guess_track("React Native Developer", s) == "fullstack"
