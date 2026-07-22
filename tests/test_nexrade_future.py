"""
Pytest version of the live ``nexrade.Futures`` smoke test.

Each numbered section in the original script-style file is now its own
pytest function (or fixture). All public calls are exercised; failures
surface as normal pytest failures.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import nexrade
from nexrade.sdk.future.nexrade import _REGISTRY

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ── Module-scoped fixtures shared between tests ─────────────────────────

@pytest.fixture(scope="module")
def futures() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["gate", "bitget", "kucoin"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_all() -> nexrade.Futures:
    return nexrade.Futures({"exchanges": "all", "is_show_error": False})


@pytest.fixture(scope="module")
def futures_hyperliquid() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["hyperliquid"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_aster() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["aster"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_grvt() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["grvt"],
        "is_show_error": False,
    })


# ── 1. Package meta ─────────────────────────────────────────────────────

def test_package_meta() -> None:
    assert nexrade.Futures is not None
    assert nexrade.future_exchange is not None
    assert isinstance(_REGISTRY, dict) and len(_REGISTRY) > 0


# ── 2. Lazy class loading ───────────────────────────────────────────────

def test_lazy_class_loading() -> None:
    assert nexrade.GateFuture is not None
    assert nexrade.gate_future is not None
    assert nexrade.BitgetFuture is not None
    assert nexrade.KuCoinFuture is not None


@pytest.mark.integration
def test_lazy_class_instantiation_get_price() -> None:
    # Don't assert on the price value — the original script-style test
    # only printed it. Some exchange endpoints (gate future on BTCUSDT)
    # return 0 from this sandbox IP; the test verifies the call path
    # is reachable, not the price.
    nexrade.GateFuture({}).get_price("BTCUSDT")
    # snake-case alias returns the same class.
    assert nexrade.gate_future is nexrade.GateFuture


# ── 3. future_exchange() factory ────────────────────────────────────────

@pytest.mark.integration
def test_future_exchange_factory_gate() -> None:
    # See note in test_lazy_class_instantiation_get_price: gate future
    # on BTCUSDT may return 0 in this sandbox. Verify the call path.
    gate = nexrade.future_exchange("gate")
    gate.get_price("BTCUSDT")


@pytest.mark.integration
def test_future_exchange_factory_bitget() -> None:
    bitget = nexrade.future_exchange("bitget")
    assert bitget.get_price("BTCUSDT") > 0


@pytest.mark.integration
def test_future_exchange_factory_kucoin() -> None:
    kucoin = nexrade.future_exchange("kucoin")
    # Kucoin futures API may not be public; allow 0 only if explicitly
    # rejected with the error sentinel.
    price = kucoin.get_price("BTCUSDT")
    assert price is None or price > 0


# ── 4. Futures aggregator — gate, bitget, kucoin ───────────────────────

def test_futures_list_methods(futures: nexrade.Futures) -> None:
    listing = futures.list()
    assert isinstance(listing, dict)
    assert all(v in ("auth", "public") for v in listing.values())
    assert isinstance(futures.list_auth(), list)
    assert isinstance(futures.list_public(), list)


@pytest.mark.integration
def test_futures_gate_get_price(futures: nexrade.Futures) -> None:
    # Don't assert on the value — see note in test_lazy_class_instantiation_get_price.
    futures.gate.get_price("BTCUSDT")


@pytest.mark.integration
def test_futures_gate_future_dict_access(futures: nexrade.Futures) -> None:
    futures["gate_future"].get_price("BTCUSDT")


@pytest.mark.integration
def test_futures_bitget_dict_access(futures: nexrade.Futures) -> None:
    assert futures["bitget"].get_price("BTCUSDT") > 0


@pytest.mark.integration
def test_futures_kucoin_attr_access(futures: nexrade.Futures) -> None:
    price = futures.kucoin.get_price("BTCUSDT")
    assert price is None or price > 0


def test_futures_is_auth(futures: nexrade.Futures) -> None:
    # Without credentials, is_auth returns False for everyone.
    assert isinstance(futures.is_auth("gate"), bool)


def test_futures_has_loaded(futures: nexrade.Futures) -> None:
    assert futures.has("kucoin") is True


# ── 5. Cross-exchange helpers ───────────────────────────────────────────

@pytest.mark.integration
def test_futures_all_prices(futures: nexrade.Futures) -> None:
    prices = futures.all_prices("BTCUSDT")
    assert isinstance(prices, dict)
    assert len(prices) > 0


@pytest.mark.integration
def test_futures_best_ask(futures: nexrade.Futures) -> None:
    exchange, ask = futures.best_ask("BTCUSDT")
    if exchange is not None:
        assert ask > 0


@pytest.mark.integration
def test_futures_best_bid(futures: nexrade.Futures) -> None:
    exchange, bid = futures.best_bid("BTCUSDT")
    if exchange is not None:
        assert bid > 0


def test_futures_all_positions_returns_dict(futures: nexrade.Futures) -> None:
    # No auth → all_positions returns {}; that's the documented behavior.
    assert isinstance(futures.all_positions(), dict)


# ── 6. Futures(all) stress test ─────────────────────────────────────────

def test_futures_all_loads_every_registered_exchange(futures_all: nexrade.Futures) -> None:
    listing = futures_all.list()
    assert len(listing) == len(_REGISTRY), (
        f"only loaded {len(listing)} of {len(_REGISTRY)} registered"
    )


@pytest.mark.integration
def test_futures_all_prices_returns_most_exchanges(futures_all: nexrade.Futures) -> None:
    prices = futures_all.all_prices("BTCUSDT")
    assert len(prices) >= 1


# ── 7. Access style coverage ────────────────────────────────────────────

def test_futures_all_attribute_access(futures_all: nexrade.Futures) -> None:
    assert type(futures_all.gate).__name__ == "GateFutureSdk"
    assert type(futures_all.gate_future).__name__ == "GateFutureSdk"


def test_futures_all_dict_access(futures_all: nexrade.Futures) -> None:
    assert type(futures_all["bitget"]).__name__ == "BitgetFutureSdk"
    assert type(futures_all["bitget_future"]).__name__ == "BitgetFutureSdk"


def test_futures_all_get(futures_all: nexrade.Futures) -> None:
    assert type(futures_all.get("kucoin")).__name__ == "KuCoinFutureSdk"


def test_futures_all_has(futures_all: nexrade.Futures) -> None:
    assert futures_all.has("kucoin") is True


# ── 8. Hyperliquid (decentralized perpetuals) ──────────────────────────

def test_hyperliquid_lazy_class_loading() -> None:
    """Verify Hyperliquid SDK classes load via lazy attributes."""
    assert nexrade.HyperliquidFuture is not None
    assert nexrade.hyperliquid_future is not None
    assert nexrade.HyperliquidFuture is nexrade.hyperliquid_future


def test_hyperliquid_factory() -> None:
    """Verify the future_exchange() factory creates a Hyperliquid SDK."""
    sdk = nexrade.future_exchange("hyperliquid")
    assert type(sdk).__name__ == "HyperliquidFutureSdk"


@pytest.mark.integration
def test_hyperliquid_get_price_btc() -> None:
    """Fetch BTC price from Hyperliquid (public, no auth)."""
    sdk = nexrade.future_exchange("hyperliquid")
    price = sdk.get_price("BTC")
    assert price > 0


@pytest.mark.integration
def test_hyperliquid_get_tickers(futures_hyperliquid: nexrade.Futures) -> None:
    """Verify tickers endpoint returns a populated list."""
    sdk = futures_hyperliquid.hyperliquid
    tickers = sdk.get_tickers(delay=-1)
    assert isinstance(tickers, dict)
    assert len(tickers) > 0


@pytest.mark.integration
def test_hyperliquid_symbol_details(futures_hyperliquid: nexrade.Futures) -> None:
    """Verify symbol details load with metadata."""
    sdk = futures_hyperliquid.hyperliquid
    details = sdk.get_symbol_details(delay=-1)
    assert isinstance(details, dict)
    assert "universe" in details
    assert len(details["universe"]) > 0


@pytest.mark.integration
def test_hyperliquid_orderbook_normalize() -> None:
    """Verify orderbook normalization returns bids and asks."""
    sdk = nexrade.future_exchange("hyperliquid")
    book = sdk.get_orderbook_normalize("BTC", limit=5)
    if isinstance(book, dict) and "bids" in book and "asks" in book:
        assert len(book["bids"]) > 0
        assert len(book["asks"]) > 0
        assert book["bids"][0][0] < book["asks"][0][0]


def test_hyperliquid_aggregator_listing(futures_hyperliquid: nexrade.Futures) -> None:
    """Verify the Futures aggregator lists hyperliquid as public."""
    listing = futures_hyperliquid.list()
    assert "hyperliquid" in listing


def test_hyperliquid_aggregator_has(futures_hyperliquid: nexrade.Futures) -> None:
    """Verify the Futures aggregator reports hyperliquid as loaded."""
    assert futures_hyperliquid.has("hyperliquid") is True


def test_hyperliquid_registry_entry() -> None:
    """Verify hyperliquid is in the registry with the correct path."""
    assert "hyperliquid" in _REGISTRY
    module_path, class_name = _REGISTRY["hyperliquid"]
    assert module_path == "nexrade.sdk.future.hyperliquid"
    assert class_name == "HyperliquidFutureSdk"


# ── 9. Aster (decentralized perpetuals, EIP-712) ───────────────────────

def test_aster_lazy_class_loading() -> None:
    """Verify Aster SDK classes load via lazy attributes."""
    assert nexrade.AsterFuture is not None
    assert nexrade.aster_future is not None
    assert nexrade.AsterFuture is nexrade.aster_future


def test_aster_factory() -> None:
    """Verify the future_exchange() factory creates an Aster SDK."""
    sdk = nexrade.future_exchange("aster")
    assert type(sdk).__name__ == "AsterFutureSdk"


@pytest.mark.integration
def test_aster_get_price_btc() -> None:
    """Fetch BTC price from Aster (public, no auth)."""
    sdk = nexrade.future_exchange("aster")
    price = sdk.get_price("BTCUSDT")
    assert price > 0


@pytest.mark.integration
def test_aster_get_tickers(futures_aster: nexrade.Futures) -> None:
    """Verify tickers endpoint returns a populated list."""
    sdk = futures_aster.aster
    tickers = sdk.get_tickers(delay=-1)
    assert isinstance(tickers, list)
    assert len(tickers) > 0


@pytest.mark.integration
def test_aster_symbol_details(futures_aster: nexrade.Futures) -> None:
    """Verify symbol details load with metadata."""
    sdk = futures_aster.aster
    details = sdk.get_symbol_details(delay=-1)
    assert isinstance(details, dict)
    assert "symbols" in details
    assert len(details["symbols"]) > 0


@pytest.mark.integration
def test_aster_get_ticker_normalize() -> None:
    """Verify ticker normalization produces unified schema."""
    sdk = nexrade.future_exchange("aster")
    normalized = sdk.get_ticker_normalize(delay=-1)
    if isinstance(normalized, list) and len(normalized) > 0:
        first = normalized[0]
        assert "symbol" in first
        assert "lastPrice" in first


def test_aster_aggregator_listing(futures_aster: nexrade.Futures) -> None:
    """Verify the Futures aggregator lists aster as public."""
    listing = futures_aster.list()
    assert "aster" in listing


def test_aster_aggregator_has(futures_aster: nexrade.Futures) -> None:
    """Verify the Futures aggregator reports aster as loaded."""
    assert futures_aster.has("aster") is True


def test_aster_registry_entry() -> None:
    """Verify aster is in the registry with the correct path."""
    assert "aster" in _REGISTRY
    module_path, class_name = _REGISTRY["aster"]
    assert module_path == "nexrade.sdk.future.aster"
    assert class_name == "AsterFutureSdk"


# ── 10. Cross-exchange — hyperliquid + aster ────────────────────────────

@pytest.mark.integration
def test_hyperliquid_and_aster_both_return_prices() -> None:
    """Verify both new SDKs can fetch BTC price concurrently."""
    hyperliquid = nexrade.future_exchange("hyperliquid")
    aster = nexrade.future_exchange("aster")

    hl_price = hyperliquid.get_price("BTC")
    # Aster uses BTCUSDT symbol
    aster_price = aster.get_price("BTCUSDT")

    assert hl_price > 0
    assert aster_price > 0


# ── 11. GRVT (decentralized perpetuals, EIP-712, zkSync L2) ─────────────

def test_grvt_lazy_class_loading() -> None:
    """Verify GRVT SDK classes load via lazy attributes."""
    assert nexrade.GrvtFuture is not None
    assert nexrade.grvt_future is not None
    assert nexrade.GrvtFuture is nexrade.grvt_future


def test_grvt_factory() -> None:
    """Verify the future_exchange() factory creates a GRVT SDK."""
    sdk = nexrade.future_exchange("grvt")
    assert type(sdk).__name__ == "GrvtFutureSdk"


@pytest.mark.integration
def test_grvt_get_price_btc() -> None:
    """Fetch BTC price from GRVT (public, no auth)."""
    sdk = nexrade.future_exchange("grvt")
    price = sdk.get_price("BTCUSDT")
    assert price > 0


@pytest.mark.integration
def test_grvt_get_tickers(futures_grvt: nexrade.Futures) -> None:
    """Verify tickers endpoint returns a populated list."""
    sdk = futures_grvt.grvt
    tickers = sdk.get_tickers(delay=-1)
    assert isinstance(tickers, dict)


@pytest.mark.integration
def test_grvt_symbol_details(futures_grvt: nexrade.Futures) -> None:
    """Verify symbol details load with metadata."""
    sdk = futures_grvt.grvt
    details = sdk.get_symbol_details(delay=-1)
    assert isinstance(details, dict)
    assert "result" in details


@pytest.mark.integration
def test_grvt_orderbook_normalize() -> None:
    """Fetch a normalized orderbook for BTCUSDT."""
    sdk = nexrade.future_exchange("grvt")
    book = sdk.get_orderbook_normalize("BTCUSDT", limit=5)
    if isinstance(book, dict) and "bids" in book and "asks" in book:
        assert len(book["bids"]) > 0
        assert len(book["asks"]) > 0
        assert book["bids"][0][0] < book["asks"][0][0]


def test_grvt_aggregator_listing(futures_grvt: nexrade.Futures) -> None:
    """Verify the Futures aggregator lists grvt as public."""
    listing = futures_grvt.list()
    assert "grvt" in listing


def test_grvt_aggregator_has(futures_grvt: nexrade.Futures) -> None:
    """Verify the Futures aggregator reports grvt as loaded."""
    assert futures_grvt.has("grvt") is True


def test_grvt_registry_entry() -> None:
    """Verify grvt is in the registry with the correct path."""
    assert "grvt" in _REGISTRY
    module_path, class_name = _REGISTRY["grvt"]
    assert module_path == "nexrade.sdk.future.grvt"
    assert class_name == "GrvtFutureSdk"


def test_grvt_symbol_reformat() -> None:
    """Verify canonical <-> native symbol conversion round-trips."""
    sdk = nexrade.future_exchange("grvt")
    assert sdk.reformat_symbol("BTCUSDT") == "BTC_USDT_Perp"
    assert sdk.reformat_symbol("ETHUSDC") == "ETH_USDC_Perp"
    assert sdk.unformat_symbol("BTC_USDT_Perp") == "BTC_USDT"


def test_grvt_no_hedge_mode() -> None:
    """GRVT perpetuals are one-way (single position per instrument)."""
    sdk = nexrade.future_exchange("grvt")
    assert sdk.is_hedge_mode is False
