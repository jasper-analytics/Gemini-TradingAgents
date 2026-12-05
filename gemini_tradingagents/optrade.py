"""Options translator (observe mode: proposes and logs, never orders). GD_ACCOUNT=cash (default) sizes on the cash
account (risk = GD_MAX_RISK_PCT of capital, premium held <= GD_OPT_MAX_PREMIUM_PCT of it, any ticker); GD_ACCOUNT=prop
applies the prop firm's rules below.

Growth accounts may only BUY options: one long call or put per idea, no spreads. A Pro-style debit spread is
computed beside it for comparison only, so `options-mark` can show later whether selling permissions would pay.

Firm rules built in (prop FAQ, 2026-12-02):
- only whitelisted tickers (whitelist.txt); SPX ideas trade XSP (1/10 size, cash-settled, European);
- equity is marked at the side you would close on: a long option at the BID, so the fill costs the spread at once;
- Live stage: what is held overnight is capped at 70% of the remaining drawdown room (we apply it from day one).

Choices agreed for the 50K Growth account:
- risk per idea = remaining room / 12, between $150 and $500;
- movement setups only: short gamma near spot, a pit reversal, or an open air pocket in the trade's direction;
  a pin or long gamma near spot means skip (bought premium decays while price stalls);
- expiry >= 30 days and >= 2x the hold, after the GEX expiry that carries the King, never across earnings;
- delta 0.5-0.7, bid/ask spread <= 5% of mid, open interest >= 500 on the contract.
"""
import csv
import json
import math
import os
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
VEHICLE = {"SPX": ("XSP", 0.1), "SPXW": ("XSP", 0.1)}       # signal symbol -> (contract symbol, price scale)
YAHOO = {"XSP": ["^XSP", "XSP"], "SPX": ["^SPX"], "MRUT": ["^MRUT", "MRUT"], "DJX": ["^DJX", "DJX"],
         "RUT": ["^RUT"], "VIX": ["^VIX"], "OEX": ["^OEX"], "XEO": ["^XEO"], "BRKB": ["BRK-B"]}
LOG_COLUMNS = ["logged", "session", "symbol", "vehicle", "source", "side", "verdict", "expiry", "type", "strike", "contracts",
               "ask", "bid", "mid", "delta", "iv", "theta_day", "loss_per_contract", "budget", "room", "premium_total",
               "u_entry", "u_stop", "u_target", "hold_days", "pro_short", "pro_debit", "pro_width", "pro_contracts", "reasons",
               "status", "marked", "bid_now", "mid_now", "pnl_bid", "pro_value_now", "pro_pnl"]


def _env(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


def whitelist(path=None):
    p = Path(path) if path else HERE / "whitelist.txt"
    return {ln.strip().upper() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")}


def vehicle(sym, wl=None):
    """(contract symbol, scale) for a signal symbol, or (None, reason)."""
    s = sym.upper()
    v, scale = VEHICLE.get(s, (s, 1.0))
    wl = wl if wl is not None else whitelist()
    if v not in wl:
        return None, f"{v} is not on the firm's ticker whitelist"
    return v, scale


def risk_budget(room):
    """Dollars one idea may lose at its stop: remaining drawdown room / 12, clamped to $150-$500."""
    lo, hi, div = _env("GD_OPT_RISK_MIN", 150), _env("GD_OPT_RISK_MAX", 500), _env("GD_OPT_RISK_DIV", 12)
    return round(min(hi, max(lo, room / div)), 2)


# ---------- Black-Scholes (Yahoo's chain has IV but no greeks) ----------
def _N(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _n(x):
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def greeks(S, K, days, iv, call=True, r=None):
    """{price, delta, theta_day} per share; theta is the value lost per calendar day (positive number)."""
    r = _env("GD_OPT_RATE", 0.04) if r is None else r
    T = max(days, 0.5) / 365
    if not (S and K and iv and iv > 0):
        return None
    d1 = (math.log(S / K) + (r + iv * iv / 2) * T) / (iv * math.sqrt(T))
    d2 = d1 - iv * math.sqrt(T)
    if call:
        price = S * _N(d1) - K * math.exp(-r * T) * _N(d2)
        delta = _N(d1)
        theta = -S * _n(d1) * iv / (2 * math.sqrt(T)) - r * K * math.exp(-r * T) * _N(d2)
    else:
        price = K * math.exp(-r * T) * _N(-d2) - S * _N(-d1)
        delta = _N(d1) - 1
        theta = -S * _n(d1) * iv / (2 * math.sqrt(T)) + r * K * math.exp(-r * T) * _N(-d2)
    return {"price": price, "delta": delta, "theta_day": abs(theta) / 365}


# ---------- chain from Yahoo via yfinance (Vibe-Trading's venv has it; it handles Yahoo's cookie/crumb) ----------
CHAIN_SCRIPT = r"""
import datetime as dt, json, sys
import yfinance as yf
cands, lo, hi = sys.argv[1].split(","), int(sys.argv[2]), int(sys.argv[3])
today, out = dt.date.today(), {"error": None}
for ys in cands:
    try:
        t = yf.Ticker(ys)
        exps = list(t.options or [])
        if not exps:
            out["error"] = f"{ys}: no expiries"
            continue
        spot = None
        try:
            spot = float(t.fast_info["last_price"])
        except Exception:
            h = t.history(period="5d")
            spot = float(h["Close"].iloc[-1]) if len(h) else None
        ok = [e for e in exps if lo <= (dt.date.fromisoformat(e) - today).days <= hi]
        monthly = [e for e in ok if dt.date.fromisoformat(e).weekday() == 4 and 15 <= dt.date.fromisoformat(e).day <= 21]
        keep = sorted(set(ok[:3] + monthly[:3]))
        chains = {}
        for e in keep:
            oc = t.option_chain(e)
            rows = lambda df: [{"strike": float(x.strike), "bid": float(x.bid or 0), "ask": float(x.ask or 0),
                                "last": float(x.lastPrice or 0), "iv": float(x.impliedVolatility or 0),
                                "oi": int(x.openInterest or 0) if x.openInterest == x.openInterest else 0,
                                "contract": x.contractSymbol}
                               for x in df.itertuples() if spot is None or abs(float(x.strike) / spot - 1) <= 0.25]
            chains[e] = {"calls": rows(oc.calls), "puts": rows(oc.puts)}
        out = {"error": None, "yahoo": ys, "spot": spot, "expiries": exps, "chains": chains}
        break
    except Exception as ex:
        out["error"] = f"{ys}: {str(ex)[:160]}"
print(json.dumps(out))
"""


def chain(sym, min_dte, max_dte):
    """{"spot", "expiries", "chains": {expiry: {"calls": [...], "puts": [...]}}} or {"error": ...}. Never raises."""
    from .watch import _vibe_python
    py = _vibe_python()
    if not py:
        return {"error": "Vibe-Trading's Python not found (it provides yfinance)"}
    cands = ",".join(YAHOO.get(sym.upper(), [sym.upper()]))
    try:
        p = subprocess.run([py, "-I", "-c", CHAIN_SCRIPT, cands, str(int(min_dte)), str(int(max_dte))],
                           capture_output=True, text=True, timeout=180)
        return json.loads(p.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"error": f"chain lookup failed: {str(e)[:160]}"}


# ---------- the translation ----------
def _lasting(pin, today):
    """A pin only stalls a weeks-long option if it outlives the next few days (GD_OPT_PIN_MIN_DAYS, 3 calendar days)."""
    try:
        exp = date.fromisoformat(str(pin.get("expiry"))[:10])
    except ValueError:
        return True
    return (exp - (today or date.today())).days >= _env("GD_OPT_PIN_MIN_DAYS", 3)


def gate(f, side, atr, playbook_tag="", today=None):
    """(ok, reason): does the map favour a bought option (movement) over a sold one (stall)?"""
    if not f:
        return True, "no usable map: regime unchecked (treat as lower confidence)"
    from .gexmap import regime
    rg = regime(f)
    spot = f.get("spot")
    if str(playbook_tag).startswith("A"):
        return True, "pit reversal (playbook A): a fast bounce out of -GEX suits a bought option"
    near = [p for p in f.get("pin_zones") or [] if atr and abs(p.get("distance_atr") or 9) <= 1.0]
    pins = [p for p in near if _lasting(p, today)]
    if pins:
        return False, (f"pin at {pins[0]['strike']:g} within 1 ATR (into {pins[0].get('expiry')}): price stalls, "
                       "bought premium decays; a seller's setup (Pro only)")
    note = "".join(f"; pin {p['strike']:g} ignored: it ends with the {p.get('expiry')} expiry" for p in near)
    ok, why = _gate_rest(f, side, atr, rg, spot)
    return ok, why + note


def _gate_rest(f, side, atr, rg, spot):
    want = "above" if side == "long" else "below"
    pocket = next((p for p in f.get("air_pockets") or [] if p["side"] in (want, "around") and spot is not None and atr
                   and min(abs(p["from"] - spot), abs(p["to"] - spot)) <= 1.0 * atr), None)
    if rg == "short gamma":
        return True, "short gamma near spot: dealers chase moves, which a bought option needs"
    if pocket:
        return True, f"air pocket {pocket['from']:g}-{pocket['to']:g} {want} spot: room to move fast"
    if rg == "long gamma":
        return False, "long gamma near spot and no air pocket in the trade's direction: moves get damped, premium decays"
    return True, "flat gamma near spot: no map edge either way"


def _cal_days(trading_days):
    return int(math.ceil(trading_days * 7 / 5))


def is_monthly(e):
    """Standard monthly expiry: the third Friday."""
    d = date.fromisoformat(str(e)[:10])
    return d.weekday() == 4 and 15 <= d.day <= 21


def pick_expiry(expiries, today, hold_days, earnings=None, king_expiry=None):
    """First listed expiry >= max(30 days, 2x the hold in calendar days, the King's expiry) that does not span earnings."""
    need = today + timedelta(days=max(int(_env("GD_OPT_MIN_DTE", 30)), 2 * _cal_days(hold_days)))
    if king_expiry:
        try:
            need = max(need, date.fromisoformat(str(king_expiry)[:10]))
        except ValueError:
            pass
    earn = None
    if earnings:
        try:
            earn = date.fromisoformat(str(earnings)[:10])
        except ValueError:
            earn = None
    skipped, usable = [], []
    for e in sorted(expiries):
        d = date.fromisoformat(e)
        if d < need:
            continue
        if earn and today < earn <= d:
            skipped.append(e)
            continue
        usable.append(e)
    if usable:
        first = date.fromisoformat(usable[0])
        slack = _env("GD_OPT_MONTHLY_SLACK", 21)
        monthly = [e for e in usable if is_monthly(e) and (date.fromisoformat(e) - first).days <= slack]
        return (monthly[0] if monthly else usable[0]), None
    if skipped:
        return None, f"every expiry from {need} spans earnings on {earn}: wait until after the report"
    return None, f"no listed expiry on or after {need}"


def pick_contract(rows, spot, dte, call):
    """Contracts with delta 0.5-0.7 ranked by closeness to 0.6; returns (best liquid, best any, notes)."""
    lo, hi = _env("GD_OPT_DELTA_MIN", 0.5), _env("GD_OPT_DELTA_MAX", 0.7)
    max_spread, min_oi = _env("GD_OPT_MAX_SPREAD", 0.05), _env("GD_OPT_MIN_OI", 500)
    cands = []
    for r in rows:
        g = greeks(spot, r["strike"], dte, r.get("iv"), call)
        if not g:
            continue
        d = abs(g["delta"])
        if not lo <= d <= hi:
            continue
        bid, ask = r.get("bid") or 0, r.get("ask") or 0
        mid = (bid + ask) / 2 if bid > 0 and ask > bid else None
        c = {**r, "delta": round(d, 3), "theta_day": round(g["theta_day"], 4), "mid": round(mid, 4) if mid else None,
             "spread_pct": round((ask - bid) / mid, 4) if mid else None}
        oi = r.get("oi") or 0
        c["oi_note"] = "" if oi else "OI not reported by Yahoo; the spread decides"
        c["liquid"] = bool(mid and c["spread_pct"] <= max_spread and (oi >= min_oi or oi == 0))
        cands.append(c)
    cands.sort(key=lambda c: abs(c["delta"] - 0.6))
    liquid = [c for c in cands if c["liquid"]]
    return (liquid[0] if liquid else None), (cands[0] if cands else None), liquid


def limits(room=None, capital=None, mode=None):
    """The account's option limits. prop: budget = room / 12 ($150-$500), overnight premium <= 70% of room, whitelist.
    cash: budget = capital x GD_MAX_RISK_PCT, premium held <= GD_OPT_MAX_PREMIUM_PCT (25%) of capital, any ticker."""
    from .rules import account, mandate
    acct = account()
    mode = mode or acct["mode"]
    if mode == "prop":
        room = float(room if room is not None else _env("GD_PROP_ROOM", 3000))
        return {"mode": "prop", "room": room, "budget": risk_budget(room), "cap": 0.7 * room,
                "budget_desc": f"room ${room:,.0f} -> risk budget ${risk_budget(room):,.0f}",
                "budget_rule": f"room ${room:,.0f} / 12", "cap_desc": f"70% of room ${0.7 * room:,.0f}"}
    cap_ = float(capital if capital is not None else acct["capital"])
    md = mandate()
    if md.get("sizing") == "levels":       # no risk cap: the premium may use the position cap (the loss is the premium at most)
        pos = md["max_position_pct"]
        b = round(cap_ * pos / 100, 2)
        return {"mode": "cash", "room": cap_, "budget": b, "cap": b,
                "budget_desc": f"cash account ${cap_:,.0f}, levels sizing -> premium up to ${b:,.0f} ({pos:g}%)",
                "budget_rule": f"{pos:g}% of ${cap_:,.0f}", "cap_desc": f"{pos:g}% of capital ${b:,.0f}"}
    pct, prem = md["max_risk_pct"], _env("GD_OPT_MAX_PREMIUM_PCT", 25)
    b = round(cap_ * pct / 100, 2)
    return {"mode": "cash", "room": cap_, "budget": b, "cap": cap_ * prem / 100,
            "budget_desc": f"cash account ${cap_:,.0f} -> risk budget ${b:,.0f} ({pct:g}%)",
            "budget_rule": f"{pct:g}% of ${cap_:,.0f}", "cap_desc": f"{prem:g}% of capital ${cap_ * prem / 100:,.0f}"}


def translate(plan, ch, today=None, room=None, open_premium=0.0, f=None, atr=None, earnings=None, playbook_tag="", wl=None,
              capital=None, mode=None):
    """plan: {symbol, side, entry, stop, target?, hold_days?, source?} in the SIGNAL symbol's prices.
    ch: chain() result for the vehicle. Returns a dict with verdict PROPOSE or SKIP, checks, the contract and the Pro spread."""
    today = today or date.today()
    lim = limits(room, capital, mode)
    room = lim["room"]
    side = plan.get("side")
    out = {"symbol": plan.get("symbol"), "source": plan.get("source", ""), "side": side, "verdict": "SKIP", "checks": [],
           "reasons": [], "contract": None, "pro": None, "budget": lim["budget"], "room": room, "account": lim["mode"],
           "budget_desc": lim["budget_desc"],
           "hold_days": int(plan.get("hold_days") or _env("GD_HOLD_DAYS", 10))}
    chk = lambda name, ok, detail: out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    if lim["mode"] == "cash":     # no firm whitelist in a cash account; SPX ideas still trade XSP (1/10 the size)
        v, scale = VEHICLE.get(plan.get("symbol", "").upper(), (plan.get("symbol", "").upper(), 1.0))
        wl = {v}
    v, scale = vehicle(plan.get("symbol", ""), wl)
    out["vehicle"] = v
    chk("whitelist", v is not None, f"{v} is whitelisted" + (f" (SPX ideas trade {v} at 1/10 the price)" if scale != 1 else "")
        if v else scale)
    if v is None:
        out["reasons"].append(scale)
        return out
    if side not in ("long", "short"):
        out["reasons"].append("no direction")
        return out
    if ch and not ch.get("error") and ch.get("chains"):
        out["chain_note"] = f"chain: {ch.get('yahoo') or out['vehicle']} spot {ch['spot']:.2f}, expiries read: {', '.join(sorted(ch['chains']))}"
    elif ch is not None:
        out["chain_note"] = f"chain: unavailable ({(ch or {}).get('error') or 'empty'})"
    ok, why = gate(f, side, atr, playbook_tag, today)
    chk("regime", ok, why)
    if not ok:
        out["reasons"].append(why)
        return out
    if not ch or ch.get("error") or not ch.get("chains"):
        out["reasons"].append(f"no option chain: {(ch or {}).get('error') or 'empty'}")
        return out
    spot = ch.get("spot")
    try:
        e_u, s_u = float(plan["entry"]), float(plan["stop"])
    except (KeyError, TypeError, ValueError):
        out["reasons"].append("plan has no entry/stop")
        return out
    t_u = plan.get("target")
    out.update(u_entry=e_u, u_stop=s_u, u_target=t_u)
    king_exp = ((f or {}).get("king") or {}).get("expiry")
    exp, why = pick_expiry(list(ch["chains"]), today, out["hold_days"], earnings, king_exp)
    nxt = [e for e in sorted(ch["chains"]) if exp and e > exp and is_monthly(e)][:1]
    chk("expiry", exp is not None, (f"{exp} ({(date.fromisoformat(exp) - today).days} days)"
                                    + (f"; {nxt[0]} also tried if it does not fit" if nxt else "")) if exp else why)
    if not exp:
        out["reasons"].append(why)
        return out
    call = side == "long"
    typ = "C" if call else "P"
    move = abs(e_u - s_u) * scale
    days = _cal_days(out["hold_days"])
    budget = out["budget"]

    def cost(c):
        """Worse of: the loss if the underlying closes at the stop (delta x move + the bid/ask lost at the fill + decay until
        the stop, half the hold on average) and the loss if it goes nowhere for the whole hold (bid/ask + full decay)."""
        spr = c["ask"] - c["bid"]
        c["loss_at_stop"] = round((c["delta"] * move + spr + c["theta_day"] * days / 2) * 100, 2)
        c["sideways_loss"] = round((spr + c["theta_day"] * days) * 100, 2)
        c["loss_per_contract"] = max(c["loss_at_stop"], c["sideways_loss"])
        return c["loss_per_contract"]

    # the chosen expiry first; then the next monthly (slower daily decay); within each, delta nearest 0.6 first, then 0.7
    exps = [exp] + [e for e in sorted(ch["chains"]) if e > exp and is_monthly(e)][:1]
    tried, first_any, first_best = [], None, None
    for e in exps:
        rows_e = ch["chains"][e]["calls" if call else "puts"]
        d_e = (date.fromisoformat(e) - today).days
        best_e, any_e, liquid_e = pick_contract(rows_e, spot, d_e, call)
        first_any = first_any or (any_e and {**any_e, "expiry": e})
        for c in liquid_e:                      # already nearest-0.6 first, so 0.7 comes after 0.55-0.65
            cost(c)
            c["expiry"], c["dte"] = e, d_e
            tried.append(c)
        first_best = first_best or (best_e and {**best_e, "expiry": e})
    if not tried:
        any_ = first_any
        if any_:
            why = (f"{any_['expiry']} {any_['strike']:g}{typ} (delta {any_['delta']}) fails liquidity: "
                   f"spread {format(any_['spread_pct'], '.1%') if any_['spread_pct'] is not None else 'n/a'} of mid (max "
                   f"{_env('GD_OPT_MAX_SPREAD', 0.05):.0%}), open interest {any_.get('oi')} (min {_env('GD_OPT_MIN_OI', 500):.0f})")
        else:
            why = f"no {exp} {'call' if call else 'put'} with delta {_env('GD_OPT_DELTA_MIN', 0.5)}-{_env('GD_OPT_DELTA_MAX', 0.7)}"
        chk("contract", False, why)
        out["reasons"].append(why)
        return out
    cap0 = lim["cap"] - float(open_premium or 0)
    fits = [c for c in tried if c["loss_per_contract"] <= budget and c["ask"] * 100 <= cap0]
    c = fits[0] if fits else min(tried, key=lambda c: c["loss_per_contract"])
    exp, dte = c["expiry"], c["dte"]
    rows = ch["chains"][exp]["calls" if call else "puts"]
    loss = c["loss_per_contract"]
    t0 = tried[0]
    alt = "" if c is t0 else (f" (first choice {t0['expiry']} {t0['strike']:g}{typ}: risk ${t0['loss_per_contract']:,.0f}, "
                              f"premium ${t0['ask'] * 100:,.0f})")
    chk("contract", True, f"{exp} {c['strike']:g}{typ} · delta {c['delta']} · bid {c['bid']:g} / ask {c['ask']:g} "
        f"(spread {c['spread_pct']:.1%}) · OI {c.get('oi') or 'n/a'}{' (' + c['oi_note'] + ')' if c.get('oi_note') else ''} · "
        f"IV {c.get('iv', 0):.0%}{alt}")
    n = int(budget // loss) if loss > 0 else 0
    chk("risk", n >= 1, f"one contract: about ${c['loss_at_stop']:,.0f} if it closes at the stop {s_u:g} (move {move:.2f} x delta, "
        f"spread, {days // 2} days of decay), about ${c['sideways_loss']:,.0f} if it goes nowhere for {days} days; "
        f"sized on the worse, ${loss:,.0f}, vs budget ${budget:,.0f} = {lim['budget_rule']}")
    if n < 1:
        out["reasons"].append(f"one contract risks ${loss:,.0f} (the worse of stop and sideways), over the ${budget:,.0f} budget"
                              + fit_hint(c, budget, e_u, s_u, scale, out["hold_days"], side))
        out["contract"] = {**c, "type": typ, "contracts": 0}
        return out
    rw = reward(c, call, e_u, t_u, scale, days)
    min_r = _env("GD_MIN_REWARD_RISK", 1.5)
    if rw is None:
        chk("reward", True, "no target given: reward unchecked")
    else:
        c["gain_at_target"], c["reward_r"] = rw, round(rw / loss, 2)
        chk("reward", c["reward_r"] >= min_r, f"about ${rw:,.0f} if it reaches {float(t_u):g} in {days // 2} days "
            f"(bought at the ask, sold at the bid) = {c['reward_r']}x the ${loss:,.0f} risk; minimum {min_r:g}x")
        if c["reward_r"] < min_r:
            out["reasons"].append(f"reward {c['reward_r']}x is under the {min_r:g}x minimum: the target is too close for "
                                  "the option's cost")
            out["contract"] = {**c, "type": typ, "contracts": 0}
            return out
    cap = lim["cap"] - float(open_premium or 0)
    while n >= 1 and n * c["ask"] * 100 > cap:
        n -= 1
    chk("overnight", n >= 1, f"premium ${max(n, 1) * c['ask'] * 100:,.0f} + already held ${float(open_premium or 0):,.0f} "
        f"vs {lim['cap_desc']}")
    if n < 1:
        out["reasons"].append(f"one contract costs ${c['ask'] * 100:,.0f}: over the overnight cap left (${cap:,.0f})")
        out["contract"] = {**c, "type": typ, "contracts": 0}
        return out
    out["contract"] = {**c, "type": typ, "contracts": n,
                       "premium_total": round(n * c["ask"] * 100, 2), "risk_total": round(n * loss, 2)}
    out["verdict"] = "PROPOSE"
    out["pro"] = pro_spread(rows, c, call, t_u, scale, spot=spot, dte=dte, move=move, budget=out["budget"])
    return out


def reward(c, call, e_u, t_u, scale, days):
    """Dollars per contract if the underlying reaches the target in half the hold: the model's value change (same IV)
    minus the bid/ask paid on the round trip. None without a target or IV."""
    if t_u is None or not c.get("iv"):
        return None
    left = max((c.get("dte") or 30) - days / 2, 1)
    now = greeks(e_u * scale, c["strike"], c.get("dte") or 30, c["iv"], call)
    then = greeks(float(t_u) * scale, c["strike"], left, c["iv"], call)
    if not (now and then):
        return None
    return round((then["price"] - now["price"] - (c["ask"] - c["bid"])) * 100, 2)


def fit_hint(c, budget, e_u, s_u, scale, hold, side):
    """What would fit one contract in the budget: the widest stop at this hold, or the longest hold and its stop."""
    b, spr, th, d = budget / 100, c["ask"] - c["bid"], c["theta_day"], c["delta"]
    sgn = -1 if side == "long" else 1

    def stop_for(h):
        m = (b - spr - th * _cal_days(h) / 2) / d if d else -1
        return None if m <= 0 else e_u + sgn * m / scale

    def fits_sideways(h):
        return spr + th * _cal_days(h) <= b

    if fits_sideways(hold) and stop_for(hold) is not None:
        return f": it fits with a stop at {stop_for(hold):.2f} or closer (now {s_u:g})"
    h = hold
    while h > 1 and not (fits_sideways(h) and stop_for(h) is not None):
        h -= 1
    if fits_sideways(h) and stop_for(h) is not None:
        return f": it fits only with a hold of {h} trading days or less and a stop at {stop_for(h):.2f} or closer"
    return ": even a 1-day hold with a stop at the entry does not fit (spread + decay alone exceed it)"


def pro_spread(rows, long_leg, call, target_u, scale, spot=None, dte=None, move=None, budget=None):
    """Comparison only (needs selling permissions = Pro): sell the strike at or just inside the target node.
    Sized like the long option: the loss if the underlying closes at the stop, at the firm's marks (both spreads paid)."""
    if target_u is None:
        return None
    t = float(target_u) * scale
    k = long_leg["strike"]
    pool = [r for r in rows if (k < r["strike"] <= t if call else t <= r["strike"] < k)]
    if not pool:
        return None
    short = max(pool, key=lambda r: r["strike"]) if call else min(pool, key=lambda r: r["strike"])
    debit = long_leg["ask"] - (short.get("bid") or 0)
    width = abs(short["strike"] - k)
    if debit <= 0 or width <= 0:
        return None
    gs = greeks(spot, short["strike"], dte, short.get("iv"), call) if spot and dte else None
    net_delta = long_leg["delta"] - (abs(gs["delta"]) if gs else 0)
    loss = min(debit, net_delta * (move or 0) + (long_leg["ask"] - long_leg["bid"]) + ((short.get("ask") or 0) - (short.get("bid") or 0))) * 100
    budget = budget or risk_budget(_env("GD_PROP_ROOM", 3000))
    return {"short_strike": short["strike"], "debit": round(debit, 4), "width": width,
            "max_gain": round((width - debit) * 100, 2), "max_loss": round(debit * 100, 2), "loss_at_stop": round(loss, 2),
            "reward_risk": round((width - debit) / debit, 2), "contracts": int(budget // loss) if loss > 0 else 0}


def text(res):
    if not res:
        return "- not run"
    lines = [f"**{res['verdict']}** · {res.get('source') or res['symbol']} {res['side']} via {res.get('vehicle') or 'n/a'} options · "
             f"{res.get('budget_desc') or ''}"]
    for c in res["checks"]:
        lines.append(f"- {'pass' if c['ok'] else 'FAIL'} · {c['name']}: {c['detail']}")
    c = res.get("contract")
    if res["verdict"] == "PROPOSE" and c:
        lines.append(f"\nBuy {c['contracts']} x {res['vehicle']} {c['expiry']} {c['strike']:g}{c['type']} at or under {c['ask']:g} "
                     f"(premium ${c['premium_total']:,.0f}; about ${c['risk_total']:,.0f} at risk, whether it closes past "
                     f"{res['u_stop']:g} or goes nowhere for {res['hold_days']} trading days). Exit on that close or at the time "
                     f"stop, not on the option's price; the firm marks it at the bid.")
        p = res.get("pro")
        if p:
            lines.append(f"Spread comparison ({'not tradeable on Growth' if res.get('account') == 'prop' else 'needs a margin account'}): {c['strike']:g}/{p['short_strike']:g}{c['type']} debit "
                         f"{p['debit']:g}, max gain ${p['max_gain']:,.0f} vs max loss ${p['max_loss']:,.0f} "
                         f"({p['reward_risk']}R if held to expiry); about ${p['loss_at_stop']:,.0f} lost at the stop, so "
                         f"{p['contracts']} spread(s) in the same budget")
    elif res["reasons"]:
        lines.append("\nNo options trade: " + "; ".join(res["reasons"]))
    if res.get("chain_note"):
        lines.append(f"\n({res['chain_note']})")
    lines.append("\nObserve mode: " + ("dry run, not logged" if res.get("dry") else "logged to options.csv")
                 + ", never ordered. Not financial advice.")
    return "\n".join(lines)


def log(path, res, session=None):
    """Append one translation to options.csv (both PROPOSE and SKIP, so skips can be scored too)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    c, p = res.get("contract") or {}, res.get("pro") or {}
    row = {"logged": datetime.now().strftime("%Y-%m-%d %H:%M"), "session": session or "", "symbol": res["symbol"],
           "vehicle": res.get("vehicle") or "", "source": res.get("source", ""), "side": res["side"], "verdict": res["verdict"],
           "expiry": c.get("expiry", ""), "type": c.get("type", ""), "strike": c.get("strike", ""), "contracts": c.get("contracts", ""),
           "ask": c.get("ask", ""), "bid": c.get("bid", ""), "mid": c.get("mid", ""), "delta": c.get("delta", ""), "iv": c.get("iv", ""),
           "theta_day": c.get("theta_day", ""), "loss_per_contract": c.get("loss_per_contract", ""), "budget": res["budget"],
           "room": res["room"], "premium_total": c.get("premium_total", ""), "u_entry": res.get("u_entry", ""),
           "u_stop": res.get("u_stop", ""), "u_target": res.get("u_target") if res.get("u_target") is not None else "",
           "hold_days": res["hold_days"], "pro_short": p.get("short_strike", ""), "pro_debit": p.get("debit", ""),
           "pro_width": p.get("width", ""), "pro_contracts": p.get("contracts", ""), "reasons": " | ".join(res["reasons"]),
           "status": "open" if res["verdict"] == "PROPOSE" else
                     "no data" if any(x.startswith("no option chain") for x in res["reasons"]) else "skipped"}
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in LOG_COLUMNS})
    return path


def _quote(ch, expiry, typ, strike):
    rows = ((ch.get("chains") or {}).get(expiry) or {}).get("calls" if typ == "C" else "puts") or []
    return next((r for r in rows if abs(r["strike"] - float(strike)) < 1e-6), None)


def settle(row, bars, today):
    """open -> stopped / time / expired from the underlying's daily closes after the session (exit on a close past the stop)."""
    sess, stop = row.get("session") or row["logged"][:10], float(row["u_stop"])
    after = [b for b in bars if b[0] > sess]
    for i, b in enumerate(after, 1):
        if (row["side"] == "long" and b[4] < stop) or (row["side"] == "short" and b[4] > stop):
            return "stopped", b[0]
        if i >= int(float(row.get("hold_days") or 10)):
            return "time", b[0]
    if row.get("expiry") and today.isoformat() >= row["expiry"]:
        return "expired", row["expiry"]
    return "open", None


def mark(out_dir, chain_fn=None, bars_fn=None, today=None):
    """Re-price open proposals at the bid (the firm's mark) and mid; close them on the plan's exit. Returns a text summary."""
    path = Path(out_dir) / "options.csv"
    if not path.exists():
        return "No options.csv yet: nothing to mark."
    from . import data
    chain_fn, bars_fn, today = chain_fn or chain, bars_fn or data.daily_bars, today or date.today()
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    lines, cache = [], {}
    for r in rows:
        if r.get("status") != "open":
            continue
        sym = r["symbol"]
        try:
            status, when = settle(r, bars_fn(sym, 60), today)
        except Exception as e:
            lines.append(f"- {sym}: prices unavailable ({str(e)[:80]})")
            continue
        exp_d = date.fromisoformat(r["expiry"])
        key = r["vehicle"]
        if key not in cache:
            dte = (exp_d - today).days
            cache[key] = chain_fn(key, max(dte - 1, 0), dte + 1)
        q = _quote(cache[key], r["expiry"], r["type"], r["strike"])
        n = int(float(r["contracts"] or 0))
        if q and n:
            r["bid_now"], r["mid_now"] = q["bid"], round((q["bid"] + q["ask"]) / 2, 4) if q["ask"] else q["bid"]
            r["pnl_bid"] = round((q["bid"] - float(r["ask"])) * 100 * n, 2)
            if r.get("pro_short"):
                qs = _quote(cache[key], r["expiry"], r["type"], r["pro_short"])
                if qs:
                    val = q["bid"] - qs["ask"]
                    r["pro_value_now"] = round(val, 4)
                    r["pro_pnl"] = round((val - float(r["pro_debit"])) * 100 * int(float(r["pro_contracts"] or 0)), 2)
        r["marked"] = today.isoformat()
        if status != "open":
            r["status"] = f"{status} {when}"
        lines.append(f"- {sym} {r['vehicle']} {r['expiry']} {float(r['strike']):g}{r['type']} x{n}: bid {r.get('bid_now') or 'n/a'} "
                     f"-> P/L at bid ${r.get('pnl_bid') or 'n/a'}" + (f" (Pro spread ${r['pro_pnl']})" if r.get("pro_pnl") not in (None, "") else "")
                     + (f" · CLOSED: {r['status']}" if status != "open" else ""))
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LOG_COLUMNS})
    closed = [r for r in rows if r.get("status", "").split(" ")[0] in ("stopped", "time", "expired") and r.get("pnl_bid") not in ("", None)]
    tot = sum(float(r["pnl_bid"]) for r in closed)
    pro = sum(float(r["pro_pnl"]) for r in closed if r.get("pro_pnl") not in ("", None))
    head = (f"Options log: {sum(r.get('status') == 'open' for r in rows)} open, {len(closed)} closed "
            f"(P/L at bid ${tot:,.0f}; Pro spreads ${pro:,.0f}), {sum(r.get('status') == 'skipped' for r in rows)} skipped.")
    return head + ("\n" + "\n".join(lines) if lines else "")


def run(plan, out_dir, room=None, open_premium=0.0, f=None, atr=None, earnings=None, playbook_tag="", session=None, chain_fn=None,
        dry=False, capital=None):
    """Fetch the chain, translate, log. Used by the CLI and by a GO run."""
    from .rules import account
    if account()["mode"] == "cash":
        v = VEHICLE.get(plan.get("symbol", "").upper(), (plan.get("symbol", "").upper(), 1.0))[0]
    else:
        v, _ = vehicle(plan.get("symbol", ""))
    hold = int(plan.get("hold_days") or _env("GD_HOLD_DAYS", 10))
    lo = max(int(_env("GD_OPT_MIN_DTE", 30)), 2 * _cal_days(hold))
    ch = (chain_fn or chain)(v, lo, lo + 60) if v else None
    res = translate(plan, ch, room=room, open_premium=open_premium, f=f, atr=atr, earnings=earnings, playbook_tag=playbook_tag,
                    capital=capital)
    if not dry:
        log(Path(out_dir) / "options.csv", res, session)
    res["dry"] = dry
    return res


def options_cli(args):
    """`options SYM ...`: use the newest logged map (if under 7 days old) for the regime gate, look up earnings, translate, log."""
    from . import data, market
    sym = args.symbol.upper()
    log_ = market.latest(args.out, sym, date.today().isoformat())
    f = (log_ or {}).get("features") if (log_ or {}).get("use") else None
    atr = (log_ or {}).get("atr") or (f or {}).get("atr")
    earn = None
    if not data.is_crypto(sym) and sym not in ("SPX", "SPXW", "XSP", "NDX", "RUT", "DJI", "VIX"):
        earn = (data.next_earnings(sym) or {}).get("next")
    src = args.source or "manual"
    tag = "A" if src.lower().startswith("playbook a") else ""
    plan = {"symbol": sym, "side": args.side, "entry": args.entry, "stop": args.stop, "target": args.target,
            "hold_days": args.hold, "source": src}
    res = run(plan, args.out, room=args.room, open_premium=args.open_premium, f=f, atr=atr, earnings=earn, playbook_tag=tag,
              capital=getattr(args, "capital", None),
              session=(log_ or {}).get("session"), dry=getattr(args, "dry", False))
    head = f"Map: {sym} {(log_ or {}).get('session', 'none logged in the last 7 days')} · earnings: {earn or 'none found / n/a'}"
    tail = "" if res.get("dry") else f"\nLogged: {Path(args.out) / 'options.csv'}"      # text() already says "dry run"
    return head + "\n" + text(res) + tail
