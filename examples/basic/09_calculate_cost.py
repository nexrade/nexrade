"""
Calculate Order Cost - How Much Money Do I Need?

Calculate how much USDT you need to buy a certain amount of a token.
Helps you plan your trades before placing orders.

No authentication needed - public data only.
"""

import nexrade


def main():
    print("=== Calculate Order Cost ===\n")

    # What you want to buy
    symbol = "ETHUSDT"
    amount_to_buy = 1.5  # Want to buy 1.5 ETH

    binance = nexrade.Binance({})

    print(f"You want to buy: {amount_to_buy} ETH")
    print("Calculating cost...\n")

    # Get current ask price (price you pay when buying)
    ask_price = binance.get_price(symbol, is_ask=True)

    if ask_price > 0:
        # Calculate total cost
        total_cost = ask_price * amount_to_buy

        print(f"Current ask price: ${ask_price:,.2f}")
        print(f"Cost for {amount_to_buy} ETH: ${total_cost:,.2f}")

        # Show breakdown with fees (example: 0.1% trading fee)
        trading_fee_pct = 0.1  # 0.1%
        trading_fee = total_cost * (trading_fee_pct / 100)
        total_with_fee = total_cost + trading_fee

        print(f"\nWith {trading_fee_pct}% trading fee:")
        print(f"   Trading fee: ${trading_fee:,.2f}")
        print(f"   Total needed: ${total_with_fee:,.2f}")

        # Show at different amounts
        print(f"\nCost at different quantities:")
        for qty in [0.1, 0.5, 1.0, 2.0, 5.0]:
            cost = ask_price * qty
            print(f"   {qty:4.1f} ETH = ${cost:>10,.2f}")

    else:
        print("[X] Failed to get price")

    print("\n[OK] Done!")


if __name__ == "__main__":
    main()
