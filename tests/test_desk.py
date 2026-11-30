"""Offline: fake tools and a fake model. Checks the pipeline order (Neon brain -> Hydrogen backtest + Argon committee
-> Carbon judge -> Python rules -> order) and that a failing stage never stops the run."""
import json
from gemini_tradingagents import brain, data, desk, judge as judge_mod, stages
from gemini_tradingagents.llm import Usage
import tempfile


def _tmp():
    return tempfile.mkdtemp(prefix="gd-test-")

LAWS_OK = {"p_win": 0.55, "thesis": "trend intact after the pullback", "edge": "Buyers defend SMA50. Sellers are late momentum shorts.",
           "other_side": "late momentum shorts covering", "invalidation": "close below SMA50", "paid_risks": ["trend"], "unpaid_risks": [],
           "oos_end": "2026-11-20", "backtest_recent_return": 0.08, "backtest_older_return": 0.10, "embargo_bars": 60,
           "max_lookback_bars": 50, "horizon_bars": 20}

PLAN = {"direction": "long", "horizon": "4 weeks", "thesis": "trend intact", "invalidation": "close below SMA50",
        "strategies": [{"name": "sma_20_50", "rules": "long when SMA20 > SMA50"}], "key_risks": ["earnings"]}


class FakeLLM:
    def __init__(self, verdict, brain_ok=True):
        self.usage, self.verdict, self.brain_ok, self.calls = Usage(), verdict, brain_ok, []

    def ask(self, role, model, system, prompt, json_mode=False, schema=None):
        self.calls.append((role, model, prompt))
        if role == "brain":
            if not self.brain_ok:
                raise RuntimeError("Model gemini-4-neon needs billing")
            return json.dumps(PLAN)
        return json.dumps(self.verdict)


def _patch(mp, seen):
    bars = [(f"2026-01-{(i % 28) + 1:02d}", 90 + i * .1, 91 + i * .1, 89 + i * .1, 90 + i * .1, 1e7) for i in range(300)]
    mp.setenv("GD_MAX_DATA_AGE_DAYS", "100000")   # fake bars are dated January
    mp.setattr(data, "daily_bars", lambda s, days=400: bars)

    def vibe(sym, dry_run=False, deep=False, plan="", iters=None, names=()):
        seen["vibe_plan"] = plan
        return {"stage": "vibe_trading", "status": "ok", "model": "m", "command": "c", "output": "vibe_trading says hi", "stderr": ""}
    mp.setattr(stages, "vibe_trading", vibe)
    mp.setattr(stages, "committee", lambda sym, dry_run=False: {"stage": "committee", "status": "ok", "model": "m", "command": "c", "output": "committee says hi. BEAR: momentum is stretched, RSI near 70, volume fading on up days, a pullback to SMA50 would cost 4%. PM DECISION: long, size small", "stderr": ""})
    mp.setattr(stages, "trading_agents_raw", lambda q, dry_run=False: {"stage": "TradingAgents", "status": "not available", "model": "m", "command": "", "output": "", "stderr": "no wsl"})
    mp.setattr(stages, "has_aihf_data", lambda: False)
    mp.setattr(judge_mod, "judge", lambda llm, sym, mt, st, mand, dry_run=False: (judge_mod.parse_json(llm.ask("judge", "gemini-4-carbon", "", judge_mod._prompt(sym, mt, st, mand))), "fake"))
    mp.setattr(desk, "judge", judge_mod.judge)


def test_go_smaller(monkeypatch, tmp_path=None):
    seen = {}
    _patch(monkeypatch, seen)
    llm = FakeLLM({"verdict": "GO", "decision": "long", "entry": 119.9, "stop": 114.9, "target": 132.4, "reasons": ["r"], **LAWS_OK})
    r = desk.run(llm, "TEST", str(_tmp()), capital=10_000)
    assert [c[0] for c in llm.calls] == ["brain", "judge"]                 # Neon first, Carbon last
    assert "sma_20_50" in seen["vibe_plan"] and "trend intact" in seen["vibe_plan"]   # Hydrogen backtests Neon's plan
    assert abs(r["calc"]["reward_risk"] - 2.5) < 1e-9
    assert r["rules"]["verdict"] == "GO SMALLER" and abs(r["calc"]["position_pct_capital"] - 20) < 1e-6  # 24% cut to 20% cap
    assert r["final"] == "GO SMALLER" and r["order"]["side"] == "buy"
    assert abs(r["order"]["target_1"] - 124.9) < 1e-9 and r["order"]["target_2"] == 132.4   # T1 at 1R, T2 = Carbon's target
    judge_prompt = llm.calls[1][2]
    assert "committee says hi" in judge_prompt and "vibe_trading says hi" in judge_prompt and "HARD RULES" in judge_prompt
    md = desk.report_md(r, llm.usage.table())
    assert md.index("Neon's thesis") < md.index("What each system said")


def test_neon_fails_default_plan(monkeypatch):
    seen = {}
    _patch(monkeypatch, seen)
    llm = FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]}, brain_ok=False)
    r = desk.run(llm, "TEST", str(_tmp()), capital=10_000)
    assert r["stages"][0]["status"].startswith("failed") and "billing" in r["stages"][0]["stderr"]
    assert "default (Neon unavailable)" in seen["vibe_plan"]              # Hydrogen still runs, on the default plan
    assert r["final"] == "NO-GO" and r["judge_engine"] == "fake"           # judge still ran


def test_rules_override_model(monkeypatch):
    _patch(monkeypatch, {})
    llm = FakeLLM({"verdict": "GO", "decision": "long", "entry": 119.9, "stop": 119.5, "target": 130, "reasons": ["r"], **LAWS_OK})
    r = desk.run(llm, "TEST", str(_tmp()), capital=10_000)
    assert r["final"] == "NO-GO" and r["order"] is None   # stop 0.4 away < 0.5 ATR: rules win over the model's GO


def test_fast_mode_one_argon_call(monkeypatch):
    seen = {}
    _patch(monkeypatch, seen)
    called = {"swarm": False}
    monkeypatch.setattr(stages, "committee", lambda sym, dry_run=False: called.__setitem__("swarm", True) or {})
    llm = FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", str(_tmp()), capital=10_000, fast=True)
    assert not called["swarm"]                                              # no 4-agent swarm in --fast
    assert [c[0] for c in llm.calls] == ["brain", "committee (one call)", "judge"]
    assert "vibe_trading says hi" in llm.calls[1][2] and "trend intact" in llm.calls[1][2]   # debate sees pack + plan


def test_target2_fallback_when_judge_gives_none():
    v = desk.add_targets({"decision": "short", "entry": 100.0, "stop": 104.0})
    assert v["target_1"] == 96.0 and v["target_2"] == 90.0 and v["target"] == 90.0   # 2.5R fallback, rules check Target 2


def test_tradingview_script_has_the_levels(monkeypatch):
    from gemini_tradingagents import pine
    _patch(monkeypatch, {})
    llm = FakeLLM({"verdict": "GO", "decision": "long", "entry": 119.9, "stop": 114.9, "target": 132.4, "reasons": ["r"], **LAWS_OK})
    r = desk.run(llm, "TEST", str(_tmp()), capital=10_000)
    p = pine.write(r, _tmp(), "20260101-0000")
    s = p.read_text(encoding="utf-8")
    assert s.startswith("//@version=6") and 'indicator("Gemini TradingAgents"' in s
    for v in ('input.float(119.9, "Entry")', 'input.float(114.9, "Stop")', 'input.float(124.9, "Target 1")', 'input.float(132.4, "Target 2")',
              'input.string("long", "Side"', 'input.string("GO SMALLER", "Verdict"', "trend intact"):
        assert v in s, v
    assert "{{" not in s


def test_tradingview_script_dry_run_and_template():
    from pathlib import Path
    from gemini_tradingagents import pine
    s = pine.render(pine.from_run({"symbol": "BTC-USD", "final": "NO-GO", "judge": {"verdict": "NO-GO", "decision": "no trade"}, "stages": [], "order": None}))
    assert 'input.string("none", "Side"' in s and 'input.string("NO-GO", "Verdict"' in s and "{{" not in s
    assert (Path(pine.__file__).parent / "pine_template.pine").read_text(encoding="utf-8") == pine.generic()


def test_vibe_gets_top_two_strategies_and_honest_status(monkeypatch):
    seen = {}
    _patch(monkeypatch, seen)
    three = {**PLAN, "strategies": [{"name": "first", "rules": "a"}, {"name": "second", "rules": "b"}, {"name": "third", "rules": "c"}]}

    class ThreePlans(FakeLLM):
        def ask(self, role, *a, **k):
            return json.dumps(three) if role == "brain" else super().ask(role, *a, **k)
    r = desk.run(ThreePlans({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]}), "TEST", _tmp())
    assert "first" in seen["vibe_plan"] and "second" in seen["vibe_plan"] and "third" not in seen["vibe_plan"]
    assert "third" in r["plan_txt"]                                       # the report still shows Neon's full plan


def test_has_metrics():
    assert stages.has_metrics("Backtest metrics (artifacts/metrics.csv):\nsharpe,0.6")
    assert stages.has_metrics("| sma | Sharpe 0.64 | CAGR 12.1% | trades: 56 |")
    assert not stages.has_metrics("All unverified figures were redacted after review.")
    assert not stages.has_metrics("Sharpe n/a, CAGR n/a")


def test_no_metrics_status(monkeypatch):
    monkeypatch.setattr(stages, "_run", lambda *a, **k: {"stage": "Vibe-Trading", "status": "ok", "command": "c", "output": "{}", "stderr": ""})
    monkeypatch.setattr(stages, "_vibe_answer", lambda out, since, *a: "Figures redacted: unverified.")
    monkeypatch.setattr(stages, "vibe_usage", lambda since: {})
    assert stages.vibe_trading("AAPL", plan="p")["status"] == "ok (no metrics)"
    monkeypatch.setattr(stages, "_vibe_answer", lambda out, since, *a: "Sharpe 0.64, CAGR 0.12, trades 56")
    assert stages.vibe_trading("AAPL", plan="p")["status"] == "ok"


def test_fast_prompt_years_and_news(monkeypatch):
    import json as _json
    from datetime import date
    monkeypatch.setenv("GD_VIBE_YEARS", "5")
    p = stages.vibe_prompt_fast("AAPL", "PLAN TEXT")
    assert "No news." in p and p.endswith("PLAN TEXT") and "Do NOT report any numbers" in p and "DONE s1 s2" in p
    cfg = _json.loads(p[p.index("{"):p.index("}\n2.") + 1])        # the config.json block is valid JSON
    assert cfg["source"] == "yfinance" and cfg["codes"] == ["AAPL.US"] and cfg["warmup_bars"] == 220
    assert cfg["validation"] == {"walk_forward": {"n_windows": 3}} and cfg["position_adjustment"] == "hold"
    years = (date.fromisoformat(cfg["end_date"]) - date.fromisoformat(cfg["start_date"])).days / 365.25
    assert 5.5 < years < 6.2                                          # 5 years + warm-up
    monkeypatch.setenv("GD_VIBE_NEWS", "1")
    assert "news headlines" in stages.vibe_prompt_fast("AAPL", "x")


def test_vibe_runs_with_its_own_python_first_on_path(monkeypatch, tmp_path):
    """Vibe's skills call `python -c ...` in its bash tool: its own venv (with pandas) must come first on PATH."""
    import os
    exe = tmp_path / "bin" / "vibe-trading"
    monkeypatch.setattr(stages, "vibe_exe", lambda: str(exe))
    monkeypatch.setenv("PATH", "/usr/bin")
    seen = {}

    def fake_run(name, cmd, env_extra, dry_run, cwd=None):
        seen.update(env_extra)
        return {"stage": name, "status": "ok", "command": "c", "output": "Sharpe 1.0 CAGR 0.1", "stderr": ""}
    monkeypatch.setattr(stages, "_run", fake_run)
    monkeypatch.setattr(stages, "_vibe_answer", lambda out, since, *a: out)
    monkeypatch.setattr(stages, "vibe_usage", lambda since: {})
    stages.vibe_trading("AAPL", plan="p")
    assert seen["PATH"] == str(exe.parent) + os.pathsep + "/usr/bin"
    stages.committee("AAPL")
    assert seen["PATH"].startswith(str(exe.parent))


def test_fast_prompt_uses_builtin_backtest():
    p = stages.vibe_prompt_fast("AAPL", "PLAN")
    assert "`backtest` tool" in p and "class SignalEngine" in p and "def generate(self, data_map" in p
    assert "do NOT shift" in p and "Do NOT write your own backtest" in p and "do not load skills" in p
    assert "Leave an embargo gap" not in p


def test_vibe_codes():
    assert stages.vibe_codes("aapl") == ("AAPL.US", "yfinance")
    assert stages.vibe_codes("BTCUSDT") == ("BTC-USDT", "okx")
    assert stages.vibe_codes("700.HK") == ("700.HK", "auto")


def test_has_metrics_reads_tables():
    table = "| Strategy | CAGR | Sharpe | Max DD | Trades |\n|---|---|---|---|---|\n| pullback | 12.1% | 0.84 | -18.2% | 41 |"
    assert stages.has_metrics(table)
    assert not stages.has_metrics("| Strategy | CAGR | Sharpe |\n|---|---|---|\n| pullback | n/a | n/a |")


def test_quota_detection_ignores_numbers_in_results():
    assert not stages.is_quota_error("| pullback | Sharpe 0.429 | trades 1,429 | CAGR 4.29% |")
    assert stages.is_quota_error('google.genai.errors.ClientError: 429 RESOURCE_EXHAUSTED. {"error": {"code": 429}}')
    assert stages.is_quota_error("HTTP 429 Too Many Requests")
    assert stages.is_quota_error("You exceeded your current quota")


def test_successful_run_with_429_in_output_is_ok(monkeypatch):
    import subprocess as sp
    monkeypatch.setattr(stages.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 0, stdout="Sharpe 0.429, trades 1429", stderr=""))
    assert stages._run("Vibe-Trading", ["x"], {}, False)["status"] == "ok"
    monkeypatch.setattr(stages.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 1, stdout="", stderr="429 RESOURCE_EXHAUSTED"))
    assert stages._run("Vibe-Trading", ["x"], {}, False)["status"] == "quota (429)"


def test_sec_facts_reach_neon_and_judge_when_user_agent_set(monkeypatch):
    _patch(monkeypatch, {})
    monkeypatch.setenv("SEC_USER_AGENT", "Test test@example.com")
    monkeypatch.setattr(data, "sec_facts", lambda sym: "SEC EDGAR company facts for TEST: Revenues 2026-09-27 FY 400,000")
    llm = FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    desk.run(llm, "TEST", _tmp())
    assert all("SEC EDGAR company facts" in c[2] for c in llm.calls)          # brain and judge both see it
    monkeypatch.delenv("SEC_USER_AGENT")
    llm2 = FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    desk.run(llm2, "TEST", _tmp())
    assert not any("SEC EDGAR" in c[2] for c in llm2.calls)


def test_full_agent_outputs_saved(monkeypatch):
    import os
    _patch(monkeypatch, {})
    long_text = "TA " * 5000
    monkeypatch.setattr(stages, "committee", lambda sym, dry_run=False: {"stage": "committee", "status": "ok", "model": "m",
                        "command": "c", "output": long_text[-100:], "full_output": long_text, "stderr": ""})
    out = _tmp()
    r = desk.run(FakeLLM({"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]}), "TEST", out)
    text = open(r["agents_file"], encoding="utf-8").read()
    assert len(text) > len(long_text) and "## committee" in text
    assert os.path.basename(r["agents_file"]) in desk.report_md(r, "")



def test_run_cost_adds_tools_and_direct_calls():
    r = {"stages": [{"model": "gemini-4-neon", "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000}},
                    {"model": "gemini-3.8-flash", "usage": {"input_tokens": 2_000_000, "output_tokens": 0}}]}
    rows = [("judge", "gemini-4-carbon", 0, 0, 0.25, 1.0)]
    assert abs(desk.run_cost(r, rows) - (3.0 + 1.5 + 1.5 + 0.25)) < 1e-9
