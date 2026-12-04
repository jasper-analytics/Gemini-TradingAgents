"""Phase 1d: the read's labels in journals, score by label, watch playbook triggers, no unfinished bars in runs."""
import csv
from datetime import date, datetime, timezone

from gemini_tradingagents import laws, playbook, score, watch
from tests.test_playbook import DIP, feats, tweak, vol


def run_dict(f, v):
    reads = [playbook.read(f, v, {**DIP, "source": "strategy 1: Uptrend Pullback"})]
    return {"generated": "2026-12-01 06:10 UTC", "symbol": "AMZN", "final": "NO-GO", "options_stage": {}, "options_map": {"use": True},
            "judge": {"reasons": ["r"]}, "rules": {}, "laws": {},
            "shadows": [{"source": "strategy 1: Uptrend Pullback", "side": "long", "entry": 100.0, "stop": 96.0}],
            "vol": {"vix": {"state": "falling", "vix": 17.0}, "stock": {"trend": "flat"}, "earnings": {}, "expiry": {}},
            "gex_read": {"structure": playbook.structure(f, v), "trades": reads}}


def test_labels_reach_shadow_and_journal(tmp_path):
    f, v = tweak(feats(), alignment="+GEX / +VEX", floor=99.0), vol("falling")
    r = run_dict(f, v)
    laws.shadow_journal(tmp_path / "shadow.csv", r)
    laws.journal(tmp_path / "journal.csv", r)
    s = list(csv.DictReader((tmp_path / "shadow.csv").open(encoding="utf-8")))[0]
    assert (s["fit"], s["playbook"], s["size_tier"], s["alignment"]) == ("supported", "B", "reduced", "+GEX / +VEX")
    assert s["phase"] == "5" and "king_dormant" in s["warnings"]
    j = list(csv.DictReader((tmp_path / "journal.csv").open(encoding="utf-8")))[0]
    assert j["alignment"] == "+GEX / +VEX" and j["fit"] == ""          # no judge trade: structure labels only


def test_score_groups_by_label(tmp_path):
    p = tmp_path / "shadow.csv"
    cols = laws.SHADOW_COLUMNS
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for sym, fit, pb in (("A", "supported", "B"), ("B", "against", "none")):
            w.writerow({"time_utc": "2026-11-27 10:00 UTC", "symbol": sym, "source": "strategy 1: x", "side": "long", "entry": 100,
                        "stop": 90, "horizon_days": 3, "final": "NO-GO", "vol_state": "falling/flat", "fit": fit, "playbook": pb,
                        "alignment": "+GEX / +VEX"})
    up = [("2026-11-30", 100, 103, 99, 102, 1), ("2026-12-01", 102, 106, 101, 105, 1), ("2026-12-02", 105, 108, 104, 107, 1)]
    down = [("2026-11-30", 100, 101, 89, 92, 1)]
    out = score.shadow_report(p, lambda s: up if s == "A" else down)
    assert "By label" in out
    assert any("fit" in l and "supported" in l and "+0.70" in l for l in out.splitlines())
    assert any("fit" in l and "against" in l and "-1.00" in l for l in out.splitlines())
    assert any("vol_state" in l and "falling " in l for l in out.splitlines())


def bars_seq(lows_closes, start=date(2026, 12, 1)):
    from datetime import timedelta
    out, d = [], start
    for lo, c in lows_closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append([d.isoformat(), c, max(c, lo) + 1, lo, c, 1e6])
        d += timedelta(days=1)
    return out


def state(read, strategies=()):
    return {"symbol": "AMZN", "generated": "2026-12-01 06:00 UTC", "final": "NO-GO", "last_bar": "2026-12-01", "atr14": 2.0,
            "_dir": "/x", "strategies": list(strategies), "revisit_if": [], "gex": None, "earnings": {}, "read": read}


def test_watch_playbook_triggers():
    hist = [(98, 100)] * 30
    rd = {"atr": 2.0, "floor": 99.0, "pit": None, "polarity_up": [], "vex_below": None}
    b = bars_seq(hist + [(99.2, 100.5)])
    lines, trig = watch.check(state(rd), b, today=date(2026, 12, 2), vix_closes=[22.0] * 20 + [22, 21, 20.5, 20, 19.5, 19])
    assert any("PLAYBOOK B" in l for l in lines) and any(t.startswith("playbook B") for t in trig)
    rd_c = {**rd, "floor": None, "polarity_up": [101.0]}
    b2 = bars_seq(hist + [(99, 100.5), (100.5, 101.5), (101, 102)])
    _, trig2 = watch.check(state(rd_c), b2, today=date(2026, 12, 5), vix_closes=[20.0] * 25)
    assert any(t.startswith("playbook C acceptance above 101") for t in trig2)
    rd_a = {**rd, "floor": None, "pit": 95.0}
    b3 = bars_seq(hist + [(94.8, 96)])
    curl = [20.0] * 19 + [20, 25, 27, 26, 24, 23]
    _, trig3 = watch.check(state(rd_a), b3, today=date(2026, 12, 2), vix_closes=curl)
    assert any(t.startswith("playbook A") for t in trig3)


def test_watch_rug_warning_for_live_long():
    from tests.test_watch import fake_run
    rd = {"atr": 2.0, "floor": None, "pit": None, "polarity_up": [], "vex_below": "+"}
    st = state(rd, [{"index": 1, "name": "Pullback", "signal_now": "long", "sharpe": 0.4, "code_file": "AMZN-s1.py"}])
    b = bars_seq([(98, 100)] * 33)
    rising = [15.0] * 20 + [15, 16, 16.5, 17, 17.5, 18]
    lines, trig = watch.check(st, b, run=fake_run({"AMZN-s1.py": 1.0}), today=date(2026, 12, 2), vix_closes=rising)
    assert any("WARNING rug risk" in l for l in lines) and any(t.startswith("rug risk") for t in trig)


def test_run_ignores_an_unfinished_bar(monkeypatch):
    from tests.test_desk import FakeLLM, _patch, _tmp
    from gemini_tradingagents import data, desk
    _patch(monkeypatch, {})
    ny_now = datetime.now(timezone.utc)
    bars = [(f"2026-01-{(i % 28) + 1:02d}", 100, 101, 99, 100, 1e6) for i in range(299)]
    from zoneinfo import ZoneInfo
    ny_date = ny_now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    bars.append((ny_date, 100, 130, 99, 129, 1e6))                    # a huge half-finished bar
    monkeypatch.setattr(data, "daily_bars", lambda s, days=400: bars)
    monkeypatch.setattr(watch, "finished_bars", lambda sym, b, now=None: (b[:-1], True))   # force "session open"
    r = desk.run(FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]}), "TEST", _tmp())
    assert r["metrics"]["last_close"] == 100 and "unfinished session bar was ignored" in r["metrics_txt"]


def test_cash_account_blocks_shorts(monkeypatch):
    from gemini_tradingagents import rules
    monkeypatch.setenv("GD_ACCOUNT", "cash")
    plan = {"decision": "short", "entry": 100, "stop": 104, "target": 90}
    v, reasons, _ = rules.check(plan, {"risk_usd": 20, "risk_per_unit": 4, "quantity": 5, "position_usd": 500,
                                       "position_pct_capital": 25, "reward_risk": 2.5, "stop_in_atr": 1.0}, 2000)
    assert v == "NO-GO" and "shorting is not possible" in reasons[0]
    monkeypatch.setenv("GD_ACCOUNT", "prop")
    assert rules.account()["mode"] == "prop"
    monkeypatch.setenv("GD_WHOLE_SHARES", "1")
    monkeypatch.setenv("GD_CAPITAL", "2000")
    assert rules.account()["whole_shares"] and rules.account()["capital"] == 2000


def test_playbook_b_is_fresh_and_a_broken_floor_says_so():
    # AAPL Dec 3: the tap was on Dec 2 (low 349.46, close 350.95); Dec 3 closed 346.85, below the 350 floor
    hist = [(98, 100)] * 30
    rd = {"atr": 2.0, "floor": 99.0, "pit": None, "polarity_up": [], "vex_below": None}
    vix = [22.0] * 20 + [22, 21, 20.5, 20, 19.5, 19]
    lines, trig = watch.check(state(rd), bars_seq(hist + [(99.2, 100.5), (97.5, 98.0)]), today=date(2026, 12, 4), vix_closes=vix)
    txt = "\n".join(lines)
    assert "floor 99 broken: the last close 98.00 is below it" in txt
    assert "PLAYBOOK B" not in txt and "options idea" not in txt and not any(t.startswith("playbook B") for t in trig)
    # a tap four bars back, price still above the floor: no longer fresh
    lines, trig = watch.check(state(rd), bars_seq(hist + [(99.2, 100.5), (100, 101), (100.5, 101), (100.5, 101)]),
                              today=date(2026, 12, 8), vix_closes=vix)
    assert not any(t.startswith("playbook B") for t in trig)
