"""Create the ApplyBot Tracker database under the ApplyBot page (once), save its id,
read it back, and write it into apps_script/Code.gs. Prints no secrets."""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from smoke import call, load_dotenv, reason  # noqa: E402
import os  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
IDS = ROOT / "data" / "notion_ids.json"
CODE = ROOT / "apps_script" / "Code.gs"


def notion(method, path, body=None):
    headers = {"Authorization": f"Bearer {os.environ['NOTION_TOKEN']}", "Notion-Version": "2022-06-28"}
    code, data = call(method, f"https://api.notion.com/v1/{path}", headers, body)
    if code != 200:
        sys.exit(f"Notion {code} on {path}: {reason(data)}")
    return data


def title(item):
    for prop in item.get("properties", {}).values():
        if prop.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in prop.get("title", []))
    return ""


def main():
    load_dotenv()
    ids = json.loads(IDS.read_text()) if IDS.exists() else {}
    if "tracker" not in ids:
        pages = notion("POST", "search", {"query": "ApplyBot", "filter": {"value": "page", "property": "object"}})
        page = next(p for p in pages["results"] if title(p).strip().lower() == "applybot")
        status = [{"name": n} for n in ("To send", "Sent", "Replied", "Bounced")]
        db = notion("POST", "databases", {
            "parent": {"type": "page_id", "page_id": page["id"]},
            "title": [{"type": "text", "text": {"content": "ApplyBot Tracker"}}],
            "properties": {"Name": {"title": {}}, "Email": {"email": {}}, "Company": {"rich_text": {}},
                           "Status": {"select": {"options": status}}, "Sent at": {"date": {}},
                           "Reply at": {"date": {}}},
        })
        ids["tracker"] = db["id"]
        IDS.parent.mkdir(exist_ok=True)
        IDS.write_text(json.dumps(ids, indent=2))
    rows = notion("POST", f"databases/{ids['tracker']}/query", {})["results"]
    CODE.write_text(re.sub(r"const TRACKER_DB = '[^']*';", f"const TRACKER_DB = '{ids['tracker']}';", CODE.read_text()))
    print(f"Tracker database ready; read OK ({len(rows)} rows); id written into Code.gs")


if __name__ == "__main__":
    main()
