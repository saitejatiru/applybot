"""Unit and API tests for scripts/pitch_builder.py and scripts/ui_server.py."""
import http.cookiejar
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from pptx import Presentation

import auth_store as auth
import pitch_builder as pb
import ui_server as ui


def _sample_notion_row(pid="page-1", name="Acme · APM", build=False, stage="", chosen=""):
    props = {
        "Name": {"type": "title", "title": [{"plain_text": name}]},
        "Company": {"type": "rich_text", "rich_text": [{"plain_text": "Acme"}]},
        "Location": {"type": "rich_text", "rich_text": [{"plain_text": "Bengaluru"}]},
        "Reply chance": {"type": "number", "number": 72},
        "Band": {"type": "select", "select": {"name": "High"}},
        "Fit %": {"type": "number", "number": 84},
        "Reasons": {"type": "rich_text", "rich_text": [{"plain_text": "1. Strong AI fit\n2. Fast-growing team\n3. Small team"}]},
        "Link": {"type": "url", "url": "https://example.com/job"},
        "Apply": {"type": "url", "url": "https://example.com/apply"},
        "Posted": {"type": "date", "date": {"start": "2026-12-10"}},
        "Added": {"type": "date", "date": {"start": "2026-12-12"}},
        "Source": {"type": "rich_text", "rich_text": [{"plain_text": "lever"}]},
        "Dedup key": {"type": "rich_text", "rich_text": [{"plain_text": "lever:acme:1"}]},
        "Build": {"type": "checkbox", "checkbox": build},
        "Chosen idea": {"type": "rich_text", "rich_text": [{"plain_text": chosen}] if chosen else []},
    }
    if stage:
        props["Stage"] = {"type": "select", "select": {"name": stage}}
    return {"id": pid, "url": f"https://notion.so/{pid}", "properties": props}


def _step1_payload():
    return {
        "research_brief": {
            "what_they_do": "Acme builds voice AI agents for Indian businesses.",
            "products_and_services": ["Voice API", "Agent Studio"],
            "where_heading": "Expanding enterprise onboarding in late 2026.",
            "simple_analogy": "Like hiring a receptionist who speaks 10 languages.",
            "jd_insights": "Needs someone who can tighten developer onboarding funnels.",
            "key_sources": [{"label": "Acme Docs", "url": "https://example.com/docs", "date": "accessed 2026-12-12"}],
            "evidence_gaps": "Authenticated dashboard could not be accessed.",
        },
        "ideas": [
            {
                "index": i,
                "feature_name": f"Idea {i} Feature",
                "type": "Funnel Fix",
                "problem_noticed": f"Developer signup step {i} lacks live sandbox.",
                "evidence": f"Public docs page (https://example.com/docs, accessed 2026-12-12) shows manual key setup.",
                "proposed_solution": f"Add a 60-second browser voice sandbox on step {i}.",
                "business_impact": "Could improve signup-to-first-call activation.",
                "effort": "Small - frontend wrapper around existing API",
                "jd_relevance": "Directly owns developer onboarding mentioned in JD.",
                "pitch_strength": 10 - i,
            }
            for i in range(1, 6)
        ],
        "recommendation": "Idea #1 is strongest because docs show immediate signup friction.",
    }


def _step2_payload():
    return {
        "feature_name": "60s Voice Sandbox",
        "company": "Acme",
        "exact_role": "Product Manager",
        "month_year": "Dec 2026",
        "slide_01": {
            "title": "Developers could test Acme voice agents in 60 seconds.",
            "promise": "From API key setup to live test call.",
            "step_1": "Pick sample prompt",
            "step_2": "Speak in browser",
            "step_3": "Inspect latency trace",
            "notes": "Independent concept prepared Dec 2026.",
        },
        "slide_02": {
            "title": "Acme already supports voice APIs, but trial setup takes steps.",
            "surface_label": "PUBLIC DOCS & SIGNUP",
            "reconstruction": "Docs show API key generation before first audio test.",
            "highlight_step": "Pre-call authentication gate",
            "existing_capability": "Low-latency multilingual voice API.",
            "moment_to_explore": "Evaluators wanting instant audio quality proof.",
            "source_footer": "Acme Docs (accessed 2026-12-12) | Public observation",
            "notes": "Verified from public docs; dashboard not authenticated.",
        },
        "slide_03": {
            "title": "Public onboarding steps make first-call drop-off worth testing.",
            "e1_type": "OBSERVATION",
            "e1_finding": "Signup requires key creation before hearing voice latency.",
            "e1_source": "Acme Docs | 2026-12-12",
            "e2_type": "COMPETITOR",
            "e2_finding": "Peer voice APIs offer instant browser demo widgets.",
            "e2_source": "Public demo pages | 2026-12-12",
            "e3_type": "GAP",
            "e3_finding": "Internal signup drop-off rates remain unverified.",
            "e3_source": "Requires internal funnel check",
            "open_question": "Open question: where do self-serve developers drop off today?",
            "limitations": "Public docs only; internal conversion baseline unknown.",
            "notes": "Evidence ledger items 1-3.",
        },
        "slide_04": {
            "title": "Lowering trial friction could improve developer activation.",
            "user_moment": "Key setup stalls evaluation",
            "new_behavior": "Run instant browser call",
            "product_metric": "First-call completion",
            "business_value": "Paid API conversion",
            "hypothesis": "Hypothesis: hearing latency early increases API integration intent.",
            "source_footer": "JD priority: developer onboarding | Hypothesized impact.",
            "notes": "Commercial chain without fabricated lift numbers.",
        },
        "slide_05": {
            "title": "60s Voice Sandbox helps evaluators verify quality immediately.",
            "trigger_input": "Click Try Live Voice on docs",
            "core_action": "Run rate-limited WebRTC test call",
            "output_value": "Live transcript + latency readout",
            "mvp_boundary": "MVP boundary: capped 3-minute session, no custom billing.",
            "source_footer": "Reuses existing voice engine | Proposed feature.",
            "notes": "Small engineering effort.",
        },
        "slide_06": {
            "title": "Evaluators could move from setup friction to instant proof.",
            "current_status": "CURRENT / PUBLIC DOCS",
            "cur_1": "Visit docs",
            "cur_2": "Create account",
            "cur_3": "Generate API key",
            "cur_4": "Test locally",
            "new_1": "Visit docs",
            "new_2": "Launch sandbox",
            "new_3": "Hear live call",
            "new_4": "Sign up convinced",
            "takeaway_bar": "Moves value proof ahead of credential setup.",
            "source_footer": "Public docs path | Proposed journey is illustrative.",
            "notes": "Edge case: rate-limit fallback message.",
        },
        "slide_07": {
            "title": "Here is how 60s Voice Sandbox could help evaluators act.",
            "product_name": "ACME SANDBOX",
            "screen1_context": "Choose language & voice",
            "screen1_input": "Hindi + English support bot",
            "screen1_cta": "Start 60s Test Call",
            "screen2_result": "Live latency & transcript",
            "screen2_output": "TTFB 320ms | Clear turn-taking",
            "screen2_cta": "Copy Starter Snippet",
            "user_value": "Proves voice naturalness in under one minute.",
            "trust_fallback": "IP rate limit + captcha guard on abuse.",
            "source_footer": "Concept wireframes only | Illustrative sample output",
            "notes": "Concept UI matching clean minimal style.",
        },
        "slide_08": {
            "title": "A small test could tell us if instant demos lift signups.",
            "control": "Current docs signup CTA",
            "treatment": "Docs CTA + 60s Voice Sandbox",
            "primary_metric": "First API call within 24h",
            "guardrails": "Abuse cost / support tickets",
            "source_footer": "New docs visitors / A-B test / 14 days | Baseline TBD.",
            "notes": "Randomize by anonymous visitor cookie.",
        },
        "slide_09": {
            "title": "In 90 days, we could decide whether to scale the sandbox.",
            "days_1_30": "Audit drop-off & baseline",
            "days_31_60": "Ship rate-limited pilot",
            "days_61_90": "Review activation & decide",
            "decision_gate": "24h first-call rate + cost guardrails -> Scale / refine / stop",
            "notes": "Proposed 90-day milestones.",
        },
        "slide_10": {
            "title": "I can bring product discovery and AI UX execution to test this.",
            "skill_1": "AI WORKFLOWS",
            "result_1": "[Verify from resume: AI product launch]",
            "context_1": "[Verify from resume: project scope]",
            "skill_2": "FUNNEL ACTIVATION",
            "result_2": "[Verify from resume: onboarding metrics]",
            "context_2": "[Verify from resume: prior role]",
            "skill_3": "SQL & EXPERIMENTS",
            "result_3": "[Verify from resume: A/B tests]",
            "context_3": "[Verify from resume: analytics stack]",
            "contact_line": "Saiteja Tirunagari | [Add confirmed email] | [Add LinkedIn]",
            "notes": "Confirm exact resume proof points before sending.",
        },
        "summary_lines": [
            "Evaluators currently create credentials before testing live voice quality.",
            "Add a rate-limited 60-second browser sandbox directly inside public docs.",
            "Test via 14-day docs split measuring 24-hour first API call completion.",
        ],
        "founder_outreach": "Hi team, while exploring Acme's voice docs I noticed developers set up keys before hearing live audio. I sketched a 10-slide concept for a 60-second browser sandbox to prove latency upfront. Attached the deck and would love 15 minutes to hear your thoughts.",
        "hr_outreach": "Hi team, I applied for the Product Manager role at Acme and put together a focused 10-slide concept on developer onboarding and sandbox activation based on your public docs and JD. Sharing the editable deck here for the hiring team.",
    }


def test_parse_shortlist_row_stage_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "IDEAS_DIR", tmp_path / "ideas")
    monkeypatch.setattr(ui, "PACKETS_DIR", tmp_path / "packets")
    inbox = ui.parse_shortlist_row(_sample_notion_row(build=False))
    assert inbox["stage"] == "Inbox"
    assert inbox["company"] == "Acme"
    assert inbox["role"] == "APM"
    assert inbox["website"] == "https://example.com/"
    assert len(inbox["reasons"]) == 3

    shortlisted = ui.parse_shortlist_row(_sample_notion_row(build=True))
    assert shortlisted["stage"] == "Shortlisted"

    finalized = ui.parse_shortlist_row(_sample_notion_row(build=True, stage="Finalized", chosen="Idea 1"))
    assert finalized["stage"] == "Finalized"
    assert finalized["chosen_idea"] == "Idea 1"


def test_resolve_company_website_uses_known_map_and_non_ats_domain():
    assert ui.s.resolve_company_website("Sarvam AI", lookup_web=False) == "https://www.sarvam.ai/"
    assert ui.s.resolve_company_website("UnknownCo", link="https://jobs.lever.co/unknownco/123", apply_link="https://unknownco.io/careers", lookup_web=False) == "https://unknownco.io/"
    assert ui.s.resolve_company_website("UnknownCo", link="https://jobs.lever.co/unknownco/123", lookup_web=False) == ""


def test_latex_resume_parsing_and_profile_save(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "ROOT", tmp_path)
    sample_tex = r"""
\documentclass[letterpaper,11pt]{article}
% comment line should disappear
\begin{document}
\section{Experience}
\resumeSubheading{NxtWave}{Hyderabad}{Associate Product Manager}{2024 -- Present}
\resumeItem{Built \textbf{WhatsApp AI bot} improving funnel conversion by 18\%.}
\resumeItem{Owned \href{https://example.com/prd}{PRDs \& SQL cohorts}.}
\section{Skills}
Python, SQL, Figma, A/B Testing
\end{document}
"""
    saved = pb.save_candidate_profile(sample_tex, filename="resume.tex")
    assert saved["is_sample"] is False
    assert saved["has_latex"] is True
    assert (tmp_path / "profile" / "resume.tex").is_file()
    cards_md = (tmp_path / "profile" / "cards.md").read_text()
    assert "\\textbf" not in cards_md
    assert "WhatsApp AI bot" in cards_md
    assert "PRDs & SQL cohorts (https://example.com/prd)" in cards_md

    from profile_bank import parse_cards, uncarded_files
    cards = parse_cards(cards_md)
    assert len(cards) >= 2
    assert uncarded_files(tmp_path / "profile", tmp_path / "profile" / "cards.md") == []


def test_parse_blocks_extracts_parts_hypothesis_news_and_jd():
    blocks = [
        {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Reply chance 72/100 (High). Fit 25/30 · Problem 12/20 · Edge 13/15 · Reachable 12/15 · Timing 10/10"}]}},
        {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Idea to check (hypothesis): Reduce voice latency in checkout."}]}},
        {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "2026-12-10: Acme raises $10M", "text": {"link": {"url": "https://news.example/1"}}}]}},
        {"type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "Job text"}]}},
        {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Own AI onboarding and SQL funnels."}]}},
    ]
    parsed = ui.parse_blocks(blocks)
    assert parsed["parts"]["fit"] == {"score": 25, "max": 30}
    assert parsed["hypothesis"] == "Reduce voice latency in checkout."
    assert parsed["job_text"] == "Own AI onboarding and SQL funnels."


def test_extract_json_object_handles_think_tags_and_fences():
    raw = "<think>reasoning step</think>\n```json\n{\"ok\": true, \"n\": 5}\n```"
    assert ui.extract_json_object(raw) == {"ok": True, "n": 5}


def test_render_template_pptx_populates_all_10_slides_and_notes(tmp_path):
    out_pptx = tmp_path / "deck.pptx"
    res = pb.render_template_pptx(_step2_payload(), out_pptx)
    assert out_pptx.is_file()
    assert res["qa"]["slide_count"] == 10
    assert res["qa"]["founder_words"] <= 80
    assert res["qa"]["hr_words"] <= 80

    prs = Presentation(str(out_pptx))
    assert len(prs.slides) == 10
    assert "60S VOICE SANDBOX" in prs.slides[0].shapes[1].text_frame.text
    assert "ACME" in prs.slides[0].shapes[3].text_frame.text
    for sl in prs.slides:
        notes = sl.notes_slide.notes_text_frame.text
        assert "TEMPLATE INSTRUCTIONS" not in notes
        assert len(notes.strip()) > 0


def test_nvidia_routing_and_groq_fallback(monkeypatch):
    monkeypatch.setattr(ui, "_refresh_env", lambda: None)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")

    calls = []

    def fake_get_json(url, **kw):
        calls.append((url, kw["body"]["model"]))
        if "integrate.api.nvidia.com" in url:
            raise RuntimeError("HTTP 429 rate limited")
        return {"choices": [{"message": {"content": json.dumps(_step1_payload())}}]}

    monkeypatch.setattr(ui.s, "get_json", fake_get_json)
    res, used_model = ui.call_llm_json([{"role": "user", "content": "hi"}], pb.validate_step1_payload, model_choice="auto")
    assert len(res["ideas"]) == 5
    assert used_model.startswith("groq:")
    assert calls[0][1] == "nvidia/nemotron-3.5-super-vl-120b-a12b"


def test_two_step_shortlist_and_template_deck_build(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "IDEAS_DIR", tmp_path / "ideas")
    monkeypatch.setattr(ui, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(ui, "PACKETS_DIR", tmp_path / "packets")
    monkeypatch.setattr(ui.s, "DATA", tmp_path / "data")
    monkeypatch.setattr(ui, "_SCHEMA_DBS", {"db-s"})
    monkeypatch.setattr(ui, "_refresh_env", lambda: None)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setattr(ui.s, "ensure_dbs", lambda: {"shortlist": "db-s", "tracker": "db-t", "attention": "db-a", "runs": "db-r"})
    monkeypatch.setattr(pb, "research_company", lambda company, **kw: {
        "company": company, "website": "https://acme.ai/", "researched_at": "2026-12-12T00:00:00Z",
        "searches_and_fetches": 12, "ledger": [{"source_type": "first_party", "title": "Docs", "url": "https://acme.ai/docs", "date": "2026-12-12", "excerpt": "API docs", "accessible": True}],
    })

    row_state = _sample_notion_row(pid="page-xyz")

    def fake_notion(method, path, body=None):
        if method == "GET" and path == "pages/page-xyz":
            return row_state
        if method == "GET" and path.startswith("blocks/page-xyz/children"):
            return {"results": [{"type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "Job text"}]}},
                                {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Own developer onboarding."}]}}],
                    "has_more": False}
        if method == "PATCH" and path == "pages/page-xyz":
            props = body["properties"]
            if "Stage" in props:
                row_state["properties"]["Stage"] = {"type": "select", "select": props["Stage"]["select"]}
            if "Build" in props:
                row_state["properties"]["Build"] = {"type": "checkbox", "checkbox": props["Build"]["checkbox"]}
            if "Chosen idea" in props:
                txt = props["Chosen idea"]["rich_text"][0]["text"]["content"]
                row_state["properties"]["Chosen idea"] = {"type": "rich_text", "rich_text": [{"plain_text": txt}]}
            return row_state
        raise AssertionError(f"Unexpected Notion call: {method} {path}")

    def fake_get_json(url, **kw):
        sys_prompt = kw["body"]["messages"][0]["content"]
        if "Presentation Reviewer" in sys_prompt:
            assert kw["body"]["model"] != "nvidia/nemotron-3.5-super-vl-120b-a12b"
            payload = {
                "verdict": "REFINED",
                "clarity_score": 9,
                "conciseness_score": 9,
                "changes_made": ["Slide 2: shortened reconstruction for 5-second skim"],
                "review_notes": "Crisp and founder-ready.",
                "refined_slides": {"slide_02": {"reconstruction": "Key gate precedes live audio test."}},
            }
        elif "STEP 2" in sys_prompt:
            payload = _step2_payload()
        else:
            payload = _step1_payload()
        return {"choices": [{"message": {"content": json.dumps(payload)}}]}

    monkeypatch.setattr(ui.s, "notion", fake_notion)
    monkeypatch.setattr(ui.s, "get_json", fake_get_json)

    # Step 1: Shortlist runs research + 5 ranked ideas and stops (no deck yet)
    step1_res = ui.update_job_stage("page-xyz", "Shortlisted", generate=True)
    assert step1_res["stage"] == "Shortlisted"
    assert len(step1_res["ideas_doc"]["ideas"]) == 5
    assert step1_res["packet"] is None

    # Step 2: Pick idea #1 & build 10-slide PPTX (2nd review skipped by default)
    step2_res = ui.select_idea_for_job("page-xyz", 1, finalize=True, build_deck=True)
    assert step2_res["stage"] == "Finalized"
    assert step2_res["packet"] is not None
    assert step2_res["packet"]["review"]["status"] == "skipped"
    # Optional manual review endpoint still works when explicitly invoked
    reviewed = ui.review_packet_for_job("page-xyz")
    assert reviewed["review"]["status"] == "completed"
    assert reviewed["review"]["verdict"] == "REFINED"
    assert reviewed["review"]["reviewer_model"] != reviewed["model"]
    prs = Presentation(str(tmp_path / "packets" / "page-xyz" / "deck.pptx"))
    assert prs.slides[1].shapes[8].text_frame.text.strip() == "Key gate precedes live audio test."


def test_auth_store_and_per_account_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ACCOUNTS_DIR", tmp_path / "data" / "accounts")
    monkeypatch.setattr(auth, "WORKSPACES_DIR", tmp_path / "data" / "workspaces")

    acc = auth.create_account("alice", "secret123", initial_keys={"NVIDIA_API_KEY": "nvapi-123456"})
    assert acc["username"] == "alice"
    assert auth.authenticate("alice", "secret123") is not None

    # Verify default accounts seeding (teja, sathwik, kanchi)
    auth.ensure_default_accounts()
    for uname in ("Teja", "sathwik", "Kanchi"):
        assert auth.authenticate(uname, "123456") is not None
    assert auth.authenticate("alice", "wrongpass") is None

    tok = auth.sign_session("alice")
    assert auth.verify_session(tok) == "alice"
    assert auth.verify_session(tok + "tamper") is None

    updated = auth.update_account_keys("alice", {"GROQ_API_KEY": "gsk-999999", "NVIDIA_API_KEY": ""})
    masked = auth.mask_keys(updated["keys"])
    assert masked["NVIDIA_API_KEY"]["configured"] is False
    assert masked["GROQ_API_KEY"]["configured"] is True
    assert masked["GROQ_API_KEY"]["preview"].endswith("9999")

    # Simulate Vercel cold start wiping local /tmp files and restoring from encrypted vault cookie
    vault_tok = auth.encrypt_vault(updated)
    (tmp_path / "data" / "accounts" / "alice.json").unlink()
    assert auth.get_account("alice") is None
    restored = auth.restore_from_vault(vault_tok)
    assert restored is not None
    assert restored["keys"]["GROQ_API_KEY"] == "gsk-999999"
    assert auth.authenticate("alice", "secret123") is not None

    # Verify default accounts seeding (teja, sathwik, kanchi)
    auth.ensure_default_accounts()
    for uname in ("Teja", "sathwik", "Kanchi"):
        assert auth.authenticate(uname, "123456") is not None


def test_vercel_entrypoint_imports_handler(monkeypatch):
    import importlib.util
    monkeypatch.setenv("VERCEL", "1")
    spec = importlib.util.spec_from_file_location("vercel_entry", Path(__file__).resolve().parent.parent / "api" / "index.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert issubclass(mod.handler, ui.ApplyBotUIHandler)


def test_http_server_auth_keys_and_state(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "ROOT", tmp_path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ACCOUNTS_DIR", tmp_path / "data" / "accounts")
    monkeypatch.setattr(auth, "WORKSPACES_DIR", tmp_path / "data" / "workspaces")
    monkeypatch.setattr(ui, "_SCHEMA_DBS", {"db-s"})
    monkeypatch.setattr(ui, "_refresh_env", lambda: None)
    monkeypatch.setattr(ui.s, "ensure_dbs", lambda: {"shortlist": "db-s", "tracker": "db-t", "attention": "db-a", "runs": "db-r"})
    monkeypatch.setattr(ui.s, "rows", lambda db: [_sample_notion_row()] if db == "db-s" else [])

    server = ThreadingHTTPServer(("127.0.0.1", 0), ui.ApplyBotUIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        with opener.open(f"http://127.0.0.1:{port}/") as resp:
            assert resp.status == 200
            assert "ApplyBot" in resp.read().decode()

        with pytest.raises(urllib.error.HTTPError) as exc:
            opener.open(f"http://127.0.0.1:{port}/api/state")
        assert exc.value.code == 401

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/auth/register",
            data=json.dumps({"username": "bob", "password": "password123"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req) as resp:
            reg = json.loads(resp.read().decode())
            assert reg["authenticated"] is True
            assert reg["username"] == "bob"

        kreq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/account/keys",
            data=json.dumps({"keys": {"NOTION_TOKEN": "ntn_test1234", "NVIDIA_API_KEY": "nvapi-abcd1234"}}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(kreq) as resp:
            kres = json.loads(resp.read().decode())
            assert kres["notion_ok"] is True
            assert kres["keys_masked"]["NVIDIA_API_KEY"]["configured"] is True

        with opener.open(f"http://127.0.0.1:{port}/api/state") as resp:
            state = json.loads(resp.read().decode())
            assert state["username"] == "bob"
            assert state["nvidia_configured"] is True
            assert len(state["shortlist"]) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_per_account_latex_meta_and_vercel_cold_start_restore(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("APPLYBOT_SECRET", "vercel-test-secret")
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
    cj_sathwik = http.cookiejar.CookieJar()
    cj_kanchi = http.cookiejar.CookieJar()
    op_s = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj_sathwik))
    op_k = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj_kanchi))
    try:
        # Login sathwik & kanchi separately
        for op, uname in ((op_s, "sathwik"), (op_k, "kanchi")):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/auth/login",
                data=json.dumps({"username": uname, "password": "123456"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with op.open(req) as r:
                assert json.loads(r.read().decode())["username"] == uname

        # Sathwik saves keys + LaTeX + account info
        kreq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/account/keys",
            data=json.dumps({"keys": {"NVIDIA_API_KEY": "nvapi-sathwik-9999"}}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with op_s.open(kreq) as r:
            assert json.loads(r.read().decode())["keys_masked"]["NVIDIA_API_KEY"]["configured"] is True

        latex = r"""
\documentclass{article}
\begin{document}
\textbf{\Huge Sathwik Nandala}
\section{Experience}
\resumeSubheading{GrowthCo}{2024--2026}{Product Manager}{Hyderabad}
\resumeItem{Cut signup drop-off by 22% across mobile onboarding.}
\end{document}
"""
        preq = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/profile",
            data=json.dumps({
                "text": latex,
                "filename": "sathwik.tex",
                "meta": {"full_name": "Sathwik Nandala", "email": "sathwik@example.com", "target_role": "APM"},
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with op_s.open(preq) as r:
            prof = json.loads(r.read().decode())
            assert prof["name"] == "Sathwik Nandala"
            assert prof["has_latex"] is True
            assert prof["meta"]["email"] == "sathwik@example.com"

        # Kanchi remains isolated
        with op_k.open(f"http://127.0.0.1:{port}/api/state") as r:
            kst = json.loads(r.read().decode())
            assert kst["username"] == "kanchi"
            assert kst["nvidia_configured"] is False
            assert kst["profile_is_sample"] is True
            assert kst["candidate_name"] == "Kanchi"

        # Simulate Vercel cold start wiping /tmp + re-running ensure_default_accounts()
        shutil.rmtree(tmp_path / "data")
        auth.ensure_default_accounts()

        # Sathwik still has BOTH saved keys and saved LaTeX/profile on next request!
        with op_s.open(f"http://127.0.0.1:{port}/api/state") as r:
            sst = json.loads(r.read().decode())
            assert sst["nvidia_configured"] is True
            assert sst["profile_is_sample"] is False
            assert sst["candidate_name"] == "Sathwik Nandala"

        with op_s.open(f"http://127.0.0.1:{port}/api/profile") as r:
            sprof = json.loads(r.read().decode())
            assert sprof["has_latex"] is True
            assert "Sathwik Nandala" in sprof["latex"]
            assert sprof["meta"]["email"] == "sathwik@example.com"

        # Rendered PPT uses Sathwik's account name rather than hardcoded name
        spec = json.loads(json.dumps({
            "feature_name": "Fast KYC", "company": "Groww", "exact_role": "PM", "month_year": "Dec 2026",
            **{f"slide_{i:02d}": {"title": f"Slide {i} title."} for i in range(1, 11)},
            "summary_lines": ["1", "2", "3"], "founder_outreach": "hi", "hr_outreach": "hi",
        }))
        out = tmp_path / "sathwik_deck.pptx"
        pb.render_template_pptx(spec, out, candidate_name="Sathwik Nandala")
        prs = Presentation(str(out))
        assert prs.slides[0].shapes[8].text_frame.text == "Sathwik Nandala"
    finally:
        server.shutdown()
        server.server_close()
