"""
Live demo / smoke test for the SpoofFilter against the real HTX orderbook.

Runs the exact symbols from the bug report (FLOWUSDT had a spoofed bid at
0.026853) and prints the raw book next to the cleaned book plus diagnostics.

Run directly:
    python tests/test_spoof_filter_live.py

This hits the live public HTX API — no credentials needed.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.spot.htx import HTXSpotSdk
from nexrade.indicators import SpoofFilter


def _fmt(levels, n=6):
    return ", ".join(f"[{p}, {q}]" for p, q in levels[:n])


def run_symbol(sdk, sf, symbol):
    print(f"\n{'=' * 70}\n{symbol}\n{'=' * 70}")
    ob = sdk.get_orderbook_normalize(symbol, limit=20)
    if ob == sdk.error_message:
        print("  API blocked / unavailable (sandbox geo-restriction) — skipped")
        return

    print("RAW top bids :", _fmt(ob['bids']))
    print("RAW top asks :", _fmt(ob['asks']))

    clean = sf.calculate(ob)

    print("-" * 70)
    print("CLEAN bids   :", _fmt(clean['bids']))
    print("CLEAN asks   :", _fmt(clean['asks']))
    print("-" * 70)
    print(f"removed_count: {clean['removed_count']}")
    if clean['removed_bids']:
        print("removed bids :", _fmt(clean['removed_bids']))
    if clean['removed_asks']:
        print("removed asks :", _fmt(clean['removed_asks']))
    print(f"mid    before={clean['mid_before']:.6f}  after={clean['mid_after']:.6f}")
    print(f"spread before={clean['spread_before']:.6f}  after={clean['spread_after']:.6f}")


def main():
    sdk = HTXSpotSdk({"debug": False, "is_show_error": False, "timeout": 15})
    sf = SpoofFilter()
    for symbol in ("FLOWUSDT", "ONTUSDT"):
        run_symbol(sdk, sf, symbol)


if __name__ == "__main__":
    main()
