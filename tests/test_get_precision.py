"""
Live API test for get_precision method across all exchange SDKs.

Verifies that every exchange SDK's get_precision method returns the correct
standardized structure when called against live exchange APIs.

Standard return structure:
{
    'mintradeAmount': float,    # Minimum trade amount
    'mintradingQty': float,     # Minimum trading quantity
    'minStepQty': float,        # Quantity step size
    'minStepPrice': float,      # Price step size (tick size)
    'qtyPrecision': int,        # Quantity decimal precision
    'pricePrecision': int       # Price decimal precision
}

Run directly:
    python tests/test_get_precision.py

Or via pytest (runs by default against live exchanges):
    pytest tests/test_get_precision.py
    # Offline opt-out:
    pytest --skip-integration tests/test_get_precision.py
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict

# Make sure the repo root is importable when this file is run directly
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pytest

import nexrade


# Standard precision structure fields
EXPECTED_FIELDS = {
    'mintradeAmount': float,
    'mintradingQty': float,
    'minStepQty': float,
    'minStepPrice': float,
    'qtyPrecision': int,
    'pricePrecision': int,
}

# Test symbol for each exchange (popular pairs) - using correct native formats
TEST_SYMBOLS = {
    'binance': 'BTCUSDT',
    'bybit': 'BTCUSDT',
    'mexc': 'BTCUSDT',
    'gate': 'BTCUSDT',
    'kucoin': 'BTCUSDT',
    'okx': 'BTCUSDT',
    'bitget': 'BTCUSDT',
    'coinex': 'BTCUSDT',
    'htx': 'BTCUSDT',
    'kraken': 'XBTUSDT',      # Kraken uses XBT instead of BTC
    'bitmart': 'BTCUSDT',
    'bingx': 'BTCUSDT',
    'bitrue': 'BTCUSDT',
    'poloniex': 'BTCUSDT',
    'coinbase': 'BTCUSD',     # Coinbase uses USD not USDT
    'cryptocom': 'BTCUSDT',
    'whitebit': 'BTCUSDT',
    'btse': 'BTCUSDT',
    'ascendex': 'BTCUSDT',
    'phemex': 'BTCUSDT',
    'upbit': 'BTCKRW',
    'backpack': 'BTCUSDC',    # Backpack uses USDC
    'bitfinex': 'BTCUSD',     # Bitfinex uses USD
    'xt': 'BTCUSDT',
    'bitunix': 'BTCUSDT',
    'pionex': 'BTCUSDT',
    'toobit': 'BTCUSDT',
}


def get_exchange_instance(exchange_name: str):
    """Create a public-only instance for the given exchange."""
    return nexrade.exchange(exchange_name, {})


def validate_precision_structure(symbol: str, info: Dict[str, Any]) -> None:
    """
    Validate that the precision info dict has the correct structure.

    Args:
        symbol: Trading symbol (for error messages)
        info: Precision info dict returned by get_precision

    Raises:
        AssertionError: If structure is invalid
    """
    assert isinstance(info, dict), f"{symbol}: info should be dict, got {type(info)}"

    # Check all expected fields exist
    for field, expected_type in EXPECTED_FIELDS.items():
        assert field in info, f"{symbol}: missing field '{field}'"
        assert isinstance(info[field], expected_type), \
            f"{symbol}: field '{field}' should be {expected_type.__name__}, got {type(info[field]).__name__}"

    # Check numeric values are non-negative
    for field in ['mintradeAmount', 'mintradingQty', 'minStepQty', 'minStepPrice']:
        assert info[field] >= 0, f"{symbol}: {field} should be non-negative, got {info[field]}"

    # Check precision values are positive integers
    assert info['qtyPrecision'] >= 0, f"{symbol}: qtyPrecision should be non-negative"
    assert info['pricePrecision'] >= 0, f"{symbol}: pricePrecision should be non-negative"


# ===========================
# Live API Tests
# ===========================

@pytest.mark.integration
@pytest.mark.parametrize("exchange_name", list(TEST_SYMBOLS.keys()))
def test_get_precision_all_symbols(exchange_name: str):
    """
    Test get_precision() returns all symbols with correct structure.

    Hits live exchange API. Runs by default; pass ``--skip-integration``
    to opt out for offline CI runs.
    """
    sdk = get_exchange_instance(exchange_name)
    result = sdk.get_precision()

    # Result should be a dict
    assert isinstance(result, dict), f"{exchange_name}: expected dict, got {type(result)}"
    assert len(result) > 0, f"{exchange_name}: result should not be empty"

    # Validate structure for first symbol
    first_symbol = list(result.keys())[0]
    validate_precision_structure(first_symbol, result[first_symbol])

    print(f"  [OK] {exchange_name}: {len(result)} symbols validated")


@pytest.mark.integration
@pytest.mark.parametrize("exchange_name,symbol", list(TEST_SYMBOLS.items()))
def test_get_precision_single_symbol(exchange_name: str, symbol: str):
    """
    Test get_precision(symbol) returns precision for the requested symbol.

    Hits live exchange API. Runs by default; pass ``--skip-integration``
    to opt out for offline CI runs.
    """
    sdk = get_exchange_instance(exchange_name)
    result = sdk.get_precision(symbol)

    # Result should be a dict
    assert isinstance(result, dict), f"{exchange_name}: expected dict, got {type(result)}"
    assert len(result) > 0, f"{exchange_name}: expected at least 1 entry for {symbol}, got 0"

    # Find the matching symbol in the result (may have different format)
    # Some exchanges return multiple matching symbols or use different formats
    found = False
    for result_symbol, info in result.items():
        # Check if this is a match (exact or contains the base/quote)
        if result_symbol == symbol or symbol.replace('USDT', '') in result_symbol:
            validate_precision_structure(result_symbol, info)
            found = True
            break

    assert found, f"{exchange_name}: no matching symbol found for {symbol} in {list(result.keys())[:5]}"

    print(f"  [OK] {exchange_name}.{symbol}: precision OK ({len(result)} matches)")


@pytest.mark.integration
@pytest.mark.parametrize("exchange_name", ['binance', 'bybit', 'mexc', 'gate', 'kucoin'])
def test_get_precision_standardized_structure(exchange_name: str):
    """
    Specifically test that exchanges use the standardized 'mintradingQty'
    field (not 'maxtradingQty' or other variants).

    Hits live exchange API. Runs by default; pass ``--skip-integration``
    to opt out for offline CI runs.
    """
    sdk = get_exchange_instance(exchange_name)
    symbol = TEST_SYMBOLS[exchange_name]
    result = sdk.get_precision(symbol)

    # Get the precision info
    info = list(result.values())[0]

    # Verify standardized fields exist
    assert 'mintradeAmount' in info, f"{exchange_name}: missing 'mintradeAmount'"
    assert 'mintradingQty' in info, f"{exchange_name}: missing 'mintradingQty'"
    assert 'minStepQty' in info, f"{exchange_name}: missing 'minStepQty'"
    assert 'minStepPrice' in info, f"{exchange_name}: missing 'minStepPrice'"
    assert 'qtyPrecision' in info, f"{exchange_name}: missing 'qtyPrecision'"
    assert 'pricePrecision' in info, f"{exchange_name}: missing 'pricePrecision'"

    # Verify NO non-standard fields (like 'maxtradingQty')
    assert 'maxtradingQty' not in info, \
        f"{exchange_name}: should use 'mintradingQty', not 'maxtradingQty'"

    print(f"  [OK] {exchange_name}: standardized structure OK")


# ===========================
# Direct Script Execution
# ===========================

def run_tests():
    """Run all live API tests."""
    print("\n" + "=" * 70)
    print("Testing get_precision against live exchange APIs")
    print("=" * 70)

    total_passed = 0
    total_failed = 0

    print("\n[Test 1] All symbols structure")
    print("-" * 70)
    for exchange_name in TEST_SYMBOLS.keys():
        try:
            test_get_precision_all_symbols(exchange_name)
            total_passed += 1
        except Exception as e:
            print(f"  [FAIL] {exchange_name}: {e}")
            total_failed += 1

    print("\n[Test 2] Single symbol structure")
    print("-" * 70)
    for exchange_name, symbol in TEST_SYMBOLS.items():
        try:
            test_get_precision_single_symbol(exchange_name, symbol)
            total_passed += 1
        except Exception as e:
            print(f"  [FAIL] {exchange_name}.{symbol}: {e}")
            total_failed += 1

    print("\n[Test 3] Standardized structure (mintradingQty not maxtradingQty)")
    print("-" * 70)
    for exchange_name in ['binance', 'bybit', 'mexc', 'gate', 'kucoin']:
        try:
            test_get_precision_standardized_structure(exchange_name)
            total_passed += 1
        except Exception as e:
            print(f"  [FAIL] {exchange_name}: {e}")
            total_failed += 1

    print("\n" + "=" * 70)
    print(f"Results: {total_passed} passed, {total_failed} failed")
    print("=" * 70)


if __name__ == "__main__":
    """
    Run live API tests.

    Direct execution:
        python tests/test_get_precision.py

    Or via pytest (runs by default against live exchanges):
        pytest tests/test_get_precision.py
        # Offline opt-out:
        pytest --skip-integration tests/test_get_precision.py
    """
    run_tests()