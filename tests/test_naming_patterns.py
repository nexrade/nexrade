"""
Verify the public naming patterns of the nexrade package.

Both forms must resolve to the same class object so users can swap an
exchange by changing one string:

    nexrade.BinanceSpot(...)  ==  nexrade.Binance(...)
    nexrade.binance_spot(...)  ==  nexrade.binance(...)

Tests the spot/future/aggregator/data-provider surface area and the
factory functions, with one pytest assertion per public name.
"""

from __future__ import annotations

import nexrade


# ── Spot patterns ─────────────────────────────────────────────────────────

def test_spot_explicit_pascal() -> None:
    assert callable(nexrade.BinanceSpot)


def test_spot_explicit_snake() -> None:
    assert callable(nexrade.binance_spot)


def test_spot_shorthand_pascal() -> None:
    assert callable(nexrade.Binance)


def test_spot_shorthand_snake() -> None:
    assert callable(nexrade.binance)


def test_spot_explicit_and_shorthand_are_same_class() -> None:
    assert nexrade.BinanceSpot is nexrade.Binance


# ── Future patterns ───────────────────────────────────────────────────────

def test_future_explicit_pascal() -> None:
    assert callable(nexrade.GateFuture)
    assert callable(nexrade.BitunixFuture)


def test_future_explicit_snake() -> None:
    assert callable(nexrade.gate_future)
    assert callable(nexrade.bitunix_future)


# ── Multiple exchanges resolve symmetrically ──────────────────────────────

def test_spot_exchanges_resolve() -> None:
    for exchange in ("Mexc", "Bybit", "Gate", "Kucoin", "Okx", "Bitget"):
        explicit = getattr(nexrade, f"{exchange}Spot")
        shorthand = getattr(nexrade, exchange)
        assert explicit is shorthand, f"{exchange}Spot is not {exchange}"


# ── Aggregators ──────────────────────────────────────────────────────────

def test_spot_aggregator() -> None:
    assert nexrade.Spot is not None


def test_futures_aggregator() -> None:
    assert nexrade.Futures is not None


# ── Data providers ──────────────────────────────────────────────────────

def test_coingecko_provider() -> None:
    assert nexrade.Coingecko is not None


def test_coinmarketcap_provider() -> None:
    assert nexrade.CoinMarketCap is not None


def test_dexscreener_provider() -> None:
    assert nexrade.DexScreener is not None


def test_coinpaprika_provider() -> None:
    assert nexrade.CoinPaprika is not None


def test_dia_provider() -> None:
    assert nexrade.DIA is not None


# ── Factory functions ───────────────────────────────────────────────────

def test_exchange_factory() -> None:
    assert callable(nexrade.exchange)


def test_future_exchange_factory() -> None:
    assert callable(nexrade.future_exchange)


def test_http_factory() -> None:
    assert callable(nexrade.http)
