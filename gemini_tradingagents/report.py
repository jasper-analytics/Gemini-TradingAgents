"""The daily report: one self-contained HTML page (reports/daily/<session>.html) with an Overview tab and a tab per
index and ticker. Everything is computed locally from what `daily` just read and what the desk already saved:

  Overview   market backdrop and one row per ticker (regime, King, floor, ceiling, biggest level change, `watch`
             status, last full run), sorted so the tickers that need attention come first.
  Each tab   the path chart (real prices, EMA 20/50/200, significant levels labelled with their main expiry, cone,
             Base/Up/Down paths); level changes vs the previous map and vs about a week earlier, on expiries still
             open today; what to watch: the latest full run's verdict, judge's reasons, the analyst's key risks and
             what would prove the thesis wrong, "revisit if" conditions (from reports/<TICKER>-<stamp>.md, if not older
             than GD_REPORT_RUN_DAYS (7)), map warnings, expiry-week notes and today's `watch` lines.

Observe mode, like the rest of the map work. No model calls.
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


def tab_html(sym, info, prev, week, run, wlines):
    cur, f = info["cur"], info["cur"].get("features")
    out = []
    if info.get("stale"):
        out.append(f"<p class='warn'>No new map today: this tab shows the map of {esc(cur['session'])}.</p>")
    if not f:
        return "<p>No map features (the read had no usable cells).</p>"
    for w in info.get("warnings") or []:
        out.append(f"<p class='warn'>! {esc(w)}</p>")
    try:
        out.append(paths.body(sym, info["bars"], f, cur["cells"], cur.get("vol_state"), levels_table=False))
    except Exception as e:
        out.append(f"<p class='warn'>Path chart not drawn: {esc(str(e)[:160])}</p>")
    rows = level_changes(cur, prev, week)
    hdr_prev = f"vs {prev['session']}" if prev else "vs previous (none yet)"
    hdr_week = f"vs {week['session']}" if week else "vs a week earlier (none yet)"
    trs = []
    for r in rows:
        role = " ".join(x for x, on in (("King", r["king"]), ("floor", r["floor"]), ("ceiling", r["ceiling"])) if on)
        cls = lambda t: "up" if t.startswith(("GROWING", "NEW")) else "down" if t.startswith(("SHRINKING", "FADED", "FLIPPED")) else ""
        trs.append(f"<tr><td><b>{r['strike']:g}</b> {esc(role)}</td><td>{'+' if r['now'] > 0 else '-' if r['now'] < 0 else ''}</td>"
                   f"<td>{_num(r['now'])}</td><td>{esc(r['expiry'])}</td><td>{r['atr']:+.1f}</td>"
                   f"<td>{_num(r['prev']) if r['prev'] is not None else '–'}</td><td class='{cls(r['tag_prev'])}'>{esc(r['tag_prev'])}</td>"
                   f"<td>{_num(r['week']) if r['week'] is not None else '–'}</td><td class='{cls(r['tag_week'])}'>{esc(r['tag_week'])}</td></tr>")
    out.append("<h3>Level changes (net GEX on expiries still open today; expired options are left out)</h3>")
    out.append("<table><tr><th>Strike</th><th>Sign</th><th>Now</th><th>Main expiry</th><th>ATR</th>"
               f"<th>{esc(hdr_prev)}</th><th>Change</th><th>{esc(hdr_week)}</th><th>Change</th></tr>{''.join(trs)}</table>")
    for x in info.get("changes") or []:
        if x.strip().startswith(("rolled off", "floor moved", "ceiling moved", "King moved")):
            out.append(f"<div class='note'>{esc(x.strip())}</div>")
    out.append("<h3>What to watch</h3><ul>")
    for x in info.get("expiry_week") or []:
        out.append(f"<li>Expiry week: {esc(x)}</li>")
    st = playbook.structure(f, {"vix": {"state": cur.get("vol_state")}} if cur.get("vol_state") else None)
    out.append(f"<li>Read: phase {esc(str(st.get('phase')))} · nearest significant levels (expiries up to 30 days): "
               f"{esc(str(st.get('configuration')))} · alignment "
               f"{esc(str(st.get('alignment_near')))} · VEX (8-30d) {esc(str(st.get('vex_middle')))}</li>")
    if run:
        out.append(f"<li><b>Last full run {esc(run['date'])}: {esc(run['verdict'])}</b> ({esc(run['file'])})</li>")
        out += [f"<li>Judge: {esc(r if len(r) <= 240 else r[:237].rsplit(' ', 1)[0] + '…')}</li>" for r in run["reasons"][:2]]
        if run["risks"]:
            out.append(f"<li>Key risks (analyst): {esc(run['risks'])}</li>")
        if run["wrong_if"]:
            out.append(f"<li>Proven wrong if: {esc(run['wrong_if'])}</li>")
        out += [f"<li>Revisit if: {esc(r)}</li>" for r in run["revisit"][:3]]
        if run.get("agents"):
            out.append(f"<li class='note'>Full agents' text: {esc(run['agents'])}</li>")
    else:
        out.append("<li class='note'>No full run in the last 7 days.</li>")
    for x in wlines or []:
        out.append(f"<li>watch: {esc(x.strip())}</li>")
    out.append("</ul>")
    return "\n".join(out)


def overview_row(sym, info, rows, run, wlines):
    f = info["cur"].get("features") or {}
    if not f:
        return 0, f"<tr><td>{esc(sym)}</td><td colspan='8'>no usable map</td></tr>"
    x = info.get("summary") or {}
    moves = [r for r in rows if r["tag_prev"]]
    big = max(moves, key=lambda r: abs(r["now"] - (r["prev"] or 0)), default=None)
    alerts = _alerts(wlines)
    near = [k for k in (f.get("floor"), f.get("ceiling")) if k is not None and abs(k - f["spot"]) <= 0.5 * f["atr"]]
    score = 3 * len(alerts) + min(3, len(moves)) + 2 * len(near) + (1 if info.get("warnings") else 0)
    fl = _atr(f, f.get("floor")) + (" fades" if x.get("floor_fades") else "")
    bigtxt = f"{big['strike']:g} {big['tag_prev']}" if big else ""
    return score, (f"<tr><td><a href='#' onclick=\"show('{esc(sym)}');return false\"><b>{esc(sym)}</b></a>"
                   f"{' (old map)' if info.get('stale') else ''}</td><td>{f['spot']:g}</td><td>{esc(x.get('regime', ''))}</td>"
                   f"<td>{f['king']['strike']:g} ({esc(f['king']['sign'])}GEX, {(f['king']['strike'] - f['spot']) / f['atr']:+.1f} ATR)</td>"
                   f"<td>{esc(fl)}</td><td>{esc(_atr(f, f.get('ceiling')))}</td>"
                   f"<td>{esc(bigtxt)}</td>"
                   f"<td>{esc('; '.join(alerts)[:160]) or '–'}</td>"
                   f"<td>{esc(run['date'] + ' ' + run['verdict']) if run else '–'}</td></tr>")


def backdrop_html(b):
    if not b or not b.get("indexes"):
        return "<p class='note'>No index map in the last 7 days.</p>"
    rows = []
    for x in b["indexes"]:
        fl = "none" if x["floor"] is None else f"{x['floor']:g} ({x['floor_atr']:+.1f} ATR)" + (" fades this week" if x["floor_fades"] else "")
        ce = "none" if x["ceiling"] is None else f"{x['ceiling']:g} ({x['ceiling_atr']:+.1f} ATR)"
        pins = ", ".join(f"{k:g} into {e}" for k, e in x["pins"]) or "none"
        rows.append(f"<tr><td><b>{esc(x['symbol'])}</b></td><td>{esc(x['session'])}</td><td>{x['spot']:g}</td>"
                    f"<td><b>{esc(x['regime'])}</b></td><td>{x['king']:g} ({esc(x['king_sign'])}GEX, {x['king_atr']:+.1f} ATR)</td>"
                    f"<td>{esc(fl)}</td><td>{esc(ce)}</td><td>{esc(pins)}</td></tr>")
    miss = f" · no map in the last 7 days: {', '.join(b['missing'])}" if b.get("missing") else ""
    from .market import vix_text
    vt = vix_text(b.get("vix"))
    vhtml = ("<p><b>VIX positioning</b><br>" + esc(vt.lstrip("- ").replace("\n  ", " · ")).replace(" · calm-down", "<br>calm-down")
             + "</p>") if vt else ""
    return ("<table><tr><th>Index</th><th>Map of</th><th>Spot</th><th>Regime</th><th>King</th><th>Floor</th><th>Ceiling</th>"
            f"<th>Pins</th></tr>{''.join(rows)}</table><p class='note'>Market label: <b>{esc(b['label'])}</b>{esc(miss)}. "
            "A long trade gets the market_short_gamma warning when an index is short gamma with no floor within 1.5 ATR.</p>"
            + vhtml)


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
    card = (f"<div class='card'><div class='kicker'>Market branch</div>"
            f"<div class='big {esc(b['branch'])}'>{esc(b['label'].capitalize())}</div>"
            f"<div>VIX close {b['close']:.2f} on {esc(b['date'])} · day {b['days']} (since {esc(b['since'])}) · "
            f"calm-down line {b['lo']:g} · stress line {b['hi']:g}"
            + (f" · brake {b['brake']:g}" if b["brake"] is not None else "") + (f" · settle {b['settle']:g}" if b["settle"] is not None else "")
            + f"</div><div class='note'>Confirmed by {esc(br.rules_text(b))}. Lines from the VIX map of {esc(b['map'])}; "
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


def build(out_dir, session, infos, watch_text="", backdrop=None, skipped=(), branch=None):
    from . import market
    blocks, tmpl = watch_blocks(watch_text)
    from .options_map import VOL_INDEXES
    syms = order([s for s in infos if s.upper() not in VOL_INDEXES])        # the VIX is shown in the backdrop, not as a tab
    tabs, rows_idx, rows_tk = [], [], []
    for s in syms:
        info = infos[s]
        cur = info["cur"]
        prev = maps.previous(out_dir, s, cur["session"])
        week = week_ago(out_dir, s, cur["session"])
        run = last_full_run(out_dir, s, session)
        wl = blocks.get(s, [])
        rows = level_changes(cur, prev, week)
        score, tr = overview_row(s, info, rows, run, wl)
        (rows_idx if s in ("SPX", "QQQ", "SPY", "NDX", "IWM") else rows_tk).append((score, s, tr))
        tabs.append((s, tab_html(s, info, prev, week, run, wl)))
    rows_tk.sort(key=lambda r: (-r[0], syms.index(r[1])))
    head = "<tr><th>Ticker</th><th>Price</th><th>Regime</th><th>King</th><th>Floor</th><th>Ceiling</th>" \
           "<th>Biggest level change</th><th>Watch alerts</th><th>Last full run</th></tr>"
    ov = [f"<p class='note'>Session {esc(session)}. Tickers sorted by what needs attention: watch alerts, level changes, "
          "floor or ceiling within 0.5 ATR. Click a ticker for its tab.</p>",
          "<h3>Market branch</h3>", branch_html(branch, _cal(out_dir, session, branch), _arm(out_dir, session)),
          "<h3>Market backdrop</h3>", backdrop_html(backdrop),
          "<h3>Indexes</h3><table>" + head + "".join(r[2] for r in rows_idx) + "</table>",
          "<h3>Tickers</h3><table>" + head + "".join(r[2] for r in rows_tk) + "</table>"]
    if skipped:
        ov.append("<p class='warn'>Not read today: " + esc("; ".join(skipped)) + "</p>")
    if tmpl:
        ov.append("<h3>Pit-reversal forward test</h3><ul>" + "".join(f"<li>{esc(t)}</li>" for t in tmpl) + "</ul>")
    ov.append("<details><summary>Full <code>watch</code> output</summary><pre>" + esc(watch_text or "") + "</pre></details>")
    buttons = "".join(f"<button id='b-{esc(n)}' onclick=\"show('{esc(n)}')\">{esc(n)}</button>"
                      for n in ["Overview"] + [t[0] for t in tabs])
    panes = f"<div class='pane' id='p-Overview'>{''.join(ov)}</div>" + "".join(
        f"<div class='pane' id='p-{esc(n)}'><h2>{esc(n)}</h2>{h}</div>" for n, h in tabs)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Desk report {esc(session)}</title>
<style>{paths.STYLE}
.tabs{{position:sticky;top:0;background:#fff;padding:6px 0;border-bottom:1px solid #ddd;z-index:2}}
.tabs button{{border:1px solid #ccc;background:#f7f7f7;padding:5px 10px;margin:2px;cursor:pointer;border-radius:4px}}
.tabs button.on{{background:#222;color:#fff;border-color:#222}}.pane{{display:none}}.pane.on{{display:block}}
.warn{{color:#a15c00}}.up{{color:#1e8449;font-weight:bold}}.down{{color:#c0392b;font-weight:bold}}
pre{{white-space:pre-wrap}}.tabs button{{font:inherit}}
.card{{border:1px solid #ddd;border-radius:8px;padding:10px 14px;margin:8px 0}}.kicker{{color:#666;font-size:12px}}
.big{{font-size:22px;font-weight:600}}.big.calm{{color:#1e8449}}.big.stress{{color:#c0392b}}.big.chop{{color:#555}}
th.cur,td.cur{{background:#fff8e1}}.cal{{display:flex;flex-wrap:wrap;gap:8px}}
.cal div{{border:1px solid #ddd;border-radius:6px;padding:6px 10px;min-width:120px}}.cal span{{display:block;color:#666;font-size:12px}}</style></head><body>
<h1 style="margin:0 0 6px">Desk report · {esc(session)}</h1>
<div class="tabs">{buttons}</div>
{panes}
{paths.NOTE}
<script>function show(n){{document.querySelectorAll('.pane').forEach(e=>e.classList.toggle('on',e.id==='p-'+n));
document.querySelectorAll('.tabs button').forEach(e=>e.classList.toggle('on',e.id==='b-'+n));window.scrollTo(0,0);}}
show(decodeURIComponent(location.hash.slice(1)) || 'Overview');</script></body></html>"""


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


def write(out_dir, session, infos, watch_text="", backdrop=None, skipped=(), branch=None):
    d = Path(out_dir) / "daily"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{session}.html"
    p.write_text(build(out_dir, session, infos, watch_text, backdrop, skipped, branch), encoding="utf-8")
    return str(p)
