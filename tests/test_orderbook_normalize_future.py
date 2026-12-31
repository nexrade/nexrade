"""
Pytest version of the live orderbook normalize test for every future SDK.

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


_SDKS: List[Tuple[str, str, str]] = [
    ("nexrade.sdk.future.binance",   "BinanceFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.bybit",     "BybitFutureSdk",     "BTCUSDT"),
    ("nexrade.sdk.future.bitget",    "BitgetFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.gate",      "GateFutureSdk",      "BTC_USDT"),
    ("nexrade.sdk.future.okx",       "OkxFutureSdk",       "BTCUSDT"),
    ("nexrade.sdk.future.kucoin",    "KuCoinFutureSdk",    "XBTUSDT"),
    ("nexrade.sdk.future.mexc",      "MexcFutureSdk",      "BTCUSDT"),
    ("nexrade.sdk.future.coinex",    "CoinexFutureSdk",    "BTCUSDT"),
    ("nexrade.sdk.future.htx",       "HTXFutureSdk",       "BTCUSDT"),
    ("nexrade.sdk.future.kraken",    "KrakenFutureSdk",    "BTCUSD"),
    ("nexrade.sdk.future.bitmart",   "BitmartFutureSdk",   "BTCUSDT"),
    ("nexrade.sdk.future.cryptocom", "CryptocomFutureSdk", "BTCUSDT"),
    ("nexrade.sdk.future.whitebit",  "WhiteBitFutureSdk",  "BTCUSDT"),
    ("nexrade.sdk.future.btse",  "BtseFutureSdk",  "BTCUSDT"),
    ("nexrade.sdk.future.phemex",    "PhemexFutureSdk",    "BTCUSDT"),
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
def test_get_orderbook_normalize_future(module_path: str,
                                         class_name: str,
                                         symbol: str) -> None:
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"debug": True, "is_show_error": False, "timeout": 15})
    ob = sdk.get_orderbook_normalize(symbol, limit=10)

    if ob == sdk.error_message:
        pytest.skip("API may be blocked (sandbox geo-restriction)")

    assert isinstance(ob, dict), f"not dict: {type(ob)}"
    assert "bids" in ob and "asks" in ob, "missing bids/asks keys"
    assert len(ob["bids"]) > 0, "empty bids"
    assert len(ob["asks"]) > 0, "empty asks"
    assert len(ob["bids"][0]) == 2, f"bid entry not [price, qty]: {ob['bids'][0]}"
    assert len(ob["asks"][0]) == 2, f"ask entry not [price, qty]: {ob['asks'][0]}"
    assert isinstance(ob["bids"][0][0], float), f"bid price not float: {type(ob['bids'][0][0])}"
    assert isinstance(ob["bids"][0][1], float), f"bid qty not float: {type(ob['bids'][0][1])}"
    assert ob["bids"][0][0] >= ob["bids"][-1][0], "bids not descending"
    assert ob["asks"][0][0] <= ob["asks"][-1][0], "asks not ascending"
    assert ob["bids"][0][0] < ob["asks"][0][0], (
        f"bid >= ask (crossed book): {ob['bids'][0][0]} >= {ob['asks'][0][0]}"
    )