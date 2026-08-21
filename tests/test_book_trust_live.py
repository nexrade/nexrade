"""
Live demo / smoke test for the clean_and_score pipeline against the real
HTX orderbook.

Snaps each symbol's orderbook repeatedly over a short window, then runs the
combined pipeline: SpoofFilter cleans every snapshot, BookTrust scores the
cleaned stream. Reports the trust verdict plus how much spoofing the book
saw over the window.

Run directly (defaults: 10 snaps, 1.5s apart ≈ 15s per symbol):
    python tests/test_book_trust_live.py
    python tests/test_book_trust_live.py --snaps 20 --interval 2

Hits the live public HTX API — no credentials needed.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.spot.htx import HTXSpotSdk
from nexrade.indicators import clean_and_score


def snap_stream(sdk, symbol, snaps, interval):
    """Collect `snaps` orderbook snapshots, `interval` seconds apart."""
    stream = []
    for i in range(snaps):
        ob = sdk.get_orderbook_normalize(symbol, limit=20)
        if ob == sdk.error_message:
            return None
        stream.append({'timestamp': int(time.time() * 1000), 'orderbook': ob})
        if i < snaps - 1:
            time.sleep(interval)
    return stream


def run_symbol(sdk, symbol, snaps, interval):
    print(f"\n{'=' * 70}\n{symbol}  ({snaps} snaps, {interval}s apart)\n{'=' * 70}")
    stream = snap_stream(sdk, symbol, snaps, interval)
    if stream is None:
        print("  API blocked / unavailable (sandbox geo-restriction) — skipped")
        return

    # One call: clean every snapshot (SpoofFilter) then score (BookTrust).
    res = clean_and_score(stream, depth=10)
    print (res)
    print(f"trust_score      : {res['trust_score']:.3f}")
    print(f"verdict          : {res['verdict']}")
    print(f"  persistence    : {res['persistence_score']:.3f} "
          f"(bid {res['bid_persistence']:.3f} / ask {res['ask_persistence']:.3f})")
    print(f"  depth_stability: {res['depth_stability']:.3f}")
    print(f"  spread_stability:{res['spread_stability']:.3f}")
    print(f"  touch_stability: {res['touch_stability']:.3f}")
    print(f"spoofs removed   : {res['spoofs_removed_total']} "
          f"(in {res['snapshots_with_spoofs']}/{res['snapshot_count']} snaps, "
          f"rate {res['spoof_rate']:.2f})")
    print(f"avg_mid={res['avg_mid']:.6f}  avg_spread={res['avg_spread']:.6f}  "
          f"window={res['window_ms'] / 1000:.1f}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--snaps', type=int, default=10)
    ap.add_argument('--interval', type=float, default=1.5)
    ap.add_argument('--symbols', nargs='+', default=['FLOWUSDT', 'ONTUSDT'])
    args = ap.parse_args()

    sdk = HTXSpotSdk({"debug": False, "is_show_error": False, "timeout": 15})
    for symbol in args.symbols:
        run_symbol(sdk, symbol, args.snaps, args.interval)


if __name__ == "__main__":
    main()
