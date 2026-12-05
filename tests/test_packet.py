import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pptx import Presentation
from pypdf import PdfReader

import packet

FIX = Path(__file__).parent / "fixtures" / "packet_sample"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "packet.py"
FOOTER = "Unofficial concept by Sathwik. Not affiliated with Kettlewick."
CORE14 = {"Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique", "Times-Roman",
          "Times-Bold", "Times-Italic", "Times-BoldItalic", "Courier", "Courier-Bold", "Courier-Oblique",
          "Courier-BoldOblique", "Symbol", "ZapfDingbats"}
FILLER = ("Clear onboarding copy lifts week one activation for small sellers on mobile, "
          "and a simple checklist keeps new teams moving without a sales call. ")


@pytest.fixture
def pkt(tmp_path):
    d = tmp_path / "pkt"
    shutil.copytree(FIX, d)
    return d


def load(d, name):
    return json.loads((d / name).read_text(encoding="utf-8"))


def save(d, name, obj):
    (d / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def build(d, tmp_path):
    return packet.build_packet(d, packet.load_config(), tmp_path / "runs.jsonl")


def squash(s):
    return "".join(s.split())


def fill(n):
    s = (FILLER * 10)[:n]
    return s[:-1] + "." if s.endswith(" ") else s


def pptx_texts(path):
    prs = Presentation(str(path))
    return prs, [[sh.text_frame.text for sh in sl.shapes if sh.has_text_frame] for sl in prs.slides]


# ---------- outputs, slides, pages, footer ----------

def test_build_writes_all_outputs(pkt, tmp_path):
    build(pkt, tmp_path)
    for n in ("deck.pptx", "deck.pdf", "outreach.md", "result.json"):
        assert (pkt / n).is_file(), n


def test_pptx_has_5_slides_16x9_and_footer_on_each(pkt, tmp_path):
    build(pkt, tmp_path)
    prs, per_slide = pptx_texts(pkt / "deck.pptx")
    assert len(prs.slides) == 5
    assert prs.slide_width * 9 == prs.slide_height * 16
    for i, texts in enumerate(per_slide, 1):
        assert FOOTER in texts, f"slide {i} has no footer"


def test_pdf_has_5_pages_footer_on_each_and_embedded_font(pkt, tmp_path):
    build(pkt, tmp_path)
    reader = PdfReader(str(pkt / "deck.pdf"))
    assert len(reader.pages) == 5
    for i, page in enumerate(reader.pages, 1):
        assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) == (960, 540)
        assert squash(FOOTER) in squash(page.extract_text()), f"page {i} has no footer"
        fonts = page["/Resources"]["/Font"]
        bases = {str(fonts[k].get_object()["/BaseFont"]).lstrip("/").split("+")[-1] for k in fonts}
        assert bases and not (bases & CORE14), bases


def test_special_characters_in_both_files(pkt, tmp_path):
    build(pkt, tmp_path)
    pdf_text = "".join(p.extract_text() for p in PdfReader(str(pkt / "deck.pdf")).pages)
    _, per_slide = pptx_texts(pkt / "deck.pptx")
    pptx_text = "".join("".join(t) for t in per_slide)
    for ch in "₹→’–":
        assert ch in pptx_text, f"{ch!r} missing in PPTX"
        assert ch in pdf_text, f"{ch!r} missing in PDF"


def test_max_length_content_fits(pkt, tmp_path):
    deck = load(pkt, "deck.json")
    deck["company"] = fill(60)
    deck["role"] = fill(80)
    deck["slides"] = {
        "cover": {"title": fill(60).title(), "subtitle": fill(120)},
        "noticed": {"title": fill(60).title(), "bullets": [fill(110)] * 4,
                    "sources": [{"label": fill(40), "url": "https://example.com/a",
                                 "date": "undated, read 2026-12-05"}] * 3},
        "why_it_matters": {"title": fill(60).title(), "bullets": [fill(110)] * 4},
        "idea": {"title": fill(60).title(), "steps": [fill(90)] * 4,
                 "not_building": [fill(90)] * 2, "to_verify": [fill(90)] * 2},
        "why_me": {"title": fill(60).title(), "proof": [fill(110)] * 4, "ask": fill(120)},
    }
    save(pkt, "deck.json", deck)
    build(pkt, tmp_path)  # raises packet.LayoutOverflow if anything doesn't fit
    assert len(PdfReader(str(pkt / "deck.pdf")).pages) == 5


def test_fitter_raises_when_text_cannot_fit():
    spec = packet.TextSpec("t", packet.Box(0, 0, 100, 20), ["word " * 200], 18, 14)
    with pytest.raises(packet.LayoutOverflow):
        packet.fit(spec, packet.load_metrics())


# ---------- validation ----------

def test_limit_violations_are_all_reported(pkt):
    deck, out, score = load(pkt, "deck.json"), load(pkt, "outreach.json"), load(pkt, "score.json")
    deck["slides"]["noticed"]["title"] = "x" * 61
    deck["slides"]["why_it_matters"]["bullets"] = ["Short point."] * 5
    deck["slides"]["idea"]["steps"] = ["y" * 91, "Step two.", "Step three."]
    out["email_b"]["body"] = " ".join(["word"] * 121)
    out["linkedin_b"] = "z" * 301
    out["email_a"] = None  # linkedin_a stays filled: pairing problem
    score["parts"]["fit"]["points"] = 31
    score["parts"]["timing"]["points"] = -1
    save(pkt, "deck.json", deck)
    save(pkt, "outreach.json", out)
    save(pkt, "score.json", score)

    _, problems, _ = packet.validate_packet(pkt, packet.load_config())
    joined = "\n".join(problems)
    for expected in (
        "slides.noticed.title: 61 characters, limit 60",
        "slides.why_it_matters.bullets: 5 items, allowed 2–4",
        "slides.idea.steps[0]: 91 characters, limit 90",
        "email_b.body: 121 words, limit 120",
        "linkedin_b: 301 characters, limit 300",
        "email_a/linkedin_a",
        "parts.fit.points: 31 is outside 0–30",
        "parts.timing.points: -1 is outside 0–10",
    ):
        assert expected in joined, expected

    r = subprocess.run([sys.executable, str(SCRIPT), "validate", str(pkt)], capture_output=True, text=True)
    assert r.returncode == 1
    assert "linkedin_b" in r.stderr and "parts.fit.points" in r.stderr
    assert not (pkt / "deck.pdf").exists()


def test_build_refuses_invalid_packet(pkt, tmp_path):
    out = load(pkt, "outreach.json")
    out["linkedin_b"] = "z" * 301
    save(pkt, "outreach.json", out)
    with pytest.raises(packet.PacketInvalid):
        build(pkt, tmp_path)
    assert not (pkt / "deck.pptx").exists()
    assert not (tmp_path / "runs.jsonl").exists()


def test_missing_file_and_bad_json(pkt):
    (pkt / "score.json").unlink()
    (pkt / "check.json").write_text("{not json", encoding="utf-8")
    _, problems, _ = packet.validate_packet(pkt, packet.load_config())
    assert "score.json: file is missing" in problems
    assert any(p.startswith("check.json: not valid JSON") for p in problems)


def test_more_than_two_contacts(pkt):
    out = load(pkt, "outreach.json")
    third = dict(out["contacts"][1], order=2, name="Third Person")
    out["contacts"].append(third)
    save(pkt, "outreach.json", out)
    _, problems, _ = packet.validate_packet(pkt, packet.load_config())
    joined = "\n".join(problems)
    assert "3 contacts, at most 2" in joined
    assert "order values must be unique" in joined


def test_missing_glyph_is_a_problem(pkt):
    deck = load(pkt, "deck.json")
    deck["slides"]["cover"]["subtitle"] = "Ships to \U0001F680 users"
    save(pkt, "deck.json", deck)
    _, problems, _ = packet.validate_packet(pkt, packet.load_config())
    assert any("U+1F680" in p for p in problems)


def test_radar_packet_without_role_email(pkt, tmp_path):
    out = load(pkt, "outreach.json")
    out["email_a"] = None
    out["linkedin_a"] = None
    save(pkt, "outreach.json", out)
    build(pkt, tmp_path)
    md = (pkt / "outreach.md").read_text(encoding="utf-8")
    assert md.count("Not used (no opening).") == 2
    assert md.count("```text") == 2


# ---------- score and band ----------

@pytest.mark.parametrize("passed,clarity,expected", [
    (True, 5, 10), (True, 4, 10), (True, 3, 5), (True, 2, 0), (True, 1, 0), (False, 5, 0), (False, 3, 0)])
def test_packet_quality(passed, clarity, expected):
    assert packet.packet_quality({"passed": passed, "first_glance_clarity": clarity, "issues": []}) == expected


def test_packet_quality_pending():
    assert packet.packet_quality(None) is None


@pytest.mark.parametrize("total,band", [(100, "High"), (70, "High"), (69, "Medium"), (50, "Medium"), (49, "Low"), (0, "Low")])
def test_band(total, band):
    assert packet.band(total) == band


def test_fixture_score_is_78_high(pkt, tmp_path):
    res = build(pkt, tmp_path)
    rc = res["reply_chance"]
    assert rc["parts"] == {"fit": 24, "problem_found": 15, "your_edge": 11, "reachable": 12, "timing": 6,
                           "packet_quality": 10}
    assert (rc["total"], rc["band"], rc["quality_status"], rc["band_provisional"]) == (78, "High", "scored", False)
    assert load(pkt, "result.json")["reply_chance"]["total"] == 78


def test_pending_without_check(pkt, tmp_path):
    (pkt / "check.json").unlink()
    rc = build(pkt, tmp_path)["reply_chance"]
    assert rc["parts"]["packet_quality"] is None
    assert (rc["total"], rc["band"], rc["quality_status"], rc["band_provisional"]) == (68, "Medium", "pending", True)


def test_failed_check_scores_zero_and_shows_must_fix(pkt, tmp_path):
    save(pkt, "check.json", {"passed": False, "first_glance_clarity": 5, "issues": [
        {"severity": "must_fix", "where": "deck.json slides.noticed.bullets[0]", "problem": "Step count not on the page.",
         "fix": "Remove the number."}]})
    res = build(pkt, tmp_path)
    assert res["reply_chance"]["parts"]["packet_quality"] == 0
    assert res["reply_chance"]["total"] == 68
    assert res["check"] == "failed"
    assert "## Must fix before sending" in (pkt / "outreach.md").read_text(encoding="utf-8")


# ---------- outreach.md and run log ----------

def test_outreach_md_is_copy_ready(pkt, tmp_path):
    build(pkt, tmp_path)
    cfg = packet.load_config()
    md = (pkt / "outreach.md").read_text(encoding="utf-8")
    out = load(pkt, "outreach.json")
    for needle in (out["email_a"]["subject"], out["email_b"]["subject"], out["linkedin_a"], out["linkedin_b"],
                   cfg["signature"]["name"], cfg["signature"]["portfolio"], cfg["signature"]["linkedin"],
                   "Attach `deck.pdf`", "Meera Iyer", "meera@example.com (published)", "none found, use LinkedIn",
                   "78/100, High"):
        assert needle in md, needle
    assert md.count("```text") == 4


def test_runs_log_has_ids_and_categories_only(pkt, tmp_path):
    build(pkt, tmp_path)
    lines = (tmp_path / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    ev = json.loads(lines[0])
    assert ev["event"] == "packet_built"
    assert set(ev) <= packet.EVENT_KEYS
    assert len(ev["packet_id"]) == 12
    for banned in ("Kettlewick", "Meera", "Arjun", "@", "example.com", "Associate"):
        assert banned not in lines[0], banned


def test_cli_build_exit_zero(pkt, tmp_path):
    r = subprocess.run([sys.executable, str(SCRIPT), "build", str(pkt), "--runs-log", str(tmp_path / "runs.jsonl")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "Reply chance 78/100 High" in r.stdout


def test_cli_bad_folder_exit_two(tmp_path):
    r = subprocess.run([sys.executable, str(SCRIPT), "validate", str(tmp_path / "nope")], capture_output=True, text=True)
    assert r.returncode == 2
