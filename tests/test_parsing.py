"""Fixture tests for reading the donors' real outputs (formats taken from their source)."""
import json
import os
import time
from gemini_tradingagents import stages


HDR = "annual_return,max_drawdown,sharpe,total_return,trade_count,win_rate,profit_factor,avg_holding_days,risk_xray_avg_invested,benchmark_return,risk_xray_max_drawdown,excess_return,information_ratio"


def _art(d, row, wf=None):
    (d / "artifacts").mkdir(parents=True)
    (d / "artifacts" / "metrics.csv").write_text(HDR + "\n" + row + "\n", encoding="utf-8")
    if wf:
        (d / "artifacts" / "validation.json").write_text(json.dumps({"walk_forward": wf}), encoding="utf-8")


def test_vibe_answer_from_trace_and_metrics(tmp_path, monkeypatch):
    run_dir = tmp_path / "runs" / "r1"
    _art(run_dir / "s1", "0.1098,-0.156,0.8226,0.6854,24,0.5833,2.5059,18.8,0.357,1.4489,-0.3336,-0.7635,-0.4242",
         {"n_windows": 3, "profitable_windows": 2, "consistency_rate": 0.6667, "sharpe_mean": 0.71,
          "windows": [{"return": 0.21}, {"return": -0.04}, {"return": 0.12}]})
    _art(run_dir / "s2", "0.0123,-0.2355,0.1646,0.0633,48,0.3958,1.1087,5.4,0.205,1.4489,-0.3336,-1.3857,-0.7764")
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: "ANSWER for " + run_id)
    stdout = json.dumps({"status": "success", "run_id": "r1", "run_dir": str(run_dir), "reason": ""})
    out = stages._vibe_answer(stdout, time.time(), ("Donchian breakout", "SMA20 pullback"))
    assert out.startswith("BACKTEST RESULTS") and "IN-SAMPLE" in out and "not an out-of-sample test" in out
    assert "Strategy 1: Donchian breakout  [s1]" in out and "CAGR +11.0% · Sharpe 0.82" in out
    assert "time invested +35.7%" in out and "buy-and-hold over the same period: total return +144.9%" in out
    assert "walk-forward: 2/3 consecutive windows profitable (returns +21.0%, -4.0%, +12.0%" in out
    assert "Strategy 2: SMA20 pullback  [s2]" in out and "trades 48" in out and "walk-forward: not reported" in out
    assert out.rstrip().endswith("ANSWER for r1") and stages.has_metrics(out)


def test_vibe_answer_text_survives_without_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: "just text")
    stdout = json.dumps({"status": "success", "run_id": "r2", "run_dir": str(tmp_path / "none"), "reason": ""})
    assert stages._vibe_answer(stdout, time.time()) == "Vibe-Trading's own answer:\njust text"


def test_tradingagents_usage_line():
    assert stages.ta_usage("A Tauric API key ...\n2m 54s, 129k tokens in, 16.7k out\n") == {
        "input_tokens": 129000, "output_tokens": 16700, "cache_read_tokens": 0, "calls": 1}
    assert stages.ta_usage("no usage here") is None


def test_price_note_follows_price_table():
    from gemini_tradingagents import desk
    from gemini_tradingagents.roles import PRICES
    note = desk.price_note()
    assert all(m in note for m in PRICES) and "until Nov 30" not in note


def test_committee_reads_swarm_run_json(tmp_path, monkeypatch):
    home = tmp_path / ".vibe-home"
    run = home / "swarm" / "runs" / "swarm-1"
    (run / "tasks").mkdir(parents=True)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home))
    monkeypatch.setattr(stages, "_run", lambda name, cmd, env, dry_run, cwd=None: (
        run.joinpath("run.json").write_text(json.dumps({"status": "completed", "final_report": "PM: buy small",
            "tasks": [{"agent_id": "bull_advocate", "summary": "bull case"}, {"agent_id": "bear_advocate", "summary": "bear case"}]}), encoding="utf-8"),
        {"stage": name, "status": "ok", "command": "x", "output": "", "stderr": ""})[1])
    r = stages.committee("AAPL")
    assert "PM: buy small" in r["output"] and "[bull_advocate] bull case" in r["output"] and r["status"] == "ok"


def test_committee_429_is_reported(tmp_path, monkeypatch):
    home = tmp_path / ".vibe-home"
    run = home / "swarm" / "runs" / "swarm-2"
    (run / "tasks").mkdir(parents=True)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home))

    def fake_run(name, cmd, env, dry_run, cwd=None):
        run.joinpath("run.json").write_text(json.dumps({"status": "failed", "final_report": None, "tasks": []}), encoding="utf-8")
        run.joinpath("tasks", "t.json").write_text(json.dumps({"error": "OpenAIRateLimitError: Error code: 429"}), encoding="utf-8")
        return {"stage": name, "status": "exit 1", "command": "x", "output": "", "stderr": ""}
    monkeypatch.setattr(stages, "_run", fake_run)
    r = stages.committee("AAPL")
    assert r["status"] == "quota (429)" and "429" in r["stderr"]


def test_cli_out_flag_before_a_command(tmp_path, capsys):
    from gemini_tradingagents import cli
    assert cli.main(["--out", str(tmp_path), "score"]) == 0
    assert "No GO calls" in capsys.readouterr().out


def test_plan_found_after_stray_braces():
    from gemini_tradingagents.brain import _json_tail
    plan = '{"direction": "long", "strategies": [{"name": "a", "rules": "b"}], "invalidation": "x"}'
    assert _json_tail("Each strategy is a {name, rules} pair. Fee {5 bps}.\n```json\n" + plan + "\n```")["direction"] == "long"
    assert _json_tail('Draft: {"strategies": []}\nFinal:\n' + plan)["invalidation"] == "x"   # the last plan wins
    assert _json_tail("no plan here {oops}") is None


def test_fallback_says_why(monkeypatch):
    import json
    from gemini_tradingagents import brain, stages
    monkeypatch.setattr(stages, "trading_agents_raw", lambda q, dry_run=False: {
        "stage": "TradingAgents", "status": "ok", "model": "m", "command": "", "output": "long essay, no json", "stderr": ""})

    class LLM:
        def ask(self, *a, **k):
            return json.dumps({"direction": "long", "thesis": "t", "strategies": [{"name": "s", "rules": "r"}], "invalidation": "i"})
    plan, stage = brain.think(LLM(), "AAPL", "snapshot")
    assert stage["status"] == "ok (direct Gemini)" and "no JSON plan" in stage["stderr"] and "long essay" in stage["stderr"]


def test_root_copy_of_last_backtest_is_not_a_strategy(tmp_path, monkeypatch):
    """Vibe copies the last backtest's artifacts into the run root; the 11:25 AAPL report showed it as a second 'Strategy 1'."""
    run_dir = tmp_path / "runs" / "r3"
    s2_row = "0.031,-0.169,0.31,0.168,27,0.444,1.27,15.7,0.336,1.4489,-0.334,-1.281,-0.71"
    _art(run_dir, s2_row)                                                     # root copy, identical to s2
    _art(run_dir / "s1", "-0.023,-0.341,-0.12,-0.111,41,0.512,0.85,7.0,0.229,1.4489,-0.334,-1.56,-0.92")
    _art(run_dir / "s2", s2_row)
    out = stages.backtest_summary(run_dir, ("Pullback", "Donchian"))
    assert out.count("trades 27") == 1 and out.count("Strategy 1:") == 1 and "[.]" not in out
    assert "Strategy 1: Pullback  [s1]" in out and "Strategy 2: Donchian  [s2]" in out
    other = tmp_path / "runs" / "r4"
    _art(other, s2_row)                                                       # a root file with no s-folders
    assert "unlabelled backtest  [.]" in stages.backtest_summary(other, ("Pullback",))
