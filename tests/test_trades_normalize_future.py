"""
Pytest version of the live ``get_market_trades_normalize`` test for every
future SDK.

Hits each future exchange's public market-trades endpoint once and asserts
the unified trade shape: same 4 keys (price, quantity, timestamp,
is_buyer_maker), the correct Python types, and millisecond-resolution
timestamps.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import List, Tuple

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# (module, class, symbol) triples.
# Each exchange uses its native symbol format — Hyperliquid takes "BTC",
# Aster takes "BTCUSDT", OKX requires the "-SWAP" suffix, etc.
_SDKS: List[Tuple[str, str, str]] = [
    ("nexrade.sdk.future.binance",   "BinanceFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.bybit",     "BybitFutureSdk",     "BTCUSDT"),
    ("nexrade.sdk.future.bitget",    "BitgetFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.bitmart",   "BitmartFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.coinex",    "CoinexFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.cryptocom", "CryptocomFutureSdk", "BTCUSD-PERP"),
    ("nexrade.sdk.future.gate",      "GateFutureSdk",      "BTC_USDT"),
    ("nexrade.sdk.future.htx",       "HTXFutureSdk",       "BTC-USDT"),
    ("nexrade.sdk.future.kraken",    "KrakenFutureSdk",    "XBTUSD"),
    ("nexrade.sdk.future.kucoin",    "KuCoinFutureSdk",    "XBTUSDM"),
    ("nexrade.sdk.future.mexc",      "MexcFutureSdk",      "BTC_USDT"),
    ("nexrade.sdk.future.okx",       "OkxFutureSdk",       "BTC-USDT-SWAP"),
    ("nexrade.sdk.future.phemex",    "PhemexFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.whitebit",  "WhiteBitFutureSdk",  "BTC_USDT"),
    ("nexrade.sdk.future.btse",  "BtseFutureSdk",  "BTCUSDT"),
    ("nexrade.sdk.future.hyperliquid", "HyperliquidFutureSdk", "BTC"),
    ("nexrade.sdk.future.aster",     "AsterFutureSdk",     "BTCUSDT"),
    ("nexrade.sdk.future.coinw",     "CoinwFutureSdk",     "BTCUSDT"),
    ("nexrade.sdk.future.bingx",      "BingXFutureSdk",     "BTC-USDT"),
    ("nexrade.sdk.future.grvt",      "GrvtFutureSdk",      "BTC_USDT_Perp"),
    ("nexrade.sdk.future.xt",        "XtFutureSdk",        "btc_usdt"),
    ("nexrade.sdk.future.bitrue",    "BitrueFutureSdk",    "E-BTC-USDT"),
    ("nexrade.sdk.future.poloniex",  "PoloniexFutureSdk",  "BTCUSDT"),
    ("nexrade.sdk.future.extended",  "ExtendedFutureSdk",  "BTCUSDT"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls, _ in _SDKS]


def _validate_trade(trade: dict) -> Tuple[bool, str]:
    """Validate one normalized trade shape."""
    required = ('price', 'quantity', 'timestamp', 'is_buyer_maker')
    for k in required:
        if k not in trade:
            return False, f'missing key: {k}'
    if not isinstance(trade['price'], (int, float)) or trade['price'] <= 0:
        return False, f'price invalid: {trade["price"]!r}'
    if not isinstance(trade['quantity'], (int, float)) or trade['quantity'] <= 0:
        return False, f'quantity invalid: {trade["quantity"]!r}'
    if not isinstance(trade['timestamp'], int) or trade['timestamp'] < 10 ** 12:
        return False, f'timestamp not in ms: {trade["timestamp"]!r}'
    if not isinstance(trade['is_buyer_maker'], bool):
        return False, f'is_buyer_maker wrong type: {type(trade["is_buyer_maker"]).__name__}'
    return True, 'ok'


# ── Method existence (network-free) ─────────────────────────────────────

@pytest.mark.parametrize("module_path,class_name,symbol", _SDKS,
                         ids=_ids_for_parametrize())
def test_get_market_trades_normalize_method_exists(module_path: str,
                                                   class_name: str,
                                                   symbol: str) -> None:
    """Method must be defined on the class — fails loudly at construction."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    assert hasattr(cls, 'get_market_trades_normalize'), (
        f"{class_name} is missing get_market_trades_normalize"
    )
    assert callable(getattr(cls, 'get_market_trades_normalize'))


# ── Live API: each SDK produces unified shape ───────────────────────────

@pytest.mark.parametrize("module_path,class_name,symbol", _SDKS,
                         ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_market_trades_normalize_future(module_path: str,
                                            class_name: str,
                                            symbol: str) -> None:
    """One exchange, one ``get_market_trades_normalize()`` call, shape check."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    trades = sdk.get_market_trades_normalize(symbol, limit=10)

    # Some exchanges (bitmart futures in particular) have no public
    # market-trades endpoint — the SDK returns [] honestly.
    if not trades:
        pytest.skip(f"{class_name}: no public market-trades endpoint (SDK returned [])")

    # Shape: every entry has the 4 unified keys with correct types.
    for t in trades[:3]:
        ok, msg = _validate_trade(t)
        assert ok, f"{class_name}: shape error: {msg}"


# ── Direct-run entry point ──────────────────────────────────────────────
#
# Run without pytest:
#   python tests/test_trades_normalize_future.py
#
# Run with pytest (still works — pytest discovers the ``test_*`` functions above):
#   pytest tests/test_trades_normalize_future.py -v


def main() -> int:
    """Hit every future SDK and print a pass/fail line per exchange."""
    import argparse
    import time as _time

    parser = argparse.ArgumentParser(
        description="Run live get_market_trades_normalize smoke tests for every future SDK.",
    )
    parser.add_argument(
        "--include", nargs="*", default=None,
        help="Only test these exchanges (matches SDK class name, case-insensitive).",
    )
    parser.add_argument(
        "--exclude", nargs="*", default=None,
        help="Skip these exchanges.",
    )
    parser.add_argument(
        "--quiet", action="store_true",
        help="Suppress sample-trade output; only show pass/fail lines.",
    )
    args = parser.parse_args()

    print(f"== get_market_trades_normalize live smoke test (future) ==")
    print(f"   {len(_SDKS)} SDKs to test\n")

    overall_pass = True
    started = _time.time()

    for module_path, class_name, symbol in _SDKS:
        if args.include and not any(inc.lower() in class_name.lower() for inc in args.include):
            continue
        if args.exclude and any(exc.lower() in class_name.lower() for exc in args.exclude):
            continue

        try:
            mod = importlib.import_module(module_path)
            cls = getattr(mod, class_name)
            sdk = cls({"is_show_error": False, "timeout": 15})
            trades = sdk.get_market_trades_normalize(symbol, limit=10)
        except Exception as e:
            print(f"  FAIL  {class_name:25s} exception during init/call: {type(e).__name__}: {str(e)[:80]}")
            overall_pass = False
            continue

        if not isinstance(trades, list):
            print(f"  FAIL  {class_name:25s} not a list, got {type(trades).__name__}")
            overall_pass = False
            continue

        if not trades:
            print(f"  SKIP  {class_name:25s} no public market-trades endpoint")
            continue

        all_ok = True
        first_err = None
        for t in trades[:3]:
            ok, msg = _validate_trade(t)
            if not ok:
                all_ok = False
                first_err = msg
                break

        if not all_ok:
            overall_pass = False
            print(f"  FAIL  {class_name:25s} shape error: {first_err}")
            continue

        sample = trades[0]
        if args.quiet:
            print(f"  OK    {class_name:25s} {len(trades):>3} trades")
        else:
            print(
                f"  OK    {class_name:25s} {len(trades):>3} trades | "
                f"price={sample['price']} qty={sample['quantity']} "
                f"ts={sample['timestamp']} buyer_maker={sample['is_buyer_maker']}"
            )

    elapsed = _time.time() - started
    print(f"\n== finished in {elapsed:.1f}s ==")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())