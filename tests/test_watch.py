"""watch: rerun saved strategies on new prices, check the judge's conditions and GEX levels. No model calls."""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from gemini_tradingagents import desk, stages, watch

SMA_CROSS = '''import pandas as pd
from typing import Dict


class SignalEngine:
    def generate(self, data_map: Dict[str, pd.DataFrame]) -> Dict[str, pd.Series]:
        out = {}
        for code, df in data_map.items():
            close = df["close"]
            out[code] = (close > close.rolling(5).mean()).astype(float)
        return out
'''


def bars_from(closes, start=date(2026, 9, 1)):
    out, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append([d.isoformat(), c, c + 1, c - 1, c, 1e6])
        d += timedelta(days=1)
    return out


def test_runner_uses_the_strategys_own_code(tmp_path):
    pytest.importorskip("pandas")
    f = tmp_path / "X-s1.py"
    f.write_text(SMA_CROSS, encoding="utf-8")
    bars = bars_from([100 - i for i in range(30)] + [75, 80, 85])           # falling, then three up days
    sig = watch.run_strategy(f, "X", bars, py=sys.executable)
    assert len(sig) == 33 and sig[-1][1] == 1.0 and sig[-5][1] == 0.0
    assert watch.side_run(sig)[0] == "long" and watch.side_run(sig)[2] >= 3


def _state(**kw):
    st = {"symbol": "AMZN", "generated": "2026-11-30 10:21 UTC", "final": "NO-GO", "last_close": 100.0, "last_bar": "2026-10-09",
          "atr14": 2.0, "_dir": "/x",
          "strategies": [{"index": 1, "name": "Pullback", "signal_now": "flat", "sharpe": 0.42, "code_file": "AMZN-s1.py"},
                         {"index": 2, "name": "MACD", "signal_now": "long", "sharpe": 0.87, "code_file": "AMZN-s2.py"}],
          "revisit_if": [{"kind": "close_above", "level": 104.0, "note": "clears the 104 GEX wall"},
                         {"kind": "signal", "strategy": 1, "note": "pullback entry"},
                         {"kind": "other", "note": "earnings on Feb 2"}],
          "gex": {"as_of": "2026-11-28T01:59", "levels": {"within 6 weeks": {"pos_above": 110.0, "neg_below": 90.0}}}}
    st.update(kw)
    return st


def fake_run(sides):
    def run(path, sym, bars):
        v = sides[Path(path).name]
        return [[b[0], v] for b in bars]
    return run


def test_check_flags_flip_condition_and_level():
    bars = bars_from([100] * 30 + [101, 103, 105])                              # last bar ~ 2026-10-15
    lines, trig = watch.check(_state(), bars, run=fake_run({"AMZN-s1.py": 1.0, "AMZN-s2.py": 1.0}), today=date(2026, 12, 2))
    txt = "\n".join(lines)
    assert "strategy 1: Pullback (Sharpe 0.42): NEW LONG" in txt and "strategy 2: MACD (Sharpe 0.87): still LONG" in txt
    # strategy 1 has been long for all 33 bars: on, but not fresh, so the judge's condition is not met (AAPL, Dec 2)
    assert "revisit if a close above 104.00: YES" in txt
    assert "revisit if strategy 1 turns on: not yet (on for 33 bars: a full run needs a fresh signal, at most 3 bars old)" in txt
    assert "reminder (not checkable): earnings on Feb 2" in txt
    assert any("strategy 1 turned long" in t for t in trig) and any("close above 104.00" in t for t in trig)
    assert "full run: SUGGESTED" in txt


def test_check_quiet_day_and_weekly_due():
    bars = bars_from([100] * 33)
    quiet = watch.check(_state(), bars, run=fake_run({"AMZN-s1.py": 0.0, "AMZN-s2.py": 0.0}), today=date(2026, 12, 2))
    txt = "\n".join(quiet[0])
    assert quiet[1] == [] and "not yet, 2.0 ATR away" in txt and "full run: not needed today" in txt
    assert "MACD (Sharpe 0.87): flat (was long" in txt and "none reached since the run" in txt
    old = watch.check(_state(), bars, run=fake_run({"AMZN-s1.py": 0.0, "AMZN-s2.py": 0.0}), today=date(2026, 12, 8))
    assert any("8 days old" in t for t in old[1])


def test_gex_level_reached_and_recheck_failure():
    bars = bars_from([100] * 30 + [104, 109, 103])                              # high 110 touches the 110 wall
    def boom(path, sym, bars):
        raise RuntimeError("NameError: x")
    lines, trig = watch.check(_state(revisit_if=[]), bars, run=boom, today=date(2026, 12, 1))
    txt = "\n".join(lines)
    assert "recheck failed (NameError: x)" in txt and "within 6 weeks pos above 110 reached" in txt
    assert trig == ["price reached a GEX level from your map in the last 3 sessions (take fresh maps)"]
    # the same touch four bars back: still listed, but no longer a reason for a full run
    lines, trig = watch.check(_state(revisit_if=[]), bars_from([100] * 30 + [104, 109, 103, 102, 101, 100]), run=boom,
                              today=date(2026, 12, 4))
    assert "pos above 110 reached" in "\n".join(lines) and trig == []


def test_save_state_after_a_run(monkeypatch, tmp_path):
    from tests.test_desk import FakeLLM, _patch, _tmp
    s1 = tmp_path / "vibe-run" / "s1"
    (s1 / "code").mkdir(parents=True)
    (s1 / "code" / "signal_engine.py").write_text(SMA_CROSS, encoding="utf-8")
    bt = {"index": 1, "name": "SMA5", "path": str(s1), "signal_now": "flat", "sharpe": 0.6, "trades": 40}
    _patch(monkeypatch, {})
    monkeypatch.setattr(stages, "vibe_trading", lambda sym, dry_run=False, deep=False, plan="", iters=None, names=(): {
        "stage": "Vibe-Trading", "status": "ok", "model": "m", "command": "c", "output": "Sharpe 0.6", "stderr": "", "backtests": [bt]})
    v = {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"],
         "revisit_if": [{"kind": "signal", "strategy": 1, "note": "wait for the cross"}]}
    out = Path(_tmp())
    r = desk.run(FakeLLM(v), "TEST", out, capital=100_000)
    p = watch.save_state(r, out)
    st = json.loads(p.read_text(encoding="utf-8"))
    assert st["revisit_if"][0]["note"] == "wait for the cross" and st["last_close"] and st["atr14"]
    assert st["strategies"][0]["code_file"] == "TEST-s1.py" and (out / "watch" / "TEST-s1.py").read_text() == SMA_CROSS
    assert "strategy 1 signal turns on: wait for the cross" in desk.report_md(r, "")


def test_watch_without_state(tmp_path):
    assert "Nothing to watch yet" in watch.watch(tmp_path)


def test_unfinished_bar_is_ignored():
    from datetime import datetime, timezone
    bars = bars_from([100] * 5)                                                  # last bar 2026-09-07 (Mon)
    last = bars[-1][0]
    during = datetime.fromisoformat(last + "T18:00:00+00:00")                   # 14:00 ET, market open
    after = datetime.fromisoformat(last + "T21:30:00+00:00")                    # 17:30 ET
    assert watch.finished_bars("AMZN", bars, during) == (bars[:-1], True)
    assert watch.finished_bars("AMZN", bars, after) == (bars, False)
    nxt = datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc)                       # Singapore morning, next day
    assert watch.finished_bars("AMZN", bars, nxt) == (bars, False)
    lines, _ = watch.check(_state(revisit_if=[], gex=None), bars_from([100] * 33),
                           run=fake_run({"AMZN-s1.py": 0.0, "AMZN-s2.py": 0.0}), today=date(2026, 10, 15),
                           now=datetime.fromisoformat(bars_from([100] * 33)[-1][0] + "T15:00:00+00:00"))
    assert any("unfinished bar is ignored" in x for x in lines)


def test_signal_condition_needs_a_fresh_signal():
    bars = bars_from([100] * 33)
    def run(path, sym, bars):
        return [[b[0], 1.0 if i >= len(bars) - 2 else 0.0] for i, b in enumerate(bars)]   # on for the last 2 bars
    lines, trig = watch.check(_state(), bars, run=run, today=date(2026, 12, 2))
    assert "revisit if strategy 1 turns on: YES" in "\n".join(lines)
    assert any("strategy 1 turned on 2 bar(s) ago" in t for t in trig)


def test_index_levels_between_map_days(tmp_path):
    # SPX Dec 4 map: short gamma, King 7400 (-GEX), floor 7150, ceiling 7500; a later close below the floor
    d = tmp_path / "maps" / "SPX"
    d.mkdir(parents=True)
    f = {"spot": 7297.07, "atr": 95.0, "king": {"strike": 7400.0, "sign": "-", "distance_atr": 1.1},
         "floor": 7150.0, "ceiling": 7500.0, "alignment": {"near": {"gex_k": -900.0, "label": "x"}},
         "shelf_life": {"floor": None}, "pin_zones": [{"strike": 7500.0, "expiry": "2026-12-18"}]}
    (d / "2026-12-04.json").write_text(json.dumps({"symbol": "SPX", "session": "2026-12-04", "features": f}), encoding="utf-8")
    bars = [["2026-12-04", 0, 0, 0, 7297.07, 0], ["2026-12-07", 0, 0, 0, 7120.5, 0]]
    lines = watch.index_section(tmp_path, lambda s: bars, today="2026-12-08")
    txt = "\n".join(lines)
    assert "SPX: close 7,120.50 on 2026-12-07 · short gamma on the 2026-12-04 map" in txt
    assert "closed BELOW the floor 7150" in txt and "QQQ: no index map" in txt
    up = [["2026-12-07", 0, 0, 0, 7420.0, 0]]
    assert "crossed the King 7400 since the map (now above it)" in "\n".join(watch.index_section(tmp_path, lambda s: up, today="2026-12-08"))


def test_no_full_run_suggested_before_a_new_session():
    # Dec 5: the AAPL full run had just been done on Friday's close; warnings stay, the suggestion waits for a new bar
    b = bars_from([100] * 30)
    st = _state(last_bar=b[-1][0], revisit_if=[{"kind": "signal", "strategy": 1, "note": "fresh entry"}])
    def run(path, sym, bars):
        return [[x[0], 1.0 if i >= len(bars) - 2 else 0.0] for i, x in enumerate(bars)]
    lines, trig = watch.check(st, b, run=run, today=date(2026, 10, 15))
    txt = "\n".join(lines)
    assert trig == [] and "revisit if strategy 1 turns on: YES" in txt
    assert "full run: not needed yet (no new session since the last run; would be:" in txt and "strategy 1 turned on 2 bar(s) ago" in txt
