"""
Pytest version of the live market-trades normalize test for the
delivery SDK (Gate.io USDT-margined delivery).

Hits the live ``get_market_trades_normalize`` once and asserts the
canonical shape: ``[{price, quantity, timestamp, is_buyer_maker}, ...]``
with float prices/quantities, integer ms timestamps, and a bool flag.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import importlib
import sys
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# (module, class) pairs — one per delivery SDK.
# The test symbol is set per-test via the ``btc_contract`` fixture because
# Gate.io delivery uses dated quarterly contracts (e.g. ``BTC_USDT_20260925``)
# rather than the perpetual ``BTC_USDT`` you'd see on spot or USDT-margined
# futures.
_SDKS: List[Tuple[str, str]] = [
    ("nexrade.sdk.delivery.gate", "GateDeliverySdk"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls in _SDKS]


@pytest.fixture(scope="module")
def btc_contract() -> Optional[str]:
    """Resolve the nearest-dated BTC_USDT delivery contract on the live API."""
    try:
        sdk_cls = importlib.import_module(_SDKS[0][0]).GateDeliverySdk
        sdk = sdk_cls({"is_show_error": False, "timeout": 15})
        contracts = sdk.session_unauth.get_contracts()
        if not isinstance(contracts, list):
            return None
        today = date.today()
        btc = [c.get("name", "") for c in contracts
               if c.get("name", "").startswith("BTC_USDT_")]
        if not btc:
            return None

        def _days_to(name: str) -> int:
            try:
                y, m, d = name.rsplit("_", 1)[-1].split("-")
                expiry = date(int(y), int(m), int(d))
                return abs((expiry - today).days)
            except Exception:
                return 10**9

        return min(btc, key=_days_to)
    except Exception:
        return None


def _validate_trade(trade: dict) -> Tuple[bool, str]:
    """Per-trade invariant checks. Mirrors the spot/future helpers."""
    required = ("price", "quantity", "timestamp", "is_buyer_maker")
    for k in required:
        if k not in trade:
            return False, f"missing key: {k}"
    if not isinstance(trade["price"], (int, float)) or trade["price"] <= 0:
        return False, f"price invalid: {trade['price']!r}"
    if not isinstance(trade["quantity"], (int, float)) or trade["quantity"] <= 0:
        return False, f"quantity invalid: {trade['quantity']!r}"
    if not isinstance(trade["timestamp"], int) or trade["timestamp"] < 10 ** 12:
        return False, f"timestamp not in ms: {trade['timestamp']!r}"
    if not isinstance(trade["is_buyer_maker"], bool):
        return False, (
            f"is_buyer_maker wrong type: "
            f"{type(trade['is_buyer_maker']).__name__}"
        )
    return True, "ok"


@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_market_trades_normalize_delivery(module_path: str,
                                             class_name: str,
                                             btc_contract: Optional[str]) -> None:
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    trades = sdk.get_market_trades_normalize(btc_contract, limit=20)

    # Must return a list, never raise.
    assert isinstance(trades, list), f"not a list: {type(trades)}"

    if not trades:
        pytest.skip("delivery market trades empty (network / offline)")

    # All trades conform to the canonical shape.
    for trade in trades:
        ok, msg = _validate_trade(trade)
        assert ok, f"shape error: {msg} (trade={trade!r})"

    # Limit respected.
    assert len(trades) <= 20

    # Timestamps in ms → chronological (newer or equal as you walk forward).
    for i in range(1, len(trades)):
        assert trades[i]["timestamp"] <= trades[i - 1]["timestamp"], (
            f"trades not in descending ts order at index {i}: "
            f"{trades[i-1]['timestamp']} > {trades[i]['timestamp']}"
        )


@pytest.mark.integration
def test_market_trades_quantity_is_nonnegative(btc_contract: Optional[str]) -> None:
    """Gate.io delivery uses signed ``size``; the normalize layer takes
    ``abs(size)`` so quantity must be ≥ 0 even if the venue reports a
    sell-side trade as a negative size."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    trades = sdk.get_market_trades_normalize(btc_contract, limit=50)
    if not trades:
        pytest.skip("delivery market trades empty (network / offline)")
    for trade in trades:
        assert trade["quantity"] >= 0, (
            f"negative quantity leaked: {trade!r}"
        )


@pytest.mark.integration
def test_market_trades_respects_small_limit(btc_contract: Optional[str]) -> None:
    """``limit=1`` returns at most one trade."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    trades = sdk.get_market_trades_normalize(btc_contract, limit=1)
    assert isinstance(trades, list)
    assert len(trades) <= 1
    if trades:
        ok, _ = _validate_trade(trades[0])
        assert ok


@pytest.mark.integration
def test_market_trades_does_not_raise_on_unknown_symbol() -> None:
    """Unknown symbols return [] rather than raising."""
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    trades = sdk.get_market_trades_normalize("DEFINITELY_NOT_A_REAL_PAIR_12345", limit=10)
    assert isinstance(trades, list)
    if trades:
        for t in trades:
            ok, _ = _validate_trade(t)
            assert ok
