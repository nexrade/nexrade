"""
Basic Trading - Place Your First Order

Demonstrates:
1. Setting up authentication
2. Checking account balance
3. Getting trading precision
4. Placing a limit order
5. Checking order status
6. Canceling orders

IMPORTANT: This example uses real API credentials and can place real orders.
Start with a testnet exchange or very small amounts!

Requirements:
- BOT_ACCOUNT env var with exchange credentials
"""

import nexrade
import time


def main():
    print("=== nexrade Basic Trading Demo ===\n")
    print("[!] WARNING: This example can place REAL orders!")
    print("[!] Make sure you're using testnet or small amounts.\n")

    # 1. Initialize exchange with authentication
    print("1. Setting up authenticated Binance client...")

    # Credentials loaded from BOT_ACCOUNT env var
    # See examples/env.py for setup
    binance = nexrade.Binance({
        'api_key': 'your_api_key',      # Or load from BOT_ACCOUNT
        'secret': 'your_api_secret',
    })

    # For production: use Spot aggregator with account_map
    # spot = nexrade.Spot({
    #     'exchanges': ['binance'],
    #     'account_map': {'prefix': '_MAIN'}  # Loads BINANCE_MAIN from BOT_ACCOUNT
    # })
    # binance = spot.binance

    print("   [OK] Client initialized\n")

    # 2. Check your balance
    print("2. Checking USDT balance...")
    total_usdt, available_usdt = binance.get_balance("USDT")

    if total_usdt == 0:
        print("   [!] No USDT balance or authentication failed")
        print("   [!] Check your API credentials in BOT_ACCOUNT env var")
        return

    print(f"   Total USDT: ${total_usdt:,.2f}")
    print(f"   Available: ${available_usdt:,.2f}\n")

    # 3. Get current price and precision
    symbol = "BTCUSDT"
    print(f"3. Getting {symbol} precision and price...")

    precision = binance.get_precision(symbol)
    if not binance.is_success(precision) or symbol not in precision:
        print(f"   [X] Failed to get precision for {symbol}")
        return

    symbol_info = precision[symbol]
    price_precision = symbol_info.get('pricePrecision', 2)
    qty_precision = symbol_info.get('qtyPrecision', 6)
    min_qty = symbol_info.get('mintradeAmount', 0.0001)

    current_price = binance.get_price(symbol, is_ask=False)  # Get bid price

    print(f"   Current price: ${current_price:,.2f}")
    print(f"   Price precision: {price_precision} decimals")
    print(f"   Quantity precision: {qty_precision} decimals")
    print(f"   Minimum order: {min_qty} BTC\n")

    # 4. Place a limit order (buy below market)
    print("4. Placing limit buy order (10% below market)...")

    # Calculate order parameters
    order_price = round(current_price * 0.90, price_precision)  # 10% below market
    order_qty = round(min_qty * 1.1, qty_precision)  # Slightly above minimum
    order_value = order_price * order_qty

    print(f"   Order: Buy {order_qty} BTC @ ${order_price:,.2f}")
    print(f"   Total value: ${order_value:,.2f}")

    # Uncomment to place real order:
    # result = binance.place_order(
    #     symbol=symbol,
    #     size=order_qty,
    #     price=order_price,
    #     side='buy',
    #     order_type='limit',
    #     force='GTC',  # Good Till Cancel
    #     client_oid=binance.create_client_oid()
    # )
    #
    # if binance.is_success(result):
    #     order_id = result.get('orderId')
    #     print(f"   [OK] Order placed! ID: {order_id}\n")
    # else:
    #     print(f"   [X] Order failed: {result}\n")
    #     return

    print("   [!] Order placement commented out for safety")
    print("   [!] Uncomment lines in code to place real orders\n")

    # 5. Check open orders
    print("5. Checking open orders...")
    open_orders = binance.get_open_orders(symbol)

    if binance.is_success(open_orders):
        print(f"   Open orders: {len(open_orders)}")
        for order in open_orders[:3]:  # Show first 3
            side = order.get('side', '').upper()
            price = order.get('price', 0)
            qty = order.get('origQty', 0)
            print(f"   - {side} {qty} @ ${price}")
    print()

    # 6. Cancel order example
    print("6. Canceling orders...")
    print("   Using cancel_side_orders() to cancel all buy orders:")

    # Uncomment to cancel:
    # binance.cancel_side_orders(symbol, 'buy')
    # print("   [OK] All buy orders canceled")

    print("   [!] Cancel commented out for safety\n")

    print("[OK] Done! Review the code and uncomment sections to trade.")
    print("\nNext steps:")
    print("- Set up BOT_ACCOUNT env var with your credentials")
    print("- Start with testnet or very small amounts")
    print("- Check examples/strategy/ for real trading strategies")


if __name__ == "__main__":
    main()
