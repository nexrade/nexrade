"""
Pytest version of the live orderbook normalize test for the delivery SDK
(Gate.io USDT-margined delivery).

Hits the live ``get_orderbook_normalize`` once and asserts the canonical
shape: bids sorted descending by price, asks sorted ascending, all values
float-coerced, no crossed book.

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


@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_orderbook_normalize_delivery(module_path: str,
                                          class_name: str,
                                          btc_contract: Optional[str]) -> None:
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    book = sdk.get_orderbook_normalize(btc_contract, limit=20)

    # Must not be the SDK's error sentinel.
    assert book != sdk.error_message, "returned error_message"

    # Shape
    assert isinstance(book, dict), f"not a dict: {type(book)}"
    assert "bids" in book
    assert "asks" in book
    assert isinstance(book["bids"], list)
    assert isinstance(book["asks"], list)

    if not book["bids"] or not book["asks"]:
        pytest.skip("delivery orderbook empty (network / offline)")

    bids = book["bids"]
    asks = book["asks"]
    assert len(bids) > 0
    assert len(asks) > 0

    # Each level is a [price, quantity] pair of floats.
    for level in bids + asks:
        assert len(level) == 2, f"bad level shape: {level!r}"
        assert isinstance(level[0], (int, float))
        assert isinstance(level[1], (int, float))
        assert level[0] > 0
        assert level[1] > 0

    # Bids sorted descending by price; asks sorted ascending.
    for i in range(1, len(bids)):
        assert bids[i - 1][0] >= bids[i][0], f"bids not descending: {bids!r}"
    for i in range(1, len(asks)):
        assert asks[i - 1][0] <= asks[i][0], f"asks not ascending: {asks!r}"

    # No crossed book: best bid must be ≤ best ask.
    assert bids[0][0] <= asks[0][0], (
        f"crossed book: best_bid={bids[0][0]} best_ask={asks[0][0]}"
    )

    # Limit respected: should not return more than `limit` levels per side.
    assert len(bids) <= 20
    assert len(asks) <= 20


@pytest.mark.integration
def test_orderbook_respects_limit_parameter(btc_contract: Optional[str]) -> None:
    """``limit=5`` returns at most 5 levels per side."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    book = sdk.get_orderbook_normalize(btc_contract, limit=5)
    if not isinstance(book, dict) or not book.get("bids"):
        pytest.skip("delivery orderbook empty (network / offline)")
    assert len(book["bids"]) <= 5
    assert len(book["asks"]) <= 5


@pytest.mark.integration
def test_orderbook_on_unknown_symbol_returns_error_safely() -> None:
    """Unknown symbols return the error sentinel instead of raising."""
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    book = sdk.get_orderbook_normalize("DEFINITELY_NOT_A_REAL_PAIR_12345", limit=5)
    # Either the SDK's error_message sentinel, or an empty book. Either is
    # safe — the contract is "don't raise".
    assert book is not None
