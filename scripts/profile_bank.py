#!/usr/bin/env python3
"""Profile bank: profile/cards.md -> local embeddings -> job-description match with a fit %.

CLI (run from applybot/ with the venv python):
  .venv/bin/python scripts/profile_bank.py build [--cards PATH] [--index-dir DIR]
  .venv/bin/python scripts/profile_bank.py match JD [--top N] [--json] [--index-dir DIR] [--cards PATH]
      JD is a file path, "-" for stdin, or the job description text itself.

Import (S4 sweeps score hundreds of postings this way):
  sys.path.insert(0, "<applybot>/scripts")
  from profile_bank import ProfileBank
  bank = ProfileBank.load()                  # loads the index; the model loads on first match
  results = bank.match_many(list_of_jd_texts)
  results[0].fit_percent, results[0].top

Fully local: fastembed runs BAAI/bge-small-en-v1.5 on CPU. The model is cached in
data/models (the first run downloads about 70 MB), so it survives reboots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from importlib.metadata import version as pkg_version
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = ROOT / "profile"
DEFAULT_CARDS = PROFILE_DIR / "cards.md"
DEFAULT_INDEX_DIR = ROOT / "data" / "profile_index"
DEFAULT_MODEL_DIR = Path(os.environ.get("APPLYBOT_MODEL_DIR", str(ROOT / "data" / "models")))
MODEL_NAME = "BAAI/bge-small-en-v1.5"

CHUNK_WORDS = 200        # bge-small reads at most 512 tokens; 200 words stays well inside
MIN_TAIL_WORDS = 50      # a shorter last chunk is merged into the one before it
TOP_K = 5
SHORT_JD_WORDS = 30
FIT_AT_LOW = 10.0        # fit % for a JD as far from the cards as the off-target anchors
FIT_AT_HIGH = 85.0       # fit % for a JD as close as the on-target anchors
MIN_SPREAD = 0.03
FALLBACK_CALIB = {"low": 0.50, "high": 0.80}

# Calibration anchors: invented, generic, and different from the test fixtures.
ANCHORS_ON = [
    "Associate Product Manager for a consumer mobile app. Own onboarding and activation funnels, "
    "write PRDs, run A/B tests, define success metrics with SQL and product analytics such as "
    "Mixpanel or Amplitude, work with engineering and design in agile sprints, talk to users and "
    "prioritise the roadmap.",
    "AI Product Manager to ship LLM-powered features: chatbots and agents for customer support and "
    "sales, retrieval-augmented generation, evaluation of model quality, prompt design, user "
    "research, metrics for automation rate and resolution accuracy, and close work with ML engineers.",
]
ANCHORS_OFF = [
    "HVAC service technician to install, maintain and repair heating, ventilation and air-conditioning "
    "systems in residential buildings. Read wiring diagrams, braze copper lines, handle refrigerants "
    "safely, and hold a valid trade licence and driving licence.",
    "Criminal defence lawyer to represent clients in trial courts, draft bail applications and appeals, "
    "cross-examine witnesses, research case law and appear for hearings. Enrolled advocate with five "
    "years of courtroom practice.",
    "Long-haul truck driver for interstate freight. Drive a heavy goods vehicle on night routes, inspect "
    "the vehicle before each trip, secure loads, log driving hours and deliver on schedule. Heavy "
    "vehicle licence required.",
]

HEADING = re.compile(r"^##\s+(.+?)\s*$")


# ---------------------------------------------------------------- cards

@dataclass
class Card:
    id: str
    title: str
    type: str
    meta: str
    body: str

    def embed_text(self) -> str:
        return f"{self.title}. {self.body}".strip()


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60].strip("-") or "card"


def parse_cards(md: str) -> list[Card]:
    """Split on '## ' headings. Text before the first heading is ignored.
    A first line 'type: role · ...' sets the card type (first word) and meta (whole line)."""
    sections: list[tuple[str, list[str]]] = []
    for line in md.splitlines():
        m = HEADING.match(line)
        if m:
            sections.append((m.group(1).strip(), []))
        elif sections:
            sections[-1][1].append(line)

    cards: list[Card] = []
    seen: dict[str, int] = {}
    for title, lines in sections:
        meta, ctype, body_parts = "", "other", []
        for line in lines:
            s = line.strip()
            if not s:
                continue
            if not meta and s.lower().startswith("type:"):
                meta = s[5:].strip()
                first = re.split(r"\s*[·|,]\s*", meta, maxsplit=1)[0].strip().lower()
                ctype = first or "other"
                continue
            body_parts.append(s.lstrip("#").strip())
        body = re.sub(r"\s+", " ", " ".join(body_parts)).strip()
        if not body:
            continue
        base = slugify(title)
        seen[base] = seen.get(base, 0) + 1
        cid = base if seen[base] == 1 else f"{base}-{seen[base]}"
        cards.append(Card(id=cid, title=title, type=ctype, meta=meta, body=body))
    return cards


def uncarded_files(profile_dir: Path = PROFILE_DIR, cards_path: Path = DEFAULT_CARDS) -> list[str]:
    """Files in profile_dir newer than cards.md (dotfiles skipped): source material not carded yet."""
    cards_path = Path(cards_path)
    if not cards_path.exists():
        return []
    ref = cards_path.stat().st_mtime
    out = []
    for p in sorted(Path(profile_dir).rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.resolve() == cards_path.resolve():
            continue
        if p.stat().st_mtime > ref:
            out.append(str(p.relative_to(profile_dir)))
    return out


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------- embedding + scoring

_MODELS: dict[str, object] = {}


def get_model(cache_dir: Path = DEFAULT_MODEL_DIR):
    key = str(cache_dir)
    if key not in _MODELS:
        from fastembed import TextEmbedding  # imported here so parsing works without the model
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        _MODELS[key] = TextEmbedding(model_name=MODEL_NAME, cache_dir=str(cache_dir))
    return _MODELS[key]


def embed(texts: list[str], cache_dir: Path = DEFAULT_MODEL_DIR) -> np.ndarray:
    vecs = np.array(list(get_model(cache_dir).embed(texts, batch_size=32)), dtype=np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def chunk_jd(text: str, max_words: int = CHUNK_WORDS) -> list[str]:
    words = text.split()
    if not words:
        return []
    chunks = [words[i:i + max_words] for i in range(0, len(words), max_words)]
    if len(chunks) > 1 and len(chunks[-1]) < MIN_TAIL_WORDS:
        chunks[-2].extend(chunks.pop())
    return [" ".join(c) for c in chunks]


def card_scores(card_vecs: np.ndarray, chunk_vecs: np.ndarray) -> np.ndarray:
    """Best cosine per card across the JD's chunks. Shape (n_cards,)."""
    return (card_vecs @ chunk_vecs.T).max(axis=1)


def raw_score(scores: np.ndarray) -> float:
    s = np.sort(np.asarray(scores, dtype=np.float64))[::-1]
    if s.size == 0:
        return 0.0
    rest = s[1:3]
    return float(0.6 * s[0] + 0.4 * (rest.mean() if rest.size else s[0]))


def to_fit_percent(raw: float, calib: dict) -> int:
    low, high = float(calib["low"]), float(calib["high"])
    if high - low < MIN_SPREAD:
        low, high = FALLBACK_CALIB["low"], FALLBACK_CALIB["high"]
    pct = FIT_AT_LOW + (FIT_AT_HIGH - FIT_AT_LOW) * (raw - low) / (high - low)
    return int(round(min(100.0, max(0.0, pct))))


def calibrate(card_vecs: np.ndarray, cache_dir: Path = DEFAULT_MODEL_DIR) -> dict:
    def mean_raw(texts: list[str]) -> float:
        return float(np.mean([raw_score(card_scores(card_vecs, embed(chunk_jd(t), cache_dir))) for t in texts]))

    low, high = mean_raw(ANCHORS_OFF), mean_raw(ANCHORS_ON)
    return {"low": round(low, 4), "high": round(high, 4), "flat": (high - low) < MIN_SPREAD}


def build_index(cards_path: Path = DEFAULT_CARDS, index_dir: Path = DEFAULT_INDEX_DIR,
                cache_dir: Path = DEFAULT_MODEL_DIR) -> dict:
    cards_path, index_dir = Path(cards_path), Path(index_dir)
    cards = parse_cards(cards_path.read_text(encoding="utf-8"))
    if not cards:
        raise ValueError(f"no cards found in {rel(cards_path)} (cards start with '## ')")
    vecs = embed([c.embed_text() for c in cards], cache_dir)
    calib = calibrate(vecs, cache_dir)
    index_dir.mkdir(parents=True, exist_ok=True)
    np.save(index_dir / "vectors.npy", vecs)
    (index_dir / "cards.json").write_text(
        json.dumps([asdict(c) for c in cards], ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {
        "model": MODEL_NAME,
        "dim": int(vecs.shape[1]),
        "n_cards": len(cards),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cards_path": rel(cards_path),
        "cards_sha256": sha256_file(cards_path),
        "calib": calib,
        "fastembed_version": pkg_version("fastembed"),
    }
    (index_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


# ---------------------------------------------------------------- matching

@dataclass
class MatchResult:
    fit_percent: int
    raw: float
    top: list[dict]
    stale: bool
    calib: dict
    model: str = MODEL_NAME

    def to_dict(self) -> dict:
        return asdict(self)


class ProfileBank:
    def __init__(self, cards: list[dict], vecs: np.ndarray, meta: dict, stale: bool,
                 cache_dir: Path = DEFAULT_MODEL_DIR):
        self.cards, self.vecs, self.meta, self.stale, self.cache_dir = cards, vecs, meta, stale, cache_dir

    @classmethod
    def load(cls, index_dir: Path = DEFAULT_INDEX_DIR, cache_dir: Path = DEFAULT_MODEL_DIR,
             cards_path: Path = DEFAULT_CARDS) -> "ProfileBank":
        index_dir = Path(index_dir)
        if not (index_dir / "meta.json").is_file():
            raise FileNotFoundError(
                f"No profile index in {rel(index_dir)}. Run: .venv/bin/python scripts/profile_bank.py build")
        meta = json.loads((index_dir / "meta.json").read_text(encoding="utf-8"))
        cards = json.loads((index_dir / "cards.json").read_text(encoding="utf-8"))
        vecs = np.load(index_dir / "vectors.npy")
        if meta.get("model") != MODEL_NAME or vecs.shape[0] != len(cards):
            raise ValueError("The profile index doesn't match this script. Run: .venv/bin/python scripts/profile_bank.py build")
        cards_path = Path(cards_path)
        stale = cards_path.is_file() and sha256_file(cards_path) != meta.get("cards_sha256")
        return cls(cards, vecs, meta, stale, cache_dir)

    def match(self, jd_text: str, top_k: int = TOP_K) -> MatchResult:
        return self.match_many([jd_text], top_k)[0]

    def match_many(self, jd_texts: list[str], top_k: int = TOP_K) -> list[MatchResult]:
        """Score many JDs in one embedding pass. Raises ValueError naming the first empty JD."""
        chunk_lists = [chunk_jd(t or "") for t in jd_texts]
        for i, cl in enumerate(chunk_lists):
            if not cl:
                raise ValueError(f"job description #{i} is empty")
        flat = [c for cl in chunk_lists for c in cl]
        vecs = embed(flat, self.cache_dir)
        results, i = [], 0
        for cl in chunk_lists:
            scores = card_scores(self.vecs, vecs[i:i + len(cl)])
            i += len(cl)
            raw = raw_score(scores)
            order = np.argsort(-scores)[:top_k]
            top = [{"id": self.cards[j]["id"], "title": self.cards[j]["title"],
                    "type": self.cards[j]["type"], "score": round(float(scores[j]), 3)} for j in order]
            results.append(MatchResult(fit_percent=to_fit_percent(raw, self.meta["calib"]),
                                       raw=round(raw, 4), top=top, stale=self.stale,
                                       calib=self.meta["calib"]))
        return results


# ---------------------------------------------------------------- CLI

def rel(p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(ROOT))
    except ValueError:
        return str(p)


def read_jd(arg: str) -> str:
    if arg == "-":
        return sys.stdin.read()
    try:
        p = Path(arg)
        if len(arg) < 1024 and p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return arg


def _cmd_build(a) -> int:
    cards_path, index_dir = Path(a.cards), Path(a.index_dir)
    if not cards_path.is_file():
        print(f"No cards file at {rel(cards_path)}. Write cards under '## ' headings first.", file=sys.stderr)
        return 1
    try:
        meta = build_index(cards_path, index_dir)
    except ValueError as e:
        print(f"Build failed: {e}", file=sys.stderr)
        return 1
    c = meta["calib"]
    print(f"Built {meta['n_cards']} cards from {rel(cards_path)}")
    print(f"Index: {rel(index_dir)} (model {MODEL_NAME}, calibration low {c['low']:.3f}, high {c['high']:.3f})")
    if c["flat"]:
        print("WARNING: calibration spread is under 0.03, so the fallback 0.50/0.80 is used. The cards may be too thin.",
              file=sys.stderr)
    newer = uncarded_files(cards_path.parent, cards_path)
    if newer:
        print(f"WARNING: these files in {rel(cards_path.parent)} are newer than cards.md and are not carded yet: "
              + ", ".join(newer), file=sys.stderr)
    return 0


def _cmd_match(a) -> int:
    jd = read_jd(a.jd)
    if not jd.strip():
        print("The job description is empty.", file=sys.stderr)
        return 1
    try:
        bank = ProfileBank.load(Path(a.index_dir), cards_path=Path(a.cards))
    except (FileNotFoundError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 1
    if bank.stale:
        print("WARNING: cards.md changed since the index was built. Run: .venv/bin/python scripts/profile_bank.py build",
              file=sys.stderr)
    if len(jd.split()) < SHORT_JD_WORDS:
        print(f"WARNING: the job description has under {SHORT_JD_WORDS} words, so the fit % is unreliable.",
              file=sys.stderr)
    r = bank.match(jd, top_k=a.top)
    if a.json:
        print(json.dumps(r.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print(f"Fit {r.fit_percent}%   (raw {r.raw:.3f}; index built {bank.meta['built_at']})")
    for i, c in enumerate(r.top, 1):
        print(f"{i:>2}. {c['score']:.3f}  {c['type']:<10} {c['title']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ApplyBot profile bank: build the card index, match a job description.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="parse cards.md and embed every card")
    b.add_argument("--cards", default=str(DEFAULT_CARDS))
    b.add_argument("--index-dir", default=str(DEFAULT_INDEX_DIR))
    m = sub.add_parser("match", help="score a job description against the cards")
    m.add_argument("jd", help='file path, "-" for stdin, or the text itself')
    m.add_argument("--top", type=int, default=TOP_K)
    m.add_argument("--json", action="store_true", help="print the result as JSON")
    m.add_argument("--index-dir", default=str(DEFAULT_INDEX_DIR))
    m.add_argument("--cards", default=str(DEFAULT_CARDS), help="only used to warn when the index is stale")
    a = ap.parse_args(argv)
    return _cmd_build(a) if a.cmd == "build" else _cmd_match(a)


if __name__ == "__main__":
    sys.exit(main())
