"""
Multi-Exchange Best Bid / Ask Dashboard
=======================================

Live ticker table across multiple exchanges, rendered with termplot.

Layout
------

    ┌──────────────┬───────────────┬───────────────┬───────────────┐
    │              │   BTCUSDT     │   ETHUSDT     │   SOLUSDT     │
    ├──────────────┼───────────────┼───────────────┼───────────────┤
    │ binance      │ 67423.50/67425│   3245.1/3245 │   152.30/152 │
    │ bybit        │ 67423.10/67424│   3245.0/3245 │   152.28/152 │
    │ gate         │ 67422.90/67425│   3244.9/3245 │   152.31/152 │
    │ mexc         │ 67423.40/67425│   3245.0/3245 │   152.30/152 │
    │ okx          │ 67423.20/67425│   3245.0/3245 │   152.29/152 │
    └──────────────┴───────────────┴───────────────┴───────────────┘

Each cell shows ``bid / ask`` for that exchange+symbol pair.

Data source (bulk ticker only — real-time)
------------------------------------------
The dashboard uses ONLY ``Spot.all_tickers_normalize()`` — one bulk 24h-ticker
call per exchange, fetched in parallel. There is no per-cell ``get_bid_ask``
fallback by default, so:

* refresh latency is bounded by the slowest of N HTTP calls (one per exchange),
  not N×M calls;
* refresh cadence is genuinely real-time (typically 200–800ms per cycle);
* cells show ``—`` for any (exchange, symbol) pair the bulk ticker didn't
  return a valid bid/ask for.

Only exchanges whose bulk ticker reliably includes ``bidPrice``/``askPrice``
**and carries all 6 dashboard symbols** are listed in ``EXCHANGES``
(verified by probing every registered exchange):

    binance, bingx, bitget, bitmart, bitrue, bybit, htx, kucoin,
    mexc, okx, poloniex

Exchanges excluded:

* **bitfinex** — has bid/ask in its bulk ticker, but only for ``UST``/``USD``
  pairs (``BTCUST``, not ``BTCUSDT``). Doesn't carry any of the dashboard's
  USDT pairs, so every cell would show ``—``.
* **cryptocom** — has 5/6 symbols (no ``BNBUSDT``).
* **kraken** — has 5/6 symbols (no ``DOGEUSDT``).
* **ascendex, backpack, bithumb, bitunix, coinbase, coinex, gate, lbank,
  phemex, pionex, toobit, upbit, whitebit, xt** — don't embed bid/ask in
  their 24h ticker at all.

To include any of the above, set ``ENABLE_FALLBACK = True`` — that re-enables
per-cell ``get_bid_ask`` calls (at the cost of N×M HTTP calls per refresh
instead of N).

No authentication required — public endpoint per exchange.

Run:   python 13_multi_exchange_dashboard.py
"""

import sys
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutTimeout

import nexrade
import nexrade.termplot as plt


# --------------------------------------------------------------------------- #
# Config — edit these to taste
# --------------------------------------------------------------------------- #
# Exchanges whose bulk 24h-ticker reliably embeds bid/ask AND carries all
# 6 dashboard symbols. With this list, refresh latency is bounded by the
# slowest of N HTTP calls (one per exchange) and every cell renders.
EXCHANGES = [
    "binance", "bingx", "bitget", "bitmart",
    "bitrue", "bybit", "htx", "kucoin",
    "mexc", "okx", "poloniex",
]

SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT",
    "BNBUSDT", "XRPUSDT", "DOGEUSDT",
]

REFRESH_S               = 1.0   # wall-clock between redraws (real-time cadence)
FETCH_TIMEOUT_S         = 0.8   # hard cap on per-refresh fetch (must be < REFRESH_S)
ENABLE_FALLBACK         = False # set True to also fill cells via per-cell get_bid_ask
FALLBACK_CALL_TIMEOUT_S = 1.0   # per-cell get_bid_ask deadline (only when fallback on)
MAX_WORKERS             = 16    # bulk-ticker parallelism (Spot._executor hint)
FALLBACK_WORKERS        = 32    # fallback get_bid_ask parallelism (only when fallback on)
ERR_PLACEHOLDER         = "—"   # shown when (bid, ask) couldn't be fetched


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #
def auto_precision(price: float) -> int:
    """Pick decimal places by price magnitude — 2 for >1k, 8 for <0.001."""
    if price <= 0:
        return 2
    if price >= 1_000:
        return 2
    if price >= 1:
        return 3
    if price >= 0.01:
        return 5
    return 8


def fmt_price(price: float) -> str:
    return f"{price:,.{auto_precision(price)}f}"


def fmt_cell(bid, ask) -> str:
    if not bid or not ask or bid <= 0 or ask <= 0:
        return ERR_PLACEHOLDER
    return f"{fmt_price(bid)}/{fmt_price(ask)}"


def _has_valid(pair) -> bool:
    """True if (bid, ask) is a real positive spread."""
    bid, ask = pair
    return bool(bid and ask and bid > 0 and ask > 0)


# --------------------------------------------------------------------------- #
# Fetching — bulk tickers + targeted fallback for cells missing bid/ask
# --------------------------------------------------------------------------- #
def _fetch_bulk(spot: nexrade.Spot, exchanges: list, symbols: list) -> tuple:
    """
    Step 1: one bulk 24h-ticker call per exchange (parallel).

    Returns
    -------
    (grid, fallback_work)
        grid         : {exchange: {symbol: (bid, ask)}} — populated where the
                       bulk ticker embedded bid/ask; otherwise (0, 0).
        fallback_work: list of (exchange, symbol, client) tuples for cells
                       the bulk source couldn't fill — these go to step 2.
    """
    raw = spot.all_tickers_normalize(candidates=exchanges)

    grid = {ex: {} for ex in exchanges}
    fallback_work = []

    for ex in exchanges:
        client = spot.get(ex)
        tickers = raw.get(ex) or []
        # Index tickers by symbol for fast lookup. Some exchanges' bulk
        # responses can include multiple entries that normalize to the same
        # symbol (e.g. Binance's BTCUST → BTCUSDT via QUOTE_ALIASES, which
        # collides with the real BTCUSDT entry). Prefer the entry with
        # non-zero bid/ask so a zeroed alias entry can't wipe valid data.
        by_symbol = {}
        for t in tickers:
            sym = t.get("symbol")
            if not sym:
                continue
            has_data = float(t.get("bidPrice", 0) or 0) > 0 or \
                       float(t.get("askPrice", 0) or 0) > 0
            existing = by_symbol.get(sym)
            if existing is None or has_data:
                by_symbol[sym] = t

        for sym in symbols:
            t = by_symbol.get(sym)
            if t:
                bid = float(t.get("bidPrice", 0) or 0)
                ask = float(t.get("askPrice", 0) or 0)
                if bid > 0 and ask > 0:
                    grid[ex][sym] = (bid, ask)
                    continue
            # Bulk source couldn't give us bid/ask — queue for fallback
            grid[ex][sym] = (0.0, 0.0)
            if client is not None:
                fallback_work.append((ex, sym, client))

    return grid, fallback_work


def _fetch_fallback(fallback_work: list, executor: ThreadPoolExecutor,
                    deadline_s: float, per_call_timeout_s: float) -> dict:
    """
    Step 2: per-cell ``get_bid_ask`` calls — bound by a global deadline.

    Bounded on two axes so a single hung call (or several slow exchanges)
    can never stall the rest of the refresh:

    * **per-call timeout** — any future running longer than this is
      cancelled and counted as ``(0, 0)`` (the cell shows ``—``).
    * **global deadline** — once wall-clock exceeds this, the loop exits
      early with whatever cells completed; pending futures are cancelled
      so they don't bleed into the next refresh.

    Without these bounds, a single hung call can block the ``as_completed``
    loop for up to ``timeout=10`` seconds per future — and with 44
    fallbacks that's a worst case of several minutes per refresh.
    """
    out = {}
    if not fallback_work:
        return out

    def _fetch(item):
        ex, sym, client = item
        try:
            bid, ask = client.get_bid_ask(sym)
            return ex, sym, (float(bid or 0), float(ask or 0))
        except Exception:
            return ex, sym, (0.0, 0.0)

    # Submit everything up-front so parallelism is maximised. Track
    # submit times so we can enforce per-call timeout by cancelling
    # any future that exceeds it (as_completed's timeout only bounds
    # the *next* completion, not how long an individual future runs).
    fut_to_item = {}
    submit_times = {}
    for item in fallback_work:
        fut = executor.submit(_fetch, item)
        fut_to_item[fut] = item
        submit_times[fut] = time.time()
    pending = set(fut_to_item.keys())

    try:
        while pending:
            # Global deadline first — hard exit if we're out of budget.
            remaining_global = deadline_s - time.time()
            if remaining_global <= 0.05:
                break

            # Cancel any futures that have exceeded per-call timeout.
            # Without this, a single hung call would block as_completed
            # until its own completion (which may never come).
            now = time.time()
            for fut in list(pending):
                if now - submit_times[fut] > per_call_timeout_s:
                    fut.cancel()
                    pending.discard(fut)

            if not pending:
                break

            try:
                done = next(as_completed(pending,
                                         timeout=min(per_call_timeout_s,
                                                     remaining_global)))
            except FutTimeout:
                continue  # re-check deadlines on next iteration
            except StopIteration:
                break
            pending.discard(done)
            try:
                ex, sym, pair = done.result(timeout=0)
                out.setdefault(ex, {})[sym] = pair
            except Exception:
                pass  # already (0, 0); nothing to do
    finally:
        # Cancel any still-pending futures so they don't bleed into the
        # next refresh's accounting.
        for fut in pending:
            fut.cancel()

    return out


def fetch_grid(spot: nexrade.Spot, exchanges: list, symbols: list) -> dict:
    """
    Hybrid fetcher: bulk tickers first, targeted fallback for missing cells.

    Returns ``{exchange: {symbol: (bid, ask)}}``.
    """
    grid, fallback_work = _fetch_bulk(spot, exchanges, symbols)

    if fallback_work:
        fallback = _fetch_fallback(fallback_work, FALLBACK_WORKERS)
        for ex, per_sym in fallback.items():
            grid[ex].update(per_sym)

    return grid


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def render_dashboard(grid: dict, exchanges: list, symbols: list,
                     iteration: int, present: int, fallback_calls: int):
    """Build and print the termplot table for the current snapshot."""
    rows = []
    for ex in exchanges:
        row = [ex.upper()]
        for sym in symbols:
            bid, ask = grid.get(ex, {}).get(sym, (0.0, 0.0))
            row.append(fmt_cell(bid, ask))
        rows.append(row)

    expected = len(exchanges) * len(symbols)
    missing = expected - present

    title = "Cross-Exchange Best Bid / Ask"
    if missing:
        title += f"   ({missing} cell{'s' if missing != 1 else ''} missing)"

    table_str = plt.table(
        rows,
        headers=["Exchange"] + symbols,
        title=title,
        style="box",
        border_color="cyan",
        header_color="white",
        header_bg="blue+",
        title_color="yellow",
        text_style="bold",
    )

    footer = (f"  refresh={REFRESH_S}s  iters={iteration}  "
              f"updated={datetime.now().strftime('%H:%M:%S')}  "
              f"present={present}/{expected}  "
              f"fallback={fallback_calls}  –  Ctrl+C to stop")

    print(table_str)
    sys.stdout.write("\033[7m" + footer + "\033[0m\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------- #
# Main loop
# --------------------------------------------------------------------------- #
def main():
    print(f"\033[1;36mInitializing nexrade Spot aggregator "
          f"({len(EXCHANGES)} exchanges)...\033[0m", flush=True)

    spot = nexrade.Spot({
        "exchanges":     EXCHANGES,
        "is_show_error": False,        # suppress per-call errors; dashboard
                                       # surfaces failure via placeholder cells
        "max_workers":   MAX_WORKERS,
        # Disable all caches that the dashboard touches, so every refresh
        # hits the live API. Note: get_tickers_normalize() internally calls
        # get_tickers(delay=-1), which independently looks up 'get_tickers'
        # — so we must zero BOTH keys.
        "delays": {
            "get_tickers_normalize": 0,
            "get_tickers":          0,
            "get_bid_ask":          0,
        },
    })

    loaded = spot.list()
    print(f"\033[1;32m[OK]\033[0m Loaded: {loaded}", flush=True)
    expected_cells = len(EXCHANGES) * len(SYMBOLS)
    print(f"\033[1;36mWatching {len(EXCHANGES)} exchanges × "
          f"{len(SYMBOLS)} symbols = {expected_cells} cells, "
          f"refreshing every {REFRESH_S}s.\033[0m", flush=True)
    print("\033[2mData source: Spot.all_tickers_normalize() — "
          f"one bulk call per exchange, fetched in parallel "
          f"({'fallback OFF — real-time' if not ENABLE_FALLBACK else 'fallback ON'}).\033[0m",
          flush=True)

    plt.clear_terminal()
    plt.sleep(1)

    # Long-lived executor for the fallback phase (only used if ENABLE_FALLBACK).
    fallback_pool = ThreadPoolExecutor(
        max_workers=FALLBACK_WORKERS,
        thread_name_prefix="bidask-fallback",
    )

    iteration = 0
    try:
        while True:
            iteration += 1

            t0 = time.time()
            deadline_ts = t0 + FETCH_TIMEOUT_S
            grid, fallback_work = _fetch_bulk(spot, EXCHANGES, SYMBOLS)
            fallback_calls = len(fallback_work) if ENABLE_FALLBACK else 0

            if ENABLE_FALLBACK and fallback_calls:
                fallback = _fetch_fallback(
                    fallback_work,
                    executor=fallback_pool,
                    deadline_s=deadline_ts,
                    per_call_timeout_s=FALLBACK_CALL_TIMEOUT_S,
                )
                for ex, per_sym in fallback.items():
                    grid[ex].update(per_sym)

            fetch_ms = (time.time() - t0) * 1000

            present = sum(
                1 for ex in EXCHANGES for sym in SYMBOLS
                if _has_valid(grid.get(ex, {}).get(sym, (0, 0)))
            )

            plt.clear_terminal()
            try:
                render_dashboard(grid, EXCHANGES, SYMBOLS, iteration,
                                 present, fallback_calls)
            except UnicodeEncodeError:
                print(f"[#{iteration}] fetch={fetch_ms:.0f}ms  "
                      f"present={present}/{expected_cells}  "
                      f"fallback={fallback_calls}  "
                      f"(install Windows Terminal for full color)")

            plt.sleep(REFRESH_S)

    except KeyboardInterrupt:
        plt.clear_terminal()
        print("Dashboard stopped.")
        sys.exit(0)
    finally:
        fallback_pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()