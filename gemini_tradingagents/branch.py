"""Market branch: calm-down, chop or stress, from the VIX close against two lines read off the latest VIX map.

The lines come from the map, not from fixed numbers, so they move when a new map moves the positioning:
  calm-down line  the pivot when it sits below the VIX (else the nearest -GEX strike below);
  stress line     the pivot when it sits above the VIX (else the nearest -GEX strike above, else the brake).

A branch changes only on a confirmed close: one close more than GD_BRANCH_DEADZONE (0.5 VIX points) past a line, or
GD_BRANCH_CONFIRM (2) closes in a row past it by any amount. A close within the dead zone is "on the line"; an
intraday move through a line that the close does not keep is a "probe" (reported, never acted on). Closes are used
because the maps are end-of-day snapshots and the VIX is noisy intraday.

Free: arithmetic on the logged VIX map and daily VIX closes. Each day's branch goes to reports/branch.csv so its
value can be tested later. Observe mode: it changes no verdict.
"""
import csv
import os
from datetime import date, timedelta
from pathlib import Path

from . import market

LABEL = {"calm": "calm-down", "chop": "chop", "stress": "stress"}


def _env(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


def vix_symbol():
    return (os.environ.get("GD_MARKET_VIX") or "VIX").upper()


def lines(v):
    """(calm-down line, stress line) from a market.vix_read result."""
    spot, piv = v["spot"], v["pivot"]
    lo = piv if piv < spot else (v["acc_below"][0] if v["acc_below"] else v["settle"])
    hi = piv if piv > spot else (v["acc_above"][0] if v["acc_above"] else v["brake"])
    return lo, hi


def classify(bars, lo, hi, dead=None, confirm=None):
    """[(date, branch)] for bars [date, open, high, low, close, ...] from the map's session on. The first bar (the
    map's day) sets the starting branch by plain position; after that a branch changes only on a confirmed close."""
    dead = _env("GD_BRANCH_DEADZONE", 0.5) if dead is None else dead
    confirm = int(_env("GD_BRANCH_CONFIRM", 2) if confirm is None else confirm)
    state, out = None, []
    for i, b in enumerate(bars):
        c = b[4]
        run = [x[4] for x in bars[max(0, i - confirm + 1):i + 1]]
        full = len(run) >= confirm
        if state is None:
            state = ("calm" if lo is not None and c < lo else "stress" if hi is not None and c > hi else "chop")
        elif lo is not None and (c < lo - dead or (full and all(x < lo for x in run))):
            state = "calm"
        elif hi is not None and (c > hi + dead or (full and all(x > hi for x in run))):
            state = "stress"
        elif state == "calm" and (c > lo + dead or (full and all(x > lo for x in run))):
            state = "chop"
        elif state == "stress" and (c < hi - dead or (full and all(x < hi for x in run))):
            state = "chop"
        out.append((b[0], state))
    return out


def notes(bar, branch, lo, hi, dead=None):
    """Probes and on-the-line notes for the last bar."""
    dead = _env("GD_BRANCH_DEADZONE", 0.5) if dead is None else dead
    _, _, h, l, c = bar[:5]
    out = []
    for name, k in (("calm-down", lo), ("stress", hi)):
        if k is None:
            continue
        if l < k <= c:
            out.append(f"probe: the low {l:.2f} went below the {name} line {k:g}, the close {c:.2f} held above it")
        elif h > k >= c:
            out.append(f"probe: the high {h:.2f} went above the {name} line {k:g}, the close {c:.2f} held below it")
        if abs(c - k) <= dead and not (branch == "calm" and name == "calm-down" and c < k) \
                and not (branch == "stress" and name == "stress" and c > k):
            out.append(f"on the line: the close {c:.2f} is within {dead:g} of the {name} line {k:g} (not confirmed)")
    return out


def state(out_dir, asof, bars_fn):
    """The branch on asof (YYYY-MM-DD), or None without a recent VIX map or VIX prices."""
    sym = vix_symbol()
    log = market.latest(out_dir, sym, asof)
    v = market.vix_read(log) if log and log.get("use") else None
    if not v:
        return None
    lo, hi = lines(v)
    try:
        from .watch import finished_bars
        allbars = [list(b) for b in finished_bars(sym, [list(b) for b in bars_fn(sym)])[0] if b[0] <= asof]
    except Exception:
        allbars = []
    since_map = [b for b in allbars if b[0] >= v["session"]]
    if not since_map:                       # no prices: the map's own VIX on the map's day
        s = v["spot"]
        since_map = [[v["session"], s, s, s, s, 0]]
    hist = classify(since_map, lo, hi)
    br = hist[-1][1]
    n = 0
    for _, s in reversed(hist):
        if s != br:
            break
        n += 1
    last = since_map[-1]
    return {"branch": br, "label": LABEL[br], "since": hist[-n][0], "days": n, "date": last[0], "close": last[4],
            "lo": lo, "hi": hi, "settle": v["settle"], "brake": v["brake"], "pivot": v["pivot"], "pivot_k": v["pivot_k"],
            "map": v["session"], "main_expiry": v["main_expiry"], "notes": notes(last, br, lo, hi),
            "dead": _env("GD_BRANCH_DEADZONE", 0.5), "confirm": int(_env("GD_BRANCH_CONFIRM", 2)),
            "bars": allbars[-60:], "vix": v}


def rules_text(b):
    d, n = b["dead"], b["confirm"]
    return (f"calm-down when a close is below {b['lo'] - d:g}, or {n} closes in a row below {b['lo']:g}; "
            f"stress when a close is above {b['hi'] + d:g}, or {n} closes in a row above {b['hi']:g}")


def text(b):
    """Lines for `watch` and the daily summary."""
    if not b:
        return []
    out = [f"  Branch: {b['label'].upper()} (day {b['days']}, since {b['since']}) · VIX close {b['close']:.2f} on {b['date']} · "
           f"calm-down line {b['lo']:g} · stress line {b['hi']:g}"
           + (f" · brake {b['brake']:g}" if b["brake"] is not None else "") + f" (VIX map of {b['map']})",
           f"    confirmed by: {rules_text(b)}"]
    out += [f"    {x}" for x in b["notes"]]
    return out


def record(out_dir, b):
    """Upsert today's branch into reports/branch.csv (one row per date)."""
    if not b:
        return None
    p = Path(out_dir) / "branch.csv"
    cols = ["date", "vix_close", "branch", "calm_line", "stress_line", "vix_map", "notes"]
    rows = {}
    if p.exists():
        with p.open(newline="", encoding="utf-8") as fh:
            rows = {r["date"]: r for r in csv.DictReader(fh)}
    rows[b["date"]] = {"date": b["date"], "vix_close": f"{b['close']:.2f}", "branch": b["branch"], "calm_line": f"{b['lo']:g}",
                       "stress_line": f"{b['hi']:g}", "vix_map": b["map"], "notes": " | ".join(b["notes"])}
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for k in sorted(rows):
            w.writerow({c: rows[k].get(c, "") for c in cols})
    return p


# ---- calendar ---------------------------------------------------------------------------------------------------

def _third_friday(y, m):
    d = date(y, m, 15)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def events(out_dir):
    """Your own dated events from reports/events.txt (or GD_EVENTS_FILE): one per line, 'YYYY-MM-DD label'."""
    p = Path(os.environ.get("GD_EVENTS_FILE") or Path(out_dir) / "events.txt")
    out = []
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            d, _, label = line.partition(" ")
            try:
                out.append((date.fromisoformat(d), label.strip() or "event"))
            except ValueError:
                continue
    return out


def calendar(out_dir, session, b=None, days=None):
    """[(date, labels)] for the next GD_CALENDAR_DAYS (16) calendar days after session: your events, Friday expiries
    (the third Friday is the monthly), and the VIX map's main expiry."""
    days = int(_env("GD_CALENDAR_DAYS", 16) if days is None else days)
    s = date.fromisoformat(session)
    end = s + timedelta(days=days)
    got = {}
    add = lambda d, lab: got.setdefault(d, []).append(lab) if s < d <= end and lab not in got.get(d, []) else None
    for d, lab in events(out_dir):
        add(d, lab)
    d = s + timedelta(days=1)
    while d <= end:
        if d.weekday() == 4:
            add(d, "monthly expiry" if d == _third_friday(d.year, d.month) else "weekly expiry")
        d += timedelta(days=1)
    if b and b.get("main_expiry"):
        try:
            add(date.fromisoformat(b["main_expiry"]), "VIX expiry")
        except ValueError:
            pass
    return sorted(got.items())


# ---- what each branch arms --------------------------------------------------------------------------------------

def _short(t):
    return t.replace("daily close", "close")


def _comma(t):
    """'close above 7350' -> 'close above 7,350'."""
    import re
    return re.sub(r"\d{4,}(\.\d+)?", lambda m: f"{float(m.group(0)):,g}", t)


def armed(out_dir, session):
    """{'calm': [...], 'chop': [...], 'stress': [...]}: the levels that matter in each branch, from the latest index
    maps' paths and the tickers' saved `revisit if` conditions. Nothing is ordered."""
    import json
    from . import paths
    out = {"calm": [], "chop": [], "stress": []}
    lows = []
    for sym in market._syms():
        log = market.latest(out_dir, sym, session)
        f = (log or {}).get("features")
        if not f:
            continue
        regime, sc = paths.scenarios(f, log["cells"], log.get("vol_state"))
        p = {s["name"]: s for s in sc}
        up, base, down = p.get("Up"), p.get("Base"), p.get("Down")
        if up and up["trigger"].startswith("daily close"):
            out["calm"].append(f"{sym} {_comma(_short(up['trigger']))} → {up['target']:,g}")
        if base:
            if regime == "short gamma":
                lo_ = f.get("floor")
                hi_ = next((k for k in sorted(paths.levels(f, log["cells"])[0]) if k > f["spot"]), f.get("ceiling"))
                out["chop"].append(f"{sym} swings between {lo_:,g} and {hi_:,g} (short gamma)" if lo_ is not None and hi_ is not None
                                   else f"{sym} two-way swings (short gamma)")
            else:
                out["chop"].append(f"{sym} drifts toward {base['target']:,g}" + (
                    f" into {paths._dl(f['king']['expiry'])}" if base["target"] == f["king"]["strike"] and f["king"].get("expiry") else ""))
        if down and down["trigger"].startswith("daily close"):
            out["stress"].append(f"{sym} {_comma(_short(down['trigger']).split(' (')[0])} → {down['target']:,.6g}")
            if f.get("floor") is not None:
                lows.append(f"{sym} {f['floor']:,g}")
    wd = Path(out_dir) / "watch"
    for p in sorted(wd.glob("*.json")) if wd.is_dir() else []:
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        sym = st.get("symbol") or p.stem
        for c in st.get("revisit_if") or []:
            k, lvl = c.get("kind"), c.get("level")
            if k == "close_above" and lvl is not None:
                out["calm"].append(f"{sym} close above {lvl:,.2f}")
            elif k == "close_below" and lvl is not None:
                out["stress"].append(f"{sym} close below {lvl:,.2f}")
            elif k == "signal":
                out["calm"].append(f"{sym} fresh strategy {c.get('strategy')} signal (at most 3 bars old)")
    out["chop"].append("no new breakout longs until a branch is confirmed")
    v = market.latest(out_dir, vix_symbol(), session)
    vr = market.vix_read(v) if v and v.get("use") else None
    if vr:
        lo, hi = lines(vr)
        brake = vr["brake"] if vr["brake"] is not None else hi
        out["stress"].append(f"exhaustion watch: the VIX reaches {brake:g} and closes back below {hi:g}, and an index "
                             f"closes back above a floor it lost ({', '.join(lows) or 'its floor'}): the pit-reversal setup")
    return out
