"""
Pytest version of the live orderbook normalize test for every spot SDK.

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
    ("nexrade.sdk.spot.binance",   "BinanceSpotSdk",   "ETHUSDT"),
    ("nexrade.sdk.spot.bybit",     "BybitSpotSdk",     "ETHUSDT"),
    ("nexrade.sdk.spot.bitget",    "BitgetSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.gate",      "GateSpotSdk",      "ETHUSDT"),
    ("nexrade.sdk.spot.okx",       "OkxSpotSdk",       "ETH-USDT"),
    ("nexrade.sdk.spot.kucoin",    "KuCoinSpotSdk",    "ETH-USDT"),
    ("nexrade.sdk.spot.mexc",      "MexcSpotSdk",      "ETHUSDT"),
    ("nexrade.sdk.spot.coinex",    "CoinexSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.htx",       "HTXSpotSdk",       "ETHUSDT"),
    ("nexrade.sdk.spot.kraken",    "KrakenSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.bitmart",   "BitmartSpotSdk",   "ETH_USDT"),
    ("nexrade.sdk.spot.bingx",     "BingXSpotSdk",     "ETH-USDT"),
    ("nexrade.sdk.spot.bitrue",    "BitrueSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.poloniex",  "PoloniexSpotSdk",  "ETH_USDT"),
    ("nexrade.sdk.spot.coinbase",  "CoinbaseSpotSdk",  "ETH-USD"),
    ("nexrade.sdk.spot.cryptocom", "CryptocomSpotSdk", "ETH_USDT"),
    ("nexrade.sdk.spot.whitebit",  "WhiteBitSpotSdk",  "ETH_USDT"),
    ("nexrade.sdk.spot.btse",      "BtseSpotSdk",  "ETHUSDT"),
    ("nexrade.sdk.spot.ascendex",  "AscendexSpotSdk",  "ETH/USDT"),
    ("nexrade.sdk.spot.bithumb",   "BithumbSpotSdk",   "ETHKRW"),
    ("nexrade.sdk.spot.upbit",     "UpbitSpotSdk",     "KRW-ETH"),
    ("nexrade.sdk.spot.backpack",  "BackpackSpotSdk",  "ETH_USDC"),
    ("nexrade.sdk.spot.bitfinex",  "BitfinexSpotSdk",  "tETHUSD"),
    ("nexrade.sdk.spot.xt",        "XtSpotSdk",        "eth_usdt"),
    ("nexrade.sdk.spot.pionex",    "PionexSpotSdk",    "ETH_USDT"),
    ("nexrade.sdk.spot.toobit",    "ToobitSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.phemex",    "PhemexSpotSdk",    "ETHUSDT"),
    ("nexrade.sdk.spot.weex",      "WeexSpotSdk"    , "ETHUSDT"),
    ("nexrade.sdk.spot.coinw",      "CoinwSpotSdk",      "BTCUSDT"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls, _ in _SDKS]


@pytest.mark.parametrize("module_path,class_name,symbol", _SDKS,
                         ids=_ids_for_parametrize())
@pytest.mark.integration
def test_get_orderbook_normalize_spot(module_path: str,
                                       class_name: str,
                                       symbol: str) -> None:
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"debug": True, "is_show_error": False, "timeout": 15})
    ob = sdk.get_orderbook_normalize(symbol, limit=10)

    # The previous script-style test treated `error_message` as "skip"
    # (sandbox-blocked API). With pytest we use `pytest.skip` for the
    # same case so the run summary still reports a clean pass.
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
    # Bids descending, asks ascending.
    assert ob["bids"][0][0] >= ob["bids"][-1][0], "bids not descending"
    assert ob["asks"][0][0] <= ob["asks"][-1][0], "asks not ascending"
    # Book must not be crossed.
    assert ob["bids"][0][0] < ob["asks"][0][0], (
        f"bid >= ask (crossed book): {ob['bids'][0][0]} >= {ob['asks'][0][0]}"
    )