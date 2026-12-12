"""S4 sweep: job sources -> rules -> semantic fit -> Groq screen -> reply chance -> Notion shortlist.

Run (from applybot/):  .venv/bin/python scripts/sweep.py [--dry] [--extra-board lever:bad-slug]
--dry writes nothing to Notion and skips Groq. A failed source or item goes to Needs attention
and the run continues. Never prints keys or request URLs.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import yaml  # noqa: E402
from career_ops_sources import (  # noqa: E402
    CAREER_OPS_BOARDS,
    EXTRA_ATS_FETCHERS,
    canonical_url_key,
    job_canonical_urls,
    strip_tracking_params,
)
from job_filters import DEFAULT_FILTERS, geo_precheck, job_matches_filter, load_filters, normalize_filters  # noqa: E402
from ui_store import (  # noqa: E402
    append_attention_items,
    dedup_state_from_cards,
    job_to_ui_card,
    load_list as load_ui_list,
    merge_cards,
    save_list as save_ui_list,
)
try:
    from profile_bank import ProfileBank  # noqa: E402
except Exception:
    ProfileBank = None  # type: ignore
from smoke import load_dotenv  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = Path("/tmp/applybot_data") if os.environ.get("VERCEL") else (ROOT / "data")
IDS = DATA / "notion_ids.json"
SEEN = DATA / "seen.json"
_CTX = threading.local()


def set_context(
    env: dict[str, str] | None = None,
    ids_path: Path | None = None,
    seen_path: Path | None = None,
    filters: dict | None = None,
    index_dir: Path | None = None,
) -> None:
    """Bind per-request account API keys, paths, and saved filters to the current thread."""
    _CTX.env = dict(env) if env is not None else None
    _CTX.ids_path = ids_path
    _CTX.seen_path = seen_path
    _CTX.filters = normalize_filters(filters) if filters is not None else None
    _CTX.index_dir = index_dir


def get_env(name: str, default: str = "") -> str:
    """Read an API key from thread-local account context first, then process env."""
    ctx_env = getattr(_CTX, "env", None)
    if ctx_env is not None:
        return (ctx_env.get(name) or "").strip() or default
    return os.environ.get(name, default)


def active_ids_path() -> Path:
    ctx_p = getattr(_CTX, "ids_path", None)
    if ctx_p is not None:
        return ctx_p
    env_p = os.environ.get("APPLYBOT_IDS_PATH", "").strip()
    return Path(env_p) if env_p else IDS


def active_seen_path() -> Path:
    ctx_p = getattr(_CTX, "seen_path", None)
    if ctx_p is not None:
        return ctx_p
    env_p = os.environ.get("APPLYBOT_SEEN_PATH", "").strip()
    return Path(env_p) if env_p else SEEN


def active_index_dir() -> Path | None:
    ctx_p = getattr(_CTX, "index_dir", None)
    if ctx_p is not None:
        return ctx_p
    env_p = os.environ.get("APPLYBOT_PROFILE_INDEX", "").strip()
    return Path(env_p) if env_p else None


def active_filters(cfg: dict | None = None) -> dict:
    """Return thread-bound filters, cached APPLYBOT_FILTERS_PATH, or defaults merged with sources.yaml."""
    ctx_f = getattr(_CTX, "filters", None)
    if ctx_f is not None:
        return ctx_f
    env_fp = os.environ.get("APPLYBOT_FILTERS_PATH", "").strip()
    if env_fp:
        p = Path(env_fp)
        mtime = p.stat().st_mtime if p.is_file() else -1
        cached = getattr(_CTX, "cached_filters_pair", None)
        if cached and cached[0] == (env_fp, mtime):
            return cached[1]
        loaded = load_filters(p)
        _CTX.cached_filters_pair = ((env_fp, mtime), loaded)
        return loaded
    base = dict(DEFAULT_FILTERS)
    if isinstance(cfg, dict):
        ages = cfg.get("max_age_days") or {}
        if "ats" in ages:
            base["max_age_ats_days"] = int(ages["ats"])
        if "search" in ages:
            base["max_age_search_days"] = int(ages["search"])
        if "max_per_company" in cfg:
            base["max_per_company"] = int(cfg["max_per_company"])
        if "shortlist_size" in cfg:
            base["shortlist_size"] = int(cfg["shortlist_size"])
    return normalize_filters(base)
IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime.now(timezone.utc)
TODAY = datetime.now(IST).date().isoformat()
UA = "Mozilla/5.0 (applybot-sweep)"
GROQ_MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")

TITLE_OK = re.compile(r"\b(product|apm|growth|founder'?s'? office|chief of staff office|program manager|business analyst)\b", re.I)
TITLE_BLOCK = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|director|head|vp|vice president|group|avp|chief|architect|dir|intern|internship|freshers?|campus|engineer|engineering|developer|"
    r"designer|design|marketing|marketer|sales|account|counsel|recruiter|content|finance|iii|iv)\b", re.I)
INDIA = re.compile(r"india|bangalore|bengaluru|hyderabad|mumbai|gurgaon|gurugram|delhi|noida|pune|chennai|kolkata|ahmedabad", re.I)
OPEN_REMOTE = re.compile(r"worldwide|anywhere|india|\basia\b|apac|global", re.I)
YEARS = re.compile(r"(\d{1,2})\s*(?:\+|-|–|to)?\s*(?:\d{1,2})?\s*\+?\s*(?:years|yrs)(?:['’]s?)?(?:\s+of)?[^.\n]{0,60}?experience", re.I)


# ---------------------------------------------------------------- http

def fetch(url: str, method="GET", headers=None, body=None, tries=3, timeout=45):
    """Bytes of the response. Retries with backoff; raises RuntimeError with a short, key-free reason."""
    last = ""
    for i in range(tries):
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method)
        req.add_header("User-Agent", UA)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        wait = 2 ** (i + 1)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                p = json.loads(e.read())
                m = p.get("message") or p.get("error") or ""
                detail = str(m.get("message", "") if isinstance(m, dict) else m)[:150]
            except Exception:
                pass
            last = f"HTTP {e.code} {detail}".strip()
            if e.code == 429:
                wait = min(float(e.headers.get("retry-after") or 20) + 1, 90)
            elif e.code < 500:
                break
        except Exception as e:
            last = type(e).__name__
        if i < tries - 1:
            time.sleep(wait)
    raise RuntimeError(last)


def get_json(url, **kw):
    return json.loads(fetch(url, **kw))


def plain(s: str) -> str:
    s = html.unescape(html.unescape(s or ""))
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.I)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


def when(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


def job(source, jid, company, title, location, link, text, posted, apply_link=None, kind="ats", website=None):
    clean_link = strip_tracking_params(link or "") if link else ""
    clean_apply = strip_tracking_params(apply_link or "") if apply_link else clean_link
    return {"key": f"{source}:{jid}", "source": source.split(":")[0], "company": (company or "").strip(),
            "title": (title or "").strip(), "location": (location or "").strip(), "link": clean_link,
            "apply": clean_apply or clean_link, "text": plain(text), "posted": posted, "kind": kind,
            "website": (website or "").strip() or None}


# ---------------------------------------------------------------- sources

NAMES = {"razorpaysoftwareprivatelimited": "Razorpay", "100ms": "100ms", "hevodata": "Hevo Data",
         "levelai": "Level AI", "observeai": "Observe.AI", "highradius": "HighRadius", "truefoundry": "TrueFoundry",
         "inmobi": "InMobi", "pocketfm": "Pocket FM", "fampay": "FamPay", "signoz": "SigNoz", "cred": "CRED",
         "sarvam": "Sarvam AI", "freshworks": "Freshworks", "huggingface": "Hugging Face", "vercel": "Vercel",
         "intercom": "Intercom", "twilio": "Twilio", "n8n": "n8n", "supabase": "Supabase", "zapier": "Zapier"}

KNOWN_WEBSITES = {
    "razorpay": "https://razorpay.com/",
    "razorpaysoftwareprivatelimited": "https://razorpay.com/",
    "groww": "https://groww.in/",
    "inmobi": "https://www.inmobi.com/",
    "glance": "https://glance.com/",
    "observe.ai": "https://www.observe.ai/",
    "observeai": "https://www.observe.ai/",
    "truefoundry": "https://www.truefoundry.com/",
    "highradius": "https://www.highradius.com/",
    "meesho": "https://www.meesho.com/",
    "cred": "https://cred.club/",
    "zeta": "https://www.zeta.tech/",
    "hevo data": "https://hevodata.com/",
    "hevodata": "https://hevodata.com/",
    "100ms": "https://www.100ms.live/",
    "mindtickle": "https://www.mindtickle.com/",
    "fampay": "https://www.famapp.in/",
    "level ai": "https://thelevel.ai/",
    "levelai": "https://thelevel.ai/",
    "pocket fm": "https://pocketfm.com/",
    "pocketfm": "https://pocketfm.com/",
    "sarvam ai": "https://www.sarvam.ai/",
    "sarvam": "https://www.sarvam.ai/",
    "bolna": "https://www.bolna.ai/",
    "composio": "https://composio.dev/",
    "signoz": "https://signoz.io/",
    "atlan": "https://atlan.com/",
    "triomics": "https://triomics.com/",
    "wippi": "https://www.wippi.ai/",
    "leucine": "https://www.leucinetech.com/",
    "freshworks": "https://www.freshworks.com/",
    "hugging face": "https://huggingface.co/",
    "huggingface": "https://huggingface.co/",
    "vercel": "https://vercel.com/",
    "intercom": "https://www.intercom.com/",
    "twilio": "https://www.twilio.com/",
    "n8n": "https://n8n.io/",
    "supabase": "https://supabase.com/",
    "zapier": "https://zapier.com/",
}

_JOB_BOARD_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "remotive.com", "remoteok.com",
    "himalayas.app", "jobicy.com", "linkedin.com", "workday", "myworkdayjobs",
    "news.google.com", "google.com", "indeed.com", "naukri.com", "wellfound.com",
    "smartrecruiters.com", "workable.com", "recruitee.com", "weworkremotely.com",
    "workingnomads.com", "arbeitnow.com", "news.ycombinator.com", "ycombinator.com",
    "dover.com", "rippling.com", "gem.com",
)


def resolve_company_website(
    company: str,
    website: str | None = None,
    link: str | None = None,
    apply_link: str | None = None,
    lookup_web: bool = True,
) -> str:
    """Resolve a company's official website from explicit URL, known ATS map, job URL domain, or DuckDuckGo."""
    if website and website.strip():
        w = website.strip()
        return w if w.startswith("http") else f"https://{w}"

    key = (company or "").strip().lower()
    if key in KNOWN_WEBSITES:
        return KNOWN_WEBSITES[key]

    for candidate in (apply_link, link):
        if not candidate:
            continue
        parsed = urllib.parse.urlparse(candidate)
        host = parsed.netloc.lower()
        if host and not any(bh in host for bh in _JOB_BOARD_HOSTS):
            return f"{parsed.scheme or 'https'}://{parsed.netloc}/"

    if not lookup_web or not key:
        return ""

    try:
        url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": f'"{company}" official website'})
        page = fetch(url, tries=1).decode("utf-8", errors="replace")
        for href in re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"', page):
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = qs.get("uddg", [href])[0]
            if not href.startswith("http"):
                continue
            parsed = urllib.parse.urlparse(href)
            host = parsed.netloc.lower()
            if any(x in host for x in ("linkedin.com", "wikipedia.org", "crunchbase.com", "glassdoor", "ambitionbox", "tracxn")):
                continue
            return f"{parsed.scheme}://{parsed.netloc}/"
    except Exception:
        pass
    return ""


def ats(board: str):
    kind, slug = board.split(":", 1)
    name = NAMES.get(slug, slug.title())
    site = KNOWN_WEBSITES.get(slug) or KNOWN_WEBSITES.get(name.lower())
    if kind == "greenhouse":
        d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        return [job(board, j["id"], name, j["title"], (j.get("location") or {}).get("name"), j["absolute_url"],
                    j.get("content"), when(j.get("first_published") or j.get("updated_at")), website=site) for j in d["jobs"]]
    if kind == "lever":
        d = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        out = []
        for j in d:
            text = "\n".join([j.get("descriptionPlain") or ""]
                             + [f"{x.get('text', '')}\n{plain(x.get('content', ''))}" for x in j.get("lists", [])])
            out.append(job(board, j["id"], name, j["text"], (j.get("categories") or {}).get("location"),
                           j["hostedUrl"], text, when(j.get("createdAt")), j.get("applyUrl"), website=site))
        return out
    if kind == "ashby":
        d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        return [job(board, j["id"], name, j["title"], j.get("location"), j["jobUrl"],
                    j.get("descriptionPlain") or j.get("descriptionHtml"), when(j.get("publishedAt")),
                    j.get("applyUrl"), website=site) for j in d["jobs"]]
    if kind in EXTRA_ATS_FETCHERS:
        return EXTRA_ATS_FETCHERS[kind](
            slug, name=name, site=site, job_fn=job, fetch_fn=fetch, get_json_fn=get_json,
            when_fn=when, title_ok_re=TITLE_OK, title_block_re=TITLE_BLOCK,
        )
    raise RuntimeError(f"unknown board type {kind}")


def _remote_geo_ok(loc: str | None, *, remote_flag: bool = False, text: str = "") -> bool:
    return geo_precheck(loc, active_filters(), remote_flag=remote_flag, text=text)


def _active_title_re():
    f = active_filters()
    terms = [re.escape(t.strip()) for t in (f.get("title_include") or []) if t and t.strip()]
    return re.compile("(?:" + "|".join(terms) + ")", re.I) if terms else TITLE_OK


def weworkremotely():
    return CAREER_OPS_BOARDS["weworkremotely"](job_fn=job, fetch_fn=fetch, when_fn=when, geo_fn=_remote_geo_ok)


def workingnomads():
    return CAREER_OPS_BOARDS["workingnomads"](job_fn=job, get_json_fn=get_json, when_fn=when, geo_fn=_remote_geo_ok)


def arbeitnow():
    return CAREER_OPS_BOARDS["arbeitnow"](job_fn=job, get_json_fn=get_json, when_fn=when, geo_fn=_remote_geo_ok)


def hackernews():
    return CAREER_OPS_BOARDS["hackernews"](job_fn=job, get_json_fn=get_json, when_fn=when, title_ok_re=_active_title_re(), geo_fn=_remote_geo_ok)


def remotive():
    d = get_json("https://remotive.com/api/remote-jobs?category=product")
    return [job("remotive", j["id"], j["company_name"], j["title"], j.get("candidate_required_location"), j["url"],
                j.get("description"), when(j.get("publication_date")), kind="search",
                website=j.get("company_url"))
            for j in d["jobs"] if _remote_geo_ok(j.get("candidate_required_location") or "", remote_flag=True)]


def remoteok():
    d = get_json("https://remoteok.com/api")
    return [job("remoteok", j["id"], j.get("company"), j.get("position"), j.get("location"), j.get("url"),
                j.get("description"), when(j.get("date")), j.get("apply_url"), kind="search",
                website=j.get("company_url"))
            for j in d if j.get("position") and _remote_geo_ok(j.get("location") or "", remote_flag=True)]


def himalayas():
    pages = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        pages = list(ex.map(lambda p: get_json(f"https://himalayas.app/jobs/api?limit=20&offset={p * 20}"), range(6)))
    out = []
    for d in pages:
        for j in d.get("jobs", []):
            places = [p if isinstance(p, str) else p.get("name", "") for p in j.get("locationRestrictions") or []]
            if places and not any(_remote_geo_ok(p, remote_flag=True) for p in places):
                continue
            out.append(job("himalayas", j.get("guid"), j.get("companyName"), j.get("title"),
                           ", ".join(places) or "Remote, worldwide", j.get("guid") or j.get("applicationLink"),
                           j.get("description"), when(j.get("pubDate")), j.get("applicationLink"), kind="search",
                           website=j.get("companyUrl") or j.get("companyWebsite")))
    return out


def jobicy():
    d = get_json("https://jobicy.com/api/v2/remote-jobs?count=50&tag=product")
    return [job("jobicy", j["id"], j.get("companyName"), j.get("jobTitle"), j.get("jobGeo"), j.get("url"),
                j.get("jobDescription"), when(j.get("pubDate")), kind="search")
            for j in d.get("jobs", []) if _remote_geo_ok(j.get("jobGeo") or "", remote_flag=True)]


def serpapi(cfg: dict, fail):
    """Google Jobs India. Raw results are cached per day, so a re-run spends no searches."""
    cache = DATA / "serp_cache" / f"{TODAY}.json"
    raw = json.loads(cache.read_text()) if cache.exists() else {}
    for q, loc in cfg["queries"][: cfg["max_searches_per_day"]]:
        k = f"{q}|{loc}"
        if k in raw:
            continue
        key = get_env("SERPAPI_API_KEY")
        if not key:
            raise RuntimeError("SERPAPI_API_KEY is empty")
        params = {"engine": "google_jobs", "q": q, "location": loc, "gl": "in", "hl": "en", "api_key": key}
        try:
            raw[k] = get_json("https://serpapi.com/search.json?" + urllib.parse.urlencode(params),
                              tries=2).get("jobs_results", [])
        except RuntimeError as e:
            fail(f"serpapi: {q} / {loc}", "serpapi", str(e))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(raw))
    out = []
    for results in raw.values():
        for j in results:
            ext = [(j.get("detected_extensions") or {}).get("posted_at", "")] + (j.get("extensions") or [])
            m = next(filter(None, (re.match(r"(\d+)\+?\s+(hour|day|week|month)s? ago", str(x)) for x in ext)), None)
            posted = None
            if m:
                days = int(m[1]) * {"hour": 0, "day": 1, "week": 7, "month": 30}[m[2]]
                posted = NOW - timedelta(days=days)
            opts = [o for o in j.get("apply_options") or [] if o.get("link")]
            link = opts[0]["link"] if opts else j.get("share_link")
            if not link:
                continue
            ident = f"{j.get('company_name')}|{j.get('title')}|{j.get('location')}".lower()
            out.append(job("serpapi", re.sub(r"[^a-z0-9]+", "-", ident)[:150], j.get("company_name"), j.get("title"),
                           j.get("location"), link, j.get("description"), posted, kind="search"))
    return out


# ---------------------------------------------------------------- rules

def norm(company: str, title: str) -> str:
    c = re.sub(r"\b(pvt|private|limited|ltd|inc|llc|llp|corp|corporation|gmbh|technologies|software|solutions)\b", "", company.lower())
    return re.sub(r"[^a-z0-9]", "", c) + "|" + re.sub(r"[^a-z0-9]", "", title.lower())


def _dedup_source_names(items: list[str]) -> list[str]:
    """Preserve source order while removing duplicate entries case-insensitively."""
    out, seen_names = [], set()
    for raw in items:
        s = (raw or "").strip()
        if not s:
            continue
        k = s.lower()
        if k not in seen_names:
            seen_names.add(k)
            out.append(s)
    return out


def _dedup_fetched_jobs(jobs: list[dict], cfg: dict) -> tuple[list[dict], dict[str, int]]:
    """Filter fetched jobs and drop duplicates by key, normalized (company, title), and canonical URL."""
    dropped: dict[str, int] = {}
    kept: list[dict] = []
    taken_keys: set[str] = set()
    taken_names: set[str] = set()
    taken_urls: set[str] = set()
    for j in jobs:
        why = passes(j, cfg)
        if why is None:
            k = (j.get("key") or "").strip()
            n = norm(j.get("company") or "", j.get("title") or "")
            urls = job_canonical_urls(j)
            if (k and k in taken_keys) or n in taken_names or (urls & taken_urls):
                why = "same job twice"
            else:
                if k:
                    taken_keys.add(k)
                taken_names.add(n)
                taken_urls.update(urls)
                kept.append(j)
                continue
        dropped[why] = dropped.get(why, 0) + 1
    return kept, dropped


def _notion_url_of(row: dict, prop: str) -> str:
    p = (row.get("properties") or {}).get(prop, {})
    return (p.get("url") or "").strip() if p.get("type") == "url" else ""


def _existing_dedup_state(existing: list[dict]) -> tuple[set[str], set[str], set[str], dict[str, int]]:
    """Extract Notion dedup keys, normalized names, canonical URLs, and per-company counts."""
    have_keys = {text_of(r, "Dedup key") for r in existing if text_of(r, "Dedup key")}
    have_names: set[str] = set()
    have_urls: set[str] = set()
    per_company: dict[str, int] = {}
    for r in existing:
        company, _, title = text_of(r, "Name").partition(" · ")
        if not title:
            company = text_of(r, "Company") or company
            title = text_of(r, "Role") or title
        have_names.add(norm(company, title))
        if company:
            per_company[company.lower()] = per_company.get(company.lower(), 0) + 1
        for prop in ("Link", "Apply"):
            cu = canonical_url_key(_notion_url_of(r, prop))
            if cu:
                have_urls.add(cu)
    return have_keys, have_names, have_urls, per_company


def _filter_fresh_jobs(kept: list[dict], existing: list[dict], seen: dict[str, str]) -> tuple[list[dict], dict[str, int]]:
    """Return unseen non-duplicate jobs along with existing per-company shortlist counts."""
    have_keys, have_names, have_urls, per_company = _existing_dedup_state(existing)
    fresh: list[dict] = []
    for j in kept:
        k = (j.get("key") or "").strip()
        n = norm(j.get("company") or "", j.get("title") or "")
        urls = job_canonical_urls(j)
        if (
            (k and k in have_keys)
            or n in have_names
            or bool(urls & have_urls)
            or (k and k in seen)
            or any(f"url:{u}" in seen for u in urls)
        ):
            continue
        fresh.append(j)
    return fresh, per_company


def passes(j: dict, cfg: dict) -> str | None:
    """None when the job passes saved/account rules, otherwise the rule that dropped it."""
    return job_matches_filter(j, active_filters(cfg), now=NOW)


# ---------------------------------------------------------------- research + screen

def headlines(company: str) -> list[str]:
    """Dated public headlines (Google News RSS) from the last 180 days that name the company."""
    q = urllib.parse.urlencode({"q": f'"{company}" (funding OR launches OR raises) when:180d',
                                "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    root = ET.fromstring(fetch("https://news.google.com/rss/search?" + q, tries=2))
    found = []
    for item in root.iter("item"):
        t = item.findtext("title") or ""
        if company.split()[0].lower() not in t.lower():
            continue
        d = parsedate_to_datetime(item.findtext("pubDate"))
        if (NOW - d).days <= 180:
            found.append((d, f"{d.date().isoformat()}: {t}", item.findtext("link") or ""))
    return [(t, link) for _, t, link in sorted(found, reverse=True)[:4]]


SCREEN = """You screen one job for one candidate. Candidate: about 3 years as APM / product-led growth (WhatsApp AI bots,
lead funnels, PRDs, SQL, analytics), based in Hyderabad, targets APM, product associate, AI PM, product analyst, 0-3 years.
Use only the job text, the headlines and the candidate cards given. Never invent facts about the company.
Return JSON only:
{"suitable": bool,  // false ONLY if the minimum asked is 4+ years, or it is not a product/growth/analyst/founder's-office
                    // role, or it excludes India-based people. "3+ years" and "3-6 years" ARE suitable. When unsure, true.
 "must_have": 0-12,  // how many of the job's must-have skills the cards show, scaled to 12
 "problem": "one sentence: a likely product gap worth pitching, phrased as a hypothesis",
 "problem_strength": 0-12,  // 8+ only if a dated headline or a specific line of the job text supports it
 "edge": 0-15,  // overlap between that problem and the candidate's past projects
 "reachable": 0-15,  // 12+ small startup (<200) with identifiable founders; 7 mid-size; 3 large company or recruiter/agency listing
 "recent_funding_or_launch": bool,  // true only if a headline given shows it for THIS company
 "reasons": ["3 short reasons, max 18 words each, why a reply is more or less likely; include the biggest risk"]}"""


def screen(j: dict, cards: list[str], news: list[str]) -> dict:
    user = (f"JOB: {j['title']} at {j['company']} ({j['location']})\n{j['text'][:4500]}\n\n"
            f"HEADLINES: {json.dumps(news) if news else 'none found'}\n\nCANDIDATE CARDS:\n" + "\n".join(cards))
    body = {"messages": [{"role": "system", "content": SCREEN}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}, "temperature": 0.2, "max_completion_tokens": 2000,
            "reasoning_effort": "low"}
    err = "no model"
    for model in GROQ_MODELS:
        try:
            r = get_json("https://api.groq.com/openai/v1/chat/completions", method="POST",
                         headers={"Authorization": f"Bearer {get_env('GROQ_API_KEY')}"},
                         body={**body, "model": model}, tries=4)
            out = json.loads(r["choices"][0]["message"]["content"])
            if not isinstance(out.get("reasons"), list) or len(out["reasons"]) < 3:
                raise ValueError("fewer than 3 reasons")
            return out
        except (RuntimeError, ValueError, KeyError) as e:
            err = f"{model}: {e}"
    raise RuntimeError(err)


def reply_chance(j: dict, s: dict) -> dict:
    def n(v, mx):
        try:
            return max(0, min(mx, int(v)))
        except (TypeError, ValueError):
            return 0
    age = (NOW - j["posted"]).days if j["posted"] else None
    timing = 3 if age is None else 7 if age <= 7 else 4 if age <= 21 else 1
    if s.get("recent_funding_or_launch") and j["news"]:
        timing += 3
    parts = {"fit": round(j["fit"] * 0.18) + n(s.get("must_have"), 12),
             "problem": n(s.get("problem_strength"), 12),  # capped at 12 of 20 until researched in the packet
             "edge": n(s.get("edge"), 15), "reachable": n(s.get("reachable"), 15), "timing": timing}
    total = sum(parts.values())  # packet quality (10) is added when the packet is built
    return {"parts": parts, "total": total, "band": "High" if total >= 70 else "Medium" if total >= 50 else "Low"}


# ---------------------------------------------------------------- notion

def notion(method, path, body=None):
    token = get_env("NOTION_TOKEN").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise RuntimeError("NOTION_TOKEN is not configured for this account")
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}
    time.sleep(0.34)
    try:
        return get_json(f"https://api.notion.com/v1/{path}", method=method, headers=headers, body=body)
    except RuntimeError as exc:
        msg = str(exc)
        if "HTTP 401" in msg:
            raise RuntimeError(
                "Notion HTTP 401: API token is invalid. Open 'API Keys', paste your internal integration token "
                "(starts with ntn_ or secret_, without 'Bearer '), and share your ApplyBot page with it."
            ) from exc
        raise


def rt(s):
    return {"rich_text": [{"text": {"content": str(s)[:1900]}}]}


def sel(*names):
    return {"select": {"options": [{"name": n} for n in names]}}


SCHEMAS = {
    "shortlist": ("ApplyBot Shortlist", {
        "Name": {"title": {}}, "Build": {"checkbox": {}}, "Reply chance": {"number": {}},
        "Band": sel("High", "Medium", "Low"), "Company": {"rich_text": {}}, "Role": {"rich_text": {}},
        "Website": {"url": {}}, "Location": {"rich_text": {}},
        "Reasons": {"rich_text": {}}, "Link": {"url": {}}, "Apply": {"url": {}}, "Fit %": {"number": {}},
        "Posted": {"date": {}}, "Added": {"date": {}}, "Source": {"rich_text": {}}, "Dedup key": {"rich_text": {}}}),
    "attention": ("ApplyBot Needs attention", {
        "Name": {"title": {}}, "Source": {"rich_text": {}}, "Error": {"rich_text": {}}, "When": {"date": {}},
        "Done": {"checkbox": {}}}),
    "runs": ("ApplyBot Runs", {
        "Name": {"title": {}}, "Ref": {"rich_text": {}}, "Count": {"number": {}}, "When": {"date": {}}}),
}


def ensure_dbs() -> dict:
    ids_path = active_ids_path()
    ids = json.loads(ids_path.read_text()) if ids_path.exists() else {}
    page_id = None

    def _find_applybot_page():
        res = notion("POST", "search", {"query": "ApplyBot", "filter": {"value": "page", "property": "object"}})
        for p in res.get("results", []):
            for prop in p.get("properties", {}).values():
                if prop.get("type") == "title":
                    t = "".join(x.get("plain_text", "") for x in prop.get("title", []))
                    if t.strip().lower() == "applybot":
                        return p["id"]
        raise RuntimeError("Share an 'ApplyBot' page with your Notion integration first")

    if "tracker" not in ids:
        dbs = notion("POST", "search", {"query": "ApplyBot", "filter": {"value": "database", "property": "object"}})
        for d in dbs.get("results", []):
            t = "".join(x.get("plain_text", "") for x in d.get("title", []))
            if t.strip().lower() == "applybot tracker":
                ids["tracker"] = d["id"]
                break
        if "tracker" not in ids:
            page_id = _find_applybot_page()
            status = [{"name": n} for n in ("To send", "Sent", "Replied", "Bounced")]
            db = notion("POST", "databases", {
                "parent": {"type": "page_id", "page_id": page_id},
                "title": [{"type": "text", "text": {"content": "ApplyBot Tracker"}}],
                "properties": {"Name": {"title": {}}, "Email": {"email": {}}, "Company": {"rich_text": {}},
                               "Status": {"select": {"options": status}}, "Sent at": {"date": {}}, "Reply at": {"date": {}}},
            })
            ids["tracker"] = db["id"]
        ids_path.parent.mkdir(parents=True, exist_ok=True)
        ids_path.write_text(json.dumps(ids, indent=2))

    for k, (name, props) in SCHEMAS.items():
        if k in ids:
            continue
        if page_id is None:
            page_id = notion("GET", f"databases/{ids['tracker']}")["parent"]["page_id"]
        ids[k] = notion("POST", "databases", {"parent": {"type": "page_id", "page_id": page_id},
                                              "title": [{"type": "text", "text": {"content": name}}],
                                              "properties": props})["id"]
        ids_path.parent.mkdir(parents=True, exist_ok=True)
        ids_path.write_text(json.dumps(ids, indent=2))
    return ids


def rows(db):
    out, cursor = [], None
    while True:
        d = notion("POST", f"databases/{db}/query", {"page_size": 100, **({"start_cursor": cursor} if cursor else {})})
        out += d["results"]
        if not d.get("has_more"):
            return out
        cursor = d["next_cursor"]


def text_of(row, prop):
    p = row["properties"].get(prop, {})
    return "".join(t.get("plain_text", "") for t in p.get(p.get("type"), []) or [])


def add_card(db, j):
    s, rc = j["screen"], j["rc"]
    reasons = [str(r) for r in s["reasons"][:3]]
    parts = rc["parts"]
    site = resolve_company_website(j["company"], j.get("website"), j.get("link"), j.get("apply"))
    split = (f"Fit {parts['fit']}/30 · Problem {parts['problem']}/20 · Edge {parts['edge']}/15 · "
             f"Reachable {parts['reachable']}/15 · Timing {parts['timing']}/10 · Packet: not built yet")
    props = {"Name": {"title": [{"text": {"content": f"{j['company']} · {j['title']}"[:200]}}]},
             "Reply chance": {"number": rc["total"]}, "Band": {"select": {"name": rc["band"]}},
             "Company": rt(j["company"]), "Role": rt(j["title"]), "Location": rt(j["location"]),
             "Reasons": rt("\n".join(f"{i}. {r}" for i, r in enumerate(reasons, 1))),
             "Link": {"url": j["link"]}, "Apply": {"url": j["apply"]}, "Fit %": {"number": j["fit"]},
             "Added": {"date": {"start": TODAY}}, "Source": rt(j["source"]), "Dedup key": rt(j["key"])}
    if site:
        props["Website"] = {"url": site}
    if j["posted"]:
        props["Posted"] = {"date": {"start": j["posted"].date().isoformat()}}

    def para(t, link=None, kind="paragraph"):
        return {"object": "block", "type": kind, kind: {"rich_text": [
            {"type": "text", "text": {"content": t[:1900], **({"link": {"url": link}} if link else {})}}]}}
    blocks = [para(f"Reply chance {rc['total']}/100 ({rc['band']}). {split}")]
    blocks += [para(r, kind="numbered_list_item") for r in reasons]
    blocks += [para(f"Idea to check (hypothesis): {s.get('problem', '')}"), para("Job posting", j["link"]),
               para("Apply", j["apply"])]
    if site:
        blocks.append(para(f"Company website: {site}", site))
    blocks += [para(t, link if len(link) <= 2000 else None, "bulleted_list_item") for t, link in j["news_links"]]
    blocks += [para("Job text", kind="heading_3")]
    blocks += [para(j["text"][i:i + 1900]) for i in range(0, min(len(j["text"]), 7600), 1900)]
    return notion("POST", "pages", {"parent": {"database_id": db}, "properties": props, "children": blocks})["id"]


# ---------------------------------------------------------------- run

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--extra-board", action="append", default=[], help="add a board for this run (used by test T5)")
    ap.add_argument("--no-serp", action="store_true", help="skip SerpApi this run (its 250/month free quota allows about one run a day)")
    a = ap.parse_args()
    load_dotenv()
    cfg = yaml.safe_load((ROOT / "config" / "sources.yaml").read_text())
    failures: list[tuple[str, str, str]] = []

    def fail(name, source, error):
        print(f"  NEEDS ATTENTION {name}: {error}")
        failures.append((name, source, error))

    flt = active_filters(cfg)
    enabled_src = {x.lower() for x in (flt.get("enabled_sources") or [])}

    jobs, counts = [], {}
    ats_list = _dedup_source_names(list(cfg.get("ats_boards") or []) + list(a.extra_board or []))
    remote_list = _dedup_source_names(list(cfg.get("remote_boards") or []))
    sources = [
        (b, lambda b=b: ats(b))
        for b in ats_list
        if not enabled_src or b.split(":", 1)[0].lower() in enabled_src
    ]
    for n in remote_list:
        if enabled_src and n.lower() not in enabled_src:
            continue
        fn = globals().get(n) or CAREER_OPS_BOARDS.get(n)
        if fn:
            sources.append((n, fn if n in globals() else (lambda fn=fn: fn(job_fn=job, fetch_fn=fetch, get_json_fn=get_json, when_fn=when, title_ok_re=_active_title_re(), geo_fn=_remote_geo_ok))))
    if not a.no_serp and (not enabled_src or "serpapi" in enabled_src):
        sources += [("serpapi", lambda: serpapi(cfg["serpapi"], fail))]
    def _fetch_one(item):
        name, fn = item
        try:
            return name, fn(), None
        except Exception as e:
            return name, [], f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(_fetch_one, sources))
    for name, got, err in results:
        if err:
            fail(f"Source failed: {name}", name, err)
        else:
            counts[name] = len(got)
            jobs += got
    print("fetched:", counts)

    kept, dropped = _dedup_fetched_jobs(jobs, cfg)
    print(f"{len(jobs)} fetched, {len(kept)} pass the rules; dropped: {dropped}")

    bank = None
    use_embeddings = (ProfileBank is not None) and (not os.environ.get("VERCEL")) and (os.environ.get("APPLYBOT_FAST_SWEEP") != "1")
    if use_embeddings:
        idx_dir = active_index_dir()
        try:
            if idx_dir and (idx_dir / "meta.json").is_file():
                bank = ProfileBank.load(idx_dir)
            elif (DATA / "profile_index" / "meta.json").is_file():
                bank = ProfileBank.load()
        except Exception as exc:
            print(f"ProfileBank skipped: {type(exc).__name__}: {exc}")
            bank = None
    if not use_embeddings:
        cards_path = Path(os.environ.get("APPLYBOT_CARDS_PATH") or (ROOT / "profile" / "cards.md"))
        resume_words: set[str] = set()
        if cards_path.is_file():
            resume_words = {w for w in re.findall(r"[a-z]{3,}", cards_path.read_text(errors="ignore").lower()) if len(w) > 3}
        for j in kept:
            if resume_words:
                j_words = set(re.findall(r"[a-z]{3,}", f"{j['title']} {j['text'][:2500]}".lower()))
                overlap = len(resume_words & j_words)
                j["fit"] = max(42, min(95, 42 + int(overlap * 1.8)))
            else:
                j["fit"] = 60
            j["top"] = []
        by_id = {}
    elif kept and bank is not None:
        for j, m in zip(kept, bank.match_many([f"{j['title']}. {j['text'][:6000]}" for j in kept])):
            j["fit"], j["top"] = m.fit_percent, [c["id"] for c in m.top[:4]]
        by_id = {c["id"]: f"- {c['title']}: {c['body'][:350]}" for c in bank.cards}
    else:
        for j in kept:
            j["fit"], j["top"] = 55, []
        by_id = {}
    pref = re.compile(r"associate|apm|analyst|ai |product manager|founder", re.I)
    kept.sort(key=lambda j: j["fit"] + (10 if pref.search(j["title"]) else 0)
              + (5 if j["posted"] and (NOW - j["posted"]).days <= 7 else 0), reverse=True)

    if a.dry:
        for j in kept[:40]:
            print(f"  {j['fit']:>3}  {j['company']} · {j['title']} · {j['location']} [{j['source']}]")
        return 0

    ui_shortlist_path = Path(os.environ.get("APPLYBOT_SHORTLIST_PATH") or (DATA / "shortlist.json"))
    ui_attention_path = Path(os.environ.get("APPLYBOT_ATTENTION_PATH") or (DATA / "attention.json"))
    sync_notion = bool(get_env("NOTION_TOKEN")) and (os.environ.get("APPLYBOT_UI_ONLY") != "1")

    existing_ui = load_ui_list(ui_shortlist_path)
    ids = None
    existing_notion: list[dict] = []
    if sync_notion:
        try:
            ids = ensure_dbs()
            existing_notion = rows(ids["shortlist"])
        except Exception as e:
            fail("Notion sync skipped", "notion", str(e))
            ids = None
            sync_notion = False

    existing_count = max(len(existing_ui), len(existing_notion))
    todays_ui = sum(1 for c in existing_ui if c.get("added") == TODAY)
    todays_notion = sum(1 for r in existing_notion if ((r["properties"].get("Added") or {}).get("date") or {}).get("start") == TODAY)
    todays = max(todays_ui, todays_notion)
    shortlist_limit = int(flt.get("shortlist_size") or cfg["shortlist_size"])
    max_per_co = int(flt.get("max_per_company") or cfg["max_per_company"])
    room = max(0, shortlist_limit - todays)
    seen_path = active_seen_path()
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}

    # Filter out jobs already present in Notion OR local UI shortlist OR seen.json
    fresh_step, per_company_notion = _filter_fresh_jobs(kept, existing_notion, seen)
    ui_keys, ui_names, ui_urls, per_company_ui = dedup_state_from_cards(existing_ui)
    fresh = []
    for j in fresh_step:
        k = (j.get("key") or "").strip()
        n = norm(j.get("company") or "", j.get("title") or "")
        urls = job_canonical_urls(j)
        if (k and k in ui_keys) or n in ui_names or bool(urls & ui_urls):
            continue
        fresh.append(j)
    per_company = dict(per_company_notion)
    for ck, cv in per_company_ui.items():
        per_company[ck] = max(per_company.get(ck, 0), cv)
    print(f"{existing_count} already on the shortlist ({todays} added today); room for {room}; {len(fresh)} new candidates")

    has_groq = bool(get_env("GROQ_API_KEY"))
    fast_ui = os.environ.get("APPLYBOT_FAST_SWEEP") == "1"
    screened, news_cache, errors_in_row = [], {}, 0
    for j in fresh:
        c = j["company"].lower()
        if not room or len(screened) >= room + 8:
            break
        if per_company.get(c, 0) >= max_per_co:
            continue
        if has_groq and errors_in_row < 3 and not fast_ui:
            if c not in news_cache:
                try:
                    news_cache[c] = headlines(j["company"])
                except Exception as e:
                    news_cache[c] = []
                    print(f"  news lookup failed for one company: {type(e).__name__}")
            j["news_links"] = news_cache[c]
            j["news"] = [t for t, _ in news_cache[c]]
            try:
                j["screen"] = screen(j, [by_id[i] for i in j["top"] if i in by_id], j["news"])
                errors_in_row = 0
            except RuntimeError as e:
                errors_in_row += 1
                fail(f"Screen fallback used: {j['company']} · {j['title']}", "groq", f"{e} | {j['link']}")
                j["screen"] = {
                    "suitable": True, "must_have": 7, "problem_strength": 6, "edge": 8, "reachable": 8,
                    "recent_funding_or_launch": False,
                    "reasons": [f"Matches curated filter ({j['location'] or 'Remote'})", f"Source: {j['source']} · Profile fit {j['fit']}%", "Click Generate 5 Ideas to research product"],
                    "problem": "",
                }
            if not j["screen"].get("suitable"):
                seen[j["key"]] = TODAY
                for cu in job_canonical_urls(j):
                    seen[f"url:{cu}"] = TODAY
                continue
        else:
            j["news_links"] = []
            j["news"] = []
            j["screen"] = {
                "suitable": True,
                "must_have": min(12, max(5, round(j["fit"] * 0.12))),
                "problem_strength": 7,
                "edge": 8,
                "reachable": 8,
                "recent_funding_or_launch": False,
                "reasons": [
                    f"Matches curated filter ({j['location'] or 'Remote'})",
                    f"Source: {j['source']} · Fit {j['fit']}%",
                    "Click Generate 5 Ideas for product pitch research",
                ],
                "problem": "",
            }
        j["rc"] = reply_chance(j, j["screen"])
        per_company[c] = per_company.get(c, 0) + 1
        screened.append(j)
        print(f"  curated {len(screened)}: {j['rc']['total']} {j['company']} · {j['title']}", flush=True)
    seen_path.parent.mkdir(parents=True, exist_ok=True)
    seen_path.write_text(json.dumps(seen, indent=1))

    picks = sorted(screened, key=lambda j: j["rc"]["total"], reverse=True)[:room]
    events = [("sweep_finished", "sweep", len(jobs))]

    # Save directly into UI JSON store (always works even without Notion)
    new_ui_cards = []
    for j in picks:
        site = resolve_company_website(j["company"], j.get("website"), j.get("link"), j.get("apply"), lookup_web=False)
        notion_page_id = None
        if sync_notion and ids:
            try:
                notion_page_id = add_card(ids["shortlist"], j)
                events.append(("job_matched", notion_page_id, 1))
            except RuntimeError as e:
                fail(f"Notion mirror skipped: {j['company']} · {j['title']}", "notion", f"{e} | {j['link']}")
        new_ui_cards.append(job_to_ui_card(j, resolved_website=site, today=TODAY, page_id=notion_page_id))

    merged_ui, added = merge_cards(existing_ui, new_ui_cards)
    save_ui_list(ui_shortlist_path, merged_ui)
    if added:
        events.append(("shortlist_ready", "shortlist", added))

    stamp = datetime.now(IST).isoformat(timespec="seconds")
    if failures:
        append_attention_items(ui_attention_path, failures, stamp)
        if sync_notion and ids:
            try:
                open_names = {text_of(r, "Name") for r in rows(ids["attention"]) if not r["properties"]["Done"]["checkbox"]}
                for name, source, error in failures:
                    if name[:200] in open_names:
                        continue
                    notion("POST", "pages", {"parent": {"database_id": ids["attention"]}, "properties": {
                        "Name": {"title": [{"text": {"content": name[:200]}}]}, "Source": rt(source), "Error": rt(error),
                        "When": {"date": {"start": stamp}}}})
                    events.append(("needs_attention_added", source, 1))
            except Exception:
                pass
    runs_path = Path(os.environ.get("APPLYBOT_RUNS_PATH") or (DATA / "runs.jsonl"))
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    with runs_path.open("a") as f:
        for event, ref, count in events:
            f.write(json.dumps({"ts": stamp, "event": event, "ref": ref, "count": count}) + "\n")
    if sync_notion and ids:
        for event, ref, count in events:
            if event == "job_matched":
                continue
            try:
                notion("POST", "pages", {"parent": {"database_id": ids["runs"]}, "properties": {
                    "Name": {"title": [{"text": {"content": event}}]}, "Ref": rt(ref), "Count": {"number": count},
                    "When": {"date": {"start": stamp}}}})
            except Exception:
                pass
    print(f"DONE: {added} curated jobs saved to UI, {len(failures)} notes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
