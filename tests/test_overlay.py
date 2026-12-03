from datetime import date, timedelta

from gemini_tradingagents import overlay


def series(n=700):
    """Up 0.05% a day, a 25% crash over 20 days in the middle (VIX jumps to 40), then recovery; VIX 15 otherwise."""
    d0, bars, vix, p = date(2020, 1, 1), [], {}, 100.0
    for i in range(n):
        d = (d0 + timedelta(days=i)).isoformat()
        crash = 400 <= i < 420
        p *= (1 - 0.014) if crash else 1.0005
        bars.append((d, p, p, p, p, 1))
        vix[d] = 40.0 if 398 <= i < 440 else 15.0 + (5 if i == 397 else 0)
    return bars, vix


def test_overlays_step_aside_in_the_crash():
    bars, vix = series()
    res, halves, _ = overlay.test(bars, vix)
    bh, lvl = res["buy and hold"], res["VIX level"]
    assert bh["mdd"] < -0.2 and lvl["mdd"] > bh["mdd"] + 0.1          # VIX above 25 took it out before most of the fall
    assert 0.8 < lvl["in"] < 1.0 and bh["in"] == 1.0
    assert set(halves["200-day trend"]) == {"first half", "second half"}


def test_report_lines():
    bars, vix = series()
    out = overlay.report(["AAA"], bars_fn=lambda s: bars, vix_fn=lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=2)
    assert "AAA (" in out and "buy and hold" in out and "VIX state" in out and "200-day trend" in out
