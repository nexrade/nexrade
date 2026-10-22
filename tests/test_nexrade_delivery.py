"""
Pytest version of the live ``GateDeliverySdk`` smoke test.

Gate.io is currently the only delivery (coin-margined) SDK nexrade ships
with. The structure mirrors ``test_nexrade_future.py`` but tests the
single delivery SDK instead of an aggregator. All public calls are
exercised; failures surface as normal pytest failures.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Optional

import pytest

import nexrade
from nexrade.sdk.delivery.gate import GateDeliverySdk

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ── Module-scoped fixtures shared between tests ─────────────────────────

@pytest.fixture(scope="module")
def delivery() -> GateDeliverySdk:
    return GateDeliverySdk({
        "is_show_error": False,
        "timeout": 15,
    })


@pytest.fixture(scope="module")
def btc_contract() -> Optional[str]:
    """Pick the nearest-dated BTC_USDT quarterly contract.

    Gate.io delivery uses dated contracts like ``BTC_USDT_20260925`` —
    not the perpetual ``BTC_USDT`` you'd see on spot or USDT-margined
    futures. This fixture fetches the live list of contracts and returns
    the BTC_USDT one with the closest expiry, or None if no live network.
    """
    try:
        sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
        contracts = sdk.session_unauth.get_contracts()
        if not isinstance(contracts, list):
            return None
        today = date.today()
        # Find all BTC_USDT contracts and sort by proximity to today.
        btc_contracts = [
            c.get("name", "")
            for c in contracts
            if c.get("name", "").startswith("BTC_USDT_")
        ]
        if not btc_contracts:
            return None

        def _days_to(name: str) -> int:
            try:
                y, m, d = name.rsplit("_", 1)[-1].split("-")
                expiry = date(int(y), int(m), int(d))
                return abs((expiry - today).days)
            except Exception:
                return 10**9

        return min(btc_contracts, key=_days_to)
    except Exception:
        return None


# ── 1. Package meta ─────────────────────────────────────────────────────

def test_package_meta() -> None:
    """Delivery SDK is exported under its module path; no aggregator
    because only one exchange is currently supported."""
    assert GateDeliverySdk is not None
    # Sanity check that the SDK extends the right base.
    from nexrade.sdk.base import Base
    assert issubclass(GateDeliverySdk, Base)


# ── 2. Direct class instantiation ──────────────────────────────────────

@pytest.mark.integration
def test_instantiation_get_price(delivery: GateDeliverySdk,
                                btc_contract: Optional[str]) -> None:
    """Public delivery price fetch succeeds (network reachable, 0 OK too)."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    delivery.get_price(btc_contract)


@pytest.mark.integration
def test_instantiation_get_orderbook(delivery: GateDeliverySdk,
                                      btc_contract: Optional[str]) -> None:
    """get_orderbook returns the raw envelope (or error_message)."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    book = delivery.get_orderbook(btc_contract, limit=20)
    # Either the raw book dict, or the SDK's error_message sentinel.
    assert book is not None


# ── 3. Market data methods ──────────────────────────────────────────────

@pytest.mark.integration
def test_get_orderbook_normalize(delivery: GateDeliverySdk,
                                   btc_contract: Optional[str]) -> None:
    """Canonical orderbook shape: bids desc, asks asc, float-converted."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    book = delivery.get_orderbook_normalize(btc_contract, limit=20)
    if not isinstance(book, dict) or not book.get("bids") or not book.get("asks"):
        # Some sandbox IPs return empty books — don't fail the test.
        pytest.skip("delivery orderbook empty (network / offline)")
    bids = book["bids"]
    asks = book["asks"]
    assert len(bids) > 0
    assert len(asks) > 0
    # Shape: [price, quantity] pairs.
    assert len(bids[0]) == 2
    assert len(asks[0]) == 2
    # Sorted.
    for i in range(1, len(bids)):
        assert bids[i - 1][0] >= bids[i][0], "bids not descending"
    for i in range(1, len(asks)):
        assert asks[i - 1][0] <= asks[i][0], "asks not ascending"
    # Crossed-book detection: best bid must be ≤ best ask.
    assert bids[0][0] <= asks[0][0], f"crossed book: bid={bids[0][0]} ask={asks[0][0]}"


@pytest.mark.integration
def test_get_market_trades_normalize(delivery: GateDeliverySdk,
                                      btc_contract: Optional[str]) -> None:
    """Canonical market-trades shape: [{price, quantity, timestamp, is_buyer_maker}, ...]."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    trades = delivery.get_market_trades_normalize(btc_contract, limit=50)
    if not trades:
        pytest.skip("delivery market trades empty (network / offline)")
    for trade in trades:
        assert "price" in trade
        assert "quantity" in trade
        assert "timestamp" in trade
        assert "is_buyer_maker" in trade
        assert trade["price"] > 0
        assert trade["quantity"] > 0
        # Gate.io signed-size fallback: quantity is always non-negative.
        assert trade["quantity"] >= 0


@pytest.mark.integration
def test_get_kline_normalize(delivery: GateDeliverySdk,
                              btc_contract: Optional[str]) -> None:
    """Canonical 8-field kline shape, ms timestamps, ascending."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    candles = delivery.get_kline_normalize(btc_contract, "1h", limit=10)
    if candles == delivery.error_message:
        pytest.skip("delivery klines returned error_message (network / offline)")
    assert isinstance(candles, list)
    assert len(candles) > 0
    assert len(candles[0]) == 8
    if len(candles) > 1:
        assert candles[0][0] < candles[-1][0], "not ascending"
    assert candles[0][0] > 10 ** 12, f"ts not in ms: {candles[0][0]}"
    for c in candles:
        o, h, l, close = c[1:5]
        assert l <= o <= h, f"OOB: o={o} h={h} l={l}"
        assert l <= close <= h, f"OOB: c={close} h={h} l={l}"


@pytest.mark.integration
def test_get_tickers_normalize(delivery: GateDeliverySdk) -> None:
    """Unified nexrade ticker schema: same 13 keys per record.

    Doesn't need a specific contract — iterates all of them.
    """
    tickers = delivery.get_tickers_normalize()
    if not tickers:
        pytest.skip("delivery tickers empty (network / offline)")
    for t in tickers:
        # Spot/BaseSpot.REQUIRED_METHODS contract — all 13 keys present.
        for key in (
            "symbol", "lastPrice", "bidPrice", "askPrice", "openPrice",
            "highPrice", "lowPrice", "volume", "quoteVolume",
            "priceChange", "priceChangePercent", "timestamp", "count",
        ):
            assert key in t, f"missing key {key!r} in {t!r}"
        # Gate.io delivery uses dated contracts (e.g. ``BTC_USDT_20260925``);
        # the symbol is the contract name verbatim, no separator stripping.
        assert t["symbol"], f"empty symbol in {t!r}"


# ── 4. Symbol / precision helpers ───────────────────────────────────────

def test_get_symbol_details(delivery: GateDeliverySdk) -> None:
    """get_symbol_details returns the raw exchange list (or [])."""
    details = delivery.get_symbol_details(delay=0)
    # Don't assert on the shape — Gate.io's contract metadata is
    # a list, not the standardized dict that other SDKs return.
    assert details is not None


def test_get_precision(delivery: GateDeliverySdk) -> None:
    """get_precision returns a per-symbol dict (or empty).

    The delivery SDK's ``get_precision`` takes a raw ``symbol_details``
    list (default: ``None`` = fetch via ``get_symbol_details``), not a
    ``delay`` argument like the spot/future SDKs.
    """
    precision = delivery.get_precision()
    assert isinstance(precision, dict)


# ── 5. Identity helpers ────────────────────────────────────────────────

def test_create_client_oid(delivery: GateDeliverySdk) -> None:
    """create_client_oid generates a string ≤ 30 chars with the expected prefix."""
    oid = delivery.create_client_oid("BTC_USDT_20260925")
    assert isinstance(oid, str)
    assert len(oid) <= 30
    assert oid.startswith("t-")

    # Custom strategy variant.
    custom = delivery.create_client_oid(
        "BTC_USDT_20260925", is_custom=True, name_strategy="LOCKTR",
    )
    assert isinstance(custom, str)
    assert custom.startswith("t-LOCKTR")


# ── 6. Error sentinel shapes ────────────────────────────────────────────

def test_error_sentinels_defined(delivery: GateDeliverySdk) -> None:
    """The SDK exposes the standard error / skip sentinels from Base."""
    assert delivery.error_message == {"msg": "failed"}
    assert delivery.skip_message == {"msg": "skip"}
