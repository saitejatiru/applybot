import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

import profile_bank as pb

FIX = Path(__file__).parent / "fixtures"
CARDS = FIX / "cards_sample.md"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "profile_bank.py"


# ---------- no model needed ----------

def test_parse_sample_cards():
    cards = pb.parse_cards(CARDS.read_text(encoding="utf-8"))
    assert len(cards) == 6
    assert [c.type for c in cards] == ["role", "role", "role", "project", "skills", "background"]
    assert all(c.body for c in cards)
    assert len({c.id for c in cards}) == 6
    assert cards[0].id == "tiffo-ai-support-assistant-for-a-food-delivery-app"
    assert "type:" not in cards[0].body


def test_parse_ignores_preamble_dedupes_and_keeps_h3_text():
    md = (
        "# Title\nintro line\n\n"
        "## Same\ntype: project · x\nbody one\n\n"
        "## Same\nbody two\n### not a card\nmore\n"
    )
    cards = pb.parse_cards(md)
    assert [c.id for c in cards] == ["same", "same-2"]
    assert cards[0].type == "project" and cards[0].body == "body one"
    assert cards[1].type == "other" and cards[1].body == "body two not a card more"


def test_empty_cards_are_skipped():
    assert pb.parse_cards("## Empty\n\n## Full\ntext\n")[0].title == "Full"


def test_uncarded_files(tmp_path):
    cards = tmp_path / "cards.md"
    cards.write_text("## A\nbody\n")
    old = tmp_path / "old.pdf"
    old.write_text("x")
    new = tmp_path / "new.pdf"
    new.write_text("y")
    hidden = tmp_path / ".DS_Store"
    hidden.write_text("z")
    t = time.time()
    os.utime(old, (t - 100, t - 100))
    os.utime(cards, (t - 50, t - 50))
    os.utime(new, (t, t))
    os.utime(hidden, (t, t))
    assert pb.uncarded_files(tmp_path, cards) == ["new.pdf"]


def test_fit_percent_mapping():
    calib = {"low": 0.5, "high": 0.8}
    assert pb.to_fit_percent(0.5, calib) == 10
    assert pb.to_fit_percent(0.8, calib) == 85
    assert pb.to_fit_percent(0.2, calib) == 0
    assert pb.to_fit_percent(0.95, calib) == 100
    flat = {"low": 0.60, "high": 0.61}
    assert pb.to_fit_percent(0.65, flat) == pb.to_fit_percent(0.65, pb.FALLBACK_CALIB)


def test_raw_score_weights():
    assert pb.raw_score(np.array([0.9, 0.7, 0.5, 0.1])) == pytest.approx(0.6 * 0.9 + 0.4 * 0.6)
    assert pb.raw_score(np.array([0.8])) == pytest.approx(0.8)


def test_chunk_merges_short_tail():
    chunks = pb.chunk_jd(" ".join(["w"] * 430), max_words=200)
    assert [len(c.split()) for c in chunks] == [200, 230]
    assert pb.chunk_jd("   ") == []


def test_read_jd_file_text_and_long_text(tmp_path):
    f = tmp_path / "jd.txt"
    f.write_text("hello world", encoding="utf-8")
    assert pb.read_jd(str(f)) == "hello world"
    assert pb.read_jd("plain text jd") == "plain text jd"
    long_text = "word " * 2000
    assert pb.read_jd(long_text) == long_text


# ---------- real model (fictional cards) ----------

@pytest.fixture(scope="module")
def sample_index(tmp_path_factory):
    idx = tmp_path_factory.mktemp("profile_index")
    pb.build_index(CARDS, idx)
    return idx


@pytest.fixture(scope="module")
def sample_bank(sample_index):
    return pb.ProfileBank.load(sample_index, cards_path=CARDS)


@pytest.mark.model
def test_index_files_and_meta(sample_index):
    meta = json.loads((sample_index / "meta.json").read_text())
    assert meta["model"] == pb.MODEL_NAME
    assert meta["n_cards"] == 6 and meta["dim"] == 384
    assert meta["calib"]["high"] > meta["calib"]["low"]
    assert np.load(sample_index / "vectors.npy").shape == (6, 384)


@pytest.mark.model
def test_pm_jd_scores_clearly_higher(sample_bank):
    pm = sample_bank.match((FIX / "jd_pm_sample.txt").read_text(encoding="utf-8"))
    other = sample_bank.match((FIX / "jd_unrelated_sample.txt").read_text(encoding="utf-8"))
    print(f"\npm fit={pm.fit_percent} raw={pm.raw}  unrelated fit={other.fit_percent} raw={other.raw}  calib={sample_bank.meta['calib']}")
    assert pm.fit_percent >= 60
    assert other.fit_percent <= 30
    assert pm.fit_percent - other.fit_percent >= 30
    assert len(pm.top) == 5
    assert pm.top[0]["score"] >= pm.top[-1]["score"]
    assert pm.stale is False


@pytest.mark.model
def test_match_many_matches_single(sample_bank):
    texts = [(FIX / n).read_text(encoding="utf-8") for n in ("jd_pm_sample.txt", "jd_unrelated_sample.txt")]
    many = sample_bank.match_many(texts)
    single = [sample_bank.match(t) for t in texts]
    for a, b in zip(many, single):
        assert a.raw == pytest.approx(b.raw, abs=1e-3)


@pytest.mark.model
def test_stale_index_detected(tmp_path, sample_index):
    cards = tmp_path / "cards.md"
    cards.write_text(CARDS.read_text(encoding="utf-8"), encoding="utf-8")
    assert pb.ProfileBank.load(sample_index, cards_path=cards).stale is False
    cards.write_text(cards.read_text(encoding="utf-8") + "\n## New card\nfresh body\n", encoding="utf-8")
    assert pb.ProfileBank.load(sample_index, cards_path=cards).stale is True


@pytest.mark.model
def test_cli_match_json(sample_index):
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "match", str(FIX / "jd_pm_sample.txt"), "--json",
         "--index-dir", str(sample_index), "--cards", str(CARDS)],
        capture_output=True, text=True, timeout=300,
    )
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert 0 <= data["fit_percent"] <= 100
    assert {"fit_percent", "raw", "top", "stale", "model", "calib"} <= set(data)
    assert {"id", "title", "type", "score"} == set(data["top"][0])


def test_cli_match_without_index_fails_cleanly(tmp_path):
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "match", "some text", "--index-dir", str(tmp_path / "none")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 1
    assert "profile_bank.py build" in r.stderr
