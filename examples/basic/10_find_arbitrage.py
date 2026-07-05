"""
Find Arbitrage Opportunity - Price Difference Between Exchanges

Check if you can buy cheap on one exchange and sell high on another.
This is called arbitrage.

No authentication needed - public data only.
"""

import nexrade


def main():
    print("=== Find Arbitrage Opportunity ===\n")

    symbol = "BTCUSDT"
    print(f"Checking {symbol} across exchanges...\n")

    spot = nexrade.Spot({
        'exchanges': ['binance', 'bybit', 'gate', 'mexc', 'kucoin'],
    })

    # Get best bid (highest buy price - where you can SELL)
    sell_exchange, sell_price = spot.best_bid(symbol)

    # Get best ask (lowest sell price - where you can BUY)
    buy_exchange, buy_price = spot.best_ask(symbol)

    if sell_price > 0 and buy_price > 0:
        print(f"Buy  at {buy_exchange:10s}: ${buy_price:>10,.2f}")
        print(f"Sell at {sell_exchange:10s}: ${sell_price:>10,.2f}")

        # Calculate potential profit
        profit_per_btc = sell_price - buy_price
        profit_pct = (profit_per_btc / buy_price) * 100

        print(f"\nProfit per BTC: ${profit_per_btc:,.2f} ({profit_pct:.3f}%)")

        # Is it profitable after fees?
        # Typical exchange fees: 0.1% per trade (buy + sell = 0.2% total)
        total_fees_pct = 0.2
        breakeven_pct = total_fees_pct

        print(f"\nAfter ~{total_fees_pct}% fees:")
        if profit_pct > breakeven_pct:
            net_profit_pct = profit_pct - total_fees_pct
            print(f"   [OK] PROFITABLE! Net profit: {net_profit_pct:.3f}%")
            print(f"   Strategy: Buy on {buy_exchange}, transfer to {sell_exchange}, sell")
        else:
            print(f"   [X] NOT profitable after fees")
            print(f"   Need at least {breakeven_pct}% spread to cover fees")

        # Show profit at different amounts
        print(f"\nPotential profit at different amounts:")
        for btc_amount in [0.1, 0.5, 1.0, 10.0]:
            gross_profit = profit_per_btc * btc_amount
            fees = (buy_price * btc_amount + sell_price * btc_amount) * (total_fees_pct / 100)
            net_profit = gross_profit - fees
            print(f"   {btc_amount:5.1f} BTC: ${net_profit:>8,.2f} profit")

    else:
        print("[X] Failed to get prices")

    print("\n[OK] Done!")
    print("\nNote: Real arbitrage also needs to consider:")
    print("- Transfer fees between exchanges")
    print("- Transfer time (price may change)")
    print("- Withdrawal limits")


if __name__ == "__main__":
    main()
