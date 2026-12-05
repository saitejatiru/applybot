#!/usr/bin/env python3
"""Packet renderer (S2): validate the model's packet JSON, then render it.

Input folder: deck.json, outreach.json, score.json (from prompts/master_prompt.md) and,
optionally, check.json (from prompts/fact_check.md).
Output, in the same folder: deck.pptx, deck.pdf, outreach.md, result.json.
Also appends one packet_built line (ids and categories only) to data/runs.jsonl.
It never sends anything.

CLI (run from applybot/ with the venv python):
  .venv/bin/python scripts/packet.py validate PACKET_DIR [--config PATH]
  .venv/bin/python scripts/packet.py build PACKET_DIR [--config PATH] [--runs-log PATH]

Exit codes: 0 ok · 1 packet problems (all listed) · 2 usage or config error · 3 layout overflow (renderer bug)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "defaults.yaml"
DEFAULT_RUNS_LOG = ROOT / "data" / "runs.jsonl"

# ---------------------------------------------------------------- rules
FOOTER = "Unofficial concept by Sathwik. Not affiliated with {company}."   # decision 3 Dec 2026
SIGN_OFF = "Best,"
SLIDE_ORDER = ("cover", "noticed", "why_it_matters", "idea", "why_me")
KICKERS = {"noticed": "What I noticed", "why_it_matters": "Why it matters", "idea": "The idea", "why_me": "Why me"}
# From prompts/master_prompt.md
TITLE_MAX, SUBTITLE_MAX, ASK_MAX = 60, 120, 120
BULLET_MAX, STEP_MAX, SIDE_MAX, LABEL_MAX = 110, 90, 90, 40
# Renderer guards (not in master_prompt.md): keep the cover line and footer on one line
COMPANY_MAX, ROLE_MAX, SOURCE_DATE_MAX = 60, 80, 32
SUBJECT_WARN = 70
PARTS = {"fit": 30, "problem_found": 20, "your_edge": 15, "reachable": 15, "timing": 10}
PART_LABELS = {"fit": "Fit", "problem_found": "Problem found", "your_edge": "Your edge",
               "reachable": "Reachable", "timing": "Timing"}
EMAIL_STATUSES = ("published", "unverified_guess", "none")
BANNED_WORDS = ("passionate", "excited", "quick learner")
EVENT_KEYS = {"ts", "event", "packet_id", "check", "quality", "band", "total", "has_email_a", "contacts", "warnings"}
URL_RE = re.compile(r"^https?://\S+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# ---------------------------------------------------------------- layout (points, origin top-left)
PAGE_W, PAGE_H = 960, 540
M = 56
CW = PAGE_W - 2 * M          # 848
LINE = 1.25                  # line height = size * LINE
PPTX_FONT = "Arial"
PPTX_WIDTH_FACTOR = 1.20     # Arial runs up to ~20% wider than Source Sans (capitals); keeps the PPTX safe
COLORS = {"bg": "FFFFFF", "ink": "111827", "body": "1F2937", "muted": "6B7280", "rule": "E5E7EB",
          "accent": "0F766E", "tint": "ECF5F4", "panel": "F5F7F7"}


class LayoutOverflow(Exception):
    pass


class PacketInvalid(Exception):
    def __init__(self, problems: list[str], warnings: list[str]):
        super().__init__(f"{len(problems)} problem(s)")
        self.problems, self.warnings = problems, warnings


class Problems(list):
    def add(self, where: str, msg: str) -> None:
        self.append(f"{where}: {msg}")


# ---------------------------------------------------------------- config

def load_config(path: Path = DEFAULT_CONFIG) -> dict:
    import yaml
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out = raw.get("outreach") or {}
    sig = out.get("signature") or {}
    if not sig.get("name"):
        raise ValueError(f"{path}: outreach.signature.name is missing")
    return {
        "max_words": int(out.get("email_max_words", 120)),
        "max_note": int(out.get("linkedin_note_max_chars", 300)),
        "signature": {k: str(sig.get(k) or "") for k in ("name", "portfolio", "linkedin")},
    }


# ---------------------------------------------------------------- validation helpers

def _text(p, where, v, max_chars=None, required=True, one_line=True):
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            p.add(where, "missing or empty")
        return
    if not isinstance(v, str):
        p.add(where, f"must be text, got {type(v).__name__}")
        return
    if one_line and ("\n" in v or "\r" in v):
        p.add(where, "must be one line (no line breaks)")
    if max_chars is not None and len(v) > max_chars:
        p.add(where, f"{len(v)} characters, limit {max_chars} (over by {len(v) - max_chars})")


def _items(p, where, v, lo, hi, max_chars):
    if not isinstance(v, list):
        p.add(where, "must be a list")
        return
    if not lo <= len(v) <= hi:
        p.add(where, f"{len(v)} items, allowed {lo}–{hi}")
    for i, item in enumerate(v):
        _text(p, f"{where}[{i}]", item, max_chars)


def _url(p, where, v):
    if not (isinstance(v, str) and URL_RE.match(v)):
        p.add(where, f"must be an http(s) link, got {v!r}")


def _int_in(p, where, v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int):
        p.add(where, f"must be a whole number, got {v!r}")
    elif not lo <= v <= hi:
        p.add(where, f"{v} is outside {lo}–{hi}")


def _iso_date(s: str) -> bool:
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- validators

def validate_deck(d: dict, p: Problems) -> None:
    W, S = "deck.json", "deck.json slides"
    _text(p, f"{W} company", d.get("company"), COMPANY_MAX)
    _text(p, f"{W} role", d.get("role"), ROLE_MAX, required=False)
    ds = d.get("date")
    if not (isinstance(ds, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ds) and _iso_date(ds)):
        p.add(f"{W} date", f"must be a real date as YYYY-MM-DD, got {ds!r}")
    s = d.get("slides")
    if not isinstance(s, dict):
        p.add(S, "missing or not an object")
        return
    extra = sorted(set(s) - set(SLIDE_ORDER))
    if extra:
        p.add(S, f"unknown slide(s) {extra}; the deck has exactly: {', '.join(SLIDE_ORDER)}")
    for key in SLIDE_ORDER:
        if not isinstance(s.get(key), dict):
            p.add(f"{S}.{key}", "missing or not an object")

    def sl(key):
        return s.get(key) if isinstance(s.get(key), dict) else None

    if (c := sl("cover")) is not None:
        _text(p, f"{S}.cover.title", c.get("title"), TITLE_MAX)
        _text(p, f"{S}.cover.subtitle", c.get("subtitle"), SUBTITLE_MAX)
    if (n := sl("noticed")) is not None:
        _text(p, f"{S}.noticed.title", n.get("title"), TITLE_MAX)
        _items(p, f"{S}.noticed.bullets", n.get("bullets"), 2, 4, BULLET_MAX)
        src = n.get("sources") or []
        if not isinstance(src, list):
            p.add(f"{S}.noticed.sources", "must be a list")
        else:
            if len(src) > 3:
                p.add(f"{S}.noticed.sources", f"{len(src)} items, allowed 0–3")
            for i, x in enumerate(src):
                w = f"{S}.noticed.sources[{i}]"
                if not isinstance(x, dict):
                    p.add(w, "must be an object with label, url and date")
                    continue
                _text(p, f"{w}.label", x.get("label"), LABEL_MAX)
                _url(p, f"{w}.url", x.get("url"))
                _text(p, f"{w}.date", x.get("date"), SOURCE_DATE_MAX)
    if (m := sl("why_it_matters")) is not None:
        _text(p, f"{S}.why_it_matters.title", m.get("title"), TITLE_MAX)
        _items(p, f"{S}.why_it_matters.bullets", m.get("bullets"), 2, 4, BULLET_MAX)
    if (i_ := sl("idea")) is not None:
        _text(p, f"{S}.idea.title", i_.get("title"), TITLE_MAX)
        _items(p, f"{S}.idea.steps", i_.get("steps"), 3, 4, STEP_MAX)
        _items(p, f"{S}.idea.not_building", i_.get("not_building") or [], 0, 2, SIDE_MAX)
        _items(p, f"{S}.idea.to_verify", i_.get("to_verify") or [], 0, 2, SIDE_MAX)
    if (w_ := sl("why_me")) is not None:
        _text(p, f"{S}.why_me.title", w_.get("title"), TITLE_MAX)
        _items(p, f"{S}.why_me.proof", w_.get("proof"), 2, 4, BULLET_MAX)
        _text(p, f"{S}.why_me.ask", w_.get("ask"), ASK_MAX)


def validate_outreach(o: dict, p: Problems, warnings: list[str], cfg: dict) -> None:
    W = "outreach.json"
    contacts = o.get("contacts")
    if not isinstance(contacts, list):
        p.add(f"{W} contacts", "must be a list (it can be empty)")
    else:
        if len(contacts) > 2:
            p.add(f"{W} contacts", f"{len(contacts)} contacts, at most 2 per company")
        if not contacts:
            warnings.append(f"{W} contacts: no contact found; outreach.md will say so")
        orders = []
        for i, c in enumerate(contacts):
            w = f"{W} contacts[{i}]"
            if not isinstance(c, dict):
                p.add(w, "must be an object")
                continue
            order = c.get("order")
            if isinstance(order, bool) or order not in (1, 2):
                p.add(f"{w}.order", f"must be 1 or 2, got {order!r}")
            orders.append(order)
            _text(p, f"{w}.name", c.get("name"))
            _text(p, f"{w}.role", c.get("role"))
            _url(p, f"{w}.source_url", c.get("source_url"))
            status, email = c.get("email_status"), c.get("email")
            if status not in EMAIL_STATUSES:
                p.add(f"{w}.email_status", f"must be one of {', '.join(EMAIL_STATUSES)}, got {status!r}")
            elif status == "none" and email not in (None, ""):
                p.add(f"{w}.email", "must be null when email_status is none")
            elif status != "none" and not (isinstance(email, str) and EMAIL_RE.match(email)):
                p.add(f"{w}.email", f"needs a valid address when email_status is {status}")
            elif status == "unverified_guess":
                warnings.append(f"{w}.email is an unverified guess: check it before sending")
            if c.get("linkedin_url") is not None:
                _url(p, f"{w}.linkedin_url", c.get("linkedin_url"))
        if len(orders) != len(set(map(repr, orders))):
            p.add(f"{W} contacts", "order values must be unique")

    for key, nullable in (("email_a", True), ("email_b", False)):
        e, w = o.get(key), f"{W} {key}"
        if e is None:
            if not nullable:
                p.add(w, "missing; email B is always required")
            continue
        if not isinstance(e, dict):
            p.add(w, "must be an object with subject and body, or null")
            continue
        _text(p, f"{w}.subject", e.get("subject"))
        body = e.get("body")
        _text(p, f"{w}.body", body, one_line=False)
        if isinstance(e.get("subject"), str) and len(e["subject"]) > SUBJECT_WARN:
            warnings.append(f"{w}.subject is {len(e['subject'])} characters; under {SUBJECT_WARN} reads better on a phone")
        if isinstance(body, str):
            n = len(body.split())
            if n > cfg["max_words"]:
                p.add(f"{w}.body", f"{n} words, limit {cfg['max_words']} (over by {n - cfg['max_words']})")
            low = body.lower()
            for word in BANNED_WORDS:
                if word in low:
                    warnings.append(f"{w}.body uses '{word}' (the master prompt says to leave it out)")
            if "!" in body:
                warnings.append(f"{w}.body has an exclamation mark (the master prompt says to leave them out)")

    for key, nullable in (("linkedin_a", True), ("linkedin_b", False)):
        v = o.get(key)
        if v is None:
            if not nullable:
                p.add(f"{W} {key}", "missing; LinkedIn note B is always required")
            continue
        _text(p, f"{W} {key}", v, cfg["max_note"], one_line=False)

    if (o.get("email_a") is None) != (o.get("linkedin_a") is None):
        p.add(f"{W} email_a/linkedin_a", "set both to null when there is no opening, or fill both")


def validate_score(s: dict, p: Problems) -> None:
    W = "score.json"
    parts = s.get("parts")
    if not isinstance(parts, dict):
        p.add(f"{W} parts", "missing or not an object")
    else:
        for name, mx in PARTS.items():
            part, w = parts.get(name), f"{W} parts.{name}"
            if not isinstance(part, dict):
                p.add(w, "missing")
                continue
            _int_in(p, f"{w}.points", part.get("points"), 0, mx)
            _text(p, f"{w}.reason", part.get("reason"))
        extra = sorted(set(parts) - set(PARTS))
        if extra:
            p.add(f"{W} parts", f"unknown part(s) {extra}; packet quality comes from check.json")
    fp = s.get("fit_percent")
    if isinstance(fp, bool) or not isinstance(fp, (int, float)) or not 0 <= fp <= 100:
        p.add(f"{W} fit_percent", f"must be a number from 0 to 100, got {fp!r}")
    _items(p, f"{W} top_reasons", s.get("top_reasons"), 3, 3, None)
    na = s.get("needs_attention", [])
    if not isinstance(na, list) or not all(isinstance(x, str) for x in na):
        p.add(f"{W} needs_attention", "must be a list of text")


def validate_check(c: dict, p: Problems) -> None:
    W = "check.json"
    if not isinstance(c.get("passed"), bool):
        p.add(f"{W} passed", "must be true or false")
    _int_in(p, f"{W} first_glance_clarity", c.get("first_glance_clarity"), 1, 5)
    issues = c.get("issues", [])
    if not isinstance(issues, list):
        p.add(f"{W} issues", "must be a list")
        return
    for i, it in enumerate(issues):
        w = f"{W} issues[{i}]"
        if not isinstance(it, dict):
            p.add(w, "must be an object")
            continue
        if it.get("severity") not in ("must_fix", "suggest"):
            p.add(f"{w}.severity", f"must be must_fix or suggest, got {it.get('severity')!r}")
        _text(p, f"{w}.where", it.get("where"), one_line=False)
        _text(p, f"{w}.problem", it.get("problem"), one_line=False)
    if c.get("passed") is True and any(isinstance(it, dict) and it.get("severity") == "must_fix" for it in issues):
        p.add(f"{W} passed", "is true but there are must_fix issues")


def validate_packet(folder: Path, cfg: dict) -> tuple[dict, list[str], list[str]]:
    """Return (data, problems, warnings). data maps file name -> parsed object or None."""
    p, warnings, data = Problems(), [], {}
    for name, required in (("deck.json", True), ("outreach.json", True), ("score.json", True), ("check.json", False)):
        path = Path(folder) / name
        data[name] = None
        if not path.is_file():
            if required:
                p.add(name, "file is missing")
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            p.add(name, f"not valid JSON (line {e.lineno}, column {e.colno}): {e.msg}")
            continue
        except UnicodeDecodeError:
            p.add(name, "is not UTF-8 text")
            continue
        if not isinstance(obj, dict):
            p.add(name, "must be a JSON object")
            continue
        data[name] = obj
    if data["deck.json"] is not None:
        validate_deck(data["deck.json"], p)
    if data["outreach.json"] is not None:
        validate_outreach(data["outreach.json"], p, warnings, cfg)
    if data["score.json"] is not None:
        validate_score(data["score.json"], p)
    if data["check.json"] is not None:
        validate_check(data["check.json"], p)
    if not p:  # glyph check needs a structurally valid deck
        p.extend(glyph_problems(slide_specs(data["deck.json"]), load_metrics()))
    return data, list(p), warnings


# ---------------------------------------------------------------- scoring

def packet_quality(check: dict | None) -> int | None:
    if check is None:
        return None
    if check["passed"] and check["first_glance_clarity"] >= 4:
        return 10
    if check["passed"] and check["first_glance_clarity"] == 3:
        return 5
    return 0


def band(total: int) -> str:
    return "High" if total >= 70 else "Medium" if total >= 50 else "Low"


def compute_score(score: dict, check: dict | None) -> dict:
    parts = {k: score["parts"][k]["points"] for k in PARTS}
    q = packet_quality(check)
    total = sum(parts.values()) + (q or 0)
    return {"parts": {**parts, "packet_quality": q}, "total": total, "max": 100, "band": band(total),
            "quality_status": "pending" if q is None else "scored", "band_provisional": q is None}


def check_status(check: dict | None) -> str:
    return "pending" if check is None else "passed" if check["passed"] else "failed"


# ---------------------------------------------------------------- fonts and measuring

def font_paths() -> dict[str, Path]:
    env = os.environ.get("APPLYBOT_FONT_DIR")
    if env:
        base = Path(env)
    else:
        import font_source_sans_pro
        base = Path(font_source_sans_pro.font_directory)
    paths = {"regular": base / "SourceSansPro-Regular.ttf", "bold": base / "SourceSansPro-Bold.ttf"}
    for f in paths.values():
        if not f.is_file():
            raise FileNotFoundError(f"Deck font not found: {f}. Run: .venv/bin/python -m pip install -r requirements.txt")
    return paths


class Metrics:
    def __init__(self, path: Path):
        from fontTools.ttLib import TTFont
        font = TTFont(str(path), lazy=True)
        self.cmap = font.getBestCmap()
        hmtx = font["hmtx"]
        self.upem = font["head"].unitsPerEm
        self._adv = {cp: hmtx[g][0] for cp, g in self.cmap.items()}
        self._fallback = hmtx[".notdef"][0] if ".notdef" in hmtx.metrics else self.upem // 2

    def width(self, text: str, size: float) -> float:
        return sum(self._adv.get(ord(ch), self._fallback) for ch in text) * size / self.upem

    def missing(self, text: str) -> list[str]:
        return sorted({ch for ch in text if not ch.isspace() and ord(ch) not in self.cmap})


_METRICS: dict[str, Metrics] | None = None


def load_metrics() -> dict[str, Metrics]:
    global _METRICS
    if _METRICS is None:
        _METRICS = {k: Metrics(v) for k, v in font_paths().items()}
    return _METRICS


# ---------------------------------------------------------------- layout model

@dataclass
class Box:
    x: float
    y: float
    w: float
    h: float


@dataclass
class TextSpec:
    key: str                 # used in error messages, e.g. "noticed.bullets"
    box: Box
    items: list[str]         # one entry per paragraph
    size: int                # preferred font size (pt)
    min_size: int            # smallest allowed size (pt)
    bold: bool = False
    color: str = "body"
    marker: str | None = None    # None | "bullet" | "number"
    indent: float = 0
    gap: float = 0           # space between paragraphs (pt)
    links: list[str] | None = None
    align: str = "L"         # "L" | "R"


@dataclass
class Fitted:
    spec: TextSpec
    size: int
    lines: list[list[str]]   # PDF lines per paragraph


def nice_date(s: str) -> str:
    d = date.fromisoformat(s)
    return f"{d.day} {d:%b %Y}"


def _side(key: str, box: Box, items: list[str]) -> TextSpec:
    if items:
        return TextSpec(key, box, items, 13, 11, marker="bullet", indent=14, gap=6)
    return TextSpec(key, box, ["Nothing listed"], 13, 11, color="muted")


def slide_specs(deck: dict) -> list[dict]:
    """Every slide as {'key', 'rects': [(color_key, Box)], 'texts': [TextSpec]}. Both renderers draw exactly this."""
    s, company = deck["slides"], deck["company"]
    slides = []
    for n, key in enumerate(SLIDE_ORDER, start=1):
        sd = s[key]
        rects: list[tuple[str, Box]] = []
        texts: list[TextSpec] = []
        if key == "cover":
            meta = " · ".join(x for x in ((deck.get("role") or "").strip(), nice_date(deck["date"])) if x)
            rects.append(("accent", Box(M, 132, 48, 4)))
            texts += [
                TextSpec("cover.kicker", Box(M, 148, CW, 20), [f"Prepared for {company}"], 13, 11, bold=True, color="accent"),
                TextSpec("cover.title", Box(M, 176, CW, 150), [sd["title"]], 40, 30, bold=True, color="ink"),
                TextSpec("cover.subtitle", Box(M, 336, CW, 64), [sd["subtitle"]], 20, 15, color="muted"),
                TextSpec("cover.meta", Box(M, 416, CW, 20), [meta], 14, 11, color="muted"),
            ]
        else:
            texts += [
                TextSpec(f"{key}.kicker", Box(M, 40, CW, 16), [KICKERS[key]], 11, 11, bold=True, color="accent"),
                TextSpec(f"{key}.title", Box(M, 62, CW, 80), [sd["title"]], 30, 24, bold=True, color="ink"),
            ]
        if key == "noticed":
            src = sd.get("sources") or []
            texts.append(TextSpec("noticed.bullets", Box(M, 160, CW, 232 if src else 300), sd["bullets"], 18, 14,
                                  marker="bullet", indent=20, gap=10))
            if src:
                texts.append(TextSpec("noticed.sources_label", Box(M, 404, CW, 14), ["Sources"], 10, 10, bold=True, color="muted"))
                texts.append(TextSpec("noticed.sources", Box(M, 420, CW, 42), [f"{x['label']} · {x['date']}" for x in src],
                                      10, 9, color="muted", links=[x["url"] for x in src]))
        elif key == "why_it_matters":
            texts.append(TextSpec("why_it_matters.bullets", Box(M, 160, CW, 300), sd["bullets"], 20, 14,
                                  marker="bullet", indent=22, gap=12))
        elif key == "idea":
            lw = 500
            rx = M + lw + 28
            rw = PAGE_W - M - rx
            px, pw = rx + 16, rw - 32
            rects.append(("panel", Box(rx, 160, rw, 300)))
            texts += [
                TextSpec("idea.steps_label", Box(M, 160, lw, 16), ["How it works"], 11, 11, bold=True, color="muted"),
                TextSpec("idea.steps", Box(M, 184, lw, 276), sd["steps"], 18, 14, marker="number", indent=26, gap=10),
                TextSpec("idea.not_building_label", Box(px, 174, pw, 14), ["Not building"], 11, 11, bold=True, color="muted"),
                _side("idea.not_building", Box(px, 192, pw, 118), sd.get("not_building") or []),
                TextSpec("idea.to_verify_label", Box(px, 322, pw, 14), ["To verify"], 11, 11, bold=True, color="muted"),
                _side("idea.to_verify", Box(px, 340, pw, 108), sd.get("to_verify") or []),
            ]
        elif key == "why_me":
            rects.append(("tint", Box(M, 384, CW, 76)))
            texts += [
                TextSpec("why_me.proof", Box(M, 160, CW, 212), sd["proof"], 18, 14, marker="bullet", indent=20, gap=10),
                TextSpec("why_me.ask", Box(M + 20, 396, CW - 40, 52), [sd["ask"]], 17, 13, bold=True, color="accent"),
            ]
        rects.append(("rule", Box(M, 486, CW, 0.75)))
        texts += [
            TextSpec("footer", Box(M, 498, 720, 14), [FOOTER.format(company=company)], 10, 8, color="muted"),
            TextSpec("page", Box(PAGE_W - M - 80, 498, 80, 14), [f"{n} / 5"], 10, 10, color="muted", align="R"),
        ]
        slides.append({"key": key, "rects": rects, "texts": texts})
    return slides


def glyph_problems(slides: list[dict], metrics: dict[str, Metrics]) -> list[str]:
    bad: dict[str, str] = {}
    for sl in slides:
        for sp in sl["texts"]:
            m = metrics["bold" if sp.bold else "regular"]
            for ch in m.missing("".join(sp.items)):
                bad.setdefault(ch, sp.key)
    return [f"deck.json {key}: character {ch!r} (U+{ord(ch):04X}) is not in the deck font; replace it"
            for ch, key in sorted(bad.items())]


def wrap(m: Metrics, text: str, width: float, size: float, factor: float = 1.0) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = word if not cur else f"{cur} {word}"
        if m.width(trial, size) * factor <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
            cur = ""
        while m.width(word, size) * factor > width:   # a single word wider than the box: hard split
            i = 1
            while i < len(word) and m.width(word[:i + 1], size) * factor <= width:
                i += 1
            lines.append(word[:i])
            word = word[i:]
        cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def fit(spec: TextSpec, metrics: dict[str, Metrics]) -> Fitted:
    m = metrics["bold" if spec.bold else "regular"]
    width = spec.box.w - spec.indent
    gaps = spec.gap * max(0, len(spec.items) - 1)
    for size in range(spec.size, spec.min_size - 1, -1):
        pdf_lines = [wrap(m, t, width, size) for t in spec.items]
        safe_lines = [wrap(m, t, width, size, PPTX_WIDTH_FACTOR) for t in spec.items]
        n_lines = max(sum(map(len, pdf_lines)), sum(map(len, safe_lines)))
        if n_lines * size * LINE + gaps <= spec.box.h + 0.01:
            return Fitted(spec, size, pdf_lines)
    raise LayoutOverflow(f"{spec.key} does not fit in its box even at {spec.min_size}pt")


def _rgb(hex6: str) -> tuple[int, int, int]:
    return tuple(int(hex6[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------- PDF

def render_pdf(slides: list[dict], path: Path, company: str) -> None:
    from fpdf import FPDF
    pdf = FPDF(orientation="P", unit="pt", format=(PAGE_W, PAGE_H))
    assert (round(pdf.w), round(pdf.h)) == (PAGE_W, PAGE_H), (pdf.w, pdf.h)
    pdf.set_auto_page_break(False)
    pdf.set_margins(0, 0, 0)
    pdf.c_margin = 0
    fp = font_paths()
    pdf.add_font("SSP", "", str(fp["regular"]))
    pdf.add_font("SSP", "B", str(fp["bold"]))
    pdf.set_title(f"Concept for {company}")
    pdf.set_creator("ApplyBot packet.py")
    for sl in slides:
        pdf.add_page()
        for color, b in sl["rects"]:
            pdf.set_fill_color(*_rgb(COLORS[color]))
            pdf.rect(b.x, b.y, b.w, b.h, style="F")
        for f in sl["fitted"]:
            _pdf_text(pdf, f)
    pdf.output(str(path))


def _pdf_text(pdf, f: Fitted) -> None:
    sp, lh = f.spec, f.size * LINE
    y = sp.box.y
    for i, lines in enumerate(f.lines):
        if sp.marker:
            pdf.set_font("SSP", "B" if sp.marker == "number" else "", f.size)
            pdf.set_text_color(*_rgb(COLORS["accent"]))
            pdf.set_xy(sp.box.x, y)
            pdf.cell(sp.indent, lh, "•" if sp.marker == "bullet" else f"{i + 1}.")
        pdf.set_font("SSP", "B" if sp.bold else "", f.size)
        pdf.set_text_color(*_rgb(COLORS[sp.color]))
        link = sp.links[i] if sp.links else ""
        for line in lines:
            pdf.set_xy(sp.box.x + sp.indent, y)
            pdf.cell(sp.box.w - sp.indent, lh, line, align=sp.align, link=link)
            y += lh
        y += sp.gap


# ---------------------------------------------------------------- PPTX

def render_pptx(slides: list[dict], path: Path) -> None:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(PAGE_W), Pt(PAGE_H)
    blank = prs.slide_layouts[6]
    for sl in slides:
        s = prs.slides.add_slide(blank)
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = RGBColor.from_string(COLORS["bg"])
        for color, b in sl["rects"]:
            shp = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(b.x), Pt(b.y), Pt(b.w), Pt(b.h))
            shp.fill.solid()
            shp.fill.fore_color.rgb = RGBColor.from_string(COLORS[color])
            shp.line.fill.background()
            shp.shadow.inherit = False
        for f in sl["fitted"]:
            _pptx_text(s, f)
    prs.save(str(path))


def _pptx_text(slide, f: Fitted) -> None:
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.util import Pt

    sp, b = f.spec, f.spec.box
    tf = slide.shapes.add_textbox(Pt(b.x), Pt(b.y), Pt(b.w), Pt(b.h)).text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.TOP
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, text in enumerate(sp.items):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.alignment = PP_ALIGN.RIGHT if sp.align == "R" else PP_ALIGN.LEFT
        para.line_spacing = Pt(f.size * LINE)
        if i > 0 and sp.gap:
            para.space_before = Pt(sp.gap)
        run = para.add_run()
        run.text = text
        run.font.name = PPTX_FONT
        run.font.size = Pt(f.size)
        run.font.bold = sp.bold
        run.font.color.rgb = RGBColor.from_string(COLORS[sp.color])
        if sp.links and sp.links[i]:
            run.hyperlink.address = sp.links[i]
        if sp.marker:
            _pptx_marker(para, sp.marker, sp.indent)   # must stay after the spacing calls above


def _pptx_marker(para, marker: str, indent: float) -> None:
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    pPr = para._p.get_or_add_pPr()
    pPr.set("marL", str(int(Pt(indent))))
    pPr.set("indent", str(-int(Pt(indent))))
    for tag in ("a:buClr", "a:buFont", "a:buChar", "a:buAutoNum", "a:buNone"):
        for el in pPr.findall(qn(tag)):
            pPr.remove(el)
    clr = pPr.makeelement(qn("a:buClr"), {})
    clr.append(clr.makeelement(qn("a:srgbClr"), {"val": COLORS["accent"]}))
    pPr.append(clr)
    pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": PPTX_FONT}))
    if marker == "bullet":
        pPr.append(pPr.makeelement(qn("a:buChar"), {"char": "•"}))
    else:
        pPr.append(pPr.makeelement(qn("a:buAutoNum"), {"type": "arabicPeriod"}))


# ---------------------------------------------------------------- outreach.md

def signature_text(sig: dict) -> str:
    lines = [SIGN_OFF, sig["name"]]
    if sig.get("portfolio"):
        lines.append(f"Portfolio: {sig['portfolio']}")
    if sig.get("linkedin"):
        lines.append(f"LinkedIn: {sig['linkedin']}")
    return "\n".join(lines)


def outreach_md(deck, outreach, score, check, rc, status, must_fix, cfg) -> str:
    company, role = deck["company"], (deck.get("role") or "").strip()
    check_line = {
        "passed": f"passed, clarity {check['first_glance_clarity']}/5" if check else "",
        "failed": "failed: fix the must-fix items first",
        "pending": "pending (no check.json yet)",
    }[status]
    L = [f"# Outreach: {company}" + (f" · {role}" if role else ""), "",
         f"**Reply chance:** {rc['total']}/100, {rc['band']}"
         + (" (provisional until the fact check)" if rc["band_provisional"] else "")
         + f" · **Fact check:** {check_line}", "",
         "**Attach `deck.pdf` (in this folder) to every email before sending.**"]
    if must_fix:
        L += ["", "## Must fix before sending"]
        L += [f"- {i.get('where', '')}: {i.get('problem', '')}" + (f" Fix: {i['fix']}" if i.get("fix") else "")
              for i in must_fix]

    L += ["", "## Contacts (try in this order)"]
    contacts = sorted(outreach.get("contacts") or [], key=lambda c: c.get("order", 9))
    if not contacts:
        L.append("No contact found. See dossier.md.")
    for c in contacts:
        L.append(f"{c['order']}. **{c['name']}**, {c['role']}")
        L.append(f"   - Source: {c['source_url']}")
        if c["email_status"] == "published":
            L.append(f"   - Email: {c['email']} (published)")
        elif c["email_status"] == "unverified_guess":
            L.append(f"   - Email: {c['email']} (unverified guess: check before sending)")
        else:
            L.append("   - Email: none found, use LinkedIn")
        L.append(f"   - LinkedIn: {c.get('linkedin_url') or 'not found'}")

    sig = signature_text(cfg["signature"])
    for key, label in (("email_a", "Email A: role ask"), ("email_b", "Email B: opportunity call")):
        e = outreach.get(key)
        L += ["", f"## {label}"]
        if e is None:
            L.append("Not used (no opening).")
            continue
        n = len(e["body"].split())
        L += [f"Subject: {e['subject']}", "", f"Body ({n}/{cfg['max_words']} words) with signature:", "",
              "```text", e["body"].strip(), "", sig, "```"]

    for key, label in (("linkedin_a", "LinkedIn note A (with the role ask)"),
                       ("linkedin_b", "LinkedIn note B (with the opportunity call)")):
        v = outreach.get(key)
        L += ["", f"## {label}"]
        if v is None:
            L.append("Not used (no opening).")
            continue
        L += [f"{len(v)}/{cfg['max_note']} characters", "", "```text", v.strip(), "```"]

    L += ["", "## Why this score"]
    for k, mx in PARTS.items():
        L.append(f"- {PART_LABELS[k]}: {rc['parts'][k]}/{mx}. {score['parts'][k]['reason']}")
    q = rc["parts"]["packet_quality"]
    L.append(f"- Packet quality: {'pending' if q is None else f'{q}/10'} (fact check {status})")
    L += ["", "**Top reasons:**"] + [f"- {r}" for r in score["top_reasons"]]
    na = score.get("needs_attention") or []
    if na:
        L += ["", "## Needs attention"] + [f"- {x}" for x in na]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- build

def packet_id(deck: dict) -> str:
    key = f"{deck['company']}|{(deck.get('role') or '').strip()}|{deck['date']}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_event(runs_log: Path, event: dict) -> None:
    assert set(event) <= EVENT_KEYS, set(event) - EVENT_KEYS
    runs_log = Path(runs_log)
    runs_log.parent.mkdir(parents=True, exist_ok=True)
    with open(runs_log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def build_packet(folder: Path, cfg: dict, runs_log: Path = DEFAULT_RUNS_LOG) -> dict:
    folder = Path(folder)
    data, problems, warnings = validate_packet(folder, cfg)
    if problems:
        raise PacketInvalid(problems, warnings)
    deck, outreach, score, check = (data[k] for k in ("deck.json", "outreach.json", "score.json", "check.json"))

    metrics = load_metrics()
    slides = slide_specs(deck)
    for sl in slides:
        sl["fitted"] = [fit(sp, metrics) for sp in sl["texts"]]   # LayoutOverflow stops here, before any file is written
    render_pptx(slides, folder / "deck.pptx")
    render_pdf(slides, folder / "deck.pdf", deck["company"])

    rc = compute_score(score, check)
    status = check_status(check)
    must_fix = [i for i in (check or {}).get("issues", []) if i.get("severity") == "must_fix"]
    (folder / "outreach.md").write_text(outreach_md(deck, outreach, score, check, rc, status, must_fix, cfg),
                                         encoding="utf-8")
    pid, now = packet_id(deck), _now()
    result = {
        "packet_id": pid,
        "built_at": now,
        "company": deck["company"],
        "role": (deck.get("role") or "").strip(),
        "reply_chance": rc,
        "check": status,
        "fit_percent": score["fit_percent"],
        "top_reasons": score["top_reasons"],
        "needs_attention": list(score.get("needs_attention") or [])
                           + [f"Fact check must fix: {i.get('where', '')}: {i.get('problem', '')}" for i in must_fix],
        "files": ["deck.pptx", "deck.pdf", "outreach.md"],
        "warnings": warnings,
    }
    (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    append_event(runs_log, {
        "ts": now, "event": "packet_built", "packet_id": pid, "check": status,
        "quality": rc["quality_status"], "band": rc["band"], "total": rc["total"],
        "has_email_a": outreach.get("email_a") is not None,
        "contacts": len(outreach.get("contacts") or []), "warnings": len(warnings),
    })
    return result


# ---------------------------------------------------------------- CLI

def _print_list(title: str, items: list[str]) -> None:
    if items:
        print(title, file=sys.stderr)
        for it in items:
            print(f"  - {it}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ApplyBot packet renderer: validate and render a packet folder.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("validate", "check every limit, write nothing"),
                        ("build", "validate, then write deck.pptx, deck.pdf, outreach.md, result.json")):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("packet_dir")
        sp.add_argument("--config", default=str(DEFAULT_CONFIG))
        if name == "build":
            sp.add_argument("--runs-log", default=str(DEFAULT_RUNS_LOG))
    a = ap.parse_args(argv)

    folder = Path(a.packet_dir)
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 2
    try:
        cfg = load_config(Path(a.config))
        load_metrics()
    except (OSError, ValueError) as e:
        print(f"Setup problem: {e}", file=sys.stderr)
        return 2

    if a.cmd == "validate":
        _, problems, warnings = validate_packet(folder, cfg)
        _print_list(f"{len(warnings)} warning(s):", warnings)
        if problems:
            _print_list(f"Found {len(problems)} problem(s) in {folder}:", problems)
            return 1
        print(f"OK: {folder} passes every limit.")
        return 0

    try:
        result = build_packet(folder, cfg, Path(a.runs_log))
    except PacketInvalid as e:
        _print_list(f"{len(e.warnings)} warning(s):", e.warnings)
        _print_list(f"Found {len(e.problems)} problem(s) in {folder}. Nothing was written:", e.problems)
        return 1
    except LayoutOverflow as e:
        print(f"Layout overflow (renderer bug, please report): {e}", file=sys.stderr)
        return 3
    _print_list(f"{len(result['warnings'])} warning(s):", result["warnings"])
    rc = result["reply_chance"]
    print(f"Built {folder}: deck.pptx, deck.pdf (5 slides), outreach.md, result.json")
    print(f"Reply chance {rc['total']}/100 {rc['band']}"
          + (" (provisional: fact check pending)" if rc["band_provisional"] else f" (fact check {result['check']})"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
