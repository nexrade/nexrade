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


@pytest.fixture(scope="module")
def futures_xt() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["xt"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_bitrue() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["bitrue"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_weex() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["weex"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def futures_poloniex() -> nexrade.Futures:
    return nexrade.Futures({
        "exchanges": ["poloniex"],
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
    # 'all' trims _DEFAULT_SKIP_EXCHANGES (bitmart, coinex — venues whose
    # public futures API is currently unreachable), matching the spot
    # aggregator's default-skip behaviour. Everything else must load.
    expected = len(_REGISTRY) - len(
        {'bitmart', 'coinex'} & set(_REGISTRY))
    assert len(listing) == expected, (
        f"only loaded {len(listing)} of {expected} registered"
    )


def test_futures_all_default_skip_and_named_override() -> None:
    # Default skip: 'all' leaves the broken venues out.
    f_all = nexrade.Futures({"is_show_error": False, "max_workers": 0})
    loaded = set(f_all.list())
    assert not (loaded & {"bitmart", "coinex"}), (
        f"default-skipped venues loaded: {sorted(loaded & {'bitmart', 'coinex'})}"
    )
    f_all.close()
    # A named exchange is never dropped by the default set — the caller
    # asked for it by name (mirrors the spot aggregator's contract).
    for name in ("bitmart", "coinex"):
        f = nexrade.Futures({
            "exchanges": [name],
            "is_show_error": False,
            "max_workers": 0,
        })
        assert list(f.list()) == [name], name
        f.close()
    # An explicit skip list is the caller's own instruction and wins —
    # and it REPLACES the default set for 'all'.
    f = nexrade.Futures({
        "exchanges": "all",
        "skip_exchanges": [],
        "is_show_error": False,
        "max_workers": 0,
    })
    assert {"bitmart", "coinex"} <= set(f.list())
    f.close()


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
def test_aster_get_tickers_normalize() -> None:
    """Verify ticker normalization produces unified schema."""
    sdk = nexrade.future_exchange("aster")
    normalized = sdk.get_tickers_normalize(delay=-1)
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


# ── 12. XT (USDT-M perpetuals, positionSide legs, contract-denominated qty) ──

def test_xt_lazy_class_loading() -> None:
    """Verify XT SDK classes load via lazy attributes."""
    assert nexrade.XtFuture is not None
    assert nexrade.xt_future is not None
    assert nexrade.XtFuture is nexrade.xt_future


def test_xt_factory() -> None:
    """Verify the future_exchange() factory creates an XT SDK."""
    sdk = nexrade.future_exchange("xt")
    assert type(sdk).__name__ == "XtFutureSdk"


def test_xt_registry_entry() -> None:
    """Verify xt is in the registry with the correct path."""
    assert "xt" in _REGISTRY
    module_path, class_name = _REGISTRY["xt"]
    assert module_path == "nexrade.sdk.future.xt"
    assert class_name == "XtFutureSdk"


def test_xt_aggregator_listing(futures_xt: nexrade.Futures) -> None:
    """Verify the Futures aggregator lists xt."""
    assert "xt" in futures_xt.list()


def test_xt_aggregator_has(futures_xt: nexrade.Futures) -> None:
    """Verify the Futures aggregator reports xt as loaded."""
    assert futures_xt.has("xt") is True


def test_xt_symbol_reformat() -> None:
    """XT futures uses lowercase + underscore, and the mapping is idempotent.

    A wrong mapping here is silent: XT answers 200 with an empty payload for a
    non-existent contract rather than erroring.
    """
    sdk = nexrade.future_exchange("xt")
    assert sdk.reformat_symbol("BTCUSDT") == "btc_usdt"
    assert sdk.reformat_symbol("ETHUSDC") == "eth_usdc"
    # Already native / mixed case must pass through unchanged.
    assert sdk.reformat_symbol("btc_usdt") == "btc_usdt"
    assert sdk.reformat_symbol("BTC_USDT") == "btc_usdt"
    for symbol in ("BTCUSDT", "ETHUSDC", "1000PEPEUSDT", "BTCUSD"):
        once = sdk.reformat_symbol(symbol)
        assert sdk.reformat_symbol(once) == once, symbol


def test_xt_is_always_hedge_mode() -> None:
    """``is_hedge_mode`` is a fixed trait on XT, not an account setting.

    XT exposes no position-mode endpoint: ``positionSide`` is mandatory on
    every order and its only values are LONG/SHORT (no BOTH), so an XT account
    is always two-way. The flag is therefore hardcoded True — same convention
    as grvt / kraken / bitmart, which hardcode False. A caller passing
    ``is_hedge_mode=False`` must NOT be able to fake a one-way account, since
    the API has no way to honour it.
    """
    assert nexrade.future_exchange("xt").is_hedge_mode is True
    from nexrade.sdk.future.xt import XtFutureSdk
    ignored = XtFutureSdk({'enable_cache': False, 'is_hedge_mode': False})
    assert ignored.is_hedge_mode is True


def test_xt_place_order_accepts_is_hedge_without_changing_payload() -> None:
    """``place_order`` takes ``is_hedge`` for signature parity only.

    kucoin/bitget branch their payload on the flag; XT cannot. Both legs of
    the flag must produce a byte-identical request, or callers written against
    the shared signature would get silently different orders.
    """
    from nexrade.sdk.future.xt import XtFutureSdk
    import inspect

    sdk = XtFutureSdk({'enable_cache': False})
    # Signature parity with kucoin/bitget/binance/bybit.
    assert 'is_hedge' in inspect.signature(sdk.place_order).parameters

    sent = []
    sdk.session_auth.place_order = lambda params: sent.append(params) or {
        'returnCode': 0, 'result': {'orderId': '1'}}
    for flag in (None, True, False):
        sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False,
                        clientOid='FIXED', is_hedge=flag)
    assert len(sent) == 3
    assert sent[0] == sent[1] == sent[2], sent
    # The leg is still resolved from side+reduce, never from is_hedge.
    assert sent[0]['positionSide'] == 'LONG'
    assert sent[0]['orderSide'] == 'BUY'


def test_xt_position_side_mapping() -> None:
    """Opening maps BUY->LONG; a reduce-only order keeps the leg it closes.

    Closing a long is SELL+LONG, so the reduce flip must land back on the
    original leg — otherwise a close would open an opposing position.
    """
    sdk = nexrade.future_exchange("xt")
    assert sdk._position_side("BUY", False) == "LONG"
    assert sdk._position_side("SELL", False) == "SHORT"
    assert sdk._position_side("SELL", True) == "LONG"
    assert sdk._position_side("BUY", True) == "SHORT"


def test_xt_is_success_envelope() -> None:
    """XT wraps every response in returnCode; only 0 means success."""
    sdk = nexrade.future_exchange("xt")
    assert sdk.is_success({"returnCode": 0}) is True
    assert sdk.is_success({"returnCode": "0"}) is True
    assert sdk.is_success({"returnCode": 1}) is False
    for bad in (None, [], "x", {}, {"returnCode": None}):
        assert sdk.is_success(bad) is False


@pytest.mark.integration
def test_xt_get_price_btc() -> None:
    """Fetch BTC price from XT (public, no auth)."""
    sdk = nexrade.future_exchange("xt")
    price = sdk.get_price("BTCUSDT")
    assert price > 0


@pytest.mark.integration
def test_xt_get_tickers(futures_xt: nexrade.Futures) -> None:
    """Verify tickers endpoint returns a populated envelope."""
    sdk = futures_xt.xt
    tickers = sdk.get_tickers(delay=-1)
    assert isinstance(tickers, dict)
    assert isinstance(tickers.get("result"), list)
    assert len(tickers["result"]) > 0


@pytest.mark.integration
def test_xt_symbol_details(futures_xt: nexrade.Futures) -> None:
    """Verify symbol details load; XT nests them under result.symbols."""
    sdk = futures_xt.xt
    details = sdk.get_symbol_details(delay=-1)
    assert isinstance(details, dict)
    assert len(details["result"]["symbols"]) > 0


@pytest.mark.integration
def test_xt_orderbook_normalize() -> None:
    """Fetch a normalized orderbook for BTCUSDT.

    XT's docs label the depth keys backwards (``a`` as "Buy"), so this also
    guards that bids stay strictly below asks.
    """
    sdk = nexrade.future_exchange("xt")
    book = sdk.get_orderbook_normalize("BTCUSDT", limit=5)
    assert isinstance(book, dict) and "bids" in book and "asks" in book
    assert len(book["bids"]) > 0
    assert len(book["asks"]) > 0
    assert book["bids"][0][0] < book["asks"][0][0]


@pytest.mark.integration
def test_xt_precision_contract_size() -> None:
    """XT quantities are integer contract counts, not coin amounts.

    ``qtyPrecision`` must therefore be 0 and ``contractSize`` must be exposed
    so callers can convert a coin amount into contracts.
    """
    sdk = nexrade.future_exchange("xt")
    precision = sdk.get_precision()
    assert "BTCUSDT" in precision
    btc = precision["BTCUSDT"]
    assert btc["qtyPrecision"] == 0
    assert btc["contractSize"] > 0
    assert btc["sizeMultiplier"] == btc["contractSize"]
    assert btc["pricePrecision"] > 0
    assert btc["minStepPrice"] > 0


@pytest.mark.integration
def test_xt_volume_is_coin_denominated() -> None:
    """XT reports volume in contracts; the SDK must scale it to base coin.

    The exchange identity is ``turnover == contracts * contractSize * price``,
    so unscaled contracts would overstate BTC volume by 10,000x. Verify the
    normalized base volume reconciles against the quote turnover.
    """
    sdk = nexrade.future_exchange("xt")
    candles = sdk.get_kline_normalize("BTCUSDT", "1h", limit=3)
    assert isinstance(candles, list) and len(candles) > 0
    for ts, o, high, low, close, base_vol, quote_vol, _trades in candles:
        if base_vol <= 0 or quote_vol <= 0:
            continue
        implied_price = quote_vol / base_vol
        mid = (high + low) / 2
        assert 0.95 < implied_price / mid < 1.05, (
            f"base volume not coin-denominated: implied {implied_price} vs mid {mid}"
        )


# ── 13. Bitrue futures SDK ──────────────────────────────────────────────


def test_bitrue_lazy_class_loading() -> None:
    from nexrade.sdk.future.bitrue import BitrueFutureSdk
    assert BitrueFutureSdk is not None


def test_bitrue_factory() -> None:
    sdk = nexrade.future_exchange("bitrue")
    assert type(sdk).__name__ == "BitrueFutureSdk"
    assert sdk.exchange == "bitrue"
    assert sdk.market_type == "FUTURE"


def test_bitrue_registry_entry() -> None:
    from nexrade.sdk.future.nexrade import _REGISTRY
    module_path, class_name = _REGISTRY["bitrue"]
    assert module_path == "nexrade.sdk.future.bitrue"
    assert class_name == "BitrueFutureSdk"


def test_bitrue_aggregator_listing(futures_bitrue: nexrade.Futures) -> None:
    assert "bitrue" in futures_bitrue.list()


def test_bitrue_aggregator_has(futures_bitrue: nexrade.Futures) -> None:
    assert futures_bitrue.has("bitrue") is True


def test_bitrue_symbol_reformat() -> None:
    """Bitrue contracts are ``E-BTC-USDT``; the mapping must round-trip.

    A wrong mapping is silent here - the exchange answers a bad contractName
    with ``{"code": "-1121"}`` rather than an HTTP error, so a broken symbol
    just looks like an empty market.
    """
    sdk = nexrade.future_exchange("bitrue")
    assert sdk.reformat_symbol("BTCUSDT") == "E-BTC-USDT"
    assert sdk.reformat_symbol("ETHUSDC") == "E-ETH-USDC"
    # Already native, and partially native, pass through.
    assert sdk.reformat_symbol("E-BTC-USDT") == "E-BTC-USDT"
    assert sdk.reformat_symbol("BTC-USDT") == "E-BTC-USDT"
    assert sdk.reformat_symbol("btcusdt") == "E-BTC-USDT"
    for symbol in ("BTCUSDT", "ETHUSDC", "1000PEPEUSDT"):
        once = sdk.reformat_symbol(symbol)
        assert sdk.reformat_symbol(once) == once, symbol
    assert sdk.reformat_symbol("") == ""
    assert sdk.reformat_symbol(None) is None


def test_bitrue_canonical_symbol_strips_contract_prefix() -> None:
    """``E-BTC-USDT`` -> ``BTCUSDT``, NOT ``EBTCUSDT``.

    ``clean_symbol`` alone would fold the ``E-`` contract-type prefix into the
    symbol and yield ``EBTCUSDT``, which no other exchange would match - so
    cross-exchange lookups would silently miss every Bitrue symbol.
    """
    sdk = nexrade.future_exchange("bitrue")
    assert sdk.canonical_symbol("E-BTC-USDT") == "BTCUSDT"
    assert sdk.canonical_symbol("E-1000PEPE-USDT") == "1000PEPEUSDT"
    assert sdk.canonical_symbol("H-HT-USDT") == "HTUSDT"
    assert sdk.clean_symbol("E-BTC-USDT") == "EBTCUSDT"  # the trap being avoided


def test_bitrue_is_success_rejects_own_sentinels() -> None:
    """``is_success`` must reject ``error_message``/``skip_message``.

    Bitrue's public reads are envelope-less (a bare dict of bids/asks is a
    success), so ``is_success`` needs a permissive bare-dict fallback. That
    fallback originally also accepted the SDK's own ``{'msg': 'failed'}``
    sentinel as a success - which made ``modify_order`` report success after a
    failed cancel and would spin the position-lifecycle loops forever on a
    dead order.
    """
    sdk = nexrade.future_exchange("bitrue")
    assert sdk.is_success(sdk.error_message) is False
    assert sdk.is_success(sdk.skip_message) is False
    assert sdk.is_success({'msg': 'anything'}) is False
    # Genuine payloads must still pass.
    assert sdk.is_success({'code': '0', 'data': []}) is True
    assert sdk.is_success([{'symbol': 'E-BTC-USDT'}]) is True
    assert sdk.is_success({'bids': [[1, 2]], 'asks': [[3, 4]]}) is True
    # Documented error shapes must fail.
    assert sdk.is_success({'code': '-1121', 'msg': 'Invalid contract'}) is False
    assert sdk.is_success({'succ': False, 'code': '-1002'}) is False
    assert sdk.is_success(None) is False


def test_bitrue_hourly_timeframe_uses_60min() -> None:
    """``1h`` must map to ``60min``, not ``1h``.

    Both Bitrue's docs and its own Python SDK document ``1h``, but the live
    endpoint answers that with HTTP 200 and a zero-length body on every
    contract - so an SDK trusting the docs would return no hourly candles at
    all, silently.
    """
    from nexrade.sdk.future.bitrue import _TIMEFRAME_MAP
    assert _TIMEFRAME_MAP['1h'] == '60min'


def test_bitrue_is_one_way_only() -> None:
    """``is_hedge_mode`` is a fixed trait: Bitrue has no position-mode switch.

    Orders carry ``open=OPEN/CLOSE`` and there is no positionSide parameter
    anywhere in the 20-endpoint API, so a caller cannot opt into hedging.
    """
    sdk = nexrade.future_exchange("bitrue")
    assert sdk.is_hedge_mode is False
    from nexrade.sdk.future.bitrue import BitrueFutureSdk
    ignored = BitrueFutureSdk({'enable_cache': False, 'is_hedge_mode': True})
    assert ignored.is_hedge_mode is False


def test_bitrue_place_order_payload() -> None:
    """Reduce-only rides on ``open=CLOSE``; size is an integer contract count.

    Bitrue has no reduceOnly flag and rejects a fractional ``volume``, so both
    conversions happen in ``place_order``. ``is_hedge`` is accepted for
    signature parity and must not alter the payload.
    """
    from nexrade.sdk.future.bitrue import BitrueFutureSdk
    import inspect

    sdk = BitrueFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert 'is_hedge' in inspect.signature(sdk.place_order).parameters

    sent = []
    sdk.session_auth.place_order = lambda p: sent.append(p) or {
        'code': '0', 'data': {'orderId': 1}}

    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False, clientOid='A')
    assert sent[-1]['contractName'] == 'E-BTC-USDT'
    assert sent[-1]['open'] == 'OPEN'
    assert sent[-1]['side'] == 'BUY'
    assert sent[-1]['positionType'] == 1

    sdk.place_order('BTCUSDT', 5, 60000, 'SELL', True, clientOid='A')
    assert sent[-1]['open'] == 'CLOSE'   # reduce-only marker

    # Fractional sizes truncate: Bitrue rejects a non-integer volume.
    sdk.place_order('BTCUSDT', 5.99, 60000, 'BUY', False, clientOid='A')
    assert sent[-1]['volume'] == '5'

    # Market orders must omit price entirely and never be POST_ONLY.
    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False,
                    orderType='market', force='post_only', clientOid='A')
    assert 'price' not in sent[-1] and sent[-1]['type'] == 'MARKET'

    # isolated -> positionType 2
    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False,
                    marginMode='isolated', clientOid='A')
    assert sent[-1]['positionType'] == 2

    # is_hedge must be inert.
    sent.clear()
    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False, clientOid='A', is_hedge=True)
    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False, clientOid='A', is_hedge=False)
    assert sent[0] == sent[1]


def test_bitrue_signature_matches_documented_example() -> None:
    """Reproduce the exact signature from Bitrue's own docs.

    Payload is ``ts + METHOD + path[?query] + body``. Bitrue futures signs
    completely differently from Bitrue *spot* (which is Binance-style
    ``X-MBX-APIKEY`` over a urlencoded query), so this pins the futures scheme.
    """
    import hashlib
    import hmac
    from nexrade.api.bitrue import BitrueFutureApi

    secret = "902ae3cb34ecee2779aa4d3e1d226686"
    body = '{"symbol":"BTCUSDT","price":"9300","volume":"1","side":"BUY","type":"LIMIT"}'
    payload = f"1588591856950POST/sapi/v1/order/test{body}"
    expected = "c50d0a74bb9427a9a03933d0eded03af9bf50115dc5b706882a4fcf07a26b761"
    assert hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest() == expected

    api = BitrueFutureApi("k", secret, None)
    api._timestamp = lambda: 1588591856950
    # POST signs the body, no query string.
    headers, query, sent_body = api._sign('POST', '/fapi/v2/order',
                                          {'contractName': 'E-BTC-USDT'})
    assert query == '' and sent_body == '{"contractName":"E-BTC-USDT"}'
    assert headers['X-CH-SIGN'] == hmac.new(
        secret.encode(),
        f"1588591856950POST/fapi/v2/order{sent_body}".encode(),
        hashlib.sha256).hexdigest()
    assert set(headers) >= {'X-CH-APIKEY', 'X-CH-TS', 'X-CH-SIGN'}

    # GET signs the query string, no body.
    headers, query, sent_body = api._sign('GET', '/fapi/v2/order',
                                          {'contractName': 'E-BTC-USDT', 'orderId': '1'})
    assert sent_body == '' and query == 'contractName=E-BTC-USDT&orderId=1'
    assert headers['X-CH-SIGN'] == hmac.new(
        secret.encode(),
        f"1588591856950GET/fapi/v2/order?{query}".encode(),
        hashlib.sha256).hexdigest()

    # None values must be dropped, never sent as the string "None".
    _, query, _ = api._sign('GET', '/fapi/v2/order',
                            {'contractName': 'E-BTC-USDT', 'orderId': None})
    assert query == 'contractName=E-BTC-USDT'


def test_bitrue_positions_come_from_account_payload() -> None:
    """Bitrue has no positions endpoint - they nest inside ``/fapi/v2/account``.

    Shape is ``data.account[] -> positionVos[] -> positions[]`` with the
    contract name on the parent, and ``volume`` as an unsigned contract count
    whose direction lives in ``side``.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.bitrue import BitrueFutureSdk

    sdk = BitrueFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk._multipliers = {'E-BTC-USDT': 0.0001, 'E-TRX-USDT': 100.0}
    sdk.my_position = MagicMock(return_value={'code': '0', 'data': {'account': [
        {'marginCoin': 'USDT', 'positionVos': []},                    # no positions
        {'marginCoin': 'USDT', 'positionVos': [
            {'contractName': 'E-BTC-USDT', 'positions': [
                {'positionType': 1, 'side': 'BUY', 'volume': 30,
                 'avgPrice': 26017.69, 'leverageLevel': 50,
                 'unRealizedAmount': 12.5, 'positionBalance': 78.05,
                 'indexPrice': 26017.69}]},
            {'contractName': 'E-TRX-USDT', 'positions': [
                {'positionType': 2, 'side': 'SELL', 'volume': 5,
                 'avgPrice': 0.32, 'leverageLevel': 10}]}]}]}})

    out = sdk.my_position_normalize()
    assert len(out) == 2
    by_symbol = {r['symbol']: r for r in out}
    btc = by_symbol['BTCUSDT']
    trx = by_symbol['TRXUSDT']
    assert btc['side'] == 'long' and trx['side'] == 'short'
    assert btc['marginMode'] == 'cross' and trx['marginMode'] == 'isolated'
    # Contracts -> coin amount via the contract multiplier.
    assert abs(btc['contracts'] - 30 * 0.0001) < 1e-12
    assert abs(trx['contracts'] - 5 * 100.0) < 1e-9


def test_bitrue_public_methods_never_raise() -> None:
    """Every public method returns a sentinel rather than raising.

    Bots call these in tight loops, so an exception becomes a hang. Uses a
    deliberately invalid contract plus fake credentials to force the failure
    paths.
    """
    from nexrade.sdk.future.bitrue import BitrueFutureSdk

    sdk = BitrueFutureSdk({'enable_cache': False, 'debug': True,
                           'is_show_error': False,
                           'api_key': 'FAKE', 'secret': 'FAKE'})
    assert sdk.get_price('NOSUCHCOINUSDT') == 0
    assert sdk.get_orderbook_normalize('NOSUCHCOINUSDT') == sdk.error_message
    assert sdk.get_kline_normalize('BTCUSDT', '7m') == sdk.error_message
    assert sdk.my_position_normalize() == []
    assert sdk.get_market_trades_normalize('BTCUSDT') == []
    # get_order with neither id must not raise.
    assert sdk.get_order('BTCUSDT') == sdk.error_message
    # A failed cancel must NOT be reported as a successful modify.
    assert sdk.modify_order('BTCUSDT', 1, 1, orderId='1') == sdk.error_message


def test_bitrue_cache_keys_never_contain_api_key() -> None:
    """No cache key may embed the raw ``api_key``.

    Anyone with ``redis-cli`` access to a shared instance would otherwise read
    it in plaintext. Account-scoped ids must use the ``_user_key`` sha256
    fingerprint, and the middle component must be ``_cache_key()``.
    """
    from nexrade.sdk.future.bitrue import BitrueFutureSdk

    api_key = 'SUPERSECRET_APIKEY_9999'
    seen = []

    class SpyCache:
        MY_POSITION = 'MY_POSITION'
        ORDERBOOK = 'ORDERBOOK'
        BEST_PRICE = 'BEST_PRICE'
        MARKET_TRADES = 'MARKET_TRADES'
        PENDING_ORDERS = 'PENDING_ORDERS'
        ORDER_DETAIL = 'ORDER_DETAIL'
        SYMBOL_DETAILS = 'SYMBOL_DETAILS'
        TICKER = 'TICKER'
        WALLET = 'WALLET'
        HISTORICAL_POSITION = 'HISTORICAL_POSITION'

        def get_data(self, name, scope, ident):
            seen.append((name, scope, ident))
            return None

        def save_data(self, name, scope, ident, value, ttl):
            seen.append((name, scope, ident))

    sdk = BitrueFutureSdk({'enable_cache': False, 'debug': True,
                           'is_show_error': False,
                           'api_key': api_key, 'secret': 'S'})
    sdk.redis_cache = SpyCache()
    sdk.my_position(delay=5)
    sdk.get_account_wallet(delay=5)
    sdk.get_pending_orders('BTCUSDT', delay=5)
    sdk.get_order('BTCUSDT', orderId='42', delay=5)
    sdk.get_market_trades('BTCUSDT', delay=5)
    sdk.get_historical_position('BTCUSDT', delay=5)

    assert seen, "no cache operations were recorded"
    assert not [c for c in seen if api_key in str(c)], "api_key leaked into a cache key"
    assert all(scope == 'bitrue-FUTURE' for _, scope, _ in seen)
    fingerprint = sdk._user_key()
    assert fingerprint != api_key
    for name, _, ident in seen:
        assert str(ident).startswith(fingerprint), (name, ident)


@pytest.mark.integration
def test_bitrue_get_price_btc() -> None:
    """Both sides return a sane price.

    bid and ask are NOT compared across the two calls: each ``get_price`` is
    its own orderbook snapshot, so on a moving market a later bid can exceed
    an earlier ask without anything being wrong. The within-snapshot
    invariant is asserted from a single orderbook read instead, and
    ``get_price`` already returns 0 if one snapshot is internally crossed.
    """
    sdk = nexrade.future_exchange("bitrue")
    ask = sdk.get_price("BTCUSDT", True)
    bid = sdk.get_price("BTCUSDT", False)
    if not ask or not bid:
        # 0 is the documented sentinel; Bitrue's CDN transiently 403s an IP
        # that has been sweeping hard. That is the SDK degrading correctly,
        # not a defect, so don't fail the suite on it.
        pytest.skip("bitrue returned the 0 sentinel (transient block/timeout)")
    # Same ballpark - guards a bid/ask mix-up without racing the market.
    assert 0.99 < bid / ask < 1.01

    book = sdk.get_orderbook_normalize("BTCUSDT", 1)
    if not isinstance(book, dict) or not book.get("bids") or not book.get("asks"):
        pytest.skip("bitrue orderbook unavailable (transient block)")
    assert book["bids"][0][0] <= book["asks"][0][0]


@pytest.mark.integration
def test_bitrue_precision_contract_size() -> None:
    """Precision is keyed by canonical symbol and exposes the contract size."""
    sdk = nexrade.future_exchange("bitrue")
    precision = sdk.get_precision()
    if not precision:
        pytest.skip("bitrue contracts unavailable (transient block)")
    assert "BTCUSDT" in precision
    assert "EBTCUSDT" not in precision  # prefix must not leak into the key
    btc = precision["BTCUSDT"]
    assert btc["nativeSymbol"] == "E-BTC-USDT"
    assert btc["qtyPrecision"] == 0          # volume is an integer contract count
    assert btc["minStepQty"] == 1.0
    assert btc["contractSize"] > 0
    assert btc["sizeMultiplier"] == btc["contractSize"]
    assert btc["pricePrecision"] > 0


@pytest.mark.integration
def test_bitrue_hourly_klines_have_data() -> None:
    """The ``1h`` -> ``60min`` mapping must actually yield hourly candles."""
    sdk = nexrade.future_exchange("bitrue")
    candles = sdk.get_kline_normalize("BTCUSDT", "1h", limit=3)
    assert isinstance(candles, list) and len(candles) >= 2, candles
    assert (candles[1][0] - candles[0][0]) == 3_600_000


@pytest.mark.integration
def test_bitrue_volume_is_coin_denominated() -> None:
    """Bitrue reports volume in contracts; the SDK must scale it to base coin.

    Live identity: ``amount == vol * price`` in contract terms, so real quote
    volume is ``amount * multiplier``. Unscaled, BTC volume would be 10,000x
    too large and cross-exchange comparisons would be meaningless.
    """
    sdk = nexrade.future_exchange("bitrue")
    candles = sdk.get_kline_normalize("BTCUSDT", "1m", limit=5)
    assert isinstance(candles, list) and candles
    for _ts, _o, high, low, _close, base_vol, quote_vol, _trades in candles:
        if base_vol <= 0 or quote_vol <= 0:
            continue
        implied_price = quote_vol / base_vol
        mid = (high + low) / 2
        assert 0.95 < implied_price / mid < 1.05, (
            f"volume not coin-denominated: implied {implied_price} vs mid {mid}"
        )


@pytest.mark.integration
# test_bitrue_ticker_normalize_reconciles removed 2026-10-26: Bitrue futures
# declares get_tickers/get_tickers_normalize unsupported (no bulk endpoint;
# the per-contract fan-out tripped the CDN into {'msg': 'failed'} / 403
# blocks). Guards live on in sdk/future/bitrue.py's EXCHANGE_INFO comment.




# ── 13.5. WEEX futures SDK ─────────────────────────────────────────────
#
# Migrated from v2 to v3. WEEX withdrew the whole v2 service — every
# /capi/v2/... route answers {"code": "40018", "msg": "The v2 service has
# been discontinued."} — so the SDK now speaks v3 exclusively.
#
# Live-verified differences that shaped the rewrite (all probed against
# api-contract.weex.com):
#   - **Signature.** The pre-image is ``timestamp + METHOD + requestPath +
#     "?" + queryString + body`` where ``requestPath`` already carries its
#     leading slash. The v2 client built ``timestamp + METHOD + "/" + path``
#     from a path that also started with "/", producing a DOUBLE slash, and
#     it omitted the query string entirely. Every signed call would have been
#     rejected once credentials exist.
#   - **Symbols.** v3 uses plain uppercase ``BTCUSDT``. The lowercase
#     ``cmt_``-prefixed form was v2-only; v3 answers -1121 for it.
#   - **Depth limit** is an enum of exactly ``15`` and ``200`` (v2 allowed
#     only 15). 20/50/100 are -1142.
#   - **Kline intervals** are an enum of exactly 1m/5m/15m/30m/1h/4h/12h/
#     1d/1w. The v2 SDK advertised 15 of them; 6 returned -1142.
#   - **Klines take no time window** on /market/klines — the v2 SDK passed
#     ``start``/``end``, which were silently ignored, so every "windowed"
#     read quietly returned recent bars. Only /market/historyKlines has a
#     window, and it requires startTime+endTime TOGETHER (-1128) despite the
#     docs marking both optional, and rejects a future endTime (-1142).
#   - **positionSide is mandatory** on every order and is independent of
#     ``side`` (closing a long is side=SELL + positionSide=LONG). v2 had no
#     such field, which is why the old SDK hardcoded one-way mode.
#   - **Quantity precision is NEGATIVE on 378 of 1036 contracts** — WEEX
#     spells a whole-unit step as a negative exponent (DOGEUSDT is -2, i.e.
#     multiples of 100).
#   - There is **no modify-order route and no closed-position route** in v3.
#   - Batch/cancel routes answer with a bare ``success`` flag, not a
#     ``code``/``msg`` envelope.


def test_weex_lazy_class_loading() -> None:
    from nexrade.sdk.future.weex import WeexFutureSdk
    assert WeexFutureSdk is not None


def test_weex_factory() -> None:
    sdk = nexrade.future_exchange("weex")
    assert type(sdk).__name__ == "WeexFutureSdk"
    assert sdk.exchange == "weex"
    assert sdk.market_type == "FUTURE"


def test_weex_registry_entry() -> None:
    from nexrade.sdk.future.nexrade import _REGISTRY
    module_path, class_name = _REGISTRY["weex"]
    assert module_path == "nexrade.sdk.future.weex"
    assert class_name == "WeexFutureSdk"


def test_weex_aggregator_listing(futures_weex: nexrade.Futures) -> None:
    assert "weex" in futures_weex.list()


def test_weex_aggregator_has(futures_weex: nexrade.Futures) -> None:
    assert futures_weex.has("weex") is True


def test_weex_api_client_lives_under_v3() -> None:
    """The futures client moved to the v3 package alongside spot.

    ``nexrade/api/weex/v2/`` is gone — the venue withdrew it — so the SDK's
    ``from nexrade.api.weex import WeexFutureApi`` must resolve to the v3
    module. A stale v2 import would surface as an ImportError at SDK
    construction, not at import time, because the aggregator lazy-loads.
    """
    from nexrade.api.weex import WeexFutureApi
    assert WeexFutureApi.__module__ == "nexrade.api.weex.v3.future"
    import nexrade.api.weex as pkg
    assert not hasattr(pkg, "v2")


def test_weex_signature_preimage_format() -> None:
    """The ACCESS-SIGN pre-image must be ``ts + METHOD + path + ?qs + body``.

    Regression for the v2 client, which emitted a double slash (the path
    already started with "/" and the template added another) and never
    included the query string. Both are silently wrong — the request still
    goes out, it just never authenticates.
    """
    import base64
    import hashlib
    import hmac
    from nexrade.api.weex import WeexFutureApi

    api = WeexFutureApi("key", "secret", "pass", timeout=5)

    def expected(ts, method, path, query="", body=""):
        payload = f"{ts}{method.upper()}{path}"
        if query:
            payload += f"?{query}"
        payload += body
        return base64.b64encode(
            hmac.new(b"secret", payload.encode(), hashlib.sha256).digest()
        ).decode()

    # GET with a query string — the docs' own depth example.
    assert api._sign("1591089508404", "GET", "/api/v3/market/depth",
                     "symbol=BTCUSDT&limit=20") == expected(
        "1591089508404", "GET", "/api/v3/market/depth",
        "symbol=BTCUSDT&limit=20")
    # POST with a JSON body and no query.
    body = '{"symbol":"BTCUSDT","side":"BUY"}'
    assert api._sign("1561022985382", "POST", "/capi/v3/order", "", body) == expected(
        "1561022985382", "POST", "/capi/v3/order", "", body)
    # Empty query -> no "?" appended.
    assert api._sign("1", "GET", "/capi/v3/account/balance") == expected(
        "1", "GET", "/capi/v3/account/balance")
    # The docs' literal pre-image, computed independently:
    #   '1591089508404GET/api/v3/market/depth?symbol=BTCUSDT&limit=20'
    ts, path, qs = "1591089508404", "/api/v3/market/depth", "symbol=BTCUSDT&limit=20"
    want = base64.b64encode(hmac.new(
        b"secret", f"{ts}GET{path}?{qs}".encode(), hashlib.sha256).digest()).decode()
    assert api._sign(ts, "GET", path, qs) == want


def test_weex_sign_request_sends_the_string_it_signed() -> None:
    """The query string must be encoded ONCE and reused.

    Signing one encoding while the HTTP client re-encodes the dict is a
    classic signature mismatch: any disagreement on ordering or escaping
    produces a request the server cannot verify. Both GET and DELETE must
    put the encoded query on the URL that is actually requested.
    """
    from nexrade.api.weex import WeexFutureApi

    api = WeexFutureApi("key", "secret", "pass", timeout=5)
    seen = {}

    class FakeResp:
        status_code = 200
        headers = {}
        text = "[]"

        def json(self):
            return []

    def fake_get(url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers") or {}
        return FakeResp()

    def fake_delete(url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers") or {}
        return FakeResp()

    api.session.get = fake_get
    api.session.delete = fake_delete

    api.sign_request("GET", "/capi/v3/openOrders", {"symbol": "BTCUSDT", "limit": 50})
    assert seen["url"].endswith("/capi/v3/openOrders?symbol=BTCUSDT&limit=50"), seen["url"]
    # The signature must cover that exact query.
    import base64, hashlib, hmac
    ts = seen["headers"]["ACCESS-TIMESTAMP"]
    want = base64.b64encode(hmac.new(
        b"secret", f"{ts}GET/capi/v3/openOrders?symbol=BTCUSDT&limit=50".encode(),
        hashlib.sha256).digest()).decode()
    assert seen["headers"]["ACCESS-SIGN"] == want

    # DELETE uses the same query-string transport (cancel takes ?orderId=).
    api.sign_request("DELETE", "/capi/v3/order", {"orderId": "702345678901234567"})
    assert seen["url"].endswith("?orderId=702345678901234567"), seen["url"]

    # None values are dropped so "?symbol=None" is never sent.
    api.sign_request("GET", "/capi/v3/openOrders", {"symbol": None, "limit": 5})
    assert seen["url"].endswith("?limit=5"), seen["url"]


def test_weex_hedge_mode_is_configurable_not_constant() -> None:
    """v3 supports BOTH position modes; the v2 SDK hardcoded one-way.

    v2 had no ``positionSide`` anywhere, so one-way was the only possible
    mode. v3 has ``separatedType`` (COMBINED / SEPARATED) on
    POST /capi/v3/account/marginType, so the flag is now genuinely
    configurable. Default stays False (COMBINED is the venue default).

    ``is_hedge`` stays a NAMED sink on ``place_order`` rather than a
    **kwargs catch-all: place_order forwards leftover kwargs into the
    signed request body, so an exchange-agnostic caller passing
    is_hedge=True would otherwise ship a nexrade-local flag on the wire.
    """
    import inspect
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    assert sdk.is_hedge_mode is False
    separated = WeexFutureSdk({"enable_cache": False, "is_hedge_mode": True})
    assert separated.is_hedge_mode is True
    assert "is_hedge" in inspect.signature(sdk.place_order).parameters

    sent = {}

    def fake_place_order(params):
        sent["params"] = params
        return {"orderId": "1", "success": True}

    sdk.session_auth.place_order = fake_place_order
    result = sdk.place_order("BTCUSDT", 1, 64000, "buy", False, is_hedge=True)
    assert sdk.is_success(result), result
    assert "is_hedge" not in sent["params"], sent["params"]
    # Legit v3 extras ride along untouched — the raw escape hatch now
    # forwards REAL v3 field names, which the v2 body could not accept.
    sdk.place_order("BTCUSDT", 1, 64000, "buy", False, tpTriggerPrice="70000")
    assert sent["params"].get("tpTriggerPrice") == "70000", sent["params"]


def test_weex_place_order_builds_the_v3_body() -> None:
    """side and positionSide are independent, BOTH required, on every order.

    Closing keeps the leg it closes, so the four combinations are:

        open  / buy  LONG  -> side=BUY,  positionSide=LONG,  reduceOnly=False
        close / sell LONG  -> side=SELL, positionSide=LONG,  reduceOnly=True
        open  / sell SHORT -> side=SELL, positionSide=SHORT, reduceOnly=False
        close / buy  SHORT -> side=BUY,  positionSide=SHORT, reduceOnly=True
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False, "error_waiting": 0})
    sent = {}

    def fake_place_order(params):
        sent.update(params)
        return {"orderId": "1", "success": True}

    sdk.session_auth.place_order = fake_place_order

    cases = [
        ("buy",  False, "BUY",  "LONG",  False),
        ("sell", True,  "SELL", "LONG",  True),
        ("sell", False, "SELL", "SHORT", False),
        ("buy",  True,  "BUY",  "SHORT", True),
    ]
    for side, reduce, want_side, want_pos, want_reduce in cases:
        sent.clear()
        sdk.place_order("BTCUSDT", 0.001, 64000, side, reduce)
        assert sent["side"] == want_side, (side, reduce, sent)
        assert sent["positionSide"] == want_pos, (side, reduce, sent)
        assert sent["reduceOnly"] is want_reduce, (side, reduce, sent)
        assert sent["type"] == "LIMIT", sent
        assert sent["symbol"] == "BTCUSDT", sent
        assert sent["quantity"] == "0.001", sent
        assert sent["price"] == "64000", sent

    # timeInForce is a LIMIT-only field: the docs mark it conditional and
    # sending it with type=MARKET is an invalid combination (-1128).
    sent.clear()
    sdk.place_order("BTCUSDT", 0.001, 64000, "buy", False, orderType="market")
    assert sent["type"] == "MARKET", sent
    assert "timeInForce" not in sent, sent
    assert "price" not in sent, sent

    # force maps onto the enum; post-only is a VALUE, not a separate flag.
    for force, want in (("post_only", "POST_ONLY"), ("gtc", "GTC"),
                        ("ioc", "IOC"), ("fok", "FOK")):
        sent.clear()
        sdk.place_order("BTCUSDT", 0.001, 64000, "buy", False, force=force)
        assert sent["timeInForce"] == want, (force, sent)

    # An unusable side must not be signed onto the wire. It comes back as an
    # error_message rather than a skip: an out-of-range side is a caller bug,
    # and letting it through would ask the venue for a BUY/SELL that v3 does
    # not accept on any order.
    sent.clear()
    assert sdk.place_order("BTCUSDT", 1, 1, "sideways", False) == sdk.error_message
    assert not sent, sent


def test_weex_client_order_id_is_legal() -> None:
    """newClientOrderId is REQUIRED and constrained to ^[.A-Z:/a-z0-9_-]{1,36}$.

    Anything outside the charset or over 36 chars is -1142, so both the
    generated id and a caller-supplied one are sanitised and truncated.
    """
    import re
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    sent = {}
    sdk.session_auth.place_order = lambda p: (sent.update(p),
                                              {"orderId": "1", "success": True})[1]

    legal = re.compile(r"^[.A-Z:/a-z0-9_-]{1,36}$")

    # Generated (clientOid omitted).
    sdk.place_order("BTCUSDT", 1, 1, "buy", False)
    assert legal.match(sent["newClientOrderId"]), sent["newClientOrderId"]

    # A caller-supplied id is sanitised, not trusted.
    sdk.place_order("BTCUSDT", 1, 1, "buy", False,
                    clientOid="bad id with spaces!!" + "x" * 60)
    oid = sent["newClientOrderId"]
    assert legal.match(oid), oid
    assert len(oid) <= 36, oid


def test_weex_reformat_symbol_is_plain_uppercase() -> None:
    """v3 symbols are plain uppercase — the ``cmt_`` prefix is gone.

    A wrong mapping is silent: v3 answers -1121 for ``cmt_btcusdt`` rather
    than an HTTP error, so a broken symbol just looks like an empty market.
    """
    sdk = nexrade.future_exchange("weex")
    assert sdk.reformat_symbol("BTCUSDT") == "BTCUSDT"
    assert sdk.reformat_symbol("btcusdt") == "BTCUSDT"
    assert sdk.reformat_symbol("BTC-USDT") == "BTCUSDT"
    assert sdk.reformat_symbol("BTC_USDT") == "BTCUSDT"
    # Falsy input passes through so symbol=None keeps meaning "all symbols".
    assert sdk.reformat_symbol("") == ""
    assert sdk.reformat_symbol(None) is None


def test_weex_timeframe_map_only_advertises_real_intervals() -> None:
    """v3 takes an interval ENUM; the v2 map advertised 15 of them.

    2h, 3m, 6h, 8h, 3d and 1M were all mapped to themselves and shipped to
    the API, which answered -1142 for every one. They must now be rejected
    locally rather than turned into a silent error_message downstream.
    """
    from nexrade.sdk.future import weex as weex_mod

    assert set(weex_mod._TIMEFRAME_MAP) == {
        "1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "1w"}
    for bogus in ("3m", "2h", "6h", "8h", "3d", "1M"):
        assert bogus not in weex_mod._TIMEFRAME_MAP, bogus

    sdk = nexrade.future_exchange("weex")
    assert sdk.get_kline_normalize("BTCUSDT", bogus := "3m", limit=10) == sdk.error_message
    assert sdk.get_kline_normalize("BTCUSDT", "1M", limit=10) == sdk.error_message


def test_weex_orderbook_limit_snaps_to_15_or_200() -> None:
    """v3 depth limit is an enum of exactly 15 and 200.

    v2 allowed only 15; v3 adds 200. Caller-supplied values in between
    (20, 50, 100) are -1142, so the SDK snaps down to 15 for small asks and
    up to 200 otherwise, then truncates the normalized book back down to
    what was actually requested.
    """
    from nexrade.sdk.future.weex import _depth_limit

    assert _depth_limit(1) == 15
    assert _depth_limit(15) == 15
    assert _depth_limit(16) == 200
    assert _depth_limit(20) == 200
    assert _depth_limit(100) == 200
    assert _depth_limit(None) == 15

    sdk = nexrade.future_exchange("weex")
    captured = {}

    def fake_get_orderbook(params):
        captured["limit"] = (params or {}).get("limit")
        return {"bids": [["64690.0", "1.0"]] * 200, "asks": [["64700.0", "1.0"]] * 200}

    sdk.session_unauth.get_orderbook = fake_get_orderbook

    sdk.get_orderbook("BTCUSDT", limit=50)
    assert captured["limit"] == 200, captured
    sdk.get_orderbook("BTCUSDT", limit=5)
    assert captured["limit"] == 15, captured

    # Normalized output still honours the caller's requested depth even
    # though the wire limit had to snap up to 200.
    book = sdk.get_orderbook_normalize("BTCUSDT", limit=20)
    assert len(book["bids"]) == 20, len(book["bids"])
    assert len(book["asks"]) == 20, len(book["asks"])
    assert captured["limit"] == 200, captured


def test_weex_price_reads_the_book_ticker() -> None:
    """get_price/get_bid_ask read /market/ticker/bookTicker, not depth.

    Same weight (1) but a single price pair instead of a 15- or 200-level
    book, and it is the endpoint WEEX publishes top-of-book on. The
    repo-wide convention of reporting a locked/crossed book as unavailable
    still applies.
    """
    sdk = nexrade.future_exchange("weex")
    captured = {}

    def fake_book_ticker(params):
        captured["symbol"] = (params or {}).get("symbol")
        return [{"symbol": "BTCUSDT", "bidPrice": "64690.0", "askPrice": "64700.0"}]

    sdk.session_unauth.get_book_ticker = fake_book_ticker
    assert sdk.get_price("BTCUSDT") == 64700.0
    assert sdk.get_price("BTCUSDT", is_ask=False) == 64690.0
    assert sdk.get_bid_ask("BTCUSDT") == (64690.0, 64700.0)
    assert captured["symbol"] == "BTCUSDT", captured

    # Crossed book -> unavailable, not an ask below the bid.
    sdk.session_unauth.get_book_ticker = lambda p: [
        {"symbol": "BTCUSDT", "bidPrice": "64700.0", "askPrice": "64690.0"}]
    assert sdk.get_price("BTCUSDT") == 0
    assert sdk.get_bid_ask("BTCUSDT") == (0, 0)


def test_weex_is_success_decodes_every_v3_shape() -> None:
    """v3 has no single envelope, so is_success has to tell four apart.

    An explicit ``success`` flag wins (the trade routes report failure
    there, not in ``code``); otherwise ``code`` decides; otherwise there is
    nothing that could have failed. ``code`` is compared as a string
    because marginType/leverage acknowledge with the STRING "200" while
    errors are always negative ints.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})

    # Trade-route success flag.
    assert sdk.is_success({"orderId": "1", "success": True}) is True
    assert sdk.is_success({"orderId": "1", "success": False,
                           "errorCode": "-1121"}) is False
    # Envelope codes.
    assert sdk.is_success({"code": "200", "msg": "success"}) is True
    assert sdk.is_success({"code": 0, "msg": "ok"}) is True
    assert sdk.is_success({"code": -1142, "msg": "Parameter 'limit' is invalid."}) is False
    assert sdk.is_success({"code": -1044, "msg": "Invalid ACCESS_KEY."}) is False
    # Bare payloads with no envelope at all.
    assert sdk.is_success({"bids": [], "asks": [], "lastUpdateId": 1}) is True
    assert sdk.is_success({"orderId": 1, "status": "NEW", "symbol": "BTCUSDT"}) is True
    assert sdk.is_success({"assets": [], "symbols": []}) is True
    # Lists: a batch where any item failed fails the batch; a plain array
    # (open orders, trades) has no success key and passes through.
    assert sdk.is_success([{"orderId": "1", "success": True}]) is True
    assert sdk.is_success([{"orderId": "1", "success": True},
                           {"orderId": "2", "success": False}]) is False
    assert sdk.is_success([{"orderId": "1", "status": "NEW"}]) is True
    # Non-dict garbage is a failure, not a silent pass.
    assert sdk.is_success(None) is False
    assert sdk.is_success("nope") is False


def test_weex_cancels_use_v3_routes() -> None:
    """Cancels are DELETE on v3, and cancel-by-client-id renamed its key.

    v2 used POST /capi/v2/order/cancel_order and sent ``clientOrderId``.
    v3 is DELETE /capi/v3/order and the key is ``origClientOrderId``, so the
    old spelling is silently ignored and nothing gets cancelled.

    cancel_all_orders is also a single symbol-less call now — v2 had to
    loop the open-orders list per symbol because it insisted on one.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False, "error_waiting": 0})
    sent = {}

    sdk.session_auth.cancel_order = lambda p: (sent.update({"cancel": p}),
                                               {"orderId": "1", "success": True})[1]
    sdk.session_auth.cancel_all_open_orders = lambda p=None: (
        sent.update({"cancel_all": p}), [{"orderId": "1", "success": True}])[1]

    sdk.cancel_order("BTCUSDT", orderId="702345678901234567")
    assert sent["cancel"] == {"orderId": "702345678901234567"}, sent["cancel"]

    sent.clear()
    sdk.cancel_order("BTCUSDT", clientOid="mine-1")
    assert sent["cancel"] == {"origClientOrderId": "mine-1"}, sent["cancel"]
    assert "clientOrderId" not in sent["cancel"], sent["cancel"]

    # No id at all is a caller bug: error_message, and nothing signed.
    assert sdk.cancel_order("BTCUSDT") == sdk.error_message

    # Scoped cancel carries the symbol; the global one sends no symbol.
    sent.clear()
    sdk.cancel_orders("BTCUSDT")
    assert sent["cancel_all"] == {"symbol": "BTCUSDT"}, sent["cancel_all"]
    sent.clear()
    sdk.cancel_all_orders()
    assert sent["cancel_all"] == {}, sent["cancel_all"]


def test_weex_set_leverage_uses_v3_field_names() -> None:
    """v2 forced longLeverage+shortLeverage as a pair; v3 replaced them.

    Sending the v2 names to v3 is not an error — it is ignored, and the
    account silently stays at its previous leverage. So the new names are
    mandatory, not cosmetic.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    sent = {}
    sdk.session_auth.set_leverage = lambda p: (sent.update(p), {"symbol": "BTCUSDT"})[1]

    sdk.set_leverage("BTCUSDT", 20, marginMode="cross")
    assert sent["marginType"] == "CROSSED", sent
    assert sent["crossLeverage"] == "20", sent
    assert "longLeverage" not in sent and "shortLeverage" not in sent, sent

    sent.clear()
    sdk.set_leverage("BTCUSDT", 20, marginMode="isolated")
    assert sent["marginType"] == "ISOLATED", sent
    assert sent["isolatedLongLeverage"] == "20", sent
    assert sent["isolatedShortLeverage"] == "20", sent
    assert "crossLeverage" not in sent, sent


def test_weex_order_normalize_reads_the_flat_v3_object() -> None:
    """v3 orders are FLAT — the v2 normalizer required a ``data`` wrapper.

    GET /capi/v3/order, /openOrders and /order/history all return bare
    objects, so the old ``if not isinstance(data, dict): return None`` path
    rejected every real order and callers got None for orders that existed.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    flat = {"orderId": 702345678901234567, "avgPrice": "68990.5",
            "status": "FILLED", "executedQty": "0.01", "cumQuote": "689.905"}
    out = WeexFutureSdk.order_normalize(flat)
    assert out == {"orderId": 702345678901234567, "avgPrice": "68990.5",
                   "status": "FILLED"}

    # Still tolerant of a data-wrapped payload.
    wrapped = {"data": {"orderId": 9, "avg_price": "1.0", "state": "NEW"}}
    assert WeexFutureSdk.order_normalize(wrapped) == {
        "orderId": 9, "avgPrice": "1.0", "status": "NEW"}

    # Not an order.
    assert WeexFutureSdk.order_normalize({"bids": []}) is None
    assert WeexFutureSdk.order_normalize("x") is None


def test_orangex_order_normalize_reads_both_envelope_shapes() -> None:
    """OrangeX is Deribit-lineage: ``get_order_state`` returns
    ``{result: {order_id, order_state, ...}}`` while a place ack nests the
    order under ``result.order``. ``open_position_fill`` reads the first
    shape and ``close_position_fill`` the second, so the normalizer must
    accept both instead of returning None for a live order.
    """
    from nexrade.sdk.future.orangex import OrangexFutureSdk

    state = {"jsonrpc": "2.0", "result": {
        "order_id": "2382939", "order_state": "filled",
        "average_price": "50000.5", "price": "50000"}}
    assert OrangexFutureSdk.order_normalize(state) == {
        "orderId": "2382939", "avgPrice": "50000.5", "status": "filled"}

    ack = {"jsonrpc": "2.0", "result": {
        "order": {"order_id": "2382940", "order_state": "open"}}}
    assert OrangexFutureSdk.order_normalize(ack) == {
        "orderId": "2382940", "avgPrice": None, "status": "open"}

    # camelCase / stepped spellings from the sibling variants.
    assert OrangexFutureSdk.order_normalize({"result": {
        "orderId": "x", "avg_price": "1.5", "state": "open"}}) == {
            "orderId": "x", "avgPrice": "1.5", "status": "open"}

    # Not an order envelope.
    assert OrangexFutureSdk.order_normalize({"result": {"positions": []}}) is None
    assert OrangexFutureSdk.order_normalize({"error": {"code": 1}}) is None
    assert OrangexFutureSdk.order_normalize(None) is None


def test_weex_get_precision_survives_negative_quantity_precision() -> None:
    """378 of 1036 live contracts report a NEGATIVE quantityPrecision.

    WEEX spells a whole-unit step as a negative exponent — DOGEUSDT is -2,
    meaning quantity must be a multiple of 10**2 == 100 (confirmed against
    the tape: every recent DOGE print is a multiple of 100).

    The step therefore has to be ``10 ** -precision``. Routing it through
    ``common.format_decimal_price`` raises ValueError on a negative count,
    and the entry loop swallows ValueError — so 37% of the venue silently
    vanished from the precision map.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})

    def fake_exchange_info(params=None):
        return {"assets": [], "rateLimits": [], "symbols": [
            {"symbol": "BTCUSDT", "pricePrecision": 1, "quantityPrecision": 4,
             "minOrderSize": 0.0001, "maxOrderSize": 2000, "minLeverage": 1,
             "maxLeverage": 400, "contractVal": 0.0001, "contractType": "PERPETUAL"},
            {"symbol": "DOGEUSDT", "pricePrecision": 5, "quantityPrecision": -2,
             "minOrderSize": 100, "maxOrderSize": 600000000, "minLeverage": 1,
             "maxLeverage": 200, "contractVal": 100, "contractType": "PERPETUAL"},
            {"symbol": "1MBABYDOGEUSDT", "pricePrecision": 7, "quantityPrecision": -3,
             "minOrderSize": 1000, "maxOrderSize": 3000000000, "minLeverage": 1,
             "maxLeverage": 75, "contractVal": 1000, "contractType": "PERPETUAL"},
        ]}

    sdk.session_unauth.get_exchange_info = fake_exchange_info
    p = sdk.get_precision()

    # Nothing may be dropped.
    assert set(p) == {"BTCUSDT", "DOGEUSDT", "1MBABYDOGEUSDT"}, sorted(p)
    assert p["BTCUSDT"]["minStepQty"] == 0.0001, p["BTCUSDT"]
    assert p["DOGEUSDT"]["minStepQty"] == 100, p["DOGEUSDT"]
    assert p["1MBABYDOGEUSDT"]["minStepQty"] == 1000, p["1MBABYDOGEUSDT"]
    # Negative precision is preserved, not normalised away.
    assert p["DOGEUSDT"]["qtyPrecision"] == -2, p["DOGEUSDT"]
    # exchangeInfo states no notional floor, so mintradeUSDT is 0 and the
    # base-asset minimum is the field to gate on.
    assert p["DOGEUSDT"]["mintradeUSDT"] == 0, p["DOGEUSDT"]
    assert p["DOGEUSDT"]["mintradingQty"] == 100, p["DOGEUSDT"]

    # Single-symbol lookups still work, including separator spellings.
    assert "DOGEUSDT" in sdk.get_precision("doge-usdt")


def test_weex_kline_window_uses_history_klines_and_pages() -> None:
    """A time window can only be honoured by /market/historyKlines.

    v3's /market/klines accepts no startTime/endTime/cursor at all — the
    v2 SDK passed ``start``/``end`` there and they were silently ignored, so
    every windowed read quietly returned recent bars. historyKlines is the
    only route with a window, and it has three traps:

      - ``startTime`` and ``endTime`` must be sent TOGETHER (-1128), even
        though the docs mark both optional. A half-specified window has to
        be completed by the SDK, not shipped.
      - ``endTime`` must not be in the future (-1142).
      - ``limit`` maxes at 100 per page, so a wide window needs paging.

    It also answers newest-first, the opposite of the un-windowed route, so
    the result must come back ascending.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    calls = []

    # No window -> exactly one cheap /market/klines call.
    def fake_kline(params):
        calls.append(("klines", dict(params)))
        return [[1_700_000_000_000, "1", "1", "1", "1", "1", 2, "1", 1, "0", "0"]]

    sdk.session_unauth.get_kline = fake_kline
    sdk.get_kline_normalize("BTCUSDT", "1m", limit=10)
    assert [c[0] for c in calls] == ["klines"], calls
    assert calls[0][1]["limit"] == 10, calls

    # Window -> historyKlines, start and end always sent together.
    calls.clear()

    def fake_history(params):
        calls.append(("history", dict(params)))
        # Answer newest-first, 3 rows per page, and stop after 2 pages.
        page = [[1_700_000_000_000 + i * 60_000, "1", "1", "1", "1", "1",
                 0, "1", 1, "0", "0"] for i in range(2, -1, -1)]
        return page if len(calls) < 2 else page[:1]

    sdk.session_unauth.get_history_klines = fake_history
    out = sdk.get_kline_normalize("BTCUSDT", "1m",
                                  start_time=1_699_999_000_000,
                                  end_time=1_700_000_300_000, limit=100)
    assert calls and all(c[0] == "history" for c in calls), calls
    for c in calls:
        assert "startTime" in c[1] and "endTime" in c[1], c[1]
    # Ascending, deduped, inside the window.
    assert out == sorted(out, key=lambda b: b[0]), out
    assert len({b[0] for b in out}) == len(out), out
    assert all(1_699_999_000_000 <= b[0] <= 1_700_000_300_000 for b in out), out

    # endTime alone is completed with a startTime rather than shipped half
    # specified.
    calls.clear()
    sdk.get_kline_normalize("BTCUSDT", "5m", end_time=1_700_000_000_000, limit=10)
    assert calls and "startTime" in calls[0][1] and "endTime" in calls[0][1], calls

    # A future endTime is clamped to now, not rejected.
    calls.clear()
    sdk.get_kline_normalize("BTCUSDT", "5m", end_time=4_102_444_800_000, limit=10)
    assert calls and calls[0][1]["endTime"] < 4_102_444_800_000, calls


def test_weex_modify_order_is_cancel_then_replace() -> None:
    """v3 has no modify route — the v2 ``amend_order`` call is gone.

    There is no PUT /capi/v3/order, so a modification has to be
    cancel-then-replace. That is a real behavioural change, not a shim: the
    replacement loses queue priority and gets a new order id.

    The original is read back first so the replacement keeps its side,
    positionSide and reduceOnly — replacing an order whose direction is
    unknown would risk flipping the position.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False, "error_waiting": 0})
    seq = []

    sdk.session_auth.get_order = lambda p: {
        "orderId": "111", "side": "SELL", "positionSide": "LONG",
        "reduceOnly": True, "type": "LIMIT", "timeInForce": "GTC",
        "status": "NEW", "price": "64000"}
    sdk.session_auth.cancel_order = lambda p: (seq.append(("cancel", dict(p))),
                                               {"orderId": "111", "success": True})[1]

    def fake_place(params):
        seq.append(("place", dict(params)))
        return {"orderId": "222", "success": True}

    sdk.session_auth.place_order = fake_place

    out = sdk.modify_order("BTCUSDT", 64500, 0.002, orderId="111")
    assert [s[0] for s in seq] == ["cancel", "place"], seq
    assert seq[1][1]["side"] == "SELL", seq[1][1]
    assert seq[1][1]["positionSide"] == "LONG", seq[1][1]
    assert seq[1][1]["reduceOnly"] is True, seq[1][1]
    assert seq[1][1]["price"] == "64500", seq[1][1]
    assert sdk._extract_order_id(out) == "222", out

    # An order that is already terminal has nothing live to replace.
    sdk.session_auth.get_order = lambda p: {
        "orderId": "111", "side": "SELL", "positionSide": "LONG",
        "status": "FILLED"}
    seq.clear()
    assert sdk.modify_order("BTCUSDT", 64500, 0.002, orderId="111") == sdk.skip_message
    assert seq == [], seq

    # An unreadable original must not be replaced blind.
    sdk.session_auth.get_order = lambda p: {"code": -1044, "msg": "Invalid ACCESS_KEY."}
    assert sdk.modify_order("BTCUSDT", 64500, 0.002, orderId="111") == sdk.skip_message


def test_weex_historical_position_falls_back_to_user_trades() -> None:
    """v3 has no closed-position route; ``/userTrades`` carries realisedPnl.

    v2's ``/capi/v2/account/close_position`` went away with the rest of v2
    and nothing replaced it. The closest live equivalent is the fills feed,
    where every row carries ``realizedPnl`` alongside symbol, leg and time.
    The symbol/start/end/limit filters still have to be forwarded so the
    method signature stays usable.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    sent = {}
    sdk.session_auth.get_user_trades = lambda p=None: (
        sent.update(p or {}), [{"id": 1, "symbol": "BTCUSDT", "realizedPnl": "1.5",
                                "side": "SELL", "positionSide": "LONG"}])[1]
    def _gone(p=None):
        raise AssertionError("v2 /account/close_position route must be gone")

    sdk.session_auth.get_close_pnl = _gone

    out = sdk.get_historical_position("BTCUSDT", limit=50)
    assert out and out[0]["realizedPnl"] == "1.5", out
    assert sent["symbol"] == "BTCUSDT", sent
    assert sent["limit"] == 50, sent


def test_weex_position_normalize_maps_v3_fields() -> None:
    """v3 positions are unsigned with the leg in ``side``.

    Getting this wrong is silent and expensive: with ``side_from_sign`` left
    on, every position would normalise as a long because the sign of ``size``
    carries no direction on v3. v3 also has no entry price on the wire —
    it is ``openValue / size`` — and uses ``updatedTime`` where the default
    key list looks for ``updateTime``.
    """
    from nexrade.sdk.future.weex import WeexFutureSdk

    sdk = WeexFutureSdk({"enable_cache": False})
    sdk.session_auth.get_all_positions = lambda p=None: [{
        "id": 1, "asset": "USDT", "symbol": "BTCUSDT", "side": "SHORT",
        "marginType": "CROSSED", "separatedMode": "COMBINED", "leverage": "100",
        "size": "0.020000", "openValue": "1801.067", "unrealizePnl": "-85.569",
        "liquidatePrice": "0", "createdTime": 1764505776347,
        "updatedTime": 1764588886461}]

    out = sdk.my_position_normalize()
    assert len(out) == 1, out
    rec = out[0]
    assert rec["symbol"] == "BTCUSDT", rec
    assert rec["side"] == "short", rec          # not "long" from the sign
    assert rec["positionSide"] == "short", rec
    assert float(rec["contracts"]) == 0.02, rec
    assert abs(float(rec["entryPrice"]) - 1801.067 / 0.02) < 1e-6, rec
    assert rec["marginMode"] == "cross", rec    # "CROSSED" -> cross
    # The wire key is updatedTime; the unified record's key is timestamp.
    assert rec["timestamp"] == 1764588886461, rec


def test_weex_uses_pyureq_for_authenticated_calls() -> None:
    """Authenticated reads must go through ``self.session`` (pyureq), not
    the public ``self.scraping`` library, so the SDK's TLS fingerprint
    / connection-pool hygiene stays consistent for signed requests.
    """
    import inspect
    from nexrade.api.weex import WeexFutureApi
    src = inspect.getsource(WeexFutureApi.sign_request)
    assert "self.session" in src, "sign_request must call self.session"
    assert "self.scraping" not in src, "sign_request must NOT use self.scraping"


def test_weex_spot_and_future_sdk_coexist() -> None:
    """Both WEEX spot and WEEX future API clients coexist under
    ``nexrade.api.weex``. A buggy refactor that overwrote one path would
    break the other, so this is a fast coexistence regression."""
    from nexrade.api.weex import WeexFutureApi, WeexSpotApi
    # They must be different classes (different bases, different paths).
    assert WeexFutureApi is not WeexSpotApi
    # Both importable.
    assert WeexFutureApi.__name__ == "WeexFutureApi"
    assert WeexSpotApi.__name__ == "WeexSpotApi"
    # Different base hosts (spot uses api-spot.weex.com, futures uses
    # api-contract.weex.com). This is the actual indicator that the two
    # client classes don't conflate.
    assert "api-spot.weex.com" in WeexSpotApi.MAINNET_URL
    assert "api-contract.weex.com" in WeexFutureApi.MAINNET_URL

# ── 14. Reference cross-audit regressions ───────────────────────────────
#
# Findings from auditing both SDKs against an independent reference client.
# Where the reference and this repo disagreed, the live API was used as the
# tie-breaker; each test below records which way that went so the reasoning is
# not lost.


def test_bitrue_order_sends_amount() -> None:
    """``/fapi/v2/order`` documents ``amount`` as required=true.

    Found by cross-audit: the reference client sends ``amount`` and this SDK
    did not, which risked every order being rejected. Auth is checked before
    body validation on Bitrue, so a live probe cannot confirm it either way -
    the docs plus the reference agreement are the evidence. ``amount`` is the
    notional: contracts * contractSize * price.
    """
    from nexrade.sdk.future.bitrue import BitrueFutureSdk

    sdk = BitrueFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk._multipliers = {'E-BTC-USDT': 0.0001}
    sent = []
    sdk.session_auth.place_order = lambda p: sent.append(p) or {
        'code': '0', 'data': {'orderId': 1}}

    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False, clientOid='A')
    assert 'amount' in sent[-1]
    # 5 contracts * 0.0001 BTC * 60000 = 30 USDT notional.
    assert abs(float(sent[-1]['amount']) - 30.0) < 1e-9

    # Market orders carry no price, so no notional can be derived - and
    # Bitrue's market orders take neither field.
    sdk.place_order('BTCUSDT', 5, 60000, 'BUY', False,
                    orderType='market', clientOid='A')
    assert 'amount' not in sent[-1] and 'price' not in sent[-1]


def test_xt_position_reads_mark_price() -> None:
    """``markPrice`` is present on live XT ``position/list`` records.

    XT's own docs sample omits it, so this SDK originally passed
    ``mark_keys=()`` and always reported a 0 mark price. A captured live
    response includes it, which is the more reliable source for what the
    endpoint actually returns. ``breakPrice``/``calMarkPrice`` belong to the
    separate ``position/break-list`` endpoint and are accepted as fallbacks.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.xt import XtFutureSdk

    sdk = XtFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={'returnCode': 0, 'result': [
        {'symbol': 'btc_usdt', 'positionSide': 'SHORT', 'positionSize': 10,
         'entryPrice': 27060, 'positionType': 'ISOLATED', 'leverage': 25,
         'markPrice': 27050, 'isolatedMargin': 1.0824}]})
    out = sdk.my_position_normalize()
    assert len(out) == 1
    assert out[0]['markPrice'] == 27050.0
    assert out[0]['side'] == 'short'
    assert out[0]['marginMode'] == 'isolated'

    # break-list fields are honoured when a caller merges that payload in.
    sdk.my_position = MagicMock(return_value={'returnCode': 0, 'result': [
        {'symbol': 'btc_usdt', 'positionSide': 'SHORT', 'positionSize': 10,
         'entryPrice': 27060, 'positionType': 'ISOLATED', 'leverage': 25,
         'breakPrice': 30000, 'calMarkPrice': 27050}]})
    merged = sdk.my_position_normalize()[0]
    assert merged['markPrice'] == 27050.0
    assert merged['liquidationPrice'] == 30000.0


def test_xt_position_side_matches_reference_convention() -> None:
    """``_position_side`` must match XT's documented create_order derivation.

    buy+reduce -> SHORT, buy+open -> LONG, sell+reduce -> LONG,
    sell+open -> SHORT. Getting this backwards would make a close order open
    an opposing position instead, so it is pinned here.
    """
    sdk = nexrade.future_exchange("xt")
    assert sdk._position_side('BUY', False) == 'LONG'
    assert sdk._position_side('BUY', True) == 'SHORT'
    assert sdk._position_side('SELL', False) == 'SHORT'
    assert sdk._position_side('SELL', True) == 'LONG'


def test_xt_extra_timeframes_are_supported() -> None:
    """2h/6h/8h/3d/1M are often annotated spot-only for XT; live says otherwise.

    All were verified against the futures kline endpoint returning
    correctly-spaced candles, so they are exposed. This test pins the map so a
    future edit does not silently drop them back to the docs' shorter list.
    """
    from nexrade.sdk.future.xt import _TIMEFRAME_MAP, _TIMEFRAME_MINUTES
    for tf in ('1m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h',
               '1d', '3d', '1w', '1M'):
        assert tf in _TIMEFRAME_MAP, tf
        assert tf in _TIMEFRAME_MINUTES, tf
    # XT takes canonical strings natively - no translation needed.
    assert _TIMEFRAME_MAP['6h'] == '6h'
    assert _TIMEFRAME_MAP['1M'] == '1M'


def test_bitrue_volume_scaling_is_contract_aware() -> None:
    """Bitrue's kline ``vol`` is a contract count, not a coin amount.

    Naively reporting raw ``vol`` as base volume is wrong. Live check:
    ``amount / vol`` equals the close price, proving ``vol`` counts contracts
    and ``amount`` is contracts x price - so real base volume is
    ``vol * multiplier``. Unscaled, BTC would read ~94,000 coins per minute.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.bitrue import BitrueFutureSdk

    sdk = BitrueFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk._multipliers = {'E-BTC-USDT': 0.0001}
    # A real 1-minute candle: vol is contracts, amount is contracts x price.
    sdk.session_unauth.get_kline = MagicMock(return_value=[
        {'idx': 1785948480000, 'open': 64602.9, 'high': 64626.7,
         'low': 64593.0, 'close': 64626.6, 'vol': 94534, 'amount': 6106941110.6}])
    candles = sdk.get_kline_normalize('BTCUSDT', '1m', limit=1)
    assert len(candles) == 1
    _ts, _o, _h, _l, close, base_vol, quote_vol, _n = candles[0]
    # 94534 contracts * 0.0001 = 9.4534 BTC (not 94534 BTC).
    assert abs(base_vol - 9.4534) < 1e-6
    # Quote volume reconciles against price.
    assert abs((quote_vol / base_vol) / close - 1) < 0.01


def test_order_states_are_exhaustively_classified() -> None:
    """Every order state the exchange can emit must be open OR dead.

    Found by cross-audit against reference status maps, which list states the
    public docs omit. A state in NEITHER tuple is the dangerous case: the
    position-lifecycle loops (`open_position_limit`, `loop_cancel`) neither
    break nor re-place on an unrecognised state, so they poll a settled order
    forever. FILLED is handled separately as the success path.
    """
    from nexrade.sdk.future.xt import (_OPEN_STATES as XT_OPEN,
                                       _DEAD_STATES as XT_DEAD)
    from nexrade.sdk.future.bitrue import (_OPEN_STATES as BR_OPEN,
                                           _DEAD_STATES as BR_DEAD)

    # Full XT order-state set. TRIGGERED maps to closed like FILLED.
    xt_states = {
        'NEW', 'PARTIALLY_FILLED', 'CANCELED', 'REJECTED', 'EXPIRED',
        'UNFINISHED', 'NOT_TRIGGERED', 'TRIGGERING',
        'USER_REVOCATION', 'PLATFORM_REVOCATION', 'HISTORY',
    }
    for state in xt_states:
        assert state in XT_OPEN or state in XT_DEAD, f"xt: {state} unclassified"
    assert not set(XT_OPEN) & set(XT_DEAD), "xt: state in both tuples"

    # Full Bitrue order-state set.
    bitrue_states = {
        'INIT', 'PENDING_CREATE', 'NEW', 'PARTIALLY_FILLED',
        'CANCELED', 'PENDING_CANCEL', 'REJECTED', 'EXPIRED',
    }
    for state in bitrue_states:
        assert state in BR_OPEN or state in BR_DEAD, f"bitrue: {state} unclassified"
    assert not set(BR_OPEN) & set(BR_DEAD), "bitrue: state in both tuples"

    # A pending cancel is not yet cancelled - it must count as open.
    assert 'PENDING_CANCEL' in BR_OPEN
    # Revocations ARE terminal.
    assert 'USER_REVOCATION' in XT_DEAD
    assert 'PLATFORM_REVOCATION' in XT_DEAD


# ── 15. WhiteBit cross-audit regressions ────────────────────────────────


def test_whitebit_no_reduce_only_param() -> None:
    """WhiteBit has no ``reduceOnly`` order parameter.

    Found by cross-audit: this SDK sent ``reduceOnly: True`` on one-way
    closes. The field appears NOWHERE in WhiteBit's API docs repo (0 hits
    across all 22 files, including the trade-v4 parameter tables and the
    glossary), and no reference client sends it. One-way mode is the
    documented default, where a SELL simply reduces an existing long - the
    closing intent rides on the side. An unsupported field risks a validation
    rejection on every close.
    """
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    sdk = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False})
    sent = []
    sdk.session_auth.place_limit_order = lambda p: sent.append(p) or {'orderId': 1}
    sdk.session_auth.place_market_order = lambda p: sent.append(p) or {'orderId': 1}

    for side, reduce in (('buy', False), ('sell', True),
                         ('sell', False), ('buy', True)):
        sdk.place_order('BTCUSDT', 0.001, 60000, side, reduce, clientOid='A')
        assert 'reduceOnly' not in sent[-1], sent[-1]
        # One-way is the default, so no positionSide either (error 114 risk).
        assert 'positionSide' not in sent[-1], sent[-1]


def test_whitebit_position_side_only_in_hedge_mode() -> None:
    """``positionSide`` is documented "Yes, when hedge mode enabled".

    Values are LONG / SHORT / BOTH. Sending a LONG/SHORT leg on a one-way
    account is rejected with error 114 ("Order's position side does not match
    user's setting"), so it must be omitted unless hedging. A close keeps the
    leg it closes: a SELL reducing a long is still LONG.
    """
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    hedged = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False,
                                'is_hedge_mode': True})
    sent = []
    hedged.session_auth.place_limit_order = lambda p: sent.append(p) or {'orderId': 1}

    for side, reduce, expected in (('buy', False, 'LONG'), ('sell', True, 'LONG'),
                                   ('sell', False, 'SHORT'), ('buy', True, 'SHORT')):
        hedged.place_order('BTCUSDT', 0.001, 60000, side, reduce, clientOid='A')
        assert sent[-1]['positionSide'] == expected, (side, reduce, sent[-1])
        assert 'reduceOnly' not in sent[-1]


def test_whitebit_cancel_side_orders_works_in_one_way_mode() -> None:
    """``reduce=True`` must still match orders when ``positionSide`` is BOTH.

    In one-way mode WhiteBit reports ``positionSide: "BOTH"`` on every order,
    so the old reduce filter - which tested for LONG/SHORT - never matched
    anything and ``cancel_side_orders(reduce=True)`` silently cancelled
    nothing. A caller closing a position would have left its resting orders in
    place. Hedge mode, where the leg IS distinguishable, must still filter.
    """
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    sdk = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False})
    cancelled = []
    sdk.cancel_order = lambda symbol, oid: cancelled.append(oid)

    # One-way: positionSide is BOTH, so the reduce filter cannot apply.
    sdk.get_pending_orders = lambda symbol=None: [
        {'orderId': 1, 'market': 'BTC_PERP', 'side': 'buy',
         'price': '60000', 'positionSide': 'BOTH'},
        {'orderId': 2, 'market': 'BTC_PERP', 'side': 'sell',
         'price': '70000', 'positionSide': 'BOTH'},
    ]
    for reduce, side, expected in ((False, 'BUY', [1]), (True, 'BUY', [1]),
                                   (False, 'SELL', [2]), (True, 'SELL', [2])):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)

    # Hedge: the leg is known, so reduce must filter precisely.
    sdk.get_pending_orders = lambda symbol=None: [
        {'orderId': 10, 'market': 'BTC_PERP', 'side': 'buy',
         'price': '60000', 'positionSide': 'LONG'},    # open long
        {'orderId': 11, 'market': 'BTC_PERP', 'side': 'sell',
         'price': '70000', 'positionSide': 'LONG'},    # close long
        {'orderId': 12, 'market': 'BTC_PERP', 'side': 'sell',
         'price': '71000', 'positionSide': 'SHORT'},   # open short
        {'orderId': 13, 'market': 'BTC_PERP', 'side': 'buy',
         'price': '59000', 'positionSide': 'SHORT'},   # close short
    ]
    for reduce, side, expected in ((False, 'BUY', [10]), (True, 'SELL', [11]),
                                   (False, 'SELL', [12]), (True, 'BUY', [13])):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)


def test_whitebit_position_notional_is_not_margin() -> None:
    """``margin`` is posted collateral, NOT the position's notional value.

    Found by cross-audit: this SDK mapped ``notional_keys=('margin', ...)``,
    so a levered position reported its collateral as its size - 4.2 instead of
    82.50 on WhiteBit's own documented sample, a ~20x understatement that
    would corrupt any cross-exchange exposure calculation. WhiteBit publishes
    no notional field at all, so it is derived from |amount| * basePrice.

    Also pins the timestamp: ``openDate``/``modifyDate`` are float SECONDS and
    are not among the shared helper's default ms key names, so they must be
    named explicitly or ``timestamp`` stays 0.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    sdk = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False})
    # WhiteBit's own documented positions/open sample.
    sdk.my_position = MagicMock(return_value=[
        {"positionId": 479975679, "market": "BTC_PERP",
         "openDate": 1741941025.3098869, "modifyDate": 1741941025.3098869,
         "amount": "0.001", "basePrice": "82498.7",
         "liquidationPrice": "70177.2", "pnl": "1.5", "pnlPercent": "0.00",
         "margin": "4.2", "freeMargin": "9.9", "funding": "0"},
        {"positionId": 2, "market": "ETH_PERP", "openDate": 1741941025.0,
         "amount": "-0.5", "basePrice": "3000", "liquidationPrice": "3500",
         "pnl": "-2.0", "margin": "10"},
    ])
    out = sdk.my_position_normalize()
    assert len(out) == 2
    by_symbol = {r['symbol']: r for r in out}

    btc = by_symbol['BTCUSDT']
    # 0.001 * 82498.7 = 82.4987, NOT the 4.2 margin.
    assert abs(btc['notional'] - 82.4987) < 1e-6, btc['notional']
    assert btc['notional'] != 4.2
    assert btc['entryPrice'] == 82498.7
    assert btc['unrealizedPnl'] == 1.5
    assert btc['liquidationPrice'] == 70177.2
    # openDate is float seconds -> unified schema wants ms.
    assert btc['timestamp'] > 10 ** 12, btc['timestamp']

    # Negative amount means short, and notional uses the absolute size.
    eth = by_symbol['ETHUSDT']
    assert eth['side'] == 'short'
    assert abs(eth['notional'] - 1500.0) < 1e-9


def test_whitebit_kline_field_order_is_ohcl() -> None:
    """WhiteBit's kline row is ``[ts, open, CLOSE, high, low, volume, amount]``.

    Close comes BEFORE high/low - not the usual [o,h,l,c] layout. Index 2 is
    close, 3 is high, 4 is low, and live data confirms it (index 3 is the row
    maximum, index 4 the minimum). Assuming the standard order would silently
    swap close with high on every candle.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    sdk = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False})
    # A real BTC_PERP hourly row.
    sdk.session_unauth.get_kline = MagicMock(return_value={'result': [
        [1785967200, '64716.9', '64627.3', '64759.8', '64609.6',
         '183.235', '11851419.7127']]})
    candles = sdk.get_kline_normalize('BTCUSDT', '1h', limit=1)
    assert len(candles) == 1
    ts, o, high, low, close, base_vol, quote_vol, _n = candles[0]
    assert ts == 1785967200000          # seconds -> ms
    assert o == 64716.9
    assert close == 64627.3             # index 2, not index 4
    assert high == 64759.8              # index 3
    assert low == 64609.6               # index 4
    assert base_vol == 183.235
    assert quote_vol == 11851419.7127
    # The invariant that catches a swapped mapping.
    assert high >= max(o, close) and low <= min(o, close)


# ── 16. Kraken cross-audit regressions ──────────────────────────────────


def test_kraken_signing_matches_reference_no_nonce() -> None:
    """Kraken **Futures** auth is ``sha256(postData + signedPath)`` → HMAC-SHA512
    with the base64-decoded secret, base64-encoded, sent as ``Authent``.

    Crucially it uses **no nonce** — that is Kraken *spot* auth. The old client
    embedded a nonce in the hash AND sent a ``Nonce`` header, which made every
    authenticated call fail with a generic ``authenticationError`` that is
    byte-identical to a bad-key response, so it looked like a credentials
    problem. Confirmed against  ``krakenfutures.sign()``: it builds
    ``auth = postData + '/api/' + endpoint`` (``/derivatives`` stripped, no
    nonce) and sets only ``APIKey`` / ``Authent`` / ``Content-Type``.

    This test pins the algorithm by comparing against an in-test re-implementation
    of  exact formula, and asserts the signed path for derivatives
    endpoints drops ``/derivatives`` while history endpoints pass through.
    """
    import base64
    import hashlib
    import hmac
    from nexrade.api.kraken import KrakenFutureApi

    secret = base64.b64encode(b'x' * 64).decode()
    api = KrakenFutureApi('KEY', secret)

    def reference(post_data, endpoint):
        #  krakenfutures.sign() verbatim: no nonce.
        if endpoint.startswith('/derivatives'):
            endpoint = endpoint[len('/derivatives'):]
        digest = hashlib.sha256((post_data + endpoint).encode()).digest()
        return base64.b64encode(
            hmac.new(base64.b64decode(secret), digest, hashlib.sha512).digest()).decode()

    cases = [
        ('/derivatives/api/v3/accounts', ''),
        ('/derivatives/api/v3/sendorder', 'symbol=PF_XBTUSD&side=buy&size=1'),
        ('/derivatives/api/v3/openpositions', ''),
        ('/derivatives/api/v3/leveragepreferences', 'symbol=PF_XBTUSD&maxLeverage=5'),
        ('/derivatives/api/v3/orders/status', 'orderIds=abc&orderIds=def'),
    ]
    for path, post_data in cases:
        assert api._sign(post_data, path) == reference(post_data, path), path

    # History endpoints have no /derivatives prefix - they must pass through.
    assert api._sign('', '/api/history/v3/orders') == \
        reference('', '/api/history/v3/orders')

    # And the stripping must actually change the result, else the test is vacuous.
    stripped = api._sign('', '/derivatives/api/v3/accounts')
    unstripped = base64.b64encode(hmac.new(
        base64.b64decode(secret),
        hashlib.sha256(('' + '/derivatives/api/v3/accounts').encode()).digest(),
        hashlib.sha512).digest()).decode()
    assert stripped != unstripped


def test_kraken_request_sends_no_nonce_and_sets_content_type() -> None:
    """Every signed request must carry ``APIKey`` + ``Authent`` +
    ``Content-Type`` and must NOT carry a ``Nonce`` header (futures has no
    nonce; sending one is harmless-but-wrong and a symptom of the old broken
    signing path).
    """
    import base64
    from nexrade.api.kraken import KrakenFutureApi

    secret = base64.b64encode(b'x' * 64).decode()

    class FakeResp:
        def json(self):
            return {'result': 'success'}

        @property
        def text(self):
            return '{"result": "success"}'

    class Capture:
        def __init__(self):
            self.headers = None

        def get(self, url, params=None, headers=None, **kw):
            self.headers = headers
            return FakeResp()

        def post(self, url, params=None, headers=None, **kw):
            self.headers = headers
            return FakeResp()

        def put(self, url, params=None, headers=None, **kw):
            self.headers = headers
            return FakeResp()

    cap = Capture()
    api = KrakenFutureApi('KEY', secret, scraping=cap)
    # Signed calls route through the sticky pyureq session (repo-wide
    # pattern); `scraping` is only used for public reads.
    api.session = cap
    api.get_wallet_balance({})
    assert cap.headers is not None
    assert cap.headers.get('APIKey') == 'KEY'
    assert cap.headers.get('Authent')
    assert cap.headers.get('Content-Type') == 'application/x-www-form-urlencoded'
    assert 'Nonce' not in cap.headers


def test_kraken_orderids_encoded_as_repeated_keys() -> None:
    """``orders/status`` takes a REPEATED-KEY ``orderIds`` list
    (``orderIds=a&orderIds=b``), matching  ``urlencode_with_array_repeat``.
    A comma-joined single value is NOT the wire format.
    """
    import base64
    from urllib.parse import urlencode
    from nexrade.api.kraken import KrakenFutureApi

    secret = base64.b64encode(b'x' * 64).decode()
    api = KrakenFutureApi('KEY', secret)

    class FakeResp:
        def json(self):
            return {'result': 'success'}

    class Capture:
        def __init__(self):
            self.url = None

        def post(self, url, params=None, headers=None, **kw):
            self.url = url
            return FakeResp()

    cap = Capture()
    api2 = KrakenFutureApi('KEY', secret, scraping=cap)
    api2.session = cap
    api2.get_order_status({'orderIds': ['aaa', 'bbb'], 'cliOrdIds': ['c1', 'c2']})
    q = cap.url.split('?', 1)[1]
    # Each id repeats its key; order preserved.
    assert 'orderIds=aaa&orderIds=bbb' in q
    assert 'cliOrdIds=c1&cliOrdIds=c2' in q
    # Sanity: a single scalar still encodes normally.
    assert urlencode({'orderIds': 'solo'}, doseq=True) == 'orderIds=solo'


def test_kraken_position_parses_iso_timestamp_and_symbol() -> None:
    """``/openpositions`` rows need three Kraken-specific fixups.

    * ``fillTime`` is an ISO-8601 STRING; the shared helper only reads numeric
      timestamps, so it silently produced 0 for every position.
    * ``symbol`` arrives LOWERCASE here (``pf_xbtusd``) unlike every other
      endpoint, so it has to be normalised explicitly.
    * Kraken sends no notional on this endpoint, so it is derived from
      |size| * price rather than left at 0.
    """
    from unittest.mock import MagicMock

    sdk = nexrade.future_exchange("kraken")
    sdk.my_position = MagicMock(return_value={'result': 'success', 'openPositions': [
        {"side": "long", "symbol": "pf_xbtusd", "price": "27000",
         "fillTime": "2023-02-22T11:37:16.685Z", "size": "2",
         "unrealizedFunding": "-8.15E-8", "maxFixedLeverage": "5.0"},
        {"side": "short", "symbol": "pi_xrpusd", "price": "0.7533",
         "fillTime": "2022-03-03T22:51:16.566Z", "size": "230",
         "unrealizedFunding": "-0.0018"},
    ]})
    out = sdk.my_position_normalize()
    assert len(out) == 2
    by_symbol = {r['symbol']: r for r in out}

    btc = by_symbol['BTCUSDT']          # not 'PFXBTUSD'
    assert btc['side'] == 'long'
    assert btc['contracts'] == 2.0
    assert btc['entryPrice'] == 27000.0
    assert btc['leverage'] == 5.0
    assert btc['timestamp'] == 1677065836685      # parsed from ISO-8601
    assert abs(btc['notional'] - 54000.0) < 1e-9  # |2| * 27000

    short = by_symbol['XRPUSDT']
    assert short['side'] == 'short'
    assert short['timestamp'] > 10 ** 12
    # unrealizedFunding is funding accrual, NOT unrealized PnL - it must not
    # be reported as pnl (Kraken publishes no unrealized PnL here).
    assert short['unrealizedPnl'] == 0.0


def test_kraken_ticker_maps_high_low_and_iso_timestamp() -> None:
    """``high24h``/``low24h``/``lastTime`` need explicit mapping.

    ``high24h`` and ``low24h`` are not in the shared helper's default key
    tuples, so high/low silently stayed 0 on every symbol. ``lastTime`` is an
    ISO-8601 string, so the timestamp stayed 0 too.
    """
    from unittest.mock import MagicMock

    sdk = nexrade.future_exchange("kraken")
    sdk.get_tickers = MagicMock(return_value={'result': 'success', 'tickers': [
        {"symbol": "PF_XBTUSD", "last": 64490, "bid": 64492, "ask": 64493,
         "open24h": 64011, "high24h": 64976, "low24h": 63397,
         "vol24h": 4220.33, "volumeQuote": 271793531.31, "change24h": 0.75,
         "lastTime": "2026-08-06T03:30:28.691955Z"},
    ]})
    rows = sdk.get_tickers_normalize()
    assert len(rows) == 1
    btc = rows[0]
    assert btc['symbol'] == 'BTCUSDT'
    assert btc['highPrice'] == 64976.0
    assert btc['lowPrice'] == 63397.0
    assert btc['highPrice'] >= btc['lastPrice'] >= btc['lowPrice']
    assert btc['timestamp'] > 10 ** 12          # parsed from ISO-8601
    assert btc['volume'] == 4220.33             # vol24h is BASE for linear
    assert btc['quoteVolume'] == 271793531.31
    # change24h is a PERCENT, so it must not land in the absolute-change slot.
    assert btc['priceChangePercent'] == 0.75


@pytest.mark.integration
def test_kraken_ticker_high_low_populated_live() -> None:
    """Live guard: the high/low mapping must survive a real response."""
    sdk = nexrade.future_exchange("kraken")
    rows = sdk.get_tickers_normalize()
    if not rows:
        pytest.skip("kraken tickers unavailable")
    with_high = [r for r in rows if r['highPrice'] > 0]
    # Index/reference symbols legitimately carry no OHLC, but the bulk of
    # tradeable contracts must have it.
    assert len(with_high) > len(rows) * 0.5, (
        f"only {len(with_high)}/{len(rows)} tickers have a high price"
    )
    for r in with_high[:20]:
        assert r['highPrice'] >= r['lowPrice']
        assert r['timestamp'] > 10 ** 12


def test_kraken_precision_uses_contract_size_and_cvtp_step() -> None:
    """Kraken's order wire size is a CONTRACT count, and ``cvtp`` is a
    decimal COUNT for that contract size.

    The old record did ``min_qty = 10 ** abs(qty_precision)`` — 10,000 XBT at
    cvtp 4 — and never exposed ``contractSize``. ``contractSize`` is base
    units per contract and the smallest step is ``10 ** -cvtp`` contracts, so
    the minimum in base coins is ``contractSize * 10 ** -cvtp`` and its USDT
    value uses the live bid (``impactMidSize`` is a base-coin impact
    threshold, not a USDT floor).
    """
    from unittest.mock import MagicMock

    sdk = nexrade.future_exchange("kraken")
    sdk.get_tickers = MagicMock(return_value={'result': 'success', 'tickers': [
        {"symbol": "PF_XBTUSD", "bid": 100000},
        {"symbol": "PF_DOGEUSD", "bid": 0.2},
        {"symbol": "PF_TESTUSD", "bid": 100},
    ]})
    sdk.get_symbol_details = MagicMock(return_value={
        'result': 'success', 'instruments': [
            {"symbol": "PF_XBTUSD", "contractSize": 1, "tickSize": 1,
             "contractValueTradePrecision": 4,
             "marginLevels": [{"initialMargin": 0.025}]},
            {"symbol": "PF_DOGEUSD", "contractSize": 1, "tickSize": 0.00001,
             "contractValueTradePrecision": 0,
             "marginLevels": [{"initialMargin": 0.1}]},
            # Synthetic: a face value != 1 is the only way to see that the
            # step fields are CONTRACTS while mintradingQty is BASE coins.
            {"symbol": "PF_TESTUSD", "contractSize": 0.01, "tickSize": 0.001,
             "contractValueTradePrecision": 2,
             "marginLevels": [{"initialMargin": 0.5}]},
        ]})

    prec = sdk.get_precision(None, -1)
    btc = prec['BTCUSDT']
    assert btc['contractSize'] == btc['sizeMultiplier'] == 1.0  # declared face
    assert btc['minStepQty'] == btc['minQty'] == btc['qtyStep'] == pytest.approx(0.0001)
    assert btc['mintradingQty'] == pytest.approx(0.0001)
    assert btc['tickSize'] == btc['minStepPrice'] == 1.0
    assert btc['qtyPrecision'] == 4
    assert btc['minTradeUSDT'] == btc['mintradeUSDT'] == pytest.approx(10.0)
    assert btc['maxLever'] == 40                     # 1 / 0.025

    doge = prec['DOGEUSDT']
    assert doge['minStepQty'] == 1.0                 # cvtp 0 -> whole contracts
    assert doge['mintradingQty'] == 1.0
    assert doge['minTradeUSDT'] == pytest.approx(0.2)

    test = prec['TESTUSDT']
    assert test['minStepQty'] == pytest.approx(0.01)       # 10 ** -2 contracts
    assert test['mintradingQty'] == pytest.approx(0.0001)  # x contractSize


# ── 17. OKX cross-audit regressions ────────────────────────────────────


def test_okx_reformat_symbol_undoes_native_form() -> None:
    """``reformat_symbol`` must round-trip OKX native form back to canonical.

    Found by cross-audit: the original only mapped canonical -> native, so an
    OKX ticker's ``instId`` (e.g. ``PI-USDT-SWAP``) was passed straight to the
    shared helper, whose ``clean_symbol`` then stripped dashes and produced
    the bogus ``PIUSDTSWAP``. Every single ticker came out wrong, so OKX
    never matched any cross-exchange aggregation.
    """
    sdk = nexrade.future_exchange('okx')
    cases = [
        ('BTCUSDT',         'BTC-USDT-SWAP'),  # canonical -> native
        ('BTC-USDT-SWAP',   'BTCUSDT'),        # native -> canonical
        ('PIUSDT',          'PI-USDT-SWAP'),
        ('PI-USDT-SWAP',    'PIUSDT'),
        ('ETHUSDC',         'ETH-USDC-SWAP'),
    ]
    for canonical, native in cases:
        assert sdk.reformat_symbol(canonical) == native, (canonical, native)
        # And round-trip.
        assert sdk.reformat_symbol(native) == canonical, native


def test_okx_sign_request_uses_urlencoded_query() -> None:
    """``sign_request`` must URL-encode parameters with reserved characters.

    A previous implementation built the GET query with manual concat, so
    a value like ``hello world`` would be signed as ``q=hello world`` while
    the wire would carry ``q=hello%20world`` (or ``+``). With OKX's exact-
    match signature those produce different signatures; the one matching
    the wire always rejects. The fix uses ``urlencode`` so the signed
    string and the wire path are byte-identical.

    The test exercises ``sign_request`` end-to-end and asserts the
    signature against an independent signer. Failing means the SDK will
    lose every authenticated call where any parameter contains a URL-
    reserved character.
    """
    import base64
    import hashlib
    import hmac
    from nexrade.api.okx import OkxFutureApi

    api = OkxFutureApi('KEY', 'x' * 32, 'PASS')
    type(api)._get_timestamp = lambda self: 'TS'

    captured = {}
    class FakeResp:
        status_code = 200; text = '{}'; headers = {}
        def json(self): return {'code': '0'}
    class FakeSession:
        def get(self, url, headers=None, params=None, timeout=None, proxies=None):
            captured['url'] = url
            captured['sign'] = headers.get('OK-ACCESS-SIGN')
            return FakeResp()
        def post(self, *a, **k): return FakeResp()
    api.session = FakeSession()

    params = {'q': 'hello world', 'p': 'foo/bar', 'x': None, 'y': ''}
    api.sign_request('GET', '/api/v5/trade/order', dict(params))

    encoded = "/api/v5/trade/order?q=hello+world&p=foo%2Fbar"
    naive = "/api/v5/trade/order?q=hello world&p=foo/bar"
    expected = base64.b64encode(hmac.new(
        b'x' * 32, ('TSGET' + encoded).encode(), hashlib.sha256).digest()).decode()
    naive_sig = base64.b64encode(hmac.new(
        b'x' * 32, ('TSGET' + naive).encode(), hashlib.sha256).digest()).decode()
    assert captured['sign'] == expected, (captured['sign'], expected)
    assert encoded != naive
    assert expected != naive_sig


def test_okx_place_order_does_not_emit_reduceOnly() -> None:
    """OKX has no native ``reduceOnly``; the earlier code emitted it on every
    one-way close.

    Same pattern as the WhiteBit audit: an undocumented parameter risks a
    validation rejection.
    """
    from nexrade.sdk.future.okx import OkxFutureSdk

    sdk = OkxFutureSdk({'enable_cache': False, 'is_show_error': False})
    sent = []
    sdk.session_auth.place_order = lambda p: sent.append(p) or {
        'code': '0', 'data': [{'ordId': '1', 'sCode': '0'}]}

    for side, reduce in (('buy', False), ('sell', True), ('sell', False), ('buy', True)):
        sdk.place_order('BTCUSDT', 0.01, 60000, side, reduce, clientOid='A')
        assert 'reduceOnly' not in sent[-1], sent[-1]
        # In one-way (default) mode no posSide is sent either, so a SELL
        # closes the long naturally and an open is the canonical side.
        assert 'posSide' not in sent[-1], (side, reduce, sent[-1])

    # And in hedge mode the leg lives on posSide, as before.
    import importlib
    sdk2 = OkxFutureSdk({'enable_cache': False, 'is_show_error': False,
                        'is_hedge_mode': True})
    sent.clear()
    sdk2.session_auth.place_order = sdk.session_auth.place_order
    for side, reduce, expected in (
        ('buy', False, 'long'),
        ('sell', True, 'long'),     # closing keeps the leg it closes
        ('sell', False, 'short'),
        ('buy', True, 'short'),
    ):
        sdk2.place_order('BTCUSDT', 0.01, 60000, side, reduce, clientOid='A')
        assert sent[-1].get('posSide') == expected, (side, reduce, sent[-1])
        assert 'reduceOnly' not in sent[-1]


def test_okx_ticker_normalize_strips_native_to_canonical() -> None:
    """All ticker symbols must land as ``BTCUSDT``, not ``BTCUSDTSWAP``.

    Without native-to-canonical mapping, every ticker came out wrong because
    the helper's default ``clean_symbol`` simply strips dashes - so
    ``BTC-USDT-SWAP`` collapsed to ``BTCUSDTSWAP``, matching no other
    exchange.
    """
    sdk = nexrade.future_exchange('okx')
    rows = sdk.get_tickers_normalize()
    assert rows, "live ticker call returned nothing"
    bad = [r['symbol'] for r in rows if 'SWAP' in r['symbol']]
    assert not bad, f"{len(bad)} tickers still contain 'SWAP': {bad[:5]}"
    # Spot-check - the canonical BTC pair must exist under its canonical name.
    by_symbol = {r['symbol']: r for r in rows}
    assert 'BTCUSDT' in by_symbol
    assert 'BTCUSDTSWAP' not in by_symbol


def test_okx_cancel_side_orders_in_net_mode() -> None:
    """In one-way mode every order's ``posSide`` is ``net`` and OKX has no
    ``reduceOnly`` flag in the order payload, so the only way to tell a
    closing order from an opening one is the net side itself. The legacy
    code dereferenced ``reduceOnly`` which never exists and matched
    nothing.
    """
    from unittest.mock import MagicMock
    sdk = nexrade.future_exchange('okx')
    # cancel_side_orders calls cancel_orders(symbol, orders_id) - the plural
    # batch method - so that is what must be captured, not cancel_order.
    cancelled = []
    sdk.cancel_orders = lambda s, orderId=None, clientOid=None: cancelled.extend(orderId or [])

    net_orders = {'code': '0', 'data': [
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'OPEN-A',  'side': 'buy',
         'px': '30000', 'posSide': 'net'},
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'CLOSE-B', 'side': 'sell',
         'px': '30000', 'posSide': 'net'},
    ]}
    sdk.get_pending_orders = lambda symbol=None: net_orders

    # Bug repro: prior code would cancel NOTHING because reduceOnly
    # never existed in the payload.
    for reduce, side, expected in (
        (False, 'BUY',  ['OPEN-A']),    # opens
        (True,  'SELL', ['CLOSE-B']),   # closes (the only SELL)
    ):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)

    # And hedge mode still uses the leg-based logic correctly.
    hedge_orders = {'code': '0', 'data': [
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'LH-OPEN',  'side': 'buy',
         'px': '30000', 'posSide': 'long'},
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'LH-CLOSE', 'side': 'sell',
         'px': '30000', 'posSide': 'long'},   # closing the long
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'S-OPEN',  'side': 'sell',
         'px': '30000', 'posSide': 'short'},
        {'instId': 'BTC-USDT-SWAP', 'ordId': 'S-CLOSE', 'side': 'buy',
         'px': '30000', 'posSide': 'short'},  # closing the short
    ]}
    sdk.get_pending_orders = lambda symbol=None: hedge_orders
    for reduce, side, expected in (
        (False, 'BUY',  ['LH-OPEN']),
        (True,  'SELL', ['LH-CLOSE']),
        (False, 'SELL', ['S-OPEN']),
        (True,  'BUY',  ['S-CLOSE']),
    ):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)


# ── 18. Binance cross-audit regressions ────────────────────────────────


def test_binance_error_handler_classifies_by_code() -> None:
    """Permanent order rejections must return ``skip_message``, not retry.

    Found by cross-audit: the handler matched only on message TEXT, so four
    permanent failures fell through to ``error_message``. Because
    ``loop_order_limit`` retries on exactly that sentinel
    (``while placeOrder == self.error_message``), a permanent rejection made
    it spin forever, re-placing the same doomed order every second:

      -4061 position side does not match the account's setting
      -1111 precision over the maximum for this asset
      -4164 order's notional below the minimum
      -2011 unknown order (on the cancel path)

    Matching on the numeric code is also more durable than the message,
    which Binance rewords between API versions.
    """
    from nexrade.sdk.future.binance import BinanceFutureSdk

    sdk = BinanceFutureSdk({'enable_cache': False, 'is_show_error': False,
                            'debug': True})

    permanent = [
        ('place_order',  '{"code":-2019,"msg":"Margin is insufficient."}'),
        ('place_order',  '{"code":-2018,"msg":"Balance is insufficient"}'),
        ('place_order',  '{"code":-2022,"msg":"ReduceOnly Order is rejected."}'),
        ('place_order',  '{"code":-4061,"msg":"Order\'s position side does not match user\'s setting."}'),
        ('place_order',  '{"code":-4062,"msg":"Invalid or improper reduceOnly value."}'),
        ('place_order',  '{"code":-1111,"msg":"Precision is over the maximum defined for this asset."}'),
        ('place_order',  '{"code":-1013,"msg":"Filter failure: MIN_NOTIONAL"}'),
        ('place_order',  '{"code":-4164,"msg":"Order\'s notional must be no smaller than 5.0"}'),
        ('cancel_order', '{"code":-2011,"msg":"Unknown order sent."}'),
        ('cancel_order', '{"code":-2013,"msg":"Order does not exist."}'),
    ]
    for func, payload in permanent:
        assert sdk._default_handle_error(func, Exception(payload)) == sdk.skip_message, payload

    # Transient failures MUST stay retryable - classifying these as skip
    # would silently abandon a recoverable order.
    transient = [
        ('place_order', '{"code":-1021,"msg":"Timestamp for this request is outside of the recvWindow."}'),
        ('place_order', '{"code":-1003,"msg":"Too many requests"}'),
        ('place_order', 'ConnectionError: timed out'),
    ]
    for func, payload in transient:
        assert sdk._default_handle_error(func, Exception(payload)) == sdk.error_message, payload


def test_binance_cancel_side_orders_uses_position_side_in_hedge() -> None:
    """Hedge-mode reduce intent lives in ``positionSide``, not ``reduceOnly``.

    Binance rejects ``reduceOnly`` in dual/hedge mode, so ``place_order``
    deliberately omits it and encodes the leg in ``positionSide``. The
    filter read ``reduceOnly`` unconditionally, which in hedge mode is
    absent on every order - so ``reduce=True`` matched NOTHING (a caller
    closing a position left its resting orders in place) and
    ``reduce=False`` also swept up the opposing leg's closing orders.
    """
    from nexrade.sdk.future.binance import BinanceFutureSdk

    sdk = BinanceFutureSdk({'enable_cache': False, 'is_show_error': False})
    cancelled = []
    sdk.cancel_order = lambda s, orderId=None, clientOid=None: cancelled.append(orderId)

    # One-way: positionSide is BOTH and reduceOnly is authoritative.
    sdk.get_pending_orders = lambda symbol=None: [
        {'symbol': 'BTCUSDT', 'orderId': 1, 'side': 'BUY', 'price': '60000',
         'reduceOnly': False, 'positionSide': 'BOTH'},
        {'symbol': 'BTCUSDT', 'orderId': 2, 'side': 'SELL', 'price': '70000',
         'reduceOnly': True, 'positionSide': 'BOTH'},
    ]
    for reduce, side, expected in ((False, 'BUY', [1]), (True, 'SELL', [2])):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)

    # Hedge: no reduceOnly field at all - the leg decides.
    sdk.get_pending_orders = lambda symbol=None: [
        {'symbol': 'BTCUSDT', 'orderId': 10, 'side': 'BUY', 'price': '60000',
         'positionSide': 'LONG'},    # opening the long
        {'symbol': 'BTCUSDT', 'orderId': 11, 'side': 'SELL', 'price': '70000',
         'positionSide': 'LONG'},    # closing the long
        {'symbol': 'BTCUSDT', 'orderId': 12, 'side': 'SELL', 'price': '71000',
         'positionSide': 'SHORT'},   # opening the short
        {'symbol': 'BTCUSDT', 'orderId': 13, 'side': 'BUY', 'price': '59000',
         'positionSide': 'SHORT'},   # closing the short
    ]
    for reduce, side, expected in ((False, 'BUY', [10]), (True, 'SELL', [11]),
                                   (False, 'SELL', [12]), (True, 'BUY', [13])):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)


def test_binance_place_order_hedge_vs_one_way() -> None:
    """``reduceOnly`` in one-way; ``positionSide`` in hedge - never both.

    Binance natively supports ``reduceOnly`` on futures (unlike OKX or
    WhiteBit, where it is unsupported), but rejects it in dual/hedge mode
    with -4062 REDUCE_ONLY_CONFLICT. A close keeps the leg it closes.
    """
    from nexrade.sdk.future.binance import BinanceFutureSdk
    import inspect

    one_way = BinanceFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert 'is_hedge' in inspect.signature(one_way.place_order).parameters
    sent = []
    one_way.session_auth.place_order = lambda p: sent.append(p) or {'orderId': 1}

    # One-way: reduceOnly carries the intent, no positionSide.
    one_way.place_order('BTCUSDT', 0.01, 60000, 'SELL', True, clientOid='A')
    assert sent[-1].get('reduceOnly') == 'true'
    assert 'positionSide' not in sent[-1]
    one_way.place_order('BTCUSDT', 0.01, 60000, 'BUY', False, clientOid='A')
    assert 'reduceOnly' not in sent[-1]

    # Hedge: positionSide carries the leg, reduceOnly must be absent.
    hedged = BinanceFutureSdk({'enable_cache': False, 'is_show_error': False,
                               'is_hedge_mode': True})
    sent.clear()
    hedged.session_auth.place_order = lambda p: sent.append(p) or {'orderId': 1}
    for side, reduce, expected in (('BUY', False, 'LONG'), ('SELL', True, 'LONG'),
                                   ('SELL', False, 'SHORT'), ('BUY', True, 'SHORT')):
        hedged.place_order('BTCUSDT', 0.01, 60000, side, reduce, clientOid='A')
        assert sent[-1]['positionSide'] == expected, (side, reduce, sent[-1])
        assert 'reduceOnly' not in sent[-1], sent[-1]


def test_binance_position_endpoint_stays_on_v2() -> None:
    """``get_positions`` must stay on v2 until v3 carries leverage/marginType.

    Binance announced v2 deprecation (2024-07-24) with no sunset date, and
    v3 is NOT a drop-in: it omits ``leverage`` and ``marginType``, both of
    which the unified position schema reports. Silently switching would zero
    those two fields on every position. This pins the choice so an
    "upgrade to v3" refactor has to confront the trade-off.
    """
    import inspect
    from nexrade.api.binance import BinanceFutureApi

    src = inspect.getsource(BinanceFutureApi.get_positions)
    assert '/fapi/v2/positionRisk' in src
    # And the reasoning must be recorded, not just the version.
    assert 'leverage' in src and 'marginType' in src


@pytest.mark.integration
def test_binance_ticker_bid_ask_merged_from_book_ticker() -> None:
    """The board carries a live book from the merged bookTicker feed.

    ``/ticker/24hr`` has no bid/ask, so ``get_tickers_normalize`` merges the
    bulk ``/ticker/bookTicker`` route. An offline test already pins the merge
    and its failure fallback (tests/test_book_ticker_regressions.py); this one
    pins the live contract so a broken merge or a field accidentally mapped
    into the price slots shows up at integration time.
    """
    sdk = nexrade.future_exchange('binance')
    rows = sdk.get_tickers_normalize()
    if not rows:
        pytest.skip('binance tickers unavailable')
    by_symbol = {r['symbol']: r for r in rows}
    assert 'BTCUSDT' in by_symbol
    btc = by_symbol['BTCUSDT']
    # The fields the 24hr endpoint provides must be populated and coherent.
    assert btc['lastPrice'] > 0
    assert btc['highPrice'] >= btc['lastPrice'] >= btc['lowPrice']
    assert btc['volume'] > 0 and btc['quoteVolume'] > 0
    assert btc['timestamp'] > 10 ** 12
    # priceChange must reconcile against open.
    assert abs((btc['lastPrice'] - btc['openPrice']) - btc['priceChange']) < 1e-6
    # Book is merged in: both sides positive, uncrossed, and priced near the
    # last trade. Volume/quoteVolume mapped into a price slot would fail the
    # proximity check by orders of magnitude.
    bid, ask = btc['bidPrice'], btc['askPrice']
    assert bid > 0 and ask > 0
    assert bid <= ask
    assert abs(bid - btc['lastPrice']) / btc['lastPrice'] < 0.2
    assert abs(ask - btc['lastPrice']) / btc['lastPrice'] < 0.2


# ── 19. CoinEx cross-audit regressions ─────────────────────────────────


def test_coinex_position_uses_real_field_names() -> None:
    """CoinEx position fields are snake_case and mostly non-default.

    Found by cross-audit against CoinEx's own V2 docs: the mapping read
    ``avg_price`` and ``mark_price``, **neither of which exists** on
    ``/v2/futures/pending-position``. The real names are ``avg_entry_price``
    and ``settle_price``. An entry price of 0 is the worst of the three,
    because any PnL or position-sizing calculation derived from it is
    silently wrong rather than obviously broken.

    ``created_at``/``updated_at`` are epoch ms but not among the shared
    helper's default timestamp keys, so the timestamp was 0 too.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.coinex import CoinexFutureSdk

    sdk = CoinexFutureSdk({'enable_cache': False, 'is_show_error': False})
    # Verbatim from CoinEx's documented pending-position response.
    sdk.my_position = MagicMock(return_value={'code': 0, 'data': [
        {"position_id": 927266133, "market": "CETUSDT", "market_type": "FUTURES",
         "side": "long", "margin_mode": "cross", "open_interest": "1000000",
         "close_avbl": "1000000", "unrealized_pnl": "8391.12",
         "realized_pnl": "110396.83", "avg_entry_price": "0.0631",
         "leverage": "10", "margin_avbl": "210396.83", "liq_price": "0.05679",
         "bkr_price": "0.053635", "settle_price": "0.06817",
         "settle_value": "1291322.83", "created_at": 1691482451000,
         "updated_at": 1691482451000},
        {"position_id": 2, "market": "BTCUSDT", "side": "short",
         "margin_mode": "isolated", "close_avbl": "0.5",
         "avg_entry_price": "60000", "settle_price": "59000",
         "liq_price": "66000", "leverage": "5", "unrealized_pnl": "-120",
         "settle_value": "29500", "updated_at": 1691482451000},
    ]})
    out = sdk.my_position_normalize()
    assert len(out) == 2
    by_symbol = {r['symbol']: r for r in out}

    cet = by_symbol['CETUSDT']
    assert cet['entryPrice'] == 0.0631        # avg_entry_price, not avg_price
    assert cet['markPrice'] == 0.06817        # settle_price, not mark_price
    assert cet['timestamp'] == 1691482451000  # updated_at
    assert cet['liquidationPrice'] == 0.05679  # liq_price, NOT bkr_price
    assert cet['unrealizedPnl'] == 8391.12
    assert cet['notional'] == 1291322.83      # settle_value
    assert cet['side'] == 'long'
    assert cet['marginMode'] == 'cross'
    assert cet['contracts'] == 1000000.0      # close_avbl

    btc = by_symbol['BTCUSDT']
    assert btc['side'] == 'short'
    assert btc['marginMode'] == 'isolated'
    assert btc['entryPrice'] == 60000.0


def test_coinex_signing_matches_documented_algorithm() -> None:
    """CoinEx v2 signs ``HMAC-SHA256(secret, method + path + body + timestamp)``.

    Reproduces the algorithm from CoinEx's authorization docs verbatim,
    including the ``latin-1`` encoding and lowercase hex. A plausible-looking
    variant — appending the secret to the payload and plain-hashing it,
    ``sha256(prepared + nonce + secret)`` — is a DIFFERENT algorithm; the
    docs specify HMAC with the secret as the KEY. Live probing cannot
    arbitrate (CoinEx rejects the api-key before checking the signature),
    so the docs are the authority here.
    """
    import hashlib
    import hmac
    import time
    from nexrade.api.coinex import CoinexFutureApi

    secret = 'TESTSECRET'
    api = CoinexFutureApi('KEY', secret)

    captured = {}
    class FakeResp:
        headers = {}
        status_code = 200
        def json(self): return {'code': 0}
    class FakeScraping:
        def request(self, method, url, headers=None, params=None, data=None,
                    timeout=None, proxies=None):
            captured['headers'] = headers
            captured['data'] = data
            return FakeResp()
        def get(self, *a, **k): return FakeResp()
        def post(self, *a, **k): return FakeResp()
    api.scraping = FakeScraping()
    # Signed calls route through the sticky pyureq session (repo-wide
    # pattern); `scraping` is only used for public reads.
    api.session = FakeScraping()

    real_time = time.time
    time.time = lambda: 1700490703.564
    try:
        api.sign_request('GET', '/v2/futures/pending-order',
                         {'market': 'BTCUSDT', 'market_type': 'FUTURES'})
    finally:
        time.time = real_time

    prepared = ('GET' + '/v2/futures/pending-order'
                '?market=BTCUSDT&market_type=FUTURES' + '1700490703564')
    expected = hmac.new(bytes(secret, 'latin-1'),
                        msg=bytes(prepared, 'latin-1'),
                        digestmod=hashlib.sha256).hexdigest().lower()
    assert captured['headers']['X-COINEX-SIGN'] == expected
    assert captured['headers']['X-COINEX-TIMESTAMP'] == '1700490703564'
    assert set(captured['headers']) >= {'X-COINEX-KEY', 'X-COINEX-SIGN',
                                        'X-COINEX-TIMESTAMP'}
    # Guard against a silent switch to the plain-hash variant.
    plain_hash_variant = hashlib.sha256(
        (prepared + secret).encode()).hexdigest()
    assert captured['headers']['X-COINEX-SIGN'] != plain_hash_variant


def test_coinex_reduce_routes_to_close_position_without_side() -> None:
    """Reduce-only goes to ``/futures/close-position``, which takes NO side.

    CoinEx has no ``reduceOnly`` flag: ``/futures/order`` requires ``side``,
    while ``/futures/close-position`` omits it entirely and closes whatever
    position exists. Sending ``side`` on the close endpoint, or routing a
    close through ``/futures/order``, would open an opposing position
    instead of closing.
    """
    from nexrade.sdk.future.coinex import CoinexFutureSdk

    sdk = CoinexFutureSdk({'enable_cache': False, 'is_show_error': False})
    orders, closes = [], []
    sdk.session_auth.place_order = lambda p: orders.append(p) or {
        'code': 0, 'data': {'order_id': 1}}
    sdk.session_auth.close_position = lambda p: closes.append(p) or {
        'code': 0, 'data': {'order_id': 2}}

    # Opening -> /futures/order WITH side.
    sdk.place_order('BTCUSDT', 1, 60000, 'buy', False, clientOid='A')
    assert len(orders) == 1 and not closes
    assert orders[-1]['side'] == 'buy'
    assert orders[-1]['market_type'] == 'FUTURES'

    # Closing -> /futures/close-position WITHOUT side.
    sdk.place_order('BTCUSDT', 1, 60000, 'sell', True, clientOid='A')
    assert len(closes) == 1
    assert 'side' not in closes[-1], closes[-1]
    assert closes[-1]['market_type'] == 'FUTURES'
    assert closes[-1]['market'] == 'BTCUSDT'


def test_coinex_ticker_derives_change_from_open() -> None:
    """CoinEx's ticker has no change field - it must be derived.

    The old docstring claimed fields (``sign``, ``amount24h``, ``volume24h``,
    ``bid1_price``) that do NOT exist in the v2 response, so change and
    percent both resolved to a misleading 0.0 on markets that clearly moved.
    ``open`` and ``last`` are both present, so the change is derivable.

    bid/ask/timestamp genuinely are absent from this feed, so those staying
    0 is honest; top-of-book comes from get_orderbook/get_price.
    """
    from unittest.mock import MagicMock
    from nexrade.sdk.future.coinex import CoinexFutureSdk

    sdk = CoinexFutureSdk({'enable_cache': False, 'is_show_error': False})
    # A real /v2/futures/ticker row.
    sdk.get_tickers = MagicMock(return_value={'code': 0, 'data': [
        {'market': 'BTCUSDT', 'last': '64649', 'open': '64158',
         'close': '64649', 'high': '64980', 'low': '63865',
         'volume': '970.118', 'value': '62617841.2658',
         'index_price': '64694.12', 'mark_price': '64646'},
    ]})
    rows = sdk.get_tickers_normalize()
    assert len(rows) == 1
    btc = rows[0]
    assert btc['symbol'] == 'BTCUSDT'
    assert btc['lastPrice'] == 64649.0
    assert btc['openPrice'] == 64158.0
    assert btc['volume'] == 970.118          # `volume` is BASE
    assert btc['quoteVolume'] == 62617841.2658  # `value` is QUOTE
    # Derived change must reconcile against open.
    assert abs(btc['priceChange'] - 491.0) < 1e-9
    assert abs(btc['priceChangePercent'] - (491.0 / 64158.0 * 100)) < 1e-9
    # And it must not be the misleading zero.
    assert btc['priceChange'] != 0.0


# ── 20. BingX cross-audit regressions ──────────────────────────────────


def test_bingx_signature_goes_in_query_not_header() -> None:
    """BingX carries the signature as ``&signature=`` in the QUERY STRING.

    Found by cross-audit: the client sent it as an ``X-BX-SIGNATURE`` header,
    a header that appears **zero** times in BingX's own 746KB docs bundle,
    while ``&signature=`` appears 23 times and every official example (curl
    and Go) appends it to the URL with only ``X-BX-APIKEY`` as a header. The
    request therefore arrived effectively unsigned and **every authenticated
    call failed**. Live probing cannot arbitrate - BingX rejects the api-key
    before checking the signature - so the docs are the authority.

    The URL is also built by hand rather than via ``params=`` so requests
    cannot re-encode or reorder the query out from under the signature.
    """
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode
    from nexrade.api.bingx import BingXFutureApi

    api = BingXFutureApi('KEY', 'SECRET')
    captured = {}
    class FakeResp:
        headers = {}
        status_code = 200
        def json(self): return {'code': 0}
    class FakeSession:
        # Signed calls route through the sticky pyureq session (mirrors the
        # spot client); `scraping` is only used for public reads.
        def request(self, method, url, headers=None, params=None,
                    timeout=None, proxies=None):
            captured['url'] = url
            captured['headers'] = headers
            captured['params'] = params
            return FakeResp()
    api.session = FakeSession()

    real_time = time.time
    time.time = lambda: 1700000000.0
    try:
        api.sign_request('DELETE', '/openApi/swap/v2/trade/batchOrders',
                         {'symbol': 'BTC-USDT', 'orderIdList': '[1,2]'})
    finally:
        time.time = real_time

    query = urlencode({'symbol': 'BTC-USDT', 'orderIdList': '[1,2]',
                       'timestamp': '1700000000000'})
    expected = hmac.new(b'SECRET', query.encode(), hashlib.sha256).hexdigest()
    assert f'signature={expected}' in captured['url']
    assert 'X-BX-SIGNATURE' not in captured['headers']
    assert 'X-BX-APIKEY' in captured['headers']
    # params must NOT be handed to requests, or it would rebuild the query.
    assert captured['params'] is None


def test_bingx_and_htx_futures_use_pyureq_for_authenticated_calls() -> None:
    """Authenticated calls must go through ``self.session`` (pyureq).

    Both futures clients were the only ones still routing SIGNED traffic
    through the public ``self.scraping`` library — no ``pyureq.Session`` at
    all — while their own SPOT counterparts (and every other client in the
    package) already split the two: configurable ``scraping`` for public
    reads, sticky pyureq ``session`` for authenticated ones. That split is
    the documented convention (see ``nexrade/api/mexc/v1/future.py``), so the
    signed path must not fall back to the public transport.
    """
    import inspect
    from nexrade.api.bingx import BingXFutureApi
    from nexrade.api.htx.v1.future import HTXFutureApi

    for cls in (BingXFutureApi, HTXFutureApi):
        api = cls('KEY', 'SECRET') if cls is BingXFutureApi else cls('KEY', 'SECRET', '')
        assert api.session is not None, f'{cls.__name__} has no pyureq session'

        signed = inspect.getsource(cls.sign_request)
        assert 'self.session' in signed, f'{cls.__name__}.sign_request must call self.session'
        assert 'self.scraping' not in signed, \
            f'{cls.__name__}.sign_request must NOT use self.scraping'

        # Public reads keep the configurable transport.
        public = inspect.getsource(cls.public_request)
        assert 'self.scraping' in public, \
            f'{cls.__name__}.public_request must keep using self.scraping'


def test_bingx_signed_url_is_not_re_encoded_by_the_transport() -> None:
    """The signed query string must reach the wire byte-for-byte.

    BingX signs ``urlencode(params)`` and appends ``&signature=`` to it, so
    the transport must NOT re-encode or re-order the query — a second
    encoding pass (``params=``) would change the bytes and invalidate the
    signature. The URL is therefore assembled by hand and the request goes
    out with no ``params`` at all.
    """
    import inspect
    from nexrade.api.bingx import BingXFutureApi

    src = inspect.getsource(BingXFutureApi.sign_request)
    # The REQUEST call must not hand the transport a params dict — that would
    # make it rebuild (and re-encode) the query out from under the signature.
    call = src.split('self.session.request(', 1)[1]
    call = call.split(')', 1)[0]
    assert 'params' not in call, f'signed BingX calls must not pass params: {call}'
    assert '&signature=' in src, 'the signature must ride the query string'


def test_bingx_endpoint_paths_exist() -> None:
    """Four endpoint paths were fabricated and had to be corrected.

    None of these appear in BingX's docs bundle OR in the reference client:

      trade/cancelAllOrders   -> DELETE trade/allOpenOrders
      trade/batchCancelOrder  -> DELETE trade/batchOrders (same path as POST)
      trade/setLeverage       -> POST   trade/leverage
      user/positionHistory    -> GET    trade/positionHistory

    A wrong path is a 404 on every call, so this pins the corrected set.
    """
    import inspect
    from nexrade.api.bingx import BingXFutureApi

    expected = {
        'cancel_all_orders':    ('DELETE', '/openApi/swap/v2/trade/allOpenOrders'),
        'batch_cancel_order':   ('DELETE', '/openApi/swap/v2/trade/batchOrders'),
        'set_leverage':         ('POST',   '/openApi/swap/v2/trade/leverage'),
        'get_position_history': ('GET',    '/openApi/swap/v2/trade/positionHistory'),
    }
    for name, (verb, path) in expected.items():
        src = inspect.getsource(getattr(BingXFutureApi, name))
        assert f'"{verb}"' in src, (name, verb, src)
        assert path in src, (name, path)
    # And no fabricated path may appear in an actual sign_request CALL.
    # (The docstrings deliberately name the old wrong paths to explain the
    # fix, so only executable lines are checked.)
    whole = inspect.getsource(BingXFutureApi)
    call_lines = [l for l in whole.splitlines()
                  if 'sign_request(' in l or 'public_request(' in l]
    for bogus in ('trade/cancelAllOrders', 'trade/batchCancelOrder',
                  'trade/setLeverage', 'user/positionHistory'):
        assert not any(bogus in l for l in call_lines), bogus


def test_bingx_is_always_two_way() -> None:
    """BingX has no one-way mode: ``positionSide`` is LONG/SHORT only.

    17 separate ``positionSide`` parameter definitions in BingX's docs bundle
    all say LONG/SHORT; ``BOTH`` appears **zero** times, ``reduceOnly``
    appears **zero** times, and no endpoint switches position mode. The old
    one-way branch sent ``positionSide=BOTH`` plus ``reduceOnly`` on every
    order - two fields BingX does not define.

    The documented open/close table is::

        open  / buy  LONG : side=BUY  & positionSide=LONG
        close / sell LONG : side=SELL & positionSide=LONG
        open  / sell SHORT: side=SELL & positionSide=SHORT
        close / buy  SHORT: side=BUY  & positionSide=SHORT
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk
    import inspect

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    # Fixed trait, not configurable - a caller cannot fake one-way.
    assert sdk.is_hedge_mode is True
    ignored = BingXFutureSdk({'enable_cache': False, 'is_show_error': False,
                              'is_hedge_mode': False})
    assert ignored.is_hedge_mode is True
    assert 'is_hedge' in inspect.signature(sdk.place_order).parameters

    sent = []
    sdk.session_auth.place_order = lambda p: sent.append(p) or {
        'code': 0, 'data': {'order': {'orderId': 1}}}

    for side, reduce, expected in (('BUY', False, 'LONG'), ('SELL', True, 'LONG'),
                                   ('SELL', False, 'SHORT'), ('BUY', True, 'SHORT')):
        sdk.place_order('BTCUSDT', 1, 60000, side, reduce, clientOid='A')
        assert sent[-1]['positionSide'] == expected, (side, reduce, sent[-1])
        assert 'reduceOnly' not in sent[-1], sent[-1]
        assert sent[-1]['positionSide'] in ('LONG', 'SHORT')

    # is_hedge must be inert - both legs of the flag produce the same payload.
    sent.clear()
    sdk.place_order('BTCUSDT', 1, 60000, 'BUY', False, clientOid='A', is_hedge=True)
    sdk.place_order('BTCUSDT', 1, 60000, 'BUY', False, clientOid='A', is_hedge=False)
    assert sent[0] == sent[1]


def test_bingx_cancel_side_orders_uses_position_side() -> None:
    """Reduce intent comes from ``positionSide``; BingX has no ``reduceOnly``.

    The filter tested a ``reduceOnly`` field BingX never returns, so
    ``reduce=True`` matched NOTHING (a caller closing a position left its
    resting orders in place) and ``reduce=False`` additionally swept up the
    opposing leg's closing order.
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    cancelled = []
    sdk.cancel_orders = lambda s, orderId=None, clientOid=None: cancelled.extend(orderId or [])
    sdk.get_pending_orders = lambda symbol=None, delay=-1: {'code': 0, 'data': {'orders': [
        {'symbol': 'BTC-USDT', 'orderId': 10, 'side': 'BUY',
         'price': '60000', 'positionSide': 'LONG'},    # opening the long
        {'symbol': 'BTC-USDT', 'orderId': 11, 'side': 'SELL',
         'price': '70000', 'positionSide': 'LONG'},    # closing the long
        {'symbol': 'BTC-USDT', 'orderId': 12, 'side': 'SELL',
         'price': '71000', 'positionSide': 'SHORT'},   # opening the short
        {'symbol': 'BTC-USDT', 'orderId': 13, 'side': 'BUY',
         'price': '59000', 'positionSide': 'SHORT'},   # closing the short
    ]}}
    for reduce, side, expected in ((False, 'BUY', [10]), (True, 'SELL', [11]),
                                   (False, 'SELL', [12]), (True, 'BUY', [13])):
        cancelled.clear()
        sdk.cancel_side_orders('BTCUSDT', reduce, side)
        assert cancelled == expected, (reduce, side, cancelled)


def test_bingx_batch_cancel_and_leverage_params() -> None:
    """``orderIdList`` / ``clientOrderIdList``, and leverage is per-leg.

    The batch-cancel body documents ``orderIdList`` (a list of int64) and
    ``clientOrderIdList`` - note the lower-case ``d`` in ``clientOrderId``.
    The previous ``ClientOrderIDList`` matched nothing BingX sends, so
    cancelling by client oid was a silent no-op. The older
    ``orderIds``/``clientOrderIds`` comma-strings are not parameters BingX
    defines at all.

    ``POST trade/leverage`` also takes a ``side`` of LONG/SHORT. BingX is
    always two-way, so leverage is per-leg and omitting ``side`` leaves one
    leg on its old value.
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    sent = []
    sdk.session_auth.batch_cancel_order = lambda p: sent.append(p) or {'code': 0, 'data': {}}

    sdk.cancel_orders('BTCUSDT', [111, 222])
    assert sent[-1]['orderIdList'] == '[111,222]'
    assert 'orderIds' not in sent[-1]

    sdk.cancel_orders('BTCUSDT', [], ['abc', 'def'])
    assert sent[-1]['clientOrderIdList'] == '["abc","def"]'
    assert 'ClientOrderIDList' not in sent[-1], 'regressed to the wrong spelling'
    assert 'clientOrderIds' not in sent[-1]

    # Leverage must be applied to both legs.
    lev = []
    sdk.session_auth.set_leverage = lambda p: lev.append(p) or {'code': 0, 'data': {}}
    sdk.set_leverage('BTCUSDT', 10)
    assert [p['side'] for p in lev] == ['LONG', 'SHORT']
    assert all(p['leverage'] == '10' for p in lev)
    assert all(p['symbol'] == 'BTC-USDT' for p in lev)


def test_bingx_place_order_param_names() -> None:
    """``clientOrderId`` (not ``newClientOrderId``) and post-only via timeInForce.

    Two silently-ignored params found in the 2026-10 audit:

    * swap names the client id ``clientOrderId`` (only *spot* uses
      ``newClientOrderId``), so every generated oid was dropped;
    * there is no ``postOnly`` parameter - post-only is the **value**
      ``PostOnly`` of ``timeInForce`` - so ``force='post_only'`` went
      through as a plain GTC order, taking liquidity it should have avoided.
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    sent = []
    sdk.session_auth.place_order = lambda p: sent.append(p) or {'code': 0, 'data': {'orderId': 1}}

    sdk.place_order('BTCUSDT', 1, 80000, 'BUY', reduce=False, force='post_only')
    assert sent[-1]['clientOrderId'], 'client oid must be sent under clientOrderId'
    assert 'newClientOrderId' not in sent[-1], 'swap does not accept newClientOrderId'
    assert sent[-1]['timeInForce'] == 'PostOnly'
    assert 'postOnly' not in sent[-1], 'there is no postOnly param on BingX swap'
    assert sent[-1]['positionSide'] == 'LONG'

    sdk.place_order('BTCUSDT', 1, 0, 'SELL', reduce=True, force='gtc', orderType='market')
    assert sent[-1]['timeInForce'] == 'GTC'
    assert 'price' not in sent[-1], 'MARKET must not carry a price'


def test_bingx_get_order_matches_client_oid_case_insensitively() -> None:
    """BingX "converts this field to lowercase" on store.

    ``place_order`` generates an UPPER-case id (``LIMITBTCUSDT1234``), so an
    exact match against the stored lower-case id never found the order and
    ``get_order`` raised "Order not found" for every client-oid lookup.
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    oid = 'LIMITBTCUSDT1234567890'
    sdk.session_auth.get_open_orders = lambda p: {
        'code': 0, 'data': {'orders': [
            {'symbol': 'BTC-USDT', 'orderId': 99, 'side': 'BUY', 'positionSide': 'LONG',
             'status': 'PENDING', 'price': '1', 'clientOrderId': oid.lower()}]}}
    sdk.session_auth.get_history_orders = lambda p: {'code': 0, 'data': {'orders': []}}

    found = sdk.get_order('BTCUSDT', clientOid=oid)
    assert sdk.is_success(found), found
    assert found['data']['orderId'] == 99


def test_bingx_order_list_unwraps_every_documented_shape() -> None:
    """``data`` may be a list, or nest under ``orders`` / ``success`` / ``order``."""
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert sdk._order_list({'code': 0, 'data': [{'orderId': 1}]}) == [{'orderId': 1}]
    assert sdk._order_list({'code': 0, 'data': {'orders': [{'orderId': 2}]}}) == [{'orderId': 2}]
    assert sdk._order_list({'code': 0, 'data': {'success': [{'orderId': 3}]}}) == [{'orderId': 3}]
    assert sdk._order_list({'code': 0, 'data': {'order': {'orderId': 4}}}) == [{'orderId': 4}]
    for empty in ({'code': 0, 'data': []}, {'code': 0, 'data': {}}, None, 'x'):
        assert sdk._order_list(empty) == []


def test_bingx_depth_limit_snaps_to_allowed_levels() -> None:
    """BingX swap depth accepts ONLY {5,10,20,50,100,500,1000}.

    A live sweep of 1..60 plus 100/150/200/300 rejected every other value
    with ``109400 Invalid parameters, err:limit`` - so the SDK's own default
    of 150 always failed and returned the error sentinel. (Spot is laxer and
    takes any integer 1..1000; swap is not.)
    """
    from nexrade.sdk.future.bingx import _clamp_depth_level

    assert _clamp_depth_level(5) == 5
    assert _clamp_depth_level(20) == 20
    assert _clamp_depth_level(150) == 100      # the SDK default, previously a 109400
    assert _clamp_depth_level(1) == 5          # floored, not rejected
    assert _clamp_depth_level(1000) == 1000
    assert _clamp_depth_level(5000) == 1000
    assert _clamp_depth_level("bogus") == 20

    from nexrade.sdk.future.bingx import BingXFutureSdk
    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})
    book = sdk.get_orderbook("BTC-USDT")          # default limit=150
    assert sdk.is_success(book), book
    assert len(book['data']['bids']) > 0


def test_bingx_precision_step_comes_from_size_not_precision() -> None:
    """``size`` is authoritative for the order-quantity step.

    It is NOT always ``10**-quantityPrecision``: 138 of 1246 live contracts
    disagree, and DOGE / XRP / ADA ship ``quantityPrecision: 0`` with
    ``size: 1`` - so deriving the step from the precision reported
    ``minStepQty: 0`` for 134 contracts, an unplaceable order size.
    """
    from nexrade.sdk.future.bingx import BingXFutureSdk

    sdk = BingXFutureSdk({'enable_cache': False, 'is_show_error': False})

    def _contracts(*rows):
        return {'code': 0, 'data': list(rows)}

    base = {'symbol': 'X-USDT', 'pricePrecision': 1, 'quantityPrecision': 0,
            'tradeMinUSDT': 2, 'tradeMinQuantity': 1, 'status': 1,
            'apiStateOpen': 'true', 'apiStateClose': 'true'}

    sdk.get_symbol_details = lambda delay=-1: _contracts(
        {**base, 'size': '1'},                              # precision 0, real size 1
        {**base, 'symbol': 'Y-USDT', 'size': '0.001', 'quantityPrecision': 3},
        {**base, 'symbol': 'Z-USDT', 'status': 25},          # delisted
        {**base, 'symbol': 'W-USDT', 'apiStateOpen': 'false'},  # API orders off
    )
    p = sdk.get_precision()
    assert p['XUSDT']['minStepQty'] == 1, p['XUSDT']
    assert p['XUSDT']['sizeMultiplier'] == 1
    assert p['YUSDT']['minStepQty'] == 0.001
    assert p['ZUSDT']['allowTradingAPI'] is False        # status != 1
    assert p['WUSDT']['allowTradingAPI'] is False        # apiStateOpen false
    assert p['XUSDT']['allowTradingAPI'] is True
    # allowTradingAPI is present on every entry and is a real bool.
    assert all(isinstance(v['allowTradingAPI'], bool) for v in p.values())


# ── 21. Poloniex futures SDK ────────────────────────────────────────────


def test_poloniex_lazy_class_loading() -> None:
    from nexrade.sdk.future.poloniex import PoloniexFutureSdk
    assert PoloniexFutureSdk is not None


def test_poloniex_factory() -> None:
    """``future_exchange("poloniex")`` builds the SDK; canonical symbols pass."""
    sdk = nexrade.future_exchange("poloniex")
    assert type(sdk).__name__ == "PoloniexFutureSdk"
    assert sdk.exchange == "poloniex"
    assert sdk.market_type == "FUTURE"


def test_poloniex_registry_entry() -> None:
    module_path, class_name = _REGISTRY["poloniex"]
    assert module_path == "nexrade.sdk.future.poloniex"
    assert class_name == "PoloniexFutureSdk"


def test_poloniex_aggregator_listing(futures_poloniex: nexrade.Futures) -> None:
    assert "poloniex" in futures_poloniex.list()


def test_poloniex_aggregator_has(futures_poloniex: nexrade.Futures) -> None:
    assert futures_poloniex.has("poloniex") is True


def test_poloniex_is_success_envelope() -> None:
    """Poloniex v3 wraps every response in ``{code, msg, data}``; only 200 passes."""
    sdk = nexrade.future_exchange("poloniex")
    assert sdk.is_success({"code": 200, "data": []}) is True
    assert sdk.is_success({"code": "200", "msg": "Success"}) is True
    assert sdk.is_success({"code": 40001, "msg": "Invalid Apikey or Signature."}) is False
    for bad in (None, [], "x", {}, {"code": None}):
        assert sdk.is_success(bad) is False


def test_poloniex_hedge_mode_configurable() -> None:
    """``is_hedge_mode`` is config-driven (default one-way), unlike fixed
    traits on xt/bingx/weex. posSide derives per-order from side+reduce."""
    sdk = nexrade.future_exchange("poloniex")
    assert sdk.is_hedge_mode is False
    hedged = nexrade.future_exchange("poloniex", {"is_hedge_mode": True})
    assert hedged.is_hedge_mode is True


@pytest.mark.integration
def test_poloniex_get_price_btc() -> None:
    """Fetch BTC price from Poloniex (public, no auth)."""
    sdk = nexrade.future_exchange("poloniex")
    price = sdk.get_price("BTCUSDT")
    assert price > 0


@pytest.mark.integration
def test_poloniex_get_tickers(futures_poloniex: nexrade.Futures) -> None:
    """Verify tickers endpoint returns a populated envelope (raw passthrough)."""
    sdk = futures_poloniex.poloniex
    tickers = sdk.get_tickers(delay=-1)
    assert sdk.is_success(tickers)
    assert isinstance(tickers["data"], list)
    assert len(tickers["data"]) > 0


@pytest.mark.integration
def test_poloniex_symbol_details(futures_poloniex: nexrade.Futures) -> None:
    """Verify instruments load; Poloniex nests them under data."""
    sdk = futures_poloniex.poloniex
    details = sdk.get_symbol_details(delay=-1)
    assert isinstance(details, dict)
    assert details.get("code") == 200
    assert len(details["data"]) > 0


@pytest.mark.integration
def test_poloniex_orderbook_normalize() -> None:
    """Fetch a normalized orderbook; bids must stay below asks."""
    sdk = nexrade.future_exchange("poloniex")
    book = sdk.get_orderbook_normalize("BTCUSDT", limit=5)
    if not isinstance(book, dict) or "bids" not in book:
        pytest.skip("poloniex orderbook unavailable")
    assert len(book["bids"]) > 0 and len(book["asks"]) > 0
    assert book["bids"][0][0] < book["asks"][0][0]


# ── MEXC futures precision ──────────────────────────────────────────────

# Live-shaped payloads (contract.mexc.com, 2026-09-14). The detail endpoint
# carries NO price field at all (no lastPrice/indexPrice on any of the ~1192
# contracts), so mintradeUSDT has to be priced off the ticker's ``bid1`` —
# which is a BARE FLOAT here, not the nested spot book shape.
_MEXC_CONTRACTS = {'success': True, 'code': 0, 'data': [
    {'symbol': 'BTC_USDT', 'contractSize': 0.0001, 'minVol': 1, 'maxVol': 400000,
     'volUnit': 1, 'volScale': 0, 'priceUnit': 0.1, 'priceScale': 1,
     'minLeverage': 1, 'maxLeverage': 500, 'apiAllowed': True},
    {'symbol': 'SHIB_USDT', 'contractSize': 1000, 'minVol': 1, 'maxVol': 150000000,
     'volUnit': 1, 'volScale': 0, 'priceUnit': 1e-09, 'priceScale': 9,
     'minLeverage': 1, 'maxLeverage': 300, 'apiAllowed': False},
    # No bid (book is empty) — must fall back to lastPrice.
    {'symbol': 'NEW_USDT', 'contractSize': 1, 'minVol': 10, 'maxVol': None,
     'volUnit': 1, 'volScale': 0, 'priceUnit': 0.001, 'priceScale': 3,
     'minLeverage': 1, 'maxLeverage': 50, 'apiAllowed': True},
]}
_MEXC_TICKERS = {'success': True, 'code': 0, 'data': [
    {'symbol': 'BTC_USDT', 'lastPrice': 77743.2, 'bid1': 77743.1, 'ask1': 77743.2},
    {'symbol': 'SHIB_USDT', 'lastPrice': 5.238e-06, 'bid1': 5.236e-06, 'ask1': 5.237e-06},
    {'symbol': 'NEW_USDT', 'lastPrice': 2.5, 'bid1': 0, 'ask1': 2.5},
]}


def _mexc_future_sdk(monkeypatch, contracts=_MEXC_CONTRACTS, tickers=_MEXC_TICKERS):
    from nexrade.sdk.future.mexc import MexcFutureSdk

    sdk = MexcFutureSdk({'enable_cache': False, 'is_show_error': False})
    monkeypatch.setattr(sdk, 'get_symbol_details', lambda delay=-1: contracts)
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay=-1: tickers)
    return sdk


def test_mexc_precision_mintradeUSDT_is_quote_notional(monkeypatch) -> None:
    """``mintradeUSDT`` is the minimum order value in USDT, not a contract count.

    It used to be ``minVol x contractSize`` (a base quantity) — 0.0001 for
    BTC_USDT — which read as a 0.0001 USDT floor and let every undersized
    order through the notional check. The base quantity now lives in
    ``mintradingQty`` (the same unit ``maxtradingQty`` reports) and the USDT
    field is that quantity priced off the live bid.
    """
    sdk = _mexc_future_sdk(monkeypatch)
    precision = sdk.get_precision()

    btc = precision['BTCUSDT']
    assert btc['mintradingQty'] == pytest.approx(0.0001)      # 1 contract x 0.0001
    assert btc['mintradeUSDT'] == pytest.approx(7.77431)      # 0.0001 x 77743.1 bid
    assert btc['maxtradingQty'] == pytest.approx(40.0)        # 400000 x 0.0001
    assert btc['sizeMultiplier'] == pytest.approx(0.0001)
    # maxtradingQty is already base units, so the max position notional is
    # qty x bid. The maxtradingQty / sizeMultiplier x price reading (a
    # contract count x a per-coin price) is 1/contractSize off — 3.1e10 here.
    assert btc['maxPositionUSDT'] == pytest.approx(40.0 * 77743.1)
    assert btc['maxPositionUSDT'] < 1e7

    shib = precision['SHIBUSDT']
    assert shib['mintradingQty'] == pytest.approx(1000.0)     # 1 contract x 1000
    assert shib['mintradeUSDT'] == pytest.approx(0.005236)
    assert shib['allowTradingAPI'] is False                   # apiAllowed=False
    # contractSize 1000 -> the wrong reading would be 1000x too SMALL here.
    assert shib['maxPositionUSDT'] == pytest.approx(1.5e11 * 5.236e-06)

    # No bid on the book -> lastPrice, so the notional is still real.
    new = precision['NEWUSDT']
    assert new['mintradingQty'] == pytest.approx(10.0)
    assert new['mintradeUSDT'] == pytest.approx(25.0)
    assert new['maxtradingQty'] is None
    assert new['maxPositionUSDT'] == 0.0                    # maxVol missing


def test_mexc_precision_takes_symbol_and_delay_like_spot(monkeypatch) -> None:
    """Signature parity with ``nexrade.sdk.spot.mexc.get_precision``.

    Call sites pass the unified ``BTCUSDT`` while the contract list is keyed
    ``BTC_USDT``, so the single-symbol path has to reformat — and the output
    key is the unified form too (no underscore), matching the spot SDK. A
    symbol that is
    not listed returns an empty map (public methods never raise), and a dead
    contract feed or ticker feed must not blow up the caller.
    """
    import inspect

    from nexrade.sdk.future.mexc import MexcFutureSdk
    from nexrade.sdk.spot.mexc import MexcSpotSdk

    assert (list(inspect.signature(MexcFutureSdk.get_precision).parameters)
            == list(inspect.signature(MexcSpotSdk.get_precision).parameters))

    sdk = _mexc_future_sdk(monkeypatch)
    assert list(sdk.get_precision('BTCUSDT')) == ['BTCUSDT']
    assert list(sdk.get_precision('btc_usdt')) == ['BTCUSDT']
    assert list(sdk.get_precision('BTC_USDT')) == ['BTCUSDT']
    assert sdk.get_precision('BTCUSDT')['BTCUSDT'] == sdk.get_precision()['BTCUSDT']
    assert sdk.get_precision('NOTACOINUSDT') == {}

    # log_error can hand back None; is_success(None) would TypeError.
    assert _mexc_future_sdk(monkeypatch, contracts=None).get_precision() == {}
    assert _mexc_future_sdk(monkeypatch, contracts=sdk.error_message).get_precision() == {}

    # Ticker feed down -> quantities/precision still populate, notional 0.0
    # (permissive: a missing price must not invent a floor that blocks orders).
    unpriced = _mexc_future_sdk(monkeypatch, tickers=sdk.error_message).get_precision()
    assert unpriced['BTCUSDT']['mintradingQty'] == pytest.approx(0.0001)
    assert unpriced['BTCUSDT']['mintradeUSDT'] == 0.0
    assert unpriced['BTCUSDT']['maxPositionUSDT'] == 0.0
    assert unpriced['BTCUSDT']['maxtradingQty'] == pytest.approx(40.0)  # qty is not priced


@pytest.mark.integration
def test_mexc_precision_live_min_notional_reconciles_with_bid() -> None:
    """Live check: mintradeUSDT == mintradingQty x bid for real contracts."""
    sdk = nexrade.future_exchange("mexc")
    precision = sdk.get_precision()
    assert len(precision) > 500
    btc = precision['BTCUSDT']
    assert btc['mintradingQty'] == pytest.approx(btc['sizeMultiplier'])  # minVol == 1
    assert btc['mintradeUSDT'] > 1  # was 0.0001 when it held the contract qty

    tickers = sdk.get_tickers(9999)
    bid = {t['symbol']: t for t in tickers['data']}['BTC_USDT']['bid1']
    assert btc['mintradeUSDT'] == pytest.approx(btc['mintradingQty'] * bid, rel=0.01)
    # The same bid prices the max: 40 BTC, not 400000 "contracts as coins".
    assert btc['maxPositionUSDT'] == pytest.approx(btc['maxtradingQty'] * bid, rel=0.01)
    assert btc['maxPositionUSDT'] > btc['mintradeUSDT']

    single = sdk.get_precision('BTCUSDT')
    assert list(single) == ['BTCUSDT']
    assert single['BTCUSDT']['mintradingQty'] == btc['mintradingQty']
    assert single['BTCUSDT']['maxPositionUSDT'] == pytest.approx(
        btc['maxPositionUSDT'], rel=0.01)


# ── Bitunix Futures ────────────────────────────────────────────────────────

def test_bitunix_registry_entry() -> None:
    module_path, class_name = _REGISTRY["bitunix"]
    assert module_path == "nexrade.sdk.future.bitunix"
    assert class_name == "BitunixFutureSdk"


def test_bitunix_aggregator_has() -> None:
    futures = nexrade.Futures({"exchanges": ["bitunix"], "strict_credentials": False})
    assert futures.has("bitunix") is True


def test_bitunix_is_success_envelope() -> None:
    sdk = nexrade.future_exchange("bitunix")
    assert sdk.is_success({"code": 0, "msg": "Success", "data": {}}) is True
    assert sdk.is_success({"code": 10008, "msg": "Parameter error"}) is False
    assert sdk.is_success({"code": 404, "msg": "Not Found"}) is False
    for bad in (None, [], "x", {}, {"code": None}):
        assert sdk.is_success(bad) is False
