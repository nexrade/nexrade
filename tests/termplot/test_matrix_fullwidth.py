"""
2x2 Matrix Layout with plain_text(): BTC & ETH Live Monitoring
Full-width auto-sizing with proper subplot system
"""

import nexrade.termplot as plt
import sys
import random

def generate_next_candle(last_close, volatility=2.0):
    """Simulate new candle data"""
    change = random.uniform(-volatility, volatility)
    open_price = last_close
    close_price = open_price + change
    high_price = max(open_price, close_price) + random.uniform(0, volatility / 2)
    low_price = min(open_price, close_price) - random.uniform(0, volatility / 2)
    return {
        "Open": round(open_price, 2),
        "High": round(high_price, 2),
        "Low": round(low_price, 2),
        "Close": round(close_price, 2)
    }

def build_table_string(ticker, candle):
    """Build ASCII table"""
    lines = [
        "┌─────────┬──────────────┐",
        f"│ Ticker  │ {ticker:<12} │",
        "├─────────┼──────────────┤",
        f"│ Open    │ ${candle['Open']:<11.2f} │",
        f"│ High    │ ${candle['High']:<11.2f} │",
        f"│ Low     │ ${candle['Low']:<11.2f} │",
        f"│ Close   │ ${candle['Close']:<11.2f} │",
        "└─────────┴──────────────┘",
    ]
    return "\n".join(lines)

def main():
    # Initial prices
    btc_price = 65000.0
    eth_price = 3500.0

    max_candles = 15
    x_indices = list(range(1, max_candles + 1))

    # Separate OHLC history
    btc_history = {"Open": [], "High": [], "Low": [], "Close": []}
    eth_history = {"Open": [], "High": [], "Low": [], "Close": []}

    # Generate initial data
    for _ in range(max_candles):
        btc_candle = generate_next_candle(btc_price, volatility=150.0)
        btc_price = btc_candle["Close"]
        eth_candle = generate_next_candle(eth_price, volatility=15.0)
        eth_price = eth_candle["Close"]

        for key in btc_history:
            btc_history[key].append(btc_candle[key])
            eth_history[key].append(eth_candle[key])

    # Clear terminal ONCE at startup
    plt.clear_terminal()

    print("2x2 MATRIX LAYOUT - FULL WIDTH")
    print("Using plain_text() for tables")
    print("Press Ctrl+C to stop")
    plt.sleep(2)

    try:
        iteration = 0
        while True:
            iteration += 1

            # 1. Update BTC data
            btc_candle = generate_next_candle(btc_price, volatility=120.0)
            btc_price = btc_candle["Close"]
            for key in btc_history:
                btc_history[key].append(btc_candle[key])
                if len(btc_history[key]) > max_candles:
                    btc_history[key].pop(0)

            # 2. Update ETH data
            eth_candle = generate_next_candle(eth_price, volatility=12.0)
            eth_price = eth_candle["Close"]
            for key in eth_history:
                eth_history[key].append(eth_candle[key])
                if len(eth_history[key]) > max_candles:
                    eth_history[key].pop(0)

            # plt.show() auto-detects subsequent calls in non-interactive mode and
            # uses \033[H + \033[J for flicker-free in-place overwrite — no manual
            # cursor-home needed. plt.clf() does NOT reset the redraw state, so
            # 2nd+ iterations automatically overwrite the previous frame in place.
            plt.clf()
            plt.theme("clear")  # Force transparent background to avoid white rectangles

            # 3. SETUP 2x2 MATRIX LAYOUT
            plt.subplots(2, 2)

            # ================= ROW 1 =================
            # Cell (1, 1): BTC Candlestick Chart
            plt.subplot(1, 1)
            plt.candlestick(x_indices, btc_history)
            plt.title(f"BTC/USDT Live (#{iteration})")
            plt.xlabel("Time")
            plt.ylabel(f"${btc_price:,.2f}")

            # Cell (1, 2): BTC Metrics Table
            plt.subplot(1, 2)
            plt.theme("clear")  # Transparent background for table
            btc_table = build_table_string("BTC/USDT", btc_candle)
            plt.plain_text(btc_table)
            plt.title("BTC Metrics")

            # ================= ROW 2 =================
            # Cell (2, 1): ETH Candlestick Chart
            plt.subplot(2, 1)
            plt.candlestick(x_indices, eth_history)
            plt.title(f"ETH/USDT Live (#{iteration})")
            plt.xlabel("Time")
            plt.ylabel(f"${eth_price:,.2f}")

            # Cell (2, 2): ETH Metrics Table
            plt.subplot(2, 2)
            plt.theme("clear")  # Transparent background for table
            eth_table = build_table_string("ETH/USDT", eth_candle)
            plt.plain_text(eth_table)
            plt.title("ETH Metrics")

            # 4. Render all 4 cells simultaneously
            plt.show()

            # Smooth refresh rate
            plt.sleep(0.4)

    except KeyboardInterrupt:
        plt.clear_terminal()
        print("\n\nMatrix dashboard stopped - 2x2 full-width layout!")
        sys.exit(0)

if __name__ == "__main__":
    main()
