"""Phase 1a: VIX volatility state, the stock's vol trend, monthly expiry and earnings flags."""
import csv
from datetime import date, timedelta

from gemini_tradingagents import data, desk, laws, watch


def series(vals):
    return [float(v) for v in vals]


def test_vol_states():
    base = [20.0] * 25
    assert data.vol_state(base[:10]) is None                                         # too short
    assert data.vol_state(base[:-1] + [24.0])["state"] == "spike"                    # +20% in a day
    curl = base[:-6] + [20, 25, 27, 26, 24, 23]                                      # spike, peak 27, two closes under it
    assert data.vol_state(curl)["state"] == "curl down"
    rising = [15.0] * 20 + [15, 16, 16.5, 17, 17.5, 18]
    assert data.vol_state(rising)["state"] == "rising"
    falling = [22.0] * 20 + [22, 21, 20.5, 20, 19.5, 19]
    assert data.vol_state(falling)["state"] == "falling"
    assert data.vol_state(base)["state"] == "mixed"


def test_stock_vol_trend():
    calm = [(f"d{i}", 0, 0, 0, 100 + (3 if i % 2 else -3) * (1 if i < 30 else 0.2), 0) for i in range(40)]
    assert data.stock_vol_trend(calm)["trend"] == "falling"
    wild = [(f"d{i}", 0, 0, 0, 100 + (0.5 if i % 2 else -0.5) * (1 if i < 30 else 8), 0) for i in range(40)]
    assert data.stock_vol_trend(wild)["trend"] == "rising"


def test_expiry_flags():
    assert data.third_friday(2026, 11) == date(2026, 11, 20) and data.third_friday(2026, 12) == date(2026, 12, 18)
    ex = data.expiry_flags("2026-11-27")
    assert ex == {"last_monthly": "2026-11-20", "sessions_since": 5, "next_monthly": "2026-12-18", "sessions_to": 15}
    assert data.expiry_flags("2026-11-23")["sessions_since"] == 1
    assert data.expiry_flags("2026-11-20")["last_monthly"] == "2026-11-20"          # expiry day itself: 0 sessions since


def bars_until(last, n=60):
    d, out = date.fromisoformat(last), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append((d.isoformat(), 100, 101, 99, 100 + (len(out) % 3), 1e6))
        d -= timedelta(days=1)
    return out[::-1]


def test_context_flags_and_text():
    b = bars_until("2026-11-23")
    vix = [20.0] * 24 + [24.0]
    v = data.vol_context(b, vix, {"next": "2026-12-01", "last": None, "source": "test"})
    txt = data.fmt_vol_context(v)
    assert v["earnings"]["sessions_to"] == 6
    assert any("VIX spike" in f for f in v["flags"]) and any("after monthly expiry" in f for f in v["flags"])
    assert any("earnings 2026-12-01 in 6 session" in f for f in v["flags"])
    assert "state SPIKE" in txt and "FLAG: earnings" in txt and "Monthly expiry: last 2026-11-20 (1 sessions ago)" in txt
    v2 = data.vol_context(b, None, {"next": None, "last": "2026-11-19", "source": "t"})
    assert any("IV-crush window" in f for f in v2["flags"]) and "VIX: not available" in data.fmt_vol_context(v2)
    assert data.vol_label(v) .startswith("spike/")


def test_earnings_lookup_can_be_off(monkeypatch):
    assert data.next_earnings("AAPL")["source"] == "lookup off"                       # conftest sets GD_EARNINGS_LOOKUP=0
    monkeypatch.setenv("GD_EARNINGS_LOOKUP", "1")
    assert data.next_earnings("BTCUSDT")["next"] is None


def test_run_report_judge_and_journals(monkeypatch, tmp_path):
    from tests.test_desk import FakeLLM, _patch, _tmp
    from tests.test_shadow import VIBE_TXT, AMZN_S1, AMZN_S2
    from gemini_tradingagents import stages
    _patch(monkeypatch, {})
    monkeypatch.setattr(stages, "vibe_trading", lambda sym, dry_run=False, deep=False, plan="", iters=None, names=(): {
        "stage": "Vibe-Trading", "status": "ok", "model": "m", "command": "c", "output": VIBE_TXT, "stderr": "",
        "backtests": [AMZN_S1, AMZN_S2]})
    monkeypatch.setattr(data, "vix_bars", lambda: [(f"v{i}", 0, 0, 0, 20.0 - i * 0.1, 0) for i in range(30)])
    llm = FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), capital=10_000, earnings="2026-02-10")
    judge_prompt = [c for c in llm.calls if c[0] == "judge"][0][-1]
    assert "VOLATILITY AND CALENDAR" in judge_prompt and "state FALLING" in judge_prompt
    assert r["vol"]["earnings"]["source"] == "--earnings"
    assert "## Volatility and calendar (Python)" in desk.report_md(r, "")
    laws.journal(tmp_path / "journal.csv", r)
    laws.shadow_journal(tmp_path / "shadow.csv", r)
    j = list(csv.DictReader((tmp_path / "journal.csv").open(encoding="utf-8")))[0]
    s = list(csv.DictReader((tmp_path / "shadow.csv").open(encoding="utf-8")))[0]
    assert j["vol_state"].startswith("falling/") and float(j["vix"]) < 20 and s["vol_state"] == j["vol_state"]


def test_old_shadow_file_is_upgraded(tmp_path):
    p = tmp_path / "shadow.csv"
    p.write_text("time_utc,symbol,source,side,entry,stop,horizon_days,gex_map,final,judge_reason\n"
                 "2026-11-30 10:21 UTC,AMZN,committee,long,254.12,233.16,20,used,NO-GO,r\n", encoding="utf-8")
    r = {"generated": "2026-12-01 10:00 UTC", "symbol": "MSFT", "final": "NO-GO", "options_stage": None, "judge": {"reasons": ["x"]},
         "shadows": [{"source": "committee", "side": "long", "entry": 490.0, "stop": 470.0}],
         "vol": {"vix": {"state": "rising", "vix": 18.5}, "stock": {"trend": "flat"}, "earnings": {"sessions_to": 30},
                 "expiry": {"sessions_since": 7}}}
    laws.shadow_journal(p, r)
    rows = list(csv.DictReader(p.open(encoding="utf-8")))
    assert [x["symbol"] for x in rows] == ["AMZN", "MSFT"] and rows[0]["vol_state"] == "" and rows[1]["vol_state"] == "rising/flat"
    from gemini_tradingagents import score
    assert len(score.shadow_calls(p)) == 2


def test_watch_shows_volatility(monkeypatch):
    from tests.test_watch import _state, bars_from, fake_run
    st = _state(revisit_if=[], gex=None, earnings={"next": "2026-10-20", "last": None})
    b = bars_from([100] * 33)
    lines, trig = watch.check(st, b, run=fake_run({"AMZN-s1.py": 0.0, "AMZN-s2.py": 0.0}), today=date(2026, 10, 16),
                              vix_closes=[20.0] * 24 + [25.0])
    txt = "\n".join(lines)
    assert "volatility: VIX 25.00 spike" in txt and "flag: VIX spike today" in txt and "flag: earnings 2026-10-20" in txt
