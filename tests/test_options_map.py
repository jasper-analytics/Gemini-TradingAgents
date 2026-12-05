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
    r = options_map.check({**READ, "as_of_on_map": "2026-11-24 21:00"}, "TEST", 120.0, now=NOW)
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

    def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
        self.calls.append((role, prompt, images))
        if role == "GEX/VEX reader":
            return json.dumps({"map": {"kind": "GEX"}, "cells": [], **self.read})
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
    import csv
    rows = list(csv.DictReader(open(os.path.join(out, "journal.csv"), encoding="utf-8")))
    assert rows[0]["gex_map"] == "used" and rows[0]["exit_mode"] == "target"


def test_stale_screenshot_never_reaches_judge(monkeypatch, tmp_path):
    _patch(monkeypatch, {})
    llm = MapLLM({**READ, "as_of_on_map": None}, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path, age_hours=120)], "notes": [], "as_of": None})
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


# Real Skylit AAPL maps, Nov 27 2026 12:59:59 PM ET (spot 358.54), strikes 345-375 copied by hand.
EXP = ["2026-11-30", "2026-12-02", "2026-12-04", "2026-12-07", "2026-12-09"]
GEX_ROWS = {375: [17.1, -26.5, -1550.3, -1.9, 0.5], 372.5: [-15.5, 27.0, -358.8, -16.2, 0.0],
            370: [145.7, 104.0, 5437.8, 32.4, 19.8], 367.5: [-175.5, -254.5, -3955.0, 7299.7, 1.0],
            365: [-1514.0, -406.7, 9923.6, -25.2, 2.0], 362.5: [-1099.9, -188.1, 15.7, 2.3, 12.3],
            360: [-2128.0, 459.1, 4069.4, -455.2, 91.5], 357.5: [-1313.4, -121.9, 729.0, 31.5, 23.7],
            355: [1191.0, -1477.9, -239.1, -174.8, -2.0], 352.5: [1615.7, 484.0, 71.5, -85.1, 31.8],
            350: [-524.9, 4660.4, 6560.1, 17.2, 24.9], 347.5: [629.4, -11.7, 216.8, 8.0, -6.2],
            345: [-348.6, 5670.4, 781.6, -13.1, -3.2]}
VEX_ROWS = {370: [10104.6, 6720.4, 332345.1, 2136.5, 1163.6], 367.5: [-10046.0, -13063.6, -186168.7, 353261.2, 41.8],
            365: [-64542.3, -14526.2, 318651.8, -963.5, 69.4], 360: [-32291.9, 3936.1, 30228.7, -3741.8, 395.8],
            350: [29873.7, -161578.9, -228417.2, -599.0, -867.4], 345: [18868.7, -280289.8, -46832.4, 838.0, 155.6]}


def _cells(kind, rows):
    return [{"kind": kind, "expiry": e, "strike": k, "value_k": v} for k, vs in rows.items() for e, v in zip(EXP, vs) if v]


SKYLIT = {"maps": [{"kind": "GEX", "ticker": "AAPL", "as_of": "Nov 27, 12:59:59 PM ET", "spot": 358.54, "expiries": EXP,
                    "starred": {"expiry": "2026-12-04", "strike": 365, "value_k": 9923.6}},
                   {"kind": "VEX", "ticker": "AAPL", "as_of": "2026-11-27T12:59:59-05:00", "spot": 358.54, "expiries": EXP,
                    "starred": {"expiry": "2026-12-07", "strike": 367.5, "value_k": 353261.2}}],
          "cells": _cells("GEX", GEX_ROWS) + _cells("VEX", VEX_ROWS), "gamma_regime": "unclear", "read_confidence": "high"}
MON_SGT_0117 = datetime(2026, 11, 29, 17, 17, tzinfo=timezone.utc)


def test_skylit_levels_computed_in_python():
    r = options_map.check(SKYLIT, "AAPL", 358.54, now=MON_SGT_0117, last_bar_date="2026-11-27")
    assert r["use"] and r["session"] == "2026-11-27" and r["as_of_source"] == "printed on the map"
    g = r["computed"]["GEX"]
    assert g["pos_above"][0] == 365 and abs(g["pos_above"][1] - 7979.7) < 0.05      # 365 net across 5 expiries
    assert g["pos_below"][0] == 350 and abs(g["pos_below"][1] - 10737.7) < 0.05
    assert g["neg_above"][0] == 375 and g["neg_below"][0] == 355
    assert abs(g["near_spot_k"] - (-574.8)) < 0.05 and r["gamma_regime"] == "negative"   # 355-362.5 net negative
    assert g["king"] == {"expiry": "2026-12-04", "strike": 365.0, "value_k": 9923.6}
    assert r["computed"]["VEX"]["king"]["strike"] == 367.5
    assert not any("starred" in w for w in r["warnings"])                             # star matches the copy
    t = options_map.as_text({**r, "model": "m"})
    assert "above spot 365 (+7.98M)" in t and "below spot 350 (+10.74M)" in t and "after 2026-12-09" in t


def test_skylit_friday_map_stale_once_monday_trades():
    r = options_map.check(SKYLIT, "AAPL", 358.54, now=MON_SGT_0117 + timedelta(hours=20), last_bar_date="2026-11-30")
    assert not r["use"] and any("2026-11-27 session" in w for w in r["warnings"])


def test_skylit_incomplete_copy_is_flagged():
    cut = {**SKYLIT, "cells": [c for c in SKYLIT["cells"] if not (c["kind"] == "GEX" and c["strike"] == 365 and c["expiry"] == "2026-12-04")]}
    r = options_map.check(cut, "AAPL", 358.54, now=MON_SGT_0117, last_bar_date="2026-11-27")
    assert r["read_confidence"] == "low" and any("starred cell" in w for w in r["warnings"])


def test_et_timestamp_without_year():
    t = options_map._parse_time("Nov 27, 12:59:59 PM ET", now=MON_SGT_0117)
    assert t.astimezone(timezone.utc) == datetime(2026, 11, 27, 17, 59, 59, tzinfo=timezone.utc)


def test_empty_read_is_not_used(monkeypatch, tmp_path):
    """What happened on the first real run: one map label, no numbers. It must not reach Neon or the judge."""
    _patch(monkeypatch, {})
    empty = {"map": {"kind": "GEX"}, "cells": [], "gamma_regime": "unclear", "read_confidence": "high"}
    llm = MapLLM(empty, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    out = _tmp()
    r = desk.run(llm, "TEST", out, gex={"paths": [_png(tmp_path)], "notes": [], "as_of": None})
    assert not r["options_map"]["use"] and "no numbers" in r["options_stage"]["status"]
    assert all("OPTIONS POSITIONING" not in c[1] for c in llm.calls if c[0] != "GEX/VEX reader")
    assert any(f.endswith("-gex-read.json") for f in os.listdir(out))          # raw answer kept for checking


def test_one_reader_call_per_image_and_notes_need_none(monkeypatch, tmp_path):
    _patch(monkeypatch, {})
    gex_part = {"map": {**SKYLIT["maps"][0]}, "cells": _cells("GEX", GEX_ROWS), "gamma_regime": "unclear", "read_confidence": "high"}
    vex_part = {"map": {**SKYLIT["maps"][1]}, "cells": _cells("VEX", VEX_ROWS), "gamma_regime": "unclear", "read_confidence": "medium"}
    merged = options_map._merge([gex_part, vex_part])
    assert [m["kind"] for m in merged["maps"]] == ["GEX", "VEX"] and merged["read_confidence"] == "medium"
    assert len(merged["cells"]) == len(gex_part["cells"]) + len(vex_part["cells"])
    llm = MapLLM({}, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    p2 = tmp_path / "vex.png"
    p2.write_bytes(b"\x89PNG other")
    desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path), str(p2)], "notes": ["watch 365"], "as_of": None})
    reader = [c for c in llm.calls if c[0] == "GEX/VEX reader"]
    assert len(reader) == 2 and all(len(c[2]) == 1 for c in reader)            # one image per call, notes not sent
    r = options_map.check({"maps": [], "cells": [], "gamma_regime": "unclear", "read_confidence": "high",
                           "user_notes": "call wall 365", "images": 0}, "AAPL", 358.54, now=MON_SGT_0117)
    assert r["use"] and "call wall 365" in options_map.as_text(r)               # notes alone are passed on verbatim


def test_ticker_labels_match():
    assert options_map._norm_ticker("MSFT US EQUITY") == "MSFT" and options_map._norm_ticker("$msft") == "MSFT"
    assert options_map._norm_ticker("MSFT.US") == "MSFT" and options_map._norm_ticker("SPX") == "SPX"
    read = {"maps": [{"kind": "VEX", "ticker": "MSFT US EQUITY", "as_of": "2026-11-27T12:59:59-05:00", "spot": 492.85}],
            "cells": [{"kind": "VEX", "expiry": "2026-12-18", "strike": 520, "value_k": 405050}],
            "gamma_regime": "unclear", "read_confidence": "high"}
    r = options_map.check(read, "MSFT", 492.85, now=MON_SGT_0117, last_bar_date="2026-11-27")
    assert not any("map is for" in w for w in r["warnings"])


def test_empty_gex_map_is_flagged_when_vex_has_numbers():
    """MSFT 2026-11-30: the GEX read returned no cells but the run said 'used' because VEX had numbers."""
    read = {"maps": [{"kind": "GEX", "ticker": "MSFT"}, {"kind": "VEX", "ticker": "MSFT", "as_of": "2026-11-27T12:59:59-05:00"}],
            "cells": [{"kind": "VEX", "expiry": "2026-12-18", "strike": 520, "value_k": 405050}],
            "gamma_regime": "unclear", "read_confidence": "high", "images": 2}
    r = options_map.check(read, "MSFT", 492.85, now=MON_SGT_0117, last_bar_date="2026-11-27")
    assert r["use"] and any(w.startswith("GEX map: no numbers were read") for w in r["warnings"])


def test_empty_read_gets_one_retry(monkeypatch, tmp_path):
    _patch(monkeypatch, {})

    class RetryLLM(MapLLM):
        def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
            self.calls.append((role, prompt, images))
            if role == "GEX/VEX reader":
                return json.dumps({"map": {"kind": "GEX"}, "cells": [], "gamma_regime": "unclear", "read_confidence": "high"})
            if role == "GEX/VEX reader (retry)":
                return json.dumps({"map": {"kind": "GEX", "as_of": None}, "gamma_regime": "unclear", "read_confidence": "high",
                                   "cells": [{"kind": "GEX", "expiry": "2026-01-30", "strike": 125, "value_k": 900}]})
            return super().ask(role, model, system, prompt, json_mode, schema, images, max_output_tokens)
    llm = RetryLLM({}, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path)], "notes": [], "as_of": None})
    assert [c[0] for c in llm.calls][:2] == ["GEX/VEX reader", "GEX/VEX reader (retry)"]
    assert r["options_map"]["computed"]["GEX"]["cells"] == 1


def test_norm_ticker_drops_a_price_read_with_it():
    assert options_map._norm_ticker("NVDA  138.81") == "NVDA"
    assert options_map._norm_ticker("GOOGL $285.39 -6.32 (-2.17%)") == "GOOGL"
    assert options_map._norm_ticker("BRK.B") == "BRK.B"
