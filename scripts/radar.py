"""S7 radar: dream-list companies with a dated funding or launch headline in the last 7 days
become type-B candidates on the Notion shortlist (Source = radar, no opening needed).

Run (from applybot/):  .venv/bin/python scripts/radar.py [--dry]
Dedup key = radar:<company>:<headline hash>, so a re-run adds nothing new.
"""
import argparse
import hashlib
import os
import re
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import yaml  # noqa: E402
import sweep as s  # noqa: E402
from ui_store import dedup_state_from_cards, job_to_ui_card, load_list as load_ui_list, merge_cards, save_list as save_ui_list  # noqa: E402

ROOT = s.ROOT


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    s.load_dotenv()
    dream = yaml.safe_load((ROOT / "config" / "dream.yaml").read_text())["companies"]
    ui_shortlist_path = Path(os.environ.get("APPLYBOT_SHORTLIST_PATH") or (s.DATA / "shortlist.json"))
    sync_notion = (not a.dry) and bool(s.get_env("NOTION_TOKEN")) and (os.environ.get("APPLYBOT_UI_ONLY") != "1")

    existing_ui = load_ui_list(ui_shortlist_path)
    have_ui_keys, _, have_ui_urls, _ = dedup_state_from_cards(existing_ui)
    ids = None
    existing = []
    if sync_notion:
        try:
            ids = s.ensure_dbs()
            existing = s.rows(ids["shortlist"])
        except Exception as e:
            print(f"  Notion skipped: {e}")
            ids = None
            sync_notion = False

    have = {s.text_of(r, "Dedup key") for r in existing} | have_ui_keys
    _, _, have_urls_notion, _ = s._existing_dedup_state(existing)
    have_urls = have_urls_notion | have_ui_urls
    found = []
    for company in dream:
        try:
            news = s.headlines(company)
        except Exception as e:  # one company failing never stops the rest
            print(f"  needs attention: {company}: {type(e).__name__}")
            continue
        name = re.compile(rf"\b{re.escape(company)}\b", re.I)
        for title, link in news:
            headline = title.split(" - ")[0]
            if not name.search(headline) or re.search(r"backed|-backed|stock|shares|price target", headline, re.I):
                continue  # the company must be the subject, not an investor, a stock or a passing mention
            if not re.search(r"fund|rais|launch|ipo|acqui|buy|hire|appoint|stake|udrhp|series", headline, re.I):
                continue
            date_part = title.split(":", 1)[0]
            try:
                age = (s.NOW.date() - s.datetime.fromisoformat(date_part).date()).days
            except ValueError:
                continue
            if age > 7:
                continue
            key = f"radar:{company.lower()}:{hashlib.sha1(title.encode()).hexdigest()[:10]}"
            found.append((company, title, link, key))
    print(f"{len(found)} recent headlines for {len(dream)} companies")
    added = 0
    seen_keys, seen_urls = set(), set()
    new_ui_cards = []
    for company, title, link, key in found:
        canon_link = s.canonical_url_key(link)
        if key in have or key in seen_keys or (canon_link and (canon_link in have_urls or canon_link in seen_urls)):
            continue
        seen_keys.add(key)
        if canon_link:
            seen_urls.add(canon_link)
        if a.dry:
            print(f"  {company}: {title}")
            continue
        site = s.resolve_company_website(company, link=link, lookup_web=False)
        j = {"key": key, "source": "radar", "company": company, "title": "Radar watch (no opening)",
             "website": site,
             "location": "", "link": link, "apply": link, "posted": None, "kind": "radar", "text": title,
             "news": [title], "news_links": [(title, link)], "fit": 0,
             "screen": {"reasons": [f"Headline: {title}", "No opening found; type-B email only",
                                    "Reach out about the news, not a role"], "problem": title},
             "rc": {"total": 25, "band": "Low", "parts": {"fit": 0, "problem": 0, "edge": 0,
                                                         "reachable": 5, "timing": 7}}}
        page_id = None
        if sync_notion and ids:
            try:
                page_id = s.add_card(ids["shortlist"], j)
            except Exception as e:
                print(f"  Notion add skipped: {e}")
        new_ui_cards.append(job_to_ui_card(j, resolved_website=site, today=s.TODAY, page_id=page_id))
        added += 1
    if not a.dry:
        if new_ui_cards:
            merged, _ = merge_cards(existing_ui, new_ui_cards)
            save_ui_list(ui_shortlist_path, merged)
        stamp = s.datetime.now(s.IST).isoformat(timespec="seconds")
        runs_path = Path(os.environ.get("APPLYBOT_RUNS_PATH") or (s.DATA / "runs.jsonl"))
        runs_path.parent.mkdir(parents=True, exist_ok=True)
        with runs_path.open("a") as f:
            f.write(s.json.dumps({"ts": stamp, "event": "radar_checked", "ref": "radar", "count": added}) + "\n")
    print(f"DONE: {added} radar cards saved to UI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
