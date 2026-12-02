"""Free market data, no API keys. Every number in the report is computed here, never by a model.

Sources:
- Stocks/ETFs: Yahoo Finance chart endpoint (unofficial, public, may change or rate-limit).
- Crypto: Binance public spot klines via data-api.binance.vision (market data only, no key; symbols ending in USDT).
- US filings: SEC EDGAR XBRL company facts (needs SEC_USER_AGENT="name email" per SEC fair-access rules).
"""
import json
import math
import os
import statistics as st
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

UA = "Mozilla/5.0 (gemini-tradingagents research tool)"
LAST_NAME = {}  # symbol -> company name from the price source


def _get(url, ua=UA, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def is_crypto(symbol):
    return symbol.upper().endswith("USDT")


INDEX_SYMBOLS = {"SPX": "^GSPC", "NDX": "^NDX", "RUT": "^RUT", "DJI": "^DJI", "VIX": "^VIX"}


def daily_bars(symbol, days=400):
    """Return list of (date, open, high, low, close, volume), oldest first."""
    s = symbol.upper()
    if is_crypto(s):
        try:
            raw = _get(f"https://data-api.binance.vision/api/v3/klines?symbol={s}&interval=1d&limit={min(days, 1000)}")
        except urllib.error.HTTPError as e:
            if e.code == 451:
                raise SystemExit("Binance returned HTTP 451 (blocked in your region). Try a VPN-free region or another data source.")
            raise
        LAST_NAME[s] = s[:-4]
        return [(datetime.fromtimestamp(k[0] / 1000, timezone.utc).date().isoformat(), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])) for k in raw]
    rng = "10y" if days > 520 else "2y" if days > 260 else "1y"
    ys = INDEX_SYMBOLS.get(s, s)        # cash indexes have caret symbols on Yahoo (SPX is ^GSPC)
    raw = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ys)}?range={rng}&interval=1d")
    res = raw["chart"]["result"][0]
    LAST_NAME[s] = res["meta"].get("longName") or res["meta"].get("shortName") or s
    q = res["indicators"]["quote"][0]
    out = []
    ts_all = res.get("timestamp") or []
    for i, ts in enumerate(ts_all):
        vals = [q[k][i] for k in ("open", "high", "low", "close", "volume")]
        if None in vals and i == len(ts_all) - 1:
            vals = _finish_last_row(res["meta"], ts, vals)
        if vals is None or None in vals:
            continue
        out.append((datetime.fromtimestamp(ts, timezone.utc).date().isoformat(), *map(float, vals)))
    return out[-days:]


def _finish_last_row(meta, ts, vals):
    """Yahoo sometimes leaves the newest daily row without a close (or volume) for hours after the session ended,
    while meta.regularMarketPrice already holds the final price. Fill the row from meta, but only when the last
    regular-market trade is after that day's 16:00 New York close; otherwise the day is unfinished and stays out."""
    from zoneinfo import ZoneInfo
    o, h, l, c, v = vals
    px, t = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if c is None:
        if px is None or t is None:
            return None
        ny = ZoneInfo("America/New_York")
        day = datetime.fromtimestamp(ts, ny).date()
        last = datetime.fromtimestamp(t, ny)
        if last.date() != day or (last.hour, last.minute) < (16, 0):
            return None
        c = float(px)
        h = max(x for x in (h, c) if x is not None)
        l = min(x for x in (l, c) if x is not None)
        o = c if o is None else o
    return [o, h, l, c, 0.0 if v is None else v]


def _sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else float("nan")


def _rsi(closes, n=14):
    """Wilder's RSI (the standard one, as in TradingView and TradingAgents): averages seeded with the first n changes,
    then smoothed with weight 1/n over the whole series."""
    if len(closes) <= n:
        return float("nan")
    d = [b - a for a, b in zip(closes, closes[1:])]
    ag = sum(max(x, 0) for x in d[:n]) / n
    al = sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
        ag = (ag * (n - 1) + max(x, 0)) / n
        al = (al * (n - 1) + max(-x, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def _atr(bars, n=14):
    """Wilder's ATR: true range seeded with a simple average of the first n, then smoothed with weight 1/n."""
    trs = [max(h - l, abs(h - pc), abs(l - pc)) for (_, _, h, l, _, _), (_, _, _, _, pc, _) in zip(bars[1:], bars[:-1])]
    if not trs:
        return float("nan")
    if len(trs) < n:
        return sum(trs) / len(trs)
    atr = sum(trs[:n]) / n
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr


def metrics(bars):
    """Technical and risk numbers computed in Python."""
    closes = [b[4] for b in bars]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    ann = 365 if is_crypto_bars(bars) else 252
    peak, mdd = closes[0], 0.0
    for c in closes:
        peak = max(peak, c)
        mdd = min(mdd, c / peak - 1)
    last = closes[-1]

    def chg(n):
        return last / closes[-n - 1] - 1 if len(closes) > n else float("nan")

    vol20 = st.pstdev(rets[-20:]) * math.sqrt(ann) if len(rets) >= 20 else float("nan")
    vol250 = st.pstdev(rets[-250:]) * math.sqrt(ann) if len(rets) >= 60 else float("nan")
    hi52, lo52 = max(b[2] for b in bars[-252:]), min(b[3] for b in bars[-252:])
    return {
        "last_close": last, "date": bars[-1][0], "bars": len(bars),
        "chg_1d": chg(1), "chg_5d": chg(5), "chg_20d": chg(20), "chg_60d": chg(60), "chg_250d": chg(250),
        "sma20": _sma(closes, 20), "sma50": _sma(closes, 50), "sma200": _sma(closes, 200),
        "rsi14": _rsi(closes), "atr14": _atr(bars), "vol20_ann": vol20, "vol250_ann": vol250,
        "max_drawdown": mdd, "high_52w": hi52, "low_52w": lo52,
        "avg_volume_20d": sum(b[5] for b in bars[-20:]) / min(20, len(bars)),
    }


def is_crypto_bars(bars):
    # crypto trades on weekends: count weekend dates in the last 30 bars
    from datetime import date
    return sum(date.fromisoformat(b[0]).weekday() >= 5 for b in bars[-30:]) > 3


def fmt_metrics(m):
    pct = lambda v: "n/a" if v != v else f"{v * 100:+.2f}%"
    ab = lambda v: "n/a" if v != v else f"{v * 100:.2f}%"
    num = lambda v: "n/a" if v != v else f"{v:,.2f}"
    return "\n".join([
        f"Last close: {num(m['last_close'])} on {m['date']} ({m['bars']} daily bars)",
        f"Change: 1d {pct(m['chg_1d'])}, 5d {pct(m['chg_5d'])}, 20d {pct(m['chg_20d'])}, 60d {pct(m['chg_60d'])}, 250d {pct(m['chg_250d'])}",
        f"SMA20 {num(m['sma20'])}, SMA50 {num(m['sma50'])}, SMA200 {num(m['sma200'])}",
        f"RSI14 {num(m['rsi14'])}, ATR14 {num(m['atr14'])} (both Wilder)",
        f"Volatility (annualized): 20d {ab(m['vol20_ann'])}, 1y {ab(m['vol250_ann'])}",
        f"Max drawdown in window: {pct(m['max_drawdown'])}; 52w high {num(m['high_52w'])}, low {num(m['low_52w'])}",
        f"Avg volume 20d: {num(m['avg_volume_20d'])}",
    ])


FACT_KEYS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss", "OperatingIncomeLoss",
             "EarningsPerShareDiluted", "CashAndCashEquivalentsAtCarryingValue", "LongTermDebt", "StockholdersEquity",
             "NetCashProvidedByUsedInOperatingActivities", "PaymentsToAcquirePropertyPlantAndEquipment"]


def sec_facts(ticker):
    """Last 8 reported values of key US-GAAP facts from SEC EDGAR. Returns text, or a note why it is missing."""
    ua = os.environ.get("SEC_USER_AGENT")
    if not ua:
        return "SEC filings skipped: set SEC_USER_AGENT=\"Your Name your@email\" in .env (SEC requires it)."
    if is_crypto(ticker):
        return "No SEC filings for crypto."
    tickers = _get("https://www.sec.gov/files/company_tickers.json", ua=ua)
    time.sleep(0.2)  # SEC fair access: stay well under 10 requests per second
    cik = next((v["cik_str"] for v in tickers.values() if v["ticker"].upper() == ticker.upper()), None)
    if not cik:
        return f"SEC: no CIK found for {ticker} (not a US filer, or an ETF)."
    facts = _get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json", ua=ua)
    gaap = facts.get("facts", {}).get("us-gaap", {})
    lines = [f"SEC EDGAR company facts for {facts.get('entityName', ticker)} (CIK {cik}). Flows are labelled with the "
             "months they cover: in a 10-Q, Q3 9M is the year to date and Q3 3M is the quarter alone."]
    found = {}
    for k in FACT_KEYS:
        if k not in gaap:
            continue
        units = gaap[k]["units"]
        unit = "USD" if "USD" in units else next(iter(units))
        rows = [r for r in units[unit] if r.get("form") in ("10-K", "10-Q") and r.get("fp") and r.get("end")]
        if rows:
            found[k] = (unit, rows)
    if not found:
        return lines[0] + "\n(no recent facts)"
    newest = max(max(r["end"] for r in rows) for _, rows in found.values())
    stale = (datetime.fromisoformat(newest) - timedelta(days=400)).date().isoformat()
    for k, (unit, rows) in found.items():
        if max(r["end"] for r in rows) < stale:
            continue   # a tag the company stopped using (Apple's "Revenues" in 2018, Alphabet's contract revenue in 2025)

        def months(r):
            try:
                return round((datetime.fromisoformat(r["end"]) - datetime.fromisoformat(r["start"])).days / 30.44)
            except (KeyError, TypeError, ValueError):
                return None   # a balance-sheet value at a date

        seen, last = set(), []
        for r in sorted(rows, key=lambda r: (r["end"], months(r) or 0, r.get("fp") == "FY"), reverse=True):
            mo = months(r)
            tag = (r["end"], mo)   # one value per date and duration (balance-sheet values repeat under several periods)
            if tag in seen:
                continue
            seen.add(tag)
            label = r["fp"] if mo is None else (r["fp"] if r["fp"] == "FY" and mo >= 11 else f"{r['fp']} {mo}M")
            last.append(f"{r['end']} {label} {r['val']:,}")
            if len(last) == 8:
                break
        lines.append(f"- {k} ({unit}): " + "; ".join(last))
    return "\n".join(lines)


# ---- Volatility and calendar (playbook Phase 1a) -------------------------------------------------------------
# GEX/VEX structure says what dealers could do; the volatility state says which side of it is active (a falling VIX
# lets positive VEX support price, a rising or spiking VIX turns the same VEX into selling). Earnings and monthly
# expiry mark days when the maps are least reliable.

VIX = "^VIX"


def vix_bars():
    return daily_bars(VIX, days=120)


def _f_env(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def vol_state(closes):
    """VIX state from daily closes (oldest first): spike, curl down, rising, falling or mixed. None if too short."""
    c = [x for x in closes if x == x and x > 0]
    if len(c) < 21:
        return None
    spike = _f_env("GD_VIX_SPIKE", "0.15")
    jump = c[-1] / c[-2] - 1
    chg5 = c[-1] / c[-6] - 1
    avg20 = sum(c[-20:]) / 20
    peak_i = max(range(len(c) - 5, len(c)), key=lambda i: c[i])
    recent_spike = any(c[i] / c[i - 1] - 1 >= spike for i in range(len(c) - 10, len(c) - 1))
    if jump >= spike:
        state = "spike"
    elif recent_spike and peak_i <= len(c) - 3 and c[-1] < c[peak_i] and c[-2] < c[peak_i]:
        state = "curl down"      # a spike in the last 10 sessions, and two closes under the 5-day peak since
    elif chg5 > 0 and c[-1] > avg20:
        state = "rising"
    elif chg5 < 0 and c[-1] < avg20:
        state = "falling"
    else:
        state = "mixed"
    return {"state": state, "vix": c[-1], "chg_1d": jump, "chg_5d": chg5, "avg_20d": avg20, "peak_5d": c[peak_i]}


def _rv(closes, n):
    import math
    r = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes)) if closes[i - 1] > 0]
    if len(r) < 2:
        return float("nan")
    mu = sum(r) / len(r)
    return math.sqrt(sum((x - mu) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252)


def stock_vol_trend(bars):
    """The stock's own realised volatility: 10-day vs 30-day (annualised)."""
    closes = [b[4] for b in bars]
    if len(closes) < 32:
        return None
    rv10, rv30 = _rv(closes, 10), _rv(closes, 30)
    if rv10 != rv10 or rv30 != rv30 or rv30 == 0:
        return None
    trend = "falling" if rv10 < 0.9 * rv30 else "rising" if rv10 > 1.1 * rv30 else "flat"
    return {"rv10": rv10, "rv30": rv30, "trend": trend}


def third_friday(y, m):
    d = date(y, m, 15)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def _weekdays_between(a, b):
    """Weekdays after a, up to and including b (0 if b <= a)."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def expiry_flags(last_bar):
    """Sessions since the last monthly (third-Friday) expiry and until the next one."""
    d = date.fromisoformat(last_bar)
    this = third_friday(d.year, d.month)
    prev = this if this <= d else third_friday(d.year - (d.month == 1), 12 if d.month == 1 else d.month - 1)
    nxt = this if this > d else third_friday(d.year + (d.month == 12), 1 if d.month == 12 else d.month + 1)
    return {"last_monthly": prev.isoformat(), "sessions_since": _weekdays_between(prev, d),
            "next_monthly": nxt.isoformat(), "sessions_to": _weekdays_between(d, nxt)}


EARNINGS_SCRIPT = r"""
import datetime as dt, json, sys
import yfinance as yf
t, out, today = yf.Ticker(sys.argv[1]), {"next": None, "last": None}, dt.date.today()
try:
    ds = sorted({d.date() for d in t.get_earnings_dates(limit=8).index})
    fut, past = [d for d in ds if d >= today], [d for d in ds if d < today]
    out["next"], out["last"] = (str(fut[0]) if fut else None), (str(past[-1]) if past else None)
except Exception as e:
    out["error"] = str(e)[:120]
if not out["next"]:
    try:
        cal = t.calendar
        ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if ed:
            out["next"] = str(min(ed))
    except Exception as e:
        out["error"] = (out.get("error", "") + " | " + str(e)[:120]).strip(" |")
print(json.dumps(out))
"""


def next_earnings(symbol):
    """{"next": "YYYY-MM-DD" or None, "last": ..., "source": ...} from yfinance in Vibe-Trading's venv (it has
    yfinance). GD_EARNINGS_LOOKUP=0 turns the lookup off; failures return None dates, never raise."""
    if os.environ.get("GD_EARNINGS_LOOKUP", "1") == "0" or is_crypto(symbol):
        return {"next": None, "last": None, "source": "lookup off"}
    import json
    import subprocess
    from .watch import _vibe_python
    py = _vibe_python()
    if not py:
        return {"next": None, "last": None, "source": "Vibe-Trading's Python not found"}
    try:
        p = subprocess.run([py, "-I", "-c", EARNINGS_SCRIPT, symbol.upper()], capture_output=True, text=True, timeout=60)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        out["source"] = "Yahoo via yfinance" + (f" (partial: {out['error']})" if out.get("error") else "")
        return out
    except Exception as e:
        return {"next": None, "last": None, "source": f"lookup failed: {str(e)[:120]}"}


def vol_context(bars, vix_closes=None, earnings=None):
    """Volatility state, the stock's vol trend, monthly expiry and earnings flags, as one dict."""
    last = bars[-1][0] if bars else date.today().isoformat()
    v = {"as_of": last, "vix": vol_state(vix_closes) if vix_closes else None, "stock": stock_vol_trend(bars),
         "expiry": expiry_flags(last), "earnings": earnings or {"next": None, "last": None, "source": "not looked up"}}
    flags = []
    vs = (v["vix"] or {}).get("state")
    if vs == "spike":
        flags.append("VIX spike today: positive-GEX floors and positive VEX below spot are least reliable (vanna turns to selling)")
    elif vs == "rising":
        flags.append("VIX rising: positive VEX below spot is a rug risk; don't lean on positive-GEX floors")
    elif vs == "curl down":
        flags.append("VIX curling down after a spike: the reversal window for put-heavy lows (playbook A/D)")
    ex = v["expiry"]
    if 1 <= ex["sessions_since"] <= int(_f_env("GD_POST_EXPIRY_SESSIONS", "3")):
        flags.append(f"{ex['sessions_since']} session(s) after monthly expiry {ex['last_monthly']}: GEX/VEX alignment often unreliable")
    if 0 < ex["sessions_to"] <= 5:
        flags.append(f"monthly expiry {ex['next_monthly']} in {ex['sessions_to']} session(s): near-dated walls strongest now, gone after it")
    e = v["earnings"]
    try:
        if e.get("next"):
            n = _weekdays_between(date.fromisoformat(last), date.fromisoformat(e["next"][:10]))
            e["sessions_to"] = n
            if n <= int(_f_env("GD_EARNINGS_NEAR", "10")):
                flags.append(f"earnings {e['next'][:10]} in {n} session(s): IV usually rises into the report; maps and backtests less reliable")
        if e.get("last"):
            n = _weekdays_between(date.fromisoformat(e["last"][:10]), date.fromisoformat(last))
            e["sessions_since"] = n
            if n <= int(_f_env("GD_POST_EARNINGS", "5")):
                flags.append(f"earnings {e['last'][:10]} was {n} session(s) ago: IV-crush window (falling IV)")
    except ValueError:
        pass
    v["flags"] = flags
    return v


def vol_label(v):
    """Short label for journals: VIX state + stock vol trend, e.g. 'falling/flat'."""
    if not v:
        return ""
    return f"{(v.get('vix') or {}).get('state', 'n/a')}/{(v.get('stock') or {}).get('trend', 'n/a')}"


def fmt_vol_context(v):
    if not v:
        return ""
    x, s, ex, e = v.get("vix"), v.get("stock"), v["expiry"], v["earnings"]
    pct = lambda q: f"{q * 100:+.1f}%"
    lines = ["VOLATILITY AND CALENDAR (Python, daily closes)"]
    lines.append("VIX: " + (f"{x['vix']:.2f} · state {x['state'].upper()} · 1d {pct(x['chg_1d'])}, 5d {pct(x['chg_5d'])} · "
                            f"20d avg {x['avg_20d']:.2f}" if x else "not available"))
    lines.append("Stock realised vol: " + (f"10d {s['rv10'] * 100:.1f}% vs 30d {s['rv30'] * 100:.1f}% ({s['trend']})" if s else "n/a"))
    lines.append(f"Monthly expiry: last {ex['last_monthly']} ({ex['sessions_since']} sessions ago), next {ex['next_monthly']} "
                 f"(in {ex['sessions_to']} sessions)")
    lines.append(f"Earnings: next {e.get('next') or 'unknown'}" + (f" (in {e['sessions_to']} sessions)" if "sessions_to" in e else "")
                 + f", last {e.get('last') or 'unknown'} · source: {e.get('source', 'n/a')}")
    lines += [f"FLAG: {f}" for f in v.get("flags") or []]
    return "\n".join(lines)
