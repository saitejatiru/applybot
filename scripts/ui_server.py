#!/usr/bin/env python3
"""Local Web UI server for ApplyBot:
- Per-account login & isolated API key storage (auth_store.py)
- Mirrors Notion databases per account
- Step 1: Deep web research + 5 ranked ideas
- Step 2: 10-slide Recruiter_Product_Pitch_Master_Template.pptx + second-model review & condensation

Run (from applybot/):  .venv/bin/python scripts/ui_server.py [--host 127.0.0.1] [--port 8765]
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent))
import auth_store as auth  # noqa: E402
import job_filters as jf  # noqa: E402
import packet as pkt  # noqa: E402
import pitch_builder as pb  # noqa: E402
import sweep as s  # noqa: E402
import ui_store as ustore  # noqa: E402
try:
    from profile_bank import ProfileBank, build_index  # noqa: E402
except ImportError:
    ProfileBank = None  # type: ignore
    build_index = None  # type: ignore

ROOT = s.ROOT
UI_DIR = ROOT / "ui"
_WRITABLE_BASE = Path("/tmp/applybot_data") if os.environ.get("VERCEL") else s.DATA
CACHE_DIR = _WRITABLE_BASE / "ui_cache"
IDEAS_DIR = _WRITABLE_BASE / "ideas"
PACKETS_DIR = (_WRITABLE_BASE / "packets") if os.environ.get("VERCEL") else (ROOT / "out" / "packets")

STAGES = ("Inbox", "Shortlisted", "Finalized", "Skipped")
TRACKER_STATUSES = ("To send", "Sent", "Replied", "Bounced")

NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

MODEL_OPTIONS = [
    {"id": "auto", "label": "Auto: Fast + Accurate (Nemotron 3.5 Super -> Nemotron 3 Ultra -> Groq)"},
    {"id": "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", "label": "NVIDIA · Nemotron 3.5 Super 120B (Fast, Recommended)"},
    {"id": "nvidia:nvidia/nemotron-3-ultra-550b-a55b", "label": "NVIDIA · Nemotron 3 Ultra 550B (Fast, Deep)"},
    {"id": "nvidia:mistralai/mistral-large-4-1t-a52b", "label": "NVIDIA · Mistral Large 4 1T"},
    {"id": "nvidia:moonshotai/kimi-k3.1-pro", "label": "NVIDIA · Kimi K3.1 Pro"},
    {"id": "nvidia:z-ai/glm-5.3-flash", "label": "NVIDIA · GLM 5.3 Flash"},
    {"id": "groq:openai/gpt-oss-120b", "label": "Groq · GPT-OSS 120B (Fast Fallback)"},
]
AUTO_NVIDIA_CHAIN = (
    "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia:nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia:mistralai/mistral-large-4-1t-a52b",
    "nvidia:moonshotai/kimi-k3.1-pro",
)
GROQ_CHAIN = tuple(f"groq:{m}" for m in s.GROQ_MODELS)
PACKET_FILES = ("deck.pptx", "outreach.md", "deck_spec.json", "result.json", "deck.pdf")
SESSION_COOKIE = "applybot_session"
VAULT_COOKIE = "applybot_vault"
PROFILE_COOKIE = "applybot_prof"
FILTERS_COOKIE = "applybot_filters"
NOTION_PROFILE_TITLE = "ApplyBot Account Profile"

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
_SCHEMA_DBS: set[str] = set()
_BANK_LOCK = threading.Lock()
_BANKS: dict[str, ProfileBank] = {}
_RUN_LOCK = threading.Lock()
_RUN_STATE = {"running": False, "task": None, "started_at": None, "finished_at": None, "exit_code": None, "output": ""}
_WS_CTX = threading.local()


def _refresh_env() -> None:
    """Load any newly set non-empty keys from .env when running without an account session."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        val = v.strip().strip('"').strip("'")
        if val and not os.environ.get(k.strip()):
            os.environ[k.strip()] = val


def _ws() -> dict[str, Path] | None:
    return getattr(_WS_CTX, "paths", None)


def _current_username() -> str:
    return getattr(_WS_CTX, "username", "") or ""


def _active_ideas_dir() -> Path:
    ws = _ws()
    return ws["ideas_dir"] if ws else IDEAS_DIR


def _active_cache_dir() -> Path:
    ws = _ws()
    return ws["cache_dir"] if ws else CACHE_DIR


def _active_packets_dir() -> Path:
    ws = _ws()
    return ws["packets_dir"] if ws else PACKETS_DIR


def _active_profile_dir() -> Path | None:
    ws = _ws()
    return ws["profile_dir"] if ws else None


def _active_runs_log() -> Path:
    ws = _ws()
    return ws["runs_jsonl"] if ws else (s.DATA / "runs.jsonl")


def _shortlist_path() -> Path:
    ws = _ws()
    return ws["shortlist_json"] if ws else (_WRITABLE_BASE / "shortlist.json")


def _tracker_path() -> Path:
    ws = _ws()
    return ws["tracker_json"] if ws else (_WRITABLE_BASE / "tracker.json")


def _attention_path() -> Path:
    ws = _ws()
    return ws["attention_json"] if ws else (_WRITABLE_BASE / "attention.json")


def _enrich_ui_card(raw: dict) -> dict:
    """Ensure local UI shortlist cards expose consistent computed UI flags."""
    card = dict(raw)
    pid = str(card.get("id") or "")
    saved = load_saved_ideas(pid)
    pkt_info = load_packet_info(pid)
    reasons = card.get("reasons")
    if isinstance(reasons, str):
        reasons = [re.sub(r"^\d+\.\s*", "", ln).strip() for ln in reasons.splitlines() if ln.strip()]
    elif not isinstance(reasons, list):
        reasons = list(card.get("reasons_list") or [])
    chosen_idea = card.get("chosen_idea") or ""
    if not chosen_idea and saved and saved.get("selected_index"):
        idx = saved["selected_index"]
        match = next((i for i in saved.get("ideas", []) if i.get("index") == idx), None)
        if match:
            chosen_idea = match.get("feature_name") or match.get("title", "")
    stage = card.get("stage") if card.get("stage") in STAGES else ("Shortlisted" if card.get("build") else "Inbox")
    card["reasons"] = reasons
    card["stage"] = stage
    card["build"] = stage in ("Shortlisted", "Finalized")
    card["chosen_idea"] = chosen_idea
    card["has_ideas"] = bool(saved and saved.get("ideas"))
    card["selected_idea_index"] = (saved or {}).get("selected_index")
    card["has_packet"] = pkt_info is not None
    card.setdefault("reply_chance", card.get("fit") or 50)
    card.setdefault("band", "Medium")
    card.setdefault("fit", 50)
    return card


def _get_bank() -> ProfileBank | None:
    """Lazy-load ProfileBank for the active workspace (or default index)."""
    if ProfileBank is None:
        return None
    ws = _ws()
    idx_dir = ws["profile_index"] if ws else (ROOT / "data" / "profile_index")
    key = str(idx_dir)
    with _BANK_LOCK:
        if key not in _BANKS and (idx_dir / "meta.json").exists():
            _BANKS[key] = ProfileBank.load(idx_dir)
        return _BANKS.get(key)


def ensure_ui_schema() -> dict:
    """Ensure Notion databases exist and Shortlist has UI Stage / Chosen idea / Website / Role properties."""
    ids = s.ensure_dbs()
    shortlist_id = ids["shortlist"]
    with _SCHEMA_LOCK:
        if _SCHEMA_READY or shortlist_id in _SCHEMA_DBS:
            return ids
        db = s.notion("GET", f"databases/{shortlist_id}")
        props = db.get("properties", {})
        patch = {}
        if "Stage" not in props:
            patch["Stage"] = s.sel(*STAGES)
        if "Chosen idea" not in props:
            patch["Chosen idea"] = {"rich_text": {}}
        if "Website" not in props:
            patch["Website"] = {"url": {}}
        if "Role" not in props:
            patch["Role"] = {"rich_text": {}}
        if patch:
            s.notion("PATCH", f"databases/{shortlist_id}", {"properties": patch})
        _SCHEMA_DBS.add(shortlist_id)
    return ids


def _prop_text(row: dict, name: str) -> str:
    p = row.get("properties", {}).get(name, {})
    ptype = p.get("type")
    if ptype in ("title", "rich_text"):
        return "".join(t.get("plain_text", "") for t in (p.get(ptype) or []))
    if ptype == "select":
        return (p.get("select") or {}).get("name") or ""
    if ptype == "email":
        return p.get("email") or ""
    if ptype == "url":
        return p.get("url") or ""
    if ptype == "date":
        return (p.get("date") or {}).get("start") or ""
    if ptype == "number":
        v = p.get("number")
        return "" if v is None else str(v)
    return ""


def _prop_num(row: dict, name: str) -> int | float | None:
    return (row.get("properties", {}).get(name) or {}).get("number")


def _prop_bool(row: dict, name: str) -> bool:
    return bool((row.get("properties", {}).get(name) or {}).get("checkbox"))


def _safe_id(page_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", page_id)


def _ideas_path(page_id: str) -> Path:
    return _active_ideas_dir() / f"{_safe_id(page_id)}.json"


def _packet_dir(page_id: str) -> Path:
    return _active_packets_dir() / _safe_id(page_id)


def load_saved_ideas(page_id: str) -> dict | None:
    p = _ideas_path(page_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def save_ideas(page_id: str, payload: dict) -> None:
    d = _active_ideas_dir()
    d.mkdir(parents=True, exist_ok=True)
    _ideas_path(page_id).write_text(json.dumps(payload, indent=2))


def load_packet_info(page_id: str) -> dict | None:
    folder = _packet_dir(page_id)
    res_file = folder / "result.json"
    if not res_file.is_file():
        return None
    try:
        res = json.loads(res_file.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    outreach_md = (folder / "outreach.md").read_text() if (folder / "outreach.md").is_file() else ""
    deck_spec = None
    if (folder / "deck_spec.json").is_file():
        try:
            deck_spec = json.loads((folder / "deck_spec.json").read_text())
        except (OSError, json.JSONDecodeError):
            pass
    pptx_b64 = ""
    pptx_path = folder / "deck.pptx"
    if pptx_path.is_file() and pptx_path.stat().st_size <= 1_500_000:
        try:
            pptx_b64 = base64.b64encode(pptx_path.read_bytes()).decode("ascii")
        except OSError:
            pptx_b64 = ""
    return {
        **res,
        "outreach_md": outreach_md,
        "deck_spec": deck_spec,
        "pptx_base64": pptx_b64,
        "download_urls": {
            fn: f"/api/jobs/{_safe_id(page_id)}/packet/{fn}"
            for fn in PACKET_FILES
            if (folder / fn).is_file()
        },
    }


def parse_shortlist_row(row: dict) -> dict:
    """Convert a Notion Shortlist page row into a clean UI dict."""
    pid = row["id"]
    name = _prop_text(row, "Name")
    company = _prop_text(row, "Company")
    role = _prop_text(row, "Role") or name
    if role == name and " · " in name:
        c_part, _, r_part = name.partition(" · ")
        company = company or c_part.strip()
        role = r_part.strip()
    link = _prop_text(row, "Link")
    apply_url = _prop_text(row, "Apply")
    website = _prop_text(row, "Website") or s.resolve_company_website(company, None, link, apply_url, lookup_web=False)
    build = _prop_bool(row, "Build")
    raw_stage = _prop_text(row, "Stage")
    stage = raw_stage if raw_stage in STAGES else ("Shortlisted" if build else "Inbox")
    saved = load_saved_ideas(pid)
    chosen_idea = _prop_text(row, "Chosen idea")
    if not chosen_idea and saved and saved.get("selected_index"):
        idx = saved["selected_index"]
        match = next((i for i in saved.get("ideas", []) if i.get("index") == idx), None)
        if match:
            chosen_idea = match.get("feature_name") or match.get("title", "")
    reasons_raw = _prop_text(row, "Reasons")
    reasons = [re.sub(r"^\d+\.\s*", "", ln).strip() for ln in reasons_raw.splitlines() if ln.strip()]
    pkt_info = load_packet_info(pid)
    return {
        "id": pid,
        "name": name,
        "company": company,
        "role": role,
        "website": website,
        "reply_chance": _prop_num(row, "Reply chance") or 0,
        "band": _prop_text(row, "Band") or "Low",
        "fit": _prop_num(row, "Fit %") or 0,
        "location": _prop_text(row, "Location"),
        "reasons": reasons,
        "link": link,
        "apply": apply_url,
        "posted": _prop_text(row, "Posted"),
        "added": _prop_text(row, "Added"),
        "source": _prop_text(row, "Source"),
        "dedup_key": _prop_text(row, "Dedup key"),
        "build": build,
        "stage": stage,
        "chosen_idea": chosen_idea,
        "has_ideas": bool(saved and saved.get("ideas")),
        "selected_idea_index": (saved or {}).get("selected_index"),
        "has_packet": pkt_info is not None,
        "notion_url": row.get("url", ""),
    }


def parse_tracker_row(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": _prop_text(row, "Name"),
        "email": _prop_text(row, "Email"),
        "company": _prop_text(row, "Company"),
        "status": _prop_text(row, "Status") or "To send",
        "sent_at": _prop_text(row, "Sent at"),
        "reply_at": _prop_text(row, "Reply at"),
        "notion_url": row.get("url", ""),
    }


def parse_attention_row(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": _prop_text(row, "Name"),
        "source": _prop_text(row, "Source"),
        "error": _prop_text(row, "Error"),
        "when": _prop_text(row, "When"),
        "done": _prop_bool(row, "Done"),
        "notion_url": row.get("url", ""),
    }


def parse_run_row(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": _prop_text(row, "Name"),
        "ref": _prop_text(row, "Ref"),
        "count": _prop_num(row, "Count") or 0,
        "when": _prop_text(row, "When"),
    }


def parse_blocks(blocks: list[dict]) -> dict:
    """Extract score split, hypothesis, news links, and full job text from Notion page blocks."""
    split_line = ""
    hypothesis = ""
    news_links: list[dict] = []
    job_chunks: list[str] = []
    in_job_text = False

    for blk in blocks:
        btype = blk.get("type")
        content = blk.get(btype) or {}
        rich = content.get("rich_text") or []
        text = "".join(t.get("plain_text", "") for t in rich).strip()
        if btype == "heading_3" and text.lower() == "job text":
            in_job_text = True
            continue
        if in_job_text:
            if text:
                job_chunks.append(text)
            continue
        if btype == "bulleted_list_item":
            url = next((t.get("text", {}).get("link", {}).get("url") for t in rich if (t.get("text") or {}).get("link")), "")
            if not url:
                url = next((t.get("href") for t in rich if t.get("href")), "")
            if text:
                news_links.append({"title": text, "url": url or ""})
        elif text.startswith("Reply chance ") and "Fit " in text:
            split_line = text
        elif text.startswith("Idea to check"):
            hypothesis = re.sub(r"^Idea to check(?:\s*\(hypothesis\))?:\s*", "", text).strip()

    parts = {}
    for label, key in (("Fit", "fit"), ("Problem", "problem"), ("Edge", "edge"), ("Reachable", "reachable"), ("Timing", "timing")):
        m = re.search(rf"{label}\s+(\d+)/(\d+)", split_line)
        if m:
            parts[key] = {"score": int(m.group(1)), "max": int(m.group(2))}

    return {
        "split_line": split_line,
        "parts": parts,
        "hypothesis": hypothesis,
        "news_links": news_links,
        "job_text": "\n".join(job_chunks).strip(),
    }


def fetch_page_blocks(page_id: str, refresh: bool = False) -> dict:
    """Fetch and cache Notion page blocks for a job card."""
    cache_dir = _active_cache_dir()
    cache_file = cache_dir / f"{_safe_id(page_id)}.json"
    if not refresh and cache_file.exists():
        try:
            return json.loads(cache_file.read_text())
        except (OSError, json.JSONDecodeError):
            pass

    all_blocks, cursor = [], None
    while True:
        qs = f"?page_size=100{f'&start_cursor={cursor}' if cursor else ''}"
        d = s.notion("GET", f"blocks/{page_id}/children{qs}")
        all_blocks.extend(d.get("results", []))
        if not d.get("has_more"):
            break
        cursor = d.get("next_cursor")

    parsed = parse_blocks(all_blocks)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(parsed, indent=2))
    return parsed


def get_job_detail(page_id: str, refresh: bool = False) -> dict:
    """Return full job metadata, cached/local job text, Step 1 research/ideas, and Step 2 deck info."""
    local_cards = ustore.load_list(_shortlist_path())
    local_card = next((c for c in local_cards if str(c.get("id")) == str(page_id)), None)
    if local_card and (local_card.get("job_text") or str(page_id).startswith("ui-") or not s.get_env("NOTION_TOKEN")):
        enriched = _enrich_ui_card(local_card)
        return {
            **enriched,
            "job_text": enriched.get("job_text") or "",
            "hypothesis": enriched.get("hypothesis") or "",
            "reply_split": enriched.get("reply_split") or "",
            "news_links": enriched.get("news_links") or [],
            "ideas_doc": load_saved_ideas(page_id),
            "packet": load_packet_info(page_id),
        }
    page = s.notion("GET", f"pages/{page_id}")
    card = parse_shortlist_row(page)
    details = fetch_page_blocks(page_id, refresh=refresh)
    return {
        **card,
        **details,
        "ideas_doc": load_saved_ideas(page_id),
        "packet": load_packet_info(page_id),
    }


# ---------------------------------------------------------------- LLM routing (NVIDIA NIM + Groq)

def extract_json_object(text: str) -> dict:
    """Strip optional reasoning tags or code fences and parse the first JSON object."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(cleaned[start:end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("Model response did not contain a valid JSON object")


def _model_candidates(model_choice: str | None, exclude_model: str | None = None) -> list[str]:
    if _ws() is None:
        _refresh_env()
    has_nv = bool(s.get_env("NVIDIA_API_KEY"))
    has_groq = bool(s.get_env("GROQ_API_KEY"))
    choice = (model_choice or "auto").strip()
    order: list[str] = []
    if choice != "auto":
        spec = choice if ":" in choice else f"nvidia:{choice}"
        order.append(spec)
    if has_nv:
        for m in AUTO_NVIDIA_CHAIN:
            if m not in order:
                order.append(m)
    if has_groq:
        for m in GROQ_CHAIN:
            if m not in order:
                order.append(m)
    avail = [
        m for m in order
        if (m.startswith("nvidia:") and has_nv) or (m.startswith("groq:") and has_groq)
    ]
    if exclude_model and exclude_model in avail and len(avail) > 1:
        avail = [m for m in avail if m != exclude_model] + [exclude_model]
    return avail


def call_llm_json(
    messages: list[dict],
    validator,
    model_choice: str | None = "auto",
    exclude_model: str | None = None,
    temperature: float = 0.35,
    max_tokens: int = 3600,
    timeout: int | None = None,
):
    """Call NVIDIA NIM (preferred when NVIDIA_API_KEY is set) with Groq fallback, validating JSON."""
    candidates = _model_candidates(model_choice, exclude_model=exclude_model)
    if not candidates:
        raise RuntimeError("No LLM API key configured for this account (open API Keys to add NVIDIA or Groq key)")

    req_timeout = timeout or (22 if os.environ.get("VERCEL") else 40)
    started = time.monotonic()
    last_err = "No model succeeded"
    for spec in candidates:
        if os.environ.get("VERCEL") and (time.monotonic() - started) > 42.0:
            break
        provider, model_id = spec.split(":", 1)
        url = NVIDIA_URL if provider == "nvidia" else GROQ_URL
        key = s.get_env("NVIDIA_API_KEY") if provider == "nvidia" else s.get_env("GROQ_API_KEY")
        body: dict = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if provider == "groq":
            body["response_format"] = {"type": "json_object"}
            body["max_completion_tokens"] = max_tokens
            body["reasoning_effort"] = "low"
            body.pop("max_tokens", None)
        else:
            body["response_format"] = {"type": "json_object"}
            if model_id.startswith("nvidia/nemotron-"):
                body["chat_template_kwargs"] = {"enable_thinking": False}

        for attempt in range(2):
            try:
                resp = s.get_json(url, method="POST", headers={"Authorization": f"Bearer {key}"}, body=body, tries=1, timeout=req_timeout)
                msg = ((resp.get("choices") or [{}])[0].get("message") or {})
                raw_text = msg.get("content") or msg.get("reasoning_content") or ""
                if not isinstance(raw_text, str) or not raw_text.strip():
                    raise ValueError("Empty model response")
                parsed = extract_json_object(raw_text)
                return validator(parsed), spec
            except RuntimeError as exc:
                if attempt == 0 and "400" in str(exc) and ("response_format" in body or "chat_template_kwargs" in body):
                    body.pop("response_format", None)
                    body.pop("chat_template_kwargs", None)
                    continue
                last_err = f"{spec}: {exc}"
                break
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                last_err = f"{spec}: {exc}"
                break
    raise RuntimeError(last_err)


def _hydrate_inline_context(page_id: str, body: dict) -> None:
    """Seed local/ephemeral workspace from client payload if a fresh Vercel container lacks the card/ideas."""
    job_card = body.get("job_card")
    if isinstance(job_card, dict) and str(job_card.get("id") or "") == str(page_id):
        spath = _shortlist_path()
        existing = ustore.load_list(spath)
        if not any(str(c.get("id")) == str(page_id) for c in existing):
            merged, added = ustore.merge_cards(existing, [job_card])
            if added:
                ustore.save_list(spath, merged)
    ideas_doc = body.get("ideas_doc")
    if isinstance(ideas_doc, dict) and ideas_doc.get("ideas") and not load_saved_ideas(page_id):
        save_ideas(page_id, ideas_doc)
    deck_spec = body.get("deck_spec")
    if isinstance(deck_spec, dict) and not (_packet_dir(page_id) / "deck_spec.json").is_file():
        pdir = _packet_dir(page_id)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "deck_spec.json").write_text(json.dumps(deck_spec, indent=2), encoding="utf-8")


def review_packet_for_job(page_id: str, body: dict | None = None) -> dict:
    """Run deferred second-model review on an existing deck_spec and re-render deck.pptx."""
    if isinstance(body, dict):
        _hydrate_inline_context(page_id, body)
    pdir = _packet_dir(page_id)
    spec_file = pdir / "deck_spec.json"
    if not spec_file.is_file():
        raise ValueError("Deck spec not found — build PPTX first")
    spec = json.loads(spec_file.read_text(encoding="utf-8"))
    res_file = pdir / "result.json"
    prev_res = json.loads(res_file.read_text(encoding="utf-8")) if res_file.is_file() else {}
    used_model = prev_res.get("model") or ""
    detail = get_job_detail(page_id)
    refined_spec, review_info = pb.review_and_refine_deck(spec, detail, call_llm_json, used_model)
    profile = pb.get_candidate_profile(_active_profile_dir(), username=_current_username())
    pb.finalize_deck_outputs(refined_spec, pdir, used_model=used_model, review_info=review_info, profile=profile)
    return load_packet_info(page_id) or {"review": review_info}


# ---------------------------------------------------------------- Step 1 & Step 2

def generate_ideas_for_job(
    page_id: str,
    regenerate: bool = False,
    model_choice: str | None = "auto",
    website: str | None = None,
) -> dict:
    """Step 1: Run 12+ public web searches/fetches + synthesize brief and 5 ranked improvement ideas."""
    if not regenerate:
        existing = load_saved_ideas(page_id)
        if existing and existing.get("research_brief") and len(existing.get("ideas", [])) == 5:
            return existing

    detail = get_job_detail(page_id)
    doc = pb.run_step1_research(
        detail,
        call_llm_json,
        website=website,
        model_choice=model_choice,
        profile_dir=_active_profile_dir(),
        username=_current_username(),
    )
    prev = load_saved_ideas(page_id) or {}
    if not regenerate and prev.get("selected_index"):
        doc["selected_index"] = prev["selected_index"]
    save_ideas(page_id, doc)
    return doc


def build_packet_for_job(
    page_id: str,
    model_choice: str | None = "auto",
    selected_index: int | None = None,
    custom_idea: str | None = None,
) -> dict:
    """Step 2: Build the 10-slide editable PPTX, cross-review with a second model, and render."""
    detail = get_job_detail(page_id)
    ideas_doc = load_saved_ideas(page_id)
    if selected_index is not None and ideas_doc:
        ideas_doc["selected_index"] = selected_index
        save_ideas(page_id, ideas_doc)

    result = pb.run_step2_build_deck(
        detail,
        ideas_doc,
        call_llm_json,
        _packet_dir(page_id),
        selected_index=selected_index,
        custom_idea=custom_idea,
        model_choice=model_choice,
        profile_dir=_active_profile_dir(),
        username=_current_username(),
    )
    pkt.append_event(
        _active_runs_log(),
        {
            "ts": result["built_at"],
            "event": "packet_built",
            "packet_id": _safe_id(page_id)[:12],
            "check": "passed",
            "quality": "template_10",
            "band": "High",
            "total": 0,
            "has_email_a": True,
            "contacts": 2,
            "warnings": len(result["qa"].get("placeholders_to_verify") or []),
        },
    )
    return load_packet_info(page_id) or result


# ---------------------------------------------------------------- State & Notion mutations

def update_job_stage(
    page_id: str,
    stage: str,
    chosen_idea: str | None = None,
    generate: bool = False,
    model_choice: str | None = "auto",
    website: str | None = None,
) -> dict:
    """Update a Shortlist job's Stage and Build flag in UI store (and optionally Notion), optionally running Step 1."""
    if stage not in STAGES:
        raise ValueError(f"Invalid stage: {stage}")
    spath = _shortlist_path()
    cards = ustore.load_list(spath)
    updated_local = None
    for c in cards:
        if str(c.get("id")) == str(page_id):
            c["stage"] = stage
            c["build"] = stage in ("Shortlisted", "Finalized")
            if chosen_idea is not None:
                c["chosen_idea"] = chosen_idea
            if website:
                c["website"] = website
            updated_local = c
            break
    if updated_local is not None:
        ustore.save_list(spath, cards)

    updated_page = None
    if (s.get_env("NOTION_TOKEN") or updated_local is None) and not str(page_id).startswith("ui-"):
        try:
            ensure_ui_schema()
            props: dict = {
                "Stage": {"select": {"name": stage}},
                "Build": {"checkbox": stage in ("Shortlisted", "Finalized")},
            }
            if chosen_idea is not None:
                props["Chosen idea"] = s.rt(chosen_idea)
            updated_page = s.notion("PATCH", f"pages/{page_id}", {"properties": props})
        except Exception:
            if updated_local is None:
                updated_page = None

    if updated_local is None and updated_page is None:
        raise ValueError(f"Job '{page_id}' not found")

    existing = load_saved_ideas(page_id)
    if generate or (stage == "Shortlisted" and not (existing and existing.get("research_brief"))):
        ideas_doc = generate_ideas_for_job(page_id, regenerate=False, model_choice=model_choice, website=website)
    else:
        ideas_doc = existing
    card = _enrich_ui_card(updated_local) if updated_local is not None else parse_shortlist_row(updated_page)
    card["ideas_doc"] = ideas_doc
    card["packet"] = load_packet_info(page_id)
    return card


def select_idea_for_job(
    page_id: str,
    index: int,
    finalize: bool = True,
    build_deck: bool = False,
    custom_idea: str | None = None,
    model_choice: str | None = "auto",
) -> dict:
    """Select one of the 5 Step-1 ideas, mark Finalized in UI/Notion, and optionally run Step 2."""
    doc = load_saved_ideas(page_id)
    if not doc:
        raise ValueError("Run Step 1 research & 5 ideas first")
    match = next((i for i in doc.get("ideas", []) if i.get("index") == index), None)
    if not match:
        raise ValueError(f"Idea #{index} not found")
    doc["selected_index"] = index
    save_ideas(page_id, doc)
    name = match.get("feature_name") or match.get("title") or f"Idea #{index}"
    sol = match.get("proposed_solution") or match.get("pitch") or ""
    chosen_text = f"{name} — {custom_idea or sol}"

    if finalize:
        card = update_job_stage(page_id, "Finalized", chosen_idea=chosen_text, generate=False)
    else:
        spath = _shortlist_path()
        cards = ustore.load_list(spath)
        local_card = None
        for c in cards:
            if str(c.get("id")) == str(page_id):
                c["chosen_idea"] = chosen_text
                local_card = c
                break
        if local_card is not None:
            ustore.save_list(spath, cards)
            card = _enrich_ui_card(local_card)
        elif s.get_env("NOTION_TOKEN") and not str(page_id).startswith("ui-"):
            ensure_ui_schema()
            page = s.notion("PATCH", f"pages/{page_id}", {"properties": {"Chosen idea": s.rt(chosen_text)}})
            card = parse_shortlist_row(page)
        else:
            raise ValueError(f"Job '{page_id}' not found")
        card["ideas_doc"] = doc

    if build_deck:
        card["packet"] = build_packet_for_job(page_id, model_choice=model_choice, selected_index=index, custom_idea=custom_idea)
        card["has_packet"] = True
    else:
        card["packet"] = load_packet_info(page_id)
    return card


def get_full_state(username: str | None = None) -> dict:
    """Load per-account UI shortlist/tracker/attention directly from workspace JSON, optionally merging Notion."""
    if _ws() is None:
        _refresh_env()
    has_notion = bool(s.get_env("NOTION_TOKEN"))
    notion_error = None
    local_cards = ustore.load_list(_shortlist_path())
    tracker = ustore.load_list(_tracker_path())
    attention = ustore.load_list(_attention_path())
    runs: list[dict] = []

    if has_notion:
        try:
            _maybe_restore_profile_from_notion(acc_name=username)
            ids = ensure_ui_schema()
            notion_shortlist = [parse_shortlist_row(r) for r in s.rows(ids["shortlist"])]
            merged_cards, added_from_notion = ustore.merge_cards(local_cards, notion_shortlist)
            if added_from_notion:
                ustore.save_list(_shortlist_path(), merged_cards)
            local_cards = merged_cards
            notion_tracker = [parse_tracker_row(r) for r in s.rows(ids["tracker"])]
            if notion_tracker and not tracker:
                tracker = notion_tracker
            notion_att = [parse_attention_row(r) for r in s.rows(ids["attention"])]
            if notion_att:
                seen_att_ids = {str(a.get("id")) for a in attention}
                attention = attention + [a for a in notion_att if str(a.get("id")) not in seen_att_ids]
            runs = [parse_run_row(r) for r in s.rows(ids["runs"])]
        except Exception as exc:
            notion_error = str(exc)

    shortlist = [_enrich_ui_card(c) for c in local_cards]
    shortlist.sort(key=lambda c: (
        0 if c["stage"] == "Finalized" else (1 if c["stage"] == "Shortlisted" else (2 if c["stage"] == "Inbox" else 3)),
        -(c.get("reply_chance") or 0),
        -(c.get("fit") or 0),
    ))

    local_runs = []
    runs_file = _active_runs_log()
    if runs_file.exists():
        for line in runs_file.read_text().splitlines()[-30:]:
            try:
                local_runs.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        local_runs.reverse()

    profile = pb.get_candidate_profile(_active_profile_dir(), username=username or "")
    ws = _ws()
    filters = jf.load_filters(ws["filters_json"] if ws else None)
    acc = auth.get_account(username) if username else None
    keys_masked = auth.mask_keys((acc or {}).get("keys") or {}) if acc else {}

    return {
        "username": username,
        "candidate_name": profile["name"],
        "profile_meta": profile.get("meta") or {},
        "filters": filters,
        "filter_presets": {k: {"label": v["label"], "filters": v["filters"]} for k, v in jf.FILTER_PRESETS.items()},
        "all_sources": list(jf.ALL_SOURCE_GROUPS),
        "shortlist": shortlist,
        "tracker": tracker,
        "attention": attention,
        "runs": runs,
        "local_runs": local_runs,
        "run_status": dict(_RUN_STATE),
        "profile_loaded": _get_bank() is not None,
        "profile_is_sample": profile["is_sample"],
        "notion_configured": has_notion,
        "notion_error": notion_error,
        "nvidia_configured": bool(s.get_env("NVIDIA_API_KEY")),
        "groq_configured": bool(s.get_env("GROQ_API_KEY")),
        "keys_masked": keys_masked,
        "model_options": MODEL_OPTIONS,
    }


def create_tracker_entry(body: dict) -> dict:
    name = (body.get("name") or "").strip()
    company = (body.get("company") or "").strip()
    email = (body.get("email") or "").strip()
    status = (body.get("status") or "To send").strip()
    if status not in TRACKER_STATUSES:
        raise ValueError(f"Invalid status: {status}")
    if not name:
        raise ValueError("Contact or role name is required")
    entry = {
        "id": f"trk-{int(time.time() * 1000)}",
        "name": name[:200],
        "company": company,
        "email": email,
        "status": status,
        "sent_at": s.TODAY if status == "Sent" else "",
        "reply_at": "",
        "notion_url": "",
    }
    if s.get_env("NOTION_TOKEN"):
        try:
            ids = ensure_ui_schema()
            props: dict = {
                "Name": {"title": [{"text": {"content": name[:200]}}]},
                "Company": s.rt(company),
                "Status": {"select": {"name": status}},
            }
            if email:
                props["Email"] = {"email": email}
            if status == "Sent":
                props["Sent at"] = {"date": {"start": s.TODAY}}
            page = s.notion("POST", "pages", {"parent": {"database_id": ids["tracker"]}, "properties": props})
            entry = parse_tracker_row(page)
        except Exception:
            pass
    tpath = _tracker_path()
    items = ustore.load_list(tpath)
    items.insert(0, entry)
    ustore.save_list(tpath, items)
    return entry


def update_tracker_entry(page_id: str, body: dict) -> dict:
    tpath = _tracker_path()
    items = ustore.load_list(tpath)
    updated_local = None
    if "status" in body and body["status"] not in TRACKER_STATUSES:
        raise ValueError(f"Invalid status: {body['status']}")
    for row in items:
        if str(row.get("id")) == str(page_id):
            if "status" in body:
                row["status"] = body["status"]
                if body["status"] == "Sent" and not row.get("sent_at"):
                    row["sent_at"] = s.TODAY
                if body["status"] == "Replied" and not row.get("reply_at"):
                    row["reply_at"] = s.TODAY
            if "email" in body:
                row["email"] = body["email"] or ""
            if "company" in body:
                row["company"] = body["company"]
            if "name" in body and body["name"].strip():
                row["name"] = body["name"].strip()[:200]
            updated_local = row
            break
    if updated_local is not None:
        ustore.save_list(tpath, items)

    if s.get_env("NOTION_TOKEN") and not str(page_id).startswith("trk-"):
        try:
            props: dict = {}
            if "status" in body:
                st = body["status"]
                props["Status"] = {"select": {"name": st}}
                if st == "Sent" and not body.get("sent_at"):
                    props["Sent at"] = {"date": {"start": s.TODAY}}
                if st == "Replied" and not body.get("reply_at"):
                    props["Reply at"] = {"date": {"start": s.TODAY}}
            if "email" in body:
                props["Email"] = {"email": body["email"] or None}
            if "company" in body:
                props["Company"] = s.rt(body["company"])
            if "name" in body and body["name"].strip():
                props["Name"] = {"title": [{"text": {"content": body["name"].strip()[:200]}}]}
            page = s.notion("PATCH", f"pages/{page_id}", {"properties": props})
            if updated_local is None:
                return parse_tracker_row(page)
        except Exception:
            pass
    if updated_local is None:
        raise ValueError(f"Tracker entry '{page_id}' not found")
    return updated_local


def update_attention_done(page_id: str, done: bool) -> dict:
    apath = _attention_path()
    items = ustore.load_list(apath)
    updated_local = None
    for row in items:
        if str(row.get("id")) == str(page_id):
            row["done"] = bool(done)
            updated_local = row
            break
    if updated_local is not None:
        ustore.save_list(apath, items)
    if s.get_env("NOTION_TOKEN") and not str(page_id).startswith("att-"):
        try:
            page = s.notion("PATCH", f"pages/{page_id}", {"properties": {"Done": {"checkbox": bool(done)}}})
            if updated_local is None:
                return parse_attention_row(page)
        except Exception:
            pass
    if updated_local is None:
        raise ValueError(f"Attention item '{page_id}' not found")
    return updated_local


def _build_task_env(account_keys: dict[str, str] | None, workspace: dict[str, Path] | None) -> dict[str, str]:
    proc_env = {**os.environ, **{k: v for k, v in (account_keys or {}).items() if v}}
    proc_env["APPLYBOT_UI_STORE"] = "1"
    proc_env["APPLYBOT_FAST_SWEEP"] = "1"
    cur_pp = proc_env.get("PYTHONPATH", "")
    extra_pp = os.pathsep.join(p for p in sys.path if p)
    proc_env["PYTHONPATH"] = f"{extra_pp}{os.pathsep}{cur_pp}" if cur_pp else extra_pp
    if workspace:
        proc_env["APPLYBOT_IDS_PATH"] = str(workspace["notion_ids"])
        proc_env["APPLYBOT_SEEN_PATH"] = str(workspace["seen"])
        proc_env["APPLYBOT_FILTERS_PATH"] = str(workspace["filters_json"])
        proc_env["APPLYBOT_PROFILE_INDEX"] = str(workspace["profile_index"])
        proc_env["APPLYBOT_RUNS_PATH"] = str(workspace["runs_jsonl"])
        proc_env["APPLYBOT_SHORTLIST_PATH"] = str(workspace["shortlist_json"])
        proc_env["APPLYBOT_ATTENTION_PATH"] = str(workspace["attention_json"])
        proc_env["APPLYBOT_CARDS_PATH"] = str(workspace["cards_md"])
    return proc_env


def start_background_task(
    task: str,
    account_keys: dict[str, str] | None = None,
    workspace: dict[str, Path] | None = None,
) -> dict:
    """Trigger scripts/sweep.py --no-serp or scripts/radar.py in the background."""
    if task not in ("sweep", "radar"):
        raise ValueError(f"Unknown task: {task}")
    with _RUN_LOCK:
        if _RUN_STATE["running"]:
            raise RuntimeError(f"Task '{_RUN_STATE['task']}' is already running")
        _RUN_STATE.update({
            "running": True,
            "task": task,
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "finished_at": None,
            "exit_code": None,
            "output": "",
        })

    cmd = [sys.executable, str(ROOT / "scripts" / f"{task}.py")]
    if task == "sweep":
        cmd.append("--no-serp")
    proc_env = _build_task_env(account_keys, workspace)

    def _worker():
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), env=proc_env, capture_output=True, text=True, timeout=420)
            out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            code = proc.returncode
        except Exception as exc:
            out = f"Error running {task}: {exc}"
            code = 1
        with _RUN_LOCK:
            _RUN_STATE.update({
                "running": False,
                "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "exit_code": code,
                "output": out[-4000:],
            })

    threading.Thread(target=_worker, daemon=True).start()
    return dict(_RUN_STATE)


def _apply_restored_filters(username: str, raw_filters: dict | None) -> None:
    if not isinstance(raw_filters, dict):
        return
    ws = auth.workspace_paths(username)
    fpath = ws["filters_json"]
    cur = jf.load_filters(fpath) if fpath.is_file() else {}
    cur_ts = int(cur.get("updated_at") or 0)
    inc_ts = int(raw_filters.get("updated_at") or 0)
    if not fpath.is_file() or inc_ts > cur_ts:
        jf.save_filters(fpath, raw_filters)


def _apply_restored_profile(username: str, data: dict | None) -> None:
    """Restore an account's workspace profile (and filters) when cookie or Notion backup is newer."""
    if not isinstance(data, dict):
        return
    if isinstance(data.get("fl"), dict):
        _apply_restored_filters(username, data["fl"])
    ws = auth.workspace_paths(username)
    pdir = ws["profile_dir"]
    pdir.mkdir(parents=True, exist_ok=True)
    current = pb.get_candidate_profile(pdir, username=username)
    cur_ts = int((current.get("meta") or {}).get("updated_at") or 0)
    incoming_ts = int(data.get("ts") or (data.get("m") or {}).get("updated_at") or 0)
    if not current["is_sample"] and cur_ts >= incoming_ts:
        return
    meta = dict(data.get("m") or data.get("meta") or {})
    if incoming_ts:
        meta["updated_at"] = incoming_ts
    tx = data.get("tx") or data.get("latex") or ""
    cm = data.get("cm") or data.get("text") or ""
    if meta:
        (pdir / ".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if tx:
        (pdir / "resume.tex").write_text(tx.strip() + "\n", encoding="utf-8")
    if cm:
        (pdir / "cards.md").write_text(cm.strip() + "\n", encoding="utf-8")
    elif tx:
        (pdir / "cards.md").write_text(pb.latex_to_cards(tx).strip() + "\n", encoding="utf-8")
    if build_index is not None and (pdir / "cards.md").is_file() and not (ws["profile_index"] / "meta.json").is_file():
        try:
            build_index(pdir / "cards.md", ws["profile_index"])
        except Exception:
            pass


def _find_notion_profile_page() -> str | None:
    res = s.notion("POST", "search", {"query": NOTION_PROFILE_TITLE, "filter": {"value": "page", "property": "object"}})
    for p in res.get("results", []):
        if p.get("archived"):
            continue
        for prop in (p.get("properties") or {}).values():
            if prop.get("type") == "title":
                t = "".join(x.get("plain_text", "") for x in prop.get("title", []))
                if t.strip() == NOTION_PROFILE_TITLE:
                    return p["id"]
    return None


def _sync_profile_to_notion(username: str) -> None:
    """Persist per-account LaTeX, metadata & saved filters inside the account's own Notion workspace."""
    if not s.get_env("NOTION_TOKEN") or not username:
        return
    try:
        ids = ensure_ui_schema()
        ws = auth.workspace_paths(username)
        pdir = ws["profile_dir"]
        prof = pb.get_candidate_profile(pdir, username=username)
        saved_filters = jf.load_filters(ws["filters_json"]) if ws["filters_json"].is_file() else None
        if prof["is_sample"] and saved_filters is None:
            return
        payload = json.dumps({
            "u": username,
            "ts": int((prof.get("meta") or {}).get("updated_at") or int(time.time())),
            "m": prof.get("meta") or {},
            "tx": prof.get("latex") or "",
            "cm": prof.get("text") or "",
            **({"fl": saved_filters} if saved_filters is not None else {}),
        }, ensure_ascii=False)
        chunks = [payload[i:i + 1800] for i in range(0, min(len(payload), 1800 * 30), 1800)]
        blocks = [{"object": "block", "type": "code", "code": {"language": "json", "rich_text": [{"type": "text", "text": {"content": ch}}]}} for ch in chunks]
        page_id = _find_notion_profile_page()
        if page_id:
            existing = s.notion("GET", f"blocks/{page_id}/children?page_size=100").get("results", [])
            for blk in existing:
                try:
                    s.notion("DELETE", f"blocks/{blk['id']}")
                except Exception:
                    pass
            s.notion("PATCH", f"blocks/{page_id}/children", {"children": blocks})
        else:
            root_id = s.notion("GET", f"databases/{ids['tracker']}")["parent"]["page_id"]
            s.notion("POST", "pages", {
                "parent": {"type": "page_id", "page_id": root_id},
                "properties": {"title": {"title": [{"text": {"content": NOTION_PROFILE_TITLE}}]}},
                "children": blocks,
            })
    except Exception:
        pass


def _maybe_restore_profile_from_notion(acc_name: str | None = None) -> None:
    """Restore per-account LaTeX/profile from that account's Notion page if local /tmp lacks it."""
    uname = (acc_name or _current_username()).strip().lower()
    if not uname or not s.get_env("NOTION_TOKEN"):
        return
    pdir = auth.workspace_paths(uname)["profile_dir"]
    cur = pb.get_candidate_profile(pdir, username=uname)
    if not cur["is_sample"] and cur.get("has_latex"):
        return
    try:
        page_id = _find_notion_profile_page()
        if not page_id:
            return
        children = s.notion("GET", f"blocks/{page_id}/children?page_size=100").get("results", [])
        raw = "".join(
            "".join(x.get("plain_text", "") for x in ((b.get("code") or {}).get("rich_text") or []))
            for b in children if b.get("type") == "code"
        )
        if not raw:
            return
        data = json.loads(raw)
        if (data.get("u") or "").strip().lower() == uname:
            _apply_restored_profile(uname, data)
    except Exception:
        pass


class ApplyBotUIHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the static UI, auth endpoints, per-account keys, PPTX downloads, and APIs."""

    def log_message(self, format: str, *args) -> None:
        sys.stderr.write(f"[ui] {args[0] if args else ''}\n")

    def _send_json(self, code: int, data: dict, extra_headers: list[tuple[str, str]] | None = None) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for hk, hv in (extra_headers or []):
            self.send_header(hk, hv)
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, target: Path, download_name: str | None = None) -> None:
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        if download_name:
            disp = "attachment" if download_name.endswith(".pptx") else "inline"
            self.send_header("Content-Disposition", f'{disp}; filename="{download_name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _serve_static(self, rel_path: str) -> None:
        clean = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        target = (UI_DIR / clean).resolve()
        if not str(target).startswith(str(UI_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self._send_file(target)

    def _current_user(self) -> dict | None:
        cookie_hdr = self.headers.get("Cookie", "")
        if not cookie_hdr:
            return None
        c = SimpleCookie()
        c.load(cookie_hdr)
        sess = c.get(SESSION_COOKIE)
        vault = c.get(VAULT_COOKIE)
        prof_c = c.get(PROFILE_COOKIE)
        flt_c = c.get(FILTERS_COOKIE)
        username = auth.verify_session(sess.value if sess else None)
        if not username:
            return None
        acc = auth.restore_from_vault(vault.value) if vault else auth.get_account(username)
        if not acc or acc.get("username") != username:
            acc = auth.get_account(username)
        if acc and prof_c:
            prof_data = auth.decrypt_profile_vault(prof_c.value, expected_username=username)
            if prof_data:
                _apply_restored_profile(username, prof_data)
        if acc and flt_c:
            flt_data = auth.decrypt_filters_vault(flt_c.value, expected_username=username)
            if flt_data:
                _apply_restored_filters(username, flt_data)
        return acc

    def _filters_cookie_header(self, username: str | None) -> list[tuple[str, str]]:
        sec = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        if not username:
            return [("Set-Cookie", f"{FILTERS_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}")]
        fpath = auth.workspace_paths(username)["filters_json"]
        if not fpath.is_file():
            return []
        ftok = auth.encrypt_filters_vault(username, jf.load_filters(fpath))
        if not ftok:
            return []
        return [("Set-Cookie", f"{FILTERS_COOKIE}={ftok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={auth.SESSION_TTL_SECONDS}{sec}")]

    def _profile_cookie_header(self, username: str | None) -> list[tuple[str, str]]:
        sec = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        if not username:
            return [("Set-Cookie", f"{PROFILE_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}")]
        pdir = auth.workspace_paths(username)["profile_dir"]
        prof = pb.get_candidate_profile(pdir, username=username)
        if prof["is_sample"]:
            return []
        ptok = auth.encrypt_profile_vault(username, prof)
        if not ptok:
            return []
        return [("Set-Cookie", f"{PROFILE_COOKIE}={ptok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={auth.SESSION_TTL_SECONDS}{sec}")]

    def _auth_headers(self, acc: dict | None, include_profile: bool = True) -> list[tuple[str, str]]:
        sec = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        if acc:
            tok = auth.sign_session(acc["username"])
            vtok = auth.encrypt_vault(acc)
            hdrs = [
                ("Set-Cookie", f"{SESSION_COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={auth.SESSION_TTL_SECONDS}{sec}"),
                ("Set-Cookie", f"{VAULT_COOKIE}={vtok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={auth.SESSION_TTL_SECONDS}{sec}"),
            ]
            if include_profile:
                hdrs += self._profile_cookie_header(acc["username"])
                hdrs += self._filters_cookie_header(acc["username"])
            return hdrs
        return [
            ("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}"),
            ("Set-Cookie", f"{VAULT_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}"),
            ("Set-Cookie", f"{PROFILE_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}"),
            ("Set-Cookie", f"{FILTERS_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec}"),
        ]

    def _bind_account(self, acc: dict) -> None:
        ws = auth.workspace_paths(acc["username"])
        ws["base"].mkdir(parents=True, exist_ok=True)
        ws["profile_dir"].mkdir(parents=True, exist_ok=True)
        _WS_CTX.paths = ws
        _WS_CTX.username = acc["username"]
        flt = jf.load_filters(ws["filters_json"])
        s.set_context(
            env=acc.get("keys") or {},
            ids_path=ws["notion_ids"],
            seen_path=ws["seen"],
            filters=flt,
            index_dir=ws["profile_index"],
        )

    def _unbind_account(self) -> None:
        _WS_CTX.paths = None
        _WS_CTX.username = ""
        s.set_context(None)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if not path.startswith("/api/"):
                self._serve_static(path)
                return
            if path == "/api/cron/daily-fetch":
                cron_secret = os.environ.get("CRON_SECRET", "").strip()
                auth_hdr = self.headers.get("Authorization", "").strip()
                is_vercel_cron = bool(self.headers.get("x-vercel-cron"))
                if cron_secret and auth_hdr != f"Bearer {cron_secret}" and not is_vercel_cron:
                    self._send_json(401, {"error": "Invalid cron authorization"})
                    return
                results = run_scheduled_daily_fetch(force=qs.get("force", ["0"])[0] == "1")
                self._send_json(200, {"ok": True, "trigger": "08:00 IST daily", "accounts": results})
                return
            acc = self._current_user()
            if path == "/api/auth/me":
                if not acc:
                    self._send_json(200, {"authenticated": False, "accounts": auth.list_accounts()})
                else:
                    self._send_json(200, {
                        "authenticated": True,
                        "username": acc["username"],
                        "keys_masked": auth.mask_keys(acc.get("keys") or {}),
                    })
                return
            if not acc:
                self._send_json(401, {"error": "Authentication required"})
                return

            self._bind_account(acc)
            try:
                if path == "/api/state":
                    self._send_json(200, get_full_state(username=acc["username"]))
                elif path == "/api/account/keys":
                    self._send_json(200, {"username": acc["username"], "keys_masked": auth.mask_keys(acc.get("keys") or {})})
                elif path == "/api/profile":
                    _maybe_restore_profile_from_notion(acc["username"])
                    self._send_json(200, pb.get_candidate_profile(_active_profile_dir(), username=acc["username"]))
                elif path == "/api/filters":
                    ws = _ws()
                    self._send_json(200, {
                        "filters": jf.load_filters(ws["filters_json"] if ws else None),
                        "presets": jf.FILTER_PRESETS,
                        "all_sources": list(jf.ALL_SOURCE_GROUPS),
                        "work_modes": list(jf.WORK_MODES),
                    })
                elif path == "/api/run/status":
                    self._send_json(200, dict(_RUN_STATE))
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/packet/([^/]+)", path):
                    fn = m.group(2)
                    if fn not in PACKET_FILES:
                        self._send_json(404, {"error": "File not allowed"})
                        return
                    target = _packet_dir(m.group(1)) / fn
                    if not target.is_file():
                        self._send_json(404, {"error": "Packet file not built yet"})
                        return
                    self._send_file(target, download_name=fn)
                elif m := re.fullmatch(r"/api/jobs/([^/]+)", path):
                    refresh = qs.get("refresh", ["0"])[0] == "1"
                    self._send_json(200, get_job_detail(m.group(1), refresh=refresh))
                else:
                    self._send_json(404, {"error": "Not found"})
            finally:
                self._unbind_account()
        except Exception as exc:
            sys.stderr.write(f"[ui] ERROR GET {path}: {type(exc).__name__}: {exc}\n")
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            if path == "/api/auth/login":
                acc = auth.authenticate(body.get("username", ""), body.get("password", ""))
                if not acc:
                    self._send_json(401, {"error": "Invalid username or password"})
                    return
                self._send_json(200, {
                    "authenticated": True,
                    "username": acc["username"],
                    "keys_masked": auth.mask_keys(acc.get("keys") or {}),
                }, self._auth_headers(acc))
                return
            if path == "/api/auth/register":
                acc = auth.create_account(body.get("username", ""), body.get("password", ""))
                self._send_json(200, {
                    "authenticated": True,
                    "username": acc["username"],
                    "keys_masked": auth.mask_keys(acc.get("keys") or {}),
                }, self._auth_headers(acc))
                return
            if path == "/api/auth/logout":
                self._send_json(200, {"authenticated": False}, self._auth_headers(None))
                return

            acc = self._current_user()
            if not acc:
                self._send_json(401, {"error": "Authentication required"})
                return

            self._bind_account(acc)
            try:
                if path == "/api/account/keys":
                    updated = auth.update_account_keys(acc["username"], body.get("keys") or {})
                    self._bind_account(updated)
                    notion_ok, notion_err = False, None
                    if (updated.get("keys") or {}).get("NOTION_TOKEN"):
                        try:
                            ensure_ui_schema()
                            notion_ok = True
                            _maybe_restore_profile_from_notion(updated["username"])
                            _sync_profile_to_notion(updated["username"])
                        except Exception as exc:
                            notion_err = str(exc)
                    self._send_json(200, {
                        "username": updated["username"],
                        "keys_masked": auth.mask_keys(updated.get("keys") or {}),
                        "notion_ok": notion_ok,
                        "notion_error": notion_err,
                    }, self._auth_headers(updated))
                elif path == "/api/profile":
                    pdir = _active_profile_dir()
                    saved = pb.save_candidate_profile(
                        body.get("text", ""),
                        filename=body.get("filename", ""),
                        profile_dir=pdir,
                        meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                        username=acc["username"],
                    )
                    ws = _ws()
                    idx_dir = ws["profile_index"] if ws else (ROOT / "data" / "profile_index")
                    cards_p = ws["cards_md"] if ws else (ROOT / "profile" / "cards.md")
                    if build_index is not None and cards_p.is_file():
                        try:
                            build_index(cards_p, idx_dir)
                            with _BANK_LOCK:
                                _BANKS.pop(str(idx_dir), None)
                        except Exception:
                            pass
                    _sync_profile_to_notion(acc["username"])
                    self._send_json(200, saved, self._profile_cookie_header(acc["username"]))
                elif path == "/api/filters":
                    ws = _ws()
                    raw_f = body.get("filters") if isinstance(body.get("filters"), dict) else body
                    raw_f["updated_at"] = int(time.time())
                    saved_f = jf.save_filters(ws["filters_json"], raw_f)
                    _sync_profile_to_notion(acc["username"])
                    self._send_json(200, {"filters": saved_f}, self._filters_cookie_header(acc["username"]))
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/stage", path):
                    _hydrate_inline_context(m.group(1), body)
                    res = update_job_stage(
                        m.group(1),
                        body.get("stage", "Shortlisted"),
                        chosen_idea=body.get("chosen_idea"),
                        generate=bool(body.get("generate_ideas", False)),
                        model_choice=body.get("model"),
                        website=body.get("website"),
                    )
                    self._send_json(200, res)
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/ideas", path):
                    _hydrate_inline_context(m.group(1), body)
                    doc = generate_ideas_for_job(
                        m.group(1),
                        regenerate=bool(body.get("regenerate", False)),
                        model_choice=body.get("model"),
                        website=body.get("website"),
                    )
                    self._send_json(200, doc)
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/select_idea", path):
                    _hydrate_inline_context(m.group(1), body)
                    res = select_idea_for_job(
                        m.group(1),
                        int(body["index"]),
                        finalize=bool(body.get("finalize", True)),
                        build_deck=bool(body.get("build_deck", False)),
                        custom_idea=body.get("custom_idea"),
                        model_choice=body.get("model"),
                    )
                    self._send_json(200, res)
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/packet", path):
                    _hydrate_inline_context(m.group(1), body)
                    res = build_packet_for_job(
                        m.group(1),
                        model_choice=body.get("model"),
                        selected_index=body.get("selected_index"),
                        custom_idea=body.get("custom_idea"),
                    )
                    self._send_json(200, res)
                elif m := re.fullmatch(r"/api/jobs/([^/]+)/review", path):
                    self._send_json(200, review_packet_for_job(m.group(1), body))
                elif path == "/api/tracker":
                    self._send_json(200, create_tracker_entry(body))
                elif path == "/api/run":
                    task = body.get("task", "")
                    ws = _ws()
                    if os.environ.get("VERCEL"):
                        res = run_task_sync(task, account_keys=acc.get("keys") or {}, workspace=ws)
                        res["shortlist"] = [_enrich_ui_card(c) for c in ustore.load_list(_shortlist_path())]
                        res["tracker"] = ustore.load_list(_tracker_path())
                        res["attention"] = ustore.load_list(_attention_path())
                        self._send_json(200, res)
                    else:
                        self._send_json(202, start_background_task(task, account_keys=acc.get("keys") or {}, workspace=ws))
                elif path == "/api/jobs/hydrate":
                    incoming = body.get("shortlist") if isinstance(body.get("shortlist"), list) else []
                    spath = _shortlist_path()
                    existing = ustore.load_list(spath)
                    merged, added = ustore.merge_cards(existing, [c for c in incoming if isinstance(c, dict)])
                    if added:
                        ustore.save_list(spath, merged)
                    in_trk = body.get("tracker") if isinstance(body.get("tracker"), list) else []
                    tpath = _tracker_path()
                    ex_trk = ustore.load_list(tpath)
                    if in_trk and not ex_trk:
                        ustore.save_list(tpath, [t for t in in_trk if isinstance(t, dict)])
                    self._send_json(200, {
                        "restored": added,
                        "shortlist": [_enrich_ui_card(c) for c in ustore.load_list(spath)],
                        "tracker": ustore.load_list(tpath),
                    })
                else:
                    self._send_json(404, {"error": "Not found"})
            finally:
                self._unbind_account()
        except ValueError as exc:
            sys.stderr.write(f"[ui] 400 POST {path}: {exc}\n")
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            sys.stderr.write(f"[ui] ERROR POST {path}: {type(exc).__name__}: {exc}\n")
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_PATCH(self) -> None:
        path = urlparse(self.path).path
        try:
            acc = self._current_user()
            if not acc:
                self._send_json(401, {"error": "Authentication required"})
                return
            body = self._read_json()
            self._bind_account(acc)
            try:
                if m := re.fullmatch(r"/api/tracker/([^/]+)", path):
                    self._send_json(200, update_tracker_entry(m.group(1), body))
                elif m := re.fullmatch(r"/api/attention/([^/]+)", path):
                    self._send_json(200, update_attention_done(m.group(1), bool(body.get("done"))))
                else:
                    self._send_json(404, {"error": "Not found"})
            finally:
                self._unbind_account()
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})


def run_task_sync(
    task: str,
    account_keys: dict[str, str] | None = None,
    workspace: dict[str, Path] | None = None,
) -> dict:
    """Run sweep or radar synchronously (used by Vercel cron/serverless where threads freeze)."""
    if task not in ("sweep", "radar"):
        raise ValueError(f"Unknown task: {task}")
    cmd = [sys.executable, str(ROOT / "scripts" / f"{task}.py")]
    if task == "sweep":
        cmd.append("--no-serp")
    proc_env = _build_task_env(account_keys, workspace)
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), env=proc_env, capture_output=True, text=True, timeout=55)
        out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()[-4000:]
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        partial = (exc.stdout or "") + ("\n" + exc.stderr if exc.stderr else "")
        out = f"Timed out after 55s while running {task}.\n{partial}"[-4000:]
        code = 1
    except Exception as exc:
        out = f"Error running {task}: {type(exc).__name__}: {exc}"[-4000:]
        code = 1
    with _RUN_LOCK:
        _RUN_STATE.update({
            "running": False,
            "task": task,
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "exit_code": code,
            "output": out,
        })
    return dict(_RUN_STATE)


def run_scheduled_daily_fetch(*, force: bool = False) -> list[dict]:
    """Run the 8:00 AM curated sweep directly to UI store for all accounts with 8 AM trigger enabled."""
    today_ist = datetime.now(s.IST).date().isoformat()
    results: list[dict] = []
    for uname in auth.list_accounts():
        acc = auth.get_account(uname)
        if not acc:
            continue
        keys = dict(acc.get("keys") or {})
        if not keys.get("NOTION_TOKEN") and os.environ.get("NOTION_TOKEN"):
            keys["NOTION_TOKEN"] = os.environ["NOTION_TOKEN"]
        if not keys.get("GROQ_API_KEY") and os.environ.get("GROQ_API_KEY"):
            keys["GROQ_API_KEY"] = os.environ["GROQ_API_KEY"]
        ws = auth.workspace_paths(uname)
        flt = jf.load_filters(ws["filters_json"])
        if not flt.get("schedule_8am_enabled", True):
            continue
        if not force and flt.get("last_scheduled_run_date") == today_ist:
            continue
        flt["last_scheduled_run_date"] = today_ist
        jf.save_filters(ws["filters_json"], flt)
        res = run_task_sync("sweep", account_keys=keys, workspace=ws)
        results.append({"username": uname, "exit_code": res.get("exit_code"), "finished_at": res.get("finished_at")})
    return results


def _start_8am_scheduler() -> None:
    """In long-lived local server mode, check every 45s and fire once at 08:00 IST."""
    def _loop():
        while True:
            try:
                now_ist = datetime.now(s.IST)
                if now_ist.hour == 8:
                    with _RUN_LOCK:
                        busy = _RUN_STATE["running"]
                    if not busy:
                        ran = run_scheduled_daily_fetch(force=False)
                        if ran:
                            sys.stderr.write(f"[ui] 08:00 AM IST scheduled fetch completed: {ran}\n")
            except Exception as exc:
                sys.stderr.write(f"[ui] 08:00 AM scheduler error: {type(exc).__name__}: {exc}\n")
            time.sleep(45)

    threading.Thread(target=_loop, daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser(description="Run the ApplyBot local Web UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    s.load_dotenv()
    created = auth.ensure_default_accounts()
    if created:
        print(f"Seeded starter accounts: {', '.join(created)}", flush=True)
    _start_8am_scheduler()
    server = ThreadingHTTPServer((a.host, a.port), ApplyBotUIHandler)
    print(f"ApplyBot UI running at http://{a.host}:{a.port} (08:00 AM IST daily trigger enabled)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping ApplyBot UI.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
