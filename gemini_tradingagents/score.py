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
    shadow = shadow_report(Path(journal_path).with_name("shadow.csv"), bars_fn)
    main = _report(journal_path, bars_fn)
    return main + ("\n\n" + shadow if shadow else "")


def _report(journal_path, bars_fn):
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



LABELS = ("vol_state", "phase", "alignment", "configuration", "fit", "playbook", "size_tier", "market")


def label_table(done, label, min_n=1):
    """Settled shadow trades grouped by one label: value, settled, hit rate, average R."""
    groups = {}
    for c in done:
        v = (c.get("labels") or {}).get(label) or ""
        if label == "vol_state":
            v = v.split("/")[0]          # VIX state only; the stock's own trend is the part after the slash
        if v:
            groups.setdefault(v, []).append(c)
    rows = []
    for v, g in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(g) >= min_n:
            rows.append(f"  {label:13s} {v[:28]:28s} | {len(g):3d} | {sum(c['outcome'] == 'win' for c in g) / len(g):5.2f} | "
                        f"{sum(c['r'] for c in g) / len(g):+5.2f}")
    return rows


def shadow_calls(path):
    """Shadow trades from reports/shadow.csv; a rerun of the same symbol, source and side on the same day counts once."""
    p = Path(path)
    if not p.exists():
        return []
    out, seen = [], set()
    with p.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            e, s, h = _f(r.get("entry")), _f(r.get("stop")), _f(r.get("horizon_days")) or 20
            try:
                d = date.fromisoformat((r.get("time_utc") or "")[:10])
            except ValueError:
                continue
            if None in (e, s) or r.get("side") not in ("long", "short") or e == s:
                continue
            key = (d, r.get("symbol"), r.get("source"), r.get("side"))
            if key in seen:
                continue
            seen.add(key)
            kind = "strategy" if str(r.get("source", "")).startswith("strategy") else r.get("source", "")
            out.append({"date": d, "symbol": r["symbol"], "source": r.get("source", ""), "kind": kind, "side": r["side"],
                        "entry": e, "stop": s, "horizon": int(h), "gex": r.get("gex_map") == "used",
                        "target": _f(r.get("target")), "exit_rule": r.get("exit_rule") or "",
                        "labels": {k: (r.get(k) or "") for k in LABELS}})
    return out


def resolve_shadow(call, bars):
    """Stop first (filled at the stop, or the open if the bar gapped through it), else exit at the close of the
    horizon-th bar. Returns (outcome, result in R, date); outcome is win, loss or open."""
    long_ = call["side"] == "long"
    if call.get("exit_rule") == "close":
        return _resolve_on_close(call, bars)
    e, s, R = call["entry"], call["stop"], abs(call["entry"] - call["stop"])
    n = 0
    for b in bars:
        d = date.fromisoformat(b[0])
        if d <= call["date"]:
            continue
        n += 1
        o, hi, lo, c = b[1], b[2], b[3], b[4]
        if long_ and lo <= s:
            px = min(o, s)
        elif not long_ and hi >= s:
            px = max(o, s)
        elif n >= call["horizon"]:
            px = c
        else:
            continue
        r_ = ((px - e) if long_ else (e - px)) / R
        return ("win" if r_ > 0 else "loss"), r_, d
    return "open", None, None


def _resolve_on_close(call, bars):
    """Template rules: enter at the next open; a close beyond the stop or at the target (same R multiple, measured from
    the actual entry), or the horizon-th bar, exits at the following open."""
    long_ = call["side"] == "long"
    after = [b for b in bars if date.fromisoformat(b[0]) > call["date"]]
    if not after:
        return "open", None, None
    e = after[0][1]
    s = call["stop"]
    R = abs(e - s)
    if R == 0 or (long_ and e <= s) or (not long_ and e >= s):
        return "loss", -1.0, date.fromisoformat(after[0][0])   # gapped through the stop at the entry
    t_r = None
    if call.get("target") is not None and call["entry"] != s:
        t_r = abs(call["target"] - call["entry"]) / abs(call["entry"] - s)
    tgt = None if t_r is None else (e + t_r * R if long_ else e - t_r * R)
    for i, b in enumerate(after):
        c = b[4]
        hit = (c < s if long_ else c > s) or (tgt is not None and (c >= tgt if long_ else c <= tgt)) or i + 1 >= call["horizon"]
        if hit:
            if i + 1 >= len(after):
                return "open", None, None
            px = after[i + 1][1]
            r_ = ((px - e) if long_ else (e - px)) / R
            return ("win" if r_ > 0 else "loss"), r_, date.fromisoformat(after[i + 1][0])
    return "open", None, None


def shadow_report(path, bars_fn):
    cs = shadow_calls(path)
    if not cs:
        return ""
    cache = {}
    for c in cs:
        if c["symbol"] not in cache:
            try:
                cache[c["symbol"]] = bars_fn(c["symbol"])
            except Exception:
                cache[c["symbol"]] = []
        c["outcome"], c["r"], c["resolved_on"] = resolve_shadow(c, cache[c["symbol"]])
    done = [c for c in cs if c["outcome"] in ("win", "loss")]
    lines = [f"Shadow trades (NO-GO runs; not taken): {len(cs)} recorded · {len(done)} settled · {len(cs) - len(done)} open",
             "source                         | settled | hit rate | avg R  | with GEX map: settled, avg R"]
    for kind in sorted({c["kind"] for c in cs}):
        g = [c for c in done if c["kind"] == kind]
        gg = [c for c in g if c["gex"]]
        hr = f"{sum(c['outcome'] == 'win' for c in g) / len(g):8.2f}" if g else "     -  "
        ar = f"{sum(c['r'] for c in g) / len(g):+6.2f}" if g else "   -  "
        gx = f"{len(gg)}, {sum(c['r'] for c in gg) / len(gg):+.2f}" if gg else "0, -"
        lines.append(f"{kind[:30]:30s} | {len(g):7d} | {hr} | {ar} | {gx}")
    by_label = [row for lab in LABELS for row in label_table(done, lab)]
    if by_label:
        lines += ["By label (settled shadow trades): label value | n | hit rate | avg R"] + by_label
    lines.append("Average R above 0 means those NO-GOs gave up profitable trades; below 0 means the desk was right to pass. "
                 "Needs 20+ settled per source or label before it means anything.")
    return "\n".join(lines)