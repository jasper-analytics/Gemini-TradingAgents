import csv
from datetime import date

import pytest

from gemini_tradingagents import optrade


@pytest.fixture(autouse=True)
def prop_account(monkeypatch):
    # these tests cover the prop firm's rules; the cash account has its own tests below
    monkeypatch.setenv("GD_ACCOUNT", "prop")

TODAY = date(2026, 12, 2)


def row(k, spot, dte, call=True, iv=0.25, spread=0.2, oi=2000):
    g = optrade.greeks(spot, k, dte, iv, call)
    mid = round(g["price"], 2)
    return {"strike": float(k), "bid": round(mid - spread / 2, 2), "ask": round(mid + spread / 2, 2), "last": mid, "iv": iv,
            "oi": oi, "contract": f"X{k}"}


def fake_chain(spot=352.0, expiries=("2026-12-18", "2027-01-15", "2027-02-19"), **kw):
    chains = {}
    for e in expiries:
        dte = (date.fromisoformat(e) - TODAY).days
        ks = range(int(spot * 0.85) // 5 * 5, int(spot * 1.15), 5)
        chains[e] = {"calls": [row(k, spot, dte, True, **kw) for k in ks], "puts": [row(k, spot, dte, False, **kw) for k in ks]}
    return {"error": None, "spot": spot, "expiries": list(expiries), "chains": chains}


PLAN = {"symbol": "AAPL", "side": "long", "entry": 352.0, "stop": 350.5, "target": 365.0, "hold_days": 10, "source": "playbook B"}


def short_gamma(spot=352.0):
    return {"spot": spot, "alignment": {"near": {"gex_k": -900.0}}, "thresholds_k": {"pocket": 50.0},
            "pin_zones": [], "air_pockets": [], "king": {"strike": 360.0, "expiry": "2026-12-18"}}


def test_whitelist_and_vehicle():
    wl = optrade.whitelist()
    assert len(wl) == 288 and {"AAPL", "QQQ", "XSP", "GOOGL", "MRUT", "DJX"} <= wl
    assert optrade.vehicle("SPX") == ("XSP", 0.1) and optrade.vehicle("aapl") == ("AAPL", 1.0)
    assert optrade.vehicle("NDX")[0] is None and "whitelist" in optrade.vehicle("NDX")[1]


def test_risk_budget_follows_room():
    assert optrade.risk_budget(3000) == 250 and optrade.risk_budget(1200) == 150 and optrade.risk_budget(9000) == 500


def test_greeks_sane():
    c, p = optrade.greeks(100, 100, 30, 0.2, True), optrade.greeks(100, 100, 30, 0.2, False)
    assert 0.5 < c["delta"] < 0.56 and -0.5 < p["delta"] < -0.44 and c["theta_day"] > 0
    assert abs((c["price"] - p["price"]) - (100 - 100 * 2.718281828 ** (-0.04 * 30 / 365))) < 1e-6   # put-call parity


def test_expiry_rules():
    ex = ["2026-12-18", "2027-01-15", "2027-02-19"]
    assert optrade.pick_expiry(ex, TODAY, 10)[0] == "2027-01-15"            # >= 30 days and >= 2 x 14 calendar days
    assert optrade.pick_expiry(ex, TODAY, 10, earnings="2027-01-29")[0] == "2027-01-15"
    assert optrade.pick_expiry(ex, TODAY, 10, earnings="2027-02-26")[0] == "2027-01-15"
    assert optrade.pick_expiry(ex, TODAY, 10, earnings="2027-01-10")[0] is None          # every usable expiry spans it
    e, why = optrade.pick_expiry(ex, TODAY, 10, earnings="2026-12-20")
    assert e is None and "earnings" in why


def test_propose_long_call_sized_to_budget():
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, room=3000, f=short_gamma(), atr=7.0, wl=optrade.whitelist())
    assert r["verdict"] == "PROPOSE", r["reasons"]
    c = r["contract"]
    assert c["type"] == "C" and c["expiry"] == "2027-01-15" and 0.5 <= c["delta"] <= 0.7
    assert c["contracts"] >= 1 and c["risk_total"] <= 250 and c["premium_total"] <= 0.7 * 3000
    assert r["pro"] and r["pro"]["short_strike"] <= 365 and r["pro"]["max_loss"] > 0
    assert "Buy " in optrade.text(r) and "Spread comparison (not tradeable on Growth)" in optrade.text(r)


def test_wide_stop_does_not_fit_the_budget():
    r = optrade.translate({**PLAN, "stop": 338.0}, fake_chain(), today=TODAY, room=3000, f=short_gamma(), atr=7.0)
    assert r["verdict"] == "SKIP" and "over the $250 budget" in r["reasons"][0]


def test_pin_and_long_gamma_skip_but_pit_reversal_passes():
    pin = {**short_gamma(), "alignment": {"near": {"gex_k": 900.0}}, "pin_zones": [{"strike": 355.0, "expiry": "2026-12-18", "distance_atr": 0.4}]}
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, room=3000, f=pin, atr=7.0)
    assert r["verdict"] == "SKIP" and "pin at 355" in r["reasons"][0]
    lg = {**pin, "pin_zones": []}
    assert "long gamma" in optrade.translate(PLAN, fake_chain(), today=TODAY, f=lg, atr=7.0)["reasons"][0]
    pocket = {**lg, "air_pockets": [{"from": 355.0, "to": 362.5, "side": "above"}]}
    assert optrade.gate(pocket, "long", 7.0)[0] and optrade.gate(lg, "long", 7.0, "A pit reversal")[0]


def test_illiquid_and_overnight_cap():
    r = optrade.translate(PLAN, fake_chain(spread=3.0), today=TODAY, room=3000, f=short_gamma(), atr=7.0)
    assert r["verdict"] == "SKIP" and "fails liquidity" in r["reasons"][0]
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, room=3000, open_premium=1900, f=short_gamma(), atr=7.0)
    assert r["verdict"] == "SKIP" and "overnight cap" in r["reasons"][0]


def test_spx_idea_trades_xsp_at_a_tenth():
    plan = {"symbol": "SPX", "side": "long", "entry": 7400.0, "stop": 7388.0, "hold_days": 5}
    r = optrade.translate(plan, fake_chain(spot=740.0, iv=0.15), today=TODAY, room=3000, f=None, atr=None)
    assert r["vehicle"] == "XSP" and r["verdict"] == "PROPOSE", r["reasons"]
    assert r["contract"]["strike"] < 800                                   # XSP strikes, not SPX strikes


def test_log_and_mark(tmp_path):
    res = optrade.run(PLAN, tmp_path, room=3000, f=short_gamma(), atr=7.0, session="2026-12-01",
                      chain_fn=lambda v, lo, hi: fake_chain())
    assert res["verdict"] == "PROPOSE"
    optrade.run({**PLAN, "stop": 330.0}, tmp_path, room=3000, f=short_gamma(), atr=7.0, session="2026-12-01",
                chain_fn=lambda v, lo, hi: fake_chain())
    bars = [("2026-12-01", 0, 0, 0, 352.0, 0), ("2026-12-02", 0, 0, 0, 348.0, 0)]      # closed below the 350.5 stop
    txt = optrade.mark(tmp_path, chain_fn=lambda v, lo, hi: fake_chain(), bars_fn=lambda s, n: bars, today=TODAY)
    rows = list(csv.DictReader((tmp_path / "options.csv").open()))
    assert rows[0]["status"] == "stopped 2026-12-02" and rows[1]["status"] == "skipped"
    assert float(rows[0]["pnl_bid"]) < 0 and "1 closed" in txt and "1 skipped" in txt


def test_pin_expiring_within_days_is_ignored_and_chain_status_shown():
    # AAPL 2026-12-02: the 352.5 pin ended with that day's expiry, so it can't stall a 44-day option
    f = {**short_gamma(), "pin_zones": [{"strike": 352.5, "expiry": "2026-12-02", "distance_atr": 0.1}]}
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, room=3000, f=f, atr=7.0)
    assert r["verdict"] == "PROPOSE" and "pin 352.5 ignored" in r["checks"][1]["detail"]
    lasting = {**f, "pin_zones": [{"strike": 352.5, "expiry": "2026-12-18", "distance_atr": 0.1}]}
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, room=3000, f=lasting, atr=7.0)
    assert r["verdict"] == "SKIP" and "chain: " in optrade.text(r) and "expiries read" in optrade.text(r) and "spot 352.00" in optrade.text(r)


def test_monthly_preferred_and_unreported_oi():
    ex = ["2027-01-04", "2027-01-05", "2027-01-08", "2027-01-15"]                 # XSP-style dailies + the monthly
    assert optrade.pick_expiry(ex, TODAY, 10)[0] == "2027-01-15"
    assert optrade.pick_expiry(["2027-01-04", "2027-03-19"], TODAY, 10)[0] == "2027-01-04"   # monthly too far: nearest
    plan = {"symbol": "SPX", "side": "long", "entry": 7400.0, "stop": 7388.0, "hold_days": 5}
    r = optrade.translate(plan, fake_chain(spot=740.0, iv=0.15, oi=0, expiries=("2027-01-04", "2027-01-15")),
                          today=TODAY, room=3000, f=None, atr=None)
    assert r["verdict"] == "PROPOSE" and r["contract"]["expiry"] == "2027-01-15", r["reasons"]
    assert "OI not reported" in r["checks"][-2]["detail"] or "OI not reported" in optrade.text(r)
    r = optrade.translate(plan, fake_chain(spot=740.0, iv=0.15, oi=0, spread=3.0), today=TODAY, room=3000)
    assert r["verdict"] == "SKIP" and "fails liquidity" in r["reasons"][0] and "%" in r["reasons"][0]


def test_sized_on_sideways_cost_and_fit_hint():
    # XSP Dec 2: a 30-point SPX stop risked $378, and going nowhere for 14 days cost $369: both over $250
    plan = {"symbol": "SPX", "side": "long", "entry": 7400.0, "stop": 7370.0, "hold_days": 10}
    ch = fake_chain(spot=740.0, iv=0.17, oi=0, spread=0.32, expiries=("2027-01-15", "2027-02-19"))
    r = optrade.translate(plan, ch, today=TODAY, room=3000, f=None, atr=None)
    assert r["verdict"] == "SKIP"
    c = r["contract"]
    assert c["loss_per_contract"] == max(c["loss_at_stop"], c["sideways_loss"]) > 250
    assert "worse of stop and sideways" in r["reasons"][0] and "fits only with a hold of" in r["reasons"][0]
    # a sideways cost over budget blocks even a tight stop
    r = optrade.translate({**plan, "stop": 7398.0}, ch, today=TODAY, room=3000)
    assert r["verdict"] == "SKIP" and r["contract"]["sideways_loss"] > 250
    # a shorter hold fits, and the later monthly (slower decay) is tried when the first fails
    r = optrade.translate({**plan, "stop": 7385.0, "hold_days": 5}, ch, today=TODAY, room=3000)
    assert r["verdict"] == "PROPOSE", r["reasons"]
    assert r["contract"]["loss_per_contract"] <= 250 and r["contract"]["premium_total"] <= 2100


def test_reward_check_and_dry_run(tmp_path):
    plan = {"symbol": "SPX", "side": "long", "entry": 7400.0, "stop": 7385.0, "target": 7500.0, "hold_days": 5}
    ch = fake_chain(spot=740.0, iv=0.17, oi=0, spread=0.27, expiries=("2027-01-15", "2027-02-19"))
    r = optrade.translate(plan, ch, today=TODAY, room=3000)
    assert r["verdict"] == "PROPOSE" and r["contract"]["reward_r"] >= 1.5
    close = optrade.translate({**plan, "target": 7415.0}, ch, today=TODAY, room=3000)
    assert close["verdict"] == "SKIP" and "under the 1.5x minimum" in close["reasons"][0]
    none = optrade.translate({**plan, "target": None}, ch, today=TODAY, room=3000)
    assert none["verdict"] == "PROPOSE" and "reward unchecked" in optrade.text(none)
    res = optrade.run(plan, tmp_path, room=3000, chain_fn=lambda v, lo, hi: ch, dry=True)
    assert not (tmp_path / "options.csv").exists() and "dry run, not logged" in optrade.text(res)


def test_cash_account_limits_and_no_whitelist(monkeypatch):
    monkeypatch.setenv("GD_ACCOUNT", "cash")
    monkeypatch.setenv("GD_CAPITAL", "2000")
    monkeypatch.setenv("GD_MAX_RISK_PCT", "1.5")
    lim = optrade.limits()
    assert lim["mode"] == "cash" and lim["budget"] == 30 and lim["cap"] == 500
    # a $2,000 account: a ~$1,700 AAPL call risks far more than $30, so the translator says so
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, f=short_gamma(), atr=7.0)
    assert r["verdict"] == "SKIP" and "cash account $2,000 -> risk budget $30 (1.5%)" in optrade.text(r)
    assert "over the $30 budget" in r["reasons"][0]
    # no firm whitelist in a cash account
    r = optrade.translate({**PLAN, "symbol": "ZZZZ"}, fake_chain(), today=TODAY, f=short_gamma(), atr=7.0)
    assert r["checks"][0]["ok"]
    # a bigger account with the same rules proposes, and the spread is labelled for a margin account
    r = optrade.translate(PLAN, fake_chain(), today=TODAY, f=short_gamma(), atr=7.0, capital=20000)
    assert r["verdict"] == "PROPOSE" and "needs a margin account" in optrade.text(r)
