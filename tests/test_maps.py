"""Phase 2: `map` logs daily maps and compares them on expiries still open."""
import json

from gemini_tradingagents import gexmap, maps, options_map


def cells(day):
    # 100 spot, ATR 2. Day 1: +GEX 98 (front 2026-12-02 + middle), +GEX 104. Day 2: 98 middle grew, 104 shrank, 102 new
    base = [{"kind": "GEX", "strike": 98, "expiry": "2026-12-02", "value_k": 600},
            {"kind": "GEX", "strike": 98, "expiry": "2026-12-18", "value_k": 400},
            {"kind": "GEX", "strike": 104, "expiry": "2026-12-18", "value_k": 800},
            {"kind": "VEX", "strike": 98, "expiry": "2026-12-18", "value_k": 1000}]
    if day == 1:
        return base
    return [{"kind": "GEX", "strike": 98, "expiry": "2026-12-18", "value_k": 700},
            {"kind": "GEX", "strike": 104, "expiry": "2026-12-18", "value_k": 400},
            {"kind": "GEX", "strike": 102, "expiry": "2026-12-18", "value_k": -500},
            {"kind": "VEX", "strike": 98, "expiry": "2026-12-18", "value_k": 1500}]


def log(session, day):
    f = gexmap.features(cells(day), 100.0, session, 2.0, hold_days=10)
    return {"symbol": "QQQ", "session": session, "spot": 100.0, "atr": 2.0, "cells": cells(day), "features": f}


def test_changes_separate_roll_off_from_real_moves():
    out = "\n".join(maps.changes(log("2026-12-01", 1), log("2026-12-03", 2)))
    assert "rolled off since then: 2026-12-02 (600K" in out
    assert "98: GEX 400K -> 700K · GROWING +75%" in out and "VEX change +500K" in out     # roll-off excluded from the base
    assert "104: GEX 800K -> 400K · SHRINKING -50%" in out
    assert "102: GEX 0K -> -500K · NEW significant node" in out
    assert maps.changes(None, log("2026-12-03", 2))[0].startswith("no earlier map")


def test_run_map_logs_compares_and_updates_watch_state(tmp_path, monkeypatch):
    from tests.test_phase1d import bars_seq
    d = maps.map_dir(tmp_path, "QQQ")
    d.mkdir(parents=True)
    (d / "2026-12-01.json").write_text(json.dumps(log("2026-12-01", 1)), encoding="utf-8")
    (tmp_path / "watch").mkdir()
    (tmp_path / "watch" / "QQQ.json").write_text(json.dumps({"symbol": "QQQ", "strategies": []}), encoding="utf-8")
    bars = bars_seq([(99, 100)] * 40)

    def fake_read(llm, sym, last, paths, notes, as_of, last_bar_date=None, atr=None, ranges=None):
        f = gexmap.features(cells(2), last, "2026-12-03", atr, hold_days=10)
        return {"use": True, "session": "2026-12-03", "as_of": "2026-12-03T16:00-05:00", "cells": cells(2), "features": f,
                "warnings": [], "computed": {}, "buckets": {}}, {"status": "ok (used)"}
    monkeypatch.setattr(options_map, "read", fake_read)
    monkeypatch.setattr(options_map, "as_text", lambda r, spot=None: "OPTIONS POSITIONING (test)")

    class L:
        class usage:
            @staticmethod
            def table():
                return "| cost |"
    out = maps.run_map(L(), "qqq", ["a.webp"], out_dir=tmp_path, bars=bars, vix_closes=[20.0] * 25)
    assert "# QQQ map · session 2026-12-03" in out and "vs the map of 2026-12-01" in out and "GROWING" in out
    assert (d / "2026-12-03.json").exists() and (d / "2026-12-03.md").exists()
    st = json.loads((tmp_path / "watch" / "QQQ.json").read_text())
    assert st["map_logged"] == "2026-12-03" and st["read"]["floor"] == 98


def test_cash_index_symbols_map_to_yahoo(monkeypatch):
    from gemini_tradingagents import data
    seen = []
    def fake_get(url):
        seen.append(url)
        return {"chart": {"result": [{"meta": {"shortName": "S&P 500"}, "timestamp": [1764547200],
                                      "indicators": {"quote": [{"open": [1], "high": [2], "low": [0.5], "close": [1.5], "volume": [0]}]}}]}}
    monkeypatch.setattr(data, "_get", fake_get)
    data.daily_bars("spx")
    assert "%5EGSPC" in seen[0]


def test_reader_window_follows_the_active_zone(monkeypatch):
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    assert options_map.window_pct(7344.73, 146.4) == 7.6          # SPX: 120 x 146.4 x sqrt(10) / 7344.73
    assert options_map.window_pct(600.0, 6.0) == 5.0              # floor 5%
    assert options_map.window_pct(100.0, 9.0) == 10.0             # cap 10%
    assert options_map.window_pct(100.0, None) == 10.0
    monkeypatch.setenv("GD_GEX_WINDOW_PCT", "6")
    assert options_map.window_pct(7344.73, 146.4) == 6.0


def test_configuration_text_with_nothing_below():
    f = gexmap.features([{"kind": "GEX", "strike": 104, "expiry": "2026-12-18", "value_k": -800}], 100.0, "2026-12-01", 2.0, hold_days=10)
    line = next(l for l in gexmap.text(f).splitlines() if l.startswith("Configuration"))
    assert line.endswith("none below / -GEX above (nearest significant: above 104)")


def test_failed_read_shows_the_error(tmp_path, monkeypatch):
    from tests.test_phase1d import bars_seq
    monkeypatch.setattr(options_map, "read", lambda *a, **k: (None, {"status": "failed on image 1: not used", "stderr": "timed out"}))
    out = maps.run_map(None, "QQQ", ["a.webp"], out_dir=tmp_path, bars=bars_seq([(99, 100)] * 40), vix_closes=[])
    assert "map not read (failed on image 1" in out and "error: timed out" in out and "GD_GEX_WINDOW_PCT=5" in out


def test_cut_off_answer_is_reread_in_strike_bands(tmp_path, monkeypatch):
    import json as _j
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    monkeypatch.delenv("GD_READER_BANDS", raising=False)
    img = tmp_path / "qqq-gex.png"
    img.write_bytes(b"\x89PNG fake")
    asked = []

    class L:
        def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
            asked.append((role, max_output_tokens))
            if role == "GEX/VEX reader":
                return '{"map": {"kind": "GEX"}, "cells": [{"strike": 600, "expiry": "2026-12-18", "val'   # cut off
            if "(strikes 588.60-611.40" in role:
                return "{broken"                                                       # one band fails, and its retry
            return _j.dumps({"maps": [{"kind": "GEX", "ticker": "QQQ", "as_of": None}], "cells": [
                {"kind": "GEX", "strike": 600, "expiry": "2026-12-18", "value_k": 500},
                {"kind": "GEX", "strike": 600, "expiry": "2026-12-18", "value_k": 500}], "gamma_regime": "positive",
                "read_confidence": "high"})
    r, stage = options_map.read(L(), "QQQ", 600.0, [str(img)], as_of="2026-11-30 16:00 ET", last_bar_date="2026-11-30", atr=9.0)
    roles = [a[0] for a in asked]
    assert roles[0] == "GEX/VEX reader" and len(roles) == 5 and asked[0][1] == 65536
    assert sorted(roles[1:4]) == sorted(["GEX/VEX reader (strikes 565.80-588.60)", "GEX/VEX reader (strikes 588.60-611.40)",
                                         "GEX/VEX reader (strikes 611.40-634.20)"])
    assert roles[4] == "GEX/VEX reader (strikes 588.60-611.40, retry)"
    assert len(r["cells"]) == 1                                   # duplicates across bands dropped
    assert any("read in 3 strike bands; NOT READ: strikes 588.60-611.40" in w for w in r["warnings"])


def test_pin_zone_names_the_expiry_that_carries_it():
    cs = [{"kind": "GEX", "strike": 101, "expiry": "2026-12-02", "value_k": 50},
          {"kind": "GEX", "strike": 101, "expiry": "2026-12-18", "value_k": 5000},
          {"kind": "VEX", "strike": 101, "expiry": "2026-12-18", "value_k": 9000}]
    f = gexmap.features(cs, 100.0, "2026-12-01", 2.0, hold_days=10)
    assert f["pin_zones"][0]["expiry"] == "2026-12-18"



def test_yahoo_row_without_a_close_is_finished_from_meta(monkeypatch):
    from gemini_tradingagents import data
    ts_prev, ts_last = 1796049000, 1796135400            # Nov 30 and Dec 1 2026, 09:30 New York
    def payload(t_meta, px=351.2):
        return {"chart": {"result": [{"meta": {"shortName": "Apple", "regularMarketPrice": px, "regularMarketTime": t_meta},
                                      "timestamp": [ts_prev, ts_last],
                                      "indicators": {"quote": [{"open": [359.05, 350.935], "high": [359.44, 351.72],
                                                                "low": [352.11, 348.45], "close": [354.0, None],
                                                                "volume": [62214900, 38431177]}]}}]}}
    monkeypatch.setattr(data, "_get", lambda url: payload(1796158800))      # Dec 1 16:00 New York: session over
    bars = data.daily_bars("AAPL")
    assert bars[-1][0] == "2026-12-01" and bars[-1][4] == 351.2 and bars[-1][3] == 348.45
    monkeypatch.setattr(data, "_get", lambda url: payload(1796144400))      # Dec 1 12:00 New York: still open
    assert data.daily_bars("AAPL")[-1][0] == "2026-11-30"


def test_bands_cover_the_cropped_strikes_and_thin_bands_count_as_not_read(tmp_path, monkeypatch):
    # QQQ Dec 4: the image showed about 629-679 but bands were cut from the 589-720 window; the middle band came back
    # nearly empty and nothing said so
    import json as _j
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    img = tmp_path / "qqq-gex.png"
    img.write_bytes(b"\x89PNG fake")
    asked = []

    class L:
        def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
            asked.append((role, prompt))
            if role == "GEX/VEX reader":
                return '{"map": {"kind": "GEX"}, "cells": [{"strike": 650, "val'                       # cut off
            lo, hi = [float(x) for x in role.split("strikes ")[1].split(")")[0].split(",")[0].split("-")]
            n = 1 if lo < 635 else int(hi - lo)                       # the lowest band copies a single strike: thin
            cells = [{"kind": "GEX", "strike": round(lo) + i, "expiry": "2026-12-18", "value_k": 100} for i in range(n)]
            return _j.dumps({"maps": [{"kind": "GEX", "ticker": "QQQ", "as_of": None}], "cells": cells,
                             "gamma_regime": "positive", "read_confidence": "high"})
    r, _ = options_map.read(L(), "QQQ", 654.0, [str(img)], as_of="2026-12-04 16:00 ET", last_bar_date="2026-12-04", atr=18.7,
                            ranges=[{"lo": 629.0, "hi": 679.0, "step": 1}])
    assert "629.00" in asked[0][1] and "679.00" in asked[0][1]               # the first read asks for the image's strikes
    bands = [a[0] for a in asked[1:6]]
    assert len(bands) == 5 and bands[0].endswith("(strikes 629.00-639.00)")   # 50 strikes / 12 per band -> 5 bands
    assert asked[6][0].endswith("(strikes 629.00-639.00, retry)") and len(asked) == 7
    assert any("read in 5 strike bands; NOT READ: strikes 629.00-639.00 (copied 1 of about 10 strikes)" in w
               for w in r["warnings"])


def test_a_big_cropped_grid_goes_straight_to_bands(tmp_path, monkeypatch):
    import json as _j
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    img = tmp_path / "qqq-vex.png"
    img.write_bytes(b"\x89PNG fake")
    asked = []

    class L:
        def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
            asked.append(role)
            lo, hi = [float(x) for x in role.split("strikes ")[1].rstrip(")").split("-")]
            return _j.dumps({"maps": [{"kind": "VEX", "ticker": "QQQ", "as_of": None}], "gamma_regime": "positive",
                             "cells": [{"kind": "VEX", "strike": round(lo) + i, "expiry": "2026-12-18", "value_k": 1}
                                       for i in range(int(hi - lo))], "read_confidence": "high"})
    r, _ = options_map.read(L(), "QQQ", 654.0, [str(img)], as_of="2026-12-04 16:00 ET", last_bar_date="2026-12-04", atr=18.7,
                            ranges=[{"lo": 629.0, "hi": 679.0, "step": 1, "cells": 51 * 19}])
    assert all("strikes" in a for a in asked) and len(asked) == 5          # no whole-image read first
    assert any("read in 5 strike bands" in w for w in r["warnings"]) and not any("NOT READ" in w for w in r["warnings"])


def test_a_failed_band_that_succeeds_on_retry_is_used(tmp_path, monkeypatch):
    import json as _j
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    img = tmp_path / "qqq-vex.png"
    img.write_bytes(b"\x89PNG fake")

    class L:
        def ask(self, role, model, system, prompt, json_mode=False, schema=None, images=None, max_output_tokens=None):
            lo, hi = [float(x) for x in role.split("strikes ")[1].split(")")[0].split(",")[0].split("-")]
            if lo > 660 and "retry" not in role:
                return '{"maps": [{"kind": "VEX"}], "cells": [{"strike": 661, "val'          # cut off the first time
            return _j.dumps({"maps": [{"kind": "VEX", "ticker": "QQQ", "as_of": None}], "gamma_regime": "positive",
                             "cells": [{"kind": "VEX", "strike": round(lo) + i, "expiry": "2026-12-18", "value_k": 1}
                                       for i in range(int(hi - lo))], "read_confidence": "high"})
    r, _ = options_map.read(L(), "QQQ", 654.0, [str(img)], as_of="2026-12-04 16:00 ET", last_bar_date="2026-12-04", atr=18.7,
                            ranges=[{"lo": 629.0, "hi": 679.0, "step": 1, "cells": 51 * 19}])
    assert not any("NOT READ" in w for w in r["warnings"]) and any(c["strike"] >= 670 for c in r["cells"])
