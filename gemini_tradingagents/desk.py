"""One command, four models, three proven repos, one verdict.

gemini-tradingagents AAPL:
  1. Hydrogen -> Vibe-Trading   2. Argon -> ai-hedge-fund   3. Neon -> TradingAgents   4. Carbon (ADK) judge
  then hard Python rules, then a target position (entry, stop, Target 1 at 1R, Target 2) for the optional Alpaca PAPER order.
"""
import json
import math
import os
from datetime import datetime, timezone

from pathlib import Path

from . import brain, data, laws, options_map, rules, stages
from .judge import SCHEMA as JUDGE_SCHEMA, judge
from .roles import model_for


def add_targets(v, fallback_rr=2.5):
    """Two targets from the judge's levels: Target 1 at 1R, Target 2 = the judge's target (or 2.5R if it gave none).
    The reward:risk rule then checks Target 2."""
    try:
        e, s = float(v["entry"]), float(v["stop"])
    except (KeyError, TypeError, ValueError):
        return v
    if v.get("decision") not in ("long", "short") or e == s:
        return v
    if v.get("exit_mode") == "trailing":   # no fixed target: the trailing stop decides the exit
        v["target_1"] = v["target_2"] = v["target"] = None
        return v
    sg, r = (1 if v["decision"] == "long" else -1), abs(e - s)
    try:
        t2 = float(v["target"])
    except (KeyError, TypeError, ValueError):
        t2 = e + sg * fallback_rr * r
    v["target_1"], v["target_2"], v["target"] = round(e + sg * r, 6), t2, t2
    return v


def sizing(plan, m, capital):
    """Position size and reward:risk computed in Python from the judge's levels."""
    try:
        e, s = float(plan["entry"]), float(plan["stop"])
    except (KeyError, TypeError, ValueError):
        return {}
    try:
        t = float(plan["target"])
    except (KeyError, TypeError, ValueError):
        if plan.get("exit_mode") != "trailing":
            return {}
        t = None
    md = rules.mandate()
    per_unit = abs(e - s)
    if not per_unit:
        return {}
    if rules.levels_sizing(md):       # the stop is a price level; size by the position cap, the loss follows from it
        qty = capital * md["max_position_pct"] / 100 / e
        risk_usd = qty * per_unit
    else:
        risk_usd = capital * md["max_risk_pct"] / 100
        qty = risk_usd / per_unit
    return {"risk_usd": risk_usd, "risk_per_unit": per_unit, "quantity": qty, "position_usd": qty * e,
            "position_pct_capital": qty * e / capital * 100, "reward_risk": abs(t - e) / per_unit if t is not None else None,
            "stop_in_atr": per_unit / m["atr14"] if m.get("atr14") else None, "entry_vs_last_pct": (e / m["last_close"] - 1) * 100}


def data_pack(sym, mtxt, vibe, out_dir, stamp, plan_txt="", gex_txt=""):
    """One pack for every later stage: Python metrics (Yahoo, as-of date inside) + Vibe-Trading's output. Saved as JSON and Markdown."""
    pack = {"symbol": sym, "neon_plan": plan_txt, "python_metrics": {"source": "Yahoo Finance chart endpoint, computed by gemini-tradingagents", "text": mtxt},
            "vibe_trading": {"model": vibe.get("model"), "status": vibe["status"], "output": vibe["output"]},
            "options_positioning": gex_txt or None}
    md = f"# Data pack {sym}\n\n## Neon plan\n{plan_txt}\n\n## Python metrics (Yahoo Finance)\n```\n{mtxt}\n```\n\n## Vibe-Trading ({vibe.get('model')}, {vibe['status']})\n{vibe['output'] or '(no output)'}\n"
    if gex_txt:
        md += f"\n## Options positioning (your GEX/VEX input)\n```\n{gex_txt}\n```\n"
    out = Path(out_dir)
    (out / f"{sym}-{stamp}-datapack.json").write_text(json.dumps(pack, indent=1), encoding="utf-8")
    (out / f"{sym}-{stamp}-datapack.md").write_text(md, encoding="utf-8")
    return md


DEBATE = """You are an investment committee in one pass: a bull advocate, a bear advocate, a risk officer and a
portfolio manager. Asset: {sym}. Debate the lead analyst's thesis against the data pack. Use only numbers in the pack.
Write: BULL (3 points), BEAR (3 points), RISK (3 points with numbers), PM DECISION (long / short / no trade, size
small / normal / none, and why). The risk officer must answer: who is on the other side of this trade and why,
which risks are we paid for and which are not, and what happens if price gaps through the stop. Under 400 words.

LEAD ANALYST PLAN
{plan}

DATA PACK
{pack}"""


def argon_debate(llm, sym, plan_txt, pack, dry_run=False):
    """--fast: one Argon call instead of Vibe-Trading's 4-agent committee."""
    model = model_for("analyst")
    try:
        text = llm.ask("committee (one call)", model, "You run a buy-side investment committee.",
                       DEBATE.format(sym=sym, plan=plan_txt, pack=pack[:16_000]))
        return {"stage": "Investment committee (one Argon call)", "status": "ok", "model": model, "command": "", "output": text, "stderr": ""}
    except Exception as e:
        return {"stage": "Investment committee (one Argon call)", "status": "failed", "model": model, "command": "", "output": "", "stderr": str(e)[:600]}


def run(llm, sym, out_dir, capital=10_000, dry_run=False, only=None, deep=False, fast=False, gex=None, earnings=None):
    sym = sym.upper()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    from .watch import finished_bars
    bars, dropped = finished_bars(sym, data.daily_bars(sym))   # never trade on half a session
    m = data.metrics(bars)
    mtxt = data.fmt_metrics(m) + ("\n(Today's unfinished session bar was ignored: run after the US close for final prices.)"
                                  if dropped else "")
    # Volatility state and calendar: which side of the dealer positioning is active, and when the maps are least reliable
    vix = None
    if not dry_run:
        try:
            vix = [b[4] for b in finished_bars(data.VIX, list(data.vix_bars()))[0]]
        except Exception:
            vix = None
    earn = ({"next": earnings, "last": None, "source": "--earnings"} if earnings else
            data.next_earnings(sym) if not dry_run else None)
    vol = data.vol_context(bars, vix, earn)
    vtxt = data.fmt_vol_context(vol)
    # 0. Your GEX/VEX heatmap, read once into levels and checked in Python. Only a fresh, matching map is used.
    gmap, gstage = (None, None)
    if gex:
        from . import autocrop
        gpaths, crop_notes, granges = (autocrop.prepare(sym, gex.get("paths", ()), m.get("last_close"),
                                                        options_map.window_for(sym, m.get("last_close"), m.get("atr14")), out_dir,
                                                        with_ranges=True)
                                       if not dry_run else (list(gex.get("paths", ())), [], None))
        gmap, gstage = options_map.read(llm, sym, m.get("last_close"), gpaths, gex.get("notes", ()),
                                        gex.get("as_of"), dry_run, last_bar_date=m.get("date"), atr=m.get("atr14"),
                                        ranges=granges)
        if gmap is not None and crop_notes:
            gmap["warnings"] = list(gmap.get("warnings") or []) + crop_notes
    if gstage and gstage.get("raw"):   # Gemini's raw answer, to compare with your screenshot
        (Path(out_dir) / f"{sym}-{stamp}-gex-read.json").write_text(json.dumps(gstage["raw"], indent=1), encoding="utf-8")
    gtxt = options_map.as_text(gmap)
    sec = ""
    if os.environ.get("SEC_USER_AGENT") and not data.is_crypto(sym) and not dry_run:
        try:   # free US filings data (SEC EDGAR); needs SEC_USER_AGENT="Your Name your@email" in .env
            sec = data.sec_facts(sym)
        except Exception as e:
            sec = f"SEC filings not loaded: {str(e)[:120]}"
    ctx = mtxt + "\n\n" + vtxt + ("\n\n" + gtxt if gtxt else "") + ("\n\n" + sec if sec else "")   # what Neon and Carbon read
    todo = only or ["brain", "vibe", "committee"] + (["aihf"] if stages.has_aihf_data() else [])
    st = []
    # 1. Neon is the brain and runs first: thesis + test plan
    if "brain" in todo:
        plan, brain_stage = brain.think(llm, sym, ctx, dry_run)
        st.append(brain_stage)
    else:
        plan = dict(brain.DEFAULT_PLAN)
    ptxt = brain.plan_text(plan)
    # 2. Hydrogen backtests Neon's plan, 3. Argon's committee debates, at the same time
    from concurrent.futures import ThreadPoolExecutor
    iters = os.environ.get("GD_VIBE_MAX_ITER_FAST", "4") if fast else None
    with ThreadPoolExecutor(2) as ex:
        # Vibe backtests only Neon's first GD_VIBE_MAX_STRATEGIES strategies (default 2) so it can finish its steps
        nmax = int(os.environ.get("GD_VIBE_MAX_STRATEGIES", "2"))
        vplan = brain.plan_text(plan, nmax)
        vnames = tuple(x.get("name", "?") for x in plan.get("strategies", [])[:nmax])
        f_vibe = ex.submit(stages.vibe_trading, sym, dry_run, deep, vplan, iters, vnames) if "vibe" in todo else None
        f_com = ex.submit(stages.committee, sym, dry_run) if "committee" in todo and not fast else None
        vibe = f_vibe.result() if f_vibe else {"stage": "Vibe-Trading", "status": "not run", "output": "", "model": ""}
        com = f_com.result() if f_com else None
    if "vibe" in todo:
        st.append(vibe)
    pack_md = data_pack(sym, mtxt + "\n\n" + vtxt + ("\n\n" + sec if sec else ""), vibe, out_dir, stamp, ptxt, gtxt)
    if com:
        st.append(com)
    if fast and "committee" in todo:
        st.append(argon_debate(llm, sym, ptxt, pack_md, dry_run))
    if "aihf" in todo:
        st.append(stages.ai_hedge_fund(sym, out_dir, dry_run))
    mand = rules.mandate()
    try:
        verdict, engine = judge(llm, sym, ctx, st, mand, dry_run)
    except Exception as e:
        verdict, engine = {"verdict": "NO-GO", "decision": "no trade", "reasons": [f"judge failed: {str(e)[:300]}"]}, "failed"
    # limits are frozen: keep only the fields the judge is allowed to return (no limit or kill-switch fields)
    verdict = {k: x for k, x in verdict.items() if k in JUDGE_SCHEMA["properties"]}
    verdict = add_targets(verdict)
    calc = sizing(verdict, m, capital)
    backtests = vibe.get("backtests") or []
    rv, rreasons, factor = rules.check(verdict, calc, capital, backtests=backtests)
    stale = rules.signal_age(verdict, backtests, bars, m.get("atr14"))
    if stale:
        rv, rreasons = "NO-GO", rreasons + [stale]
    if calc and factor < 1:
        for k in ("quantity", "position_usd", "position_pct_capital"):
            calc[k] *= factor
    final = rules.combine(rv, verdict.get("verdict", "NO-GO"))
    com_txt = next((s["output"] for s in st if "ommittee" in s["stage"] and s["status"] == "ok" and s.get("output")), None)
    hist = None
    try:
        from . import score
        if (Path(out_dir) / "journal.csv").exists():
            hist = score.history(score.resolve_all(Path(out_dir) / "journal.csv", data.daily_bars))
    except Exception:
        hist = None
    lv, lres, lfactor, lnums = laws.check(verdict, calc, m, capital, sym, committee_text=com_txt,
                                          plan_direction=plan.get("direction"), backtest_text=vibe.get("output", ""), history=hist,
                                          backtests=backtests, options=gmap)
    if calc and lfactor < 1:
        for k in ("quantity", "position_usd", "position_pct_capital"):
            calc[k] *= lfactor
    final = laws.combine(final, lv)
    full = [f"# {sym} · every agent's full output · {stamp}\n"]
    for s_ in ([gstage] if gstage else []) + st:
        full.append(f"## {s_['stage']} · {s_.get('model', '')} · {s_['status']}\n\n"
                    + (s_.get("full_output") or s_.get("output") or "(no output)")
                    + (f"\n\n### Error output\n{s_['stderr']}" if s_.get("stderr") else "") + "\n")
    agents_file = Path(out_dir) / f"{sym}-{stamp}-agents.md"
    try:
        agents_file.write_text("\n".join(full), encoding="utf-8")
    except OSError:
        agents_file = None
    order = None
    if final in ("GO", "GO SMALLER") and calc:
        order = {"symbol": sym, "side": "buy" if verdict["decision"] == "long" else "sell", "qty": round(calc["quantity"], 6),
                 "entry": float(verdict["entry"]), "stop": float(verdict["stop"]), "target_1": verdict.get("target_1"),
                 "target_2": verdict.get("target_2"), "target": verdict.get("target_2"), "verdict": final,
                 "exit_mode": verdict.get("exit_mode") or "target"}
        if rules.account()["whole_shares"]:
            whole = math.floor(calc["quantity"] + 1e-9)
            if whole < 1:
                rreasons.append(f"one whole share risks ${calc['risk_per_unit']:,.2f}, more than the ${calc['quantity'] * calc['risk_per_unit']:,.2f} "
                                "allowed (GD_WHOLE_SHARES=1): no order")
                final, order = "NO-GO", None
            else:
                order["qty"] = whole
    if order and order["exit_mode"] == "trailing":
        ta = float(verdict.get("trail_atr") or 0)
        order.update(trail_atr=ta, trail_amount=round(ta * m["atr14"], 2), max_hold_days=verdict.get("max_hold_days"),
                     strategy=verdict.get("strategy"))
    shadows = shadow_candidates(final, order, verdict, backtests, com_txt, m) if not dry_run else []
    gex_read = map_read(gmap, vol, verdict, order, shadows, backtests, bars, m, out_dir=out_dir)
    paths_file = None
    if gmap and gmap.get("use") and gmap.get("features") and not dry_run:
        from . import paths, playbook
        try:
            paths_file = paths.write(Path(out_dir) / f"{sym}-{stamp}-paths.html", sym, bars, gmap["features"], gmap.get("cells"),
                                     playbook.vol_of(vol), "(full run)")
        except Exception:
            paths_file = None
    opt = None
    # options translation (observe mode, logged, never ordered): for every order, and in a cash account also for a short
    # the judge liked but the account cannot take (a long put is the only bearish trade there)
    cash_short = (rules.account()["mode"] == "cash" and verdict.get("decision") == "short"
                  and verdict.get("verdict") in ("GO", "GO SMALLER") and calc)
    src = order or ({"side": "sell", "entry": float(verdict["entry"]), "stop": float(verdict["stop"]),
                     "target_1": verdict.get("target_1"), "max_hold_days": verdict.get("max_hold_days")} if cash_short else None)
    if src and not dry_run:
        from . import optrade
        try:
            tr = (gex_read or {}).get("trades") or []
            opt = optrade.run({"symbol": sym, "side": "long" if src["side"] == "buy" else "short", "entry": src["entry"],
                               "stop": src["stop"], "target": src.get("target_1"), "hold_days": src.get("max_hold_days"),
                               "source": "judge" if order else "judge (short, as a put)"}, out_dir, capital=capital, f=gmap["features"] if gmap and gmap.get("use") else None,
                              atr=m.get("atr14"), earnings=(earn or {}).get("next"),
                              playbook_tag=(tr[0].get("playbook") or "") if tr else "", session=m.get("date"))
        except Exception as e:
            opt = {"error": str(e)[:200]}
    return {"options_trade": opt, "plan_txt": ptxt, "symbol": sym, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "metrics_txt": mtxt,
            "metrics": {k: m.get(k) for k in ("last_close", "date", "atr14")}, "vol": vol, "vol_txt": vtxt, "stages": st, "judge": verdict, "judge_engine": engine, "calc": calc,
            "rules": {"verdict": rv, "reasons": rreasons, "size_factor": factor},
            "laws": {"verdict": lv, "results": lres, "size_factor": lfactor, "numbers": lnums}, "final": final, "order": order,
            "options_map": gmap, "options_stage": gstage, "agents_file": str(agents_file) if agents_file else None,
            "shadows": shadows, "gex_read": gex_read, "paths_file": paths_file}


def laws_table(r):
    rows = (r.get("laws") or {}).get("results") or []
    if not rows:
        return "- (not checked)"
    icon = {"pass": "pass", "cut": "SIZE CUT", "fail": "FAIL"}
    return "\n".join(f"- {icon[x['status']]} · {x['name']}: {x['detail']} ({x['source']})" for x in rows)


def report_md(r, usage_table):
    b = lambda xs: "\n".join(f"- {x}" for x in (xs or [])) or "- (none)"
    j = r["judge"]
    calc = "\n".join(f"- {k.replace('_', ' ')}: {v:,.2f}" for k, v in r["calc"].items() if isinstance(v, (int, float))) or "- no complete levels"
    sec = []
    for s in r["stages"]:
        sec.append(f"""### {s['stage']} · {s.get('model', '')} · {s['status']}
Command: `{s['command'] or '(not run)'}`

```
{(s['output'] or s.get('stderr') or '(no output)')[:6000]}
```""" + (f"""
Error output ({s['status']}):
```
{s['stderr'][-2000:]}
```""" if s.get("output") and s.get("stderr") and s["status"] != "ok" else ""))
    return f"""# {r['symbol']} · gemini-tradingagents

{r['generated']}. Research and paper trading only. Not financial advice.

## Final verdict: **{r['final']}**
Hard rules (Python): **{r['rules']['verdict']}**
{b(r['rules']['reasons'])}

Trading laws (Python): **{(r.get('laws') or {}).get('verdict', 'n/a')}**
{laws_table(r)}

Judge ({model_for('judge')}, {r['judge_engine']}): **{j.get('verdict', 'n/a')}**, {j.get('decision', 'n/a')} · entry {j.get('entry')} · stop {j.get('stop')} · {exit_text(j)}
{b(j.get('reasons'))}

Where the systems disagree:
{b(j.get('conflicts'))}

Computed in Python:
{calc}

## Target position (input for `--paper`)
```
{json.dumps(r['order'], indent=1) if r['order'] else 'none: verdict is ' + r['final']}
```

## Shadow trades (recorded, not taken)
{shadow_text(r)}

## GEX/VEX read (observe mode: not given to the judge, changes no verdict)
{map_read_text(r)}{chr(10) + chr(10) + "Path chart: " + r["paths_file"] if r.get("paths_file") else ""}

## Options (observe mode: logged, never ordered)
{options_trade_text(r)}

## Revisit if (checked daily by `gemini-tradingagents watch`, free)
{revisit_text(j)}

## Your GEX/VEX input
{options_section(r)}

## Neon's thesis and test plan
{r['plan_txt']}

## What each system said (in pipeline order)
Each section is cut at 6,000 characters; the complete text is in `{Path(r['agents_file']).name if r.get('agents_file') else 'n/a'}`.

""" + "\n\n".join(sec) + f"""

## Price metrics (Python)
```
{r['metrics_txt']}
```

## Volatility and calendar (Python)
```
{r.get('vol_txt') or 'not computed'}
```

## Cost
{tool_cost_table(r['stages'])}

Direct Gemini calls by gemini-tradingagents:
{usage_table}

List prices per 1M tokens (input/output) used here: {price_note()}. Cached input is billed lower by Google, so real cost is at or below these numbers.
"""


def shadow_candidates(final, order, verdict, backtests, committee_text, m):
    """Trades the desk did not take, recorded so `score` can show later whether the NO-GO was right. Never orders.
    Sources: a backtested strategy whose signal is live on the last bar, the committee's direction, and the judge's
    own trade when the rules or laws blocked it. Each is settled the same way (see score.resolve_shadow)."""
    if order or final != "NO-GO":
        return []
    last, atr = m.get("last_close"), m.get("atr14")
    if not last or not atr or atr != atr:
        return []
    k = float(os.environ.get("GD_SHADOW_STOP_ATR", "2"))
    std = lambda side: {"side": side, "entry": round(last, 4), "stop": round(last - k * atr if side == "long" else last + k * atr, 4)}
    out = []
    for b in backtests or []:
        if b.get("signal_now") in ("long", "short"):
            out.append({"source": f"strategy {b.get('index')}: {b.get('name')}", **std(b["signal_now"])})
    if committee_text:
        cdir = laws.committee_view(committee_text)[0]
        if cdir in ("long", "short"):
            out.append({"source": "committee", **std(cdir)})
    if verdict.get("decision") in ("long", "short") and str(verdict.get("verdict", "")).startswith("GO"):
        try:
            e, s = float(verdict["entry"]), float(verdict["stop"])
            out.append({"source": "judge (blocked by rules/laws)", "side": verdict["decision"], "entry": e, "stop": s})
        except (KeyError, TypeError, ValueError):
            pass
    return out


def map_read(gmap, vol, verdict, order, shadows, backtests, bars, m, out_dir=None):
    """Playbook read (observe mode): labels for the trade taken, or for each shadow candidate. Never changes a verdict."""
    from . import playbook
    f = (gmap or {}).get("features") if gmap and gmap.get("use") else None
    names = {b.get("index"): b.get("name") for b in backtests or []}
    cands = []
    if order or (str(verdict.get("verdict", "")).startswith("GO") and verdict.get("decision") in ("long", "short")):
        cands.append({"source": "judge", "side": verdict.get("decision"), "entry": verdict.get("entry"), "stop": verdict.get("stop"),
                      "name": names.get(verdict.get("strategy")) or ""})
    else:
        cands += [{**s, "name": s["source"]} for s in shadows or []]
    try:
        from . import market
        b = market.backdrop(out_dir, m.get("date")) if out_dir and m.get("date") else None
        st = playbook.structure(f, vol)
        st["market"] = b["label"] if b else ""
        return {"structure": st, "market": b,
                "trades": [market.apply(playbook.read(f, vol, c, bars, m.get("atr14")), b) for c in cands]}
    except Exception as e:   # observe-only context: never lose a run over it
        return {"structure": {"available": False, "vol_state": "n/a"}, "trades": [], "error": str(e)[:160]}


def map_read_text(r):
    from . import playbook
    g = r.get("gex_read")
    if not g:
        return "- not computed"
    from . import market
    mk = "\n\nMarket backdrop (latest logged index maps):\n" + market.text(g.get("market")) if "market" in g else ""
    return playbook.text(g["structure"], g["trades"]) + (f"\n- (read error: {g['error']})" if g.get("error") else "") + mk


def options_trade_text(r):
    o = r.get("options_trade")
    if not o:
        return "- none (no GO order to translate)"
    if o.get("error"):
        return f"- translator failed: {o['error']}"
    from . import optrade
    return optrade.text(o)


def shadow_text(r):
    sh = r.get("shadows") or []
    if not sh:
        return "- none"
    days = os.environ.get("GD_SHADOW_DAYS", "20")
    return "\n".join(f"- {x['source']}: {x['side']} from {x['entry']:,.2f}, stop {x['stop']:,.2f}" for x in sh) + (
        f"\n\nNot orders. `gemini-tradingagents score` settles them (stop, or exit after {days} trading days) to show "
        "whether the NO-GO was right.")


def revisit_text(j):
    rv = j.get("revisit_if") or []
    if not rv:
        return "- (none given)"
    f = lambda c: {"signal": f"strategy {c.get('strategy')} signal turns on", "close_above": f"daily close above {c.get('level')}",
                   "close_below": f"daily close below {c.get('level')}"}.get(c.get("kind"), "event")
    return "\n".join(f"- {f(c)}: {c.get('note', '')}" for c in rv)


def exit_text(j):
    if j.get("exit_mode") == "trailing":
        hold = f", time stop {j.get('max_hold_days'):g} days" if isinstance(j.get("max_hold_days"), (int, float)) else ""
        return (f"exit: trailing stop {j.get('trail_atr')} x ATR14 from the highest close (strategy {j.get('strategy')}{hold}), "
                "no fixed target")
    return f"Target 1 {j.get('target_1')} · Target 2 {j.get('target_2')}"


def options_section(r):
    s, g = r.get("options_stage"), r.get("options_map")
    if not s:
        return "- none (add --gex heatmap.png or --gex-note \"...\")"
    head = f"Status: **{s['status']}** · read by {s.get('model', '')} · {s.get('command', '')}"
    if g:
        head += f" · as of {g.get('as_of')} ({g.get('as_of_source')}, {g.get('age_hours')} h old)"
    body = s.get("output") or s.get("stderr") or "(no output)"
    return head + "\n\n```\n" + body[:4000] + "\n```" + ("" if not g or g.get("use") else
        "\n\nThis map was NOT passed to Neon or the judge.")


def run_cost(r, usage_rows):
    """List-price cost of a run: the tools' own token counts plus the direct Gemini calls."""
    from .roles import PRICES
    total = sum(row[4] for row in usage_rows)
    for s in r.get("stages", []):
        u = s.get("usage")
        if u:
            pin, pout = PRICES.get(s.get("model", ""), (0, 0))
            total += u.get("input_tokens", 0) / 1e6 * pin + u.get("output_tokens", 0) / 1e6 * pout
    return total


def price_note():
    from .roles import PRICES
    return "; ".join(f"{m} ${p[0]:g}/${p[1]:g}" for m, p in PRICES.items())


def tool_cost_table(stages_):
    from .roles import PRICES
    rows = ["| Stage | Model | Calls | Input tokens | Cached | Output tokens | List price (USD) |", "|---|---|---|---|---|---|---|"]
    for s in stages_:
        u = s.get("usage")
        if not u:
            continue
        pin, pout = PRICES.get(s.get("model", ""), (0, 0))
        usd = u["input_tokens"] / 1e6 * pin + u["output_tokens"] / 1e6 * pout
        rows.append(f"| {s['stage']} | {s.get('model', '')} | {u.get('calls', '')} | {u['input_tokens']:,} | {u.get('cache_read_tokens', 0):,} | {u['output_tokens']:,} | {usd:.3f} |")
    return "\n".join(rows) if len(rows) > 2 else "(no tool usage reported)"
