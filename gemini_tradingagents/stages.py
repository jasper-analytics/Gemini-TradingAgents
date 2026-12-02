"""The three proven repos, each driven by one Gemini 4 model. gemini-tradingagents only calls their CLIs; it copies none of their code.

  Hydrogen -> HKUDS/Vibe-Trading (MIT)                 data pack: prices, fundamentals, news, backtest, walk-forward
  Argon    -> Vibe-Trading investment_committee preset   bull vs bear debate, risk officer, portfolio manager
  Neon     -> TauricResearch/TradingAgents (Apache-2.0) deep research on the data pack (no Tauric key needed)
  optional -> virattt/ai-hedge-fund (MIT)               investor committee, only if FINANCIAL_DATASETS_API_KEY is set
"""
import json
import os
import platform
import re
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

from .roles import model_for

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = int(os.environ.get("GD_STAGE_TIMEOUT", "900"))
KEEP = 14_000  # characters of each tool's output kept for the judge and the report


def wsl_ready():
    """True if WSL has at least one Linux distribution installed."""
    if not shutil.which("wsl"):
        return False
    try:
        p = subprocess.run(["wsl", "-l", "-q"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    raw = p.stdout or b""
    txt = raw.decode("utf-16-le" if b"\x00" in raw else "utf-8", errors="ignore")
    return p.returncode == 0 and any(line.strip() for line in txt.splitlines())


def _key():
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""


_QUOTA = re.compile(r"RESOURCE_EXHAUSTED|Too Many Requests|rate[ _-]?limit|quota|"
                    r"(status|code|error|HTTP)[\"':= ]{0,4}429\b|\b429 (Too|Client|Resource)", re.I)


def is_quota_error(text):
    """True only for a rate-limit or quota error. The old check matched "429" anywhere, so a backtest whose output
    contained 0.429 or 1,429 was reported as a quota failure."""
    return bool(_QUOTA.search(text or ""))


def _run(name, cmd, env_extra, dry_run, cwd=None):
    shown = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    if dry_run:
        return {"stage": name, "status": "dry-run", "command": shown, "output": "", "stderr": ""}
    from .certs import env as ca_env
    env = {**os.environ, **ca_env(), **env_extra}
    try:
        p = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    except FileNotFoundError:
        return {"stage": name, "status": "not installed", "command": shown, "output": "", "stderr": "run install.ps1 / install.sh first"}
    except subprocess.TimeoutExpired:
        return {"stage": name, "status": f"timed out after {TIMEOUT}s", "command": shown, "output": "", "stderr": ""}
    status = "ok" if p.returncode == 0 else f"exit {p.returncode}"
    err = p.stderr[-3000:]
    if p.returncode != 0 and is_quota_error(p.stdout + p.stderr):   # a "429" inside a backtest result is not one
        status = "quota (429)"
        err = (f"{env_extra.get('LANGCHAIN_MODEL_NAME', 'this model')}: Google returned 429 (free-tier quota or no billing). "
               "Enable billing in AI Studio for full runs.\n") + err
    return {"stage": name, "status": status, "command": shown, "output": p.stdout[-KEEP:], "stderr": err,
            "full_output": p.stdout}


# 1. Hydrogen -> Vibe-Trading -------------------------------------------------------------------------
# Purged walk-forward (idea from the Kaggle Jane Street Market Prediction solutions; no code copied)
EMBARGO = ("Leave an embargo gap of at least max(longest lookback, holding period) bars between every train and test window, and report: the embargo in bars, the longest lookback in bars, the holding period in bars, the last out-of-sample date, and the return of the recent half vs the older half of the test period. ")
def vibe_codes(sym):
    """Vibe-Trading's code and data source for a ticker: AAPL -> AAPL.US on yfinance, BTCUSDT -> BTC-USDT on okx."""
    s_ = sym.upper()
    if s_.endswith("USDT"):
        return s_[:-4].rstrip("-") + "-USDT", "okx"
    if "." in s_ or "-" in s_ or "/" in s_:
        return s_, "auto"
    return s_ + ".US", "yfinance"


SIGNAL_ENGINE = """import numpy as np
import pandas as pd
from typing import Dict


class SignalEngine:
    def generate(self, data_map: Dict[str, pd.DataFrame]) -> Dict[str, pd.Series]:
        out = {}
        for code, df in data_map.items():   # df: open, high, low, close, volume; DatetimeIndex
            close = df["close"]
            signal = pd.Series(0.0, index=df.index)
            # ... entry / exit rules here, using data up to each bar's close ...
            out[code] = signal.fillna(0.0).clip(-1.0, 1.0)
        return out"""


def vibe_prompt_fast(sym, plan):
    """Backtest brief for a short Vibe-Trading run. Everything the engine needs is given, so the agent only writes
    files, syntax-checks and calls `backtest`: no skill loading, no price summary (Python already computes those),
    at most GD_VIBE_MAX_STRATEGIES strategies (desk.py trims the plan), news only with GD_VIBE_NEWS=1."""
    from datetime import date, timedelta
    years = int(os.environ.get("GD_VIBE_YEARS", "10"))
    news = os.environ.get("GD_VIBE_NEWS", "0") == "1"
    code, source = vibe_codes(sym)
    end = date.today()
    start = end - timedelta(days=int(years * 365.25) + 330)          # + ~220 trading days of indicator warm-up
    config = {"source": source, "codes": [code], "start_date": start.isoformat(), "end_date": end.isoformat(),
              "warmup_bars": 220, "interval": "1D", "initial_cash": 1000000, "commission": 0.0005,
              "extra_fields": None, "fundamental_fields": None, "optimizer": None, "optimizer_params": {},
              "engine": "daily", "position_adjustment": "hold", "validation": {"walk_forward": {"n_windows": 3}}}
    if source == "yfinance":
        config["slippage_us"] = 0.0005   # the US engine's default, written out so the report can state it
    return (f"Backtest task for {sym}. Price statistics are already computed elsewhere: do not load market data, "
            "indicators, risk or quantlib tools, and do not load skills. Everything you need is here.\n\n"
            "For EACH strategy in the PLAN below, use its own sub-directory of the run directory you were given "
            "(s1 for the first strategy, s2 for the second; pass that sub-directory as run_dir to `backtest`):\n"
            "1. write_file config.json with exactly this content:\n" + json.dumps(config, indent=1) + "\n"
            "2. write_file code/signal_engine.py following this contract (plain Python, no Markdown fences):\n"
            + SIGNAL_ENGINE + "\n"
            "   Rules: the signal Series must use df's index; values 1.0 long, 0.0 flat, -1.0 short; set each bar's signal "
            "from data up to that bar's close and do NOT shift it (the engine fills at the next bar's open); no "
            "hardcoded dates or codes; implement entries, exits, stops and time stops with pandas/numpy only; fill "
            "the indicator warm-up with 0.\n"
            "3. bash: python -c \"import ast; ast.parse(open('code/signal_engine.py').read()); print('OK')\"\n"
            "4. call the `backtest` tool on that run directory. If it returns an error, fix the file it names and "
            "call `backtest` again.\n"
            "Use only write_file, bash and backtest. Do NOT write your own backtest, walk-forward or metric code. If "
            "the PLAN asks for a longer history, a train/test split or an embargo, the built-in walk-forward above "
            "replaces it: say so.\n\n"
            "Do NOT report any numbers and do not inspect or summarise results with bash: the desk reads every metric "
            "straight from the engine's files. When both backtests have run, answer with one line: DONE s1 s2 "
            "(or name the strategy that failed and the error). "
            + ("Then list up to 5 news headlines from the last 14 days with date and URL. " if news else "No news. ")
            + "\n\nPLAN (from the desk's lead analyst)\n" + plan)


VIBE_PROMPT = ("Build a data pack for {sym}. 1) Load 2 years of daily prices; report last close, 20/60/250-day returns, "
               "volatility, max drawdown. 2) Load the latest financial statements and key ratios (revenue, margins, EPS, "
               "debt, free cash flow) if the asset has them. 3) List news headlines from the last 14 days with date and URL. "
               "4) Backtest buy-and-hold and each strategy in the PLAN below with realistic fees; run walk-forward validation "
               "(5 windows), a Monte Carlo test and a bootstrap Sharpe confidence interval. " + EMBARGO + "Report CAGR, Sharpe, max "
               "drawdown, win rate and trade count for each. Give the source and as-of date for every number. "
               "Use only numbers your tools returned.\n\nPLAN (from the desk's lead analyst)\n{plan}")


def vibe_home():
    """Every vibe call uses <repo>/.vibe-home, so run and swarm folders are at known paths."""
    return Path(os.environ.get("VIBE_TRADING_HOME", ROOT / ".vibe-home"))


TRACE_READER = (
    "import json,sys\n"
    "from src.agent.trace import TraceWriter\n"
    "d=TraceWriter.find_trace_dir(sys.argv[1])\n"
    "e=TraceWriter.read(d, resolve_offloads=True, resolve_fields={'content'})\n"
    "a=[x['content'] for x in e if x.get('type')=='answer' and x.get('content')]\n"
    "print(json.dumps(a[-1] if a else ''))\n")


def _vibe_trace_answer(run_id):
    """The answer text lives in Vibe-Trading's trace; read it with Vibe's own TraceWriter in its own venv."""
    py = Path(vibe_exe()).with_name("python.exe" if os.name == "nt" else "python")
    if not py.exists():
        return ""
    try:
        p = subprocess.run([str(py), "-c", TRACE_READER, run_id], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env={**os.environ, "VIBE_TRADING_HOME": str(vibe_home())})
        return json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 and p.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, IndexError):
        return ""


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _equity_stats(path):
    """Period and buy-and-hold CAGR / Sharpe / max drawdown from the engine's artifacts/equity.csv
    (columns timestamp, ret, equity, drawdown, benchmark_equity)."""
    import csv
    import math
    try:
        rows = list(csv.DictReader(path.read_text(encoding="utf-8", errors="ignore").splitlines()))
    except (OSError, csv.Error):
        return None
    pts = [(r.get("timestamp", "")[:10], _f(r.get("benchmark_equity"))) for r in rows]
    pts = [(d, v) for d, v in pts if d and v and v > 0]
    if len(pts) < 30:
        return None
    from datetime import date as _d
    try:
        years = (_d.fromisoformat(pts[-1][0]) - _d.fromisoformat(pts[0][0])).days / 365.25
    except ValueError:
        return None
    rets = [b / a - 1 for (_, a), (_, b) in zip(pts, pts[1:])]
    mean = sum(rets) / len(rets)
    sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / max(1, len(rets) - 1))
    peak, mdd = pts[0][1], 0.0
    for _, v in pts:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return {"start": pts[0][0], "end": pts[-1][0], "years": years,
            "bh_cagr": (pts[-1][1] / pts[0][1]) ** (1 / years) - 1 if years > 0 else None,
            "bh_sharpe": mean / sd * math.sqrt(252) if sd else None, "bh_mdd": mdd}


def _signal_now(art_dir):
    """The strategy's wanted position on the last bar, from target_positions.csv (else positions.csv):
    (side "long"/"short"/"flat", last bar date, date the current run of that side began, bars held)."""
    import csv
    for name in ("target_positions.csv", "positions.csv"):
        f = art_dir / name
        if not f.is_file():
            continue
        try:
            rows = list(csv.reader(f.read_text(encoding="utf-8", errors="ignore").splitlines()))
        except (OSError, csv.Error):
            continue
        vals = [(r[0][:10], _f(r[1])) for r in rows[1:] if len(r) > 1 and r[0]]
        vals = [(d, v) for d, v in vals if v is not None]
        if not vals:
            continue
        sign = lambda v: "long" if v > 1e-9 else "short" if v < -1e-9 else "flat"
        side, last = sign(vals[-1][1]), vals[-1][0]
        n, since = 0, last
        for d, v in reversed(vals):
            if sign(v) != side:
                break
            n, since = n + 1, d
        return side, last, since, n
    return None


def backtest_summary(run_dir, names=()):
    """One labelled block per backtest Vibe ran (run_dir/**/artifacts/metrics.csv), with its walk-forward result from
    validation.json. Written by Python from the engine's files, so the judge gets every strategy's numbers even when
    Vibe's own answer is empty or redacted."""
    blocks, _ = _backtests(run_dir, names)
    if not blocks:
        return ""
    return ("BACKTEST RESULTS (read by Python from Vibe-Trading's engine files). The rules are fixed: no parameter was "
            "fitted to this data, so there is no training period, and each walk-forward window tests the same rules on "
            "its own dates. The caveats: the rules were written today by a language model that may remember this price "
            "history, and there is no separate hold-out period after the rules were written.\n" + "\n".join(blocks))


def backtest_records(run_dir, names=()):
    """The same backtests as numbers, for the trailing-stop evidence gate in rules.py and laws.py."""
    return _backtests(run_dir, names)[1]


def _backtests(run_dir, names=()):
    import csv
    root = Path(run_dir or "")
    files = sorted(p for p in root.rglob("metrics.csv") if p.parent.name == "artifacts") if root.is_dir() else []
    # Vibe also copies the last backtest's artifacts into the run root: skip a file whose numbers repeat another's,
    # and never give an unnumbered folder a strategy's name
    files.sort(key=lambda f: (f.parent.parent == root, str(f)))
    blocks, records, seen = [], [], set()
    for n, mf in enumerate(files):
        try:
            row = next(csv.DictReader(mf.read_text(encoding="utf-8", errors="ignore").splitlines()))
        except (StopIteration, csv.Error):
            continue
        key = tuple(sorted(row.items()))
        if key in seen:
            continue
        seen.add(key)
        sub_ = mf.parent.parent.relative_to(root).as_posix() or "."
        numbered = sub_[:1] == "s" and sub_[1:].isdigit()
        idx = int(sub_[1:]) - 1 if numbered else -1
        label = names[idx] if numbered and 0 <= idx < len(names) else "unlabelled backtest"
        pct = lambda k: "n/a" if _f(row.get(k)) is None else f"{_f(row[k]) * 100:+.1f}%"
        num = lambda k, d=2: "n/a" if _f(row.get(k)) is None else f"{_f(row[k]):.{d}f}"
        lines = [(f"Strategy {idx + 1}: {label}" if numbered else label) + f"  [{sub_}]",
                 f"  CAGR {pct('annual_return')} · Sharpe {num('sharpe')} · max drawdown {pct('max_drawdown')} · "
                 f"total return {pct('total_return')}",
                 f"  trades {num('trade_count', 0)} · win rate {pct('win_rate')} · profit factor {num('profit_factor')} · "
                 f"avg holding {num('avg_holding_days', 1)} days · time invested {pct('risk_xray_avg_invested')}",
                 f"  buy-and-hold over the same period: total return {pct('benchmark_return')}, max drawdown "
                 f"{pct('risk_xray_max_drawdown')} · excess return {pct('excess_return')} · information ratio "
                 f"{num('information_ratio')}"]
        sig = _signal_now(mf.parent)
        if sig:
            side, last, since, n_ = sig
            lines.append(f"  signal on the last bar ({last}): " + (f"{side.upper()}, held since {since} ({n_} bars)" if side != "flat"
                         else f"flat, no position (flat since {since})"))
        eq = _equity_stats(mf.parent / "equity.csv")
        if eq:
            f_ = lambda v, p=True: "n/a" if v is None else (f"{v * 100:+.1f}%" if p else f"{v:.2f}")
            lines.append(f"  buy-and-hold risk-adjusted ({eq['start']} to {eq['end']}, {eq['years']:.1f} years): "
                         f"CAGR {f_(eq['bh_cagr'])} · Sharpe {f_(eq['bh_sharpe'], False)} · max drawdown {f_(eq['bh_mdd'])}")
        try:
            cfg = json.loads((mf.parent.parent / "config.json").read_text(encoding="utf-8"))
            fee = _f(cfg.get("commission"))
            codes = cfg.get("codes") or []
            slip = _f(cfg.get("slippage_us", 0.0005 if any(str(c).upper().endswith(".US") for c in codes) else None))
            if fee is None:
                lines.append("  costs: not stated")
            else:
                lines.append(f"  costs included: commission {fee * 1e4:g} bps" + (f" + slippage {slip * 1e4:g} bps" if slip else "")
                             + f" per side ({(fee + (slip or 0)) * 1e4:g} bps per side, {(fee + (slip or 0)) * 2e4:g} bps round trip)")
        except (OSError, json.JSONDecodeError):
            pass
        vf = mf.parent / "validation.json"
        try:
            wf = json.loads(vf.read_text(encoding="utf-8")).get("walk_forward") if vf.is_file() else None
        except (json.JSONDecodeError, OSError):
            wf = None
        if isinstance(wf, dict) and "n_windows" in wf:
            lines.append(f"  walk-forward: {wf.get('profitable_windows')}/{wf.get('n_windows')} consecutive windows profitable "
                         f"(mean Sharpe {wf.get('sharpe_mean', 'n/a')})")
            for w in wf.get("windows", []):
                r_, sh = _f(w.get("return")), _f(w.get("sharpe"))
                lines.append(f"    window {w.get('window')}: {w.get('start')} to {w.get('end')} · return "
                             f"{'n/a' if r_ is None else f'{r_ * 100:+.1f}%'} · Sharpe {'n/a' if sh is None else f'{sh:.2f}'} · "
                             f"trades {w.get('trades', 'n/a')}")
            ws = wf.get("windows") or []
            lr = _f(ws[-1].get("return")) if ws else None
            if lr is not None and lr < 0:
                lines.append(f"  LATEST WINDOW LOST MONEY ({lr * 100:+.1f}%, {ws[-1].get('start')} to {ws[-1].get('end')}): the most "
                             "recent regime is against this strategy")
        else:
            lines.append("  walk-forward: not reported")
        blocks.append("\n".join(lines))
        if numbered:
            wfd = wf if isinstance(wf, dict) else {}
            records.append({"index": idx + 1, "name": label, "dir": sub_, "path": str(mf.parent.parent),
                            "trades": _f(row.get("trade_count")), "win_rate": _f(row.get("win_rate")),
                            "profit_factor": _f(row.get("profit_factor")), "profit_loss_ratio": _f(row.get("profit_loss_ratio")),
                            "sharpe": _f(row.get("sharpe")), "cagr": _f(row.get("annual_return")),
                            "max_drawdown": _f(row.get("max_drawdown")),
                            "wf_profitable": _f(wfd.get("profitable_windows")), "wf_windows": _f(wfd.get("n_windows")),
                            "wf_last_return": _f(((wfd.get("windows") or [{}])[-1] or {}).get("return")),
                            "bh_sharpe": (eq or {}).get("bh_sharpe"), "bh_max_drawdown": (eq or {}).get("bh_mdd"),
                            "signal_now": sig[0] if sig else None, "signal_since": sig[2] if sig else None,
                            "signal_bars": sig[3] if sig else None,
                            "wf_returns": [_f(w.get("return")) for w in (wfd.get("windows") or []) if _f(w.get("return")) is not None]})
    return blocks, records


def _vibe_run_dir(stdout):
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            return json.loads(line).get("run_dir")
        except (json.JSONDecodeError, AttributeError):
            continue
    return None


def _vibe_answer(stdout, since, names=()):
    """vibe-trading --json prints only {status, run_id, run_dir, reason}. The answer text is the last trace entry of
    type "answer" (or, failing that, the newest session transcript); the numbers come from every backtest's
    artifacts via backtest_summary(). Both are returned, so neither hides the other."""
    run_id, run_dir = None, None
    for line in reversed(stdout.strip().splitlines()):
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        run_id, run_dir = j.get("run_id"), j.get("run_dir")
        break
    text = _vibe_trace_answer(run_id) if run_id else ""
    if not text.strip():
        sessions = sorted((p for p in (vibe_home() / "sessions").glob("*/transcript_*.jsonl") if p.stat().st_mtime >= since),
                          key=lambda p: p.stat().st_mtime)
        for t in reversed(sessions):
            for line in reversed(t.read_text(encoding="utf-8", errors="ignore").splitlines()):
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip():
                    text = m["content"]
                    break
            if text.strip():
                break
    summary = backtest_summary(run_dir, names) if run_dir else ""
    text = text.strip()
    limit = int(os.environ.get("GD_VIBE_ANSWER_CHARS", "600"))
    if summary and len(text) > limit:
        # its own write-up can quote numbers that are in no engine file (AMD 2026-11-30: +889% for a strategy whose
        # engine files show +80%); with the engine numbers above, the committee and judge do not get it
        text = (f"(Vibe-Trading's own {len(text):,}-character write-up is left out here: the figures above come from the "
                "engine's files. It is kept in full in the -agents.md file.)")
    return "\n\n".join(x for x in (summary, text and "Vibe-Trading's own answer:\n" + text) if x)


def vibe_full_text(stdout, since, names=()):
    """Summary plus Vibe's complete answer, for the -agents.md file."""
    run_id = None
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            run_id = json.loads(line).get("run_id")
            break
        except (json.JSONDecodeError, AttributeError):
            continue
    text = _vibe_trace_answer(run_id) if run_id else ""
    run_dir = _vibe_run_dir(stdout)
    summary = backtest_summary(run_dir, names) if run_dir else ""
    return "\n\n".join(x for x in (summary, text.strip() and "Vibe-Trading's own answer (complete):\n" + text.strip()) if x)


def vibe_usage(since):
    """Tokens Vibe-Trading reported for runs started after `since` (its own llm_usage.json)."""
    tot = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "calls": 0}
    for f in (vibe_home() / "runs").glob("*/llm_usage.json"):
        if f.stat().st_mtime >= since:
            t = json.loads(f.read_text(encoding="utf-8")).get("totals", {})
            for k in tot:
                tot[k] += int(t.get(k, 0) or 0)
    for f in (vibe_home() / "swarm" / "runs").glob("*/run.json"):
        if f.stat().st_mtime >= since:
            r = json.loads(f.read_text(encoding="utf-8"))
            tot["input_tokens"] += int(r.get("total_input_tokens") or 0)
            tot["output_tokens"] += int(r.get("total_output_tokens") or 0)
    return tot


_METRIC = re.compile(r"(sharpe|cagr|max(imum)?[ _]?drawdown|trades?|win[ _]?rate)[^\n0-9-]{0,40}-?\d+(\.\d+)?", re.I)


_NUM = re.compile(r"(?<![\w.])-?\d+(\.\d+)?%?(?![\w.])")


def has_metrics(text):
    """True if the backtest answer carries real numbers: Vibe's metrics.csv, two metric-number pairs on a line, or a
    table whose header names a metric and whose rows hold at least three numbers."""
    t = text or ""
    if "artifacts/metrics.csv" in t or len(_METRIC.findall(t)) >= 2:
        return True
    lines = t.splitlines()
    for i, line in enumerate(lines):
        if "|" in line and re.search(r"sharpe|cagr|drawdown", line, re.I):
            rows = [x for x in lines[i + 1:i + 8] if "|" in x and not re.fullmatch(r"[\s|:-]+", x)]
            if any(len(_NUM.findall(r)) >= 3 for r in rows):
                return True
    return False


def vibe_trading(sym, dry_run=False, deep=False, plan="(no plan: test a 20/50 SMA crossover)", iters=None, names=()):
    import time
    since = time.time() - 1
    iters = str(iters or os.environ.get("GD_VIBE_MAX_ITER", "30" if deep else "10"))
    prompt = VIBE_PROMPT.format(sym=sym, plan=plan) if deep else vibe_prompt_fast(sym, plan)
    cmd = [vibe_exe(), "--no-rich", "-p", prompt, "--max-iter", iters, "--json"]
    env = {"LANGCHAIN_PROVIDER": "gemini", "LANGCHAIN_MODEL_NAME": model_for("collector"), "GEMINI_API_KEY": _key(),
           "VIBE_TRADING_HOME": str(vibe_home()), "PATH": vibe_path()}
    r = _run("Vibe-Trading", cmd, env, dry_run)
    r["model"] = model_for("collector")
    if not dry_run:
        run_dir = _vibe_run_dir(r["output"])
        r["backtests"] = backtest_records(run_dir, names) if run_dir else []
        raw = r["output"]
        r["output"] = (_vibe_answer(raw, since, names) or raw)[-KEEP:]
        r["full_output"] = vibe_full_text(raw, since, names) or r["output"]
        r["usage"] = vibe_usage(since)
        if r["status"] == "ok" and not has_metrics(r["output"]):
            r["status"] = "ok (no metrics)"   # finished, but no backtest numbers came back: not evidence
    return r


# 2. Argon -> Vibe-Trading investment committee ---------------------------------------------------------
def committee(sym, dry_run=False):
    import time
    since = time.time() - 1
    market = "crypto" if sym.upper().endswith(("USDT", "-USDT", "-USD")) else "US"
    cmd = [vibe_exe(), "--swarm-run", "investment_committee", json.dumps({"target": sym, "market": market})]
    # bundled presets pin no model, so LANGCHAIN_MODEL_NAME decides what every committee agent runs on
    env = {"LANGCHAIN_PROVIDER": "gemini", "LANGCHAIN_MODEL_NAME": model_for("analyst"), "GEMINI_API_KEY": _key(),
           "VIBE_TRADING_HOME": str(vibe_home()), "PATH": vibe_path()}
    r = _run("Investment committee (Vibe-Trading)", cmd, env, dry_run)
    r["model"] = model_for("analyst")
    if not dry_run:
        runs = sorted((vibe_home() / "swarm" / "runs").glob("*/run.json"), key=lambda p: p.stat().st_mtime)
        if runs and runs[-1].stat().st_mtime >= since:
            run = json.loads(runs[-1].read_text(encoding="utf-8"))
            summaries = [f"[{t.get('agent_id', t.get('id'))}] {t['summary']}" for t in run.get("tasks", []) if t.get("summary")]
            if run.get("final_report") or summaries:
                r["output"] = (str(run.get("final_report") or "") + "\n\n" + "\n\n".join(summaries)).strip()[-KEEP:]
            if run.get("status") == "failed":
                errs = [json.loads(t.read_text(encoding="utf-8")).get("error") or "" for t in (runs[-1].parent / "tasks").glob("*.json")]
                msg = next((e for e in errs if is_quota_error(e)), next((e for e in errs if e), ""))
                r["status"] = "quota (429)" if is_quota_error(msg) else "failed"
                r["stderr"] = ((f"{model_for('analyst')}: Google returned 429 (free-tier quota or no billing). "
                                "Enable billing in AI Studio for full runs.\n") if is_quota_error(msg) else "") + msg[:600]
        r["usage"] = vibe_usage(since)
    return r


# optional: Argon -> ai-hedge-fund (needs paid market data) ----------------------------------------------
MANDATE = ROOT / "mandates" / "committee.yaml"


def tool_exe(tool, name):
    """Each tool lives in its own venv under .tools/ (like pipx), because their dependencies clash."""
    for p in (ROOT / ".tools" / tool / "Scripts" / f"{name}.exe", ROOT / ".tools" / tool / "bin" / name):
        if p.exists():
            return str(p)
    return shutil.which(name) or name


def aihf_exe():
    return tool_exe("aihf", "aihf")


def vibe_exe():
    return tool_exe("vibe", "vibe-trading")


def vibe_path():
    """PATH for Vibe-Trading with its own venv first. Its skills run `python -c ...` through its bash tool; on macOS
    there is no `python` on the normal PATH, and the system python3 lacks pandas and the backtest engine."""
    exe = Path(vibe_exe())
    return (str(exe.parent) + os.pathsep if exe.is_absolute() else "") + os.environ.get("PATH", "")


def has_aihf_data():
    return bool(os.environ.get("FINANCIAL_DATASETS_API_KEY") or os.environ.get("X402_WALLET_PRIVATE_KEY"))


def ai_hedge_fund(sym, out_dir, dry_run=False):
    model = model_for("analyst")
    if not (os.environ.get("FINANCIAL_DATASETS_API_KEY") or os.environ.get("X402_WALLET_PRIVATE_KEY")) and not dry_run:
        return {"stage": "ai-hedge-fund", "status": "skipped", "model": model, "command": "",
                "output": "", "stderr": "needs FINANCIAL_DATASETS_API_KEY (financialdatasets.ai) or an x402 wallet; see README"}
    out = Path(out_dir) / f"aihf-{sym}.json"
    end = date.today()
    cmd = [aihf_exe(), "--model", model, "backtest", str(MANDATE), "--universe", sym,
           "--start", (end - timedelta(days=365)).isoformat(), "--end", end.isoformat(), "--out", str(out)]
    r = _run("ai-hedge-fund", cmd, {"GOOGLE_API_KEY": _key()}, dry_run)
    r["model"] = model
    if out.exists():
        try:
            r["output"] = json.dumps(json.loads(out.read_text(encoding="utf-8")), indent=1)[:KEEP]
        except json.JSONDecodeError:
            pass
    return r


# 3. Neon -> TradingAgents ------------------------------------------------------------------------------
TA_PROMPT = ("Research {sym} for a 2-6 week swing trade, working from the DATA PACK below (it was fetched minutes ago "
             "by Vibe-Trading and Python; treat it as your source and cite it). Cover price action and volatility, "
             "fundamentals, recent news, what the backtest and its walk-forward check say, and the 3 biggest risks. End "
             "with a bull case, a bear case and the levels that would invalidate each. Do not invent numbers that are "
             "not in the pack or in your own tool results.\n\nDATA PACK\n{pack}")


def neon_prompt(sym, pack):
    return TA_PROMPT.format(sym=sym, pack=pack[:24_000])


def ta_usage(text):
    """Tokens from TradingAgents' summary line, e.g. "2m 54s, 129k tokens in, 16.7k out", for the cost table."""
    m = re.search(r"([\d.]+)\s*([kM]?)\s*tokens in,\s*([\d.]+)\s*([kM]?)\s*out", text or "")
    if not m:
        return None
    scale = {"": 1, "k": 1_000, "M": 1_000_000}
    return {"input_tokens": int(float(m.group(1)) * scale[m.group(2)]), "output_tokens": int(float(m.group(3)) * scale[m.group(4)]),
            "cache_read_tokens": 0, "calls": 1}


def trading_agents(sym, pack="", dry_run=False):
    return trading_agents_raw(neon_prompt(sym, pack), dry_run)


def trading_agents_raw(q, dry_run=False):
    model = model_for("strategist")
    reasoning = os.environ.get("GD_NEON_REASONING", "high")
    args = ["-p", q, "--model", f"google/{model}", "--reasoning", reasoning, "--limit", "question.time=20m"]
    env = {"GEMINI_API_KEY": _key()}
    if os.environ.get("TAURIC_API_KEY"):
        env["TAURIC_API_KEY"] = os.environ["TAURIC_API_KEY"]
    exe = shutil.which("tradingagents")
    if exe or platform.system() != "Windows":
        cmd = [exe or "tradingagents", *args]
    elif not wsl_ready():
        return {"stage": "TradingAgents", "status": "not available", "model": model, "command": "",
                "output": "", "stderr": "Windows without a WSL Linux distribution: run 'wsl --install' once as administrator"}
    else:
        # TradingAgents ships Linux/macOS builds only: on Windows it runs inside WSL. WSLENV passes the keys
        # through the environment, so they never appear on a command line.
        env["WSL_UTF8"] = "1"
        env["WSLENV"] = ":".join(k + "/u" for k in env if k != "WSL_UTF8")
        env["GD_TA_Q"] = q
        env["WSLENV"] += ":GD_TA_Q/u"
        cmd = ["wsl", "-e", "bash", "-lc",
               f'~/.local/bin/tradingagents -p "$GD_TA_Q" --model google/{model} --reasoning {reasoning} --limit question.time=20m']
    r = _run("TradingAgents", cmd, env, dry_run)
    r["model"] = model
    u = ta_usage((r.get("stderr") or "") + "\n" + (r.get("output") or "")[-400:])
    if u:
        r["usage"] = u
    return r
