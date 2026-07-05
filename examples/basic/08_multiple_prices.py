"""
Get Multiple Prices - Batch Price Lookup

Get prices for multiple tokens at once.
Faster than checking one by one.

No authentication needed - public data only.
"""

import nexrade


def main():
    print("=== Get Multiple Prices ===\n")

    # Tokens to check
    symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "ADAUSDT"]

    binance = nexrade.Binance({})

    print("Fetching prices...\n")

    # Method 1: Get all tickers at once (fastest)
    print("Method 1: Get all tickers (fastest for many symbols)")
    tickers = binance.get_tickers()

    if binance.is_success(tickers):
        # Parse tickers response (structure varies by exchange)
        result = tickers.get('result', tickers) if isinstance(tickers, dict) else tickers
        ticker_list = result.get('list', result) if isinstance(result, dict) else result

        for symbol in symbols:
            for ticker in ticker_list:
                if ticker.get('symbol') == symbol:
                    price = float(ticker.get('lastPrice', 0))
                    print(f"   {symbol:10s}: ${price:>10,.2f}")
                    break

    print()

    # Method 2: Get prices one by one (simpler but slower)
    print("Method 2: Get each price individually (simpler)")

    for symbol in symbols:
        price = binance.get_price(symbol)
        if price > 0:
            print(f"   {symbol:10s}: ${price:>10,.2f}")

    print("\n[OK] Done!")
    print("\nTip: Use get_tickers() when checking many prices at once.")


if __name__ == "__main__":
    main()
