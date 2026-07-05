"""
Smart Order Placement - Avoid Duplicate Orders

Shows how to use open_buy_skip_existing() and open_sell_skip_existing()
to place orders only if they don't already exist.

Prevents duplicate orders when running scripts multiple times.

Requirements:
- BOT_ACCOUNT env var with exchange credentials
"""

import nexrade


def main():
    print("=== Smart Order Placement ===\n")
    print("[!] This example requires authentication")
    print("[!] Orders are commented out for safety\n")

    # Setup exchange with authentication
    gate = nexrade.Gate({
        'api_key': 'your_api_key',
        'secret': 'your_api_secret',
    })

    # Or use Spot aggregator
    # spot = nexrade.Spot({
    #     'exchanges': ['gate'],
    #     'account_map': {'prefix': '_MAIN'}
    # })
    # gate = spot.gate

    symbol = "ETHUSDT"

    print("Example 1: Place buy order (skip if already exists)\n")

    # Get current price
    current_price = gate.get_price(symbol, is_ask=False)
    if current_price == 0:
        print("[X] Failed to get price")
        return

    # Calculate buy price 5% below market
    buy_price = current_price * 0.95
    buy_quantity = 0.01  # 0.01 ETH

    print(f"Current price: ${current_price:,.2f}")
    print(f"Want to place buy at: ${buy_price:,.2f}")
    print(f"Quantity: {buy_quantity} ETH\n")

    # Method 1: Regular place_order (can create duplicates)
    print("Regular place_order():")
    print("  - Always creates a new order")
    print("  - If you run script twice, you get 2 orders")
    print("  - Need to manually check for existing orders first\n")

    # Uncomment to place regular order:
    # result = gate.place_order(
    #     symbol=symbol,
    #     size=buy_quantity,
    #     price=buy_price,
    #     side='buy',
    #     order_type='limit',
    #     force='GTC'
    # )

    # Method 2: open_buy_skip_existing (smart placement)
    print("open_buy_skip_existing():")
    print("  - Checks for existing buy orders first")
    print("  - Skips if order already exists at similar price")
    print("  - Safe to run multiple times\n")

    # Uncomment to place smart buy order:
    # result = gate.open_buy_skip_existing(
    #     symbol=symbol,
    #     qty=buy_quantity,
    #     price_precision=2,
    #     bid_price=buy_price
    # )
    #
    # if gate.is_success(result):
    #     print("[OK] Buy order placed (or already exists)")
    # else:
    #     print(f"[X] Failed: {result}")

    print("[!] Orders commented out for safety\n")

    print("=" * 50)
    print("\nExample 2: Place sell order (skip if already exists)\n")

    # Calculate sell price 5% above market
    sell_price = current_price * 1.05
    sell_quantity = 0.01

    print(f"Current price: ${current_price:,.2f}")
    print(f"Want to place sell at: ${sell_price:,.2f}")
    print(f"Quantity: {sell_quantity} ETH\n")

    print("open_sell_skip_existing():")
    print("  - Checks for existing sell orders first")
    print("  - Skips if order already exists at similar price")
    print("  - Safe to run multiple times\n")

    # Uncomment to place smart sell order:
    # result = gate.open_sell_skip_existing(
    #     symbol=symbol,
    #     qty=sell_quantity,
    #     price_precision=2,
    #     ask_price=sell_price
    # )
    #
    # if gate.is_success(result):
    #     print("[OK] Sell order placed (or already exists)")
    # else:
    #     print(f"[X] Failed: {result}")

    print("[!] Orders commented out for safety\n")

    print("=" * 50)
    print("\nExample 3: Use Case - Grid Trading\n")

    print("Perfect for grid trading or DCA strategies:")
    print("  1. Calculate grid levels (buy/sell prices)")
    print("  2. Use open_buy_skip_existing() for each buy level")
    print("  3. Use open_sell_skip_existing() for each sell level")
    print("  4. Script can run every hour safely")
    print("  5. Won't create duplicate orders\n")

    # Example grid levels
    grid_levels = [
        {'price': current_price * 0.95, 'side': 'buy'},
        {'price': current_price * 0.90, 'side': 'buy'},
        {'price': current_price * 1.05, 'side': 'sell'},
        {'price': current_price * 1.10, 'side': 'sell'},
    ]

    print("Grid levels:")
    for i, level in enumerate(grid_levels, 1):
        side = level['side'].upper()
        price = level['price']
        print(f"  {i}. {side:4s} @ ${price:,.2f}")

    print("\nWith skip_existing methods:")
    print("  - Run script 10 times = still 4 orders")
    print("  - No duplicate orders ever")
    print("  - No need to track what's already placed\n")

    print("=" * 50)
    print("\nKey Differences:\n")

    print("place_order():")
    print("  + Always places order")
    print("  - Creates duplicates if run multiple times")
    print("  - Must check existing orders manually\n")

    print("open_buy_skip_existing() / open_sell_skip_existing():")
    print("  + Checks existing orders automatically")
    print("  + Safe to run multiple times")
    print("  + Perfect for automated strategies")
    print("  - Slightly slower (checks existing orders first)\n")

    print("[OK] Done!")
    print("\nTo use:")
    print("1. Set up BOT_ACCOUNT in env.py")
    print("2. Uncomment the order placement code")
    print("3. Start with small amounts for testing")


if __name__ == "__main__":
    main()
