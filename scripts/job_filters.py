"""Per-account curated job filtering, presets, and serialization helpers."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

ALL_SOURCE_GROUPS = (
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "workday",
    "remotive",
    "remoteok",
    "himalayas",
    "jobicy",
    "weworkremotely",
    "workingnomads",
    "arbeitnow",
    "hackernews",
    "serpapi",
)

WORK_MODES = ("remote_or_onsite", "remote_only", "hybrid_onsite", "any")

DEFAULT_FILTERS: dict[str, Any] = {
    "curated_only": True,
    "work_mode": "remote_or_onsite",
    "title_include": [
        "product manager",
        "associate product manager",
        "apm",
        "growth",
        "ai product",
        "founder's office",
        "chief of staff office",
        "product analyst",
        "program manager",
        "business analyst",
    ],
    "title_exclude": [
        "senior",
        "sr.",
        "sr",
        "staff",
        "principal",
        "lead",
        "director",
        "head",
        "vp",
        "vice president",
        "group",
        "avp",
        "chief",
        "architect",
        "dir",
        "intern",
        "internship",
        "freshers",
        "campus",
        "engineer",
        "engineering",
        "developer",
        "designer",
        "design",
        "marketing",
        "marketer",
        "sales",
        "account",
        "counsel",
        "recruiter",
        "content",
        "finance",
        "iii",
        "iv",
    ],
    "locations_include": [
        "hyderabad",
        "bangalore",
        "bengaluru",
        "mumbai",
        "gurgaon",
        "gurugram",
        "delhi",
        "noida",
        "pune",
        "chennai",
        "kolkata",
        "ahmedabad",
        "india",
        "remote",
        "anywhere",
        "worldwide",
        "global",
        "apac",
    ],
    "locations_exclude": [
        "us only",
        "usa only",
        "u.s. only",
        "united states",
        "remote - us",
        "remote, us",
        "us remote",
        "europe",
        "emea",
        "amer",
        "latam",
        "uk only",
        "united kingdom",
        "canada",
        "australia",
        "germany",
        "france",
        "spain",
        "poland",
        "brazil",
    ],
    "allow_global_remote": True,
    "min_experience_years": 0,
    "max_experience_years": 3,
    "include_unspecified_experience": True,
    "description_include": [],
    "description_exclude": [],
    "min_description_words": 40,
    "max_age_ats_days": 45,
    "max_age_search_days": 21,
    "max_per_company": 2,
    "shortlist_size": 20,
    "enabled_sources": list(ALL_SOURCE_GROUPS),
    "schedule_8am_enabled": True,
    "last_scheduled_run_date": "",
}

FILTER_PRESETS: dict[str, dict[str, Any]] = {
    "hyderabad_remote_pm": {
        "label": "PM / APM · Hyderabad + Remote",
        "filters": {
            "curated_only": True,
            "work_mode": "remote_or_onsite",
            "title_include": [
                "product manager",
                "associate product manager",
                "apm",
                "ai product",
                "growth product",
                "founder's office",
                "product analyst",
            ],
            "locations_include": ["hyderabad", "remote", "anywhere", "worldwide", "global", "india"],
            "allow_global_remote": True,
            "min_experience_years": 0,
            "max_experience_years": 3,
        },
    },
    "remote_only_pm": {
        "label": "Remote Only · Product Manager",
        "filters": {
            "curated_only": True,
            "work_mode": "remote_only",
            "title_include": ["product manager", "associate product manager", "apm", "ai product", "growth product", "product analyst"],
            "locations_include": ["remote", "anywhere", "worldwide", "global", "india", "apac"],
            "allow_global_remote": True,
            "min_experience_years": 0,
            "max_experience_years": 4,
        },
    },
    "hyderabad_local_hybrid": {
        "label": "Hyderabad Working / Hybrid · Product",
        "filters": {
            "curated_only": True,
            "work_mode": "hybrid_onsite",
            "locations_include": ["hyderabad", "secunderabad", "telangana"],
            "allow_global_remote": False,
            "min_experience_years": 0,
            "max_experience_years": 4,
        },
    },
    "india_all_pm": {
        "label": "All India + Remote · APM / Growth / AI PM",
        "filters": deepcopy(DEFAULT_FILTERS),
    },
}

_REMOTE_SIGNAL_RE = re.compile(r"\b(remote|anywhere|worldwide|wfh|work from home|distributed|global)\b", re.I)
_HYBRID_ONSITE_RE = re.compile(r"\b(hybrid|on[\s-]?site|in[\s-]?office|office)\b", re.I)
_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|-|–|to)?\s*(\d{1,2})?\s*\+?\s*(?:years|yrs)(?:['’]s?)?(?:\s+of)?[^.\n]{0,60}?experience",
    re.I,
)


def _clean_list(raw: Any, default: list[str]) -> list[str]:
    if raw is None:
        return list(default)
    if isinstance(raw, str):
        items = re.split(r"[,;\n]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x) for x in raw]
    else:
        return list(default)
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        s = item.strip()
        if not s:
            continue
        k = s.lower()
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def normalize_filters(raw: dict | None = None) -> dict[str, Any]:
    """Normalize and validate an account filter config against DEFAULT_FILTERS."""
    src = raw if isinstance(raw, dict) else {}
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_FILTERS.items()}

    out["curated_only"] = bool(src.get("curated_only", out["curated_only"]))
    wm = str(src.get("work_mode") or out["work_mode"]).strip().lower()
    out["work_mode"] = wm if wm in WORK_MODES else DEFAULT_FILTERS["work_mode"]

    for key in ("title_include", "title_exclude", "locations_include", "locations_exclude", "description_include", "description_exclude"):
        if key in src:
            out[key] = _clean_list(src[key], DEFAULT_FILTERS[key])

    if "enabled_sources" in src:
        allowed = set(ALL_SOURCE_GROUPS)
        cleaned = [x.lower() for x in _clean_list(src["enabled_sources"], ALL_SOURCE_GROUPS) if x.lower() in allowed]
        out["enabled_sources"] = cleaned or list(ALL_SOURCE_GROUPS)

    out["allow_global_remote"] = bool(src.get("allow_global_remote", out["allow_global_remote"]))
    out["include_unspecified_experience"] = bool(src.get("include_unspecified_experience", out["include_unspecified_experience"]))
    out["min_experience_years"] = _clamp_int(src.get("min_experience_years"), out["min_experience_years"], 0, 20)
    out["max_experience_years"] = _clamp_int(src.get("max_experience_years"), out["max_experience_years"], out["min_experience_years"], 25)
    out["min_description_words"] = _clamp_int(src.get("min_description_words"), out["min_description_words"], 0, 500)
    out["max_age_ats_days"] = _clamp_int(src.get("max_age_ats_days"), out["max_age_ats_days"], 1, 180)
    out["max_age_search_days"] = _clamp_int(src.get("max_age_search_days"), out["max_age_search_days"], 1, 180)
    out["max_per_company"] = _clamp_int(src.get("max_per_company"), out["max_per_company"], 1, 10)
    out["shortlist_size"] = _clamp_int(src.get("shortlist_size"), out["shortlist_size"], 1, 100)
    out["schedule_8am_enabled"] = bool(src.get("schedule_8am_enabled", out["schedule_8am_enabled"]))
    out["last_scheduled_run_date"] = str(src.get("last_scheduled_run_date") or "").strip()[:20]
    if "updated_at" in src:
        out["updated_at"] = _clamp_int(src.get("updated_at"), 0, 0, 10**12)
    return out


def load_filters(path: Path | None) -> dict[str, Any]:
    """Load saved per-account filters or return DEFAULT_FILTERS."""
    if path and path.is_file():
        try:
            return normalize_filters(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return deepcopy(DEFAULT_FILTERS)


def save_filters(path: Path, raw: dict | None) -> dict[str, Any]:
    """Normalize and persist per-account filters cleanly."""
    normalized = normalize_filters(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, indent=2), encoding="utf-8")
    return normalized


@lru_cache(maxsize=256)
def _compile_terms_cached(terms: tuple[str, ...]) -> re.Pattern | None:
    cleaned = [t.strip() for t in terms if t and t.strip()]
    if not cleaned:
        return None
    parts = []
    for t in cleaned:
        esc = re.escape(t)
        if re.fullmatch(r"[A-Za-z0-9_ ]+", t):
            parts.append(rf"\b{esc}\b")
        else:
            parts.append(esc)
    return re.compile("(?:" + "|".join(parts) + ")", re.I)


def _compile_terms(terms: list[str] | tuple[str, ...]) -> re.Pattern | None:
    if not terms:
        return None
    return _compile_terms_cached(tuple(terms))


def geo_precheck(location: str | None, f: dict[str, Any] | None = None, *, remote_flag: bool = False, text: str = "") -> bool:
    """Fast location pre-check shared by remote job boards during fetching."""
    cfg = f or DEFAULT_FILTERS
    loc = (location or "").strip()
    inc = [x for x in (cfg.get("locations_include") or []) if x]
    exc = [x for x in (cfg.get("locations_exclude") or []) if x]
    wm = cfg.get("work_mode") or "remote_or_onsite"
    allow_global = bool(cfg.get("allow_global_remote", True))

    exc_re = _compile_terms(exc)
    inc_non_global = [x for x in inc if x.lower() not in ("remote", "anywhere", "worldwide", "global", "apac")]
    non_global_re = _compile_terms(inc_non_global)
    global_re = re.compile(r"\b(worldwide|anywhere|global|apac)\b", re.I)

    if not loc:
        return bool(remote_flag and wm in ("any", "remote_only", "remote_or_onsite") and allow_global)

    if wm == "remote_only":
        if not (_REMOTE_SIGNAL_RE.search(loc) or (remote_flag and not _HYBRID_ONSITE_RE.search(loc))):
            return False
    elif wm == "hybrid_onsite":
        if non_global_re and not non_global_re.search(loc):
            return False

    if exc_re and exc_re.search(loc):
        if not (non_global_re and non_global_re.search(loc)) and not (allow_global and global_re.search(loc)):
            return False

    inc_re = _compile_terms(inc)
    if wm == "hybrid_onsite":
        return bool(not non_global_re or non_global_re.search(loc))
    if inc_re and inc_re.search(loc):
        if _REMOTE_SIGNAL_RE.search(loc) and not (non_global_re and non_global_re.search(loc)):
            return allow_global or bool(non_global_re is None)
        return True
    return False


def job_matches_filter(j: dict[str, Any], f: dict[str, Any], *, now: datetime | None = None) -> str | None:
    """Return None when a job passes every saved filter criterion, else the drop reason."""
    if not (j.get("company") and j.get("title") and j.get("link")):
        return "incomplete"

    enabled = {s.lower() for s in (f.get("enabled_sources") or ALL_SOURCE_GROUPS)}
    src = (j.get("source") or "").split(":")[0].lower()
    if src and enabled and src not in enabled:
        return "source disabled"

    title = j.get("title") or ""
    inc_title_re = _compile_terms(f.get("title_include") or [])
    exc_title_re = _compile_terms(f.get("title_exclude") or [])
    if inc_title_re and not inc_title_re.search(title):
        return "title"
    if exc_title_re and exc_title_re.search(title):
        return "title"

    loc = (j.get("location") or "").strip()
    wm = f.get("work_mode") or "remote_or_onsite"
    allow_global = bool(f.get("allow_global_remote", True))
    inc_locs = [x for x in (f.get("locations_include") or []) if x]
    exc_locs = [x for x in (f.get("locations_exclude") or []) if x]
    non_remote_locs = [x for x in inc_locs if x.lower() not in ("remote", "anywhere", "worldwide", "global")]
    non_remote_re = _compile_terms(non_remote_locs)
    inc_loc_re = _compile_terms(inc_locs)
    exc_loc_re = _compile_terms(exc_locs)
    global_re = re.compile(r"\b(worldwide|anywhere|global)\b", re.I)

    # Apply strict work-mode and location matching
    if wm == "remote_only":
        if not _REMOTE_SIGNAL_RE.search(loc):
            return "work_mode"
    elif wm == "hybrid_onsite":
        if not non_remote_re or not non_remote_re.search(loc):
            return "work_mode"

    if wm != "any":
        if not loc:
            return "geo"
        if exc_loc_re and exc_loc_re.search(loc):
            if not (non_remote_re and non_remote_re.search(loc)) and not (allow_global and global_re.search(loc)):
                return "geo"
        if inc_loc_re and not inc_loc_re.search(loc):
            return "geo"
        if _REMOTE_SIGNAL_RE.search(loc) and not (non_remote_re and non_remote_re.search(loc)) and not allow_global:
            return "geo"

    posted = j.get("posted")
    if posted is not None and now is not None:
        max_days = int(f.get("max_age_ats_days", 45) if j.get("kind") == "ats" else f.get("max_age_search_days", 21))
        if (now - posted).days > max_days:
            return "old"

    text = j.get("text") or ""
    matches = list(_YEARS_RE.finditer(text))
    min_req = int(f.get("min_experience_years", 0))
    max_req = int(f.get("max_experience_years", 3))
    if matches:
        mins = [int(m.group(1)) for m in matches]
        if min(mins) > max_req:
            return "experience"
        highs = [int(m.group(2) or m.group(1)) for m in matches]
        if max(highs) < min_req:
            return "experience"
    elif not f.get("include_unspecified_experience", True):
        return "experience"

    if len(text.split()) < int(f.get("min_description_words", 40)):
        return "no description"

    desc_exc_re = _compile_terms(f.get("description_exclude") or [])
    desc_inc_re = _compile_terms(f.get("description_include") or [])
    if desc_exc_re and desc_exc_re.search(text):
        return "description"
    if desc_inc_re and not desc_inc_re.search(text):
        return "description"

    return None
