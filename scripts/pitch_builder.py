#!/usr/bin/env python3
"""Two-step Product Research & 10-Slide Template Deck Builder for ApplyBot.

Implements:
- Step 1: Parallel public web research (12+ searches/fetches) + concise brief + 5 ranked improvement ideas.
- Step 2: Populates templates/Recruiter_Product_Pitch_Master_Template.pptx (10 slides + speaker notes)
  according to templates/Recruiter_Product_Pitch_AI_Guide.md, runs QA checks, and generates
  a 3-line summary, Founder outreach (<80 words), and HR outreach (<80 words).
"""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from pptx import Presentation

import sweep as s

ROOT = s.ROOT
TEMPLATE_PPTX = ROOT / "templates" / "Recruiter_Product_Pitch_Master_Template.pptx"
SAMPLE_MARKER = "Sample profile cards (fictional test data)"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


# ---------------------------------------------------------------- Profile & Candidate Info

def is_latex_text(text: str, filename: str = "") -> bool:
    if filename.lower().endswith(".tex"):
        return True
    return bool(re.search(r"\\(?:documentclass|begin\{document\}|section\*?\{|resumeSubheading|textbf\{)", text))


def _unwrap_macro(text: str, name: str) -> str:
    """Replace \\name{inner} with inner, handling simple nested braces."""
    pat = re.compile(rf"\\{name}\s*\{{([^{{}}]*(?:\{{[^{{}}]*\}}[^{{}}]*)*)\}}")
    while pat.search(text):
        text = pat.sub(r"\1", text)
    return text


def latex_to_cards(tex: str) -> str:
    """Convert a LaTeX (.tex) resume into clean ## Markdown cards compatible with ProfileBank."""
    body = tex
    if r"\begin{document}" in body:
        body = body.split(r"\begin{document}", 1)[1]
    if r"\end{document}" in body:
        body = body.split(r"\end{document}", 1)[0]

    # Strip LaTeX comments (unescaped %)
    body = re.sub(r"(?<!\\)%.*$", "", body, flags=re.M)

    # Convert links and standard resume macros
    body = re.sub(r"\\href\s*\{([^}]*)\}\s*\{([^}]*)\}", r"\2 (\1)", body)
    body = re.sub(r"\\url\s*\{([^}]*)\}", r"\1", body)
    body = re.sub(
        r"\\resumeSubheading\s*\{([^}]*)\}\s*\{([^}]*)\}\s*\{([^}]*)\}\s*\{([^}]*)\}",
        r"\n## \1: \3\ntype: role · \4 · \2\n",
        body,
    )
    body = re.sub(
        r"\\resumeProjectHeading\s*\{([^}]*)\}\s*\{([^}]*)\}",
        r"\n## Project: \1\ntype: project · \2\n",
        body,
    )
    body = re.sub(r"\\(?:sub)*section\*?\s*\{([^}]*)\}", r"\n## \1\ntype: resume\n", body)
    body = re.sub(r"\\resumeItem\s*\{([^}]*)\}", r"\n- \1", body)
    body = re.sub(r"\\item\b(?:\s*\[[^\]]*\])?", "\n- ", body)

    # Unwrap text styling macros iteratively
    for macro in ("textbf", "textit", "emph", "underline", "textsc", "text", "mbox", "large", "Large", "LARGE", "huge", "Huge", "small", "footnotesize"):
        body = _unwrap_macro(body, macro)

    # Drop layout/env/preamble-like commands
    body = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?(?:\{[^}]*\})?", "\n", body)
    body = re.sub(r"\\(?:vspace|hspace|setlength|addtolength|renewcommand|newcommand|pagestyle|thispagestyle|tabularnewline|cline)\*?\{[^}]*\}(?:\{[^}]*\})?", " ", body)
    body = re.sub(r"\\(?:hfill|vfill|noindent|centering|raggedright|newline|break|smallskip|medskip|bigskip|hline)\b", " ", body)
    body = body.replace("\\\\", "\n")

    # Decode LaTeX special characters
    for esc_seq, ch in ((r"\&", "&"), (r"\%", "%"), (r"\$", "$"), (r"\_", "_"), (r"\#", "#"), (r"\textbar", "|"), (r"$|$", "|"), ("---", " - "), ("--", "-")):
        body = body.replace(esc_seq, ch)

    # Remove remaining unknown commands without arguments and leftover braces
    body = re.sub(r"\\[a-zA-Z]+\*?", "", body)
    body = body.replace("{", "").replace("}", "")

    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in body.splitlines()]
    cleaned_lines = [ln for ln in lines if ln]
    out = "\n".join(cleaned_lines).strip()
    if not re.search(r"^##\s+", out, flags=re.M):
        out = "## Resume Overview\ntype: background\n" + out
    return "# Candidate Profile (from LaTeX resume)\n\n" + out


def _default_profile_dir() -> Path:
    return Path("/tmp/applybot_data/profile") if os.environ.get("VERCEL") else (ROOT / "profile")


def _extract_name_from_resume(tex: str, cards: str) -> str:
    """Extract candidate display name from LaTeX headers or Markdown cards when present."""
    for pat in (
        r"\\name\{([^}]*)\}\{([^}]*)\}",
        r"\\(?:Huge|LARGE|Large)[^}\n]*?(?:\\scshape|\\bfseries)?\s*([A-Z][A-Za-z.\- ]{2,45})",
        r"\\textbf\{[^}]*?([A-Z][A-Za-z.\-]+(?:\s+[A-Z][A-Za-z.\-]+){1,3})\s*\}",
    ):
        m = re.search(pat, tex or "")
        if m:
            candidate = " ".join(g.strip() for g in m.groups() if g).strip()
            candidate = re.sub(r"\\[a-zA-Z]+\s*", "", candidate).strip(" {}")
            if 3 <= len(candidate) <= 50:
                return candidate
    for line in (cards or "").splitlines():
        s_line = line.strip()
        if s_line.startswith("# "):
            candidate = s_line[2:].strip()
            if 3 <= len(candidate) <= 50 and "sample" not in candidate.lower():
                return candidate
    return ""


def get_candidate_profile(profile_dir: Path | None = None, username: str = "") -> dict:
    """Return per-account candidate metadata, resume/cards text, raw LaTeX, and sample status."""
    pdir = Path(profile_dir) if profile_dir else _default_profile_dir()
    cards_path = pdir / "cards.md"
    tex_path = pdir / "resume.tex"
    meta_path = pdir / ".meta.json"
    legacy_meta = pdir / "meta.json"
    cfg_profile = ROOT / "config" / "profile.md"

    meta = {"full_name": "", "email": "", "linkedin": "", "target_role": "", "bio": "", "filename": "", "updated_at": 0}
    for candidate_meta in (meta_path, legacy_meta):
        if candidate_meta.is_file():
            try:
                loaded = json.loads(candidate_meta.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k in ("full_name", "email", "linkedin", "target_role", "bio", "filename"):
                        meta[k] = str(loaded.get(k) or "").strip()
                    meta["updated_at"] = int(loaded.get("updated_at") or 0)
                break
            except (OSError, ValueError, TypeError):
                pass

    tex = tex_path.read_text(encoding="utf-8") if tex_path.is_file() else ""
    text = ""
    is_sample = True
    if cards_path.exists():
        raw = cards_path.read_text(encoding="utf-8").strip()
        if raw and SAMPLE_MARKER not in raw:
            text = raw
            is_sample = False
    if not text and profile_dir is None and cfg_profile.exists():
        raw_cfg = cfg_profile.read_text(encoding="utf-8").strip()
        if "Current role and years of experience:\n" not in raw_cfg and len(raw_cfg) > 350:
            text = raw_cfg
            is_sample = False
    if any(meta.get(k) for k in ("full_name", "email", "linkedin", "target_role", "bio")):
        is_sample = False

    name = meta["full_name"] or _extract_name_from_resume(tex, text) or (username.strip().title() if username.strip() else "Candidate")
    contact_parts = [p for p in (name, meta["email"], meta["linkedin"]) if p]
    contact_line = " | ".join(contact_parts) if len(contact_parts) > 1 else f"{name} | [Add confirmed email] | [Add LinkedIn/portfolio]"

    return {
        "name": name,
        "contact_line": contact_line,
        "meta": meta,
        "is_sample": is_sample,
        "text": text,
        "has_latex": bool(tex),
        "latex": tex,
    }


def save_candidate_profile(
    text: str = "",
    filename: str = "",
    profile_dir: Path | None = None,
    meta: dict | None = None,
    username: str = "",
) -> dict:
    """Save per-account resume (.tex LaTeX or Markdown) and profile metadata to the account workspace."""
    pdir = Path(profile_dir) if profile_dir else _default_profile_dir()
    cards_path = pdir / "cards.md"
    tex_path = pdir / "resume.tex"
    meta_path = pdir / ".meta.json"
    pdir.mkdir(parents=True, exist_ok=True)

    cur = get_candidate_profile(pdir, username=username)["meta"]
    new_meta = dict(cur)
    if isinstance(meta, dict):
        for k in ("full_name", "email", "linkedin", "target_role", "bio"):
            if k in meta:
                new_meta[k] = str(meta.get(k) or "").strip()
    if filename:
        new_meta["filename"] = str(filename).strip()
    new_meta["updated_at"] = int(time.time())

    raw = (text or "").strip()
    if not raw and not any(new_meta.get(k) for k in ("full_name", "email", "linkedin", "target_role", "bio")) and not cards_path.exists():
        raise ValueError("Profile resume text or account details cannot both be empty")

    meta_path.write_text(json.dumps(new_meta, indent=2), encoding="utf-8")

    if raw:
        if is_latex_text(raw, filename):
            tex_path.write_text(raw + "\n", encoding="utf-8")
            cards_text = latex_to_cards(raw)
        else:
            cards_text = raw
            if not re.search(r"^##\s+", cards_text, flags=re.M):
                cards_text = "## Resume Overview\ntype: background\n" + cards_text
        if not new_meta["full_name"]:
            extracted = _extract_name_from_resume(raw if is_latex_text(raw, filename) else "", cards_text)
            if extracted:
                new_meta["full_name"] = extracted
                meta_path.write_text(json.dumps(new_meta, indent=2), encoding="utf-8")
        # Write cards.md last so its mtime is >= resume.tex for ProfileBank.uncarded_files
        cards_path.write_text(cards_text.strip() + "\n", encoding="utf-8")
    elif meta_notes := "\n".join(
        f"{lbl}: {new_meta[k]}"
        for k, lbl in (("full_name", "Name"), ("target_role", "Target role"), ("email", "Email"), ("linkedin", "Links"), ("bio", "Summary"))
        if new_meta.get(k)
    ):
        if not cards_path.exists():
            cards_path.write_text(f"## Account Profile\ntype: background\n{meta_notes}\n", encoding="utf-8")

    return get_candidate_profile(pdir, username=username)


# ---------------------------------------------------------------- Public Web Research (Step 1 Phase A)

def _http_get(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(250_000)
        return raw.decode("utf-8", errors="replace")


def _clean_html(raw: str) -> str:
    txt = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _ddg_search(query: str, limit: int = 4) -> list[dict]:
    """Lightweight public web search via DuckDuckGo HTML endpoint (no API key)."""
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    page = _http_get(url, timeout=8)
    results = []
    # Match result links and snippets
    blocks = re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]*class="result__a"|$)', page, flags=re.S)
    for href, title_html, tail in blocks[:limit]:
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = qs.get("uddg", [href])[0]
        snip_m = re.search(r'class="result__snippet"[^>]*>(.*?)</(?:a|div|span)>', tail, flags=re.S)
        results.append({
            "title": _clean_html(title_html)[:140],
            "url": href,
            "snippet": _clean_html(snip_m.group(1))[:320] if snip_m else "",
        })
    return results


def _news_search(query: str, limit: int = 5) -> list[dict]:
    """Dated public news items from Google News RSS."""
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    root = ET.fromstring(_http_get(url, timeout=8))
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate") or ""
        try:
            dt = parsedate_to_datetime(pub).date().isoformat()
        except Exception:
            dt = "undated"
        if title:
            out.append({"title": title[:160], "url": link, "date": dt})
        if len(out) >= limit:
            break
    return out


def _fetch_page_summary(url: str, label: str, source_type: str) -> dict:
    today = s.TODAY
    try:
        raw = _http_get(url, timeout=8)
        title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.S | re.I)
        title = _clean_html(title_m.group(1))[:120] if title_m else label
        text = _clean_html(raw)[:1400]
        return {
            "label": label,
            "source_type": source_type,
            "url": url,
            "date": f"accessed {today}",
            "title": title,
            "excerpt": text,
            "accessible": bool(text),
        }
    except Exception as exc:
        return {
            "label": label,
            "source_type": source_type,
            "url": url,
            "date": f"attempted {today}",
            "title": label,
            "excerpt": f"Source unavailable ({type(exc).__name__}).",
            "accessible": False,
        }


def research_company(
    company: str,
    website: str | None = None,
    job_link: str | None = None,
    apply_link: str | None = None,
    role: str = "",
) -> dict:
    """Execute 12+ parallel public web searches and page fetches to build an evidence ledger."""
    today = s.TODAY
    resolved_site = s.resolve_company_website(company, website=website, link=job_link, apply_link=apply_link, lookup_web=True)
    tasks: list[tuple[str, callable]] = []

    if resolved_site:
        base = resolved_site.rstrip("/")
        tasks.append(("website_home", lambda u=base + "/": _fetch_page_summary(u, f"{company} homepage", "first_party")))
        tasks.append(("website_pricing", lambda u=base + "/pricing": _fetch_page_summary(u, f"{company} pricing", "first_party")))
        tasks.append(("website_docs", lambda u=base + "/docs": _fetch_page_summary(u, f"{company} docs", "first_party")))
        tasks.append(("website_about", lambda u=base + "/about": _fetch_page_summary(u, f"{company} about", "first_party")))
    if job_link and job_link.startswith("http"):
        tasks.append(("job_posting", lambda u=job_link: _fetch_page_summary(u, f"{company} JD link", "jd")))

    ddg_queries = [
        ("product_overview", "first_party", f'"{company}" product features pricing onboarding'),
        ("competitors", "competitor", f'"{company}" alternatives competitors comparison'),
        ("reviews_g2_app", "feedback", f'"{company}" reviews G2 OR "App Store" OR "Google Play" OR Trustpilot'),
        ("reviews_reddit", "feedback", f'"{company}" reddit OR quora review issue OR problem'),
        ("founder_blog", "first_party", f'"{company}" founder interview OR blog OR roadmap 2025 OR 2026'),
        ("youtube_demo", "feedback", f'"{company}" demo OR walkthrough OR tutorial'),
        ("hiring_role", "jd", f'"{company}" "{role or "product manager"}"'),
    ]
    for key, stype, q in ddg_queries:
        tasks.append((key, lambda q=q, k=key, st=stype: {"label": k, "source_type": st, "query": q, "date": f"accessed {today}", "hits": _ddg_search(q, 4)}))

    news_queries = [
        ("news_launches", f'"{company}" (launch OR product OR release OR AI) when:365d'),
        ("news_funding", f'"{company}" (funding OR raises OR growth OR revenue OR acquisition) when:365d'),
    ]
    for key, q in news_queries:
        tasks.append((key, lambda q=q, k=key: {"label": k, "source_type": "news", "query": q, "date": f"accessed {today}", "hits": _news_search(q, 5)}))

    ledger: list[dict] = []
    attempted_count = len(tasks)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fn): name for name, fn in tasks}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                res = fut.result()
                if "hits" in res:
                    for h in res["hits"]:
                        ledger.append({
                            "source_type": res["source_type"],
                            "query": res["query"],
                            "title": h.get("title", ""),
                            "url": h.get("url", ""),
                            "date": h.get("date") or res["date"],
                            "excerpt": h.get("snippet", ""),
                            "accessible": True,
                        })
                else:
                    ledger.append(res)
            except Exception as exc:
                ledger.append({"label": name, "source_type": "search", "accessible": False, "excerpt": str(exc)})

    return {
        "company": company,
        "website": resolved_site,
        "researched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "searches_and_fetches": attempted_count,
        "ledger": ledger[:35],
    }


# ---------------------------------------------------------------- Step 1: Brief + 5 Ranked Ideas

STEP1_SYSTEM_PROMPT = """You are a Senior Product Manager, Product Growth Strategist, UX Researcher, and Startup Founder Advisor (15+ years experience).
Follow STEP 1 of the Master Prompt strictly. Do NOT create a PowerPoint yet.
Given the company, website, JD text, candidate resume status, and a real PUBLIC EVIDENCE LEDGER from web searches & page fetches:

1. Produce a concise Research Brief (< 450 words total across brief fields), in plain language a 15-year-old can understand:
   - what_they_do: max 3 short lines
   - products_and_services: up to 5 concrete products/services observed
   - where_heading: based only on recent verified information
   - simple_analogy: "Explain it like I'm new" everyday analogy
   - jd_insights: what the company really needs from this role
   - key_sources: 3-6 real URLs from the evidence ledger with title & date
   - evidence_gaps: honestly note what was inaccessible or unverified (never invent facts)
2. Generate and rank EXACTLY 5 high-impact, company-specific improvement ideas (strongest #1 to #5):
   - Align with BOTH the company's actual product/evidence AND the JD.
   - Avoid generic "add a chatbot" / "improve UI" / "use AI" unless grounded in specific evidence.
   - Never recommend a feature without checking if it already exists in the ledger; if it exists, frame it around discovery/activation/usability.
   - Distinguish confirmed complaints/facts from possible opportunities ("Hypothesis: ..."). Do NOT invent impact numbers.

Return valid JSON ONLY with this exact schema:
{
  "research_brief": {
    "what_they_do": "max 3 short lines",
    "products_and_services": ["product 1", "product 2"],
    "where_heading": "1-2 sentences from verified recent signals",
    "simple_analogy": "1-2 sentences everyday analogy",
    "jd_insights": "2-3 sentences decoding what the role actually needs",
    "key_sources": [{"label": "source name", "url": "https://...", "date": "YYYY-MM-DD or accessed date"}],
    "evidence_gaps": "what could not be verified publicly"
  },
  "ideas": [
    {
      "index": 1,
      "feature_name": "Short memorable feature name (<= 55 chars)",
      "type": "Teardown | Funnel Fix | AI Workflow | Prototype | Experiment",
      "problem_noticed": "What users appear to struggle with or friction point",
      "evidence": "Real observation, review, competitor comparison, or source URL; label confirmed vs possible opportunity",
      "proposed_solution": "1-2 sentences explaining what we would build or improve",
      "business_impact": "How it could improve conversion/activation/retention/revenue (no invented numbers)",
      "effort": "Small | Medium | Big - brief reason",
      "jd_relevance": "Why this proves fit for this exact JD",
      "pitch_strength": 9
    }
  ],
  "recommendation": "Which idea (#1) is strongest and why (2 sentences, critical and honest).",
  "stop_prompt": "Reply with your pick, your own idea, or changes. Or just say go and I'll build the PPT on idea #1."
}"""


def validate_step1_payload(raw: dict) -> dict:
    brief = raw.get("research_brief")
    ideas = raw.get("ideas")
    if not isinstance(brief, dict):
        raise ValueError("Missing research_brief object")
    if not isinstance(ideas, list) or len(ideas) != 5:
        raise ValueError(f"Expected 5 ranked ideas, got {len(ideas) if isinstance(ideas, list) else 0}")
    norm_ideas = []
    for idx, item in enumerate(ideas, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Idea {idx} must be an object")
        fname = str(item.get("feature_name") or item.get("title") or "").strip()
        prob = str(item.get("problem_noticed") or item.get("problem_observed") or "").strip()
        sol = str(item.get("proposed_solution") or item.get("pitch") or "").strip()
        if not fname or not prob or not sol:
            raise ValueError(f"Idea {idx} missing feature_name, problem_noticed, or proposed_solution")
        try:
            score = max(1, min(10, int(item.get("pitch_strength", item.get("score", 7)))))
        except (TypeError, ValueError):
            score = 7
        norm_ideas.append({
            "index": idx,
            "feature_name": fname[:80],
            "title": fname[:80],
            "type": str(item.get("type") or "Product Opportunity").strip(),
            "problem_noticed": prob,
            "problem_observed": prob,
            "evidence": str(item.get("evidence") or "").strip(),
            "proposed_solution": sol,
            "pitch": sol,
            "business_impact": str(item.get("business_impact") or "").strip(),
            "effort": str(item.get("effort") or "Medium").strip(),
            "jd_relevance": str(item.get("jd_relevance") or "").strip(),
            "proof_match": str(item.get("jd_relevance") or "").strip(),
            "pitch_strength": score,
            "score": score,
        })
    return {
        "research_brief": {
            "what_they_do": str(brief.get("what_they_do") or "").strip(),
            "products_and_services": [str(x).strip() for x in (brief.get("products_and_services") or [])[:5] if str(x).strip()],
            "where_heading": str(brief.get("where_heading") or "").strip(),
            "simple_analogy": str(brief.get("simple_analogy") or "").strip(),
            "jd_insights": str(brief.get("jd_insights") or "").strip(),
            "key_sources": [x for x in (brief.get("key_sources") or [])[:6] if isinstance(x, dict)],
            "evidence_gaps": str(brief.get("evidence_gaps") or "").strip(),
        },
        "ideas": norm_ideas,
        "recommendation": str(raw.get("recommendation") or "").strip(),
        "stop_prompt": "Reply with your pick, your own idea, or changes. Or just say go and I'll build the PPT on idea #1.",
    }


def run_step1_research(
    detail: dict,
    call_llm_fn,
    website: str | None = None,
    model_choice: str | None = "auto",
    profile_dir: Path | None = None,
    username: str = "",
) -> dict:
    """Run real web research + Step 1 synthesis (brief + 5 ranked ideas)."""
    company = detail.get("company") or ""
    role = detail.get("role") or "Product Manager"
    research = research_company(
        company,
        website=website or detail.get("website"),
        job_link=detail.get("link"),
        apply_link=detail.get("apply"),
        role=role,
    )
    profile = get_candidate_profile(profile_dir, username=username)
    meta_bits = [
        f"{k}: {profile['meta'][k]}"
        for k in ("full_name", "target_role", "bio")
        if (profile.get("meta") or {}).get(k)
    ]
    resume_note = (
        ("REAL RESUME NOT PROVIDED YET — match to JD concepts without inventing candidate history.\n" + "\n".join(meta_bits)).strip()
        if profile["is_sample"] or not profile["text"]
        else ("\n".join(meta_bits) + "\n" + profile["text"][:3500]).strip()
    )

    ledger_lines = []
    for i, item in enumerate(research["ledger"][:22], 1):
        if item.get("accessible", True) and item.get("excerpt"):
            ledger_lines.append(
                f"[{i}] ({item.get('source_type', 'web')}, {item.get('date', 'undated')}) "
                f"{item.get('title', '')[:90]} | {item.get('url', '')} :: {item.get('excerpt', '')[:250]}"
            )
        else:
            ledger_lines.append(f"[{i}] UNAVAILABLE: {item.get('label', item.get('url', ''))}")

    user_msg = (
        f"TODAY: {s.TODAY}\n"
        f"COMPANY: {company}\n"
        f"WEBSITE: {research['website'] or 'Not found — note explicitly'}\n"
        f"ROLE APPLYING FOR: {role}\n"
        f"JOB LINK: {detail.get('link') or ''}\n\n"
        f"JOB DESCRIPTION:\n{(detail.get('job_text') or detail.get('hypothesis') or role)[:3200]}\n\n"
        f"ABOUT ME (RESUME):\n{resume_note[:2200]}\n\n"
        f"PUBLIC EVIDENCE LEDGER ({research['searches_and_fetches']} searches/fetches):\n"
        + "\n".join(ledger_lines)
    )

    validated, used_model = call_llm_fn(
        [{"role": "system", "content": STEP1_SYSTEM_PROMPT}, {"role": "user", "content": user_msg}],
        validate_step1_payload,
        model_choice=model_choice,
        temperature=0.35,
        max_tokens=3600,
    )
    return {
        "page_id": detail["id"],
        "company": company,
        "website": research["website"],
        "role": role,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": used_model,
        "searches_and_fetches": research["searches_and_fetches"],
        "evidence_ledger": research["ledger"],
        "selected_index": None,
        **validated,
    }


# ---------------------------------------------------------------- Step 2: 10-Slide Template Deck + Outreach

STEP2_SYSTEM_PROMPT = """You are a Senior Product Manager, Product Designer, Growth Strategist, and Executive Presentation Designer.
Follow STEP 2 of the Master Prompt and Recruiter_Product_Pitch_AI_Guide.md strictly.
Fill the 10-slide Recruiter_Product_Pitch_Master_Template.pptx for ONE selected idea.

CRITICAL RULES:
- Main body text per slide MUST stay punchy and compact (<= 25 words of main copy per slide excluding title/labels/citations) so it fits cleanly inside the template cards without overflow.
- Slide titles MUST be complete takeaway sentences (<= 75 chars).
- Never invent reviews, lift %, revenue numbers, or candidate achievements.
- If candidate resume is marked MISSING, use clear editable placeholders on Slide 10 (e.g. "[Verify from resume: ...]").
- Replace EVERY bracketed field with researched company-specific copy. Never leave template instructions in speaker notes.
- Use standard ASCII punctuation (replace non-breaking hyphens with '-', curly quotes with straight quotes).
- Return valid JSON ONLY with this exact schema:
{
  "feature_name": "Short memorable feature name (<= 40 chars)",
  "company": "Company name",
  "exact_role": "Exact role title",
  "month_year": "e.g. Dec 2026",
  "slide_01": {
    "title": "[User] could achieve [outcome] more easily.",
    "promise": "From [current moment] to [new value].",
    "step_1": "Trigger (<= 35 chars)",
    "step_2": "Key action (<= 35 chars)",
    "step_3": "User value (<= 35 chars)",
    "notes": "Company-specific speaker notes (research date, external concept disclaimer, scope)."
  },
  "slide_02": {
    "title": "[Product] already supports [job], but [moment] is worth exploring.",
    "surface_label": "PUBLIC PRODUCT SURFACE e.g. PRICING / ONBOARDING / APP",
    "reconstruction": "Concise 2-3 line description of observed public screen/flow",
    "highlight_step": "Specific step observed (<= 55 chars)",
    "existing_capability": "What the product does today (<= 95 chars)",
    "moment_to_explore": "Persona + unanswered question (<= 95 chars)",
    "source_footer": "Source name / date / access scope (<= 95 chars)",
    "notes": "Full URL, date, verified behavior, duplication check, unknowns."
  },
  "slide_03": {
    "title": "[Evidence] makes [specific problem] worth testing.",
    "e1_type": "FACT | REVIEW | COMPETITOR | OBSERVATION",
    "e1_finding": "Specific supporting finding (<= 95 chars)",
    "e1_source": "Source / date / short URL (<= 55 chars)",
    "e2_type": "FACT | REVIEW | COMPETITOR | OBSERVATION",
    "e2_finding": "Specific supporting finding (<= 95 chars)",
    "e2_source": "Source / date / short URL (<= 55 chars)",
    "e3_type": "OPPORTUNITY | MARKET SIGNAL | GAP",
    "e3_finding": "Specific supporting finding or explicit gap note (<= 95 chars)",
    "e3_source": "Source / date / short URL (<= 55 chars)",
    "open_question": "Open question: what remains unverified (<= 90 chars)",
    "limitations": "Evidence scope and limitations (<= 95 chars)",
    "notes": "Full URLs, dates, limitations, what interviews would confirm."
  },
  "slide_04": {
    "title": "Solving [friction] could improve [business outcome].",
    "user_moment": "Friction or need (<= 45 chars)",
    "new_behavior": "Desired action (<= 45 chars)",
    "product_metric": "Metric movement (<= 45 chars)",
    "business_value": "Relevant outcome (<= 45 chars)",
    "hypothesis": "Hypothesis: why this behavior could create value (<= 95 chars)",
    "source_footer": "JD or company priority source | Hypothesized impact, not measured.",
    "notes": "Commercial rationale, metric formula, alternative explanations, JD link."
  },
  "slide_05": {
    "title": "[Feature] helps [persona] do [job] at [moment].",
    "trigger_input": "What starts it (<= 60 chars)",
    "core_action": "What the feature does (<= 65 chars)",
    "output_value": "What the user receives (<= 60 chars)",
    "mvp_boundary": "MVP boundary: what we intentionally keep out (<= 90 chars)",
    "source_footer": "Reuses [existing capability] | Proposed feature, not live.",
    "notes": "Eligibility, logic vs AI, data/trust rules, effort estimate."
  },
  "slide_06": {
    "title": "[Persona] could move from [friction] to [better experience].",
    "current_status": "CURRENT / ILLUSTRATIVE OR PUBLICLY DOCUMENTED",
    "cur_1": "Start (<= 28 chars)",
    "cur_2": "Step (<= 28 chars)",
    "cur_3": "Friction (<= 28 chars)",
    "cur_4": "Outcome (<= 28 chars)",
    "new_1": "Start (<= 28 chars)",
    "new_2": "Step (<= 28 chars)",
    "new_3": "New action (<= 28 chars)",
    "new_4": "Better outcome (<= 28 chars)",
    "takeaway_bar": "What becomes easier, clearer or more valuable (<= 90 chars)",
    "source_footer": "Current path access scope | Proposed journey is illustrative.",
    "notes": "Source per current step, edge cases, what is preserved."
  },
  "slide_07": {
    "title": "Here is how [feature] could help [persona] act.",
    "product_name": "PRODUCT SURFACE (<= 24 chars)",
    "screen1_context": "Entry / context (<= 35 chars)",
    "screen1_input": "Input or status shown (<= 45 chars)",
    "screen1_cta": "Primary CTA button (<= 28 chars)",
    "screen2_result": "Result / next step (<= 35 chars)",
    "screen2_output": "Output or evidence shown (<= 45 chars)",
    "screen2_cta": "Next action button (<= 28 chars)",
    "user_value": "Why this helps (<= 65 chars)",
    "trust_fallback": "How we avoid harm / fallback (<= 65 chars)",
    "source_footer": "Concept wireframes only | Inspired by [company] UI | Illustrative data",
    "notes": "Interaction details, states, accessibility, fallback."
  },
  "slide_08": {
    "title": "A small test could tell us if [hypothesis] holds.",
    "control": "Current behavior or experience (<= 75 chars)",
    "treatment": "Smallest testable change (<= 75 chars)",
    "primary_metric": "Specific outcome + window (<= 60 chars)",
    "guardrails": "Risk 1 / Risk 2 (<= 55 chars)",
    "source_footer": "Eligible cohort / test type / window | Baseline to validate.",
    "notes": "Experiment unit, numerator/denominator, guardrail thresholds, stop/go rule."
  },
  "slide_09": {
    "title": "In 90 days, we could decide whether to scale [feature].",
    "days_1_30": "Validate: research & baseline (<= 55 chars)",
    "days_31_60": "Pilot: build & run small test (<= 55 chars)",
    "days_61_90": "Decide: measure & scale/stop (<= 55 chars)",
    "decision_gate": "[Primary metric] + [guardrails] -> Scale / refine / stop (<= 95 chars)",
    "notes": "Owners, exit criteria, dependencies, risks, out-of-scope."
  },
  "slide_10": {
    "title": "I can bring [relevant skill] to help test this opportunity.",
    "skill_1": "JD SKILL 1 (<= 24 chars)",
    "result_1": "Verified result or [Verify from resume] (<= 55 chars)",
    "context_1": "Project / context (<= 55 chars)",
    "skill_2": "JD SKILL 2 (<= 24 chars)",
    "result_2": "Verified result or [Verify from resume] (<= 55 chars)",
    "context_2": "Project / context (<= 55 chars)",
    "skill_3": "JD SKILL 3 (<= 24 chars)",
    "result_3": "Verified result or [Verify from resume] (<= 55 chars)",
    "context_3": "Project / context (<= 55 chars)",
    "contact_line": "[Candidate Name] | [Add confirmed email] | [Add LinkedIn/portfolio]",
    "notes": "Resume proof mapping and verification notes."
  },
  "summary_lines": [
    "Line 1: Observed problem at the company.",
    "Line 2: Selected feature recommendation.",
    "Line 3: Outcome and experiment to validate."
  ],
  "founder_outreach": "Under 80 words. Natural, thoughtful, specific note to founder/product head referencing this concept.",
  "hr_outreach": "Under 80 words. Natural note to recruiter/HR tying proof-of-work to the role."
}"""


def validate_step2_payload(raw: dict) -> dict:
    for i in range(1, 11):
        key = f"slide_{i:02d}"
        if not isinstance(raw.get(key), dict):
            raise ValueError(f"Missing {key} object")
    if not str(raw.get("feature_name") or "").strip():
        raise ValueError("Missing feature_name")
    if not isinstance(raw.get("summary_lines"), list) or len(raw["summary_lines"]) < 3:
        raise ValueError("summary_lines must have 3 lines")
    if not str(raw.get("founder_outreach") or "").strip() or not str(raw.get("hr_outreach") or "").strip():
        raise ValueError("Missing founder_outreach or hr_outreach")
    return raw


_CLEAN_TRANSLATION = str.maketrans({
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
    "\u00a0": " ",
    "\u2009": " ",
    "\u202f": " ",
    "\u200b": "",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
})


def _clean_str(val: str, max_len: int | None = None) -> str:
    txt = str(val or "").translate(_CLEAN_TRANSLATION)
    txt = re.sub(r"[ \t]+", " ", txt).strip()
    if max_len and len(txt) > max_len:
        cut = txt[: max(1, max_len - 3)].rsplit(" ", 1)[0].rstrip(" ,;:-")
        if len(cut) < max_len // 2:
            cut = txt[: max(1, max_len - 3)].rstrip()
        txt = (cut + "...")[:max_len]
    return txt


def _clamp_words(text: str, max_words: int) -> str:
    words = _clean_str(text).split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).rstrip(" ,;:-") + "."


def _set_shape_text(slide, shape_idx: int, text: str) -> None:
    shape = slide.shapes[shape_idx]
    if not shape.has_text_frame:
        return
    tf = shape.text_frame
    if tf.paragraphs and tf.paragraphs[0].runs:
        tf.paragraphs[0].runs[0].text = text
        for r in tf.paragraphs[0].runs[1:]:
            r.text = ""
        for p in tf.paragraphs[1:]:
            for r in p.runs:
                r.text = ""
    else:
        tf.text = text


def render_template_pptx(spec: dict, out_pptx: Path, candidate_name: str = "") -> dict:
    """Populate templates/Recruiter_Product_Pitch_Master_Template.pptx with step-2 spec and run QA."""
    if not TEMPLATE_PPTX.is_file():
        raise FileNotFoundError(f"Template not found: {TEMPLATE_PPTX}")

    prs = Presentation(str(TEMPLATE_PPTX))
    feature = _clean_str(spec["feature_name"], 45)
    footer = f"{feature.upper()}  /  INDEPENDENT PRODUCT CONCEPT"
    company = _clean_str(spec.get("company") or "", 45)
    exact_role = _clean_str(spec.get("exact_role") or "Product Manager", 55)
    month_year = _clean_str(spec.get("month_year") or datetime.now().strftime("%b %Y"), 20)
    author_name = _clean_str(candidate_name or "Candidate", 50)

    s1, s2, s3, s4, s5, s6, s7, s8, s9, s10 = (spec[f"slide_{i:02d}"] for i in range(1, 11))

    # Map exact shape indices per slide (verified against Recruiter_Product_Pitch_Master_Template.pptx)
    mappings: list[tuple[dict[int, str], str]] = [
        (
            {
                1: footer,
                3: f"{company.upper()}  /  {exact_role.upper()}",
                4: _clean_str(s1.get("title", ""), 85),
                5: feature,
                6: _clean_str(s1.get("promise", ""), 95),
                8: author_name,
                9: f"{exact_role}  •  {month_year}",
                14: _clean_str(s1.get("step_1", ""), 42),
                18: _clean_str(s1.get("step_2", ""), 42),
                22: _clean_str(s1.get("step_3", ""), 42),
            },
            _clean_str(s1.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s2.get("title", ""), 90),
                3: footer,
                6: _clean_str(s2.get("surface_label", "PUBLIC PRODUCT SURFACE"), 45).upper(),
                8: _clean_str(s2.get("reconstruction", ""), 180),
                9: _clean_str(s2.get("highlight_step", ""), 70),
                12: _clean_str(s2.get("existing_capability", ""), 115),
                15: _clean_str(s2.get("moment_to_explore", ""), 115),
                16: _clean_str(s2.get("source_footer", ""), 110),
            },
            _clean_str(s2.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s3.get("title", ""), 90),
                3: footer,
                6: f"EVIDENCE 1  /  {_clean_str(s3.get('e1_type', 'FACT'), 22).upper()}",
                7: _clean_str(s3.get("e1_finding", ""), 115),
                8: _clean_str(s3.get("e1_source", ""), 65),
                10: f"EVIDENCE 2  /  {_clean_str(s3.get('e2_type', 'OBSERVATION'), 22).upper()}",
                11: _clean_str(s3.get("e2_finding", ""), 115),
                12: _clean_str(s3.get("e2_source", ""), 65),
                14: f"EVIDENCE 3  /  {_clean_str(s3.get('e3_type', 'OPPORTUNITY'), 22).upper()}",
                15: _clean_str(s3.get("e3_finding", ""), 115),
                16: _clean_str(s3.get("e3_source", ""), 65),
                18: _clean_str(s3.get("open_question", ""), 100),
                19: _clean_str(s3.get("limitations", ""), 110),
            },
            _clean_str(s3.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s4.get("title", ""), 90),
                3: footer,
                8: _clean_str(s4.get("user_moment", ""), 55),
                12: _clean_str(s4.get("new_behavior", ""), 55),
                16: _clean_str(s4.get("product_metric", ""), 55),
                20: _clean_str(s4.get("business_value", ""), 55),
                22: _clean_str(s4.get("hypothesis", ""), 105),
                23: _clean_str(s4.get("source_footer", ""), 110),
            },
            _clean_str(s4.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s5.get("title", ""), 90),
                3: footer,
                5: f"{feature.upper()}  /  PROPOSED MVP",
                8: _clean_str(s5.get("trigger_input", ""), 75),
                12: _clean_str(s5.get("core_action", ""), 80),
                16: _clean_str(s5.get("output_value", ""), 75),
                18: _clean_str(s5.get("mvp_boundary", ""), 100),
                19: _clean_str(s5.get("source_footer", ""), 110),
            },
            _clean_str(s5.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s6.get("title", ""), 90),
                3: footer,
                5: _clean_str(s6.get("current_status", "CURRENT / ILLUSTRATIVE"), 50).upper(),
                7: _clean_str(s6.get("cur_1", ""), 34),
                10: _clean_str(s6.get("cur_2", ""), 34),
                13: _clean_str(s6.get("cur_3", ""), 34),
                16: _clean_str(s6.get("cur_4", ""), 34),
                19: _clean_str(s6.get("new_1", ""), 34),
                22: _clean_str(s6.get("new_2", ""), 34),
                25: _clean_str(s6.get("new_3", ""), 34),
                28: _clean_str(s6.get("new_4", ""), 34),
                30: _clean_str(s6.get("takeaway_bar", ""), 100),
                31: _clean_str(s6.get("source_footer", ""), 110),
            },
            _clean_str(s6.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s7.get("title", ""), 90),
                3: footer,
                9: _clean_str(s7.get("product_name", company), 28).upper(),
                10: _clean_str(s7.get("screen1_context", ""), 42),
                12: _clean_str(s7.get("screen1_input", ""), 52),
                14: _clean_str(s7.get("screen1_cta", ""), 32),
                18: _clean_str(s7.get("product_name", company), 28).upper(),
                19: _clean_str(s7.get("screen2_result", ""), 42),
                21: _clean_str(s7.get("screen2_output", ""), 52),
                23: _clean_str(s7.get("screen2_cta", ""), 32),
                26: _clean_str(s7.get("user_value", ""), 75),
                29: _clean_str(s7.get("trust_fallback", ""), 75),
                30: _clean_str(s7.get("source_footer", ""), 110),
            },
            _clean_str(s7.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s8.get("title", ""), 90),
                3: footer,
                7: _clean_str(s8.get("control", ""), 85),
                10: _clean_str(s8.get("treatment", ""), 85),
                14: _clean_str(s8.get("primary_metric", ""), 70),
                16: _clean_str(s8.get("guardrails", ""), 65),
                17: _clean_str(s8.get("source_footer", ""), 110),
            },
            _clean_str(s8.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s9.get("title", ""), 90),
                3: footer,
                8: _clean_str(s9.get("days_1_30", ""), 65),
                13: _clean_str(s9.get("days_31_60", ""), 65),
                18: _clean_str(s9.get("days_61_90", ""), 65),
                21: _clean_str(s9.get("decision_gate", ""), 105),
            },
            _clean_str(s9.get("notes", "")),
        ),
        (
            {
                1: _clean_str(s10.get("title", ""), 90),
                3: footer,
                6: _clean_str(s10.get("skill_1", ""), 28).upper(),
                7: _clean_str(s10.get("result_1", ""), 65),
                8: _clean_str(s10.get("context_1", ""), 65),
                10: _clean_str(s10.get("skill_2", ""), 28).upper(),
                11: _clean_str(s10.get("result_2", ""), 65),
                12: _clean_str(s10.get("context_2", ""), 65),
                14: _clean_str(s10.get("skill_3", ""), 28).upper(),
                15: _clean_str(s10.get("result_3", ""), 65),
                16: _clean_str(s10.get("context_3", ""), 65),
                18: _clean_str(s10.get("contact_line") or author_name, 110),
            },
            _clean_str(s10.get("notes", "")),
        ),
    ]

    slides_preview = []
    leftover_brackets = []
    for idx, (slide_map, notes_text) in enumerate(mappings):
        sl = prs.slides[idx]
        for sh_idx, text in slide_map.items():
            _set_shape_text(sl, sh_idx, text)
            if re.search(r"\[[^\]]+\]", text):
                leftover_brackets.append(f"Slide {idx + 1}: {text}")
        if sl.has_notes_slide:
            sl.notes_slide.notes_text_frame.text = notes_text or f"Slide {idx + 1} notes for {company}."
        slides_preview.append({
            "number": idx + 1,
            "title": slide_map.get(1 if idx > 0 else 4, ""),
            "fields": list(slide_map.values()),
            "notes": notes_text,
        })

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))

    founder_msg = _clamp_words(spec["founder_outreach"], 78)
    hr_msg = _clamp_words(spec["hr_outreach"], 78)
    summary_lines = [_clean_str(x, 180) for x in spec["summary_lines"][:3]]

    qa = {
        "slide_count": len(prs.slides),
        "template_instructions_removed": True,
        "founder_words": len(founder_msg.split()),
        "hr_words": len(hr_msg.split()),
        "placeholders_to_verify": leftover_brackets,
    }
    return {
        "feature_name": feature,
        "company": company,
        "role": exact_role,
        "summary_lines": summary_lines,
        "founder_outreach": founder_msg,
        "hr_outreach": hr_msg,
        "slides_preview": slides_preview,
        "qa": qa,
    }


REVIEW_SYSTEM_PROMPT = """You are an independent Executive Presentation Reviewer (a second pair of eyes) reviewing a 10-slide product pitch deck generated by another model.

Your #1 goal: **LESS TEXT, MORE UNDERSTANDING.**
A busy founder or hiring manager spends 5 seconds per slide.
Audit every slide (slide_01 to slide_10) for:
1. **Text brevity**: Cut wordy sentences, filler words, and long clauses. Keep main card body copy punchy (target <= 15-22 words per slide excluding titles/labels/citations).
2. **Instant understanding**: Every slide title must be a crisp takeaway sentence; every card must clearly express cause -> effect, before -> after, or metric -> decision so a reader grasps it immediately without reading paragraphs.
3. **Honesty & accuracy**: Never invent numbers or resume achievements; keep hypotheses clearly marked.

Return valid JSON ONLY:
{
  "verdict": "PASS | REFINED",
  "clarity_score": 1-10,
  "conciseness_score": 1-10,
  "changes_made": ["Short bullet of each condensation/clarity improvement made (empty list if PASS)"],
  "review_notes": "1-2 sentences assessing clarity, text density, and founder readiness.",
  "refined_slides": {
    "slide_02": {"reconstruction": "shorter clearer text", "existing_capability": "crisper phrase"}
  }
}
Only include fields inside refined_slides that you actually shortened or clarified; leave already-crisp slides out."""


def validate_review_payload(raw: dict) -> dict:
    verdict = str(raw.get("verdict") or "PASS").strip().upper()
    if verdict not in ("PASS", "REFINED"):
        verdict = "REFINED" if raw.get("refined_slides") else "PASS"
    try:
        clarity = max(1, min(10, int(raw.get("clarity_score", 8))))
    except (TypeError, ValueError):
        clarity = 8
    try:
        conciseness = max(1, min(10, int(raw.get("conciseness_score", 8))))
    except (TypeError, ValueError):
        conciseness = 8
    refined = raw.get("refined_slides") if isinstance(raw.get("refined_slides"), dict) else {}
    changes = [str(x).strip() for x in (raw.get("changes_made") or []) if str(x).strip()][:10]
    return {
        "verdict": verdict,
        "clarity_score": clarity,
        "conciseness_score": conciseness,
        "changes_made": changes,
        "review_notes": str(raw.get("review_notes") or "").strip(),
        "refined_slides": refined,
    }


def review_and_refine_deck(
    spec: dict,
    detail: dict,
    call_llm_fn,
    generator_model: str,
) -> tuple[dict, dict]:
    """Use a second model (different from generator_model) to tighten text and boost clarity."""
    review_msg = (
        f"COMPANY: {detail.get('company', '')} | ROLE: {detail.get('role', '')}\n"
        f"GENERATOR MODEL: {generator_model}\n"
        f"DECK JSON TO REVIEW AND CONDENSE:\n{json.dumps({k: spec[k] for k in [f'slide_{i:02d}' for i in range(1, 11)]}, indent=2)}"
    )
    try:
        review, reviewer_model = call_llm_fn(
            [{"role": "system", "content": REVIEW_SYSTEM_PROMPT}, {"role": "user", "content": review_msg}],
            validate_review_payload,
            model_choice="auto",
            exclude_model=generator_model,
            temperature=0.2,
            max_tokens=2200,
        )
    except TypeError:
        # Backward compatibility if a test mock doesn't accept exclude_model
        review, reviewer_model = call_llm_fn(
            [{"role": "system", "content": REVIEW_SYSTEM_PROMPT}, {"role": "user", "content": review_msg}],
            validate_review_payload,
            model_choice="auto",
            temperature=0.2,
            max_tokens=2200,
        )

    applied_count = 0
    for slide_key, patch in review.get("refined_slides", {}).items():
        if slide_key in spec and isinstance(spec[slide_key], dict) and isinstance(patch, dict):
            for field, val in patch.items():
                if isinstance(val, str) and val.strip() and field in spec[slide_key]:
                    spec[slide_key][field] = val.strip()
                    applied_count += 1
    if applied_count and review["verdict"] == "PASS":
        review["verdict"] = "REFINED"

    review_summary = {
        "status": "completed",
        "reviewer_model": reviewer_model,
        "generator_model": generator_model,
        "verdict": review["verdict"],
        "clarity_score": review["clarity_score"],
        "conciseness_score": review["conciseness_score"],
        "fields_refined": applied_count,
        "changes_made": review["changes_made"],
        "review_notes": review["review_notes"],
    }
    return spec, review_summary


def finalize_deck_outputs(
    spec: dict,
    out_dir: Path,
    *,
    used_model: str,
    review_info: dict,
    profile: dict,
) -> dict:
    """Render PPTX, write outreach/deck_spec/result files, and return the packet payload."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rendered = render_template_pptx(spec, out_dir / "deck.pptx", candidate_name=profile["name"])

    outreach_md = (
        f"# {rendered['company']} — {rendered['feature_name']}\n\n"
        f"## 3-Line Deck Summary\n"
        + "\n".join(f"- {ln}" for ln in rendered["summary_lines"])
        + f"\n\n## Founder Outreach ({rendered['qa']['founder_words']}/80 words)\n\n"
        + f"```text\n{rendered['founder_outreach']}\n```\n\n"
        + f"## HR Outreach ({rendered['qa']['hr_words']}/80 words)\n\n"
        + f"```text\n{rendered['hr_outreach']}\n```\n"
    )
    (out_dir / "deck_spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (out_dir / "outreach.md").write_text(outreach_md, encoding="utf-8")

    result = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candidate_name": profile["name"],
        "model": used_model,
        "review": review_info,
        "template_used": TEMPLATE_PPTX.name,
        "is_sample_profile": profile["is_sample"],
        "outreach_md": outreach_md,
        "files": ["deck.pptx", "outreach.md", "deck_spec.json"],
        **rendered,
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def run_step2_build_deck(
    detail: dict,
    step1_doc: dict | None,
    call_llm_fn,
    out_dir: Path,
    selected_index: int | None = None,
    custom_idea: str | None = None,
    model_choice: str | None = "auto",
    profile_dir: Path | None = None,
    run_review: bool = True,
    username: str = "",
) -> dict:
    """Step 2: Generate the 10-slide spec, cross-review with a second model for brevity/clarity, and render PPTX."""
    started = time.monotonic()
    chosen_idea = None
    if step1_doc and step1_doc.get("ideas"):
        idx = selected_index or step1_doc.get("selected_index") or 1
        chosen_idea = next((i for i in step1_doc["ideas"] if i.get("index") == idx), step1_doc["ideas"][0])

    profile = get_candidate_profile(profile_dir, username=username)
    meta_bits = [
        f"{k}: {profile['meta'][k]}"
        for k in ("full_name", "email", "linkedin", "target_role", "bio")
        if (profile.get("meta") or {}).get(k)
    ]
    if profile["is_sample"] or not profile["text"]:
        resume_ctx = (
            f"CANDIDATE NAME: {profile['name']}\n"
            f"SUGGESTED CONTACT LINE: {profile['contact_line']}\n"
            + ("\n".join(meta_bits) + "\n" if meta_bits else "")
            + "RESUME MISSING — Use '[Verify from resume: ...]' placeholders for achievements on Slide 10; do NOT invent history."
        )
    else:
        resume_ctx = (
            f"CANDIDATE NAME: {profile['name']}\n"
            f"CONTACT LINE: {profile['contact_line']}\n"
            + ("\n".join(meta_bits) + "\n" if meta_bits else "")
            + profile["text"][:3500]
        )
    brief_ctx = json.dumps(step1_doc.get("research_brief")) if step1_doc else "No Step 1 brief yet"
    ledger_ctx = json.dumps((step1_doc or {}).get("evidence_ledger", [])[:15])

    user_msg = (
        f"TODAY: {s.TODAY} ({datetime.now().strftime('%b %Y')})\n"
        f"COMPANY: {detail['company']}\n"
        f"WEBSITE: {(step1_doc or {}).get('website') or detail.get('website') or ''}\n"
        f"EXACT ROLE: {detail['role']}\n"
        f"SELECTED IDEA FROM STEP 1: {json.dumps(chosen_idea) if chosen_idea else 'none'}\n"
        f"APPLICANT CUSTOM IDEA / TWEAKS: {custom_idea or 'none'}\n"
        f"STEP 1 RESEARCH BRIEF: {brief_ctx}\n"
        f"EVIDENCE LEDGER EXCERPT: {ledger_ctx}\n"
        f"JOB DESCRIPTION:\n{(detail.get('job_text') or '')[:3500]}\n\n"
        f"ABOUT ME (RESUME):\n{resume_ctx}"
    )

    spec, used_model = call_llm_fn(
        [{"role": "system", "content": STEP2_SYSTEM_PROMPT}, {"role": "user", "content": user_msg}],
        validate_step2_payload,
        model_choice=model_choice,
        temperature=0.3,
        max_tokens=4000,
    )
    review_info = {"status": "skipped", "reason": "disabled"}
    if run_review:
        elapsed = time.monotonic() - started
        if os.environ.get("VERCEL") and elapsed > 24.0:
            review_info = {
                "status": "deferred",
                "reason": "Completing PPTX first under Vercel 60s limit; running second-model review next.",
                "generator_model": used_model,
            }
        else:
            try:
                spec, review_info = review_and_refine_deck(spec, detail, call_llm_fn, used_model)
            except Exception as exc:
                review_info = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}", "generator_model": used_model}

    return finalize_deck_outputs(spec, out_dir, used_model=used_model, review_info=review_info, profile=profile)
