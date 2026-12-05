"""Phase 3: market backdrop from logged index maps; expiry-week note; the `daily` routine."""
import json
import os
import time

from gemini_tradingagents import gexmap, maps, market, playbook


def log_for(sym, session, cells, spot=100.0, atr=2.0):
    f = gexmap.features(cells, spot, session, atr, hold_days=10)
    return {"symbol": sym, "session": session, "spot": spot, "atr": atr, "cells": cells, "features": f}


SHORT = [{"kind": "GEX", "strike": 100, "expiry": "2026-12-18", "value_k": -900},
         {"kind": "GEX", "strike": 104, "expiry": "2026-12-18", "value_k": 700}]
LONG = [{"kind": "GEX", "strike": 100, "expiry": "2026-12-18", "value_k": 900},
        {"kind": "GEX", "strike": 98, "expiry": "2026-12-18", "value_k": 600},
        {"kind": "VEX", "strike": 100, "expiry": "2026-12-18", "value_k": 500}]


def write(tmp, sym, session, cells):
    d = maps.map_dir(tmp, sym)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.json").write_text(json.dumps(log_for(sym, session, cells)), encoding="utf-8")


def test_backdrop_label_and_long_trade_warning(tmp_path):
    write(tmp_path, "SPX", "2026-11-30", SHORT)
    write(tmp_path, "QQQ", "2026-11-30", LONG)
    b = market.backdrop(tmp_path, "2026-12-01")
    assert b["label"] == "mixed" and [x["regime"] for x in b["indexes"]] == ["short gamma", "long gamma"]
    t = market.text(b)
    assert "SPX (2026-11-30, spot 100): **short gamma**" in t and "floor none" in t and "market label: **mixed**" in t
    r = market.apply({"side": "long", "warnings": [], "warning_codes": []}, b)
    assert r["warning_codes"] == ["market_short_gamma"] and "SPX short gamma" in r["warnings"][0]
    assert market.apply({"side": "short", "warning_codes": []}, b)["warning_codes"] == []
    assert playbook.labels({"available": True, "market": "mixed"}, {})["market"] == "mixed"


def test_backdrop_ignores_stale_and_future_maps(tmp_path):
    write(tmp_path, "SPX", "2026-11-20", SHORT)
    write(tmp_path, "QQQ", "2026-12-05", LONG)
    b = market.backdrop(tmp_path, "2026-12-01")
    assert b["label"] == "n/a" and b["missing"] == ["SPX", "QQQ"]


def test_expiry_week_note():
    f = gexmap.features([{"kind": "GEX", "strike": 101, "expiry": "2026-12-04", "value_k": 900},
                         {"kind": "VEX", "strike": 101, "expiry": "2026-12-04", "value_k": 900}], 100.0, "2026-11-30", 2.0, hold_days=10)
    notes = playbook.expiry_week(f)
    assert notes == ["into 2026-12-04 (4 sessions): drift toward the King 101; the pull ends after that expiry"]
    assert "- expiry week: into 2026-12-04" in playbook.text(playbook.structure(f, {"vix": {"state": "falling"}}), [])


def test_daily_maps_fresh_pairs_skips_stale_and_runs_watch(tmp_path):
    for name in ("qqq-gex.webp", "qqq-vex.webp", "spx-gex.png", "spx-vex.png", "aapl-gex.webp"):
        (tmp_path / name).write_bytes(b"x")
    old = time.time() - 2 * 86400
    os.utime(tmp_path / "spx-gex.png", (old, old))
    assert set(maps.find_pairs(tmp_path)) == {"QQQ", "SPX"}            # aapl has no -vex file
    calls = []

    def fake_run(llm, sym, files, as_of, out_dir):
        calls.append((sym, as_of))
        write(tmp_path, sym, "2026-12-01", LONG)
        return "", {"symbol": sym, "ok": True, "use": True, "warnings": [], "changes": ["vs the map of 2026-11-30", "  660: GROWING"],
                    "summary": market.summarize(log_for(sym, "2026-12-01", LONG)), "expiry_week": [], "log": "x.md"}

    class L:
        class usage:
            rows = []
    said = []
    out = maps.daily(L(), "2026-12-01", tmp_path, run=fake_run, watch_fn=lambda d: "WATCH OK", progress=said.append)
    assert calls == [("QQQ", "2026-12-01 16:00 ET")]
    assert said[0].startswith("Reading 1 map pair(s), up to 4 at a time: QQQ") and said[1].startswith("  QQQ: read in ")
    assert "## SPX: SKIPPED, spx-gex.png not updated" in out and "## QQQ: long gamma · King 100" in out
    assert "660: GROWING" in out and "## Market backdrop" in out and out.rstrip().endswith("WATCH OK")


def test_find_pairs_prefers_the_heatmaps_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GD_HEATMAP_DIR", raising=False)
    h = tmp_path / "heatmaps"
    h.mkdir()
    for d, sym in ((tmp_path, "spx"), (tmp_path, "aapl"), (h, "aapl"), (h, "qqq")):
        (d / f"{sym}-gex.webp").write_bytes(b"x")
        (d / f"{sym}-vex.webp").write_bytes(b"x")
    pairs = maps.find_pairs(tmp_path)
    assert set(pairs) == {"SPX", "AAPL", "QQQ"} and "heatmaps" in pairs["AAPL"][0] and "heatmaps" not in pairs["SPX"][0]
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "nvda-gex.png").write_bytes(b"x")
    (other / "nvda-vex.png").write_bytes(b"x")
    monkeypatch.setenv("GD_HEATMAP_DIR", str(other))
    assert set(maps.find_pairs(tmp_path)) == {"SPX", "AAPL", "NVDA"}


def test_daily_says_why_a_map_was_not_read(tmp_path):
    for name in ("googl-gex.webp", "googl-vex.webp"):
        (tmp_path / name).write_bytes(b"x")

    def fake_run(llm, sym, files, as_of, out_dir):
        return "", {"symbol": sym, "ok": False, "reason": "failed on image 1: not used: 503 overloaded"}

    class L:
        class usage:
            rows = []
    said = []
    out = maps.daily(L(), "2026-12-04", tmp_path, run=fake_run, watch_fn=lambda d: "", progress=said.append)
    assert "  GOOGL: not read (failed on image 1: not used: 503 overloaded) in " in said[1]
    assert "## GOOGL: map not read (failed on image 1: not used: 503 overloaded); retry this one with: " \
           "gemini-tradingagents map GOOGL --gex <gex file> --gex <vex file> --gex-asof \"2026-12-04 16:00 ET\"" in out
