"""Keep score: resolve past calls in reports/journal.csv against later daily bars.

A fixed-target call is a WIN if Target 1 trades before the stop, a LOSS if the stop trades first. If both trade in the
same daily bar we cannot tell the order, so it counts as a LOSS (the cautious reading). Calls with no hit yet stay open.
A trailing-stop call is replayed on the daily bars: the stop starts at the initial stop and follows the highest close
(lowest for a short) at the trailing distance; it is hit when a bar's low (high) reaches it, filled at that level or the
open if the bar gapped through. A time stop exits at that bar's close. WIN = exit beyond the entry.
The Brier score is the mean of (p_win - outcome)^2: 0 is perfect, 0.25 is a coin flip said with p = 0.5.
"""
import csv
from datetime import date
from pathlib import Path


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def calls(journal_path):
    p = Path(journal_path)
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        if r.get("final") not in ("GO", "GO SMALLER") or r.get("decision") not in ("long", "short"):
            continue
        e, s, t1, pw = _f(r.get("entry")), _f(r.get("stop")), _f(r.get("target_1")), _f(r.get("p_win"))
        trail = _f(r.get("trail")) if r.get("exit_mode") == "trailing" else None
        if None in (e, s, pw) or (t1 is None and trail is None):
            continue
        try:
            d = date.fromisoformat((r.get("time_utc") or "")[:10])
        except ValueError:
            continue
        out.append({"date": d, "symbol": r["symbol"], "side": r["decision"], "entry": e, "stop": s, "t1": t1, "p": pw,
                    "gex": r.get("gex_map") == "used", "trail": trail, "max_hold": _f(r.get("max_hold_days"))})
    return out


def resolve_trailing(call, bars):
    """Replay a trailing stop on daily bars after the call's date. Returns ("win"|"loss"|"open", date)."""
    long_ = call["side"] == "long"
    e, stop, tr = call["entry"], call["stop"], call["trail"]
    best, held = e, 0
    for b in bars:
        d = date.fromisoformat(b[0])
        if d <= call["date"]:
            continue
        o, hi, lo, c = b[1], b[2], b[3], b[4]
        held += 1
        if long_ and lo <= stop:
            px = min(o, stop)
            return ("win" if px > e else "loss"), d
        if not long_ and hi >= stop:
            px = max(o, stop)
            return ("win" if px < e else "loss"), d
        if call.get("max_hold") and held >= call["max_hold"]:
            return ("win" if (c > e if long_ else c < e) else "loss"), d
        best = max(best, c) if long_ else min(best, c)
        stop = max(stop, best - tr) if long_ else min(stop, best + tr)
    return "open", None


def resolve(call, bars):
    """bars: [(iso date, open, high, low, close, volume)]. Only bars after the call's date count."""
    if call.get("trail"):
        return resolve_trailing(call, bars)
    for b in bars:
        d = date.fromisoformat(b[0])
        if d <= call["date"]:
            continue
        hi, lo = b[2], b[3]
        if call["side"] == "long":
            stop_hit, t1_hit = lo <= call["stop"], hi >= call["t1"]
        else:
            stop_hit, t1_hit = hi >= call["stop"], lo <= call["t1"]
        if stop_hit:
            return "loss", d
        if t1_hit:
            return "win", d
    return "open", None


def resolve_all(journal_path, bars_fn):
    cs = calls(journal_path)
    cache = {}
    for c in cs:
        if c["symbol"] not in cache:
            try:
                cache[c["symbol"]] = bars_fn(c["symbol"])
            except Exception:
                cache[c["symbol"]] = []
        c["outcome"], c["resolved_on"] = resolve(c, cache[c["symbol"]])
    return cs


def history(cs):
    done = [c for c in cs if c["outcome"] in ("win", "loss")]
    n = len(done)
    h = {"resolved": n, "open": len(cs) - n, "loss_streak": 0, "last_loss_date": None}
    if not n:
        return h
    y = [1.0 if c["outcome"] == "win" else 0.0 for c in done]
    h.update(hit_rate=sum(y) / n, mean_p=sum(c["p"] for c in done) / n,
             brier=sum((c["p"] - o) ** 2 for c, o in zip(done, y)) / n)
    for c in sorted(done, key=lambda c: c["resolved_on"], reverse=True):
        if c["outcome"] != "loss":
            break
        h["loss_streak"] += 1
        h["last_loss_date"] = h["last_loss_date"] or c["resolved_on"]
    return h


def table(cs):
    bins = [(0.0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 1.01)]
    lines = ["predicted p  | calls | hit rate"]
    for lo, hi in bins:
        g = [c for c in cs if c["outcome"] in ("win", "loss") and lo <= c["p"] < hi]
        hr = f"{sum(c['outcome'] == 'win' for c in g) / len(g):.2f}" if g else "  - "
        lines.append(f"{lo:.1f} - {min(hi, 1.0):.1f}    | {len(g):5d} | {hr}")
    return "\n".join(lines)


def report(journal_path, bars_fn):
    cs = resolve_all(journal_path, bars_fn)
    h = history(cs)
    if not cs:
        return "No GO calls in the journal yet. Every real run adds one line to reports/journal.csv."
    out = [f"Calls: {len(cs)} · resolved {h['resolved']} · open {h['open']}"]
    if h["resolved"]:
        out.append(f"Hit rate (Target 1 before stop): {h['hit_rate']:.2f} · mean predicted p: {h['mean_p']:.2f} · "
                   f"Brier score: {h['brier']:.3f} (0 = perfect, 0.25 = coin flip)")
        out.append(f"Loss streak: {h['loss_streak']}")
        out.append(table(cs))
        out.append(gex_split(cs))
    return "\n".join(out)


def gex_split(cs):
    """Does your GEX/VEX map help? Same stats for calls made with and without it."""
    lines = ["with your GEX/VEX map? | resolved | hit rate | mean p | Brier"]
    for label, used in (("yes", True), ("no", False)):
        h = history([c for c in cs if c.get("gex", False) == used])
        if h["resolved"]:
            lines.append(f"{label:22s} | {h['resolved']:8d} | {h['hit_rate']:8.2f} | {h['mean_p']:6.2f} | {h['brier']:.3f}")
        else:
            lines.append(f"{label:22s} | {0:8d} |      -   |    -   |   -")
    lines.append("Needs 20+ resolved calls on each side before the difference means anything.")
    return "\n".join(lines)
