"""Key check: one harmless call each to Notion, Telegram, Groq and SerpApi.

Prints service names, pass/fail and short non-secret details only. Never prints
keys, request URLs or response bodies. Exits 1 if any check fails.

Run:  python3 scripts/smoke.py            (reads .env if present)
      python3 scripts/smoke.py --search   (also spends 1 SerpApi search)

If TELEGRAM_CHAT_ID is empty, it is read from the bot's latest private message
(send your bot "hi" first) and saved into .env.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = "applybot-smoke/2.0"
TIMEOUT = 30
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_dotenv() -> None:
    """Load KEY=VALUE lines from .env without overriding real env vars."""
    if not ENV_PATH.exists():
        return
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)


def save_env_value(key: str, value: str) -> None:
    lines = ENV_PATH.read_text().split("\n")
    lines = [f"{key}={value}" if line.startswith(f"{key}=") else line for line in lines]
    ENV_PATH.write_text("\n".join(lines))


def call(method: str, url: str, headers: dict | None = None, body: dict | None = None):
    """Return (status, json-or-None). Status 0 means the request never completed."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for name, val in (headers or {}).items():
        req.add_header(name, val)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read() or b"null")
        except ValueError:
            return err.code, None
    except Exception as err:  # network or parse errors: report the type only
        print(f"    error: {type(err).__name__}")
        return 0, None


def reason(payload) -> str:
    """A short error message from the service, with any key value removed."""
    if not isinstance(payload, dict):
        return ""
    msg = payload.get("description") or payload.get("message") or payload.get("error") or ""
    if isinstance(msg, dict):
        msg = msg.get("message", "")
    msg = str(msg)
    for name in ("NOTION_TOKEN", "TELEGRAM_BOT_TOKEN", "GROQ_API_KEY", "SERPAPI_API_KEY"):
        if os.getenv(name):
            msg = msg.replace(os.environ[name], "***")
    return msg[:120]


def report(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  {name:<9} {'OK  ' if ok else 'FAIL'} {detail}".rstrip())
    return ok


def check_notion() -> bool:
    token = os.getenv("NOTION_TOKEN")
    if not token:
        return report("Notion", False, "NOTION_TOKEN is empty")
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}
    code, data = call("GET", "https://api.notion.com/v1/users/me", headers)
    if code != 200:
        return report("Notion", False, f"({code}) {reason(data)}")
    code, data = call("POST", "https://api.notion.com/v1/search", headers,
                      {"query": "ApplyBot", "filter": {"value": "page", "property": "object"}})
    titles = []
    for page in (data or {}).get("results", []):
        for prop in page.get("properties", {}).values():
            if prop.get("type") == "title":
                titles.append("".join(t.get("plain_text", "") for t in prop.get("title", [])))
    shared = any(t.strip().lower() == "applybot" for t in titles)
    return report("Notion", code == 200 and shared,
                  "token works; ApplyBot page connected" if shared
                  else "token works, but the ApplyBot page is not connected to this integration")


def check_telegram() -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        return report("Telegram", False, "TELEGRAM_BOT_TOKEN is empty")
    base = f"https://api.telegram.org/bot{token}"
    code, data = call("GET", f"{base}/getMe")
    if code != 200:
        return report("Telegram", False, f"({code}) {reason(data)}")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not chat_id:
        code, data = call("GET", f"{base}/getUpdates")
        chats = [u["message"]["chat"] for u in (data or {}).get("result", [])
                 if u.get("message", {}).get("chat", {}).get("type") == "private"]
        if not chats:
            return report("Telegram", False, "bot works, but no message yet: open your bot and send hi")
        chat_id = str(chats[-1]["id"])
        if ENV_PATH.exists():
            save_env_value("TELEGRAM_CHAT_ID", chat_id)
    code, data = call("POST", f"{base}/sendMessage",
                      body={"chat_id": chat_id, "text": "ApplyBot test: phone alerts work."})
    return report("Telegram", code == 200, "test message sent to your phone" if code == 200
                  else f"({code}) {reason(data)}")


def check_groq() -> bool:
    key = os.getenv("GROQ_API_KEY")
    if not key:
        return report("Groq", False, "GROQ_API_KEY is empty")
    headers = {"Authorization": f"Bearer {key}"}
    code, data = call("GET", "https://api.groq.com/openai/v1/models", headers)
    if code != 200:
        return report("Groq", False, f"({code}) {reason(data)}")
    ids = [m["id"] for m in data.get("data", [])]
    preferred = ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "llama-3.1-8b-instant"]
    model = next((m for m in preferred if m in ids), ids[0] if ids else None)
    if not model:
        return report("Groq", False, "no models listed")
    code, data = call("POST", "https://api.groq.com/openai/v1/chat/completions", headers,
                      {"model": model, "max_completion_tokens": 20,
                       "messages": [{"role": "user", "content": "Reply with OK"}]})
    return report("Groq", code == 200, f"tiny call on {model}" if code == 200 else f"({code}) {reason(data)}")


def check_serpapi(do_search: bool) -> bool:
    key = os.getenv("SERPAPI_API_KEY")
    if not key:
        return report("SerpApi", False, "SERPAPI_API_KEY is empty")
    code, data = call("GET", "https://serpapi.com/account?" + urllib.parse.urlencode({"api_key": key}))
    if code != 200:
        return report("SerpApi", False, f"({code}) {reason(data)}")
    detail = f"plan: {data.get('plan_name')}; searches left: {data.get('total_searches_left')}"
    if do_search:
        query = {"engine": "google_jobs", "q": "associate product manager", "location": "India", "api_key": key}
        code, result = call("GET", "https://serpapi.com/search.json?" + urllib.parse.urlencode(query))
        jobs = len((result or {}).get("jobs_results", []))
        detail += f"; Google Jobs test returned {jobs} jobs"
        if code != 200 or jobs == 0:
            return report("SerpApi", False, f"{detail} ({code}) {reason(result)}")
    return report("SerpApi", True, detail)


def main() -> int:
    load_dotenv()
    print("ApplyBot key check")
    results = [check_notion(), check_telegram(), check_groq(), check_serpapi("--search" in sys.argv)]
    passed = all(results)
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
