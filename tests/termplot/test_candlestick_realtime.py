"""
Real-time Candlestick Chart with termplot
Shows live updating candlestick chart (use Windows Terminal for best results)
Press Ctrl+C to stop
"""

import nexrade.termplot as plt
import numpy as np

# Initialize price data
num_candles = 50
current_price = 45000
opens = []
highs = []
lows = []
closes = []

def add_new_candle():
    """Generate a new candle"""
    global current_price

    # Simulate price movement
    volatility = np.random.uniform(-50, 50)
    open_price = current_price + volatility

    # Close price
    close_move = np.random.uniform(-100, 100)
    close_price = open_price + close_move

    # High and low
    base_high = max(open_price, close_price)
    base_low = min(open_price, close_price)

    high_price = base_high + abs(np.random.uniform(0, 50))
    low_price = base_low - abs(np.random.uniform(0, 50))

    opens.append(round(open_price, 2))
    closes.append(round(close_price, 2))
    highs.append(round(high_price, 2))
    lows.append(round(low_price, 2))

    current_price = close_price

    # Keep only last num_candles
    if len(opens) > num_candles:
        opens.pop(0)
        highs.pop(0)
        lows.pop(0)
        closes.pop(0)

# Generate initial data
print("Initializing candlestick data...")
for _ in range(num_candles):
    add_new_candle()

print("Starting real-time candlestick chart...")
print("Press Ctrl+C to stop")
print()

try:
    iteration = 0
    while True:
        # Add new candle
        add_new_candle()
        iteration += 1

        # Prepare data
        indices = list(range(len(opens)))
        data = {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes
        }

        # Calculate statistics
        price_change = closes[-1] - opens[0]
        price_change_pct = (price_change / opens[0]) * 100

        # plt.show() auto-detects subsequent calls in non-interactive mode and uses
        # \033[H + \033[J for flicker-free in-place overwrite — no manual cursor-home
        # needed. plt.clf() does NOT reset the redraw state, so the 2nd+ iterations
        # automatically overwrite the previous frame in place.
        plt.clf()

        plt.candlestick(indices, data)
        plt.title(f"BTC/USDT Live Candlestick Chart (Update #{iteration})")
        plt.xlabel("Candle Index")
        plt.ylabel("Price (USDT)")
        plt.plotsize(120, 30)

        # Try to show
        try:
            plt.show()
        except UnicodeEncodeError:
            # Fallback: print stats only
            print(f"\n[Update #{iteration}]")
            print(f"Current Price: ${closes[-1]:.2f}")
            print(f"Change: ${price_change:+.2f} ({price_change_pct:+.2f}%)")
            print(f"Range: ${min(lows):.2f} - ${max(highs):.2f}")
            print("\nNote: Use Windows Terminal or WSL for chart display")
            print("Or check candlestick_test.txt for saved chart")

        # Update interval
        plt.sleep(0.5)

except KeyboardInterrupt:
    print("\n\n" + "="*80)
    print("Stopped real-time monitoring")
    print("="*80)

    # Save final chart
    print("\nSaving final chart...")
    plt.clf()

    indices = list(range(len(opens)))
    data = {
        "Open": opens,
        "High": highs,
        "Low": lows,
        "Close": closes
    }

    plt.candlestick(indices, data)
    plt.title("BTC/USDT Final Candlestick Chart")
    plt.xlabel("Candle Index")
    plt.ylabel("Price (USDT)")
    plt.plotsize(120, 30)

    canvas = plt.build()

    with open("candlestick_realtime.txt", 'w', encoding='utf-8') as f:
        f.write("BTC/USDT Real-time Candlestick Chart\n")
        f.write("="*80 + "\n")
        f.write(f"Total updates: {iteration}\n")
        f.write(f"Final price: ${closes[-1]:.2f}\n")
        f.write(f"Price range: ${min(lows):.2f} - ${max(highs):.2f}\n")
        f.write("="*80 + "\n\n")
        f.write(canvas)
        f.write("\n\n")
        f.write("Last 10 Candles:\n")
        f.write("-"*80 + "\n")
        for i in range(max(0, len(indices)-10), len(indices)):
            candle_type = "UP" if closes[i] >= opens[i] else "DOWN"
            f.write(f"[{i:2d}] O: {opens[i]:8.2f}  H: {highs[i]:8.2f}  "
                   f"L: {lows[i]:8.2f}  C: {closes[i]:8.2f}  [{candle_type}]\n")

    print(f"Final chart saved to: candlestick_realtime.txt")
    print(f"Total candles: {len(indices)}")
    print(f"Total updates: {iteration}")
