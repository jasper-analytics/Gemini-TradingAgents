"""gemini-tradingagents command line.

  gemini-tradingagents AAPL                     run all 4 stages, write one report
  gemini-tradingagents AAPL --only vibe,ta      run some stages (vibe, aihf, ta); the Carbon judge always runs
  gemini-tradingagents AAPL --paper             print the Alpaca PAPER order from the latest AAPL verdict
  gemini-tradingagents AAPL --paper --send      send it to Alpaca PAPER (paper-api only)
  gemini-tradingagents audit strategy.py --report backtest.txt
  gemini-tradingagents watch                  free daily check: which tickers deserve a full run today
  gemini-tradingagents options AAPL --side long --entry 352 --stop 347   prop-account options idea (observe, logged)
  gemini-tradingagents options-mark           re-price logged options ideas at the bid; close them on their exit
  gemini-tradingagents mapscore               score the logged GEX maps' claims against later prices and chance
  gemini-tradingagents shadow-backfill        shadow trades for older NO-GO reports (no model calls)
  gemini-tradingagents doctor                   what is installed, which keys are set
  gemini-tradingagents models                   which model does which job
  gemini-tradingagents --dry-run AAPL           show every command, call nothing
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .llm import Gemini
from .roles import PRICES, ROLES, model_for

JOBS = {"collector": "Vibe-Trading: data, backtest, walk-forward", "analyst": "ai-hedge-fund: investor committee",
        "strategist": "TradingAgents: deep research with sources", "judge": "ADK judge: final verdict + target position",
        "reader": "your GEX/VEX heatmaps (--gex) read into levels"}


def load_env(path=".env"):
    for p in (Path(path), Path(__file__).resolve().parent.parent / ".env"):
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if v.strip():
                        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            return


def _ver(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=60, env={**os.environ, "WSL_UTF8": "1"})
        raw = p.stdout or p.stderr
        txt = raw.decode("utf-16-le" if b"\x00" in raw else "utf-8", errors="replace").strip()  # wsl.exe may answer in UTF-16
        return txt.splitlines()[0][:90] if txt else f"exit {p.returncode}"
    except (FileNotFoundError, subprocess.TimeoutExpired, IndexError) as e:
        return f"missing ({type(e).__name__})"


def doctor():
    print("Tools:")
    from .stages import aihf_exe, vibe_exe
    for label, exe in (("vibe-trading", vibe_exe()), ("aihf (optional)", aihf_exe())):
        print(f"  {label:15s} {_ver([exe, '--version'])}  [{exe}]")
    if shutil.which("tradingagents") or platform.system() != "Windows":
        print(f"  tradingagents  {_ver(['tradingagents', '--version'])}")
    else:
        print(f"  tradingagents  (WSL) {_ver(['wsl', '-e', 'bash', '-lc', '~/.local/bin/tradingagents --version'])}")
    try:
        import google.adk
        print(f"  google-adk     {getattr(google.adk, '__version__', 'installed')}")
    except ImportError:
        print("  google-adk     missing (judge falls back to plain HTTPS)")
    print("Keys (set or not, values never printed):")
    for k in ["GEMINI_API_KEY", "FINANCIAL_DATASETS_API_KEY", "X402_WALLET_PRIVATE_KEY", "TAURIC_API_KEY", "ALPACA_KEY", "ALPACA_SECRET", "SEC_USER_AGENT"]:
        print(f"  {k:28s} {'set' if os.environ.get(k) else '-'}")


def main(argv=None):
    load_env()
    from .certs import env as ca_env
    for k, v in ca_env().items():  # same CA fix for google-adk / httpx in this process
        os.environ.setdefault(k, v)
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="gemini-tradingagents", description="Three proven trading repos, four Gemini 4 models, one verdict.")
    ap.add_argument("--dry-run", action="store_true", help="show every command, call nothing (no key needed)")
    ap.add_argument("--out", default="reports")
    cmds = {"audit", "daily", "doctor", "map", "mapscore", "models", "options", "options-mark", "overlay", "report", "scenario", "score", "shadow-backfill", "template", "watch"}
    takes_value = {"--out", "--only", "--capital", "--report", "--gex", "--gex-note", "--gex-asof", "--earnings", "--years", "--time", "--side", "--entry", "--stop",
                   "--target", "--hold", "--room", "--open-premium", "--source"}
    first = next((a for i, a in enumerate(argv) if not a.startswith("-") and (i == 0 or argv[i - 1] not in takes_value)), None)
    if first and first not in cmds:
        ap.add_argument("symbol")
        ap.add_argument("--only", help="comma list of stages: vibe, committee, ta, aihf")
        ap.add_argument("--capital", type=float, default=None, help="account size in USD (default GD_CAPITAL, else 10000)")
        ap.add_argument("--deep", action="store_true", help="heavier Vibe-Trading run (2 years, 30 steps): slower and costlier")
        ap.add_argument("--fast", action="store_true", help="cheapest: Vibe-Trading 4 steps + one Argon committee call")
        ap.add_argument("--paper", action="store_true", help="build the Alpaca PAPER order from the latest verdict")
        ap.add_argument("--send", action="store_true", help="with --paper: send it (paper-api.alpaca.markets only)")
        ap.add_argument("--trail", action="store_true", help="with --paper: after a trailing-stop trade fills, swap its fixed stop for Alpaca's trailing stop")
        ap.add_argument("--gex", action="append", default=[], metavar="FILE",
                        help="your GEX/VEX heatmap screenshot (.png/.jpg/.webp) or notes file (.txt/.md/.csv); repeatable")
        ap.add_argument("--gex-note", action="append", default=[], metavar="TEXT", help="typed GEX/VEX notes, e.g. 'call wall 600, flip 590'")
        ap.add_argument("--earnings", metavar="DATE", help="next earnings date YYYY-MM-DD, if the automatic lookup is wrong or missing")
        ap.add_argument("--gex-asof", metavar="TIME", help="when the heatmap was taken, e.g. '2026-11-30 21:45' (your local time); default: time on the map, else file time")
        args = ap.parse_args(argv)
        out = Path(args.out)
        out.mkdir(exist_ok=True)
        if args.paper:
            from .paper import paper, trail
            if args.trail:
                return trail(args.symbol, out, send=args.send)
            return paper(args.symbol, out, send=args.send)
        from .desk import report_md, run
        from .rules import account
        if args.capital is None:
            args.capital = account()["capital"]
        llm = Gemini(dry_run=args.dry_run)
        r = run(llm, args.symbol, out, args.capital, args.dry_run, args.only.split(",") if args.only else None, deep=args.deep, fast=args.fast,
                gex={"paths": args.gex, "notes": args.gex_note, "as_of": args.gex_asof} if (args.gex or args.gex_note) else None,
                earnings=args.earnings)
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        path = out / f"{r['symbol']}-{stamp}{'-dryrun' if args.dry_run else ''}.md"
        path.write_text(report_md(r, llm.usage.table()), encoding="utf-8")
        (out / f"{r['symbol']}-latest.order.json").write_text(json.dumps(
            {"order": r["order"], "final": r["final"], "generated": r["generated"], "dry_run": args.dry_run,
             "capital": args.capital, "max_position_pct": __import__("gemini_tradingagents.rules", fromlist=["mandate"]).mandate()["max_position_pct"]},
            indent=1))
        for s in r["stages"]:
            print(f"{s['stage']:14s} {s.get('model', ''):18s} {s['status']}" + (f"  $ {s['command']}" if args.dry_run else ""))
            if s["status"] in ("needs billing", "failed") and s.get("stderr"):
                print("               " + s["stderr"].splitlines()[0][:200])
        print(f"Judge          {model_for('judge'):18s} {r['judge_engine']}")
        gm = r.get("options_map")
        if gm is not None:
            print(f"GEX/VEX map    {gm.get('model', ''):18s} {'used' if gm.get('use') else 'NOT used'}"
                  + ("".join(f"\n               ! {w}" for w in gm.get("warnings", []))))
        print(f"Verdict: {r['final']}")
        o = r["order"]
        if o:
            ex = (f"trailing stop {o.get('trail_atr')} x ATR (${o.get('trail_amount')})" if o.get("exit_mode") == "trailing"
                  else f"Target 1 {o['target_1']} · Target 2 {o['target_2']}")
            print(f"{o['side'].upper()} {o['qty']} {o['symbol']} · entry {o['entry']} · stop {o['stop']} · {ex}")
        print(f"Report: {path}")
        if not args.dry_run:
            from .desk import run_cost
            cost = run_cost(r, llm.usage.rows)
            alert = float(os.environ.get("GD_RUN_COST_ALERT", "5"))
            print(f"Run cost (list price, before cache discounts): ${cost:.2f}"
                  + (f"   ! above GD_RUN_COST_ALERT ${alert:.2f}: check the Cost table in the report" if cost > alert else ""))
        if not args.dry_run:
            from .laws import journal, shadow_journal
            journal(out / "journal.csv", r)
            shadow_journal(out / "shadow.csv", r)
            from .watch import save_state
            try:
                save_state(r, out)
            except Exception as e:   # never lose a run's report over the watch file
                print(f"watch state not saved: {str(e)[:160]}")
            if r.get("shadows"):
                print(f"Shadow trades recorded (not taken): {len(r['shadows'])} -> {out / 'shadow.csv'}")
        from .pine import write as write_pine
        pine_path = write_pine(r, out, stamp + ("-dryrun" if args.dry_run else ""))
        print(f"TradingView: open Pine Editor, paste {pine_path}, click Add to chart")
        return 0
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit", help="second opinion on a strategy's code and backtest report (Neon finds, Carbon confirms)")
    a.add_argument("code", nargs="+")
    a.add_argument("--report")
    sub.add_parser("doctor")
    sub.add_parser("models")
    sub.add_parser("score", help="hit rate, Brier score and calibration of past GO calls in reports/journal.csv")
    w = sub.add_parser("watch", help="free daily check: rerun saved strategies on new prices, check the judge's conditions and your GEX levels")
    w.add_argument("symbols", nargs="*", help="only these tickers (default: every ticker with a full run)")
    b = sub.add_parser("shadow-backfill", help="add shadow trades for NO-GO reports made before shadow scoring (no model calls)")
    b.add_argument("files", nargs="*", help="report .md files (default: every report in --out)")
    t = sub.add_parser("template", help="backtest a playbook template on free daily data (no model calls); now: pit reversal")
    t.add_argument("symbols", nargs="+")
    t.add_argument("--years", type=float, default=10)
    t.add_argument("--reclaim", action="store_true", help="strategy R: the SMA20 reclaim rules from the Dec 5 AAPL run, on these tickers (free)")
    t.add_argument("--cash", action="store_true", help="replay the trades in dollars through one cash account (GD_CAPITAL, risk and caps from .env)")
    t.add_argument("--options", action="store_true", help="re-play the trades as the bought calls the options translator would pick (model-priced)")
    mp = sub.add_parser("map", help="read today's GEX/VEX screenshots only (no desk run), log the map and compare it with the last one")
    mp.add_argument("symbol")
    mp.add_argument("--gex", action="append", default=[], metavar="FILE", required=True)
    mp.add_argument("--gex-asof", metavar="TIME")
    dy = sub.add_parser("daily", help="morning routine: map every <ticker>-gex/-vex screenshot pair in --out, then watch")
    dy.add_argument("session", help="the US session the screenshots are from, YYYY-MM-DD")
    dy.add_argument("--time", default="16:00", help="New York time the screenshots were taken (default 16:00)")
    dy.add_argument("--only", help="comma list of tickers")
    rp = sub.add_parser("report", help="rebuild a day's HTML report from the logged maps (free, no screenshots read)")
    rp.add_argument("session", help="YYYY-MM-DD")
    op = sub.add_parser("options", help="translate a trade idea into one whitelisted long option for the prop account (observe mode)")
    op.add_argument("symbol")
    op.add_argument("--side", choices=["long", "short"], required=True)
    op.add_argument("--entry", type=float, required=True, help="underlying entry price")
    op.add_argument("--stop", type=float, required=True, help="underlying stop: the exit is a daily close past it")
    op.add_argument("--target", type=float, help="underlying target (for the Pro spread comparison)")
    op.add_argument("--hold", type=int, help="planned hold in trading days (default GD_HOLD_DAYS, 10)")
    op.add_argument("--room", type=float, help="drawdown room left in USD (default GD_PROP_ROOM, 3000)")
    op.add_argument("--open-premium", type=float, default=0.0, help="premium already held overnight, USD")
    op.add_argument("--source", default="manual", help="where the idea came from, e.g. 'playbook B'")
    op.add_argument("--capital", type=float, help="cash account size in USD (default GD_CAPITAL)")
    op.add_argument("--dry", action="store_true", help="show the translation without logging it to options.csv")
    ms = sub.add_parser("mapscore", help="score the logged GEX maps' claims against later prices and chance (free)")
    ms.add_argument("--days", type=int, help="sessions after each map to check (default GD_MAPSCORE_DAYS, 5)")
    ms.add_argument("--detail", action="store_true", help="list every finished claim")
    ov = sub.add_parser("overlay", help="test simple volatility/trend risk overlays on a core index holding (free)")
    ov.add_argument("symbols", nargs="+")
    ov.add_argument("--years", type=float, default=10)
    sub.add_parser("options-mark", help="re-price open options ideas in options.csv at the bid and settle them on their exit")
    sc = sub.add_parser("scenario", help="check the scenarios in reports/scenarios against closes and maps (free)")
    sc.add_argument("--date", help="as of this session (YYYY-MM-DD, default today)")
    sc.add_argument("--init", action="store_true", help="copy the bundled example scenarios into reports/scenarios")
    sc.add_argument("--force", action="store_true", help="with --init: overwrite your copies with the bundled versions")
    args = ap.parse_args(argv)
    if args.cmd == "scenario":
        from .scenario import cli as sccli
        print(sccli(args.out, args.date, args.init, args.force))
        return 0
    if args.cmd == "options":
        from .optrade import options_cli
        print(options_cli(args))
        return 0
    if args.cmd == "mapscore":
        from .mapscore import report as msreport
        print(msreport(args.out, h=args.days, detail=args.detail))
        return 0
    if args.cmd == "overlay":
        from .overlay import report as ovreport
        print(ovreport([s.upper() for s in args.symbols], years=args.years))
        return 0
    if args.cmd == "options-mark":
        from .optrade import mark
        print(mark(args.out))
        return 0
    if args.cmd == "report":
        from .maps import rebuild
        print(rebuild(args.session, args.out))
        return 0
    if args.cmd == "daily":
        from .maps import daily
        print(daily(Gemini(dry_run=args.dry_run), args.session, args.out, args.time,
                    args.only.split(",") if args.only else None,
                    progress=lambda msg: print(msg, file=sys.stderr, flush=True)))
        return 0
    if args.cmd == "map":
        from .maps import run_map
        llm = Gemini(dry_run=args.dry_run)
        print(run_map(llm, args.symbol, args.gex, args.gex_asof, args.out))
        return 0
    if args.cmd == "template":
        if args.reclaim:
            from .reclaim import report as rreport
            print(rreport([s.upper() for s in args.symbols], years=args.years))
            return 0
        if args.cash:
            from .cashsim import report as creport
            print(creport([s.upper() for s in args.symbols], years=args.years))
            return 0
        if args.options:
            from .optbacktest import report as oreport
            print(oreport([s.upper() for s in args.symbols], years=args.years))
            return 0
        from .templates import report
        print(report([s.upper() for s in args.symbols], years=args.years))
        return 0
    if args.cmd == "watch":
        from .watch import watch
        print(watch(args.out, args.symbols))
        return 0
    if args.cmd == "shadow-backfill":
        from .backfill import backfill
        print(backfill(args.out, args.files))
        return 0
    if args.cmd == "score":
        from . import data, score
        print(score.report(Path(args.out) / "journal.csv", data.daily_bars))
        return 0
    if args.cmd == "doctor":
        return doctor()
    if args.cmd == "models":
        for role, m in ((r, model_for(r)) for r in ROLES):
            print(f"{m:20s} ${PRICES[m][0]}/{PRICES[m][1]} per 1M  {JOBS[role]}")
        return 0
    from .audit import audit, audit_md
    llm = Gemini(dry_run=args.dry_run)
    findings, v = audit(llm, args.code, args.report)
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    path = out / f"audit-{datetime.now().strftime('%Y%m%d-%H%M')}{'-dryrun' if args.dry_run else ''}.md"
    path.write_text(audit_md(findings, v, llm.usage.table()), encoding="utf-8")
    print(f"Verdict: {v.get('verdict', 'n/a')}\nReport: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
