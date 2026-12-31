"""
Pytest version of the live kline normalize test for every future SDK.

Hits each future exchange's public ``get_kline_normalize`` once and
asserts the shape / ordering / millisecond-resolution / OHLC invariants.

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
_SDKS: List[Tuple[str, str, str]] = [
    ("nexrade.sdk.future.binance",   "BinanceFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.bybit",     "BybitFutureSdk",     "BTCUSDT"),
    ("nexrade.sdk.future.bitget",    "BitgetFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.bitmart",   "BitmartFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.coinex",    "CoinexFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.cryptocom", "CryptocomFutureSdk", "BTCUSDT"),
    ("nexrade.sdk.future.gate",      "GateFutureSdk",      "BTC_USDT"),
    ("nexrade.sdk.future.htx",       "HTXFutureSdk",       "BTCUSDT"),
    ("nexrade.sdk.future.kraken",    "KrakenFutureSdk",    "BTCUSD"),
    ("nexrade.sdk.future.kucoin",    "KuCoinFutureSdk",    "XBTUSDT"),
    ("nexrade.sdk.future.mexc",      "MexcFutureSdk",      "BTCUSDT"),
    ("nexrade.sdk.future.okx",       "OkxFutureSdk",       "BTCUSDT"),
    ("nexrade.sdk.future.phemex",    "PhemexFutureSdk",    "BTCUSD"),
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


@pytest.mark.parametrize("module_path,class_name,symbol", _SDKS,
                         ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_kline_normalize_future(module_path: str,
                                    class_name: str,
                                    symbol: str) -> None:
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    candles = sdk.get_kline_normalize(symbol, "1h", limit=10)

    # Must not be the SDK's error sentinel.
    assert candles != sdk.error_message, "returned error_message"

    # Shape
    assert isinstance(candles, list), f"not a list: {type(candles)}"
    assert len(candles) > 0, "empty list"
    assert len(candles[0]) == 8, f"wrong field count: {len(candles[0])}"

    # Ordering
    if len(candles) > 1:
        assert candles[0][0] < candles[-1][0], "not ascending"

    # Millisecond timestamps
    assert candles[0][0] > 10 ** 12, f"ts not in ms: {candles[0][0]}"

    # OHLC bounds — every open/close must be within [low, high].
    for c in candles:
        o, h, l, close = c[1:5]
        assert l <= o <= h, f"OOB: o={o} h={h} l={l}"
        assert l <= close <= h, f"OOB: c={close} h={h} l={l}"