"""Neon runs first: the brain. From the ticker and a free price snapshot it writes the thesis and the test plan
that Hydrogen backtests and Argon's committee debates. TradingAgents does the research when it is installed;
otherwise the same question goes straight to Gemini 4 Neon. If Neon fails, a default plan keeps the run going.
"""
import json
import re

from . import stages
from .llm import parse_json
from .roles import model_for

PLAN_SCHEMA = {"type": "OBJECT", "properties": {
    "direction": {"type": "STRING", "enum": ["long", "short", "neutral"]},
    "horizon": {"type": "STRING"},
    "thesis": {"type": "STRING"},
    "strategies": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"name": {"type": "STRING"}, "rules": {"type": "STRING"}}}},
    "key_risks": {"type": "ARRAY", "items": {"type": "STRING"}},
    "invalidation": {"type": "STRING"}},
    "required": ["direction", "thesis", "strategies", "invalidation"]}

DEFAULT_PLAN = {"direction": "neutral", "horizon": "2-6 weeks", "source": "default (Neon unavailable)",
                "thesis": "No thesis from Neon; test plain trend-following against buy-and-hold.",
                "strategies": [{"name": "buy_and_hold", "rules": "buy at the start, hold to the end"},
                               {"name": "sma_20_50", "rules": "long when SMA20 > SMA50, flat otherwise"}],
                "key_risks": [], "invalidation": "n/a"}

ASK = """You are the lead analyst (the brain) of a trading desk. Asset: {sym}.
Free price snapshot computed by Python from Yahoo Finance:
{snapshot}

Write the desk's working thesis for the next 2-6 weeks and a TEST PLAN that a backtester will run on daily data.
First say WHY you would trade at all and what the edge is, in at most five sentences, and who would be on the
other side of the trade. Then pick exactly {n_strat} simple, mechanical strategies, most important first (only {n_strat} will be backtested), that would prove or disprove the thesis (exact rules: indicators, periods,
entry, exit). Name the key risks and what would prove the thesis wrong. Use only the numbers above or your own tool
results; do not invent prices.
The desk's backtester is fixed: {years} years of daily bars, {cost} bps per side in costs (commission + slippage),
fixed rules with no parameter fitting, and a walk-forward check over 3 consecutive windows. Write rules that fit that
set-up; do not ask for other fees, histories, train/test splits or embargoes. Strategies need at least 30 trades over
that history, and signals may only use data available before the bar they trade.
End your answer with one JSON object with keys: direction (long|short|neutral), horizon, thesis, edge, other_side,
strategies (list of {{name, rules}}), key_risks (list), invalidation. Base any quantitative invalidation only on
the strategies you list."""


def _json_tail(text):
    """The last JSON object in the answer that has a "strategies" key. Each "{" is tried as the start of an object, from
    the end backwards; the old greedy regex ran from the FIRST "{" to the last "}", so a single brace earlier in the
    answer (e.g. "a {name, rules} pair") made the plan unreadable and Neon fell back to direct Gemini."""
    t = text or ""
    dec = json.JSONDecoder()
    i = t.rfind("{")
    while i != -1:
        try:
            j, _ = dec.raw_decode(t, i)
            if isinstance(j, dict) and "strategies" in j:
                return j
        except json.JSONDecodeError:
            pass
        i = t.rfind("{", 0, i)
    return None


def think(llm, sym, snapshot, dry_run=False):
    """Returns (plan dict, stage dict for the report)."""
    import os
    q = ASK.format(sym=sym, snapshot=snapshot, n_strat=max(1, int(os.environ.get("GD_VIBE_MAX_STRATEGIES", "2"))),
                   years=os.environ.get("GD_VIBE_YEARS", "10"), cost=10)
    ta = stages.trading_agents_raw(q, dry_run)
    plan = _json_tail(ta.get("output", "")) if ta["status"] == "ok" else None
    if plan:
        plan["source"] = "TradingAgents on " + model_for("strategist")
        return plan, ta
    stage = {**ta, "stage": "Neon brain (TradingAgents not available)" if ta["status"] in ("not available", "not installed") else ta["stage"]}
    if ta["status"] == "ok":   # TradingAgents answered but no plan could be read: say so, keep the end of its answer
        stage["stderr"] = ("TradingAgents finished but its answer had no JSON plan with a 'strategies' key; "
                           "end of its answer:\n" + (ta.get("output") or "")[-1500:])
    elif ta["status"] not in ("not available", "not installed", "dry-run"):
        stage["stderr"] = f"TradingAgents status: {ta['status']}\n" + (ta.get("stderr") or "")
    try:
        text = llm.ask("brain", model_for("strategist"), "You are the lead analyst of a trading desk.", q, schema=PLAN_SCHEMA)
        plan = parse_json(text)
        if "strategies" in plan and not plan.get("dry_run"):
            plan["source"] = "direct Gemini (" + model_for("strategist") + ")"
            return plan, {**stage, "status": "ok (direct Gemini)", "output": json.dumps(plan, indent=1)}
        raise ValueError("no plan in the answer")
    except Exception as e:
        return dict(DEFAULT_PLAN), {**stage, "status": "failed: default plan used", "output": "", "stderr": str(e)[:600]}


def plan_text(plan, max_strategies=3):
    lines = [f"Direction: {plan.get('direction')} · horizon {plan.get('horizon', 'n/a')} · source: {plan.get('source', 'n/a')}",
             f"Thesis: {plan.get('thesis', '')}", "Strategies to backtest:"]
    lines += [f"- {s.get('name', '?')}: {s.get('rules', '')}" for s in plan.get("strategies", [])[:max_strategies]]
    if plan.get("key_risks"):
        lines.append("Key risks: " + "; ".join(plan["key_risks"][:5]))
    lines.append(f"Proven wrong if: {plan.get('invalidation', 'n/a')}")
    return "\n".join(lines)
