import pytest

from gemini_tradingagents import data


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Tests never reach the network: no earnings lookup, and VIX is unavailable unless a test provides it."""
    monkeypatch.setenv("GD_EARNINGS_LOOKUP", "0")

    def no_vix():
        raise RuntimeError("no network in tests")
    monkeypatch.setattr(data, "vix_bars", no_vix)
