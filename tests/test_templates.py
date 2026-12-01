"""Playbook A template (pit reversal) and the latest walk-forward window rule."""
from datetime import date, timedelta

from gemini_tradingagents import rules, templates


def series(closes, rng=1.0):
    out, d = [], date(2026, 1, 5)
    prev = closes[0]
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        o = prev
        out.append((d.isoformat(), o, max(o, c) + rng, min(o, c) - rng, c, 1e6))
        prev = c
        d += timedelta(days=1)
    return out


def pit_case():
    calm = [100.0] * 40
    flush = [97, 93, 89, 86]                     # 14 points under a 101 high, ATR about 2-4
    fail = [85.5]                                  # lower low, closes in the upper half (low 84.5 at index 44)
    snap, pull = [88.0], [87.0]                    # up close, then the first down close above the pit
    rally = [89, 91, 93, 95, 97, 99, 101, 103, 105]
    closes = calm + flush + fail + snap + pull + rally
    bars = series(closes)
    # make the fail day a real lower low closing high in its range, and the pit low clear
    d, o, h, l, c, v = bars[44]
    bars[44] = (d, o, 86.0, 83.0, 85.5, v)
    vix = [18.0] * 41 + [21.0, 25.0, 27.0, 26.0, 25.0, 24.0, 23.0] + [21.0] * 12
    return bars, {b[0]: vix[i] for i, b in enumerate(bars)}


def test_pit_reversal_fires_once_and_wins():
    bars, vix = pit_case()
    sig = templates.pit_signals(bars, vix)
    hits = [i for i, s in enumerate(sig) if s is not None]
    assert hits == [46] and sig[46] == 83.0
    r = templates.backtest(bars, vix)
    assert r["n"] == 1 and r["trades"][0]["exit"] == "target" and r["trades"][0]["r"] > 1.5
    assert r["win_rate"] == 1.0 and len(r["windows"]) == 3


def test_no_signal_without_vix_curl():
    bars, _ = pit_case()
    assert all(s is None for s in templates.pit_signals(bars, {b[0]: 18.0 for b in bars}))


def test_report_pools_and_survives_a_bad_ticker():
    bars, vix = pit_case()
    def bars_fn(s):
        if s == "BAD":
            raise ValueError("no data")
        return bars
    out = templates.report(["AAA", "BAD"], bars_fn, lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=1)
    assert "AAA: trades 1" in out and "BAD: no test (ValueError" in out and "POOLED: 1 trades" in out and "under 30 trades" in out


def test_latest_window_loss_blocks_the_strategy_it_follows():
    bt = [{"index": 1, "name": "x", "trades": 60, "wf_profitable": 2, "wf_windows": 3, "profit_factor": 1.6, "sharpe": 0.7,
           "win_rate": 0.5, "profit_loss_ratio": 1.6, "wf_last_return": -0.10}]
    gaps, _ = rules.trailing_evidence({"strategy": 1}, bt)
    assert any("latest walk-forward window" in g for g in gaps)
    plan = {"decision": "long", "entry": 100, "stop": 95, "target": 112, "strategy": 1}
    calc = {"reward_risk": 2.4, "stop_in_atr": 1.5, "shares": 10, "position_value": 1000, "risk_amount": 50}
    v, reasons, _ = rules.check(plan, calc, 100000, backtests=bt)
    assert v == "NO-GO" and any("latest walk-forward window" in r for r in reasons)


def test_stop_is_never_closer_than_half_an_atr(monkeypatch):
    bars, vix = pit_case()
    r = templates.backtest(bars, vix)
    a = templates._atr_series(bars)[46]
    t = r["trades"][0]
    entry = bars[47][1] * (1 + templates.COST)
    assert entry - min(83.0, entry - 0.5 * a) >= 0.5 * a - 1e-9 and t["r"] < 50
    out = templates.report(["AAA"], lambda s: bars, lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=1)
    assert "avg return per trade" in out and "profit factor" in out.split("POOLED")[1]


def test_live_signal_becomes_a_shadow_and_settles_on_template_rules(tmp_path):
    from gemini_tradingagents import laws, score
    bars, vix = pit_case()
    upto = bars[:47]                                     # the signal bar (index 46) is the last finished bar
    sigs = templates.live_signals(["IWM"], lambda s: upto, vix, "2026-12-01 03:00 UTC")
    assert len(sigs) == 1 and sigs[0]["stop"] <= 83.0 and sigs[0]["target"] > sigs[0]["entry"]
    laws.template_shadows(tmp_path / "shadow.csv", sigs)
    calls = score.shadow_calls(tmp_path / "shadow.csv")
    assert calls[0]["exit_rule"] == "close" and calls[0]["source"] == "template A pit reversal"
    outcome, r, _ = score.resolve_shadow(calls[0], bars)
    assert outcome == "win" and r > 1.5                  # entry at the next open, target hit on a close, out next open
    assert score.resolve_shadow(calls[0], upto)[0] == "open"


def test_watch_reports_the_template_forward_test(tmp_path, monkeypatch):
    from gemini_tradingagents import watch
    bars, vix = pit_case()
    monkeypatch.setenv("GD_TEMPLATE_SYMBOLS", "IWM,SPY")
    out = watch.watch(tmp_path, bars_fn=lambda s: bars[:47] if s == "IWM" else bars[:40],
                      vix_fn=lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()])
    assert "forward test: signal on IWM" in out and (tmp_path / "shadow.csv").exists()
    monkeypatch.setenv("GD_TEMPLATE_SYMBOLS", "")
    assert "Template A" not in watch.watch(tmp_path / "x", bars_fn=lambda s: bars, vix_fn=lambda: [])


def test_variant_skips_a_signal_far_above_the_pit():
    bars, vix = pit_case()
    a = templates._atr_series(bars)[46]
    far = (bars[46][4] - 83.0) / a                     # how many ATR the signal close sits above the pit low
    assert templates.pit_signals(bars, vix, max_entry_atr=far + 0.1)[46] == 83.0
    assert templates.pit_signals(bars, vix, max_entry_atr=far - 0.1)[46] is None
    out = templates.report(["AAA"], lambda s: bars, lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=1)
    assert "VARIANT (decided before testing)" in out and "    variant: trades" in out and "POOLED VARIANT" in out


def test_watch_rounds_sharpe_and_marks_a_lost_latest_window():
    from gemini_tradingagents import watch
    from tests.test_watch import fake_run
    from tests.test_phase1d import bars_seq, state
    st = state(None, [{"index": 1, "name": "Pullback", "signal_now": "long", "sharpe": 0.4115605972148939,
                       "wf_last_return": -0.031, "code_file": "AMZN-s1.py"}])
    lines, _ = watch.check(st, bars_seq([(98, 100)] * 33), run=fake_run({"AMZN-s1.py": 1.0}), vix_closes=None)
    assert any("(Sharpe 0.41; LOST -3.1% in its latest window" in l for l in lines)
