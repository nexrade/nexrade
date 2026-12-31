"""
Tests for ``my_position_normalize()`` across every future exchange SDK.

Goal: every SDK's ``my_position_normalize(delay=-1)`` returns a list of
dicts with exactly the 12 unified position keys, in the unified nexrade
position schema (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).

Because the underlying ``my_position`` endpoint is **authenticated**, the
live parametrized test only verifies the SDK exposes the method and
returns a list (an unauthed exchange will gracefully return ``[]`` after
the redis-cache miss). Per-exchange schema coverage and side-handling
quirks are exercised by the ``unittest.mock``-based end-to-end tests
that inject canned raw envelopes.

Run with:
    pytest --ignore=tests/termplot tests/test_position_normalize_future.py -v
    # Offline:
    pytest --skip-integration tests/test_position_normalize_future.py -v
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock, patch

import pytest

# Make sure the repo root is importable when pytest is invoked from any cwd.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# Unified position schema — must stay in lock-step with
# ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``.
UNIFIED_KEYS: Dict[str, type] = {
    'symbol':           str,
    'side':             str,
    'positionSide':     str,
    'contracts':        float,
    'entryPrice':       float,
    'markPrice':        float,
    'leverage':         float,
    'unrealizedPnl':    float,
    'liquidationPrice': float,
    'notional':         float,
    'marginMode':       str,
    'timestamp':        int,
}


# (module, class) pairs — one per future exchange SDK. 24 entries.
# Trade.xyz is omitted: ``TradexyzFutureSdk`` subclasses
# ``HyperliquidFutureSdk``, so it is covered by construction.
_SDKS: List[Tuple[str, str]] = [
    ("nexrade.sdk.future.binance",     "BinanceFutureSdk"),
    ("nexrade.sdk.future.bybit",       "BybitFutureSdk"),
    ("nexrade.sdk.future.okx",         "OkxFutureSdk"),
    ("nexrade.sdk.future.bitget",      "BitgetFutureSdk"),
    ("nexrade.sdk.future.mexc",        "MexcFutureSdk"),
    ("nexrade.sdk.future.gate",        "GateFutureSdk"),
    ("nexrade.sdk.future.htx",         "HTXFutureSdk"),
    ("nexrade.sdk.future.kucoin",      "KuCoinFutureSdk"),
    ("nexrade.sdk.future.coinex",      "CoinexFutureSdk"),
    ("nexrade.sdk.future.cryptocom",   "CryptocomFutureSdk"),
    ("nexrade.sdk.future.phemex",      "PhemexFutureSdk"),
    ("nexrade.sdk.future.bitmart",     "BitmartFutureSdk"),
    ("nexrade.sdk.future.kraken",      "KrakenFutureSdk"),
    ("nexrade.sdk.future.whitebit",    "WhiteBitFutureSdk"),
    ("nexrade.sdk.future.btse",    "BtseFutureSdk"),
    ("nexrade.sdk.future.hyperliquid", "HyperliquidFutureSdk"),
    ("nexrade.sdk.future.aster",       "AsterFutureSdk"),
    ("nexrade.sdk.future.bingx",       "BingXFutureSdk"),
    ("nexrade.sdk.future.grvt",        "GrvtFutureSdk"),
    ("nexrade.sdk.future.xt",          "XtFutureSdk"),
    ("nexrade.sdk.future.bitrue",      "BitrueFutureSdk"),
    ("nexrade.sdk.future.extended",    "ExtendedFutureSdk"),
    ("nexrade.sdk.future.poloniex",    "PoloniexFutureSdk"),
    ("nexrade.sdk.future.deepcoin",    "DeepcoinFutureSdk"),
    ("nexrade.sdk.future.orangex",     "OrangexFutureSdk"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls in _SDKS]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _validate_schema(record: Dict[str, Any], exchange: str) -> None:
    """Every record has exactly the 12 unified keys, with the documented
    Python types. Empty / wrong-type values fail."""
    assert isinstance(record, dict), f"{exchange}: record is not a dict"
    assert set(record.keys()) == set(UNIFIED_KEYS.keys()), (
        f"{exchange}: keys mismatch\n"
        f"  got     : {sorted(record.keys())}\n"
        f"  expected: {sorted(UNIFIED_KEYS.keys())}"
    )
    for key, expected_type in UNIFIED_KEYS.items():
        value = record[key]
        if expected_type is float:
            assert isinstance(value, (int, float)) and not isinstance(value, bool), (
                f"{exchange}: {key}={value!r} ({type(value).__name__})"
            )
        elif expected_type is int:
            assert isinstance(value, int) and not isinstance(value, bool), (
                f"{exchange}: {key}={value!r} ({type(value).__name__})"
            )
        else:
            assert isinstance(value, expected_type), (
                f"{exchange}: {key}={value!r} ({type(value).__name__})"
            )


def _validate_position_invariants(record: Dict[str, Any], exchange: str) -> None:
    """Per-record invariants: contracts non-negative, side is canonical,
    symbol uppercase and not empty."""
    assert record['contracts'] >= 0, (
        f"{exchange}: negative contracts {record['contracts']!r}"
    )
    assert record['side'] in ('', 'long', 'short'), (
        f"{exchange}: side={record['side']!r}, expected long/short/''"
    )
    sym = record['symbol']
    assert isinstance(sym, str) and sym, f"{exchange}: empty symbol"
    assert sym == sym.upper(), f"{exchange}: lowercase symbol {sym!r}"


# ── Smoke: every SDK exposes the method ───────────────────────────────────────

@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
def test_my_position_normalize_method_exists(module_path: str, class_name: str) -> None:
    """The method must exist on the class — no AttributeError at call time."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    assert hasattr(cls, 'my_position_normalize'), (
        f"{class_name} is missing my_position_normalize"
    )
    assert callable(getattr(cls, 'my_position_normalize'))


# ── Smoke: every SDK returns a list (even when unauthed) ────────────────────

# This one really calls ``my_position`` on every venue. Without credentials
# each failure lands in ``_default_handle_error`` and sleeps the SDK's
# ``error_waiting`` (30s by default), so it must not run in an offline pass.
@pytest.mark.integration
@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
def test_my_position_normalize_returns_list(module_path: str, class_name: str) -> None:
    """``my_position_normalize()`` must return a list — never raise — even
    when the SDK is constructed without credentials (unauthed exchanges get
    an empty list after the redis-cache miss, not an exception)."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    try:
        result = sdk.my_position_normalize()
    except Exception as e:  # pragma: no cover — defensive
        pytest.fail(f"{class_name}: my_position_normalize raised {type(e).__name__}: {e}")
    assert isinstance(result, list), (
        f"{class_name}: returned {type(result).__name__}, expected list"
    )


# ── Helper unit tests (no network) ───────────────────────────────────────────

def test_normalize_position_record_binance_signed_both_crossed() -> None:
    """Binance futures (and its clone Aster) returns signed ``positionAmt`` with
    an explicit ``positionSide`` (BOTH / LONG / SHORT) and ``marginType``
    'crossed' / 'isolated'."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'symbol': 'BTCUSDT',
        'positionAmt': '0.5',
        'positionSide': 'BOTH',
        'entryPrice': '50000',
        'markPrice': '50100',
        'leverage': '20',
        'unRealizedProfit': '50',
        'liquidationPrice': '49000',
        'notional': '25050',
        'marginType': 'crossed',
        'updateTime': 1700000000000,
    }
    out = normalize_position_record(
        raw,
        side_keys=('positionSide',),
        side_map={'both': None, None: '', 'long': 'long', 'short': 'short'},
        margin_mode_map={'crossed': 'cross'},
    )
    assert out['symbol'] == 'BTCUSDT'
    # ``positionSide='BOTH'`` with signed positionAmt=0.5 (positive) is
    # one-way long — side is sign-derived 'long', positionSide is the
    # lowercased raw 'both' marker.
    assert out['side'] == 'long'
    assert out['positionSide'] == 'both'
    assert out['contracts'] == 0.5
    assert out['entryPrice'] == 50000.0
    assert out['markPrice'] == 50100.0
    assert out['leverage'] == 20.0
    assert out['unrealizedPnl'] == 50.0
    assert out['notional'] == 25050.0
    assert out['marginMode'] == 'cross'
    assert out['timestamp'] == 1700000000000
    assert set(out.keys()) == set(UNIFIED_KEYS.keys())


def test_normalize_position_record_binance_long_hedge() -> None:
    """Hedge mode: ``positionSide='LONG'`` → side='long', ``positionAmt`` is
    positive (long leg) or negative (short leg)."""
    from nexrade.utils.normalize import normalize_position_record

    # Long leg
    out = normalize_position_record(
        {'symbol': 'ETHUSDT', 'positionAmt': '1.0', 'positionSide': 'LONG',
         'entryPrice': '2000', 'markPrice': '2100', 'marginType': 'crossed'},
        side_keys=('positionSide',),
        side_map={'both': None, None: '', 'long': 'long', 'short': 'short'},
        margin_mode_map={'crossed': 'cross'},
    )
    assert out['side'] == 'long'
    assert out['positionSide'] == 'long'
    assert out['contracts'] == 1.0

    # Short leg (size negative)
    out = normalize_position_record(
        {'symbol': 'ETHUSDT', 'positionAmt': '-0.5', 'positionSide': 'SHORT',
         'entryPrice': '2000', 'markPrice': '2100', 'marginType': 'isolated'},
        side_keys=('positionSide',),
        side_map={'both': None, None: '', 'long': 'long', 'short': 'short'},
        margin_mode_map={'crossed': 'cross'},
    )
    assert out['side'] == 'short'
    assert out['positionSide'] == 'short'
    assert out['contracts'] == 0.5  # abs(-0.5)
    assert out['marginMode'] == 'isolated'


def test_normalize_position_record_bybit_unsigned_trademode() -> None:
    """Bybit: size is unsigned; side is explicit Buy/Sell; ``tradeMode`` is
    numeric (0=cross, 1=isolated)."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'symbol': 'BTCUSDT',
        'size': '0.3',
        'side': 'Buy',
        'avgPrice': '50000',
        'markPrice': '50100',
        'leverage': '10',
        'unrealisedPnl': '30',
        'liqPrice': '49000',
        'positionValue': '15030',
        'tradeMode': 0,
    }
    out = normalize_position_record(
        raw,
        size_keys=('size',),
        side_from_sign=False,
        side_keys=('side',),
        side_map={'buy': 'long', 'sell': 'short'},
        entry_keys=('avgPrice', 'entryPrice'),
        mark_keys=('markPrice', 'mark_price'),
        leverage_keys=('leverage',),
        pnl_keys=('unrealisedPnl', 'unrealizedPnl'),
        liq_keys=('liqPrice', 'liquidationPrice'),
        notional_keys=('positionValue', 'value', 'notional'),
        margin_mode_keys=('tradeMode',),
        margin_mode_map={'0': 'cross', '1': 'isolated'},
    )
    assert out['side'] == 'long'
    assert out['contracts'] == 0.3
    assert out['entryPrice'] == 50000.0
    assert out['marginMode'] == 'cross'


def test_normalize_position_record_okx_signed_net() -> None:
    """OKX: ``pos`` is signed; ``posSide='net'`` falls through to side-from-sign
    (size determines direction). Negative pos → short."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'instId': 'BTC-USDT-SWAP',
        'pos': '-0.4',
        'posSide': 'net',
        'avgPx': '50000',
        'markPx': '50100',
        'lever': '20',
        'upl': '-40',
        'liqPx': '49000',
        'notionalUsd': '20040',
        'mgnMode': 'cross',
    }
    out = normalize_position_record(
        raw,
        symbol_keys=('instId',),
        leverage_keys=('lever', 'leverage'),
        liq_keys=('liqPx', 'liquidationPrice'),
        notional_keys=('notionalUsd', 'notional', 'positionValue'),
        ts_keys=('uTime', 'updateTime', 'timestamp'),
    )
    # pos is -0.4 (short) and posSide='net' maps via _SIDE_CANON → ''
    # side_from_sign=True fallback → 'short' (size < 0)
    assert out['symbol'] == 'BTCUSDTSWAP'  # clean_symbol strips '-' but keeps SWAP
    assert out['side'] == 'short'
    assert out['positionSide'] == 'net'
    assert out['contracts'] == 0.4
    assert out['leverage'] == 20.0
    assert out['marginMode'] == 'cross'


def test_normalize_position_record_hyperliquid_flattened() -> None:
    """Hyperliquid: after inline flatten, the record carries flattened
    ``leverageValue`` and ``marginModeType`` (from nested ``leverage`` obj)
    and signed ``szi`` (positive → long)."""
    from nexrade.utils.normalize import normalize_position_record

    flat = {
        'coin': 'BTC',
        'szi': '0.5',
        'entryPx': '50000',
        'markPx': '50100',
        'leverageValue': 10,
        'marginModeType': 'cross',
        'unrealizedPnl': '50',
        'liquidationPx': '49000',
        'positionValue': '25050',
    }
    out = normalize_position_record(
        flat,
        symbol_keys=('coin',),
        size_keys=('szi',),
        side_from_sign=True,
        entry_keys=('entryPx',),
        mark_keys=('markPx', 'mark_price'),
        leverage_keys=('leverageValue',),
        pnl_keys=('unrealizedPnl', 'unrealisedPnl'),
        liq_keys=('liquidationPx',),
        notional_keys=('positionValue', 'value', 'notional'),
        margin_mode_keys=('marginModeType',),
        margin_mode_map={'cross': 'cross', 'isolated': 'isolated'},
    )
    assert out['symbol'] == 'BTC'
    assert out['side'] == 'long'
    assert out['contracts'] == 0.5
    assert out['leverage'] == 10.0
    assert out['marginMode'] == 'cross'


def test_normalize_position_record_mexc_numeric_side_openType() -> None:
    """MEXC: positionType numeric (1=long, 2=short); openType numeric
    (1=isolated, 2=cross). holdVol unsigned, so side_from_sign=False."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'symbol': 'BTCUSDT',
        'holdVol': '0.2',
        'positionType': 1,
        'openAvgPrice': '50000',
        'leverage': '20',
        'openType': 2,
    }
    out = normalize_position_record(
        raw,
        size_keys=('holdVol', 'total', 'size'),
        side_from_sign=False,
        side_keys=('positionType', 'holdSide'),
        side_map={'1': 'long', '2': 'short', 1: 'long', 2: 'short',
                  'long': 'long', 'short': 'short'},
        entry_keys=('openAvgPrice', 'holdAvgPrice'),
        margin_mode_keys=('openType',),
        margin_mode_map={'1': 'isolated', '2': 'cross'},
    )
    assert out['side'] == 'long'
    assert out['contracts'] == 0.2
    assert out['marginMode'] == 'cross'


def test_normalize_position_record_bitmart_position_type() -> None:
    """Bitmart: current_amount unsigned; position_type numeric; margin_type
    'crossed' / 'isolated'."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'symbol': 'BTCUSDT',
        'current_amount': '0.5',
        'position_type': 2,
        'entry_price': '50000',
        'mark_price': '50100',
        'leverage': '10',
        'unrealized_value': '50',
        'current_value': '25050',
        'margin_type': 'crossed',
    }
    out = normalize_position_record(
        raw,
        size_keys=('current_amount',),
        side_from_sign=False,
        side_keys=('position_type',),
        side_map={'1': 'long', '2': 'short', 1: 'long', 2: 'short'},
        notional_keys=('current_value', 'position_value'),
        margin_mode_keys=('margin_type',),
        margin_mode_map={'1': 'long', '2': 'short'},
    )
    assert out['side'] == 'short'
    assert out['contracts'] == 0.5
    assert out['marginMode'] == 'cross'  # 'crossed' falls through to _MARGIN_MODE_BASIC


def test_normalize_position_record_kraken_nested_merge() -> None:
    """Kraken: real fields live under ``raw['position']`` — nested_key
    merges them up before field lookups."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {
        'symbol': 'PF_XBTUSD',
        'position': {
            'size': '5000',
            'side': 'long',
            'entryPrice': '50000',
            'markPrice': '50100',
            'maxFixedLeverage': 50,
            'pnl': '50',
            'liquidationThreshold': '49000',
            'positionValue': '250500',
        },
    }
    out = normalize_position_record(
        raw,
        nested_key='position',
        size_keys=('size',),
        side_from_sign=False,
        side_keys=('side', 'posSide'),
        side_map={'long': 'long', 'short': 'short'},
        entry_keys=('price', 'entryPrice'),
        leverage_keys=('maxFixedLeverage', 'leverage'),
        pnl_keys=('pnl', 'unrealisedFunding', 'unrealisedPnl'),
        notional_keys=('positionValue', 'value', 'notional', 'marketValue'),
    )
    assert out['symbol'] == 'PFXBTUSD'  # clean_symbol strips _ in PF_XBTUSD
    assert out['side'] == 'long'
    assert out['contracts'] == 5000.0
    assert out['leverage'] == 50.0


def test_normalize_position_record_zero_size_dropped() -> None:
    """Zero-size positions are dropped (skip_zero=True default)."""
    from nexrade.utils.normalize import normalize_position_record

    assert normalize_position_record({'symbol': 'BTCUSDT', 'positionAmt': '0'}) == {}
    assert normalize_position_record(
        {'symbol': 'BTCUSDT', 'positionAmt': '0', 'posSide': 'net'},
        symbol_keys=('symbol',),
    ) == {}


def test_normalize_position_record_skip_zero_false_keeps_zero() -> None:
    """skip_zero=False keeps zero-size records (contracts=0)."""
    from nexrade.utils.normalize import normalize_position_record

    out = normalize_position_record(
        {'symbol': 'BTCUSDT', 'positionAmt': '0', 'markPrice': '50000'},
        skip_zero=False,
    )
    assert out['symbol'] == 'BTCUSDT'
    assert out['contracts'] == 0.0
    assert out['markPrice'] == 50000.0
    assert out['side'] == ''  # signed zero → no side


def test_normalize_position_record_empty_input() -> None:
    """Non-dict / no-symbol / zero-size inputs all → empty dict."""
    from nexrade.utils.normalize import normalize_position_record

    assert normalize_position_record(None) == {}
    assert normalize_position_record([]) == {}
    assert normalize_position_record({}) == {}
    assert normalize_position_record({'price': 1}) == {}  # no symbol


def test_normalize_position_record_symbol_fn_runs_before_clean_symbol() -> None:
    """``symbol_fn`` sees the native spelling, so an inverse can strip a
    ``-SWAP-``/``_PERP`` infix that ``clean_symbol`` would already have
    flattened into an unusable run of characters."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {'symbol': 'BTC-SWAP-USDT', 'positionAmt': '0.5'}
    # Without the hook the separators are lost: BTCSWAPUSDT.
    assert normalize_position_record(raw)['symbol'] == 'BTCSWAPUSDT'
    assert normalize_position_record(
        raw, symbol_fn=lambda s: s.replace('-SWAP-', '-').replace('-', '')
    )['symbol'] == 'BTCUSDT'
    # The prefix strip happens before the hook, and clean_symbol after it.
    assert normalize_position_record(
        {'symbol': 'xyz:BTC_PERP', 'positionAmt': '0.5'},
        symbol_prefix='xyz:',
        symbol_fn=lambda s: s.replace('_PERP', ''),
    )['symbol'] == 'BTC'


def test_normalize_position_record_symbol_fn_failure_falls_back() -> None:
    """A throwing or empty-returning inverse must not drop the position."""
    from nexrade.utils.normalize import normalize_position_record

    raw = {'symbol': 'BTCUSDT', 'positionAmt': '1'}
    assert normalize_position_record(raw, symbol_fn=lambda s: 1 / 0)['symbol'] == 'BTCUSDT'
    assert normalize_position_record(raw, symbol_fn=lambda s: '')['symbol'] == 'BTCUSDT'
    assert normalize_position_record(raw, symbol_fn=None)['symbol'] == 'BTCUSDT'


def test_unwrap_positions_response_envelopes() -> None:
    """All the envelope shapes used by future exchanges are recognized."""
    from nexrade.utils.normalize import unwrap_positions_response

    # Direct list
    assert unwrap_positions_response([{'a': 1}]) == [{'a': 1}]
    # data envelope (most exchanges)
    assert unwrap_positions_response({'data': [{'a': 1}]}) == [{'a': 1}]
    # result.list (Bybit)
    assert unwrap_positions_response({'result': {'list': [{'a': 1}]}}) == [{'a': 1}]
    # result.data (Crypto.com)
    assert unwrap_positions_response({'result': {'data': [{'a': 1}]}}) == [{'a': 1}]
    # data.positions (Phemex)
    assert unwrap_positions_response({'data': {'positions': [{'a': 1}]}}) == [{'a': 1}]
    # assetPositions (Hyperliquid) — entries still carry nested 'position'
    assert unwrap_positions_response(
        {'assetPositions': [{'position': {'szi': 1}}]}
    ) == [{'position': {'szi': 1}}]
    # None / empty
    assert unwrap_positions_response(None) == []
    assert unwrap_positions_response({}) == []


def test_unwrap_positions_response_explicit_candidates() -> None:
    """Caller-supplied candidate paths override the defaults."""
    from nexrade.utils.normalize import unwrap_positions_response

    raw = {'foo': {'bar': [{'a': 1}]}}
    # Without custom paths: default candidates don't include ('foo','bar')
    assert unwrap_positions_response(raw) == []
    # With the right candidate, it works
    assert unwrap_positions_response(
        raw, candidate_paths=[('foo', 'bar'), ('data',)]
    ) == [{'a': 1}]


# ── End-to-end mock-based per-exchange tests ────────────────────────────────
#
# These run the real ``my_position_normalize`` against canned raw envelopes,
# catching any mismatch between the SDK's per-exchange overrides and the
# shared helper's behavior. Network-free.

def test_my_position_normalize_binance_e2e() -> None:
    """Binance: signed positionAmt + positionSide='BOTH' + marginType='crossed'."""
    from nexrade.sdk.future.binance import BinanceFutureSdk

    sdk = BinanceFutureSdk({})
    raw = [
        {
            'symbol': 'BTCUSDT', 'positionAmt': '0.5', 'positionSide': 'BOTH',
            'entryPrice': '50000', 'markPrice': '50100', 'leverage': '20',
            'unRealizedProfit': '50', 'liquidationPrice': '49000',
            'notional': '25050', 'marginType': 'crossed', 'updateTime': 1700000000000,
        },
    ]
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, list)
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'BinanceFutureSdk')
    _validate_position_invariants(out[0], 'BinanceFutureSdk')
    assert out[0]['symbol'] == 'BTCUSDT'
    # BOTH + signed positionAmt=0.5: sign-fallback yields side='long',
    # which is the correct unified representation for a one-way long.
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 0.5
    assert out[0]['marginMode'] == 'cross'


def test_my_position_normalize_bybit_e2e() -> None:
    """Bybit: result.list envelope, unsigned size, side='Buy', tradeMode=1."""
    from nexrade.sdk.future.bybit import BybitFutureSdk

    sdk = BybitFutureSdk({})
    raw = {
        'retCode': 0,
        'result': {
            'list': [{
                'symbol': 'BTCUSDT', 'size': '0.3', 'side': 'Buy',
                'avgPrice': '50000', 'markPrice': '50100', 'leverage': '10',
                'unrealisedPnl': '30', 'liqPrice': '49000',
                'positionValue': '15030', 'tradeMode': 1,
            }],
        },
    }
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, dict) and r.get('retCode') == 0
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'BybitFutureSdk')
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 0.3
    assert out[0]['marginMode'] == 'isolated'


def test_my_position_normalize_okx_e2e() -> None:
    """OKX: data envelope, pos signed, posSide='net'."""
    from nexrade.sdk.future.okx import OkxFutureSdk

    sdk = OkxFutureSdk({})
    raw = {
        'code': '0',
        'data': [{
            'instId': 'BTC-USDT-SWAP', 'pos': '-0.4', 'posSide': 'net',
            'avgPx': '50000', 'markPx': '50100', 'lever': '20',
            'upl': '-40', 'liqPx': '49000', 'notionalUsd': '20040',
            'mgnMode': 'cross', 'uTime': '1700000000000',
        }],
    }
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, dict) and r.get('code') == '0'
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'OkxFutureSdk')
    # The OKX SDK strips the '-SWAP' suffix BEFORE clean_symbol (v0.2.8 fix —
    # "BTCUSDTSWAP" was bogus), so the unified symbol is plain 'BTCUSDT'.
    assert out[0]['symbol'] == 'BTCUSDT'
    assert out[0]['side'] == 'short'  # negative pos → short via side_from_sign
    assert out[0]['contracts'] == 0.4
    assert out[0]['marginMode'] == 'cross'


def test_my_position_normalize_hyperliquid_e2e() -> None:
    """Hyperliquid: assetPositions[].position nested; SDK does the inline
    flatten, then calls the helper with custom field keys."""
    from nexrade.sdk.future.hyperliquid import HyperliquidFutureSdk

    sdk = HyperliquidFutureSdk({})
    raw = {
        'assetPositions': [
            {
                'type': 'oneWay',
                'position': {
                    'coin': 'BTC', 'szi': '0.5',
                    'entryPx': '50000', 'markPx': '50100',
                    'leverage': {'value': 10, 'type': 'cross'},
                    'unrealizedPnl': '50', 'liquidationPx': '49000',
                    'positionValue': '25050',
                },
            },
        ],
    }
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, dict) and r.get('assetPositions') is not None
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'HyperliquidFutureSdk')
    assert out[0]['symbol'] == 'BTC'
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 0.5
    assert out[0]['leverage'] == 10.0
    assert out[0]['marginMode'] == 'cross'


def test_my_position_normalize_mexc_e2e() -> None:
    """MEXC: data envelope, positionType numeric, openType numeric."""
    from nexrade.sdk.future.mexc import MexcFutureSdk

    sdk = MexcFutureSdk({})
    raw = {
        'code': 0,
        'data': [{
            'symbol': 'BTCUSDT', 'holdVol': '0.2', 'positionType': 1,
            'openAvgPrice': '50000', 'leverage': '20', 'openType': 2,
        }],
    }
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, dict) and r.get('code') == 0
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'MexcFutureSdk')
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 0.2
    assert out[0]['marginMode'] == 'cross'


def test_my_position_normalize_kraken_e2e() -> None:
    """Kraken: openPositions envelope with FLAT rows.

    The rows are flat - there is no nested ``position`` sub-dict, and the
    fields are ``price``/``size``/``fillTime`` (per Kraken's own docs sample
    and reference client), not ``entryPrice``/``markPrice``/``positionValue``.
    ``symbol`` also arrives lowercase on this endpoint, and ``fillTime`` is an
    ISO-8601 string rather than an epoch number.
    """
    from nexrade.sdk.future.kraken import KrakenFutureSdk

    sdk = KrakenFutureSdk({})
    raw = {
        'result': 'success',
        'openPositions': [{
            'side': 'long',
            'symbol': 'pf_xbtusd',
            'price': 50000,
            'size': 5000,
            'unrealizedPnl': 50,
            'unrealizedFunding': -0.0073,
            'maxFixedLeverage': 50,
            'fillTime': '2023-02-22T11:37:16.685Z',
        }],
    }
    sdk.my_position = MagicMock(return_value=raw)
    sdk.is_success = lambda r: isinstance(r, dict) and r.get('result') == 'success'
    out = sdk.my_position_normalize()
    assert len(out) == 1
    _validate_schema(out[0], 'KrakenFutureSdk')
    assert out[0]['symbol'] == 'BTCUSDT'   # lowercase pf_xbtusd -> canonical
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 5000.0
    assert out[0]['leverage'] == 50.0
    assert out[0]['entryPrice'] == 50000.0
    assert out[0]['unrealizedPnl'] == 50.0          # not the funding value
    assert out[0]['timestamp'] == 1677065836685     # ISO-8601 parsed
    assert out[0]['notional'] == 5000.0 * 50000.0   # derived: |size| * price


def test_my_position_normalize_xt_e2e() -> None:
    """XT: result envelope, unsigned size with the leg in positionSide.

    XT carries no mark price or notional on a position record, so those stay 0
    while the leg and margin mode come from the string enums.
    """
    from nexrade.sdk.future.xt import XtFutureSdk

    sdk = XtFutureSdk({'enable_cache': False})
    raw = {
        'returnCode': 0,
        'result': [{
            'symbol': 'btc_usdt', 'positionSide': 'LONG', 'positionSize': 120,
            'entryPrice': 60000, 'positionType': 'CROSSED', 'leverage': 20,
        }, {
            'symbol': 'eth_usdt', 'positionSide': 'SHORT', 'positionSize': 50,
            'entryPrice': 3000, 'positionType': 'ISOLATED', 'leverage': 10,
        }],
    }
    sdk.my_position = MagicMock(return_value=raw)
    out = sdk.my_position_normalize()
    assert len(out) == 2
    for record in out:
        _validate_schema(record, 'XtFutureSdk')
    assert out[0]['symbol'] == 'BTCUSDT'  # clean_symbol strips the _
    assert out[0]['side'] == 'long'
    assert out[0]['contracts'] == 120.0
    assert out[0]['entryPrice'] == 60000.0
    assert out[0]['marginMode'] == 'cross'
    assert out[1]['side'] == 'short'
    assert out[1]['marginMode'] == 'isolated'


def test_my_position_normalize_whitebit_e2e() -> None:
    """WhiteBit: native ``BTC_PERP`` must land on the canonical ``BTCUSDT``.

    WhiteBit publishes no inverse of ``reformat_symbol`` publicly, and the
    shared helper's ``clean_symbol`` would only yield ``BTCPERP`` — a symbol
    no caller (or precision lookup) uses.
    """
    from nexrade.sdk.future.whitebit import WhiteBitFutureSdk

    sdk = WhiteBitFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value=[{
        'market': 'BTC_PERP', 'amount': '0.5', 'basePrice': '50000',
        'openDate': 1741941025.0,
    }, {
        'market': 'ETH_PERP', 'amount': '-1.0', 'basePrice': '3000',
        'openDate': 1741941025.0,
    }])
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT', 'ETHUSDT']
    for record in out:
        _validate_schema(record, 'WhiteBitFutureSdk')


def test_my_position_normalize_kucoin_e2e() -> None:
    """KuCoin: native ``XBTUSDTM`` -> ``BTCUSDT`` (the lot ``M`` and the
    ``XBT`` alias are both inverted)."""
    from nexrade.sdk.future.kucoin import KuCoinFutureSdk

    sdk = KuCoinFutureSdk({'enable_cache': False})
    sdk.my_position = MagicMock(return_value={
        'code': '200000',
        'data': [{'symbol': 'XBTUSDTM', 'currentQty': '0.5',
                  'avgEntryPrice': '50000'}],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    _validate_schema(out[0], 'KuCoinFutureSdk')


def test_my_position_normalize_cryptocom_e2e() -> None:
    """Crypto.com: ``BTCUSD-PERP`` -> ``BTCUSDT`` (unified quote is USDT,
    matching the SDK's own precision keys)."""
    from nexrade.sdk.future.cryptocom import CryptocomFutureSdk

    sdk = CryptocomFutureSdk({'enable_cache': False})
    sdk.my_position = MagicMock(return_value={
        'code': 0,
        'result': {'data': [{'instrument_name': 'BTCUSD-PERP',
                             'quantity': '0.5', 'open_price': '50000'}]},
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    _validate_schema(out[0], 'CryptocomFutureSdk')


def test_my_position_normalize_grvt_e2e() -> None:
    """GRVT: ``BTC_USDT_Perp`` -> ``BTCUSDT`` through the shared helper's
    ``clean_symbol`` after ``unformat_symbol`` strips the ``_Perp`` tail."""
    from nexrade.sdk.future.grvt import GrvtFutureSdk

    sdk = GrvtFutureSdk({'enable_cache': False})
    sdk.my_position = MagicMock(return_value={
        'result': [{'instrument': 'BTC_USDT_Perp', 'size': '0.5',
                    'entry_price': '50000'}],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    _validate_schema(out[0], 'GrvtFutureSdk')


def test_my_position_normalize_toobit_e2e() -> None:
    """Toobit: ``BTC-SWAP-USDT`` -> ``BTCUSDT`` (drops the ``-SWAP-`` infix)."""
    from nexrade.sdk.future.toobit import ToobitFutureSdk

    sdk = ToobitFutureSdk({'enable_cache': False})
    sdk.my_position = MagicMock(return_value={
        'code': 0,
        'data': [{'symbol': 'BTC-SWAP-USDT', 'position': '0.5',
                  'avgPrice': '50000'}],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    _validate_schema(out[0], 'ToobitFutureSdk')


def test_my_position_normalize_poloniex_e2e() -> None:
    """Poloniex: native ``BTC_USDT_PERP`` -> canonical ``BTCUSDT``.

    Uses a sample row in the venue's response shape. ``posSide`` supplies the side
    (LONG, not the order side BUY), and notional is ``lever * im`` because the
    venue publishes initial margin rather than position value.
    """
    from nexrade.sdk.future.poloniex import PoloniexFutureSdk

    sdk = PoloniexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={
        'code': '200', 'data': [{
            'symbol': 'BTC_USDT_PERP', 'posSide': 'LONG', 'side': 'BUY',
            'mgnMode': 'CROSS', 'openAvgPx': '94193.42', 'qty': '1',
            'lever': '20', 'liqPx': '84918.201844064386317906',
            'im': '4.7047795', 'upl': '-0.09783', 'markPx': '94095.59',
            'cTime': '1740950344401', 'uTime': '1740950344401',
        }],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    rec = out[0]
    _validate_schema(rec, 'PoloniexFutureSdk')
    _validate_position_invariants(rec, 'PoloniexFutureSdk')
    assert rec['side'] == 'long'
    assert rec['marginMode'] == 'cross'
    assert rec['contracts'] == 1.0
    assert rec['leverage'] == 20.0
    assert rec['notional'] == 94.09559
    assert rec['timestamp'] == 1740950344401


def test_my_position_normalize_poloniex_error_returns_empty() -> None:
    """A non-200 Poloniex envelope must degrade to ``[]``, not raise."""
    from nexrade.sdk.future.poloniex import PoloniexFutureSdk

    sdk = PoloniexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={'code': 400, 'msg': 'bad key'})
    assert sdk.my_position_normalize() == []


def test_my_position_normalize_deepcoin_e2e() -> None:
    """Deepcoin: native ``DOGE-USDT-SWAP`` -> canonical ``DOGEUSDT``.

    Uses a sample row in the venue's response shape. ``useMargin`` is posted
    collateral, not notional, so notional stays 0 rather than reporting
    collateral as position value.
    """
    from nexrade.sdk.future.deepcoin import DeepcoinFutureSdk

    sdk = DeepcoinFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={
        'code': '0', 'msg': '', 'data': [{
            'instType': 'SWAP', 'mgnMode': 'cross',
            'instId': 'DOGE-USDT-SWAP', 'posId': '1001110099878275',
            'posSide': 'long', 'pos': '20', 'avgPx': '0.18408',
            'lever': '75', 'liqPx': '0.00001', 'useMargin': '0.049088',
            'mrgPosition': 'merge', 'ccy': 'USDT',
            'uTime': '1760709419000', 'cTime': '1760709419000',
        }],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['DOGEUSDT']
    rec = out[0]
    _validate_schema(rec, 'DeepcoinFutureSdk')
    _validate_position_invariants(rec, 'DeepcoinFutureSdk')
    assert rec['side'] == 'long'
    assert rec['marginMode'] == 'cross'
    assert rec['contracts'] == 20.0
    assert rec['leverage'] == 75.0
    assert rec['notional'] == 0.0  # useMargin is collateral, not notional
    assert rec['timestamp'] == 1760709419000


def test_my_position_normalize_deepcoin_error_returns_empty() -> None:
    from nexrade.sdk.future.deepcoin import DeepcoinFutureSdk

    sdk = DeepcoinFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={'code': '-1', 'msg': 'bad key'})
    assert sdk.my_position_normalize() == []


def test_my_position_normalize_orangex_e2e() -> None:
    """OrangeX: Deribit-lineage JSON-RPC — ``result`` envelope,
    ``instrument_name`` native id, ``direction`` for the order side.

    ``positionSide`` must stay the canonical leg name, so Deribit's
    ``direction: buy`` cannot leak into it.
    """
    from nexrade.sdk.future.orangex import OrangexFutureSdk

    sdk = OrangexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={
        'jsonrpc': '2.0', 'result': [{
            'instrument_name': 'BTC-USDT-PERPETUAL', 'direction': 'buy',
            'size': '0.5', 'average_price': '50000', 'mark_price': '50100',
            'leverage': '10', 'floating_profit_loss': '50',
            'estimated_liquidation_price': '45000',
            'margin_model': 'cross_pm', 'timestamp': '1760709419000',
        }],
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    rec = out[0]
    _validate_schema(rec, 'OrangexFutureSdk')
    _validate_position_invariants(rec, 'OrangexFutureSdk')
    assert rec['side'] == 'long'
    assert rec['positionSide'] == 'long'
    assert rec['marginMode'] == 'cross'
    assert rec['contracts'] == 0.5
    assert rec['leverage'] == 10.0
    assert rec['timestamp'] == 1760709419000


def test_my_position_normalize_orangex_nested_result() -> None:
    """OrangeX may nest the list under ``result.positions``; ``position_qty``
    is the position-size spelling on that variant."""
    from nexrade.sdk.future.orangex import OrangexFutureSdk

    sdk = OrangexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={
        'jsonrpc': '2.0', 'result': {'positions': [{
            'instrument_name': 'ETH-USDT-PERPETUAL', 'position_side': 'SHORT',
            'position_qty': '2', 'avg_price': '3000',
            'margin_mode': 'isolated_pm',
        }]},
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['ETHUSDT']
    assert out[0]['side'] == 'short'
    assert out[0]['marginMode'] == 'isolated'
    _validate_schema(out[0], 'OrangexFutureSdk')


def test_my_position_normalize_orangex_none_returns_empty() -> None:
    """OrangeX's ``my_position`` returns ``None`` (not a raise) on failure."""
    from nexrade.sdk.future.orangex import OrangexFutureSdk

    sdk = OrangexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value=None)
    assert sdk.my_position_normalize() == []
    sdk.my_position = MagicMock(return_value={'error': {'code': 1}})
    assert sdk.my_position_normalize() == []


def test_my_position_normalize_phemex_canonical_symbol() -> None:
    """Phemex needs no inverse: native USDT-perp ids are already ``BTCUSDT``
    and ``my_position`` filters ``currency: USDT``. Pin it so a future
    refactor cannot start emitting a native id that breaks the join."""
    from nexrade.sdk.future.phemex import PhemexFutureSdk

    sdk = PhemexFutureSdk({'enable_cache': False, 'is_show_error': False})
    sdk.my_position = MagicMock(return_value={
        'code': 0, 'data': {'positions': [{
            'symbol': 'BTCUSDT', 'side': 'Buy', 'size': '0.5',
            'avgEntryPrice': '50000', 'markPrice': '50100', 'leverage': '10',
            'unRealisedPnlRv': '50', 'value': '25050',
            'marginMode': 'Cross',
        }]},
    })
    out = sdk.my_position_normalize()
    assert [r['symbol'] for r in out] == ['BTCUSDT']
    rec = out[0]
    _validate_schema(rec, 'PhemexFutureSdk')
    assert rec['side'] == 'long'
    assert rec['marginMode'] == 'cross'
    assert rec['notional'] == 25050.0


def test_my_position_normalize_empty_raw_returns_empty_list() -> None:
    """A 0-position response (e.g. {} or {'data': []}) → []."""
    from nexrade.sdk.future.binance import BinanceFutureSdk

    sdk = BinanceFutureSdk({})
    sdk.my_position = MagicMock(return_value=[])
    sdk.is_success = lambda r: isinstance(r, list)
    assert sdk.my_position_normalize() == []


def test_my_position_normalize_failure_returns_empty_list() -> None:
    """When ``my_position`` returns a non-success (e.g. an error envelope),
    ``my_position_normalize`` must still return ``[]`` and not raise."""
    from nexrade.sdk.future.binance import BinanceFutureSdk

    sdk = BinanceFutureSdk({})
    sdk.my_position = MagicMock(return_value={'error': 'unauthed'})
    sdk.is_success = lambda r: False  # always fail
    out = sdk.my_position_normalize()
    assert out == []


# ── Cross-exchange aggregator ─────────────────────────────────────────────────

def test_all_positions_normalize_aggregator() -> None:
    """``Futures.all_positions_normalize`` returns a dict mapping exchange name
    to a list of unified positions. Exchanges without credentials or method
    are silently omitted."""
    from nexrade.sdk.future.nexrade import Futures

    futures = Futures({
        'exchanges': ['binance', 'okx', 'kraken', 'gate'],
        'is_show_error': False,
        'max_workers': 4,
        'timeout': 15,
    })
    try:
        results = futures.all_positions_normalize()
    finally:
        futures.close()
    assert isinstance(results, dict)
    # Each value is a list (possibly empty when unauthed).
    for name, positions in results.items():
        assert isinstance(positions, list), (
            f"{name}: returned {type(positions).__name__}, expected list"
        )
        for record in positions:
            _validate_schema(record, name)
            _validate_position_invariants(record, name)


# ── Direct-run entry point ────────────────────────────────────────────────────
#
# Run without pytest: python tests/test_position_normalize_future.py
# Run with pytest: pytest tests/test_position_normalize_future.py -v

UNIFIED_KEYS_DIRECT: Dict[str, type] = UNIFIED_KEYS


def _direct_validate(record: Dict[str, Any], exchange: str) -> List[str]:
    """Return a list of error messages (empty if record is valid)."""
    prefix = f"[{exchange}] "
    errors: List[str] = []
    if not isinstance(record, dict):
        errors.append(f"{prefix}record is {type(record).__name__}, expected dict")
        return errors
    if set(record.keys()) != set(UNIFIED_KEYS_DIRECT.keys()):
        extra = set(record.keys()) - set(UNIFIED_KEYS_DIRECT.keys())
        missing = set(UNIFIED_KEYS_DIRECT.keys()) - set(record.keys())
        if extra:
            errors.append(f"{prefix}extra keys: {sorted(extra)}")
        if missing:
            errors.append(f"{prefix}missing keys: {sorted(missing)}")
    for key, expected_type in UNIFIED_KEYS_DIRECT.items():
        if key not in record:
            continue
        value = record[key]
        if expected_type is float:
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                errors.append(f"{prefix}{key}={value!r} ({type(value).__name__})")
        elif not isinstance(value, expected_type):
            errors.append(f"{prefix}{key}={value!r} ({type(value).__name__})")
    sym = record.get('symbol', '')
    if isinstance(sym, str):
        if sym != sym.upper():
            errors.append(f"{prefix}lowercase symbol {sym!r}")
        for ch in '-_/ ':
            if ch in sym:
                errors.append(f"{prefix}separator {ch!r} in symbol {sym!r}")
    return errors


def main() -> int:
    """Smoke-test: hit every future SDK, call my_position_normalize, and
    print a pass/fail line per exchange."""
    import argparse
    import time

    parser = argparse.ArgumentParser(
        description="Run my_position_normalize smoke tests for every future SDK.",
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
        help="Suppress per-record error dumps; only show pass/fail lines.",
    )
    args = parser.parse_args()

    print(f"== my_position_normalize smoke test (future) ==")
    print(f"   {len(_SDKS)} SDKs to test\n")

    overall_pass = True
    started = time.time()

    for module_path, class_name in _SDKS:
        if args.include and not any(inc.lower() in class_name.lower() for inc in args.include):
            continue
        if args.exclude and any(exc.lower() in class_name.lower() for exc in args.exclude):
            continue

        try:
            mod = importlib.import_module(module_path)
            cls = getattr(mod, class_name)
            sdk = cls({"is_show_error": False, "timeout": 15})
            positions = sdk.my_position_normalize()
        except Exception as e:
            print(f"  FAIL  {class_name:25s} exception: {type(e).__name__}: {str(e)[:80]}")
            overall_pass = False
            continue

        if not isinstance(positions, list):
            print(f"  FAIL  {class_name:25s} not a list, got {type(positions).__name__}")
            overall_pass = False
            continue

        if not positions:
            print(f"  SKIP  {class_name:25s} (no live positions — network / unauthed / offline)")
            continue

        all_errors = [(idx, _direct_validate(rec, class_name)) for idx, rec in enumerate(positions) if _direct_validate(rec, class_name)]
        if all_errors:
            overall_pass = False
            print(f"  FAIL  {class_name:25s} {len(positions):4d} positions, {len(all_errors)} bad records")
            if not args.quiet:
                for idx, errs in all_errors[:3]:
                    print(f"        record[{idx}]: {'; '.join(errs)}")
        else:
            sample = next(
                (r for r in positions if isinstance(r, dict) and r.get('contracts', 0) > 0),
                positions[0] if positions else None,
            )
            if args.quiet or not isinstance(sample, dict):
                print(f"  OK    {class_name:25s} {len(positions):4d} positions")
            else:
                print(
                    f"  OK    {class_name:25s} {len(positions):4d} positions | "
                    f"{sample['symbol']:14s} side={sample['side']:6s} contracts={sample['contracts']}"
                )

    elapsed = time.time() - started
    print(f"\n== finished in {elapsed:.1f}s ==")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
