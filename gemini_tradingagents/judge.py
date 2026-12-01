"""Carbon: the final judge, built on Google's Agent Development Kit (google/adk-python, Apache-2.0).

It reads the three repos' outputs plus numbers computed in Python and proposes one target position.
Hard Python rules (rules.py) run on that proposal afterwards and can only make it stricter.
If google-adk is not installed, the same prompt goes through gemini_tradingagents.llm (plain HTTPS).
"""
import asyncio
import json

from .llm import parse_json
from .roles import model_for

SCHEMA = {"type": "OBJECT", "properties": {
    "verdict": {"type": "STRING", "enum": ["GO", "NO-GO", "GO SMALLER"]},
    "decision": {"type": "STRING", "enum": ["long", "short", "no trade"]},
    "entry": {"type": "NUMBER", "nullable": True}, "stop": {"type": "NUMBER", "nullable": True}, "target": {"type": "NUMBER", "nullable": True},
    "reasons": {"type": "ARRAY", "items": {"type": "STRING"}}, "conflicts": {"type": "ARRAY", "items": {"type": "STRING"}},
    "fixes": {"type": "ARRAY", "items": {"type": "STRING"}},
    "p_win": {"type": "NUMBER", "nullable": True}, "thesis": {"type": "STRING"}, "edge": {"type": "STRING"},
    "other_side": {"type": "STRING"}, "invalidation": {"type": "STRING"},
    "paid_risks": {"type": "ARRAY", "items": {"type": "STRING"}}, "unpaid_risks": {"type": "ARRAY", "items": {"type": "STRING"}},
    "confidence": {"type": "STRING", "enum": ["low", "medium", "high"]},
    "oos_end": {"type": "STRING", "nullable": True}, "backtest_recent_return": {"type": "NUMBER", "nullable": True},
    "backtest_older_return": {"type": "NUMBER", "nullable": True}, "embargo_bars": {"type": "NUMBER", "nullable": True},
    "max_lookback_bars": {"type": "NUMBER", "nullable": True}, "horizon_bars": {"type": "NUMBER", "nullable": True},
    "exit_mode": {"type": "STRING", "enum": ["target", "trailing"]},
    "strategy": {"type": "NUMBER", "nullable": True}, "trail_atr": {"type": "NUMBER", "nullable": True},
    "max_hold_days": {"type": "NUMBER", "nullable": True},
    "revisit_if": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "kind": {"type": "STRING", "enum": ["signal", "close_above", "close_below", "other"]},
        "strategy": {"type": "NUMBER", "nullable": True}, "level": {"type": "NUMBER", "nullable": True},
        "note": {"type": "STRING"}}, "required": ["kind", "note"]}}},
    "required": ["verdict", "decision", "reasons", "p_win", "thesis", "edge", "other_side", "invalidation", "unpaid_risks"]}

INSTRUCTION = """You are the risk manager and final judge of a trading research desk. Several systems studied the same
asset; each section below starts with "=== <stage name> ===" for the system that wrote it (for example TradingAgents
or the Neon brain, Vibe-Trading for backtests, an investment committee, ai-hedge-fund). Name systems exactly as those
headers do, and never cite a system that has no section below: if ai-hedge-fund did not run, do not mention it.
You also get price metrics computed in Python and the desk's hard rules.
Decide ONE target position or no trade. Rules:
- Use only numbers that appear in the inputs. Never invent prices or results.
- If the systems disagree, say where in `conflicts` and lean to the more cautious reading.
- A backtest that fails its walk-forward or Monte Carlo check is a reason for NO-GO.
- The stop must sit beyond normal noise (compare with ATR14) and reward:risk must be at least the rule minimum.
- Hard rules are binding: you may be stricter, never looser.
Trading laws (checked again in Python after you; a missing field means NO-GO):
- Know why you trade: `thesis` in one or two sentences and `invalidation`, the price or event that proves it wrong.
- Explain the edge in at most five sentences (`edge`). A backtest or a model is not an edge; say why the market is wrong.
- Adverse selection: `other_side` says who is selling to you (or buying from you) and why they are willing to.
  If the answer is "someone who knows more", do not trade.
- `p_win`: your calibrated probability (0-1) that Target 1 is hit before the stop. Most real edges are 0.40-0.60.
  Python subtracts a humility margin and requires positive expected value after fees and slippage.
- Take only the risks you are paid for: list them in `paid_risks`; anything else that could hit the trade (earnings,
  macro event, unlock, gap risk) goes in `unpaid_risks`. Each unpaid risk halves the size.
- Data discipline: a backtest with under 30 trades, no costs, no walk-forward window, or signals that use the same bar
  they trade, is not evidence. Say so in `reasons`. The desk's backtests use fixed rules with nothing fitted, so their
  walk-forward windows are a fair consistency test; weigh their known caveat (the rules' author may remember the
  history) rather than rejecting them for lacking a training split. A stage whose status is "ok (no metrics)" finished
  without any backtest numbers: treat it as no backtest at all. When you compare a strategy with buy-and-hold, weigh
  both total return and risk (Sharpe, max drawdown, time invested); a strategy that is in the market part of the time
  will usually trail on total return alone.
- What never happened can still happen: prefer liquid assets and stops that survive a gap.
- Copy from the backtest output, or null if it is not there (never invent): `oos_end` (last out-of-sample date,
  YYYY-MM-DD), `backtest_recent_return` and `backtest_older_return` (return of the recent and the older half, as
  decimals), `embargo_bars`, `max_lookback_bars`, `horizon_bars`.
- OPTIONS POSITIONING, when present, is the trader's own GEX/VEX heatmap; its levels were computed in Python from
  numbers copied off the map. Treat it as context for where to place levels, not as an edge or a reason to trade on
  its own. Prefer stops beyond a large positive-GEX strike rather than just in front of it; be sceptical of a target
  that lies beyond a large positive-GEX strike in the trade's direction; with negative net GEX near spot expect larger
  moves and prefer smaller size. The maps only cover the expiries they list: positioning that expires before your
  horizon ends says little about the later part of the trade, so say so when it matters. If it conflicts with the
  price data or the backtest, list that in `conflicts`. If it carries warnings or low read confidence, rely on it
  less. Cite it as "GEX map" or "VEX map" in `reasons`. Ignore it if absent.
- VOLATILITY AND CALENDAR (computed in Python) gives the VIX state (falling, rising, spike, curl down, mixed), the
  stock's own volatility trend, monthly expiry and earnings timing, plus FLAG lines. The GEX/VEX map says what dealers
  could do; the volatility state says which side of it is active. With VIX rising or spiking, positive VEX below spot
  turns into dealer selling and positive-GEX floors are less reliable; with VIX falling, the same positioning supports
  price. Do not base a trade on a volatility change that has not started. An earnings date inside the flagged window
  is an unpaid risk, and maps or backtests near it are less reliable; say so in `reasons` when it matters.
- Exit mode. "target" (the default): entry, stop and a target, and Python checks reward:risk. "trailing": only for a
  trend strategy from BACKTEST RESULTS whose own exit is a trailing stop or a signal. Give entry, the initial stop,
  trail_atr (the trailing distance in ATR14 from the highest close since entry, as in that strategy's rules),
  max_hold_days (its time stop, or null) and strategy (its number in BACKTEST RESULTS), and leave target null. Python
  then judges the trade on that strategy's backtest instead of reward:risk (30+ trades, 2 of 3 walk-forward windows
  profitable, profit factor 1.3+, Sharpe 0.5+, positive expectancy) and halves the size if a large positive-GEX strike
  in the trade's direction, expiring within 6 weeks, lies within 1R of entry. Use the backtest's win rate as p_win.
  Never pick "trailing" just to get round reward:risk: the strategy must really exit that way. Conversely, when the
  strategy you follow exits on a signal or a trailing stop, use "trailing" and do not reject it for reward:risk against
  a target it does not use (such as a GEX level someone else named).
- A backtest block marked LATEST WINDOW LOST MONEY is weak evidence however good its 10-year totals look: the most
  recent regime is against it. Python blocks a trade that follows such a strategy (set `strategy` to the number of the
  strategy you follow in either exit mode).
- Each backtest block says whether that strategy's signal is on at the last bar. Base a trade on a strategy whose
  signal is on now and in your direction; if none is, the answer is normally no trade (say what would trigger one).
- `revisit_if` (on NO-GO and GO SMALLER, else empty): up to 3 conditions that would make a fresh full run worthwhile.
  A free daily check tests them, so make them checkable. kind "signal" with `strategy` set: that strategy in BACKTEST
  RESULTS turning on (use it only for a strategy whose backtest you would accept). kind "close_above" or "close_below"
  with `level`: a daily close beyond a price that appears in the inputs (a GEX wall, your invalidation, a breakout
  level). kind "other": an event or fact no price can show (earnings, a filing); leave level null. `note` says in one
  short sentence why it matters.
- Limits are frozen: you may not propose changing risk limits or disabling the kill switch.
Return JSON: verdict, decision, exit_mode, entry, stop, target, strategy, trail_atr, max_hold_days, p_win, thesis, edge, other_side, invalidation, paid_risks,
unpaid_risks, confidence, oos_end, backtest_recent_return, backtest_older_return, embargo_bars, max_lookback_bars,
horizon_bars, reasons (3-6, each citing a number and its source system), conflicts, fixes, revisit_if."""


def _prompt(sym, metrics_txt, stages, mandate):
    parts = [f"ASSET {sym}", f"PRICE METRICS (Python)\n{metrics_txt}", f"HARD RULES\n{json.dumps(mandate, indent=1)}"]
    for s in stages:
        body = s["output"] or f"(no output: {s['status']}; {s.get('stderr', '')[:300]})"
        parts.append(f"=== {s['stage']} ({s.get('model', '')}) status={s['status']} ===\n{body}")
    return "\n\n".join(parts)


async def _adk(model, prompt):
    import os
    # AI Studio key, not Vertex AI
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    if not os.environ.get("GOOGLE_API_KEY") and os.environ.get("GEMINI_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]
    from google.adk.agents import LlmAgent
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    agent = LlmAgent(name="carbon_judge", model=model, instruction=INSTRUCTION, output_schema=SCHEMA)
    runner = InMemoryRunner(agent=agent, app_name="gemini-tradingagents")
    session = await runner.session_service.create_session(app_name="gemini-tradingagents", user_id="desk")
    text, usage = "", [0, 0]
    async for ev in runner.run_async(user_id="desk", session_id=session.id,
                                     new_message=types.Content(role="user", parts=[types.Part(text=prompt)])):
        um = getattr(ev, "usage_metadata", None)
        if um:   # count each model response once
            usage[0] += int(getattr(um, "prompt_token_count", 0) or 0)
            usage[1] += int(getattr(um, "candidates_token_count", 0) or 0) + int(getattr(um, "thoughts_token_count", 0) or 0)
        if ev.is_final_response() and ev.content and ev.content.parts:
            text = "".join(p.text or "" for p in ev.content.parts)
    return text, usage


def judge(llm, sym, metrics_txt, stages, mandate, dry_run=False):
    """Returns (verdict dict, engine name)."""
    model = model_for("judge")
    prompt = _prompt(sym, metrics_txt, stages, mandate)
    if dry_run:
        return parse_json(llm.ask("judge", model, INSTRUCTION, prompt, schema=SCHEMA)), "dry-run"
    try:
        import google.adk  # noqa: F401
    except ImportError:
        return parse_json(llm.ask("judge", model, INSTRUCTION, prompt, schema=SCHEMA)), "gemini_tradingagents.llm (google-adk not installed)"
    import time
    t0 = time.time()
    text, (tin, tout) = asyncio.run(_adk(model, prompt))
    llm.usage.add("judge (ADK)", model, tin, tout, time.time() - t0)
    return parse_json(text), "google-adk LlmAgent"
