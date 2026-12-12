"""Tests for career-ops job fetchers and cross-source zero-duplicate logic."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import career_ops_sources as cos  # noqa: E402
import sweep  # noqa: E402


LONG_DESC = (
    "Build roadmap experiments, talk to users daily, analyze retention cohorts and activation funnels, "
    "ship onboarding improvements, define PRDs and success metrics, prioritize customer pain points, "
    "and collaborate closely with engineering, design, and analytics across fast product iteration cycles "
    "for measurable growth outcomes, monetization experiments, and sustained user engagement."
)


def test_canonical_url_key_strips_tracking_preserves_functional():
    u1 = "http://boards.greenhouse.io/acme/jobs/123/?gh_jid=999&utm_source=linkedin&ref=rss"
    u2 = "https://boards.greenhouse.io/acme/jobs/123?gh_jid=999&fbclid=xyz&source=Indeed"
    assert cos.canonical_url_key(u1) == "https://boards.greenhouse.io/acme/jobs/123?gh_jid=999"
    assert cos.canonical_url_key(u1) == cos.canonical_url_key(u2)
    assert cos.canonical_url_key("N/A") == ""
    assert cos.canonical_url_key("mailto:jobs@acme.com") == ""


def test_weworkremotely_and_workingnomads_and_arbeitnow_and_hackernews():
    rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Acme: Associate Product Manager</title>
        <region>Anywhere in the World</region>
        <guid>https://weworkremotely.com/remote-jobs/acme-apm</guid>
        <link>https://weworkremotely.com/remote-jobs/acme-apm?utm_source=rss</link>
        <pubDate>Wed, 09 Dec 2026 10:00:00 +0000</pubDate>
        <description>""" + LONG_DESC.encode() + b"""</description>
      </item>
      <item>
        <title>Beta: Product Manager</title>
        <region>USA Only</region>
        <guid>https://weworkremotely.com/remote-jobs/beta-us</guid>
        <description>""" + LONG_DESC.encode() + b"""</description>
      </item>
    </channel></rss>"""
    wwr_jobs = cos.fetch_weworkremotely(job_fn=sweep.job, fetch_fn=lambda _u: rss, when_fn=sweep.when)
    assert len(wwr_jobs) == 1
    assert wwr_jobs[0]["company"] == "Acme"
    assert wwr_jobs[0]["title"] == "Associate Product Manager"
    assert wwr_jobs[0]["link"] == "https://weworkremotely.com/remote-jobs/acme-apm"

    wn_payload = [
        {"company_name": "NomadCo", "title": "Product Analyst", "location": "Worldwide", "url": "https://www.workingnomads.com/jobs/123", "description": LONG_DESC, "pub_date": "2026-12-10T00:00:00Z"},
        {"company_name": "USOnly", "title": "Product Manager", "location": "United States", "url": "https://www.workingnomads.com/jobs/124", "description": LONG_DESC, "pub_date": "2026-12-10T00:00:00Z"},
    ]
    wn_jobs = cos.fetch_workingnomads(job_fn=sweep.job, get_json_fn=lambda _u: wn_payload, when_fn=sweep.when)
    assert len(wn_jobs) == 1
    assert wn_jobs[0]["company"] == "NomadCo"

    ab_payload = {"data": [
        {"slug": "global-pm-1", "company_name": "Globex", "title": "Growth Product Manager", "description": LONG_DESC, "remote": True, "url": "https://www.arbeitnow.com/jobs/global-pm-1?utm_source=feed", "location": "Remote, Worldwide", "created_at": 1796800000},
        {"slug": "berlin-onsite", "company_name": "BerlinCo", "title": "Product Manager", "description": LONG_DESC, "remote": False, "url": "https://www.arbeitnow.com/jobs/berlin", "location": "Berlin, Germany", "created_at": 1796800000},
    ]}
    ab_jobs = cos.fetch_arbeitnow(job_fn=sweep.job, get_json_fn=lambda _u: ab_payload, when_fn=sweep.when, max_pages=1)
    assert len(ab_jobs) == 1
    assert ab_jobs[0]["company"] == "Globex"

    def fake_hn_json(url: str):
        if "search_by_date" in url:
            return {"hits": [{"objectID": "5001", "title": "Ask HN: Who is hiring? (December 2026)", "created_at": "2026-12-01T16:00:00Z"}]}
        return {"children": [
            {"id": 9001, "created_at": "2026-12-02T10:00:00Z", "text": f"Sarvam AI | Associate Product Manager | Bengaluru / Remote | https://jobs.ashbyhq.com/sarvam/abc?utm_source=hn<p>{LONG_DESC}"},
            {"id": 9002, "created_at": "2026-12-02T10:00:00Z", "text": f"Baserow | Product Specialist | REMOTE (Europe)<p>{LONG_DESC}"},
            {"id": 9003, "created_at": "2026-12-02T10:00:00Z", "text": f"AcmeUS | Senior Engineer | NYC Onsite<p>{LONG_DESC}"},
        ]}

    hn_jobs = cos.fetch_hackernews(job_fn=sweep.job, get_json_fn=fake_hn_json, when_fn=sweep.when, title_ok_re=sweep.TITLE_OK)
    assert len(hn_jobs) == 1
    assert hn_jobs[0]["company"] == "Sarvam AI"
    assert hn_jobs[0]["link"] == "https://jobs.ashbyhq.com/sarvam/abc"


def test_smartrecruiters_workable_recruitee_and_workday_ats_fetchers():
    calls = []

    def fake_sr(url: str):
        calls.append(url)
        if "/postings/" in url:
            return {
                "postingUrl": "https://jobs.smartrecruiters.com/Freshworks/111-apm",
                "applyUrl": "https://jobs.smartrecruiters.com/Freshworks/111-apm/apply",
                "jobAd": {"sections": {"jobDescription": {"text": LONG_DESC}}},
            }
        return {"content": [
            {"id": "111", "name": "Associate Product Manager", "releasedDate": "2026-12-05T10:00:00Z", "location": {"fullLocation": "Bengaluru, India", "remote": False}, "ref": "https://api.smartrecruiters.com/v1/companies/freshworks/postings/111"},
            {"id": "222", "name": "Senior Staff Engineer", "releasedDate": "2026-12-05T10:00:00Z", "location": {"fullLocation": "Bengaluru, India"}, "ref": "https://api.smartrecruiters.com/v1/companies/freshworks/postings/222"},
        ]}

    with mock.patch("sweep.get_json", side_effect=fake_sr):
        sr_via_ats = sweep.ats("smartrecruiters:freshworks")
    assert len(sr_via_ats) == 1
    assert sr_via_ats[0]["source"] == "smartrecruiters"
    assert len(calls) == 2  # skipped detail fetch for Senior Staff Engineer

    wk_jobs = cos.fetch_workable(
        "huggingface", name="Hugging Face", site="https://huggingface.co/",
        job_fn=sweep.job,
        get_json_fn=lambda _u: {"name": "Hugging Face", "jobs": [{"shortcode": "HF1", "title": "Product Manager", "url": "https://apply.workable.com/huggingface/j/HF1/", "application_url": "https://apply.workable.com/huggingface/j/HF1/apply", "description": LONG_DESC, "telecommuting": True, "published_on": "2026-12-04"}]},
        when_fn=sweep.when,
    )
    assert len(wk_jobs) == 1
    assert wk_jobs[0]["key"] == "workable:huggingface:HF1"

    rc_jobs = cos.fetch_recruitee(
        "channable", name="Channable", site="https://channable.com/",
        job_fn=sweep.job,
        get_json_fn=lambda _u: {"offers": [{"id": 42, "title": "Product Analyst", "location": "Remote", "remote": True, "careers_url": "https://jobs.channable.com/o/pa", "description": LONG_DESC, "published_at": "2026-12-03T00:00:00Z"}]},
        when_fn=sweep.when,
    )
    assert len(rc_jobs) == 1
    assert rc_jobs[0]["key"] == "recruitee:channable:42"

    def fake_wd_fetch(url: str, method="GET", body=None, **_kw):
        if url.endswith("/jobs"):
            return json.dumps({"jobPostings": [{"title": "Associate Product Manager", "externalPath": "/job/Bengaluru/APM_R1", "locationsText": "Bengaluru, India", "postedOn": "2026-12-06"}]})
        return json.dumps({"jobPostingInfo": {"jobReqId": "R1", "title": "Associate Product Manager", "location": "Bengaluru, India", "jobDescription": LONG_DESC, "startDate": "2026-12-06", "externalUrl": "https://acme.wd5.myworkdayjobs.com/en-US/ext/job/Bengaluru/APM_R1"}})

    wd_jobs = cos.fetch_workday(
        "acme.wd5.myworkdayjobs.com|acme|ext", name="Acme", site="https://acme.com/",
        job_fn=sweep.job, fetch_fn=fake_wd_fetch, when_fn=sweep.when,
        title_ok_re=sweep.TITLE_OK, title_block_re=sweep.TITLE_BLOCK, max_pages=1,
    )
    assert len(wd_jobs) == 1
    assert wd_jobs[0]["source"] == "workday"


def test_cross_source_zero_duplicates():
    now = datetime.now(timezone.utc)
    cfg = {"max_age_days": {"ats": 45, "search": 21}}
    j_ats = sweep.job("ashby:sarvam", "abc", "Sarvam AI", "Associate Product Manager", "Bengaluru, India", "https://jobs.ashbyhq.com/sarvam/abc", LONG_DESC, now)
    j_hn_same_url = sweep.job("hackernews", "9001", "Sarvam Technologies", "APM - AI", "Remote, India", "https://jobs.ashbyhq.com/sarvam/abc/?utm_source=hn", LONG_DESC, now, kind="search")
    j_wwr_same_name = sweep.job("weworkremotely", "xyz", "Sarvam AI Pvt Ltd", "Associate Product Manager", "Remote", "https://weworkremotely.com/remote-jobs/sarvam-apm", LONG_DESC, now, kind="search")
    j_unique = sweep.job("workingnomads", "777", "Zapier", "Product Analyst", "Anywhere", "https://www.workingnomads.com/jobs/777", LONG_DESC, now, kind="search")

    assert sweep._dedup_source_names(["ashby:sarvam", "ASHBY:sarvam", "weworkremotely", "WeWorkRemotely"]) == ["ashby:sarvam", "weworkremotely"]

    kept, dropped = sweep._dedup_fetched_jobs([j_ats, j_hn_same_url, j_wwr_same_name, j_unique], cfg)
    assert [j["key"] for j in kept] == ["ashby:sarvam:abc", "workingnomads:777"]
    assert dropped["same job twice"] == 2

    existing_notion = [{
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "Sarvam AI · Associate Product Manager"}]},
            "Dedup key": {"type": "rich_text", "rich_text": [{"plain_text": "ashby:sarvam:abc"}]},
            "Link": {"type": "url", "url": "https://jobs.ashbyhq.com/sarvam/abc"},
            "Apply": {"type": "url", "url": "https://jobs.ashbyhq.com/sarvam/abc/apply"},
        }
    }]
    seen = {"url:https://www.workingnomads.com/jobs/777": "2026-12-12"}
    fresh, per_co = sweep._filter_fresh_jobs(kept, existing_notion, seen)
    assert fresh == []
    assert per_co["sarvam ai"] == 1


def test_resolve_company_website_ignores_career_ops_aggregators():
    with mock.patch("sweep.fetch", side_effect=RuntimeError("offline")):
        assert sweep.resolve_company_website("UnknownCo", link="https://weworkremotely.com/remote-jobs/x", lookup_web=False) == ""
        assert sweep.resolve_company_website("Freshworks", lookup_web=False) == "https://www.freshworks.com/"
