"""
Pytest version of the live kline normalize test for every spot exchange.

Hits each exchange's public ``get_kline_normalize`` once and asserts the
shape / ordering / millisecond-resolution / OHLC invariants.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

# Make sure the repo root is importable when pytest is invoked from any cwd.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# (module, class, symbol) triples — one per exchange.
_SDKS: List[Tuple[str, str, str]] = [
    ("nexrade.sdk.spot.binance",   "BinanceSpotSdk",   "BTCUSDT"),
    ("nexrade.sdk.spot.bybit",     "BybitSpotSdk",     "BTCUSDT"),
    ("nexrade.sdk.spot.bitget",    "BitgetSpotSdk",    "BTCUSDT"),
    ("nexrade.sdk.spot.gate",      "GateSpotSdk",      "BTC_USDT"),
    ("nexrade.sdk.spot.okx",       "OkxSpotSdk",       "BTC-USDT"),
    ("nexrade.sdk.spot.kucoin",    "KuCoinSpotSdk",    "BTC-USDT"),
    ("nexrade.sdk.spot.mexc",      "MexcSpotSdk",      "BTCUSDT"),
    ("nexrade.sdk.spot.coinex",    "CoinexSpotSdk",    "BTCUSDT"),
    ("nexrade.sdk.spot.htx",       "HTXSpotSdk",       "btcusdt"),
    ("nexrade.sdk.spot.kraken",    "KrakenSpotSdk",    "XBTUSDT"),
    ("nexrade.sdk.spot.bitmart",   "BitmartSpotSdk",   "BTC_USDT"),
    ("nexrade.sdk.spot.bingx",     "BingXSpotSdk",     "BTC-USDT"),
    ("nexrade.sdk.spot.bitrue",    "BitrueSpotSdk",    "BTCUSDT"),
    ("nexrade.sdk.spot.poloniex",  "PoloniexSpotSdk",  "BTC_USDT"),
    ("nexrade.sdk.spot.cryptocom", "CryptocomSpotSdk", "BTC_USDT"),
    ("nexrade.sdk.spot.coinbase",  "CoinbaseSpotSdk",  "BTC-USD"),
    ("nexrade.sdk.spot.whitebit",  "WhiteBitSpotSdk",  "BTC_USDT"),
    ("nexrade.sdk.spot.btse",      "BtseSpotSdk",  "BTCUSDT"),
    ("nexrade.sdk.spot.ascendex",  "AscendexSpotSdk",  "BTC/USDT"),
    ("nexrade.sdk.spot.phemex",    "PhemexSpotSdk",    "BTCUSDT"),
    ("nexrade.sdk.spot.bithumb",   "BithumbSpotSdk",   "BTCKRW"),
    ("nexrade.sdk.spot.upbit",     "UpbitSpotSdk",     "KRW-BTC"),
    ("nexrade.sdk.spot.backpack",  "BackpackSpotSdk",  "BTC_USDC"),
    ("nexrade.sdk.spot.bitfinex",  "BitfinexSpotSdk",  "tBTCUSD"),
    ("nexrade.sdk.spot.xt",        "XtSpotSdk",        "btc_usdt"),
    ("nexrade.sdk.spot.pionex",    "PionexSpotSdk",    "BTC_USDT"),
    ("nexrade.sdk.spot.toobit",    "ToobitSpotSdk",    "BTCUSDT"),
    ("nexrade.sdk.spot.weex",      "WeexSpotSdk",      "BTCUSDT"),
    ("nexrade.sdk.spot.coinw",      "CoinwSpotSdk",      "BTCUSDT"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls, _ in _SDKS]


@pytest.mark.parametrize("module_path,class_name,symbol", _SDKS,
                         ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_kline_normalize(module_path: str,
                              class_name: str,
                              symbol: str) -> None:
    """One exchange, one symbol, one kline fetch, lots of invariants."""
    import importlib
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    candles = sdk.get_kline_normalize(symbol, "1h", limit=10)

    # Shape
    assert isinstance(candles, list), f"not a list: {type(candles)}"
    assert len(candles) > 0, "empty candles"
    assert len(candles[0]) == 8, f"wrong field count: {len(candles[0])}"

    # Ordering — must be ascending in time.
    if len(candles) > 1:
        assert candles[0][0] < candles[-1][0], "not ascending"

    # Millisecond timestamps.
    assert candles[0][0] > 10 ** 12, f"ts not in ms: {candles[0][0]}"

    # OHLC bounds — every open/close must be within [low, high].
    for c in candles:
        o, h, l, close = c[1:5]
        assert l <= o <= h, f"OOB: o={o} h={h} l={l}"
        assert l <= close <= h, f"OOB: c={close} h={h} l={l}"