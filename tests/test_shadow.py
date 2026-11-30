"""Shadow scoring: trades the desk did not take are recorded and settled, so NO-GOs can be judged later."""
import csv
import json
from datetime import date

from gemini_tradingagents import desk, laws, score, stages
from tests.test_desk import FakeLLM, _patch, _tmp

# AMZN 2026-11-30: pullback strategy live (LONG since Nov 23), committee "Long, Small", judge NO-GO
AMZN_S1 = {"index": 1, "name": "Uptrend Pullback Mean-Reversion", "trades": 61, "win_rate": 0.557, "profit_factor": 1.35,
           "profit_loss_ratio": 1.07, "sharpe": 0.42, "wf_profitable": 3, "wf_windows": 3, "signal_now": "long"}
AMZN_S2 = dict(AMZN_S1, index=2, name="SMA20 reclaim", signal_now="flat")


VIBE_TXT = """Backtest results (engine files):
Strategy 1: Uptrend Pullback Mean-Reversion  [s1]
  CAGR +6.9% · Sharpe 0.42 · max drawdown -18.0% · total return +95.0%
  signal on the last bar (2026-11-27): LONG, held since 2026-11-23 (4 bars)
Strategy 2: SMA20 reclaim  [s2]
  CAGR +4.1% · Sharpe 0.31 · max drawdown -21.0% · total return +50.0%
  signal on the last bar (2026-11-27): flat, no position (flat since 2026-11-10)"""


def _run(monkeypatch, verdict):
    _patch(monkeypatch, {})
    monkeypatch.setattr(stages, "vibe_trading", lambda sym, dry_run=False, deep=False, plan="", iters=None, names=(): {
        "stage": "Vibe-Trading", "status": "ok", "model": "m", "command": "c", "output": VIBE_TXT,
        "stderr": "", "backtests": [AMZN_S1, AMZN_S2]})
    return desk.run(FakeLLM(verdict), "TEST", _tmp(), capital=100_000)


def test_no_go_records_live_strategy_and_committee(monkeypatch):
    r = _run(monkeypatch, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["Sharpe 0.42 < 0.5"]})
    src = {x["source"]: x for x in r["shadows"]}
    assert set(src) == {"strategy 1: Uptrend Pullback Mean-Reversion", "committee"}       # flat strategy 2 is not recorded
    s1 = src["strategy 1: Uptrend Pullback Mean-Reversion"]
    from gemini_tradingagents import data
    m = data.metrics(data.daily_bars("TEST"))
    assert s1["side"] == "long" and abs(s1["entry"] - m["last_close"]) < 1e-3 and abs((s1["entry"] - s1["stop"]) - 2 * m["atr14"]) < 1e-3
    assert "## Shadow trades (recorded, not taken)" in desk.report_md(r, "") and "Not orders" in desk.report_md(r, "")


def test_blocked_judge_trade_is_recorded(monkeypatch):
    v = {"verdict": "GO", "decision": "long", "entry": 119.9, "stop": 119.5, "target": 130, "reasons": ["r"]}   # stop inside noise
    r = _run(monkeypatch, v)
    assert r["final"] == "NO-GO"
    blocked = [x for x in r["shadows"] if x["source"] == "judge (blocked by rules/laws)"]
    assert blocked and blocked[0]["entry"] == 119.9 and blocked[0]["stop"] == 119.5


def test_shadow_journal_and_dedupe(tmp_path):
    r = {"generated": "2026-11-30 10:21 UTC", "symbol": "AMZN", "final": "NO-GO", "options_stage": {}, "options_map": {"use": True},
         "judge": {"reasons": ["Sharpe 0.42 below the 0.5 bar"]},
         "shadows": [{"source": "strategy 1: Pullback", "side": "long", "entry": 254.12, "stop": 233.16}]}
    p = tmp_path / "shadow.csv"
    laws.shadow_journal(p, r)
    laws.shadow_journal(p, dict(r, generated="2026-11-30 11:05 UTC"))           # same-day rerun
    rows = list(csv.DictReader(p.open(encoding="utf-8")))
    assert len(rows) == 2 and rows[0]["gex_map"] == "used" and rows[0]["horizon_days"] == "20"
    assert len(score.shadow_calls(p)) == 1                                       # counted once
    laws.shadow_journal(tmp_path / "none.csv", dict(r, shadows=[]))
    assert not (tmp_path / "none.csv").exists()


def bar(d, o, h, l, c):
    return (d, o, h, l, c, 1e6)


def call(**kw):
    c = {"date": date(2026, 11, 27), "side": "long", "entry": 100.0, "stop": 90.0, "horizon": 3}
    c.update(kw)
    return c


def test_shadow_settles_on_stop_or_horizon():
    stop_bars = [bar("2026-11-30", 99, 100, 89, 92)]
    assert score.resolve_shadow(call(), stop_bars) == ("loss", -1.0, date(2026, 11, 30))
    gap = [bar("2026-11-30", 85, 86, 84, 85)]
    assert score.resolve_shadow(call(), gap)[1] == -1.5                          # gapped through: filled at the 85 open
    up = [bar("2026-11-30", 100, 103, 99, 102), bar("2026-12-01", 102, 106, 101, 105), bar("2026-12-02", 105, 108, 104, 107)]
    assert score.resolve_shadow(call(), up) == ("win", 0.7, date(2026, 12, 2))    # +7 over a 10-point R
    assert score.resolve_shadow(call(), up[:2])[0] == "open"
    short = [bar("2026-11-30", 100, 101, 95, 96), bar("2026-12-01", 96, 97, 93, 94), bar("2026-12-02", 94, 95, 92, 93)]
    assert score.resolve_shadow(call(side="short", stop=110.0), short)[1] == 0.7


def test_score_report_includes_shadows(tmp_path):
    p = tmp_path / "shadow.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=laws.SHADOW_COLUMNS)
        w.writeheader()
        w.writerow({"time_utc": "2026-11-27 10:00 UTC", "symbol": "X", "source": "strategy 1: A", "side": "long", "entry": 100,
                    "stop": 90, "horizon_days": 3, "gex_map": "used", "final": "NO-GO", "judge_reason": "r"})
        w.writerow({"time_utc": "2026-11-27 10:00 UTC", "symbol": "X", "source": "committee", "side": "long", "entry": 100,
                    "stop": 90, "horizon_days": 3, "gex_map": "", "final": "NO-GO", "judge_reason": "r"})
    bars = [bar("2026-11-30", 100, 103, 99, 102), bar("2026-12-01", 102, 106, 101, 105), bar("2026-12-02", 105, 108, 104, 107)]
    out = score.report(tmp_path / "journal.csv", lambda s: bars)
    assert "No GO calls in the journal yet" in out and "Shadow trades (NO-GO runs; not taken): 2 recorded · 2 settled" in out
    assert "strategy" in out and "committee" in out and "+0.70" in out


def test_backfill_matches_live_run(monkeypatch, tmp_path):
    from pathlib import Path
    from gemini_tradingagents import backfill
    r = _run(monkeypatch, {"verdict": "GO", "decision": "long", "entry": 119.9, "stop": 119.5, "target": 130, "reasons": ["noise stop"]})
    out = Path(r["agents_file"]).parent
    stamp = Path(r["agents_file"]).name[len("TEST-"):-len("-agents.md")]
    rep = out / f"TEST-{stamp}.md"
    rep.write_text(desk.report_md(r, ""), encoding="utf-8")
    got = backfill.parse(rep)
    key = lambda xs: sorted((x["source"], x["side"], round(x["entry"], 2), round(x["stop"], 2)) for x in xs)
    assert got["final"] == "NO-GO" and len(r["shadows"]) == 3 and key(got["shadows"]) == key(r["shadows"])
    msg = backfill.backfill(out)
    assert "3 trade(s) added" in msg
    assert "already in shadow.csv" in backfill.backfill(out)                    # running it twice adds nothing
    rows = list(csv.DictReader((out / "shadow.csv").open(encoding="utf-8")))
    assert len(rows) == 3 and rows[0]["judge_reason"] == "noise stop"
