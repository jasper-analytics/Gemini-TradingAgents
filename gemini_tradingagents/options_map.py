"""Your own options-positioning input: GEX / VEX heatmaps (screenshots) and/or typed notes.

  gemini-tradingagents SPY --gex gex.png --gex vex.png --gex-note "0DTE heavy, call wall 600"

One vision call (GD_MODEL_READER, default Carbon) reads every image and note into fixed fields: gamma regime,
zero-gamma flip, call wall, put wall, biggest +/- GEX strikes, vanna (VEX) bias. Python then checks the read and
decides whether the desk may use it:

- Stale map (older than GD_GEX_MAX_AGE_HOURS, default 24): NOT used. Dealer positioning changes every day.
- Spot on the map more than GD_GEX_MAX_SPOT_GAP_PCT (default 5%) from the last close: NOT used (wrong ticker or day).
- Levels more than 30% from the last close: dropped as likely misreads.
- Ticker on the map differs from the one you run (e.g. an SPX map for SPY): kept, with a warning.

When it is used, the read goes to Neon's brief, the data pack (so the --fast committee sees it) and the Carbon judge.
It is context for where to put entry, stop and targets, never a reason on its own: the Python rules and laws are
unchanged and still have the last word. The default 4-agent Vibe-Trading committee does not see it (that preset only
takes a ticker).
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .llm import parse_json
from .roles import model_for

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
TEXT_TYPES = {".txt", ".md", ".csv", ".json"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_LEVEL_DISTANCE = 0.30

LEVEL = {"type": "OBJECT", "properties": {"price": {"type": "NUMBER"}, "note": {"type": "STRING"}}, "required": ["price"]}
SCHEMA = {"type": "OBJECT", "properties": {
    "ticker_on_map": {"type": "STRING", "nullable": True},
    "as_of_on_map": {"type": "STRING", "nullable": True},
    "spot_on_map": {"type": "NUMBER", "nullable": True},
    "expiries": {"type": "STRING", "nullable": True},
    "gamma_regime": {"type": "STRING", "enum": ["positive", "negative", "mixed", "unclear"]},
    "zero_gamma": {"type": "NUMBER", "nullable": True},
    "call_wall": {"type": "NUMBER", "nullable": True},
    "put_wall": {"type": "NUMBER", "nullable": True},
    "largest_positive_gex": {"type": "ARRAY", "items": LEVEL},
    "largest_negative_gex": {"type": "ARRAY", "items": LEVEL},
    "vex_bias": {"type": "STRING", "nullable": True},
    "vex_levels": {"type": "ARRAY", "items": LEVEL},
    "user_notes": {"type": "STRING", "nullable": True},
    "read_confidence": {"type": "STRING", "enum": ["low", "medium", "high"]},
    "unreadable": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["gamma_regime", "read_confidence"]}

READ = """You read options dealer-positioning heatmaps (GEX = gamma exposure, VEX = vanna exposure) and the trader's
own notes for {sym}. Last close from Yahoo Finance: {last}.
Copy only what is visible in the images or written in the notes. Never estimate a number you cannot read: use null
and list it in `unreadable`. Read the colour legend first; vendors differ in which colour means positive.
Fields: ticker_on_map, as_of_on_map (date/time printed on the map, ISO if possible), spot_on_map, expiries
(e.g. "0DTE", "all expiries", "weekly"), gamma_regime at the current spot (positive / negative / mixed / unclear),
zero_gamma (the flip strike), call_wall, put_wall, largest_positive_gex and largest_negative_gex (up to 3 strikes
each), vex_bias (one sentence: what dealers' vanna hedging does if implied volatility falls / rises), vex_levels,
user_notes (the trader's notes, summarised, keeping every number), read_confidence.
The trader's notes win over your read of an image when they disagree; say so in `unreadable`.

TRADER'S NOTES
{notes}"""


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


def _parse_time(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M", "%Y-%m-%d", "%b %d, %Y", "%d %b %Y", "%m/%d/%Y"):
        try:
            t = datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
        except ValueError:
            continue
        return t if t.tzinfo else t.astimezone()   # no zone given: your computer's local time
    return None


def check(read, sym, last_close, as_of_flag=None, mtimes=(), now=None):
    """Python sanity checks on the model's read. Returns the cleaned read with `use`, `as_of`, `as_of_source`, `warnings`."""
    now = now or datetime.now(timezone.utc)
    r = dict(read)
    warn = []
    # 1. As-of time: your --gex-asof flag, else the time printed on the map, else the files' modification time
    t, src = _parse_time(as_of_flag), "--gex-asof"
    if not t:
        t, src = _parse_time(r.get("as_of_on_map")), "printed on the map"
    if not t and mtimes:
        t, src = min(mtimes), "file modification time (pass --gex-asof if that is wrong)"
    if not t and not mtimes:
        t, src = now, "notes only, assumed current"
    max_age = float(os.environ.get("GD_GEX_MAX_AGE_HOURS", "24"))
    age_h = (now - t).total_seconds() / 3600 if t else None
    use = True
    if age_h is None:
        use = False
        warn.append("no as-of time: map not used (pass --gex-asof)")
    elif age_h > max_age:
        use = False
        warn.append(f"map is {age_h:.0f} h old (limit {max_age:.0f} h, GD_GEX_MAX_AGE_HOURS): not used")
    # 2. Same underlying and day: spot on the map vs last close
    spot = r.get("spot_on_map")
    gap_limit = float(os.environ.get("GD_GEX_MAX_SPOT_GAP_PCT", "5"))
    if isinstance(spot, (int, float)) and spot > 0 and last_close:
        gap = abs(spot / last_close - 1) * 100
        if gap > gap_limit:
            use = False
            warn.append(f"spot on map {spot:g} is {gap:.1f}% from last close {last_close:g} (limit {gap_limit:g}%): "
                        "wrong ticker, wrong day or a misread; map not used")
    tk = (r.get("ticker_on_map") or "").upper().replace("$", "").strip()
    if tk and tk != sym.upper():
        warn.append(f"map is for {tk}, you are trading {sym.upper()}: levels may need scaling (e.g. SPX is ~10x SPY)")
    # 3. Drop levels too far from price to matter (usually misreads)
    def near(x):
        return isinstance(x, (int, float)) and last_close and abs(x / last_close - 1) <= MAX_LEVEL_DISTANCE
    for k in ("zero_gamma", "call_wall", "put_wall"):
        if r.get(k) is not None and not near(r[k]):
            warn.append(f"{k} {r[k]} is over 30% from last close: dropped")
            r[k] = None
    for k in ("largest_positive_gex", "largest_negative_gex", "vex_levels"):
        lv = [x for x in (r.get(k) or []) if isinstance(x, dict)]
        kept = [x for x in lv if near(x.get("price"))]
        if len(kept) < len(lv):
            warn.append(f"{len(lv) - len(kept)} {k} level(s) over 30% from last close: dropped")
        r[k] = kept[:3]
    if r.get("read_confidence") == "low":
        warn.append("model read confidence is low: check the levels in this report against your heatmap")
    r.update(use=use, as_of=t.isoformat(timespec="minutes") if t else None, as_of_source=src, warnings=warn,
             age_hours=round(age_h, 1) if age_h is not None else None)
    return r


def as_text(r):
    """The block that goes into the prompts. Empty when the map is not used."""
    if not r or not r.get("use"):
        return ""
    lv = lambda xs: ", ".join(f"{x['price']:g}" + (f" ({x['note']})" if x.get("note") else "") for x in xs or []) or "n/a"
    num = lambda v: "n/a" if v is None else f"{v:g}"
    lines = [f"OPTIONS POSITIONING (trader-supplied GEX/VEX heatmap, read by {r.get('model', 'a model')}; "
             f"as of {r['as_of']} from {r['as_of_source']}; read confidence {r.get('read_confidence')})",
             f"Ticker on map: {r.get('ticker_on_map') or 'n/a'} · spot on map {num(r.get('spot_on_map'))} · expiries {r.get('expiries') or 'n/a'}",
             f"Gamma regime at spot: {r.get('gamma_regime')} · zero-gamma flip {num(r.get('zero_gamma'))} · "
             f"call wall {num(r.get('call_wall'))} · put wall {num(r.get('put_wall'))}",
             f"Largest +GEX strikes: {lv(r.get('largest_positive_gex'))}",
             f"Largest -GEX strikes: {lv(r.get('largest_negative_gex'))}",
             f"VEX (vanna): {r.get('vex_bias') or 'n/a'}; levels: {lv(r.get('vex_levels'))}"]
    if r.get("user_notes"):
        lines.append(f"Trader's notes: {r['user_notes']}")
    if r.get("warnings"):
        lines.append("Warnings: " + "; ".join(r["warnings"]))
    return "\n".join(lines)


def read(llm, sym, last_close, paths=(), notes=(), as_of=None, dry_run=False):
    """Returns (checked read dict or None, stage dict for the report)."""
    images, ntext, files, mtimes = load(paths, notes)
    if not images and not ntext:
        return None, None
    model = model_for("reader")
    stage = {"stage": "GEX/VEX heatmap (your input)", "model": model, "command": "files: " + (", ".join(files) or "notes only"),
             "output": "", "stderr": ""}
    prompt = READ.format(sym=sym.upper(), last=f"{last_close:g}" if last_close else "n/a", notes=ntext or "(none)")
    try:
        raw = parse_json(llm.ask("GEX/VEX reader", model, "You transcribe options-positioning charts exactly.", prompt,
                                 schema=SCHEMA, images=images))
    except Exception as e:
        return None, {**stage, "status": "failed: not used", "stderr": str(e)[:600]}
    if raw.get("dry_run"):
        return None, {**stage, "status": "dry-run", "output": f"{len(images)} image(s), {len(ntext)} characters of notes"}
    if "gamma_regime" not in raw:
        return None, {**stage, "status": "failed: unreadable answer, not used", "output": json.dumps(raw)[:2000]}
    r = check(raw, sym, last_close, as_of, mtimes)
    r["model"], r["files"] = model, files
    status = "ok (used)" if r["use"] else "not used: " + "; ".join(w for w in r["warnings"] if "not used" in w)
    shown = as_text({**r, "use": True})
    return r, {**stage, "status": status, "output": shown}
