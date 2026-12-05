"""The daily positioning brief: one self-contained HTML page (reports/daily/<session>.html). Everything is computed
locally from what `daily` just read and what the desk already saved. No model calls.

Layout, conclusion first:
  Header      session, map time, when it was generated, data quality.
  Overview    bottom line (fixed rules, not model-written), index tiles, market branch (card, VIX chart, what each
              branch arms, calendar), key levels, tickers mapped today, tickers not mapped since (levels from expired
              options left out), pit-reversal forward test, the full `watch` output.
  Each tab    a one-line read, the path chart with its legend, the paths, magnets by expiry, what changed since the
              last map, the last full run (long text folded), today's `watch` check, read notes, the technical read.
  Footer      method, glossary, disclaimer.

Prints to a clean PDF (every tab and folded section is expanded) and follows the browser's dark mode.
"""
import html
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from . import maps, paths, playbook


ORDER = "SPX,QQQ,NVDA,AAPL,MSFT,AMZN,AVGO,MU,AMD,TSLA,GOOGL,META"
esc = html.escape


def order(syms):
    pref = [s.strip().upper() for s in (os.environ.get("GD_REPORT_TICKERS") or ORDER).split(",") if s.strip()]
    return [s for s in pref if s in syms] + sorted(s for s in syms if s not in pref)


def week_ago(out_dir, sym, session, days=7):
    d = maps.map_dir(out_dir, sym)
    cut = (date.fromisoformat(session) - timedelta(days=days)).isoformat()
    olds = sorted(p for p in d.glob("*.json") if p.stem <= cut) if d.is_dir() else []
    return json.loads(olds[-1].read_text(encoding="utf-8")) if olds else None


def _tag(a, b, sig, grow, near):
    if a and b and (a > 0) != (b > 0):
        return f"FLIPPED {'+' if a > 0 else '-'}→{'+' if b > 0 else '-'}"
    if abs(a) < sig <= abs(b):
        return "NEW"
    if abs(b) < sig <= abs(a):
        return "FADED"
    if a and abs(b) >= abs(a) * (1 + grow):
        return f"GROWING {abs(b) / abs(a) - 1:+.0%}"
    if a and abs(b) <= abs(a) * (1 - grow):
        return f"SHRINKING {abs(b) / abs(a) - 1:+.0%}" + (" near price" if near else "")
    return ""


def level_changes(cur, prev, week):
    """Rows for every significant level today, or significant in the previous map: size now, vs prev, vs a week."""
    f = cur.get("features")
    if not f:
        return []
    today, spot, atr = cur["session"], f["spot"], f["atr"]
    lv, g_now = paths.levels(f, cur["cells"])
    mexp = paths.main_expiry(cur["cells"])
    sig = f["thresholds_k"]["significant"]
    if f.get("secondary"):
        sig = min([sig] + [abs(x["value_k"]) for x in f["secondary"]])
    grow = float(os.environ.get("GD_NODE_GROWTH") or 0.30)
    keep = {str(c.get("expiry"))[:10] for c in cur.get("cells") or []}
    g_prev = maps._net(prev.get("cells"), "GEX", alive_from=today, keep=keep) if prev else {}
    g_week = maps._net(week.get("cells"), "GEX", alive_from=today, keep=keep) if week else {}
    lo, hi = f["zone"]
    strikes = set(lv) | {k for k, v in g_prev.items() if abs(v) >= sig and lo <= k <= hi}
    rows = []
    for k in sorted(strikes, reverse=True):
        b = g_now.get(k, 0.0)
        a = g_prev.get(k) if prev else None
        w = g_week.get(k) if week else None
        near = abs(k - spot) <= atr
        rows.append({"strike": k, "now": b, "prev": a, "week": w, "expiry": mexp.get(k, ""), "atr": (k - spot) / atr,
                     "tag_prev": _tag(a or 0.0, b, sig, grow, near) if prev else "",
                     "tag_week": _tag(w or 0.0, b, sig, grow, near) if week else "",
                     "king": k == f["king"]["strike"], "floor": k == f.get("floor"), "ceiling": k == f.get("ceiling")})
    return rows


RUN_RE = re.compile(r"^([A-Z0-9.^-]+)-(\d{8})-(\d{4})\.md$")


ALIASES = {"GOOGL": ("GOOGL", "GOOG"), "GOOG": ("GOOG", "GOOGL")}


def last_full_run(out_dir, sym, session):
    """The newest full-run report for sym (or its share-class twin, GOOG/GOOGL), if not older than
    GD_REPORT_RUN_DAYS (7) before session."""
    for s in ALIASES.get(sym, (sym,)):
        r = _last_full_run(out_dir, s, session)
        if r:
            return r
    return None


def _last_full_run(out_dir, sym, session):
    best = None
    for p in list(Path(out_dir).glob(f"{sym}-*.md")) + list((Path(out_dir) / "archive").glob(f"{sym}-*.md")):
        m = RUN_RE.match(p.name)
        if m and m.group(1) == sym:
            if best is None or p.name > best.name or (p.name == best.name and p.parent == Path(out_dir)):
                best = p
    if not best:
        return None
    d = datetime.strptime(RUN_RE.match(best.name).group(2), "%Y%m%d").date()
    if (date.fromisoformat(session) - d).days > float(os.environ.get("GD_REPORT_RUN_DAYS") or 7):
        return None
    t = best.read_text(encoding="utf-8", errors="replace").splitlines()
    out = {"file": str(best.relative_to(out_dir)) if str(best).startswith(str(out_dir)) else best.name, "date": d.isoformat(), "verdict": "", "reasons": [], "risks": "", "wrong_if": "",
           "revisit": [], "agents": None}
    for i, line in enumerate(t):
        if line.startswith("## Final verdict:"):
            out["verdict"] = line.split("**")[1] if "**" in line else line[17:].strip()
        elif line.startswith("Judge (") and not out["reasons"]:
            for x in t[i + 1:]:
                if not x.startswith("- "):
                    break
                out["reasons"].append(x[2:])
        elif line.startswith("Key risks:") and not out["risks"]:
            out["risks"] = line[len("Key risks:"):].strip()
        elif line.startswith("Proven wrong if:") and not out["wrong_if"]:
            out["wrong_if"] = line[len("Proven wrong if:"):].strip()
        elif line.startswith("## Revisit if"):
            for x in t[i + 1:]:
                if x.startswith("## "):
                    break
                if x.startswith("- "):
                    out["revisit"].append(x[2:])
    ag = best.with_name(best.stem + "-agents.md")
    agents = sorted(best.parent.glob(f"{sym}-{RUN_RE.match(best.name).group(2)}-*-agents.md"))
    out["agents"] = (ag if ag.exists() else agents[-1] if agents else None)
    out["agents"] = out["agents"].name if out["agents"] else None
    return out



def watch_blocks(text):
    """`watch` output split per ticker (lines from 'SYM: close ...' to the next blank line) + the template line."""
    blocks, cur, tmpl = {}, None, []
    for line in (text or "").splitlines():
        m = re.match(r"^([A-Z0-9.^]+): close ", line)
        if m:
            cur = m.group(1)
            blocks[cur] = [line]
        elif cur and line.strip():
            blocks[cur].append(line)
        else:
            cur = None
        if line.startswith("Template A"):
            tmpl.append(line)
    return blocks, tmpl


def _alerts(lines):
    keys = ("PLAYBOOK", "WARNING", "MET", " met", "reached", "-> full run: suggested", "signal turned")
    return [x.strip() for x in lines if any(k in x for k in keys) and "not yet" not in x and "none reached" not in x]


def _num(v, nd=1):
    return "" if v is None else f"{v / 1000:,.{nd}f}M"


def _atr(f, k):
    return "none" if k is None else f"{k:g} ({(k - f['spot']) / f['atr']:+.1f} ATR)"




# ---- formatting -------------------------------------------------------------------------------------------------

def fk(k):
    """A strike or level: thousands separators, no trailing zeros."""
    return "–" if k is None else f"{k:,g}"


def fp(x, nd=2):
    """A price."""
    return "–" if x is None else f"{x:,.{nd}f}"


def fd(s, year=False):
    """'2026-12-04' -> 'Fri 4 Dec' (or 'Fri 4 Dec 2026')."""
    try:
        d = s if isinstance(s, date) else date.fromisoformat(str(s)[:10])
    except ValueError:
        return str(s)
    return f"{d:%a} {d.day} {d:%b}" + (f" {d.year}" if year else "")


def m_atr(k, spot, atr):
    """The level's distance from price in ATRs, as a small grey number."""
    if k is None or not atr:
        return ""
    return f"<span class='m'>{(k - spot) / atr:+.1f}</span>"


def lvl(k, spot, atr):
    return "–" if k is None else f"{fk(k)}{m_atr(k, spot, atr)}"


CLEAN = [(re.compile(r"\bin Vibe-Trading \([^)]*\) engine files,?\s*", re.I), "in the backtest, "),
         (re.compile(r"\bVibe-Trading \([^)]*\)"), "the backtest"),
         (re.compile(r"\bVibe-Trading\b"), "the backtest"),
         (re.compile(r"\bPRICE METRICS \(Python\)"), "price data"),
         (re.compile(r"\b(the )?HARD RULES\b"), "the desk's rules")]


def clean(t):
    """Reader-facing text without internal tool names."""
    t = t or ""
    for rx, rep in CLEAN:
        t = rx.sub(rep, t)
    return t[:1].upper() + t[1:] if t else t


def split_first(t):
    """(first sentence, rest)."""
    m = re.search(r"(?<=[.;])\s+(?=[A-Z(])", t or "")
    return (t, "") if not m else (t[:m.start()], t[m.end():])


def fold(summary, inner, open_=False):
    return f"<details{' open' if open_ else ''}><summary>{summary}</summary>{inner}</details>" if inner else ""


IMPORTANT = ("cropped out", "did not fit", "not read", "low confidence", "cut off", "not checked", "beyond the read window")


def merge_pairs(ws):
    """'x-gex.webp: same text' and 'x-vex.webp: same text' -> one line naming both images."""
    out, seen = [], {}
    for w in ws or []:
        m = re.match(r"^(\S+-(?:gex|vex)\.\w+): (.*)$", w)
        if not m:
            out.append(w)
            continue
        if m.group(2) in seen:
            i = seen[m.group(2)]
            out[i] = out[i].replace(": ", f" and {m.group(1)}: ", 1)
        else:
            seen[m.group(2)] = len(out)
            out.append(w)
    return out


def split_warnings(ws):
    ws = merge_pairs(ws)
    imp = [w for w in ws or [] if any(x in w for x in IMPORTANT)]
    return imp, [w for w in ws or [] if w not in imp]


# ---- per-ticker pieces ------------------------------------------------------------------------------------------

def magnets(f):
    """[(expiry, strike)]: the King (when +GEX) and pin zones within 2 ATR, in expiry order, still ahead."""
    spot, atr, s = f["spot"], f["atr"], str(f.get("session") or "")
    items = []
    k = f["king"]
    if k["sign"] == "+" and k.get("expiry") and abs(k["strike"] - spot) <= 2 * atr:
        items.append((str(k["expiry"])[:10], k["strike"]))
    for p in f.get("pin_zones") or []:
        if p.get("expiry") and abs(p["strike"] - spot) <= 2 * atr:
            items.append((str(p["expiry"])[:10], p["strike"]))
    return sorted({(e, x) for e, x in items if e > s})


def magnet_text(f):
    mg = magnets(f)
    return " → ".join(f"{fk(x)} into {fd(e)}" for e, x in mg)


def headline(sym, f, regime, sc, run):
    """One line that says what the map means now."""
    base = next((s for s in sc if s["name"] == "Base"), None)
    bits = [f"<b>{esc(regime)}</b> near price {fp(f['spot'])}"]
    if base:
        bits.append(esc(base["why"].split(" (vol")[0].replace("long gamma near spot: ", "").replace("short gamma near spot: ", "")))
    if run:
        bits.append(f"last full run {fd(run['date'])}: <b>{esc(run['verdict'])}</b>")
    return "<p class='lead'>" + " · ".join(bits) + "</p>"


LEGEND = ("<div class='legend'><span><i style='background:#c99700'></i>King</span><span><i style='background:#159a7a'></i>+GEX "
          "(dampens)</span><span><i style='background:#c2185b'></i>−GEX (amplifies)</span><span><i style='background:#e6e6e6'>"
          "</i>air pocket</span><span><i style='background:#dbe9f6'></i>expected range (ATR × √days)</span><span>dashed gold: "
          "King and pin expiries</span></div>")


def tab_html(sym, info, prev, week, run, wlines):
    cur, f = info["cur"], info["cur"].get("features")
    if not f:
        return "<p>No map features (the read had no usable cells).</p>"
    out = []
    regime, sc = paths.scenarios(f, cur["cells"], cur.get("vol_state"))
    if info.get("stale"):
        out.append(f"<p class='warn'>Map of {fd(cur['session'])}: levels from options that have expired since are left out. "
                   "Take a fresh map before relying on it.</p>")
    out.append(headline(sym, f, regime, sc, run))
    imp, rest = split_warnings(info.get("warnings"))
    out += [f"<p class='warn'>{esc(w)}</p>" for w in imp]
    alerts = _alerts(wlines)
    if alerts:
        out.append("<div class='alerts'>" + "".join(f"<div>{esc(a)}</div>" for a in alerts) + "</div>")
    try:
        out.append(paths.body(sym, info["bars"], f, cur["cells"], cur.get("vol_state"), levels_table=False))
        out.append(LEGEND)
    except Exception as e:
        out.append(f"<p class='warn'>Path chart not drawn: {esc(str(e)[:160])}</p>")
    mt = magnet_text(f)
    if mt:
        out.append(f"<p><b>Magnets by expiry</b> (price tends to drift toward each into its expiry; the pull ends after it): "
                   f"{esc(mt)}</p>")
    rows = level_changes(cur, prev, week)
    far = [r for r in rows if r["tag_prev"] == "FADED" and abs(r["now"]) < 1e-9 and abs(r["atr"]) > 2]
    rows = [r for r in rows if r not in far]
    show_week = any(r["week"] is not None for r in rows)
    cls = lambda t: "up" if t.startswith(("GROWING", "NEW")) else "down" if t.startswith(("SHRINKING", "FADED", "FLIPPED")) else ""
    trs = []
    for r in rows:
        role = " ".join(x for x, on in (("King", r["king"]), ("floor", r["floor"]), ("ceiling", r["ceiling"])) if on)
        trs.append(f"<tr><td class='n'><b>{fk(r['strike'])}</b></td><td>{esc(role)}</td>"
                   f"<td class='n'>{'+' if r['now'] > 0 else '−' if r['now'] < 0 else ''}{_num(abs(r['now']))}</td>"
                   f"<td>{fd(r['expiry']) if r['expiry'] else ''}</td><td class='n'>{r['atr']:+.1f}</td>"
                   f"<td class='n'>{_num(r['prev']) if r['prev'] is not None else '–'}</td><td class='{cls(r['tag_prev'])}'>{esc(r['tag_prev'])}</td>"
                   + (f"<td class='n'>{_num(r['week']) if r['week'] is not None else '–'}</td><td class='{cls(r['tag_week'])}'>{esc(r['tag_week'])}</td>"
                      if show_week else "") + "</tr>")
    hdr_prev = f"{fd(prev['session'])} map" if prev else "previous map (none yet)"
    out.append("<h3>What changed since the last map</h3>")
    moved = [x.strip() for x in info.get("changes") or [] if x.strip().startswith(("floor moved", "ceiling moved", "King moved", "rolled off"))]
    if moved:
        out.append("<p class='note'>" + " · ".join(esc(_moved(x)) for x in moved) + "</p>")
    out.append("<div class='tw'><table><tr><th class='n'>Strike</th><th>Role</th><th class='n'>Net GEX now</th><th>Main expiry</th>"
               f"<th class='n'>ATR</th><th class='n'>{esc(hdr_prev)}</th><th>Change</th>"
               + (f"<th class='n'>{fd(week['session'])} map</th><th>Change</th>" if show_week else "")
               + f"</tr>{''.join(trs)}</table></div>"
               "<p class='note'>Net GEX on expiries still open today; options that expired are left out."
               + (f" Gone since the last map, more than 2 ATR away: {', '.join(fk(r['strike']) for r in far)}." if far else "")
               + "</p>")
    if run:
        out.append(f"<h3>Last full run: {fd(run['date'])}, <b>{esc(run['verdict'])}</b></h3>")
        reasons = [split_first(clean(r)) for r in run["reasons"][:2]]
        out.append("<ul>" + "".join(f"<li>{esc(a)}{fold('more', '<p>' + esc(b) + '</p>') if b else ''}</li>" for a, b in reasons) + "</ul>")
        if run["revisit"]:
            out.append("<p><b>Revisit if</b></p><ul>" + "".join(f"<li>{esc(clean(r))}</li>" for r in run["revisit"][:3]) + "</ul>")
        extra = ""
        if run["risks"]:
            extra += "<p><b>Key risks (analyst)</b></p><ul>" + "".join(
                f"<li>{esc(clean(x.strip()))}</li>" for x in run["risks"].split(";") if x.strip()) + "</ul>"
        if run["wrong_if"]:
            extra += f"<p><b>Proven wrong if</b>: {esc(clean(run['wrong_if']))}</p>"
        extra += (f"<p class='note'>Source files: {esc(run['file'])}" + (f", {esc(run['agents'])}" if run.get("agents") else "")
                  + "</p>")
        out.append(fold("Risks, invalidation and source files", extra))
    else:
        out.append("<p class='note'>No full run in the last 7 days.</p>")
    if wlines:
        out.append(fold("Today's <code>watch</code> check", "<pre>" + esc("\n".join(wlines)) + "</pre>"))
    if info.get("expiry_week") or rest:
        out.append(fold(f"Read notes ({len(rest) + len(info.get('expiry_week') or [])})",
                        "<ul>" + "".join(f"<li>{esc(w)}</li>" for w in rest)
                        + "".join(f"<li>Expiry week: {esc(x)}</li>" for x in info.get("expiry_week") or []) + "</ul>"))
    st = playbook.structure(f, {"vix": {"state": cur.get("vol_state")}} if cur.get("vol_state") else None)
    out.append(fold("Technical read", (
        f"<ul><li>Phase: {esc(str(st.get('phase')))} (from the volatility state)</li>"
        f"<li>Strikes nearest price with at least a third of the King's size, front expiries: {esc(str(st.get('configuration')))}</li>"
        f"<li>Sign of GEX and VEX within 1 ATR of price: {esc(str(st.get('alignment_near')))}</li>"
        f"<li>VEX, 8 to 30 days: {esc(str(st.get('vex_middle')))}</li></ul>")))
    return "\n".join(out)


def _moved(x):
    """'floor moved: 7245.0 -> 7150.0' -> 'floor 7,245 → 7,150'; the rolled-off line in plain dates and millions."""
    m = re.match(r"(floor|ceiling|King) moved: ([\d.]+) -> ([\d.]+)", x)
    if m:
        return f"{m.group(1)} {fk(float(m.group(2)))} → {fk(float(m.group(3)))}"
    m = re.match(r"rolled off since then: ([\d\-, ]+) \(([\d,.]+)K of GEX", x)
    if m:
        ds = [fd(d.strip()) for d in m.group(1).split(",") if d.strip()]
        when = ds[0] if len(ds) == 1 else ", ".join(ds[:-1]) + " and " + ds[-1]
        return f"{when} expiries rolled off ({float(m.group(2).replace(',', '')) / 1000:,.1f}M of GEX)"
    return x


def biggest_change(info, rows, f):
    """A floor, King or ceiling move first; else the largest change near price."""
    for x in info.get("changes") or []:
        if x.strip().startswith(("floor moved", "King moved", "ceiling moved")):
            return _moved(x.strip())
    moves = [r for r in rows if r["tag_prev"]]
    if not moves:
        return ""
    w = lambda r: abs(r["now"] - (r["prev"] or 0)) * (2 if abs(r["atr"]) <= 2 else 0.5)
    r = max(moves, key=w)
    return f"{fk(r['strike'])} {r['tag_prev'].lower()}"


def overview_row(sym, info, rows, run, wlines):
    f = info["cur"].get("features") or {}
    if not f:
        return 0, f"<tr><td>{esc(sym)}</td><td colspan='8'>no usable map</td></tr>"
    x = info.get("summary") or {}
    alerts = _alerts(wlines)
    moves = [r for r in rows if r["tag_prev"]]
    near = [k for k in (f.get("floor"), f.get("ceiling")) if k is not None and abs(k - f["spot"]) <= 0.5 * f["atr"]]
    score = 3 * len(alerts) + min(3, len(moves)) + 2 * len(near) + (1 if info.get("warnings") else 0)
    sp, a = f["spot"], f["atr"]
    reg = x.get("regime", "")
    return score, (f"<tr><td><a href='#{esc(sym)}' onclick=\"show('{esc(sym)}');return false\"><b>{esc(sym)}</b></a></td>"
                   f"<td class='n'>{fp(sp)}</td><td class='{'down' if reg == 'short gamma' else 'up' if reg == 'long gamma' else ''}'>{esc(reg)}</td>"
                   f"<td class='n'>{lvl(f.get('floor'), sp, a)}{' <span class=m>fades</span>' if x.get('floor_fades') else ''}</td>"
                   f"<td class='n'>{lvl(f['king']['strike'], sp, a)} <span class='m'>{esc(f['king']['sign'])}</span></td>"
                   f"<td class='n'>{lvl(f.get('ceiling'), sp, a)}</td>"
                   f"<td>{esc(biggest_change(info, rows, f))}</td>"
                   f"<td>{esc('; '.join(alerts)[:180]) or '–'}</td>"
                   f"<td>{(fd(run['date']) + ' ' + esc(run['verdict'])) if run else '–'}</td></tr>")


def stale_levels(cells, close, lo=None, hi=None):
    """(floor, King, ceiling) of the options still open, measured from today's close: the largest +GEX strike below
    and above it, and the largest strike by size. Strikes outside [lo, hi] (what the map read) are left out."""
    net = {}
    for c in cells or []:
        if c.get("kind") != "GEX":
            continue
        try:
            k = float(c["strike"])
            net[k] = net.get(k, 0.0) + float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            continue
    net = {k: v for k, v in net.items() if (lo is None or k >= lo) and (hi is None or k <= hi)}
    if not net or close is None:
        return None, None, None
    below = {k: v for k, v in net.items() if k < close and v > 0}
    above = {k: v for k, v in net.items() if k > close and v > 0}
    return (max(below, key=below.get) if below else None, max(net, key=lambda k: abs(net[k])),
            max(above, key=above.get) if above else None)


def stale_row(sym, info):
    """A ticker not mapped today: its map date, today's close and the levels still open, measured from that close."""
    cur, f = info["cur"], info["cur"].get("features") or {}
    close, spot0 = info.get("last_close"), cur.get("spot") or f.get("spot")
    gone = info.get("expired") or 0
    chg = (f" <span class='m'>{(close / spot0 - 1) * 100:+.1f}%</span>" if close and spot0 else "")
    zone = f.get("zone") or [None, None]
    fl, king, ce = stale_levels(cur.get("cells"), close, *zone)
    a = f.get("atr") or cur.get("atr")
    out_of_range = close is not None and zone[0] is not None and not (zone[0] <= close <= zone[1])
    if king is None:
        mid = "<td colspan='3'>all mapped positioning has expired</td>"
    else:
        mid = (f"<td class='n'>{lvl(fl, close, a)}</td><td class='n'>{lvl(king, close, a)}</td><td class='n'>{lvl(ce, close, a)}</td>")
    return (f"<tr><td>{esc(sym)}</td><td>{fd(cur['session'])}</td><td class='n'>{fp(close)}{chg}</td>{mid}"
            f"<td class='n'>{gone}%</td><td>{'price has left the mapped range' if out_of_range else ''}</td></tr>")


# ---- overview pieces --------------------------------------------------------------------------------------------

def key_levels(b, br):
    """Indexes and the VIX in one table."""
    if not b or (not b.get("indexes") and not b.get("vix")):
        return "<p class='note'>No index map in the last 7 days.</p>"
    rows = []
    for x in b.get("indexes") or []:
        sp, a = x["spot"], (abs(x["king"] - x["spot"]) / abs(x["king_atr"]) if x.get("king_atr") else None)
        pins = ", ".join(f"{fk(k)} into {fd(e)}" for k, e in x["pins"]) or "–"
        rows.append(f"<tr><td><b>{esc(x['symbol'])}</b></td><td class='n'>{fp(sp)}</td>"
                    f"<td class='{'down' if x['regime'] == 'short gamma' else 'up' if x['regime'] == 'long gamma' else ''}'>{esc(x['regime'])}</td>"
                    f"<td class='n'>{lvl(x['floor'], sp, a)}{' <span class=m>fades</span>' if x['floor_fades'] else ''}</td>"
                    f"<td class='n'>{lvl(x['king'], sp, a)} <span class='m'>{esc(x['king_sign'])}</span></td>"
                    f"<td class='n'>{lvl(x['ceiling'], sp, a)}</td><td>{esc(pins)}</td><td>{fd(x['session'])}</td></tr>")
    v = b.get("vix")
    if v:
        rows.append(f"<tr><td><b>VIX</b></td><td class='n'>{fp(v['spot'])}</td><td>positioning</td>"
                    f"<td class='n'>settle {fk(v['settle'])}</td><td class='n'>pivot {fk(v['pivot'])} <span class='m'>"
                    f"{'−' if v['pivot_k'] < 0 else '+'}</span></td><td class='n'>brake {fk(v['brake'])}</td>"
                    f"<td>mostly {fd(v['main_expiry'])}</td><td>{fd(v['session'])}</td></tr>")
    miss = f" No map in the last 7 days: {', '.join(b['missing'])}." if b.get("missing") else ""
    return ("<div class='tw'><table><tr><th>Index</th><th class='n'>Price at map</th><th>Regime</th><th class='n'>Floor</th>"
            "<th class='n'>King</th><th class='n'>Ceiling</th><th>Pins</th><th>Map of</th></tr>" + "".join(rows) + "</table></div>"
            f"<p class='note'>Grey numbers: distance from price in ATRs. Market label: <b>{esc(b['label'])}</b>.{esc(miss)} A long "
            "trade gets the market_short_gamma warning when an index is short gamma with no floor within 1.5 ATR.</p>")


def bottom_line(b, br, cal, arm, scen=None):
    """Two or three sentences built from fixed rules (not model-written)."""
    out = []
    if br:
        pos = {"chop": f"sits between its {fk(br['lo'])} calm-down line and {fk(br['hi'])} stress line",
               "calm": f"is below its {fk(br['lo'])} calm-down line", "stress": f"is above its {fk(br['hi'])} stress line"}[br["branch"]]
        out.append(f"Branch is <b>{esc(br['label'])}</b>: the VIX ({br['close']:.2f}) {pos}.")
    chop = {s.split(" ", 1)[0]: s.split(" ", 1)[1] for s in (arm or {}).get("chop") or [] if " " in s}
    for x in (b or {}).get("indexes") or []:
        t = chop.get(x["symbol"])
        out.append(f"{esc(x['symbol'])} is {esc(x['regime'])}" + (f": {esc(t.replace(' (short gamma)', ''))}." if t else "."))
    for r in scen or []:
        if r.get("error"):
            continue
        live = [p.get("label", p.get("id")) for p in r["plays"] if p["outcome"]["state"] in ("triggered", "live")]
        out.append(f"Scenario {esc(r['name'])}: {esc(r['status'])}, {r['met']} of {r['total']} checks met"
                   + (f"; play{'s' if len(live) > 1 else ''} on: {esc(', '.join(live))}" if live else "") + ".")
    ev = [(d, labs) for d, labs in cal or [] if any("expiry" not in l for l in labs)]
    nxt = (ev or cal or [None])[0]
    if nxt:
        out.append(f"Next on the calendar: {fd(nxt[0])}, {esc(', '.join(nxt[1]))}.")
    return "<div class='bl'><div class='kicker'>Bottom line</div>" + " ".join(out) + "</div>" if out else ""


def tiles(b, br):
    t = []
    if br:
        probes = sum(1 for n in br["notes"] if n.startswith("probe"))
        t.append(f"<div class='tile'><div class='k'>Branch</div><div class='v {esc(br['branch'])}'>{esc(br['label'].capitalize())}</div>"
                 f"<div class='k'>day {br['days']} · {'no probes' if not probes else str(probes) + ' probe' + ('s' if probes > 1 else '')}</div></div>")
    for x in (b or {}).get("indexes") or []:
        cls = "down" if x["regime"] == "short gamma" else "up" if x["regime"] == "long gamma" else ""
        t.append(f"<div class='tile'><div class='k'>{esc(x['symbol'])}</div><div class='v'>{fp(x['spot'])}</div>"
                 f"<div class='k {cls}'>{esc(x['regime'])}</div></div>")
    if br and len(br.get("bars") or []) >= 2:
        prev, c = br["bars"][-2][4], br["bars"][-1][4]
        ch = (c / prev - 1) * 100 if prev else 0
        t.append(f"<div class='tile'><div class='k'>VIX</div><div class='v'>{c:.2f}</div>"
                 f"<div class='k {'down' if ch > 0 else 'up'}'>{ch:+.1f}% on the day</div></div>")
    return "<div class='tiles'>" + "".join(t) + "</div>" if t else ""


def quality(infos, skipped):
    fresh = [s for s, i in infos.items() if not i.get("stale")]
    flagged = [s for s, i in infos.items() if not i.get("stale") and split_warnings(i.get("warnings"))[0]]
    txt = f"{len(fresh)} map{'s' if len(fresh) != 1 else ''} read today" + (f" ({', '.join(fresh)})" if fresh else "")
    if flagged:
        txt += f" · check {', '.join(flagged)} (see {'its tab' if len(flagged) == 1 else 'their tabs'})"
    if skipped:
        txt += f" · {len(skipped)} not read"
    return f"<span class='{'warn' if flagged or skipped else 'up'}'>{esc(txt)}</span>"


METHOD = """<h3>Method</h3>
<p>Screenshots of the GEX and VEX heatmaps are read by a vision model into numbers per strike and expiry; everything else
here is arithmetic on those numbers and on daily prices, with no model calls. The King is the strike with the most net
GEX; the floor and ceiling are the largest positive-GEX strikes below and above price in the front expiries. Paths are
conditions, not forecasts. The market branch compares the VIX close with two lines read off the VIX map and changes only
on a confirmed close. Full runs (backtests, analysts and a judge) are separate and shown only when one ran in the last 7
days.</p>
<h3>Glossary</h3>
<dl class='gl'><dt>GEX</dt><dd>dealer gamma per strike. Positive GEX dampens moves (dealers sell rallies, buy dips); negative
GEX amplifies them.</dd><dt>VEX</dt><dd>dealer vanna: how their hedges change when volatility moves.</dd>
<dt>King</dt><dd>the largest net GEX strike: a magnet, not a direction.</dd><dt>Floor, ceiling</dt><dd>the largest
positive GEX below and above price: where moves tend to slow.</dd><dt>Pin, magnet</dt><dd>a strike price tends to drift
toward into its expiry; the pull ends after it.</dd><dt>Air pocket</dt><dd>a range with little positioning: price moves
through it quickly.</dd><dt>Long / short gamma</dt><dd>whether dealers dampen or amplify moves near price.</dd>
<dt>ATR</dt><dd>average true range, the typical daily move; distances are shown in ATRs.</dd><dt>Branch</dt><dd>calm-down,
chop or stress, from the VIX close against its map lines.</dd><dt>Probe</dt><dd>an intraday move through a line that the
close did not keep.</dd></dl>
<p class='note'>Research and paper trading only. Nothing here is an order or financial advice.</p>"""

CSS = """
:root{--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e3e6;--bg:#fff;--soft:#f5f5f7;--accent:#2f6fd1;--up:#1e8449;--down:#c0392b;
--warn:#9a5b00;--hl:#fff6d6}
@media (prefers-color-scheme:dark){:root{--fg:#ececef;--mut:#a0a0a8;--line:#38383e;--bg:#151518;--soft:#222227;
--accent:#6ea0ff;--up:#4cc38a;--down:#ff7a70;--warn:#e3a54a;--hl:#3a3320}}
body{font-family:-apple-system,BlinkMacSystemFont,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:14px;line-height:1.5;
margin:0 auto;padding:18px 20px 40px;color:var(--fg);background:var(--bg);max-width:1180px}
h1{font-size:22px;font-weight:600;margin:0}h2{font-size:19px;font-weight:600;margin:16px 0 4px}
h3{font-size:15px;font-weight:600;margin:22px 0 8px}
header{border-bottom:1px solid var(--fg);padding-bottom:8px;margin-bottom:6px;display:flex;justify-content:space-between;
gap:12px;flex-wrap:wrap;align-items:flex-end}
.meta{color:var(--mut);font-size:12px}.kicker{color:var(--mut);font-size:12px;margin-bottom:2px}
table{border-collapse:collapse;margin:6px 0 10px;width:100%}
td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top;font-size:13px}
th{font-weight:600;color:var(--mut);font-size:12px;border-bottom:1px solid var(--mut)}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.m{color:var(--mut);font-size:11px;margin-left:4px}.tw{overflow-x:auto}
.note{color:var(--mut);font-size:12px}.warn{color:var(--warn)}.up{color:var(--up)}.down{color:var(--down)}
.lead{font-size:15px;margin:4px 0 10px}
.alerts{border-left:3px solid var(--warn);padding:6px 12px;margin:8px 0;background:var(--hl)}
.bl{border-left:3px solid var(--accent);background:var(--soft);padding:10px 14px;margin:14px 0;font-size:15px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:12px 0}
.tile{background:var(--soft);border-radius:8px;padding:10px 12px}.tile .k{font-size:12px;color:var(--mut)}
.tile .k.up{color:var(--up)}.tile .k.down{color:var(--down)}
.tile .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.v.calm{color:var(--up)}.v.stress{color:var(--down)}
.card{border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:8px 0}
.big{font-size:22px;font-weight:600}.big.calm{color:var(--up)}.big.stress{color:var(--down)}
th.cur,td.cur{background:var(--hl)}
.cal{display:flex;flex-wrap:wrap;gap:8px}.cal div{border:1px solid var(--line);border-radius:6px;padding:6px 10px;min-width:120px}
.cal span{display:block;color:var(--mut);font-size:12px}
.tabs{position:sticky;top:0;background:var(--bg);padding:6px 0;border-bottom:1px solid var(--line);z-index:2;margin-bottom:6px}
.tabs button{font:inherit;font-size:13px;border:1px solid var(--line);background:var(--soft);color:var(--fg);padding:4px 10px;
margin:2px;cursor:pointer;border-radius:6px}.tabs button.on{background:var(--fg);color:var(--bg);border-color:var(--fg)}
.pane{display:none}.pane.on{display:block}
svg{max-width:100%;height:auto;display:block;border-radius:6px;margin:6px 0}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:var(--mut);margin:2px 0 10px}
.legend i{display:inline-block;width:14px;height:8px;margin-right:5px;vertical-align:middle;border-radius:2px}
details{margin:8px 0}summary{cursor:pointer;color:var(--accent);font-size:13px}
pre{white-space:pre-wrap;font-family:Menlo,Consolas,monospace;font-size:12px;background:var(--soft);padding:10px;border-radius:6px}
code{font-family:Menlo,Consolas,monospace;font-size:12px}ul{margin:6px 0;padding-left:20px}li{margin:3px 0}
footer{margin-top:28px;border-top:1px solid var(--line);padding-top:6px}
dl.gl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;font-size:13px}dl.gl dt{font-weight:600}dl.gl dd{margin:0}
@media (max-width:700px){body{padding:10px}.tile .v{font-size:18px}h1{font-size:19px}}
@media print{.tabs{display:none}.pane{display:block!important;break-before:page}#p-Overview{break-before:auto}
body{max-width:none;padding:0;font-size:11pt;color:#000;background:#fff}summary{display:none}
@page{size:A4;margin:14mm}}
"""


def vix_chart(b):
    """Small SVG: the VIX's last 60 closes with the branch lines and zones (calm-down below, stress above)."""
    bars = b.get("bars") or []
    if len(bars) < 2:
        return ""
    W, H, L, R, T, Bm = 1120, 260, 60, 150, 16, 28
    ks = [x for x in (b["lo"], b["hi"], b["settle"], b["brake"]) if x is not None]
    vals = [x[4] for x in bars] + [x[2] for x in bars] + [x[3] for x in bars] + ks
    lo_, hi_ = min(vals), max(vals)
    pad = (hi_ - lo_) * 0.08 or 1
    lo_, hi_ = lo_ - pad, hi_ + pad
    pw = W - L - R
    xs = lambda i: L + (i + 0.5) * pw / len(bars)
    y = lambda v: T + (hi_ - v) / (hi_ - lo_) * (H - T - Bm)
    e = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Helvetica,Arial,sans-serif" font-size="11" '
         f'role="img" aria-label="VIX closes with branch lines">', f'<rect width="{W}" height="{H}" fill="#ffffff"/>']
    if b["lo"] is not None:
        e.append(f'<rect x="{L}" y="{y(b["lo"]):.1f}" width="{pw}" height="{H - Bm - y(b["lo"]):.1f}" fill="#e8f5ee"/>')
    if b["hi"] is not None:
        e.append(f'<rect x="{L}" y="{T}" width="{pw}" height="{y(b["hi"]) - T:.1f}" fill="#fbeaea"/>')
    for k, col, name, dash in ((b["lo"], "#1e8449", "calm-down line", ""), (b["hi"], "#c0392b", "stress line", ""),
                               (b["settle"], "#159a7a", "settle", "4,3"), (b["brake"], "#b08900", "brake", "4,3")):
        if k is None or not (lo_ <= k <= hi_):
            continue
        e.append(f'<line x1="{L}" y1="{y(k):.1f}" x2="{L + pw}" y2="{y(k):.1f}" stroke="{col}" stroke-width="1.3"'
                 + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")
        e.append(f'<text x="{L + pw + 6}" y="{y(k) + 4:.1f}" fill="{col}">{name} {k:g}</text>')
    pts = " ".join(f"{xs(i):.1f},{y(x[4]):.1f}" for i, x in enumerate(bars))
    e.append(f'<polyline fill="none" stroke="#222" stroke-width="1.6" points="{pts}"/>')
    e.append(f'<circle cx="{xs(len(bars) - 1):.1f}" cy="{y(bars[-1][4]):.1f}" r="3.5" fill="#222"/>')
    for i in range(5):
        v = lo_ + (hi_ - lo_) * i / 4
        e.append(f'<text x="{L - 6}" y="{y(v) + 4:.1f}" text-anchor="end" fill="#666">{v:.1f}</text>')
    for i in range(0, len(bars), 10):
        e.append(f'<text x="{xs(i):.1f}" y="{H - 10}" text-anchor="middle" fill="#666">{esc(bars[i][0][5:])}</text>')
    e.append("</svg>")
    return "".join(e)


def branch_html(b, cal, arm):
    """The market-branch card: current branch, lines, confirmation rules, probes, calendar and what each branch arms."""
    if not b:
        return ("<p class='note'>No market branch: it needs a VIX map (vix-gex.webp / vix-vex.webp) from the last 7 days.</p>")
    from . import branch as br
    card = (f"<div class='card'>"
            f"<div class='big {esc(b['branch'])}'>{esc(b['label'].capitalize())}</div>"
            f"<div>VIX close {b['close']:.2f} on {fd(b['date'])} · day {b['days']} (since {fd(b['since'])}) · "
            f"calm-down line {b['lo']:g} · stress line {b['hi']:g}"
            + (f" · brake {b['brake']:g}" if b["brake"] is not None else "") + (f" · settle {b['settle']:g}" if b["settle"] is not None else "")
            + f"</div><div class='note'>Confirmed by {esc(br.rules_text(b))}. Lines from the VIX map of {fd(b['map'])}; "
            "VIX options settle on that month's VIX future, so the lines are approximate.</div>"
            + "".join(f"<div class='warn'>{esc(n)}</div>" for n in b["notes"])
            + (f"<div class='note'>Probes today: none.</div>" if not any(n.startswith("probe") for n in b["notes"]) else "")
            + "</div>")
    cols = [("calm", "Calm-down"), ("chop", "Chop"), ("stress", "Stress")]
    th = "".join(f"<th class='{'cur' if k == b['branch'] else ''}'>{esc(n)}{' (now)' if k == b['branch'] else ''}</th>" for k, n in cols)
    n = max([len(arm.get(k) or []) for k, _ in cols] + [1])
    trs = "".join("<tr>" + "".join(f"<td class='{'cur' if k == b['branch'] else ''}'>{esc((arm.get(k) or [''] * n)[i] if i < len(arm.get(k) or []) else '')}</td>"
                                   for k, _ in cols) + "</tr>" for i in range(n))
    armed = f"<h3>What each branch arms</h3><table class='armed'><tr>{th}</tr>{trs}</table>"
    calh = ""
    if cal:
        calh = "<h3>Calendar</h3><div class='cal'>" + "".join(
            f"<div><b>{d:%a} {d.day} {d:%b}</b><span>{esc(', '.join(labs))}</span></div>" for d, labs in cal) + "</div>"
    return card + vix_chart(b) + armed + calh


def build(out_dir, session, infos, watch_text="", backdrop=None, skipped=(), branch=None, scenarios=None):
    blocks, tmpl = watch_blocks(watch_text)
    from .options_map import VOL_INDEXES
    syms = order([s for s in infos if s.upper() not in VOL_INDEXES])        # the VIX is shown in the backdrop, not as a tab
    stale_tabs = (os.environ.get("GD_REPORT_STALE_TABS") or "0").strip() not in ("", "0", "false", "no")
    tabs, rows_idx, rows_tk, rows_old = [], [], [], []
    for s in syms:
        info = infos[s]
        cur = info["cur"]
        prev = maps.previous(out_dir, s, cur["session"])
        week = week_ago(out_dir, s, cur["session"])
        run = last_full_run(out_dir, s, session)
        wl = blocks.get(s, [])
        if info.get("stale"):
            rows_old.append(stale_row(s, info))
            if not stale_tabs:
                continue
        else:
            rows = level_changes(cur, prev, week)
            score, tr = overview_row(s, info, rows, run, wl)
            (rows_idx if s in ("SPX", "QQQ", "SPY", "NDX", "IWM") else rows_tk).append((score, s, tr))
        tabs.append((s, tab_html(s, info, prev, week, run, wl)))
    rows_tk.sort(key=lambda r: (-r[0], syms.index(r[1])))
    cal, arm = _cal(out_dir, session, branch), _arm(out_dir, session)
    head = ("<tr><th>Ticker</th><th class='n'>Price</th><th>Regime</th><th class='n'>Floor</th><th class='n'>King</th>"
            "<th class='n'>Ceiling</th><th>What changed</th><th>Watch alerts</th><th>Last full run</th></tr>")
    ov = [bottom_line(backdrop, branch, cal, arm, scenarios), tiles(backdrop, branch),
          "<h3>Market branch</h3>", branch_html(branch, cal, arm)]
    if scenarios:
        from . import scenario as scen
        ov += ["<h3>Scenarios</h3>", scen.html(scenarios, esc, fd)]
    ov += [
          "<h3>Key levels</h3>", key_levels(backdrop, branch)]
    if rows_idx or rows_tk:
        ov.append("<h3>Mapped today</h3><p class='note'>Sorted by what needs attention: watch alerts, level changes, a floor "
                  "or ceiling within 0.5 ATR. Click a ticker for its tab.</p><div class='tw'><table>" + head
                  + "".join(r[2] for r in rows_idx + rows_tk) + "</table></div>")
    if rows_old:
        ov.append("<h3>Not mapped since</h3><p class='note'>Floor, King and ceiling from the options still open, measured from "
                  "today's close (grey: ATRs from it; next to the close: its change since the map). GEX expired: the share of the "
                  "map's positioning in options that have expired since. Take a fresh map before relying on any of these.</p>"
                  "<div class='tw'><table><tr><th>Ticker</th><th>Map of</th><th class='n'>Close now</th><th class='n'>Floor</th>"
                  "<th class='n'>King</th><th class='n'>Ceiling</th><th class='n'>GEX expired</th><th>Note</th></tr>"
                  + "".join(rows_old) + "</table></div>")
    if skipped:
        ov.append("<p class='warn'>Not read today: " + esc("; ".join(skipped)) + "</p>")
    if tmpl:
        ov.append("<h3>Pit-reversal forward test</h3><ul>" + "".join(f"<li>{esc(t)}</li>" for t in tmpl) + "</ul>")
    ov.append(fold("Full <code>watch</code> output", "<pre>" + esc(watch_text or "") + "</pre>"))
    buttons = "".join(f"<button id='b-{esc(n)}' onclick=\"show('{esc(n)}')\">{esc(n)}</button>"
                      for n in ["Overview"] + [t[0] for t in tabs])
    panes = f"<div class='pane' id='p-Overview'><h2 class='ph'>Overview</h2>{''.join(ov)}</div>" + "".join(
        f"<div class='pane' id='p-{esc(n)}'><h2>{esc(n)}</h2>{h}</div>" for n, h in tabs)
    now = datetime.now().astimezone()
    off = now.utcoffset()
    tz = f"UTC{'+' if off >= timedelta(0) else '−'}{abs(off.total_seconds()) / 3600:g}" if off is not None else ""
    times = sorted({str((i["cur"].get("as_of") or i["cur"].get("gex_asof") or ""))[11:16] for i in infos.values() if not i.get("stale")} - {""})
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Positioning brief {esc(session)}</title>
<style>{CSS}</style></head><body>
<header><div><h1>Positioning brief · {fd(session, True)}</h1>
<div class="meta">US session {fd(session)} · maps at the {esc(times[0] if times else '16:00')} ET close · generated {fd(now.date())} {now:%H:%M} {esc(tz)}</div></div>
<div class="meta" style="text-align:right">Data quality: {quality(infos, skipped)}<br>Research only · not financial advice</div></header>
<nav class="tabs">{buttons}</nav>
{panes}
<footer>{METHOD}</footer>
<script>function show(n){{document.querySelectorAll('.pane').forEach(e=>e.classList.toggle('on',e.id==='p-'+n));
document.querySelectorAll('.tabs button').forEach(e=>e.classList.toggle('on',e.id==='b-'+n));
if(history.replaceState)history.replaceState(null,'','#'+n);window.scrollTo(0,0);}}
window.addEventListener('beforeprint',()=>document.querySelectorAll('details').forEach(d=>d.open=true));
const h0=decodeURIComponent(location.hash.slice(1));show(document.getElementById('p-'+h0)?h0:'Overview');</script></body></html>"""


def _cal(out_dir, session, b):
    from . import branch as br
    try:
        return br.calendar(out_dir, session, b)
    except Exception:
        return []


def _arm(out_dir, session):
    from . import branch as br
    try:
        return br.armed(out_dir, session)
    except Exception:
        return {}


def write(out_dir, session, infos, watch_text="", backdrop=None, skipped=(), branch=None, scenarios=None):
    d = Path(out_dir) / "daily"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{session}.html"
    p.write_text(build(out_dir, session, infos, watch_text, backdrop, skipped, branch, scenarios), encoding="utf-8")
    return str(p)
