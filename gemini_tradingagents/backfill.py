"""Add shadow trades for NO-GO runs made before shadow scoring existed, from the files each run left in reports/.
No model calls: it reads the report, the -agents.md file (full stage outputs) and the -datapack.json (last close, ATR14)."""
import csv
import json
import re
from pathlib import Path

from . import laws
from .desk import shadow_candidates

REPORT = re.compile(r"^([A-Z0-9.\-=^]+)-(\d{8}-\d{4})\.md$")
NUM = r"(-?[\d,]+(?:\.\d+)?)"


def _num(s):
    try:
        return float(s.replace(",", ""))
    except (AttributeError, ValueError):
        return None


def _section(text, title, level="##"):
    """Body of the first heading at this level whose title matches the regex `title`, up to the next heading at that level."""
    m = re.search(rf"^{level} (?:{title}).*$", text, re.M)
    if not m:
        return ""
    nxt = re.search(rf"^{level} ", text[m.end():], re.M)
    return text[m.end(): m.end() + nxt.start()] if nxt else text[m.end():]


def _companion(out, sym, stamp, suffix):
    """The run's own -agents.md / -datapack.json: same symbol, stamp at or just before the report's (the run writes them first)."""
    cands = sorted(p for p in out.glob(f"{sym}-*{suffix}") if p.name[len(sym) + 1:len(sym) + 14] <= stamp)
    return cands[-1] if cands and cands[-1].name[len(sym) + 1:len(sym) + 9] == stamp[:8] else None


def parse(report_path):
    """A run dict good enough for shadow_candidates and laws.shadow_journal, or None if the run cannot be used."""
    p = Path(report_path)
    mm = REPORT.match(p.name)
    if not mm:
        return None
    sym, stamp = mm.groups()
    txt = p.read_text(encoding="utf-8", errors="replace")
    fv = re.search(r"^## Final verdict: \*\*(.+?)\*\*", txt, re.M)
    gen = re.search(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC)\.", txt, re.M)
    if not fv or not gen:
        return None
    jl = re.search(r"^Judge \(.*?\): \*\*(.+?)\*\*, (\S+) · entry (\S+) · stop (\S+)", txt, re.M)
    verdict = {"verdict": jl.group(1), "decision": jl.group(2), "entry": _num(jl.group(3)), "stop": _num(jl.group(4))} if jl else {}
    reason = ""
    if jl:
        rm = re.search(r"^- (.+)$", txt[jl.end():], re.M)
        reason = rm.group(1) if rm else ""
    agents = _companion(p.parent, sym, stamp, "-agents.md")
    full = agents.read_text(encoding="utf-8", errors="replace") if agents else txt
    lvl = "##" if agents else "###"
    vibe = _section(full, "Vibe-Trading", lvl)
    backtests = []
    for bm in re.finditer(r"^Strategy (\d+): (.+?)\s+\[", vibe, re.M):
        nxt = re.search(r"^Strategy \d+: ", vibe[bm.end():], re.M)
        block = vibe[bm.end(): bm.end() + nxt.start()] if nxt else vibe[bm.end():]
        sm = re.search(r"signal on the last bar \([^)]*\): (LONG|SHORT|flat)", block)
        backtests.append({"index": int(bm.group(1)), "name": bm.group(2).strip(), "signal_now": sm.group(1).lower() if sm else None})
    committee = _section(full, r"[^\n·]*[Cc]ommittee", lvl) or None
    m = {}
    dp = _companion(p.parent, sym, stamp, "-datapack.json")
    if dp:
        mt = (json.loads(dp.read_text(encoding="utf-8")).get("python_metrics") or {}).get("text", "")
        lc, at = re.search(r"Last close: " + NUM, mt), re.search(r"ATR14 " + NUM, mt)
        m = {"last_close": _num(lc.group(1)) if lc else None, "atr14": _num(at.group(1)) if at else None}
    gx = _section(txt, "Your GEX/VEX input")
    if not gx.strip() or gx.strip().startswith("- none"):
        gstage, gmap = None, None
    else:
        gstage, gmap = {}, {"use": "was NOT passed" not in gx}
    r = {"symbol": sym, "generated": gen.group(1), "final": fv.group(1), "options_stage": gstage, "options_map": gmap,
         "judge": {"reasons": [reason]}, "report": p.name}
    r["shadows"] = shadow_candidates(r["final"], None, verdict, backtests, committee, m) if m.get("last_close") else []
    r["missing"] = [] if dp else ["datapack.json (no last close / ATR)"]
    return r


def backfill(out_dir="reports", files=None):
    out = Path(out_dir)
    shadow = out / "shadow.csv"
    done = set()
    if shadow.exists():
        with shadow.open(encoding="utf-8") as fh:
            done = {(row.get("time_utc"), row.get("symbol")) for row in csv.DictReader(fh)}
    paths = [Path(f) for f in files] if files else sorted(out.glob("*.md"))
    lines, added = [], 0
    for p in paths:
        r = parse(p)
        if r is None:
            continue
        if r["final"] != "NO-GO":
            lines.append(f"  {p.name}: {r['final']}, not a NO-GO (skipped)")
        elif (r["generated"], r["symbol"]) in done:
            lines.append(f"  {p.name}: already in shadow.csv (skipped)")
        elif not r["shadows"]:
            lines.append(f"  {p.name}: nothing to record" + (f" (missing {', '.join(r['missing'])})" if r["missing"] else
                         " (no live strategy, committee trade or blocked judge trade)"))
        else:
            laws.shadow_journal(shadow, r)
            done.add((r["generated"], r["symbol"]))
            added += len(r["shadows"])
            lines.append(f"  {p.name}: " + "; ".join(f"{x['source']} {x['side']} from {x['entry']:,.2f}, stop {x['stop']:,.2f}"
                                                     for x in r["shadows"]))
    return f"Shadow backfill: {added} trade(s) added to {shadow}\n" + "\n".join(lines)
