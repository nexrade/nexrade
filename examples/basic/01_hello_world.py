"""
Hello World - Your First nexrade Script

This example demonstrates the basics of using nexrade:
1. Import the library
2. Create a single exchange client
3. Fetch real-time price data
4. Check multiple exchanges

No authentication required - uses public data only.
"""

import nexrade


def main():
    print("=== nexrade Hello World ===\n")

    # 1. Single exchange - no authentication needed for public data
    print("1. Fetching BTC price from Binance...")
    binance = nexrade.Binance({})
    btc_price = binance.get_price("BTCUSDT")
    print(f"   BTC price: ${btc_price:,.2f}\n")

    # 2. Multiple exchanges at once
    print("2. Comparing BTC prices across exchanges...")

    spot = nexrade.Spot({
        "exchanges": ["binance", "bybit", "gate", "mexc"],
    })

    # Get prices from all exchanges in parallel
    prices = spot.all_prices("BTCUSDT")

    for exchange, price in prices.items():
        if price > 0:
            print(f"   {exchange:10s}: ${price:,.2f}")

    # 3. Find best bid (highest buy price) and best ask (lowest sell price)
    print("\n3. Finding best prices across exchanges...")

    best_bid_exchange, best_bid = spot.best_bid("BTCUSDT")
    best_ask_exchange, best_ask = spot.best_ask("BTCUSDT")

    print(f"   Best bid: {best_bid_exchange} @ ${best_bid:,.2f} (sell here)")
    print(f"   Best ask: {best_ask_exchange} @ ${best_ask:,.2f} (buy here)")

    if best_bid > 0 and best_ask > 0:
        spread = best_bid - best_ask
        spread_pct = (spread / best_ask) * 100
        print(f"   Spread: ${spread:.2f} ({spread_pct:.3f}%)")

    print("\n[OK] Done! You've successfully used nexrade.")


if __name__ == "__main__":
    main()
