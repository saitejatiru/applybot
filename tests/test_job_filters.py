"""Tests for per-account curated job filters, key cleanup, Notion 401 messaging, and 8 AM cron."""
from __future__ import annotations

import http.cookiejar
import json
import shutil
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import auth_store as auth  # noqa: E402
import job_filters as jf  # noqa: E402
import sweep  # noqa: E402
import ui_server as ui  # noqa: E402

DESC = (
    "Lead product discovery, user interviews, and roadmap execution across mobile growth funnels, "
    "write clear product requirements specs, analyze SQL cohorts and A/B experiments, prioritize backlog "
    "improvements for onboarding activation, and partner closely with design, data science, and engineering "
    "to lift retention, conversion, and revenue."
)


def test_remote_only_and_hyderabad_curated_filters():
    now = datetime.now(timezone.utc)
    f_remote = jf.normalize_filters({
        "work_mode": "remote_only",
        "title_include": ["product manager", "apm"],
        "locations_include": ["hyderabad", "remote", "worldwide", "india"],
        "max_experience_years": 3,
    })
    j_remote = sweep.job("ashby:sarvam", "1", "Sarvam AI", "Associate Product Manager", "Remote, India", "https://example.com/1", DESC, now)
    j_onsite = sweep.job("ashby:sarvam", "2", "Sarvam AI", "Associate Product Manager", "Hyderabad, Telangana", "https://example.com/2", DESC, now)
    j_senior = sweep.job("ashby:sarvam", "3", "Sarvam AI", "Senior Product Manager", "Remote, Worldwide", "https://example.com/3", DESC, now)
    j_exp = sweep.job("ashby:sarvam", "4", "Sarvam AI", "Product Manager", "Remote", "https://example.com/4", DESC + " Requires 6+ years of experience.", now)

    assert jf.job_matches_filter(j_remote, f_remote, now=now) is None
    assert jf.job_matches_filter(j_onsite, f_remote, now=now) == "work_mode"
    assert jf.job_matches_filter(j_senior, f_remote, now=now) == "title"
    assert jf.job_matches_filter(j_exp, f_remote, now=now) == "experience"

    f_hyd_only = jf.normalize_filters({
        "work_mode": "hybrid_onsite",
        "locations_include": ["hyderabad"],
        "allow_global_remote": False,
        "description_include": ["sql"],
    })
    assert jf.job_matches_filter(j_onsite, f_hyd_only, now=now) is None
    assert jf.job_matches_filter(j_remote, f_hyd_only, now=now) == "work_mode"

    f_no_wework = jf.normalize_filters({"enabled_sources": ["ashby", "greenhouse"]})
    j_wwr = sweep.job("weworkremotely", "9", "Foo", "Product Manager", "Worldwide", "https://weworkremotely.com/9", DESC, now, kind="search")
    assert jf.job_matches_filter(j_wwr, f_no_wework, now=now) == "source disabled"


def test_key_cleanup_and_notion_401_diagnostic(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ACCOUNTS_DIR", tmp_path / "data" / "accounts")
    monkeypatch.setattr(auth, "WORKSPACES_DIR", tmp_path / "data" / "workspaces")

    auth.create_account("alice", "secret123")
    acc = auth.update_account_keys("alice", {
        "NOTION_TOKEN": '  NOTION_TOKEN="Bearer ntn_real_token_123456" ',
        "GROQ_API_KEY": "gsk_first_9999",
    })
    assert acc["keys"]["NOTION_TOKEN"] == "ntn_real_token_123456"
    # Masked preview pasted back should NOT overwrite real key
    acc2 = auth.update_account_keys("alice", {"GROQ_API_KEY": "••••9999"})
    assert acc2["keys"]["GROQ_API_KEY"] == "gsk_first_9999"

    sweep.set_context(env={"NOTION_TOKEN": "bad_tok"})
    try:
        with mock.patch("sweep.get_json", side_effect=RuntimeError("HTTP 401 API token is invalid.")):
            with pytest.raises(RuntimeError) as exc:
                sweep.notion("GET", "users/me")
            assert "internal integration token" in str(exc.value)
    finally:
        sweep.set_context(None)


def test_http_filters_persistence_and_8am_cron(tmp_path, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("APPLYBOT_SECRET", "filter-cron-secret")
    monkeypatch.setenv("CRON_SECRET", "cron-tok")
    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ACCOUNTS_DIR", tmp_path / "data" / "accounts")
    monkeypatch.setattr(auth, "WORKSPACES_DIR", tmp_path / "data" / "workspaces")
    monkeypatch.setattr(ui, "_SCHEMA_DBS", {"db-s"})
    monkeypatch.setattr(ui, "_refresh_env", lambda: None)
    monkeypatch.setattr(ui.s, "ensure_dbs", lambda: {"shortlist": "db-s", "tracker": "db-t", "attention": "db-a", "runs": "db-r"})
    monkeypatch.setattr(ui.s, "rows", lambda db: [])
    auth.ensure_default_accounts()

    server = ThreadingHTTPServer(("127.0.0.1", 0), ui.ApplyBotUIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/auth/login",
            data=json.dumps({"username": "teja", "password": "123456"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(req).read()

        # Save curated Hyderabad + Remote filter
        freq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/filters",
            data=json.dumps({
                "filters": {
                    "work_mode": "remote_or_onsite",
                    "locations_include": ["hyderabad", "remote"],
                    "title_include": ["product manager", "apm"],
                    "schedule_8am_enabled": True,
                }
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(freq) as r:
            res = json.loads(r.read().decode())
            assert res["filters"]["locations_include"] == ["hyderabad", "remote"]

        # Simulate cold start wiping /tmp; cookie preserves saved filters!
        shutil.rmtree(tmp_path / "data")
        auth.ensure_default_accounts()
        with opener.open(f"http://127.0.0.1:{port}/api/filters") as r:
            got = json.loads(r.read().decode())
            assert got["filters"]["locations_include"] == ["hyderabad", "remote"]
            assert got["filters"]["schedule_8am_enabled"] is True

        # Cron endpoint requires valid CRON_SECRET or x-vercel-cron header
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/cron/daily-fetch")
        assert exc.value.code == 401

        auth.update_account_keys("teja", {"NOTION_TOKEN": "ntn_ok", "GROQ_API_KEY": "gsk_ok"})
        with mock.patch("ui_server.run_task_sync", return_value={"exit_code": 0, "finished_at": "2026-12-13T08:00:00"}) as mrun:
            creq = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/cron/daily-fetch",
                headers={"Authorization": "Bearer cron-tok"},
            )
            with urllib.request.urlopen(creq) as r:
                out = json.loads(r.read().decode())
                assert out["ok"] is True
                assert "teja" in [a["username"] for a in out["accounts"]]
                assert mrun.called
    finally:
        server.shutdown()
        server.server_close()


def test_direct_ui_store_works_without_notion(tmp_path, monkeypatch):
    import ui_store as ustore

    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ACCOUNTS_DIR", tmp_path / "data" / "accounts")
    monkeypatch.setattr(auth, "WORKSPACES_DIR", tmp_path / "data" / "workspaces")
    monkeypatch.setattr(ui, "_refresh_env", lambda: None)
    auth.ensure_default_accounts()

    ws = auth.workspace_paths("sathwik")
    now = datetime.now(timezone.utc)
    j = sweep.job("ashby:sarvam", "job1", "Sarvam AI", "Associate Product Manager", "Hyderabad, India", "https://jobs.ashbyhq.com/sarvam/job1", DESC, now)
    j["fit"] = 86
    card = ustore.job_to_ui_card(j, resolved_website="https://www.sarvam.ai/", today="2026-12-13")
    merged, added = ustore.merge_cards([], [card])
    assert added == 1
    # Merging same job twice (even via different key/URL tracking param) yields 0 duplicates
    dup_card = ustore.job_to_ui_card({**j, "key": "weworkremotely:x", "link": "https://jobs.ashbyhq.com/sarvam/job1/?utm_source=rss"}, resolved_website="https://www.sarvam.ai/", today="2026-12-13")
    merged2, added2 = ustore.merge_cards(merged, [dup_card])
    assert added2 == 0
    ustore.save_list(ws["shortlist_json"], merged2)

    server = ThreadingHTTPServer(("127.0.0.1", 0), ui.ApplyBotUIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        # Sign in as sathwik (NO Notion token, NO Groq key!)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/auth/login",
            data=json.dumps({"username": "sathwik", "password": "123456"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(req).read()

        with opener.open(f"http://127.0.0.1:{port}/api/state") as r:
            st = json.loads(r.read().decode())
            assert st["notion_configured"] is False
            assert len(st["shortlist"]) == 1
            cid = st["shortlist"][0]["id"]

        with opener.open(f"http://127.0.0.1:{port}/api/jobs/{cid}") as r:
            det = json.loads(r.read().decode())
            assert det["company"] == "Sarvam AI"
            assert "product discovery" in det["job_text"].lower()

        sreq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/jobs/{cid}/stage",
            data=json.dumps({"stage": "Finalized", "chosen_idea": "Voice Onboarding Flow"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(sreq) as r:
            upd = json.loads(r.read().decode())
            assert upd["stage"] == "Finalized"
            assert upd["chosen_idea"] == "Voice Onboarding Flow"

        treq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tracker",
            data=json.dumps({"name": "Founder", "company": "Sarvam AI", "status": "Sent"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(treq) as r:
            trk = json.loads(r.read().decode())
            assert trk["company"] == "Sarvam AI"
            assert trk["status"] == "Sent"

        # Simulate cold Vercel /tmp wipe -> /api/jobs/hydrate restores cached UI jobs cleanly
        shutil.rmtree(tmp_path / "data" / "workspaces" / "sathwik")
        hreq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/jobs/hydrate",
            data=json.dumps({"shortlist": [card], "tracker": [trk]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(hreq) as r:
            hres = json.loads(r.read().decode())
            assert hres["restored"] == 1
            assert len(hres["shortlist"]) == 1
            assert hres["shortlist"][0]["company"] == "Sarvam AI"
    finally:
        server.shutdown()
        server.server_close()
