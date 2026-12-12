"""Direct per-account JSON store for ApplyBot UI (works with zero Notion dependency)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from career_ops_sources import canonical_url_key


def _norm_pair(company: str, title: str) -> str:
    c = re.sub(
        r"\b(pvt|private|limited|ltd|inc|llc|llp|corp|corporation|gmbh|technologies|software|solutions)\b",
        "",
        (company or "").lower(),
    )
    return re.sub(r"[^a-z0-9]", "", c) + "|" + re.sub(r"[^a-z0-9]", "", (title or "").lower())


def load_list(path: Path | None) -> list[dict]:
    if not path or not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def save_list(path: Path, items: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def dedup_state_from_cards(cards: list[dict]) -> tuple[set[str], set[str], set[str], dict[str, int]]:
    """Extract dedup keys, normalized (company, title), canonical URLs, and per-company counts."""
    have_keys: set[str] = set()
    have_names: set[str] = set()
    have_urls: set[str] = set()
    per_company: dict[str, int] = {}
    for c in cards:
        dk = (c.get("dedup_key") or "").strip()
        if dk:
            have_keys.add(dk)
        company = (c.get("company") or "").strip()
        role = (c.get("role") or "").strip()
        if company or role:
            have_names.add(_norm_pair(company, role))
        if company:
            per_company[company.lower()] = per_company.get(company.lower(), 0) + 1
        for fld in ("link", "apply"):
            cu = canonical_url_key(c.get(fld))
            if cu:
                have_urls.add(cu)
    return have_keys, have_names, have_urls, per_company


def job_to_ui_card(
    j: dict[str, Any],
    *,
    resolved_website: str = "",
    today: str = "",
    page_id: str | None = None,
    stage: str = "Inbox",
) -> dict[str, Any]:
    """Convert a fetched/screened job dict into a full UI Shortlist card."""
    s = j.get("screen") or {}
    rc = j.get("rc") or {"total": int(j.get("fit") or 50), "band": "Medium", "parts": {}}
    parts = rc.get("parts") or {}
    reasons = [str(r) for r in (s.get("reasons") or [])[:3]]
    company = (j.get("company") or "").strip()
    role = (j.get("title") or "").strip()
    dk = (j.get("key") or "").strip() or hashlib.sha1(f"{company}|{role}|{j.get('link', '')}".encode()).hexdigest()[:16]
    cid = page_id or ("ui-" + hashlib.sha1(dk.encode("utf-8")).hexdigest()[:16])

    posted_dt = j.get("posted")
    posted_str = posted_dt.date().isoformat() if hasattr(posted_dt, "date") else (str(posted_dt)[:10] if posted_dt else None)
    split = (
        f"Fit {parts.get('fit', 0)}/30 · Problem {parts.get('problem', 0)}/20 · "
        f"Edge {parts.get('edge', 0)}/15 · Reachable {parts.get('reachable', 0)}/15 · "
        f"Timing {parts.get('timing', 0)}/10"
        if parts else "Rule & lexical resume match (Notion/Groq optional)"
    )
    return {
        "id": cid,
        "name": f"{company} · {role}"[:200],
        "company": company,
        "role": role,
        "website": resolved_website or (j.get("website") or ""),
        "location": (j.get("location") or "").strip(),
        "stage": stage,
        "build": stage in ("Shortlisted", "Finalized"),
        "reply_chance": int(rc.get("total") or 50),
        "band": rc.get("band") or ("High" if (rc.get("total") or 0) >= 70 else "Medium" if (rc.get("total") or 0) >= 50 else "Low"),
        "fit": int(j.get("fit") or 50),
        "reasons": "\n".join(f"{i}. {r}" for i, r in enumerate(reasons, 1)),
        "reasons_list": reasons,
        "link": j.get("link") or "",
        "apply": j.get("apply") or j.get("link") or "",
        "posted": posted_str,
        "added": today or None,
        "source": (j.get("source") or "").strip(),
        "dedup_key": dk,
        "chosen_idea": "",
        "job_text": (j.get("text") or "")[:8000],
        "hypothesis": str(s.get("problem") or ""),
        "reply_split": split,
        "news_links": list(j.get("news_links") or []),
    }


def merge_cards(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], int]:
    """Merge new cards into existing list while preventing duplicates on id, dedup_key, name, or canonical URL."""
    have_ids = {str(c.get("id") or "") for c in existing if c.get("id")}
    have_keys, have_names, have_urls, _ = dedup_state_from_cards(existing)
    added_cards: list[dict] = []
    for c in incoming:
        cid = str(c.get("id") or "")
        dk = (c.get("dedup_key") or "").strip()
        nm = _norm_pair(c.get("company") or "", c.get("role") or "")
        urls = {u for u in (canonical_url_key(c.get("link")), canonical_url_key(c.get("apply"))) if u}
        if (
            (cid and cid in have_ids)
            or (dk and dk in have_keys)
            or (nm and nm in have_names)
            or bool(urls & have_urls)
        ):
            continue
        if cid:
            have_ids.add(cid)
        if dk:
            have_keys.add(dk)
        if nm:
            have_names.add(nm)
        have_urls.update(urls)
        added_cards.append(c)
    return added_cards + list(existing), len(added_cards)


def append_attention_items(path: Path, failures: list[tuple[str, str, str]], stamp: str) -> int:
    """Append unresolved non-duplicate attention items into attention.json."""
    existing = load_list(path)
    open_names = {str(item.get("name") or "") for item in existing if not item.get("done")}
    added = 0
    for name, source, error in failures:
        title = name[:200]
        if title in open_names:
            continue
        open_names.add(title)
        aid = "att-" + hashlib.sha1(f"{title}|{source}".encode()).hexdigest()[:12]
        existing.insert(0, {
            "id": aid,
            "name": title,
            "source": source,
            "error": error[:1500],
            "when": stamp,
            "done": False,
        })
        added += 1
    if added:
        save_list(path, existing)
    return added
