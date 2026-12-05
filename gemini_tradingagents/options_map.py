"""Your own options-positioning input: GEX / VEX heatmaps (screenshots) and/or typed notes.

  gemini-tradingagents AAPL --gex aapl-gex.png --gex aapl-vex.png --gex-note "watching 365 into Friday"

Built for grid heatmaps such as Skylit's: one row per strike, one column per expiry, the dollar value printed in each
cell, the largest cell marked with a star, and a timestamp like "Nov 27, 12:59:59 PM ET". Other styles still work:
the model then reads the levels by eye and the report says so.

1. One vision call (GD_MODEL_READER, default Carbon) COPIES the printed numbers for strikes within
   GD_GEX_WINDOW_PCT (default 10%) of the last close. It does not interpret them.
2. Python computes the levels from those numbers: net GEX/VEX per strike across expiries, the biggest positive and
   negative strikes above and below spot, the net value around spot, and the biggest cell per expiry.
3. Python checks the read:
   - the starred cell must be the largest cell it copied, or the copy is flagged as incomplete (a star outside
     the copied range cannot be checked and is only noted);
   - the map must come from the latest trading session in the price data (a Friday map is still fresh on Monday
     before the open; once Monday's bar exists it is stale), and be under GD_GEX_MAX_AGE_HOURS (default 96) old;
   - spot on the map must be within GD_GEX_MAX_SPOT_GAP_PCT (default 5%) of the last close;
   - a map for another ticker (SPX for SPY) gets a warning.
   A map that fails a check is NOT passed to Neon or the judge.

A used map goes to Neon's brief, the data pack (so the --fast committee sees it) and the Carbon judge, as context for
where to put entry, stop and targets. It is never a reason to trade on its own: the Python rules and laws are unchanged.
The default 4-agent Vibe-Trading committee does not see it (that preset only takes a ticker).
"""
import json
import math
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .llm import parse_json
from .roles import model_for

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
TEXT_TYPES = {".txt", ".md", ".csv", ".json"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_LEVEL_DISTANCE = 0.30
KINDS = ("GEX", "VEX")

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # no tz database: US Eastern standard time is close enough for a freshness check
    ET = timezone(timedelta(hours=-5))

LEVEL = {"type": "OBJECT", "properties": {"price": {"type": "NUMBER"}, "note": {"type": "STRING"}}, "required": ["price"]}
CELL = {"type": "OBJECT", "properties": {"kind": {"type": "STRING", "enum": list(KINDS)}, "expiry": {"type": "STRING"},
                                         "strike": {"type": "NUMBER"}, "value_k": {"type": "NUMBER"}},
        "required": ["kind", "expiry", "strike", "value_k"]}
MAP = {"type": "OBJECT", "properties": {
    "kind": {"type": "STRING", "enum": list(KINDS) + ["OTHER"]}, "ticker": {"type": "STRING", "nullable": True},
    "as_of": {"type": "STRING", "nullable": True}, "spot": {"type": "NUMBER", "nullable": True},
    "expiries": {"type": "ARRAY", "items": {"type": "STRING"}},
    "starred": {"type": "OBJECT", "nullable": True, "properties": {"expiry": {"type": "STRING"}, "strike": {"type": "NUMBER"},
                                                                    "value_k": {"type": "NUMBER"}}}},
    "required": ["kind"]}
SCHEMA = {"type": "OBJECT", "properties": {
    "map": MAP,
    "cells": {"type": "ARRAY", "items": CELL},
    "gamma_regime": {"type": "STRING", "enum": ["positive", "negative", "mixed", "unclear"]},
    "zero_gamma": {"type": "NUMBER", "nullable": True},
    "call_wall": {"type": "NUMBER", "nullable": True},
    "put_wall": {"type": "NUMBER", "nullable": True},
    "largest_positive_gex": {"type": "ARRAY", "items": LEVEL},
    "largest_negative_gex": {"type": "ARRAY", "items": LEVEL},
    "vex_bias": {"type": "STRING", "nullable": True},
    "user_notes": {"type": "STRING", "nullable": True},
    "read_confidence": {"type": "STRING", "enum": ["low", "medium", "high"]},
    "unreadable": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["map", "cells", "gamma_regime", "read_confidence"]}

READ = """This image is ONE options dealer-positioning heatmap (GEX = gamma exposure, VEX = vanna exposure) for {sym}.
Last close from Yahoo Finance: {last}. Today is {today}. Your job is to COPY numbers, not to interpret them.

1. `map`: kind (GEX or VEX, from the label in the header; OTHER if neither), ticker and spot as printed in the header,
   as_of = the timestamp printed on the map as ISO 8601 WITH the UTC offset ("ET" is US Eastern: -05:00 from early
   November to mid March, -04:00 otherwise; if the year is missing take it from the expiry dates), expiries = every
   expiry column as YYYY-MM-DD left to right, starred = the cell marked with a star (expiry, strike, value_k).
2. `cells`: if the map is a grid with a dollar value printed in each cell, you MUST copy every NON-ZERO cell whose
   strike is between {lo} and {hi}, in every expiry column. That is usually 50 to 200 entries; an empty list is
   wrong for such a map. One entry per cell: kind (same as the map), expiry (YYYY-MM-DD), strike, value_k = the printed
   number in thousands with its sign ("-$1,514.0K" -> -1514.0; "$9.9M" -> 9900). The sign is the minus sign printed
   in the cell: never infer it from the cell's colour (colour follows the palette and size). Copy digits exactly. Skip cells
   printed as $0.0K. Do not skip rows, round, or interpret.
3. Only if the map has NO printed numbers: leave `cells` empty and read by eye gamma_regime at spot, zero_gamma,
   call_wall, put_wall, largest_positive_gex / largest_negative_gex (up to 3 each), vex_bias; null when unreadable.
   For a grid map, set gamma_regime "unclear" and leave those null: Python computes them from `cells`.
4. read_confidence, and `unreadable`: anything you could not read."""


def load(paths=(), notes=()):
    """Read the files the user passed. Returns (images [(mime, bytes)], notes text, file list, mtimes)."""
    images, texts, files, mtimes = [], [n for n in notes if n and n.strip()], [], []
    for raw in paths or ():
        p = Path(raw).expanduser()
        if not p.is_file():
            raise SystemExit(f"--gex: file not found: {p}")
        ext = p.suffix.lower()
        if ext in IMAGE_TYPES:
            b = p.read_bytes()
            if len(b) > MAX_IMAGE_BYTES:
                raise SystemExit(f"--gex: {p.name} is over 15 MB; crop or compress it")
            images.append((IMAGE_TYPES[ext], b))
        elif ext in TEXT_TYPES:
            texts.append(f"[{p.name}]\n" + p.read_text(encoding="utf-8", errors="replace")[:8000])
        else:
            raise SystemExit(f"--gex: {p.name}: use .png/.jpg/.webp screenshots or .txt/.md/.csv/.json notes")
        files.append(p.name)
        mtimes.append(datetime.fromtimestamp(p.stat().st_mtime, timezone.utc))
    return images, "\n\n".join(texts), files, mtimes


def _parse_time(s, now=None):
    """ISO with offset; '... ET' as US Eastern; no zone = this computer's local time; no year = the latest past year."""
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    tz = None
    if re.search(r"\s(ET|EST|EDT)$", s):
        s, tz = re.sub(r"\s(ET|EST|EDT)$", "", s), ET
    for fmt in (None, "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%b %d, %Y", "%d %b %Y", "%m/%d/%Y",
                "%b %d, %Y, %I:%M:%S %p", "%b %d, %I:%M:%S %p", "%b %d, %I:%M %p", "%b %d %I:%M:%S %p"):
        ref = now or datetime.now(timezone.utc)
        try:
            if fmt is None:
                t = datetime.fromisoformat(s)
            elif "%Y" in fmt:
                t = datetime.strptime(s, fmt)
            else:   # Skylit prints "Nov 27, 12:59:59 PM ET" without a year: take the latest year that is not in the future
                t = datetime.strptime(f"{ref.year} {s}", "%Y " + fmt)
                if t.replace(tzinfo=tz or timezone.utc) > ref + timedelta(days=2):
                    t = datetime.strptime(f"{ref.year - 1} {s}", "%Y " + fmt)
        except ValueError:
            continue
        if t.tzinfo:
            return t
        return t.replace(tzinfo=tz) if tz else t.astimezone()
    return None


def _norm_ticker(t):
    t = re.sub(r"[$]", "", str(t or "").upper()).strip()
    t = re.sub(r"\s+(US\s+)?(EQUITY|EQ|STOCK)$", "", t)
    t = re.sub(r"(\s+US|\.US)$", "", t)
    t = re.sub(r"\s+[-+(]?[\d,.]+%?\)?(\s.*)?$", "", t)   # a price read along with the ticker ("NVDA  138.81")
    return t.strip()


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def derive(cells, spot):
    """Levels computed in Python from the copied grid. Returns {kind: {...}} for GEX and VEX."""
    out = {}
    for kind in KINDS:
        cs = [c for c in cells if c.get("kind") == kind and _num(c.get("strike")) is not None and _num(c.get("value_k")) is not None]
        if not cs:
            continue
        tot, by_exp = defaultdict(float), defaultdict(list)
        for c in cs:
            tot[float(c["strike"])] += float(c["value_k"])
            by_exp[str(c.get("expiry"))].append(c)
        above = [(k, v) for k, v in tot.items() if k > spot]
        below = [(k, v) for k, v in tot.items() if k < spot]
        pick = lambda xs, f: max(xs, key=lambda kv: f(kv[1]), default=None)
        band = [v for k, v in tot.items() if abs(k / spot - 1) <= 0.015]
        king = max(cs, key=lambda c: abs(float(c["value_k"])))
        out[kind] = {
            "cells": len(cs), "expiries": sorted(by_exp),
            "near_spot_k": sum(band),
            "pos_above": pick([kv for kv in above if kv[1] > 0], lambda v: v),
            "pos_below": pick([kv for kv in below if kv[1] > 0], lambda v: v),
            "neg_above": pick([kv for kv in above if kv[1] < 0], lambda v: -v),
            "neg_below": pick([kv for kv in below if kv[1] < 0], lambda v: -v),
            "top": sorted(tot.items(), key=lambda kv: -abs(kv[1]))[:5],
            "king": {"expiry": str(king.get("expiry")), "strike": float(king["strike"]), "value_k": float(king["value_k"])},
            "per_expiry": {e: max(v, key=lambda c: abs(float(c["value_k"]))) for e, v in sorted(by_exp.items())[:3]},
        }
    return out


BUCKETS = (("up to 2 weeks", 0, 14), ("2 to 6 weeks", 15, 42), ("over 6 weeks", 43, 10_000))
HORIZON_DAYS = 42   # the desk's 2-6 week horizon


def _days(expiry, session):
    try:
        return (date.fromisoformat(str(expiry)[:10]) - session).days
    except ValueError:
        return None


def bucketed(cells, spot, session):
    """derive() per expiry bucket, plus 'horizon' = every expiry within 6 weeks of the map's session."""
    out = {}
    for label, lo, hi in BUCKETS:
        sub_ = [c for c in cells if (d := _days(c.get("expiry"), session)) is not None and lo <= d <= hi]
        if sub_:
            out[label] = derive(sub_, spot)
    hz = [c for c in cells if (d := _days(c.get("expiry"), session)) is not None and d <= HORIZON_DAYS]
    if hz:
        out["horizon"] = derive(hz, spot)
    return out


def check(read, sym, last_close, as_of_flag=None, mtimes=(), now=None, last_bar_date=None):
    """Python checks on the model's read. Returns the cleaned read with `use`, `as_of`, `computed`, `warnings`."""
    now = now or datetime.now(timezone.utc)
    r = dict(read)
    warn = list(read.get("warnings_pre") or [])
    maps = [m for m in (r.get("maps") or []) if isinstance(m, dict)]
    # 1. As-of time: your --gex-asof, else the oldest time printed on the maps, else the files' modification time
    printed = [t for t in (_parse_time(m.get("as_of"), now) for m in maps) if t]
    printed += [t for t in [_parse_time(r.get("as_of_on_map"), now)] if t]
    t, src = _parse_time(as_of_flag, now), "--gex-asof"
    if not t and printed:
        t, src = min(printed), "printed on the map"
    if not t and mtimes:
        t, src = min(mtimes), "file modification time (pass --gex-asof if that is wrong)"
    if not t and not mtimes:
        t, src = now, "notes only, assumed current"
    use = True
    max_age = float(os.environ.get("GD_GEX_MAX_AGE_HOURS", "96"))
    age_h = (now - t).total_seconds() / 3600
    if age_h > max_age:
        use = False
        warn.append(f"map is {age_h:.0f} h old (limit {max_age:.0f} h, GD_GEX_MAX_AGE_HOURS): not used")
    if age_h < -1:
        warn.append(f"map time {t.isoformat(timespec='minutes')} is in the future: check --gex-asof")
    session = t.astimezone(ET).date()
    if last_bar_date:
        lb = date.fromisoformat(str(last_bar_date)[:10])
        if session < lb:
            use = False
            warn.append(f"map is from the {session} session but prices already include {lb}: positioning has changed, not used")
    # 2. Same underlying and day
    gap_limit = float(os.environ.get("GD_GEX_MAX_SPOT_GAP_PCT", "5"))
    spots = [_num(m.get("spot")) for m in maps] + [_num(r.get("spot_on_map"))]
    for spot in [s for s in spots if s]:
        if last_close and abs(spot / last_close - 1) * 100 > gap_limit:
            use = False
            warn.append(f"spot on map {spot:g} is {abs(spot / last_close - 1) * 100:.1f}% from last close {last_close:g} "
                        f"(limit {gap_limit:g}%): wrong ticker, wrong day or a misread; not used")
            break
    for tk in {_norm_ticker(m.get("ticker")) for m in maps} | {_norm_ticker(r.get("ticker_on_map"))}:
        if tk and tk != _norm_ticker(sym):
            warn.append(f"map is for {tk}, you are trading {sym.upper()}: levels may need scaling (e.g. SPX is ~10x SPY)")
    # 3. Grid maps: Python computes the levels; the starred cell must be the largest cell copied
    computed = derive(r.get("cells") or [], last_close) if last_close else {}
    w = float(r.get("window_pct") or os.environ.get("GD_GEX_WINDOW_PCT") or 10) / 100
    for m in maps:
        k, star = m.get("kind"), m.get("starred") or {}
        sk = _num(star.get("strike"))
        if k not in computed or _num(star.get("value_k")) is None:
            continue
        if sk is not None and last_close and abs(sk / last_close - 1) > w:
            # the reader only copies strikes within the window, so a star outside it cannot be checked
            warn.append(f"{k}: the map's largest cell ({sk:g}, {star.get('expiry')}, {float(star['value_k']):,.1f}K) is "
                        f"{abs(sk / last_close - 1) * 100:.0f}% from spot, outside the copied range (±{w * 100:g}%); not checked")
            r.setdefault("star_outside", []).append([warn[-1], sk])
            continue
        king = computed[k]["king"]
        if abs(king["value_k"] - float(star["value_k"])) > max(1.0, abs(float(star["value_k"])) * 0.01):
            warn.append(f"{k}: the starred cell ({star.get('strike')}, {star.get('expiry')}, {star['value_k']:,.1f}K) "
                        f"is not the largest cell copied ({king['strike']:g}, {king['expiry']}, {king['value_k']:,.1f}K): "
                        "the copy may be incomplete or misread")
            r["read_confidence"] = "low"
    if computed.get("GEX"):
        ns = computed["GEX"]["near_spot_k"]
        r["gamma_regime"] = "positive" if ns > 0 else "negative" if ns < 0 else "mixed"
    # 4. Eyeballed levels (maps without numbers): drop levels too far from price to matter
    near = lambda x: isinstance(x, (int, float)) and last_close and abs(x / last_close - 1) <= MAX_LEVEL_DISTANCE
    for k in ("zero_gamma", "call_wall", "put_wall"):
        if r.get(k) is not None and not near(r[k]):
            warn.append(f"{k} {r[k]} is over 30% from last close: dropped")
            r[k] = None
    for k in ("largest_positive_gex", "largest_negative_gex"):
        lv = [x for x in (r.get(k) or []) if isinstance(x, dict)]
        kept = [x for x in lv if near(x.get("price"))]
        if len(kept) < len(lv):
            warn.append(f"{len(lv) - len(kept)} {k} level(s) over 30% from last close: dropped")
        r[k] = kept[:3]
    eyeballed = any(r.get(k) is not None for k in ("zero_gamma", "call_wall", "put_wall")) or any(
        r.get(k) for k in ("largest_positive_gex", "largest_negative_gex")) or bool(r.get("vex_bias"))
    for m in maps:
        k = m.get("kind")
        if k in KINDS and k not in computed and r.get("images", 0):
            warn.append(f"{k} map: no numbers were read from the image, so it is left out (check the screenshot is sharp "
                        "and shows the whole grid)")
    if r.get("images", 0) and not computed and not eyeballed:
        use = False
        warn.append("the reader returned no numbers or levels from your image(s): not used (see the -gex-read.json file)")
    for m in maps:
        if m.get("kind") in KINDS and not m.get("as_of"):
            warn.append(f"{m['kind']} map: no timestamp read from the image; pass --gex-asof")
    if r.get("read_confidence") == "low":
        warn.append("read confidence is low: check the levels in this report against your heatmap")
    buckets = bucketed(r.get("cells") or [], last_close, session) if last_close else {}
    r.update(use=use, as_of=t.isoformat(timespec="minutes"), as_of_source=src, session=str(session), warnings=warn,
             age_hours=round(age_h, 1), computed=computed, last_close=last_close, buckets=buckets)
    return r


def _k(v):
    return f"{v / 1000:+,.2f}M" if abs(v) >= 1000 else f"{v:+,.1f}K"


def _computed_text(kind, c, spot):
    kv = lambda x: "n/a" if not x else f"{x[0]:g} ({_k(x[1])})"
    lines = [f"{kind} (computed in Python from {c['cells']} copied cells, expiries {c['expiries'][0]} to {c['expiries'][-1]}; "
             f"net = sum across those expiries, in the map's dollar units)",
             f"  Net {kind} within 1.5% of spot {spot:g}: {_k(c['near_spot_k'])}",
             f"  Largest positive net {kind}: above spot {kv(c['pos_above'])}, below spot {kv(c['pos_below'])}",
             f"  Largest negative net {kind}: above spot {kv(c['neg_above'])}, below spot {kv(c['neg_below'])}",
             f"  Biggest strikes by size: " + ", ".join(f"{k:g} ({_k(v)})" for k, v in c["top"]),
             f"  Biggest single cell: {c['king']['strike']:g} expiring {c['king']['expiry']} ({_k(c['king']['value_k'])})",
             "  Biggest cell per expiry: " + "; ".join(f"{e}: {float(x['strike']):g} ({_k(float(x['value_k']))})"
                                                       for e, x in c["per_expiry"].items())]
    return "\n".join(lines)


def as_text(r, spot=None):
    """The block that goes into the prompts. Empty when the map is not used."""
    if not r or not r.get("use"):
        return ""
    spot = spot or r.get("last_close")
    num = lambda v: "n/a" if v is None else f"{v:g}"
    lv = lambda xs: ", ".join(f"{x['price']:g}" + (f" ({x['note']})" if x.get("note") else "") for x in xs or []) or "n/a"
    maps = r.get("maps") or []
    lines = [f"OPTIONS POSITIONING (trader-supplied heatmaps: {', '.join(m.get('kind', '?') for m in maps) or 'notes'}; "
             f"as of {r['as_of']} from {r['as_of_source']}, session {r.get('session')}; read by {r.get('model', 'a model')}, "
             f"confidence {r.get('read_confidence')})",
             f"Gamma regime near spot: {r.get('gamma_regime')}"]
    comp = r.get("computed") or {}
    bk = {k: v for k, v in (r.get("buckets") or {}).items() if k != "horizon"}
    kv = lambda x: "n/a" if not x else f"{x[0]:g} ({_k(x[1])})"
    for kind in KINDS:
        if kind in comp:
            lines.append(_computed_text(kind, comp[kind], spot))
            if len(bk) > 1:
                lines.append(f"  {kind} by time to expiry (the desk trades over 2-6 weeks):")
                for label, _, _ in BUCKETS:
                    c = (bk.get(label) or {}).get(kind)
                    if c:
                        lines.append(f"    {label}: near spot {_k(c['near_spot_k'])} · largest + above {kv(c['pos_above'])}, "
                                     f"below {kv(c['pos_below'])} · largest - above {kv(c['neg_above'])}, below {kv(c['neg_below'])}")
    if not comp:   # eyeballed read only
        lines += [f"Zero-gamma flip {num(r.get('zero_gamma'))} · call wall {num(r.get('call_wall'))} · put wall {num(r.get('put_wall'))}",
                  f"Largest +GEX strikes: {lv(r.get('largest_positive_gex'))}", f"Largest -GEX strikes: {lv(r.get('largest_negative_gex'))}",
                  f"VEX (vanna): {r.get('vex_bias') or 'n/a'}"]
    exps = sorted({e for m in maps for e in (m.get("expiries") or [])})
    if exps:
        lines.append(f"Expiries shown: {exps[0]} to {exps[-1]}. The maps say nothing about positioning after {exps[-1]}.")
    if r.get("features"):
        from . import gexmap
        try:
            lines.append(gexmap.text(r["features"]))
        except Exception as e:   # extra context only: never lose the map over it
            lines.append(f"(map features not shown: {str(e)[:120]})")
    if r.get("user_notes"):
        lines.append(f"Trader's notes: {r['user_notes']}")
    if r.get("warnings"):
        lines.append("Warnings: " + "; ".join(r["warnings"]))
    return "\n".join(lines)


def _merge(parts):
    """Combine the per-image reads into one."""
    out = {"maps": [], "cells": [], "gamma_regime": "unclear", "read_confidence": "high", "unreadable": [],
           "largest_positive_gex": [], "largest_negative_gex": []}
    rank = {"low": 0, "medium": 1, "high": 2}
    for p in parts:
        m = p.get("map") or {}
        out["maps"].append(m)
        out["cells"] += [{**c, "kind": m.get("kind") if m.get("kind") in KINDS else c.get("kind")} for c in p.get("cells") or []]
        out["unreadable"] += p.get("unreadable") or []
        if rank.get(p.get("read_confidence"), 0) < rank[out["read_confidence"]]:
            out["read_confidence"] = p.get("read_confidence") or "low"
        for k in ("zero_gamma", "call_wall", "put_wall", "vex_bias"):
            if out.get(k) is None and p.get(k) is not None:
                out[k] = p[k]
        for k in ("largest_positive_gex", "largest_negative_gex"):
            out[k] += p.get(k) or []
        if p.get("gamma_regime") not in (None, "unclear"):
            out["gamma_regime"] = p["gamma_regime"]
    return out


VOL_INDEXES = {"VIX", "VIX1D", "VIX9D", "VVIX"}


def window_for(sym, last_close, atr):
    """window_pct, except for volatility indexes: the VIX moves tens of percent in days, so its map is read over
    +/-GD_GEX_WINDOW_VIX (60%) of its level (21.67 -> about 9 to 35)."""
    if str(sym).upper() in VOL_INDEXES:
        return float(os.environ.get("GD_GEX_WINDOW_VIX") or 60)
    return window_pct(last_close, atr)


def window_pct(last_close, atr):
    """How far from spot the reader copies strikes, in %. GD_GEX_WINDOW_PCT if set; else the active zone
    (ATR x sqrt(GD_HOLD_DAYS)) plus 20%, kept between 5% and 10%. Fewer cells: faster, cheaper reads that fit the
    output limit on index maps with dense strikes."""
    env = os.environ.get("GD_GEX_WINDOW_PCT")
    if env:
        return float(env)
    if not last_close or not atr or atr != atr:
        return 10.0
    import math
    hold = float(os.environ.get("GD_HOLD_DAYS") or 10)
    cap = float(os.environ.get("GD_GEX_WINDOW_MAX") or 10)
    return round(max(5.0, min(cap, 120 * atr * math.sqrt(hold) / last_close)), 1)


def _read_band_images(llm, model, sys_, prompt_for, rg, mx, n, split_notes):
    """Read the band images autocrop cut (each holds only its own strike rows, plus the header), in parallel; retry a
    failed or near-empty band once; join the cells. Returns a raw answer like a single read."""
    from concurrent.futures import ThreadPoolExecutor
    bands, step = rg["bands"], rg.get("step") or 1
    imgs = [load([b["path"]])[0][0] for b in bands]
    rng = lambda b: (f"{b['lo'] - step / 2:.2f}", f"{b['hi'] + step / 2:.2f}")

    def ask(i, extra=""):
        a, z = rng(bands[i])
        return parse_json(llm.ask(f"GEX/VEX reader (band image {a}-{z}{', retry' if extra else ''})", model, sys_,
                                  prompt_for(a, z) + extra, schema=SCHEMA, images=[imgs[i]], max_output_tokens=mx))

    def rows(i):
        return round((bands[i]["hi"] - bands[i]["lo"]) / step) + 1

    def bad(i, o):
        got = {str(c.get("strike")) for c in o.get("cells") or []}
        return not ("map" in o or "cells" in o) or len(got) < 0.3 * rows(i)
    with ThreadPoolExecutor(max_workers=min(8, len(bands))) as ex:
        outs = list(ex.map(ask, range(len(bands))))
    retry = [i for i, o in enumerate(outs) if bad(i, o)]
    if retry:
        with ThreadPoolExecutor(max_workers=len(retry)) as ex:
            again = list(ex.map(lambda i: ask(i, "\n\nThis image holds only a few strike rows: copy every non-zero cell "
                                                    "in every expiry column."), retry))
        for i, o in zip(retry, again):
            if not bad(i, o):
                outs[i] = o
    ok = [o for i, o in enumerate(outs) if not bad(i, o)]
    missing = []
    for i, o in enumerate(outs):
        if bad(i, o):
            a, z = rng(bands[i])
            got = len({str(c.get("strike")) for c in o.get("cells") or []})
            missing.append(f"{a}-{z} ({'answer cut off or unreadable' if not ('map' in o or 'cells' in o) else f'copied {got} of {rows(i)} strikes'})")
    if not ok:
        return {}
    raw, seen, cells_ = dict(ok[0]), set(), []
    for o in ok:
        for c in o.get("cells") or []:
            key = (c.get("kind"), str(c.get("expiry")), str(c.get("strike")))
            if key not in seen:
                seen.add(key)
                cells_.append(c)
    raw["cells"] = cells_
    split_notes.append(f"image {n}: read as {len(bands)} band images of up to "
                       f"{max(rows(i) for i in range(len(bands)))} strikes" + (f"; NOT READ: strikes {', '.join(missing)}" if missing else ""))
    if missing:
        raw["read_confidence"] = "low"
    return raw


def read(llm, sym, last_close, paths=(), notes=(), as_of=None, dry_run=False, last_bar_date=None, atr=None, ranges=None):
    """Returns (checked read dict or None, stage dict for the report). One reader call per image; notes need no call."""
    images, ntext, files, mtimes = load(paths, notes)
    if not images and not ntext:
        return None, None
    model = model_for("reader")
    stage = {"stage": "GEX/VEX heatmap (your input)", "model": model, "command": "files: " + (", ".join(files) or "notes only"),
             "output": "", "stderr": "", "raw": []}
    w = window_for(sym, last_close, atr) / 100
    mx = int(os.environ.get("GD_READER_MAX_TOKENS", "65536"))

    def prompt_for(a, b):
        return READ.format(sym=sym.upper(), last=f"{last_close:g}" if last_close else "n/a", today=date.today().isoformat(),
                           lo=a, hi=b)
    lo, hi = (last_close * (1 - w), last_close * (1 + w)) if last_close else (None, None)
    prompt = prompt_for(f"{lo:.2f}", f"{hi:.2f}") if last_close else prompt_for("any", "any")
    sys_ = "You copy numbers from options-positioning charts exactly."
    parts, split_notes = [], []
    for n, img in enumerate(images, 1):
        # a cropped image shows only part of the window: ask for (and split bands over) the strikes it really shows
        rg = (ranges[n - 1] if ranges and n - 1 < len(ranges) else None) if last_close else None
        ilo, ihi = (max(lo, rg["lo"]), min(hi, rg["hi"])) if rg else (lo, hi)
        if rg and ihi <= ilo:
            ilo, ihi = lo, hi
        iprompt = prompt_for(f"{ilo:.2f}", f"{ihi:.2f}") if last_close else prompt
        step = (rg or {}).get("step")
        # a grid this big is cut off in one answer anyway (QQQ, Dec 4: two cut-off reads at $0.67 each): go to bands
        big = bool(rg and rg.get("cells", 0) > int(os.environ.get("GD_READER_ONE_SHOT_CELLS", "600")) and not dry_run)
        try:
            if rg and rg.get("bands") and not dry_run:
                raw = _read_band_images(llm, model, sys_, prompt_for, rg, mx, n, split_notes)
                stage["raw"].append(raw)
                if "cells" not in raw:
                    return None, {**stage, "status": f"failed: no band of image {n} could be read, not used"}
                parts.append(raw)
                continue
            raw = ({} if big else
                   parse_json(llm.ask("GEX/VEX reader", model, sys_, iprompt, schema=SCHEMA, images=[img], max_output_tokens=mx)))
            if "map" not in raw and "cells" not in raw and not raw.get("dry_run") and last_close:
                # a cut-off answer: a dense grid (QQQ: 1-point strikes, ~20 expiries) has too many cells for one answer.
                # Read the same window again in bands of strikes, in parallel, and join them.
                if raw:
                    stage["raw"].append(raw)
                k = max(2, int(os.environ.get("GD_READER_BANDS", "3")))
                if step:                     # bands of at most GD_READER_BAND_STRIKES (12) strikes each
                    per = max(4, int(os.environ.get("GD_READER_BAND_STRIKES", "12")))
                    k = max(k, math.ceil((ihi - ilo) / step / per))
                edges = [ilo + (ihi - ilo) * i / k for i in range(k + 1)]
                bands = [(f"{edges[i]:.2f}", f"{edges[i + 1]:.2f}") for i in range(k)]
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=k) as ex:
                    outs = list(ex.map(lambda ab: parse_json(llm.ask(f"GEX/VEX reader (strikes {ab[0]}-{ab[1]})", model, sys_,
                                                                     prompt_for(*ab), schema=SCHEMA, images=[img],
                                                                     max_output_tokens=mx)), bands))
                def thin(ab, o):
                    """A band answer that copied strikes for under 30% of its rows: empty in all but name."""
                    if not step:
                        return False
                    got = {str(c.get("strike")) for c in o.get("cells") or []}
                    return len(got) < 0.3 * max(1.0, (float(ab[1]) - float(ab[0])) / step)
                def bad(ab, o):
                    return not ("map" in o or "cells" in o) or thin(ab, o)
                retry = [i for i, (b, o) in enumerate(zip(bands, outs)) if bad(b, o)]
                if retry:                    # one more try for a failed or near-empty band (a lapse more often than a limit)
                    with ThreadPoolExecutor(max_workers=len(retry)) as ex:
                        again = list(ex.map(lambda i: parse_json(llm.ask(
                            f"GEX/VEX reader (strikes {bands[i][0]}-{bands[i][1]}, retry)", model, sys_,
                            prompt_for(*bands[i]) + "\n\nCopy every non-zero cell in EVERY expiry column for each strike in "
                            "this range; most rows here have values.", schema=SCHEMA, images=[img], max_output_tokens=mx)), retry))
                    for i, o in zip(retry, again):
                        if not bad(bands[i], o):
                            outs[i] = o

                def why(ab, o):
                    if not ("map" in o or "cells" in o):
                        return "answer cut off or unreadable"
                    got = len({str(c.get("strike")) for c in o.get("cells") or []})
                    return f"copied {got} of about {round((float(ab[1]) - float(ab[0])) / step)} strikes"
                ok = [(b, o) for b, o in zip(bands, outs) if not bad(b, o)]
                missing = [f"{a}-{b} ({why((a, b), o)})" for (a, b), o in zip(bands, outs) if bad((a, b), o)]
                if ok:
                    raw = dict(ok[0][1])
                    seen, cells_ = set(), []
                    for _, o in ok:          # a strike on a band edge can be copied twice
                        for c in o.get("cells") or []:
                            key = (c.get("kind"), str(c.get("expiry")), str(c.get("strike")))
                            if key not in seen:
                                seen.add(key)
                                cells_.append(c)
                    raw["cells"] = cells_
                    split_notes.append(f"image {n}: too many cells for one answer, read in {k} strike bands"
                                       + (f"; NOT READ: strikes {', '.join(missing)}" if missing else ""))
                    if missing:
                        raw["read_confidence"] = "low"
        except Exception as e:
            return None, {**stage, "status": f"failed on image {n}: not used", "stderr": str(e)[:600]}
        if not raw.get("dry_run") and not raw.get("cells") and not any(
                raw.get(k) for k in ("zero_gamma", "call_wall", "put_wall", "largest_positive_gex", "largest_negative_gex", "vex_bias")):
            try:   # an empty read of a grid map is usually a lapse, not an unreadable image: try once more
                again = parse_json(llm.ask("GEX/VEX reader (retry)", model, "You copy numbers from options-positioning charts exactly.",
                                           prompt + "\n\nYour previous answer for this image had no cells. If it is a grid with a "
                                           "number printed in each cell, copy those cells now.", schema=SCHEMA, images=[img],
                                           max_output_tokens=int(os.environ.get("GD_READER_MAX_TOKENS", "32768"))))
                if again.get("cells"):
                    stage["raw"].append(raw)
                    raw = again
            except Exception:
                pass
        stage["raw"].append(raw)
        if raw.get("dry_run"):
            return None, {**stage, "status": "dry-run", "output": f"{len(images)} image(s), {len(ntext)} characters of notes"}
        if "map" not in raw and "cells" not in raw:
            return None, {**stage, "status": f"failed: unreadable answer for image {n}, not used", "output": json.dumps(raw)[:2000]}
        parts.append(raw)
    merged = _merge(parts) if parts else {"maps": [], "cells": [], "gamma_regime": "unclear", "read_confidence": "high"}
    merged["user_notes"] = ntext or None
    merged["window_pct"] = w * 100
    if split_notes:
        merged.setdefault("warnings_pre", []).extend(split_notes)
    merged["images"] = len(images)
    r = check(merged, sym, last_close, as_of, mtimes, last_bar_date=last_bar_date)
    r["model"], r["files"], r["last_close"] = model, files, last_close
    if r.get("cells") and last_close and atr:
        from . import gexmap
        try:
            r["features"] = gexmap.features(r["cells"], last_close, r.get("session") or date.today().isoformat(), atr,
                                            window_pct=r.get("window_pct"))
            z = (r["features"] or {}).get("zone")
            if z:   # a star outside the zone the desk reads cannot move any level it uses: not worth a warning
                drop = {msg for msg, sk in r.get("star_outside") or [] if not (z[0] <= sk <= z[1])}
                r["warnings"] = [x for x in r.get("warnings") or [] if x not in drop]
        except Exception as e:   # features are extra context: never lose the map over them
            r.setdefault("warnings", []).append(f"map features not computed: {str(e)[:120]}")
    status = "ok (used)" if r["use"] else "not used: " + "; ".join(x for x in r["warnings"] if "not used" in x)
    return r, {**stage, "status": status, "output": as_text({**r, "use": True})}
