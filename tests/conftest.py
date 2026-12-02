import os

import pytest

from gemini_tradingagents import data, optrade


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Tests never reach the network: no earnings lookup, and VIX is unavailable unless a test provides it.
    They also ignore your own GD_* settings (.env, shell): every test starts from the code's defaults."""
    for k in [k for k in os.environ if k.startswith("GD_")]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GD_EARNINGS_LOOKUP", "0")

    def no_vix():
        raise RuntimeError("no network in tests")
    monkeypatch.setattr(data, "vix_bars", no_vix)
    # a GO in a desk test runs the options translator: never let it fetch a real option chain
    monkeypatch.setattr(optrade, "chain", lambda *a, **k: {"error": "no network in tests"})
