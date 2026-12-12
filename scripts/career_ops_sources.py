"""Career-ops job fetchers and canonical URL deduplication helpers.

Ports high-signal zero-auth HTTP/JSON/RSS providers and RFC-style URL
canonicalization patterns from https://github.com/career-ops-hq/career-ops
using Python stdlib only (no Playwright/Node runtime required).
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable

# Known click/campaign tracking params (ported from career-ops/url-key.mjs)
_TRACKING_PARAM_PATTERNS = (
    re.compile(r"^utm_", re.I),
    re.compile(r"^gh_src$", re.I),
    re.compile(r"^fbclid$", re.I),
    re.compile(r"^gclid$", re.I),
    re.compile(r"^mc_cid$", re.I),
    re.compile(r"^mc_eid$", re.I),
    re.compile(r"^igshid$", re.I),
    re.compile(r"^_hsenc$", re.I),
    re.compile(r"^_hsmi$", re.I),
    re.compile(r"^trk$", re.I),
    re.compile(r"^trackingid$", re.I),
    re.compile(r"^msclkid$", re.I),
    re.compile(r"^gbraid$", re.I),
    re.compile(r"^wbraid$", re.I),
    re.compile(r"^yclid$", re.I),
    re.compile(r"^ttclid$", re.I),
    re.compile(r"^twclid$", re.I),
    re.compile(r"^li_fat_id$", re.I),
    re.compile(r"^mkt_tok$", re.I),
    re.compile(r"^ref_src$", re.I),
)

_CHANNEL_PARAM_NAMES = re.compile(r"^(?:source|src|ref)$", re.I)
_CHANNEL_PARAM_VALUES = re.compile(
    r"^(?:job\s*boards?\s*:\s*)?(?:linkedin\d*|linkedinjp|indeed|glassdoor|ziprecruiter|wellfound|dice|trueup|rss|weworkremotely|arbeitnow|workingnomads|hackernews)$",
    re.I,
)

_OPEN_GEO_RE = re.compile(r"worldwide|anywhere|india|\basia\b|apac|global|remote", re.I)
_RESTRICTED_GEO_RE = re.compile(
    r"(?:\b(?:us|usa|u\.s\.|united states|amer|north america|latam|europe|eu|emea|uk|united kingdom|germany|deutschland|france|spain|poland|brazil|canada|australia|new zealand|tx|ca|ny|il|wa)\b|, (?:TX|CA|NY|IL|WA)\b)",
    re.I,
)
_INDIA_RE = re.compile(r"india|bangalore|bengaluru|hyderabad|mumbai|gurgaon|gurugram|delhi|noida|pune|chennai|kolkata|ahmedabad", re.I)

_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_JOB_LINK_HINT_RE = re.compile(
    r"(?:greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|smartrecruiters\.com|recruitee\.com|myworkdayjobs\.com|rippling\.com|gem\.com|dover\.com|/careers?|/jobs?)",
    re.I,
)
_PLACEHOLDER_COMPANY_RE = re.compile(r"^[\[(<{]?\s*(?:company(?:\s+name)?|name)\s*[\])>}]?$", re.I)


def strip_tracking_params(raw: str) -> str:
    """Remove campaign/referral query parameters while preserving functional IDs."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    try:
        parsed = urllib.parse.urlsplit(s)
    except ValueError:
        return s
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return s
    if not parsed.query:
        return s

    kept: list[tuple[str, str]] = []
    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if any(pat.match(k) for pat in _TRACKING_PARAM_PATTERNS):
            continue
        if _CHANNEL_PARAM_NAMES.match(k) and _CHANNEL_PARAM_VALUES.match(v.strip()):
            continue
        kept.append((k, v))
    new_query = urllib.parse.urlencode(kept, doseq=True)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def canonical_url_key(raw: str | None) -> str:
    """Return a normalized comparison key for an http(s) job URL, or '' if unusable."""
    if not isinstance(raw, str):
        return ""
    cleaned = strip_tracking_params(raw.strip())
    if not cleaned:
        return ""
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return ""
    port = parsed.port
    netloc = f"{host}:{port}" if port and port not in (80, 443) else host

    path = re.sub(r"/+", "/", parsed.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")

    pairs = sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    query = urllib.parse.urlencode(pairs, doseq=True)

    # Preserve fragment only if it looks like an SPA route or job identifier
    frag = parsed.fragment or ""
    keep_frag = frag if (frag.startswith("/") or "job" in frag.lower()) else ""
    return urllib.parse.urlunsplit(("https", netloc, path, query, keep_frag))


def job_canonical_urls(j: dict[str, Any]) -> set[str]:
    """Return all normalized http(s) comparison keys for a job dict."""
    urls: set[str] = set()
    for field in ("link", "apply"):
        key = canonical_url_key(j.get(field))
        if key:
            urls.add(key)
    return urls


def location_is_open_or_india(location: str | None, *, remote_flag: bool = False, text: str = "") -> bool:
    """Allow India, worldwide, APAC, or unrestricted remote roles; drop foreign-only locations."""
    loc = (location or "").strip()
    if _INDIA_RE.search(loc):
        return True
    if not loc:
        if remote_flag:
            return not _RESTRICTED_GEO_RE.search(text[:600])
        return False
    if _RESTRICTED_GEO_RE.search(loc) and not re.search(r"worldwide|anywhere|global|india|apac", loc, re.I):
        return False
    if _OPEN_GEO_RE.search(loc):
        return True
    return bool(remote_flag and not _RESTRICTED_GEO_RE.search(loc))


def _parse_pubdate(raw: str | int | float | None, when_fn: Callable[[Any], datetime | None]) -> datetime | None:
    """Parse RFC 2822, ISO 8601, or Unix timestamps safely."""
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)):
        return when_fn(raw)
    s = str(raw).strip()
    if not s:
        return None
    dt = when_fn(s)
    if dt is not None:
        return dt
    try:
        parsed = parsedate_to_datetime(s)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _tag_text(elem: ET.Element, tag_name: str) -> str:
    """Find child element text matching tag_name ignoring XML namespaces."""
    for child in elem:
        local = child.tag.rsplit("}", 1)[-1].lower()
        if local == tag_name.lower():
            return (child.text or "").strip()
    return ""


# ------------------------------------------------ multi-employer job boards

def _geo_allow(location: str | None, *, remote_flag: bool = False, text: str = "", geo_fn=None) -> bool:
    if geo_fn is not None:
        return bool(geo_fn(location, remote_flag=remote_flag, text=text))
    return location_is_open_or_india(location, remote_flag=remote_flag, text=text)


def fetch_weworkremotely(*, job_fn: Callable, fetch_fn: Callable, when_fn: Callable, geo_fn=None, **_kw) -> list[dict]:
    """Fetch jobs from We Work Remotely public RSS feed (career-ops/providers/weworkremotely.mjs)."""
    raw_xml = fetch_fn("https://weworkremotely.com/remote-jobs.rss")
    root = ET.fromstring(raw_xml.decode("utf-8", errors="replace"))
    out: list[dict] = []
    for item in root.findall("./channel/item"):
        raw_title = _tag_text(item, "title")
        if ":" in raw_title:
            company, title = [p.strip() for p in raw_title.split(":", 1)]
        else:
            company, title = "", raw_title.strip()
        region = _tag_text(item, "region")
        country = _tag_text(item, "country")
        state = _tag_text(item, "state")
        loc_parts = [p for p in (region, country, state) if p]
        location = ", ".join(dict.fromkeys(loc_parts)) or "Remote"
        if not _geo_allow(location, remote_flag=True, geo_fn=geo_fn):
            continue
        link = strip_tracking_params(_tag_text(item, "guid") or _tag_text(item, "link"))
        if not link:
            continue
        jid = link.rstrip("/").rsplit("/", 1)[-1] or re.sub(r"[^a-z0-9]+", "-", raw_title.lower())[:80]
        desc = _tag_text(item, "description")
        posted = _parse_pubdate(_tag_text(item, "pubDate"), when_fn)
        out.append(job_fn("weworkremotely", jid, company, title, location, link, desc, posted, kind="search"))
    return out


def fetch_workingnomads(*, job_fn: Callable, get_json_fn: Callable, when_fn: Callable, geo_fn=None, **_kw) -> list[dict]:
    """Fetch jobs from Working Nomads public JSON feed (career-ops/providers/workingnomads.mjs)."""
    rows = get_json_fn("https://www.workingnomads.com/api/exposed_jobs/")
    if not isinstance(rows, list):
        return []
    out: list[dict] = []
    for j in rows:
        url = strip_tracking_params(j.get("url") or "")
        title = (j.get("title") or "").strip()
        company = (j.get("company_name") or "").strip()
        location = (j.get("location") or "Remote").strip()
        if not (url and title and company):
            continue
        if not _geo_allow(location, remote_flag=True, geo_fn=geo_fn):
            continue
        jid = url.rstrip("/").rsplit("/", 1)[-1] or re.sub(r"[^a-z0-9]+", "-", f"{company}-{title}".lower())[:80]
        posted = _parse_pubdate(j.get("pub_date"), when_fn)
        out.append(job_fn("workingnomads", jid, company, title, location, url, j.get("description") or "", posted, kind="search"))
    return out


def fetch_arbeitnow(*, job_fn: Callable, get_json_fn: Callable, when_fn: Callable, geo_fn=None, max_pages: int = 2, **_kw) -> list[dict]:
    """Fetch jobs from Arbeitnow public JSON API (career-ops/providers/arbeitnow.mjs)."""
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        payload = get_json_fn(f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        rows = payload.get("data") if isinstance(payload, dict) else []
        if not rows:
            break
        for j in rows:
            url = strip_tracking_params(j.get("url") or "")
            title = (j.get("title") or "").strip()
            company = (j.get("company_name") or "").strip()
            loc = (j.get("location") or "").strip()
            is_remote = bool(j.get("remote"))
            if is_remote and "remote" not in loc.lower():
                loc = f"{loc}, Remote".strip(", ") if loc else "Remote"
            if not (url and title and company):
                continue
            if not _geo_allow(loc, remote_flag=is_remote, text=j.get("description") or "", geo_fn=geo_fn):
                continue
            jid = str(j.get("slug") or url.rstrip("/").rsplit("/", 1)[-1])
            posted = _parse_pubdate(j.get("created_at"), when_fn)
            out.append(job_fn("arbeitnow", jid, company, title, loc or "Remote", url, j.get("description") or "", posted, kind="search"))
        if len(rows) < 50:
            break
    return out


def _extract_hn_urls(raw_text: str) -> list[str]:
    """Extract cleaned HTTP(S) URLs from an HN comment."""
    found = _URL_RE.findall(html.unescape(raw_text or ""))
    urls: list[str] = []
    for u in found:
        trimmed = u.rstrip(".,;!?)")
        while trimmed.endswith("]") and trimmed.count("]") > trimmed.count("["):
            trimmed = trimmed[:-1]
        if trimmed:
            urls.append(strip_tracking_params(trimmed))
    return urls


def _parse_hn_header(first_line: str) -> tuple[str, str, str]:
    """Parse common 'Company | Role | Location | ...' Who-is-Hiring header lines."""
    parts = [p.strip() for p in first_line.split("|") if p.strip()]
    if len(parts) < 2:
        return "", "", ""
    company = _URL_RE.sub("", parts[0]).strip(" -–—[]()")
    if _PLACEHOLDER_COMPANY_RE.match(company):
        return "", "", ""
    role = parts[1]
    location = parts[2] if len(parts) >= 3 else ""
    return company[:120], role[:160], location[:120]


def fetch_hackernews(*, job_fn: Callable, get_json_fn: Callable, when_fn: Callable, title_ok_re=None, geo_fn=None, **_kw) -> list[dict]:
    """Fetch latest Ask HN: Who is hiring? thread via Algolia API (career-ops/providers/hackernews.mjs)."""
    search = get_json_fn("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=5")
    hits = search.get("hits") or [] if isinstance(search, dict) else []
    story = next((h for h in hits if "who is hiring" in (h.get("title") or "").lower()), None)
    if not story or not story.get("objectID"):
        return []
    thread = get_json_fn(f"https://hn.algolia.com/api/v1/items/{story['objectID']}")
    out: list[dict] = []
    for child in (thread.get("children") or [])[:300]:
        raw_html = child.get("text") or ""
        if not raw_html:
            continue
        first_para = re.split(r"<p\b|\n", raw_html, maxsplit=1, flags=re.I)[0]
        first_line = html.unescape(re.sub(r"<[^>]+>", " ", first_para)).strip()
        company, role, location = _parse_hn_header(first_line)
        if not (company and role):
            continue
        if title_ok_re and not title_ok_re.search(role):
            continue
        if not _geo_allow(location, remote_flag=("remote" in first_line.lower()), text=first_line, geo_fn=geo_fn):
            continue
        urls = _extract_hn_urls(raw_html)
        job_url = next((u for u in urls if _JOB_LINK_HINT_RE.search(u)), None)
        hn_link = f"https://news.ycombinator.com/item?id={child.get('id')}"
        link = job_url or hn_link
        posted = _parse_pubdate(child.get("created_at") or story.get("created_at"), when_fn)
        out.append(job_fn("hackernews", child.get("id") or f"{company}-{role}", company, role, location or "Remote",
                          link, raw_html, posted, apply_link=urls[0] if urls else link, kind="search"))
    return out


# ------------------------------------------------ additional ATS providers

def fetch_smartrecruiters(
    slug: str,
    *,
    name: str,
    site: str | None,
    job_fn: Callable,
    get_json_fn: Callable,
    when_fn: Callable,
    title_ok_re=None,
    title_block_re=None,
    max_pages: int = 3,
    max_details: int = 25,
    **_kw,
) -> list[dict]:
    """Fetch SmartRecruiters board postings + enrich matching candidate descriptions."""
    board = f"smartrecruiters:{slug}"
    candidates: list[dict[str, Any]] = []
    page_size = 100
    for page in range(max_pages):
        d = get_json_fn(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings?limit={page_size}&offset={page * page_size}")
        rows = d.get("content") or []
        for row in rows:
            title = (row.get("name") or "").strip()
            if title_ok_re and not title_ok_re.search(title):
                continue
            if title_block_re and title_block_re.search(title):
                continue
            candidates.append(row)
        if len(rows) < page_size:
            break

    out: list[dict] = []
    for row in candidates[:max_details]:
        jid = str(row.get("id") or row.get("uuid") or "")
        if not jid:
            continue
        loc_obj = row.get("location") or {}
        loc = loc_obj.get("fullLocation") or ", ".join(p for p in (loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")) if p)
        if loc_obj.get("remote") and "remote" not in (loc or "").lower():
            loc = f"{loc}, Remote".strip(", ") if loc else "Remote"
        detail = {}
        try:
            detail_url = row.get("ref") or f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings/{jid}"
            detail = get_json_fn(detail_url)
        except Exception:
            detail = {}
        sections = ((detail.get("jobAd") or {}).get("sections") or {})
        text = "\n".join(
            str((sections.get(k) or {}).get("text") or "")
            for k in ("jobDescription", "qualifications", "additionalInformation", "companyDescription")
        )
        link = detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{slug}/{jid}"
        apply_link = detail.get("applyUrl") or link
        out.append(job_fn(
            board, jid, (row.get("company") or {}).get("name") or name, row.get("name"),
            loc, link, text, _parse_pubdate(row.get("releasedDate"), when_fn), apply_link=apply_link, website=site,
        ))
    return out


def fetch_workable(
    slug: str,
    *,
    name: str,
    site: str | None,
    job_fn: Callable,
    get_json_fn: Callable,
    when_fn: Callable,
    **_kw,
) -> list[dict]:
    """Fetch Workable public account widget JSON (single request includes descriptions)."""
    board = f"workable:{slug}"
    d = get_json_fn(f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(slug)}?details=true")
    company = (d.get("name") or name).strip()
    out: list[dict] = []
    for j in d.get("jobs") or []:
        locs = [
            ", ".join(p for p in (item.get("city"), item.get("region"), item.get("country")) if p)
            for item in (j.get("locations") or []) if isinstance(item, dict)
        ]
        loc = " | ".join(l for l in locs if l) or ", ".join(p for p in (j.get("city"), j.get("state"), j.get("country")) if p)
        if j.get("telecommuting") and "remote" not in loc.lower():
            loc = f"{loc}, Remote".strip(", ") if loc else "Remote"
        link = j.get("url") or j.get("shortlink") or ""
        apply_link = j.get("application_url") or link
        jid = j.get("shortcode") or j.get("code") or link.rstrip("/").rsplit("/", 1)[-1]
        out.append(job_fn(
            board, jid, company, j.get("title"), loc, link, j.get("description") or "",
            _parse_pubdate(j.get("published_on") or j.get("created_at"), when_fn),
            apply_link=apply_link, website=site,
        ))
    return out


def fetch_recruitee(
    slug: str,
    *,
    name: str,
    site: str | None,
    job_fn: Callable,
    get_json_fn: Callable,
    when_fn: Callable,
    **_kw,
) -> list[dict]:
    """Fetch Recruitee public offers JSON (single request includes descriptions)."""
    board = f"recruitee:{slug}"
    host = slug if "." in slug else f"{slug}.recruitee.com"
    d = get_json_fn(f"https://{host}/api/offers/")
    out: list[dict] = []
    for o in d.get("offers") or []:
        loc = (o.get("location") or ", ".join(p for p in (o.get("city"), o.get("country")) if p)).strip()
        if o.get("remote") and "remote" not in loc.lower():
            loc = f"{loc}, Remote".strip(", ") if loc else "Remote"
        text = "\n".join(p for p in (o.get("description") or "", o.get("requirements") or "") if p)
        link = o.get("careers_url") or ""
        apply_link = o.get("careers_apply_url") or link
        out.append(job_fn(
            board, o.get("id") or o.get("slug"), o.get("company_name") or name, o.get("title"),
            loc, link, text, _parse_pubdate(o.get("published_at") or o.get("created_at"), when_fn),
            apply_link=apply_link, website=site,
        ))
    return out


def fetch_workday(
    board_spec: str,
    *,
    name: str,
    site: str | None,
    job_fn: Callable,
    fetch_fn: Callable,
    when_fn: Callable,
    title_ok_re=None,
    title_block_re=None,
    max_pages: int = 3,
    max_details: int = 25,
    **_kw,
) -> list[dict]:
    """Fetch Workday CXS jobs (`workday:<host>|<tenant>|<site>`)."""
    parts = [p.strip() for p in board_spec.split("|")]
    if len(parts) != 3 or not all(parts):
        raise RuntimeError(f"workday board spec must be host|tenant|site, got {board_spec!r}")
    host, tenant, site_name = parts
    if not host.lower().endswith("myworkdayjobs.com"):
        raise RuntimeError(f"workday host must end with myworkdayjobs.com, got {host!r}")
    base = f"https://{host}/wday/cxs/{urllib.parse.quote(tenant)}/{urllib.parse.quote(site_name)}"
    board = f"workday:{board_spec}"
    candidates: list[dict[str, Any]] = []
    for page in range(max_pages):
        raw = fetch_fn(f"{base}/jobs", method="POST", body={"limit": 20, "offset": page * 20, "searchText": ""})
        d = json.loads(raw)
        rows = d.get("jobPostings") or []
        for row in rows:
            title = (row.get("title") or "").strip()
            if title_ok_re and not title_ok_re.search(title):
                continue
            if title_block_re and title_block_re.search(title):
                continue
            candidates.append(row)
        if len(rows) < 20:
            break

    out: list[dict] = []
    for row in candidates[:max_details]:
        ext_path = row.get("externalPath") or ""
        if not ext_path:
            continue
        detail = {}
        try:
            detail = json.loads(fetch_fn(f"{base}{ext_path}"))
        except Exception:
            detail = {}
        info = detail.get("jobPostingInfo") or {}
        link = info.get("externalUrl") or f"https://{host}/en-US/{site_name}{ext_path}"
        jid = info.get("jobReqId") or info.get("id") or ext_path.rsplit("/", 1)[-1]
        out.append(job_fn(
            board, jid, name, info.get("title") or row.get("title"),
            info.get("location") or row.get("locationsText") or "",
            link, info.get("jobDescription") or "",
            _parse_pubdate(info.get("startDate") or row.get("postedOn"), when_fn),
            website=site,
        ))
    return out


EXTRA_ATS_FETCHERS: dict[str, Callable] = {
    "smartrecruiters": fetch_smartrecruiters,
    "workable": fetch_workable,
    "recruitee": fetch_recruitee,
    "workday": fetch_workday,
}

CAREER_OPS_BOARDS: dict[str, Callable] = {
    "weworkremotely": fetch_weworkremotely,
    "workingnomads": fetch_workingnomads,
    "arbeitnow": fetch_arbeitnow,
    "hackernews": fetch_hackernews,
}
