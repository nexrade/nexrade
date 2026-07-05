"""
Pytest version of the live kline normalize test for the delivery SDK
(Gate.io USDT-margined delivery).

Hits the live ``get_kline_normalize`` once and asserts the shape /
ordering / millisecond-resolution / OHLC invariants.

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
# The symbol is set per-test via the ``btc_contract`` fixture because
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
def test_get_kline_normalize_delivery(module_path: str,
                                      class_name: str,
                                      btc_contract: Optional[str]) -> None:
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    candles = sdk.get_kline_normalize(btc_contract, "1h", limit=10)

    # Must not be the SDK's error sentinel.
    assert candles != sdk.error_message, "returned error_message"

    # Shape
    assert isinstance(candles, list), f"not a list: {type(candles)}"
    assert len(candles) > 0, "empty list"
    assert len(candles[0]) == 8, f"wrong field count: {len(candles[0])}"

    # Ordering
    if len(candles) > 1:
        assert candles[0][0] < candles[-1][0], "not ascending"

    # Millisecond timestamps
    assert candles[0][0] > 10 ** 12, f"ts not in ms: {candles[0][0]}"

    # OHLC bounds — every open/close must be within [low, high].
    for c in candles:
        o, h, l, close = c[1:5]
        assert l <= o <= h, f"OOB: o={o} h={h} l={l}"
        assert l <= close <= h, f"OOB: c={close} h={h} l={l}"


@pytest.mark.integration
def test_kline_normalize_supports_all_timeframes(btc_contract: Optional[str]) -> None:
    """All Gate.io delivery-supported timeframes produce non-error output."""
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})

    supported_timeframes = ["1m", "5m", "15m", "30m", "1h", "4h", "1d", "7d"]
    for tf in supported_timeframes:
        candles = sdk.get_kline_normalize(btc_contract, tf, limit=3)
        assert candles != sdk.error_message, f"tf {tf!r} returned error_message"
        assert isinstance(candles, list), f"tf {tf!r} returned non-list: {type(candles)}"
        # Each timeframe should yield at least one candle against the live API.
        assert len(candles) > 0, f"tf {tf!r} returned empty list"


@pytest.mark.integration
def test_kline_normalize_rejects_unknown_timeframe() -> None:
    """Unsupported timeframes return the error_message sentinel (no exception)."""
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    candles = sdk.get_kline_normalize("BTC_USDT_20260925", "2y", limit=3)
    assert candles == sdk.error_message


@pytest.mark.integration
def test_kline_normalize_handles_small_limit(btc_contract: Optional[str]) -> None:
    """limit=1 returns 1-or-2 candles (boundary-inclusive) on Gate.io delivery.

    Gate.io's kline endpoint is boundary-inclusive: a 1-hour window with
    a 1-hour interval returns the candle starting at ``from_time`` and
    the candle ending at ``to_time``, which is 2 candles. We assert
    ``>= 1`` rather than ``== 1`` to allow for this.
    """
    if not btc_contract:
        pytest.skip("no BTC_USDT delivery contract found (network / offline)")
    from nexrade.sdk.delivery.gate import GateDeliverySdk
    sdk = GateDeliverySdk({"is_show_error": False, "timeout": 15})
    candles = sdk.get_kline_normalize(btc_contract, "1h", limit=1)
    assert isinstance(candles, list)
    assert len(candles) >= 1
    assert len(candles[0]) == 8
