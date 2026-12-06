from career_assist.autopilot import adaptive_site_caps
from career_assist.outcomes import read_hirist, read_instahyre, read_naukri, response_rates, store
from career_assist.sources import JobPosting
from career_assist.tracker import Tracker


class _Resp:
    def __init__(self, data, ok=True):
        self._d, self.ok, self.status = data, ok, 200 if ok else 500

    def json(self):
        return self._d


class _Req:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, headers=None):
        for key, data in self.pages.items():
            if key in url:
                return _Resp(data)
        return _Resp({})


def test_naukri_stages():
    req = _Req({"pageNumber=1": {"applyDetails": [
        {"jobId": 11, "company": "Acme", "jobTitle": "AI Engineer", "status": [
            {"statusValue": "Applied"}, {"statusValue": "Application Viewed", "dateTime": "2026-11-29 10:00:00"},
            {"statusValue": "Shortlisted"}, {"statusValue": "Contacted By Email"}]}]}})
    got = read_naukri(req)
    assert [g["stage"] for g in got] == ["viewed", "shortlisted", "contacted"]
    assert got[0]["external_id"] == "11"


def test_hirist_and_instahyre():
    h = _Req({"page=0": {"data": {"jobs": [
        {"app_status": 0, "jobDetail": {"id": 1, "title": "A"}},
        {"app_status": 5, "jobDetail": {"id": 2, "title": "B"}, "recruiterAction": [{"date": 1795801065000}]},
        {"app_status": 2, "jobDetail": {"id": 3, "title": "C"}}]}}})
    assert [(g["external_id"], g["stage"]) for g in read_hirist(h)] == [("2", "viewed"), ("3", "rejected")]
    i = _Req({"activity_facet=1": {"objects": [{"job": {"url": "/job-445850-sde-at-x/", "title": "SDE",
                                                         "hiring_company_name": "X"}}], "meta": {}}})
    got = read_instahyre(i)
    assert got == [{"source": "instahyre", "external_id": "445850", "stage": "contacted", "label": "Contacted",
                    "company": "X", "title": "SDE", "at": None}]


def _applied(t, source, ext, n=1):
    jid, _ = t.add_posting(JobPosting(source=source, external_id=ext, title="Python Developer",
                                      company=f"Co{source}{ext}", url=f"https://x/{source}/{ext}"))
    t.set_status(jid, "applied", "ok")
    return jid


def test_store_dedupes_and_rates_drive_caps(tmp_path):
    t = Tracker(tmp_path / "t.db")
    for k in range(20):
        _applied(t, "naukri", f"n{k}")
        _applied(t, "instahyre", f"i{k}")
    items = [{"source": "naukri", "external_id": f"n{k}", "stage": "viewed", "label": "Viewed",
              "company": "", "title": "", "at": None} for k in range(6)]
    items.append({"source": "naukri", "external_id": "n0", "stage": "shortlisted", "label": "Shortlisted",
                  "company": "", "title": "", "at": None})
    assert len(store(t.db, items)) == 7
    assert store(t.db, items) == []                     # seen once only
    r = response_rates(t.db)
    assert r["naukri"]["responded"] == 6 and r["naukri"]["positive"] == 1 and r["instahyre"]["responded"] == 0
    caps = adaptive_site_caps(t, 25)
    assert caps["naukri"] > 25 > caps["instahyre"] >= 2


def test_pay_tier_and_stale(tmp_path):
    import json
    from datetime import datetime, timedelta
    from career_assist.autopilot import expire_stale, pay_tier
    row = lambda **k: {"analysis_json": json.dumps(k.pop("a", {})), "company": k.get("company", "Smallco"),
                       "source": k.get("source", "naukri")}
    assert pay_tier(row(a={"salary_max_lpa": 24})) == 3
    assert pay_tier(row(a={"salary_max_lpa": 16})) == 2
    assert pay_tier(row(company="Visa Consolidated Support Services")) == 2
    assert pay_tier(row(source="careers")) == 2
    assert pay_tier(row()) == 1
    assert pay_tier(row(a={"salary_max_lpa": 8})) == 0
    t = Tracker(tmp_path / "t.db")
    old = _applied(t, "naukri", "old")
    t.set_status(old, "approved", "")
    t.db.execute("UPDATE jobs SET discovered_at = ? WHERE id = ?", ((datetime.now() - timedelta(days=30)).isoformat(), old))
    new = _applied(t, "naukri", "new")
    t.set_status(new, "approved", "")
    assert expire_stale(t) == 1 and t.get(old)["status"] == "skipped" and t.get(new)["status"] == "approved"
