"""
Watch Price - Monitor a Token Price

Keep watching a token's price and show when it changes.
Simple price monitoring loop.

No authentication needed - public data only.
Press Ctrl+C to stop.
"""

import nexrade
import time
from datetime import datetime


def main():
    print("=== Price Monitor ===\n")

    # What to watch
    symbol = "BTCUSDT"
    exchange_name = "binance"
    check_interval = 5  # seconds

    print(f"Monitoring {symbol} on {exchange_name}")
    print(f"Checking every {check_interval} seconds")
    print("Press Ctrl+C to stop\n")

    # Create exchange client
    exchange = nexrade.Binance({})

    last_price = 0

    try:
        while True:
            # Get current price
            current_price = exchange.get_price(symbol)

            if current_price > 0:
                # Calculate change
                if last_price > 0:
                    change = current_price - last_price
                    change_pct = (change / last_price) * 100
                    direction = "UP" if change > 0 else "DOWN" if change < 0 else "SAME"

                    timestamp = datetime.now().strftime("%H:%M:%S")
                    print(f"[{timestamp}] ${current_price:>10,.2f}  |  {direction:4s} ${abs(change):>6,.2f} ({change_pct:+.2f}%)")
                else:
                    # First price
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    print(f"[{timestamp}] ${current_price:>10,.2f}  |  Starting price")

                last_price = current_price
            else:
                print("[X] Failed to get price")

            # Wait before next check
            time.sleep(check_interval)

    except KeyboardInterrupt:
        print("\n\n[OK] Price monitor stopped")


if __name__ == "__main__":
    main()
