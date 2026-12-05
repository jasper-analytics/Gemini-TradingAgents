import json
import math
from datetime import date, timedelta

from gemini_tradingagents import mapscore


def bars(n=900, start=date(2023, 1, 2)):
    out, d = [], start
    for i in range(n):
        c = 100 + 3 * math.sin(i / 9) + i * 0.01
        out.append([d.isoformat(), c, c + 1.2, c - 1.2, c, 1e6])
        d += timedelta(days=1)
    return out


def write_log(tmp, sym, session, f):
    d = tmp / "maps" / sym
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.json").write_text(json.dumps({"symbol": sym, "session": session, "use": True, "features": f}),
                                       encoding="utf-8")


def test_scorecard_counts_floor_ceiling_pin_regime_and_pending(tmp_path):
    b = bars()
    i = 800
    s = b[i][0]
    c = b[i][4]
    f = {"spot": c, "atr": 2.4, "floor": c - 20, "ceiling": c + 20, "king": {"strike": c, "sign": "+"},
         "alignment": {"near": {"gex_k": 500.0}},
         "pin_zones": [{"strike": round(c) + 1, "expiry": b[i + 4][0]}, {"strike": round(c) - 1, "expiry": "2099-01-01"}]}
    write_log(tmp_path, "AAA", s, f)
    write_log(tmp_path, "AAA", b[-2][0], {**f, "alignment": {"near": {"gex_k": -500.0}}})          # not finished yet
    res, reg, h = mapscore.score(tmp_path, bars_fn=lambda sym: b)
    assert h == 5 and res["floor"]["n"] == 1 and res["floor"]["hits"] == 1 and 0.9 < res["floor"]["expected"] <= 1
    assert res["ceiling"]["hits"] == 1 and res["pin"]["n"] == 1 and res["pin"]["pending"] >= 1
    assert reg["long gamma"]["n"] == 1 and reg["short gamma"]["pending"] == 1
    out = mapscore.report(tmp_path, bars_fn=lambda sym: b, detail=True)
    assert "floors held (no close below): 1/1" in out and "long gamma: 1 map(s)" in out and "short gamma: nothing finished" in out
    assert "AAA " + s + " floor" in out


def test_empty_and_unused_logs(tmp_path):
    assert "No finished claims yet" in mapscore.report(tmp_path, bars_fn=lambda s: bars())
    d = tmp_path / "maps" / "BBB"
    d.mkdir(parents=True)
    (d / "2025-01-01.json").write_text(json.dumps({"symbol": "BBB", "session": "2025-01-01", "use": False, "features": {}}))
    assert mapscore.logs(tmp_path) == []
