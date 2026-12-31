"""
Comprehensive test for get_market_trades_normalize across all exchanges

This test verifies that:
1. All exchanges return data in the correct normalized format
2. All required fields are present and have correct types
3. Data quality checks pass
"""

import pytest

import sys
import os

# Fix encoding for Windows. Use ``reconfigure`` (Python 3.7+) instead of
# replacing ``sys.stdout`` outright — replacing it breaks pytest's capture
# machinery and causes the ``ValueError: I/O operation on closed file``
# at session teardown.
if os.name == 'nt':
    try:
        sys.stdout.reconfigure(encoding='utf-8')  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding='utf-8')  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

sys.path.insert(0, '.')

import nexrade

# List of exchanges that have get_market_trades implemented
EXCHANGES = [
    'binance', 'bybit', 'gate', 'mexc', 'okx', 'kucoin', 'htx', 'bitget',
    'ascendex', 'backpack', 'bingx', 'bitfinex', 'bithumb', 'bitmart',
    'bitrue', 'bitunix', 'btse', 'coinbase', 'coinex', 'cryptocom', 'kraken',
    'lbank', 'phemex', 'pionex', 'poloniex', 'toobit', 'upbit',
    'whitebit', 'weex', 'xt'
]

# Exchanges that don't list BTCUSDT and are therefore not testable with
# the hardcoded default symbol. Skipped on purpose — the SDK is correct,
# the symbol just doesn't exist on the venue.
SKIP_FOR_SYMBOL = {
    'backpack': 'backpack spot only lists USDC pairs; BTCUSDT is not listed',
    'bithumb':  'bithumb spot only lists KRW pairs; BTCUSDT is not listed',
    'bitunix':  'bitunix public API has no market-trades endpoint',
}
def validate_normalized_trade(trade, exchange_name):
    """
    Validate a single normalized trade has correct structure

    Returns: (is_valid, error_message)
    """
    # Check required fields exist
    required_fields = ['price', 'quantity', 'timestamp', 'is_buyer_maker']
    for field in required_fields:
        if field not in trade:
            return False, f"Missing field: {field}"

    # Check field types
    if not isinstance(trade['price'], (int, float)):
        return False, f"price must be numeric, got {type(trade['price'])}"

    if not isinstance(trade['quantity'], (int, float)):
        return False, f"quantity must be numeric, got {type(trade['quantity'])}"

    if not isinstance(trade['timestamp'], int):
        return False, f"timestamp must be int, got {type(trade['timestamp'])}"

    if not isinstance(trade['is_buyer_maker'], bool):
        return False, f"is_buyer_maker must be bool, got {type(trade['is_buyer_maker'])}"

    # Check value validity
    if trade['price'] <= 0:
        return False, f"price must be positive, got {trade['price']}"

    if trade['quantity'] <= 0:
        return False, f"quantity must be positive, got {trade['quantity']}"

    if trade['timestamp'] < 0:
        return False, f"timestamp must be non-negative, got {trade['timestamp']}"

    # Check timestamp is reasonable (between 2020 and 2030 in milliseconds)
    if trade['timestamp'] > 0:
        if trade['timestamp'] < 1577836800000 or trade['timestamp'] > 1893456000000:
            return False, f"timestamp seems invalid: {trade['timestamp']}"

    return True, "OK"

def run_exchange_test(exchange_name, symbol='BTCUSDT', limit=10):
    """Test get_market_trades_normalize for one exchange"""

    print(f"\n{'='*70}")
    print(f"Testing {exchange_name.upper()}")
    print(f"{'='*70}")

    # Skip exchanges known not to list the test symbol — the SDK is
    # correct, the symbol just doesn't exist on the venue.
    if exchange_name in SKIP_FOR_SYMBOL:
        print(f"SKIP: {SKIP_FOR_SYMBOL[exchange_name]}")
        return None

    try:
        # Initialize exchange
        spot = nexrade.Spot({'exchanges': [exchange_name]})
        exchange = spot[exchange_name]

        # Call normalize method
        normalized_trades = exchange.get_market_trades_normalize(symbol, limit=limit)

        # Check return type
        if not isinstance(normalized_trades, list):
            print(f"FAIL: Expected list, got {type(normalized_trades)}")
            return False

        # Handle empty response
        if len(normalized_trades) == 0:
            print(f"SKIP: No trades returned (exchange may be unavailable or symbol not supported)")
            return None

        print(f"OK: Fetched {len(normalized_trades)} normalized trades")

        # Validate each trade
        all_valid = True
        for i, trade in enumerate(normalized_trades[:3]):  # Check first 3 trades
            is_valid, error = validate_normalized_trade(trade, exchange_name)
            if not is_valid:
                print(f"  FAIL Trade #{i+1}: {error}")
                print(f"       Trade data: {trade}")
                all_valid = False
            else:
                # Show sample for first trade
                if i == 0:
                    print(f"  Sample trade:")
                    print(f"    price: {trade['price']}")
                    print(f"    quantity: {trade['quantity']}")
                    print(f"    timestamp: {trade['timestamp']}")
                    print(f"    is_buyer_maker: {trade['is_buyer_maker']}")

        if all_valid:
            print(f"PASS: All trades have correct structure")
            return True
        else:
            return False

    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return False

def main():
    """Run tests for all exchanges"""

    print("="*70)
    print("TESTING get_market_trades_normalize ACROSS ALL EXCHANGES")
    print("="*70)
    print(f"\nTotal exchanges to test: {len(EXCHANGES)}")
    print("This will verify that all exchanges return data in the correct format.\n")

    results = {
        'passed': [],
        'failed': [],
        'skipped': []
    }

    for exchange_name in EXCHANGES:
        result = run_exchange_test(exchange_name)

        if result is True:
            results['passed'].append(exchange_name)
        elif result is False:
            results['failed'].append(exchange_name)
        else:  # None = skipped
            results['skipped'].append(exchange_name)

    # Print summary
    print("\n" + "="*70)
    print("SUMMARY")
    print("="*70)

    print(f"\nPASSED ({len(results['passed'])}):")
    for exchange in results['passed']:
        print(f"  + {exchange}")

    if results['failed']:
        print(f"\nFAILED ({len(results['failed'])}):")
        for exchange in results['failed']:
            print(f"  x {exchange}")

    if results['skipped']:
        print(f"\nSKIPPED ({len(results['skipped'])}):")
        for exchange in results['skipped']:
            print(f"  - {exchange}")

    print(f"\nTotal: {len(results['passed'])} passed, {len(results['failed'])} failed, {len(results['skipped'])} skipped")

    # Exit code
    if results['failed']:
        print("\nSome exchanges failed validation. Review the output above.")
        return 1
    else:
        print("\nAll testable exchanges passed!")
        return 0

if __name__ == "__main__":
    exit(main())

pytestmark = pytest.mark.integration
