"""
Get Orderbook - See Buy and Sell Orders

See the current orderbook (list of buy/sell orders) for any trading pair.
This is public data - no authentication needed.
"""

import nexrade


def main():
    print("=== Get Orderbook ===\n")

    # Pick any exchange
    binance = nexrade.Binance({})

    symbol = "BTCUSDT"
    print(f"Getting orderbook for {symbol}...\n")

    # Get orderbook
    orderbook = binance.get_orderbook(symbol, limit=5)

    if binance.is_success(orderbook):
        # Orderbook structure varies by exchange, but typically has 'bids' and 'asks'
        bids = orderbook.get('bids', [])[:5]  # Buy orders
        asks = orderbook.get('asks', [])[:5]  # Sell orders

        print("Top 5 BUY orders (bids):")
        for price, qty in bids:
            print(f"   ${float(price):>10,.2f}  |  {float(qty):>8,.4f} BTC")

        print("\nTop 5 SELL orders (asks):")
        for price, qty in asks:
            print(f"   ${float(price):>10,.2f}  |  {float(qty):>8,.4f} BTC")

        # Show spread
        if bids and asks:
            best_bid = float(bids[0][0])
            best_ask = float(asks[0][0])
            spread = best_ask - best_bid
            print(f"\nSpread: ${spread:.2f}")

    else:
        print("[X] Failed to get orderbook")

    print("\n[OK] Done!")


if __name__ == "__main__":
    main()
