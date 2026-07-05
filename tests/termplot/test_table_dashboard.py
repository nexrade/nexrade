"""
2x2 Grid Dashboard using plt.table()
=====================================
Live multi-asset crypto market dashboard with a styled summary table.

Layout:
    +-----------------+-----------------+
    |  BTC candlestick|  ETH candlestick|
    +-----------------+-----------------+
    |  SOL candlestick|  plt.table()    |
    +-----------------+-----------------+

Uses:
    plt.table(data, headers=..., style="ascii")  # styled border table
    plt.plain_text(table)                        # render in subplot cell

Run:   python test_table_dashboard.py
Stop:  Ctrl+C
"""

import sys
import random
from datetime import datetime

import nexrade.termplot as plt


# --------------------------------------------------------------------------- #
# Data generation
# --------------------------------------------------------------------------- #
def generate_next_candle(last_close: float, volatility: float = 2.0) -> dict:
    """Roll a synthetic OHLC candle from the previous close price."""
    open_price = last_close
    close_price = open_price + random.uniform(-volatility, volatility)
    high_price = max(open_price, close_price) + random.uniform(0, volatility / 2)
    low_price = min(open_price, close_price) - random.uniform(0, volatility / 2)
    return {
        "Open": round(open_price, 2),
        "High": round(high_price, 2),
        "Low": round(low_price, 2),
        "Close": round(close_price, 2),
    }


def append_candle(history: dict, candle: dict) -> None:
    """Append a single OHLC candle into a dict-of-lists history."""
    for key in ("Open", "High", "Low", "Close"):
        history[key].append(candle[key])


def trim_history(history: dict, max_len: int) -> None:
    """Drop the oldest sample from each OHLC list if the buffer is full."""
    for key in ("Open", "High", "Low", "Close"):
        if len(history[key]) > max_len:
            history[key].pop(0)


def pct_change(history: dict) -> float:
    """% change from the first open to the latest close in a history."""
    if len(history["Open"]) < 2 or history["Open"][0] == 0:
        return 0.0
    base = history["Open"][0]
    return (history["Close"][-1] - base) / base * 100


# --------------------------------------------------------------------------- #
# Main loop
# --------------------------------------------------------------------------- #
def main() -> None:
    # Initial prices for 4 tracked assets
    btc_price = 65000.0
    eth_price = 3500.0
    sol_price = 150.0
    bnb_price = 600.0

    # Rolling candle buffers — MUST be dict-of-lists (see _monitor.draw_candlestick).
    max_candles = 30
    btc_history = {"Open": [], "High": [], "Low": [], "Close": []}
    eth_history = {"Open": [], "High": [], "Low": [], "Close": []}
    sol_history = {"Open": [], "High": [], "Low": [], "Close": []}
    bnb_history = {"Open": [], "High": [], "Low": [], "Close": []}
    x_indices = list(range(max_candles))

    # ---- Startup banner ------------------------------------------------- #
    plt.theme("clear")
    print("=" * 60)
    print("   2x2 TABLE DASHBOARD - Live Crypto Markets")
    print(f"   {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)
    print("Press Ctrl+C to stop")
    plt.sleep(2)

    iteration = 0
    try:
        while True:
            iteration += 1

            # 1. Roll fresh candles for every asset.
            btc_candle = generate_next_candle(btc_price, volatility=150)
            eth_candle = generate_next_candle(eth_price, volatility=15)
            sol_candle = generate_next_candle(sol_price, volatility=2)
            bnb_candle = generate_next_candle(bnb_price, volatility=3)

            btc_price = btc_candle["Close"]
            eth_price = eth_candle["Close"]
            sol_price = sol_candle["Close"]
            bnb_price = bnb_candle["Close"]

            append_candle(btc_history, btc_candle)
            append_candle(eth_history, eth_candle)
            append_candle(sol_history, sol_candle)
            append_candle(bnb_history, bnb_candle)

            for h in (btc_history, eth_history, sol_history, bnb_history):
                trim_history(h, max_candles)

            x = x_indices[-len(btc_history["Close"]):]

            # ---- 2x2 grid layout --------------------------------------- #
            plt.clf()
            plt.theme("clear")
            plt.subplots(2, 2)

            # Cell (1,1): BTC candlestick
            plt.subplot(1, 1)
            plt.candlestick(x, btc_history)
            plt.title(f"BTC/USDT ${btc_price:,.2f} (#{iteration})")
            plt.xlabel("Tick")
            plt.ylabel("Price USD")

            # Cell (1,2): ETH candlestick
            plt.subplot(1, 2)
            plt.candlestick(x, eth_history)
            plt.title(f"ETH/USDT ${eth_price:,.2f} (#{iteration})")
            plt.xlabel("Tick")
            plt.ylabel("Price USD")

            # Cell (2,1): SOL candlestick
            plt.subplot(2, 1)
            plt.candlestick(x, sol_history)
            plt.title(f"SOL/USDT ${sol_price:,.2f} (#{iteration})")
            plt.xlabel("Tick")
            plt.ylabel("Price USD")

            # Cell (2,2): Market summary table — uses plt.table().
            # style="ascii" is Windows-cmd.exe safe; use "box" for Unicode.
            # Now also takes color / background / text_style kwargs.
            plt.subplot(2, 2)
            rows = [
                ["BTC", f"${btc_price:,.2f}", f"{pct_change(btc_history):+.2f}%", f"${random.uniform(1.0, 3.0):.2f}B"],
                ["ETH", f"${eth_price:,.2f}", f"{pct_change(eth_history):+.2f}%", f"${random.uniform(0.5, 2.0):.2f}B"],
                ["SOL", f"${sol_price:,.2f}", f"{pct_change(sol_history):+.2f}%", f"${random.uniform(0.1, 0.8):.2f}B"],
                ["BNB", f"${bnb_price:,.2f}", f"{pct_change(bnb_history):+.2f}%", f"${random.uniform(0.2, 1.0):.2f}B"],
            ]
            table = plt.table(rows,
                              headers=["Ticker", "Price (USD)", "24h Chg", "Vol"],
                              title="Market Summary",
                              style="ascii",
                              border_color="cyan",
                              header_color="white",
                              header_bg="blue+",
                              title_color="yellow",
                              positive_color="green+",
                              negative_color="red+",
                              text_style="bold")
            plt.plain_text(table)

            plt.show()
            plt.sleep(0.4)

    except KeyboardInterrupt:
        plt.clear_terminal()
        print("\nDashboard stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()