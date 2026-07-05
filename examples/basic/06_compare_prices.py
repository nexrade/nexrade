"""
Compare Prices - Find Cheapest Exchange

Find which exchange has the lowest price for buying a token.
Useful for finding the best place to buy.

No authentication needed - public data only.
"""

import nexrade


def main():
    print("=== Compare Prices Across Exchanges ===\n")

    # Symbol to compare
    symbol = "ETHUSDT"

    print(f"Comparing {symbol} prices...\n")

    # Create multi-exchange client
    spot = nexrade.Spot({
        'exchanges': ['binance', 'bybit', 'gate', 'mexc', 'kucoin'],
    })

    # Get prices from all exchanges
    prices = spot.all_prices(symbol)

    # Filter out failures (price = 0)
    valid_prices = {ex: price for ex, price in prices.items() if price > 0}

    if not valid_prices:
        print("[X] No prices found")
        return

    # Sort by price (lowest first)
    sorted_prices = sorted(valid_prices.items(), key=lambda x: x[1])

    print("Prices sorted from lowest to highest:\n")
    for i, (exchange, price) in enumerate(sorted_prices, 1):
        marker = " <- BEST PRICE" if i == 1 else ""
        print(f"   {i}. {exchange:10s}: ${price:>10,.2f}{marker}")

    # Show savings
    cheapest_price = sorted_prices[0][1]
    most_expensive = sorted_prices[-1][1]
    savings = most_expensive - cheapest_price
    savings_pct = (savings / most_expensive) * 100

    print(f"\nSavings if you buy at cheapest: ${savings:.2f} ({savings_pct:.2f}%)")

    print("\n[OK] Done! Always buy at the cheapest exchange.")


if __name__ == "__main__":
    main()
