"""
2x2 Grid of Styled Tables
==========================

Four tables rendered side-by-side in a 2x2 subplot grid, each demonstrating a
different combination of `plt.table()`'s style/color/background options:

    +-------------------------+-------------------------+
    |  (1,1) Trading Pos.     |  (1,2) Market Stats     |
    |  style="box"            |  style="double"         |
    |  cyan border, +/-       |  green border, mono     |
    |  green/red auto-color   |  palette                |
    +-------------------------+-------------------------+
    |  (2,1) Portfolio PnL    |  (2,2) Exchange Vol.    |
    |  style="ascii"          |  style="box"            |
    |  white-on-blue header,  |  magenta border,        |
    |  bold + dim mix         |  yellow title, bg=gray  |
    +-------------------------+-------------------------+

All four cells are rendered via `plt.plain_text(table)` so the styled output
goes through the matrix renderer that the bug-fix added.

Run:   python test_table_grid_2x2.py
"""

import sys
import random
from datetime import datetime

import nexrade.termplot as plt


# --------------------------------------------------------------------------- #
# Synthetic data
# --------------------------------------------------------------------------- #
def make_positions(n=6):
    """Generate a list of fake open positions."""
    sides = ["LONG", "SHORT"]
    rows = []
    base = 45000.0
    for _ in range(n):
        side = random.choice(sides)
        entry = base + random.uniform(-500, 500)
        size = round(random.uniform(0.1, 2.0), 3)
        pnl = random.uniform(-250, 500)
        rows.append([side, f"${entry:,.0f}", f"{size:.2f}", f"${pnl:+.0f}"])
    return rows


def make_market_stats():
    return [
        ["24h Volume",   "$48.2B",   "+12.4%"],
        ["Open Interest", "$22.1B",   "+5.1%"],
        ["Active Wallets", "1.2M",   "+3.7%"],
        ["Liquidations", "$284M",    "-18.2%"],
        ["BTC Dominance", "52.4%",   "-0.3%"],
    ]


def make_portfolio():
    assets = [
        ("BTC",   0.523,  67500.00,  +8.4),
        ("ETH",   4.20,    3500.00,  +12.1),
        ("SOL",   85.0,     152.30,  -4.7),
        ("AVAX",  120.0,     38.50,  +21.3),
        ("LINK",  450.0,     14.20,  -2.1),
        ("AAVE",  18.0,     102.40,  +6.2),
    ]
    rows = []
    for sym, qty, px, chg in assets:
        rows.append([sym, f"{qty:.2f}", f"${px:,.0f}", f"{chg:+.1f}%"])
    return rows


def make_exchange_volumes():
    return [
        {"Exchange": "Binance",  "Volume 24h": "$14.2B", "Share": "38.7%"},
        {"Exchange": "Coinbase", "Volume 24h": "$7.8B",  "Share": "21.3%"},
        {"Exchange": "OKX",      "Volume 24h": "$4.1B",  "Share": "11.2%"},
        {"Exchange": "Bybit",    "Volume 24h": "$3.2B",  "Share": "8.7%"},
        {"Exchange": "Kraken",   "Volume 24h": "$2.1B",  "Share": "5.7%"},
        {"Exchange": "KuCoin",   "Volume 24h": "$1.6B",  "Share": "4.4%"},
    ]


def make_market_stats():
    return [
        ["24h Vol",     "$48.2B",  "+12.4%"],
        ["Open Int.",   "$22.1B",  "+5.1%"],
        ["Active",      "1.2M",    "+3.7%"],
        ["Liq. $",      "$284M",   "-18.2%"],
        ["BTC Dom.",    "52.4%",   "-0.3%"],
    ]


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #
def main():
    random.seed(7)  # reproducible output

    # Make the canvas wide enough that even the widest table fits.
    plt.plotsize(180, 50)
    plt.clf()
    plt.theme("clear")
    plt.subplots(2, 2)

    # ---- (1,1) Trading Positions: box style, full color ------------------ #
    plt.subplot(1, 1)
    positions = make_positions()
    t1 = plt.table(
        positions,
        headers=["Side", "Entry", "Size", "PnL"],
        title="Open Positions",
        style="box",
        border_color="cyan",
        header_color="white",
        header_bg="blue+",
        title_color="yellow",
        positive_color="green+",
        negative_color="red+",
        text_style="bold",
    )
    plt.plain_text(t1)

    # ---- (1,2) Market Stats: double line, monochrome green palette ------- #
    plt.subplot(1, 2)
    market = make_market_stats()
    t2 = plt.table(
        market,
        headers=["Metric", "Value", "Δ 24h"],
        title="Market Stats",
        style="double",
        border_color="green+",
        header_color="white",
        header_bg="green+",
        title_color="green+",
        positive_color="green+",
        negative_color="red+",
        text_style="bold",
    )
    plt.plain_text(t2)

    # ---- (2,1) Portfolio PnL: ascii style, white-on-blue + dim --------- #
    plt.subplot(2, 1)
    portfolio = make_portfolio()
    t3 = plt.table(
        portfolio,
        headers=["Asset", "Qty", "Price", "P&L"],
        title="Portfolio PnL",
        style="ascii",
        border_color="white",
        header_color="white",
        header_bg="blue+",
        title_color="cyan+",
        positive_color="green+",
        negative_color="red+",
        text_style="bold",
    )
    plt.plain_text(t3)

    # ---- (2,2) Exchange Volumes: box style, magenta palette, gray bg ---- #
    plt.subplot(2, 2)
    volumes = make_exchange_volumes()
    t4 = plt.table(
        volumes,
        title="Exchange Volumes",
        style="box",
        border_color="magenta+",
        header_color="white",
        header_bg="magenta+",
        title_color="yellow",
        background="gray",
        text_style="bold",
    )
    plt.plain_text(t4)

    # ---- Header banner above the grid ------------------------------------- #
    print("=" * 170)
    print(f"   2x2 TABLE GRID  -  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("   Four tables, four styles - box / double / ascii / box")
    print("=" * 170)
    print()

    plt.show()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        plt.clear_terminal()
        sys.exit(0)