"""
Pytest version of the live ticker normalize test for every spot exchange.

Hits each exchange's public ``get_tickers_normalize`` once and asserts the
unified schema: same 13 keys on every record, the correct Python types,
the unified symbol format (no ``-`` / ``_`` / lowercase), and sensible
ordering rules.

These tests hit live exchange APIs and run by default. Run them with:

    pytest tests/test_ticker_normalize_spot.py -v
    # Offline opt-out:
    pytest --skip-integration tests/test_ticker_normalize_spot.py -v

The method-existence test and helper unit tests are network-free and
run alongside the live tests.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

# Make sure the repo root is importable when pytest is invoked from any cwd.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# Unified ticker schema — must stay in lock-step with
# ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
UNIFIED_KEYS: Dict[str, type] = {
    'symbol':             str,
    'lastPrice':          float,
    'bidPrice':           float,
    'askPrice':           float,
    'openPrice':          float,
    'highPrice':          float,
    'lowPrice':           float,
    'volume':             float,
    'quoteVolume':        float,
    'priceChange':        float,
    'priceChangePercent': float,
    'timestamp':          int,
    'count':              int,
}


# (module, class) pairs — one per exchange.
_SDKS: List[Tuple[str, str]] = [
    ("nexrade.sdk.spot.ascendex",  "AscendexSpotSdk"),
    ("nexrade.sdk.spot.backpack",  "BackpackSpotSdk"),
    ("nexrade.sdk.spot.binance",   "BinanceSpotSdk"),
    ("nexrade.sdk.spot.bingx",     "BingXSpotSdk"),
    ("nexrade.sdk.spot.bitfinex",  "BitfinexSpotSdk"),
    ("nexrade.sdk.spot.bitget",    "BitgetSpotSdk"),
    ("nexrade.sdk.spot.bithumb",   "BithumbSpotSdk"),
    ("nexrade.sdk.spot.bitmart",   "BitmartSpotSdk"),
    ("nexrade.sdk.spot.bitrue",    "BitrueSpotSdk"),
    ("nexrade.sdk.spot.bitunix",   "BitunixSpotSdk"),
    ("nexrade.sdk.spot.bybit",     "BybitSpotSdk"),
    ("nexrade.sdk.spot.coinbase",  "CoinbaseSpotSdk"),
    ("nexrade.sdk.spot.coinex",    "CoinexSpotSdk"),
    ("nexrade.sdk.spot.cryptocom", "CryptocomSpotSdk"),
    ("nexrade.sdk.spot.gate",      "GateSpotSdk"),
    ("nexrade.sdk.spot.htx",       "HTXSpotSdk"),
    ("nexrade.sdk.spot.kraken",    "KrakenSpotSdk"),
    ("nexrade.sdk.spot.kucoin",    "KuCoinSpotSdk"),
    ("nexrade.sdk.spot.lbank",     "LBankSpotSdk"),
    ("nexrade.sdk.spot.mexc",      "MexcSpotSdk"),
    ("nexrade.sdk.spot.okx",       "OkxSpotSdk"),
    ("nexrade.sdk.spot.phemex",    "PhemexSpotSdk"),
    ("nexrade.sdk.spot.pionex",    "PionexSpotSdk"),
    ("nexrade.sdk.spot.poloniex",  "PoloniexSpotSdk"),
    ("nexrade.sdk.spot.toobit",    "ToobitSpotSdk"),
    ("nexrade.sdk.spot.upbit",     "UpbitSpotSdk"),
    ("nexrade.sdk.spot.whitebit",  "WhiteBitSpotSdk"),
    ("nexrade.sdk.spot.btse",      "BtseSpotSdk"),
    ("nexrade.sdk.spot.xt",        "XtSpotSdk"),
    ("nexrade.sdk.spot.weex",      "WeexSpotSdk"),
    ("nexrade.sdk.spot.coinw",    "CoinwSpotSdk"),
]


def _ids_for_parametrize() -> List[str]:
    return [cls for _, cls in _SDKS]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _find_record_with_price(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pick the first record whose ``lastPrice`` is non-zero.

    Several exchanges include a handful of synthetic / inactive tickers in
    their public ticker list (lastPrice == 0). We want a real one for the
    numeric invariant checks below.
    """
    for r in records:
        if isinstance(r, dict) and r.get('lastPrice', 0):
            return r
    return records[0]


def _validate_schema(record: Dict[str, Any], exchange: str) -> None:
    """Schema invariant: every record has exactly the 13 unified keys, with
    the documented Python types. Empty / wrong-type values fail."""
    assert isinstance(record, dict), f"{exchange}: record is not a dict"
    assert set(record.keys()) == set(UNIFIED_KEYS.keys()), (
        f"{exchange}: keys mismatch\n"
        f"  got     : {sorted(record.keys())}\n"
        f"  expected: {sorted(UNIFIED_KEYS.keys())}"
    )
    for key, expected_type in UNIFIED_KEYS.items():
        value = record[key]
        if expected_type is float:
            # bools are ints in Python; reject them so we don't smuggle
            # True/False into price fields.
            assert isinstance(value, (int, float)) and not isinstance(value, bool), (
                f"{exchange}: {key}={value!r} ({type(value).__name__})"
            )
        else:
            assert isinstance(value, expected_type), (
                f"{exchange}: {key}={value!r} ({type(value).__name__})"
            )


def _validate_symbol(record: Dict[str, Any], exchange: str) -> None:
    """Symbol invariant: unified format — uppercase, no separator chars."""
    sym = record['symbol']
    assert isinstance(sym, str), f"{exchange}: symbol not str"
    assert sym, f"{exchange}: empty symbol"
    assert sym == sym.upper(), f"{exchange}: lowercase symbol {sym!r}"
    for ch in '-_/ ':
        assert ch not in sym, f"{exchange}: separator in symbol {sym!r}"


# ── Smoke: every SDK exposes the method ───────────────────────────────────────

@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
def test_get_tickers_normalize_method_exists(module_path: str, class_name: str) -> None:
    """The method must exist on the class — no AttributeError at call time."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    assert hasattr(cls, 'get_tickers_normalize'), (
        f"{class_name} is missing get_tickers_normalize"
    )
    assert callable(getattr(cls, 'get_tickers_normalize'))


# ── Live: every SDK produces the unified schema ──────────────────────────────

@pytest.mark.parametrize("module_path,class_name", _SDKS, ids=_ids_for_parametrize())
def test_get_tickers_normalize(module_path: str, class_name: str) -> None:
    """One exchange, one ``get_tickers_normalize()`` call, all invariants."""
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    sdk = cls({"is_show_error": False, "timeout": 15})
    tickers = sdk.get_tickers_normalize()

    # Shape — must always be a list (possibly empty when offline / rate-limited).
    assert isinstance(tickers, list), (
        f"{class_name}: not a list, got {type(tickers).__name__}"
    )

    if not tickers:
        pytest.skip(f"{class_name}: no live tickers (network / offline)")
        return

    # Schema — every record has the unified keys with correct types.
    for record in tickers:
        _validate_schema(record, class_name)
        _validate_symbol(record, class_name)

    # Numeric invariants — pick one real record (non-zero lastPrice) to
    # verify that price / volume are sane numbers.
    sample = _find_record_with_price(tickers)
    if sample.get('lastPrice', 0) > 0:
        # If highPrice / lowPrice / openPrice are populated, low <= last <= high
        high = sample['highPrice']
        low = sample['lowPrice']
        last = sample['lastPrice']
        if high and low:
            assert low <= last <= high, (
                f"{class_name}: lastPrice {last} outside [{low}, {high}] "
                f"for {sample['symbol']}"
            )
        # Volume and quoteVolume must be non-negative.
        assert sample['volume'] >= 0, (
            f"{class_name}: negative volume for {sample['symbol']}"
        )
        assert sample['quoteVolume'] >= 0, (
            f"{class_name}: negative quoteVolume for {sample['symbol']}"
        )
        # count must be non-negative
        assert sample['count'] >= 0, (
            f"{class_name}: negative count for {sample['symbol']}"
        )


# ── Cross-exchange aggregator ─────────────────────────────────────────────────

def test_all_tickers_normalize_aggregator() -> None:
    """``Spot.all_tickers_normalize`` runs in parallel across exchanges and
    returns the same per-exchange schema."""
    from nexrade.sdk.spot.nexrade import Spot

    # Use a small fixed set so the test stays fast and deterministic.
    spot = Spot({
        'exchanges': ['binance', 'okx', 'mexc', 'kraken', 'gate'],
        'is_show_error': False,
        'max_workers': 5,
        'timeout': 15,
    })
    try:
        results = spot.all_tickers_normalize()
        assert isinstance(results, dict)
        # Each value is a list (possibly empty when that exchange fails).
        for name, tickers in results.items():
            assert isinstance(tickers, list), (
                f"{name}: returned {type(tickers).__name__}, expected list"
            )
            for record in tickers:
                _validate_schema(record, name)
                _validate_symbol(record, name)
    finally:
        spot.close()


# ── Helper unit tests (no network) ───────────────────────────────────────────

def test_normalize_ticker_record_binance_style() -> None:
    """Direct Binance-style dict → unified schema."""
    from nexrade.utils.normalize import normalize_ticker_record

    raw = {
        'symbol':             'BTCUSDT',
        'lastPrice':          '50000.5',
        'bidPrice':           '50000',
        'askPrice':           '50001',
        'openPrice':          '49500',
        'highPrice':          '51000',
        'lowPrice':           '49000',
        'volume':             '1000',
        'quoteVolume':        '50000000',
        'priceChangePercent': '1.25',
        'count':              12345,
    }
    out = normalize_ticker_record(raw)
    assert out['symbol'] == 'BTCUSDT'
    assert out['lastPrice'] == 50000.5
    assert out['volume'] == 1000.0
    # priceChange derived from priceChangePercent + openPrice
    assert out['priceChange'] == pytest.approx(49500 * 1.25 / 100.0)
    assert out['count'] == 12345
    assert set(out.keys()) == set(UNIFIED_KEYS.keys())


def test_normalize_ticker_record_short_keys() -> None:
    """OKX / Binance-fork short field names (s, c, b, a, v, h, l, o)."""
    from nexrade.utils.normalize import normalize_ticker_record

    raw = {'s': 'ETHUSDT', 'c': '3000', 'b': '2999', 'a': '3001',
           'o': '2900', 'h': '3100', 'l': '2800', 'v': '5000'}
    out = normalize_ticker_record(raw)
    assert out['symbol'] == 'ETHUSDT'
    assert out['lastPrice'] == 3000.0
    assert out['bidPrice'] == 2999.0
    assert out['askPrice'] == 3001.0


def test_normalize_ticker_record_cryptocom_short_keys() -> None:
    """Crypto.com uses 'i' for instrument, 'vv' for quote volume, 'k' for last
    trade price, and 'c' for change percent. Without an explicit ``last_keys``
    override, the helper's default tries ``c`` last (Binance-fork convention),
    so it falls through to 0 for ``lastPrice`` only when ``k`` is present.

    The SDK's ``get_tickers_normalize`` passes custom ``last_keys`` so ``k``
    is preferred over ``c``; that override is covered by the live
    integration test. Here we only validate the symbol + volume mapping
    works with default keys."""
    from nexrade.utils.normalize import normalize_ticker_record

    raw = {'i': 'BTC_USD', 'h': '50000', 'l': '49000', 'a': '50001',
           'v': '1000', 'vv': '50000000', 'c': '1.5', 'b': '49999', 'k': '50001'}
    out = normalize_ticker_record(raw)
    assert out['symbol'] == 'BTCUSD'
    assert out['lastPrice'] == 50001.0          # 'k' wins because it precedes 'c'
    assert out['highPrice'] == 50000.0
    assert out['volume'] == 1000.0
    assert out['quoteVolume'] == 50000000.0
    assert out['priceChangePercent'] == 0.0     # 'c' was not consumed by lastPrice


def test_normalize_ticker_record_symbol_prefix_strip() -> None:
    """Phemex / Bitfinex prefixes ('s', 't') are stripped before upper-casing,
    and Bitfinex's `UST` quote currency is rewritten to the canonical `USDT`
    by ``apply_quote_aliases`` after the strip."""
    from nexrade.utils.normalize import normalize_ticker_record

    assert normalize_ticker_record(
        {'symbol': 'sBTCUSDT', 'lastPrice': 1}, symbol_prefix='s'
    )['symbol'] == 'BTCUSDT'

    assert normalize_ticker_record(
        {'symbol': 'tBTCUST', 'lastPrice': 1}, symbol_prefix='t'
    )['symbol'] == 'BTCUSDT'


def test_normalize_ticker_record_empty_input() -> None:
    """Non-dict / no-symbol input → empty dict (filtered out upstream)."""
    from nexrade.utils.normalize import normalize_ticker_record

    assert normalize_ticker_record(None) == {}
    assert normalize_ticker_record([]) == {}
    assert normalize_ticker_record({}) == {}        # no symbol key
    assert normalize_ticker_record({'price': 1}) == {}  # no symbol key


def test_unwrap_tickers_response_envelopes() -> None:
    """All the envelope shapes used by spot exchanges are recognized."""
    from nexrade.utils.normalize import unwrap_tickers_response

    # Direct list
    assert unwrap_tickers_response([{'a': 1}]) == [{'a': 1}]
    # data envelope (OKX, Pionex, KuCoin)
    assert unwrap_tickers_response({'data': [{'a': 1}]}) == [{'a': 1}]
    # result.list (Bybit)
    assert unwrap_tickers_response({'result': {'list': [{'a': 1}]}}) == [{'a': 1}]
    # result.data (Coinex, Crypto.com)
    assert unwrap_tickers_response({'result': {'data': [{'a': 1}]}}) == [{'a': 1}]
    # data.ticker (KuCoin alt)
    assert unwrap_tickers_response({'data': {'ticker': [{'a': 1}]}}) == [{'a': 1}]
    # dict-of-symbols (Whitebit) — auto-flattened
    assert unwrap_tickers_response({'BTCUSDT': {'last_price': 1}}) == [
        {'symbol': 'BTCUSDT', 'last_price': 1}
    ]
    # None / empty
    assert unwrap_tickers_response(None) == []
    assert unwrap_tickers_response({}) == []


def test_normalize_bitmart_array() -> None:
    """Bitmart positional arrays are mapped to the unified schema."""
    from nexrade.sdk.spot.bitmart import normalize_bitmart_array
    from nexrade.utils.normalize import normalize_ticker_record

    # Layout: [SYMBOL, LAST, BEST_BID, BEST_ASK, OPEN_24H, HIGH_24H, LOW_24H,
    #          24H_CHANGE, BASE_VOL, QUOTE_VOL, BID, ASK, TIMESTAMP]
    arr = ['AFIN_USDT', '0.000755', '0.000721', '0.000755', '0.000723',
           '0.000755', '0.000721', '0.04716', '13831', '7562',
           '0.000755', '0.000721', 1782473833775]
    payload = normalize_bitmart_array(arr)
    out = normalize_ticker_record(payload)
    assert out['symbol'] == 'AFINUSDT'
    assert out['lastPrice'] == 0.000755
    assert out['timestamp'] == 1782473833775

    # Bad input → empty dict
    assert normalize_bitmart_array([]) == {}
    assert normalize_bitmart_array('not a list') == {}


def test_clean_symbol() -> None:
    """Symbol helper strips separators and upper-cases."""
    from nexrade.utils.normalize import clean_symbol

    assert clean_symbol('BTC-USDT') == 'BTCUSDT'
    assert clean_symbol('btc_usdt') == 'BTCUSDT'
    assert clean_symbol('KRW-BTC') == 'KRWBTC'
    assert clean_symbol('  btc usdt ') == 'BTCUSDT'
    assert clean_symbol('') == ''
    assert clean_symbol(None) == ''


def test_base_spot_requires_get_tickers_normalize() -> None:
    """``get_tickers_normalize`` is in the BaseSpot interface contract."""
    from nexrade.sdk.base_spot import BaseSpot

    assert 'get_tickers_normalize' in BaseSpot.REQUIRED_METHODS


# ── Direct-run entry point ────────────────────────────────────────────────────
#
# Run without pytest:
#   python tests/test_ticker_normalize_spot.py
#
# Run with pytest (still works — pytest discovers the ``test_*`` functions above):
#   pytest tests/test_ticker_normalize_spot.py -v

UNIFIED_KEYS_DIRECT: Dict[str, type] = UNIFIED_KEYS


def _direct_validate(record: Dict[str, Any], exchange: str) -> List[str]:
    """Return a list of error messages (empty if record is valid).

    ``exchange`` is included in the returned message so callers can identify
    which SDK produced the bad record without re-attaching context.
    """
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
    """Hit every spot SDK and print a pass/fail line per exchange.

    Returns 0 on success, 1 on any failure.
    """
    import argparse
    import importlib
    import time

    parser = argparse.ArgumentParser(
        description="Run live get_tickers_normalize smoke tests for every spot SDK.",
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
        "--max-records", type=int, default=0,
        help="Validate only the first N records per exchange (0 = all).",
    )
    parser.add_argument(
        "--quiet", action="store_true",
        help="Suppress sample-record output; only show pass/fail lines.",
    )
    args = parser.parse_args()

    print(f"== get_tickers_normalize live smoke test ==")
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
            tickers = sdk.get_tickers_normalize()
        except Exception as e:
            print(f"  FAIL  {class_name:25s} exception during init/call: {type(e).__name__}: {str(e)[:80]}")
            overall_pass = False
            continue

        if not isinstance(tickers, list):
            print(f"  FAIL  {class_name:25s} not a list, got {type(tickers).__name__}")
            overall_pass = False
            continue

        if not tickers:
            print(f"  SKIP  {class_name:25s} (no live tickers — network / offline)")
            continue

        records_to_check = tickers if args.max_records == 0 else tickers[:args.max_records]
        all_errors: List[Tuple[int, List[str]]] = []
        for idx, record in enumerate(records_to_check):
            errs = _direct_validate(record, class_name)
            if errs:
                all_errors.append((idx, errs))

        if all_errors:
            overall_pass = False
            print(f"  FAIL  {class_name:25s} {len(tickers):4d} tickers, {len(all_errors)} bad records")
            for idx, errs in all_errors[:3]:
                print(f"        record[{idx}]: {'; '.join(errs)}")
        else:
            sample = next(
                (r for r in tickers if isinstance(r, dict) and r.get('lastPrice', 0) > 0),
                tickers[0] if tickers else None,
            )
            if args.quiet:
                print(f"  OK    {class_name:25s} {len(tickers):4d} tickers")
            elif isinstance(sample, dict):
                print(
                    f"  OK    {class_name:25s} {len(tickers):4d} tickers | "
                    f"{sample['symbol']:14s} last={sample['lastPrice']:>12} "
                    f"vol={sample['volume']:>14}"
                )
            else:
                print(f"  OK    {class_name:25s} {len(tickers):4d} tickers")

    elapsed = time.time() - started
    print(f"\n== finished in {elapsed:.1f}s ==")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
