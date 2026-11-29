"""Offline tests for your GEX/VEX heatmap input (--gex / --gex-note)."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from gemini_tradingagents import desk, llm as llm_mod, options_map, score
from gemini_tradingagents.laws import journal
from tests.test_desk import LAWS_OK, PLAN, _patch, _tmp
from gemini_tradingagents.llm import Usage

NOW = datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc)
READ = {"ticker_on_map": "TEST", "as_of_on_map": "2026-11-30 21:00", "spot_on_map": 119.5, "expiries": "all",
        "gamma_regime": "positive", "zero_gamma": 116.0, "call_wall": 125.0, "put_wall": 112.0,
        "largest_positive_gex": [{"price": 125.0, "note": "call wall"}, {"price": 400.0}],
        "largest_negative_gex": [{"price": 110.0}], "vex_bias": "IV down -> dealers buy", "vex_levels": [],
        "user_notes": "0DTE heavy", "read_confidence": "high", "unreadable": []}


def test_fresh_map_is_used_and_far_levels_dropped():
    r = options_map.check(READ, "TEST", 120.0, now=NOW)
    assert r["use"] and r["as_of_source"] == "printed on the map"
    assert [x["price"] for x in r["largest_positive_gex"]] == [125.0]          # 400 is >30% away: misread, dropped
    t = options_map.as_text(r)
    assert "call wall 125" in t and "positive" in t and "0DTE heavy" in t


def test_stale_map_not_used():
    r = options_map.check({**READ, "as_of_on_map": "2026-11-28 21:00"}, "TEST", 120.0, now=NOW)
    assert not r["use"] and any("h old" in w for w in r["warnings"])
    assert options_map.as_text(r) == ""                                        # nothing reaches the prompts


def test_asof_flag_beats_the_map():
    r = options_map.check({**READ, "as_of_on_map": "2026-11-01"}, "TEST", 120.0, as_of_flag="2026-11-30 20:00", now=NOW)
    assert r["use"] and r["as_of_source"] == "--gex-asof"


def test_spot_mismatch_not_used_and_ticker_warning():
    r = options_map.check({**READ, "spot_on_map": 6000.0, "ticker_on_map": "SPX"}, "TEST", 120.0, now=NOW)
    assert not r["use"]
    assert any("spot on map" in w for w in r["warnings"]) and any("SPX" in w for w in r["warnings"])


def test_load_rejects_unknown_and_missing(tmp_path):
    bad = tmp_path / "map.pdf"
    bad.write_bytes(b"x")
    with pytest.raises(SystemExit):
        options_map.load([str(bad)])
    with pytest.raises(SystemExit):
        options_map.load([str(tmp_path / "missing.png")])
    note = tmp_path / "levels.txt"
    note.write_text("call wall 125", encoding="utf-8")
    imgs, text, files, _ = options_map.load([str(note)], ["flip 116"])
    assert imgs == [] and "call wall 125" in text and "flip 116" in text and files == ["levels.txt"]


class MapLLM:
    """Fake model: answers the reader, the brain and the judge; records images and prompts."""
    def __init__(self, read, verdict):
        self.usage, self.read, self.verdict, self.calls = Usage(), read, verdict, []

    def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None):
        self.calls.append((role, prompt, images))
        if role == "GEX/VEX reader":
            return json.dumps(self.read)
        if role == "brain":
            return json.dumps(PLAN)
        return json.dumps(self.verdict)


def _png(tmp_path, age_hours=1):
    p = tmp_path / "gex.png"
    p.write_bytes(b"\x89PNG fake")
    t = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).timestamp()
    os.utime(p, (t, t))
    return str(p)


def test_map_reaches_brain_and_judge(monkeypatch, tmp_path):
    _patch(monkeypatch, {})
    read = {**READ, "as_of_on_map": None, "spot_on_map": None}        # time from the file, spot unknown
    llm = MapLLM(read, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"], **LAWS_OK})
    out = _tmp()
    r = desk.run(llm, "TEST", out, gex={"paths": [_png(tmp_path)], "notes": ["call wall 125"], "as_of": None})
    roles = [c[0] for c in llm.calls]
    assert roles == ["GEX/VEX reader", "brain", "judge"]
    assert llm.calls[0][2][0][0] == "image/png"                          # the screenshot is sent to the reader
    assert "OPTIONS POSITIONING" in llm.calls[1][1] and "OPTIONS POSITIONING" in llm.calls[2][1]
    assert r["options_map"]["use"]
    md = desk.report_md(r, llm.usage.table())
    assert "## Your GEX/VEX input" in md and "ok (used)" in md
    journal(os.path.join(out, "journal.csv"), r)
    assert open(os.path.join(out, "journal.csv"), encoding="utf-8").read().splitlines()[1].endswith(",used")


def test_stale_screenshot_never_reaches_judge(monkeypatch, tmp_path):
    _patch(monkeypatch, {})
    llm = MapLLM({**READ, "as_of_on_map": None}, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path, age_hours=72)], "notes": [], "as_of": None})
    assert not r["options_map"]["use"] and r["options_stage"]["status"].startswith("not used")
    assert all("OPTIONS POSITIONING" not in c[1] for c in llm.calls if c[0] != "GEX/VEX reader")
    assert "NOT passed" in desk.report_md(r, llm.usage.table())


def test_no_map_means_no_reader_call(monkeypatch):
    _patch(monkeypatch, {})
    llm = MapLLM(READ, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp())
    assert [c[0] for c in llm.calls] == ["brain", "judge"] and r["options_stage"] is None


def test_gemini_sends_inline_image(monkeypatch, tmp_path):
    monkeypatch.setenv("GD_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(llm_mod, "CACHE_DIR", tmp_path)
    sent = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode()

    def fake_urlopen(req, timeout=0):
        sent["body"] = json.loads(req.data)
        return Resp()
    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", fake_urlopen)
    g = llm_mod.Gemini(api_key="k")
    g.ask("r", "gemini-4-carbon", "sys", "read it", images=[("image/png", b"abc")])
    parts = sent["body"]["contents"][0]["parts"]
    assert parts[0]["inlineData"] == {"mimeType": "image/png", "data": "YWJj"} and parts[1] == {"text": "read it"}


def test_score_splits_with_and_without_map():
    cs = [{"p": 0.5, "outcome": "win", "resolved_on": None, "gex": True},
          {"p": 0.5, "outcome": "loss", "resolved_on": None, "gex": False}]
    t = score.gex_split(cs)
    assert "yes" in t and "no" in t and "1.00" in t and "0.00" in t
