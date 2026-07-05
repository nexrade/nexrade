"""
Real-time Kline Dashboard with nexrade + termplot
==================================================

Fetches live OHLC (kline) candles from Binance via nexrade and renders them
as a flickering real-time dashboard using termplot, filling the entire
terminal viewport:

    ┌──────────────────────────────┬──────────────────────────────┐
    │                              │                              │
    │   BTC/USDT 1m candlestick    │   Recent candles table       │
    │   (last N candles)           │   (colored +/-, last 8 bars) │
    │                              │                              │
    ├──────────────────────────────┼──────────────────────────────┤
    │                              │                              │
    │   Window stats table         │   Current bar OHLC summary   │
    │   (high/low/avg/up%)         │                              │
    │                              │                              │
    └──────────────────────────────┴──────────────────────────────┘

The dashboard auto-sizes to the current terminal dimensions on every refresh,
so resizing the window reflows the layout. Press Ctrl+C to stop.

No authentication required — public kline endpoint only.

Run:   python 12_realtime_kline_dashboard.py
"""

import sys
import time
import shutil
from datetime import datetime, timezone

import nexrade
import nexrade.termplot as plt


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
SYMBOL      = "BTCUSDT"   # any Binance spot pair
TIMEFRAME   = "1m"        # 1m / 5m / 15m / 1h / 4h / 1d
NUM_CANDLES = 60          # how many recent candles to keep
REFRESH_S   = 1           # seconds between redraws
EXCHANGE    = "binance"


# --------------------------------------------------------------------------- #
# Terminal-size helpers
# --------------------------------------------------------------------------- #
def term_dims():
    """Return (cols, lines) of the current terminal, with sane fallbacks."""
    try:
        cols, lines = shutil.get_terminal_size()
    except OSError:
        return 120, 30
    cols  = max(60, min(cols,  400))
    lines = max(20, min(lines - 1, 200))  # leave 1 line for status
    return cols, lines


# --------------------------------------------------------------------------- #
# Klines
# --------------------------------------------------------------------------- #
def fetch_recent_klines(exchange, symbol, timeframe, limit):
    """Pull the most recent `limit` candles from Binance via nexrade.

    Returns a list of (open_time_ms, o, h, l, c) tuples sorted oldest-first,
    or None on failure.
    """
    end_ms = int(time.time() * 1000)
    # Ask for a generous window — Binance returns the most recent `limit`
    # candles within the window, so a 2x interval pad is plenty.
    interval_ms = _interval_to_ms(timeframe)
    start_ms = end_ms - interval_ms * (limit + 2)

    raw = exchange.get_klines(symbol, timeframe, start_ms // 1000,
                              end_ms // 1000, limit=limit)
    if not isinstance(raw, list) or not raw:
        return None

    # Candle layout (Binance /api/v3/klines):
    #   [0] open time ms, [1] open, [2] high, [3] low, [4] close, ...
    parsed = [
        (int(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4]))
        for c in raw
        if len(c) >= 5
    ]
    parsed.sort(key=lambda x: x[0])

    return parsed[-limit:]


def _interval_to_ms(tf):
    """Convert Binance interval string to milliseconds."""
    n = int(tf[:-1])
    unit = tf[-1]
    if unit == "m": return n * 60 * 1000
    if unit == "h": return n * 60 * 60 * 1000
    if unit == "d": return n * 24 * 60 * 60 * 1000
    if unit == "w": return n * 7 * 24 * 60 * 60 * 1000
    return 60 * 1000  # default 1m


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #
def fmt_ts(ms):
    """Open-time ms → 'HH:MM:SS' (UTC)."""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%H:%M:%S")


def pct_change(candles):
    """% change from the first open to the latest close."""
    if len(candles) < 2:
        return 0.0
    base = candles[0][1]
    return (candles[-1][4] - base) / base * 100 if base else 0.0


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def draw_dashboard(candles, iteration):
    """Render the 2x2 fullscreen dashboard with the latest candles.

    termplot's figure auto-detects the terminal size on every render when
    plot size is unset, so we just leave width/height as None and the
    dashboard reflows whenever the user resizes the terminal.
    """
    if not candles:
        return

    plt.clf()
    plt.theme("clear")
    # Auto-fit: termplot will call shutil.get_terminal_size() internally on
    # plt.show() and reflow the 2x2 grid to the current viewport.
    plt.plotsize()  # None, None → auto-detect
    plt.subplots(2, 2)

    # Read the size the renderer is actually using (post auto-detect) for
    # the status bar at the bottom.
    w, h = term_dims()

    # Shared indices & OHLC dict that termplot.candlestick expects.
    indices = list(range(len(candles)))
    history = {
        "Open":  [c[1] for c in candles],
        "High":  [c[2] for c in candles],
        "Low":   [c[3] for c in candles],
        "Close": [c[4] for c in candles],
    }
    latest_open, latest_high, latest_low, latest_close = (
        candles[-1][1], candles[-1][2], candles[-1][3], candles[-1][4])
    change_pct = pct_change(candles)
    arrow = "▲" if change_pct >= 0 else "▼"

    # ---- (1,1) Candlestick chart (top-left, large) --------------------- #
    plt.subplot(1, 1)
    plt.candlestick(indices, history)
    plt.title(f"{SYMBOL} {TIMEFRAME}  ${latest_close:,.2f}  "
              f"{arrow} {change_pct:+.2f}%  (#{iteration})")
    plt.xlabel("Candle")
    plt.ylabel("Price USDT")

    # ---- (1,2) Recent candles table (top-right) ------------------------- #
    plt.subplot(1, 2)
    rows = []
    for c in candles[-8:]:  # last 8 candles
        o_, hi_, lo_, cl_ = c[1], c[2], c[3], c[4]  # avoid shadowing outer h
        chg = (cl_ - o_) / o_ * 100 if o_ else 0.0
        rows.append([
            fmt_ts(c[0]),
            f"${o_:,.2f}",
            f"${hi_:,.2f}",
            f"${lo_:,.2f}",
            f"${cl_:,.2f}",
            f"{chg:+.2f}%",
        ])
    t_recent = plt.table(
        rows,
        headers=["Time (UTC)", "Open", "High", "Low", "Close", "Δ"],
        title="Recent Candles",
        style="ascii",
        border_color="cyan",
        header_color="white",
        header_bg="blue+",
        title_color="yellow",
        positive_color="green+",
        negative_color="red+",
        text_style="bold",
    )
    plt.plain_text(t_recent)

    # ---- (2,1) Window stats (bottom-left) ------------------------------- #
    plt.subplot(2, 1)
    window_high = max(c[2] for c in candles)
    window_low  = min(c[3] for c in candles)
    avg_close   = sum(c[4] for c in candles) / len(candles)
    up_candles  = sum(1 for c in candles if c[4] >= c[1])
    down_candles = len(candles) - up_candles

    first_close = candles[0][4]
    high_off    = (window_high - first_close) / first_close * 100
    low_off     = (window_low  - first_close) / first_close * 100

    stats_rows = [
        ["Window High",   f"${window_high:,.2f}",  f"{high_off:+.2f}%"],
        ["Window Low",    f"${window_low:,.2f}",   f"{low_off:+.2f}%"],
        ["Avg Close",     f"${avg_close:,.2f}",    f"{(avg_close - first_close) / first_close * 100:+.2f}%"],
        ["Up Candles",    f"{up_candles}",         f"{up_candles / len(candles) * 100:.1f}%"],
        ["Down Candles",  f"{down_candles}",       f"{down_candles / len(candles) * 100:.1f}%"],
    ]
    t_stats = plt.table(
        stats_rows,
        headers=["Metric", "Value", "Δ Window"],
        title=f"{TIMEFRAME} Window ({len(candles)} candles)",
        style="double",
        border_color="green+",
        header_color="white",
        header_bg="green+",
        title_color="green+",
        positive_color="green+",
        negative_color="red+",
        text_style="bold",
    )
    plt.plain_text(t_stats)

    # ---- (2,2) Current bar OHLC summary (bottom-right) ------------------ #
    plt.subplot(2, 2)
    bar_change = (latest_close - latest_open) / latest_open * 100 if latest_open else 0.0
    bar_range  = (latest_high - latest_low) / latest_low * 100 if latest_low else 0.0
    bar_rows = [
        ["Symbol",     SYMBOL],
        ["Timeframe",  TIMEFRAME],
        ["Open",       f"${latest_open:,.2f}"],
        ["High",       f"${latest_high:,.2f}"],
        ["Low",        f"${latest_low:,.2f}"],
        ["Close",      f"${latest_close:,.2f}"],
        ["Bar Δ",      f"{bar_change:+.2f}%"],
        ["Bar Range",  f"{bar_range:.2f}%"],
        ["Updated",    datetime.now().strftime("%H:%M:%S")],
    ]
    t_bar = plt.table(
        bar_rows,
        headers=["Field", "Value"],
        title="Current Bar",
        style="box",
        border_color="magenta+",
        header_color="white",
        header_bg="magenta+",
        title_color="yellow",
        positive_color="green+",
        negative_color="red+",
        background="gray",
        text_style="bold",
    )
    plt.plain_text(t_bar)

    plt.show()

    # Status line on the reserved last row (outside the 2x2 subplot canvas)
    sys.stdout.write(
        f"\r\033[7m {EXCHANGE.upper()} {SYMBOL} {TIMEFRAME} "
        f"refresh={REFRESH_S}s  iters={iteration}  "
        f"size={w}x{h}  "
        f"updated={datetime.now().strftime('%H:%M:%S')} "
        f"– Ctrl+C to stop \033[0m"
    )
    sys.stdout.flush()


# --------------------------------------------------------------------------- #
# Main loop
# --------------------------------------------------------------------------- #
def main():
    # Clear the terminal once at startup so the dashboard starts from a clean
    # fullscreen canvas (skip the printed banner — the dashboard itself is
    # the banner).
    plt.clear_terminal()

    w, h = term_dims()
    print(f"\033[1;36m{EXCHANGE.upper()} {SYMBOL} {TIMEFRAME}\033[0m  "
          f"– fullscreen dashboard ({w}x{h})  –  Ctrl+C to stop",
          flush=True)
    plt.sleep(1)

    exchange = nexrade.Binance({})
    iteration = 0

    try:
        while True:
            iteration += 1

            candles = fetch_recent_klines(exchange, SYMBOL, TIMEFRAME,
                                          NUM_CANDLES)

            if not candles:
                print(f"\n[!] fetch failed (iteration #{iteration}); retrying...")
                plt.sleep(REFRESH_S)
                continue

            try:
                draw_dashboard(candles, iteration)
            except UnicodeEncodeError:
                # Terminal can't render the box-drawing chars — print stats only.
                last = candles[-1]
                print(f"\n[#{iteration}] "
                      f"O={last[1]:.2f} H={last[2]:.2f} "
                      f"L={last[3]:.2f} C={last[4]:.2f} "
                      f"Δ={pct_change(candles):+.2f}%")
                print("    (terminal doesn't support unicode — install Windows Terminal)")

            plt.sleep(REFRESH_S)

    except KeyboardInterrupt:
        plt.clear_terminal()
        print("\nDashboard stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()