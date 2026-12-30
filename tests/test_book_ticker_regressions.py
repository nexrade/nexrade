"""
Bulk-ticker bid/ask regressions — five venues whose boards came back with
``bidPrice``/``askPrice`` pinned to 0, silent-killing any cross-venue
top-of-book consumer (anything that groups venues per symbol and needs a
real book).

Per venue the root cause differed:

* **gate**      — the feed DOES carry a book under gate's own names
                  (``highest_bid`` / ``lowest_ask``; also ``high_24h`` /
                  ``low_24h`` for the ranges) and the normalize call never
                  overrode the key candidates, so every field defaulted to 0.
* **htx**       — the feed carries the top of book as [price, size] LISTS
                  (``bid: [38.03, 2]``); the normalizer coerced the list to 0.
* **binance / toobit / weex** — the 24hr feed carries NO book at all; the
                  only source is the venue's separate bulk bookTicker
                  endpoint, which the SDK now merges (one extra symbol-less
                  request, failure-tolerant).

These are offline unit tests: the network layer is stubbed, nothing is hit.

Run with:
    pytest --ignore=tests/termplot tests/test_book_ticker_regressions.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.aster import AsterFutureSdk
from nexrade.sdk.future.binance import BinanceFutureSdk
from nexrade.sdk.future.cryptocom import CryptocomFutureSdk
from nexrade.sdk.future.bingx import BingXFutureSdk
from nexrade.sdk.future.bitget import BitgetFutureSdk
from nexrade.sdk.future.blofin import BlofinFutureSdk
from nexrade.sdk.future.bybit import BybitFutureSdk
from nexrade.sdk.future.hotcoin import HotcoinFutureSdk
from nexrade.sdk.future.whitebit import WhiteBitFutureSdk
from nexrade.sdk.future.apex import ApexFutureSdk
from nexrade.sdk.future.extended import ExtendedFutureSdk
from nexrade.sdk.future.ondoperps import OndoperpsFutureSdk
from nexrade.sdk.future.bitunix import BitunixFutureSdk
from nexrade.sdk.future.mexc import MexcFutureSdk
from nexrade.sdk.future.gate import GateFutureSdk
from nexrade.sdk.future.htx import HTXFutureSdk
from nexrade.sdk.future.hyperliquid import HyperliquidFutureSdk
from nexrade.sdk.future.tradexyz import TradexyzFutureSdk
from nexrade.sdk.future.kraken import KrakenFutureSdk
from nexrade.sdk.future.lighter import LighterFutureSdk
from nexrade.sdk.future.kucoin import KuCoinFutureSdk
from nexrade.sdk.future.phemex import PhemexFutureSdk
from nexrade.sdk.future.okx import OkxFutureSdk
from nexrade.sdk.future.poloniex import PoloniexFutureSdk
from nexrade.sdk.future.polymarket import PolymarketFutureSdk
from nexrade.sdk.future.toobit import ToobitFutureSdk
from nexrade.sdk.future.weex import WeexFutureSdk
from nexrade.sdk.future.xt import XtFutureSdk
from nexrade.utils.parallel import run_parallel


def _sdk(cls):
    """Caching off, precision load off — no API, no Redis."""
    return cls({'create_symbol_details': False, 'debug': True,
                'enable_cache': False})


def _stub(sdk, **returns):
    """Replace ``session_unauth`` with a stub answering each named method
    with the given payload (called with whatever params the SDK passes)."""

    def _make(name, payload):
        def _call(*args, **kwargs):
            if isinstance(payload, Exception):
                raise payload
            return payload
        return staticmethod(_call)

    methods = {name: _make(name, value) for name, value in returns.items()}
    sdk.session_unauth = type('_Stub', (), methods)()
    return sdk


BID, ASK = 38.03, 38.17


@pytest.mark.parametrize('cls, ticker, funding, status, key, rate, payment', [
    (BingXFutureSdk, 'get_ticker', 'get_premium_index', {'code': 0},
     'symbol', 'lastFundingRate', 'nextFundingTime'),
    (BitgetFutureSdk, 'mix_tickers', 'mix_funding_rate', {'code': '00000'},
     'symbol', 'fundingRate', 'nextUpdate'),
    (BlofinFutureSdk, 'get_tickers', 'get_funding_rate', {'code': '0'},
     'instId', 'fundingRate', 'fundingTime'),
    (HTXFutureSdk, 'get_tickers', 'get_batch_funding_rate', {'status': 'ok'},
     'contract_code', 'funding_rate', 'funding_time'),
])
def test_bulk_funding_native_join(cls, ticker, funding, status, key, rate, payment):
    future = 4102444800000
    names = ['BTC', 'ETH', 'BAD', 'OLD', 'MISS', 'NULL']
    suffix = 'USDT' if cls is BitgetFutureSdk else '-USDT'
    books = [{key: s + suffix, 'last': '2', 'lastPr': '2', 'close': '2', 'lastPrice': '2',
              'markPrice': '3', 'fundingRate': '9'} for s in names]
    quotes = [{key: s + suffix, rate: value, payment: str(stamp), 'markPrice': '3',
               'next_funding_time': str(future + 3600000)} for s, value, stamp in [
                   ('OLD', '1', 1600000000000), ('ETH', '0', future), ('NULL', None, future),
                   ('BAD', 'NaN', future), ('BTC', '-0.001', future)]]
    payload = {**status, 'ticks' if cls is HTXFutureSdk else 'data': books}
    sdk = _stub(_sdk(cls), **{ticker: payload, funding: {**status, 'data': quotes}})
    rows = sdk.get_tickers_normalize(0)
    assert len(rows) == len(books)
    assert rows[0]['funding_rate'] == -0.001
    assert rows[0]['next_funding_time'] == future
    assert rows[1]['funding_rate'] == 0
    if cls in (BitgetFutureSdk, BingXFutureSdk):
        assert rows[0]['mark_price'] == 3
    assert all('funding_rate' not in r and 'next_funding_time' not in r for r in rows[2:])
    sdk = _stub(sdk, **{ticker: payload, funding: ConnectionError('offline')})
    fallback = sdk.get_tickers_normalize(0)
    assert fallback == [{k: v for k, v in r.items() if k not in
                         ('funding_rate', 'next_funding_time', 'mark_price')} for r in rows]


# --------------------------------------------------------------------------
# gate — feed has a book under gate's own key names
# --------------------------------------------------------------------------

def test_gate_bulk_funding_pairs_only_current_matching_contracts():
    future = 4_102_444_800
    contracts = [
        {'name': 'ETH_USDT', 'funding_rate': 0, 'mark_price': 'NaN'},
        {'name': 'BTC_USDT', 'funding_rate': '-0.0002', 'mark_price': '50000'},
        {'name': 'OLD_USDT', 'funding_rate': 0.1, 'funding_next_apply': 1600000000},
        {'name': 'BAD_USDT', 'funding_rate': 'NaN'},
        {'name': 'NULL_USDT', 'funding_rate_indicative': 0.1},
        {'name': 'TIME_USDT', 'funding_rate': 0.1, 'funding_next_apply': 28800},
    ]
    for contract in contracts:
        contract.setdefault('funding_next_apply', future)
    tickers = [{'contract': name, 'highest_bid': '1', 'lowest_ask': '2',
                'last': '1.5', 'funding_rate': '0.3'} for name in
               ['OTHER_USDT'] + [c['name'] for c in reversed(contracts)]]
    sdk = _stub(_sdk(GateFutureSdk), get_tickers=tickers, get_contracts=contracts)
    rows = {r['symbol']: r for r in sdk.get_tickers_normalize(0)}
    assert len(rows) == len(tickers)
    assert rows['BTCUSDT']['funding_rate'] == -0.0002
    assert rows['BTCUSDT']['next_funding_time'] == future * 1000
    assert rows['BTCUSDT']['mark_price'] == 50000
    assert rows['ETHUSDT']['funding_rate'] == 0
    assert 'mark_price' not in rows['ETHUSDT']
    for symbol, row in rows.items():
        assert (row['bidPrice'], row['askPrice']) == (1, 2)
        if symbol not in ('BTCUSDT', 'ETHUSDT'):
            assert not {'funding_rate', 'next_funding_time', 'mark_price'}.intersection(row)


def test_gate_book_survives_contract_failure():
    tickers = [{'contract': 'BTC_USDT', 'highest_bid': '1', 'lowest_ask': '2', 'last': '1.5'}]
    sdk = _stub(_sdk(GateFutureSdk), get_tickers=tickers, get_contracts=ConnectionError('offline'))
    row, = sdk.get_tickers_normalize(0)
    assert (row['bidPrice'], row['askPrice']) == (1, 2)
    assert 'funding_rate' not in row and 'next_funding_time' not in row


def test_gate_tickers_normalize_maps_highest_bid_lowest_ask():
    raw = [{
        'contract': 'KWEB_USDT',
        'last': '23.3',
        'highest_bid': str(BID), 'lowest_ask': str(ASK),
        'high_24h': '24.1', 'low_24h': '22.9',
        'volume_24h': '1000', 'volume_24h_base': '10',
        'volume_24h_quote': '23300', 'change_percentage': '-1.44',
    }]
    sdk = _stub(_sdk(GateFutureSdk), get_tickers=raw)
    tickers = sdk.get_tickers_normalize()
    assert tickers, 'gate board must not be empty'
    rec = next(t for t in tickers if t['symbol'] == 'KWEBUSDT')
    assert rec['bidPrice'] == pytest.approx(BID)
    assert rec['askPrice'] == pytest.approx(ASK)
    assert rec['highPrice'] == pytest.approx(24.1)
    assert rec['lowPrice'] == pytest.approx(22.9)
    assert rec['quoteVolume'] == pytest.approx(23300)


# --------------------------------------------------------------------------
# htx — book carried as [price, size] lists
# --------------------------------------------------------------------------

def test_htx_tickers_normalize_flattens_bid_ask_lists():
    raw = {
        'status': 'ok',
        'ticks': [{
            'contract_code': 'QNT-USDT',
            'close': '38.17',
            'bid': ['38.03', '2'], 'ask': ['38.3', '6215'],
            'vol': '2566', 'amount': '25.66', 'trade_turnover': '942.6',
            'high': '40.0', 'low': '37.0',
            'ts': 1793033795357,
        }],
    }
    sdk = _stub(_sdk(HTXFutureSdk), get_tickers=raw)
    tickers = sdk.get_tickers_normalize()
    assert tickers, 'htx board must not be empty'
    rec = next(t for t in tickers if t['symbol'] == 'QNTUSDT')
    assert rec['bidPrice'] == pytest.approx(38.03)
    assert rec['askPrice'] == pytest.approx(38.3)


# --------------------------------------------------------------------------
# binance — 24hr feed has no book; merged from bulk bookTicker
# --------------------------------------------------------------------------

_BINANCE_24H = [{
    'symbol': 'BTCUSDT', 'lastPrice': '80111.1', 'openPrice': '80753.6',
    'highPrice': '80917.8', 'lowPrice': '79337.0', 'volume': '2',
    'quoteVolume': '166100521', 'priceChangePercent': '-0.0076',
}]
_BINANCE_BOOK = [{
    'symbol': 'BTCUSDT', 'bidPrice': '80111.6', 'bidQty': '9.4',
    'askPrice': '80111.7', 'askQty': '0.7',
}]


def test_binance_tickers_normalize_merges_book_ticker():
    sdk = _stub(_sdk(BinanceFutureSdk),
                get_tickers=list(_BINANCE_24H),
                get_book_ticker=list(_BINANCE_BOOK))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == pytest.approx(80111.6)
    assert rec['askPrice'] == pytest.approx(80111.7)
    assert rec['lastPrice'] == pytest.approx(80111.1)


def test_binance_tickers_normalize_survives_book_failure():
    # A dead bookTicker must not blank the board — bid/ask fall back to 0.
    sdk = _stub(_sdk(BinanceFutureSdk),
                get_tickers=list(_BINANCE_24H),
                get_book_ticker=ConnectionError('dead'))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == 0 and rec['askPrice'] == 0
    assert rec['lastPrice'] == pytest.approx(80111.1)


# --------------------------------------------------------------------------
# toobit — 24hr feed has no book; merged from bulk bookTicker
# --------------------------------------------------------------------------

_TOOBIT_24H = [{
    's': 'BTC-SWAP-USDT', 'o': '80753.6', 'h': '80917.8', 'l': '79337.0',
    'c': '80111.1', 'pc': '-11', 'pcp': '-0.0076', 'v': '2', 'qv': '166',
}]
_TOOBIT_BOOK = [{
    'E': 0, 's': 'BTC-SWAP-USDT', 'b': '80111.6', 'bq': '3',
    'a': '80111.7', 'aq': '1', 't': 1793033795357,
}]


def test_toobit_malformed_swap_does_not_alias_the_trading_pair():
    bad = 'BCH-USDT-SWAPUSDT'
    live = 'BCH-SWAP-USDT'
    day = [{'s': bad, 'si': 'BCH-USDT-SWAP', 'c': '0'},
           {'s': live, 'c': '183.77'}, {'s': 'SWAP-SWAP-USDT', 'c': '1'},
           {'s': '1000PEPE-SWAP-USDT', 'c': '0'}]
    sdk = _stub(_sdk(ToobitFutureSdk), get_tickers=day,
                get_book_tickers=[{'s': bad, 'b': '0', 'a': '0'},
                                  {'s': live, 'b': '183.76', 'a': '183.77'}],
                get_funding_rate=[{'symbol': live, 'rate': '0.0001',
                                   'nextFundingTime': '4102444800000'}])
    rows = sdk.get_tickers_normalize(0)
    assert [r['symbol'] for r in rows] == ['BCHUSDT', 'SWAPUSDT', '1000PEPEUSDT']
    assert (rows[0]['bidPrice'], rows[0]['askPrice'], rows[0]['lastPrice']) == (183.76, 183.77, 183.77)
    assert rows[0]['funding_rate'] == 0.0001
    assert rows[0]['next_funding_time'] == 4102444800000
    assert sdk.get_tickers(0)[0]['s'] == bad


def test_toobit_tickers_normalize_merges_book_ticker():
    sdk = _stub(_sdk(ToobitFutureSdk),
                get_tickers=list(_TOOBIT_24H),
                get_book_tickers=list(_TOOBIT_BOOK))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['symbol'] == 'BTCUSDT'          # '-SWAP' infix stripped
    assert rec['bidPrice'] == pytest.approx(80111.6)
    assert rec['askPrice'] == pytest.approx(80111.7)
    assert rec['lastPrice'] == pytest.approx(80111.1)


# --------------------------------------------------------------------------
# weex — 24hr feed has no book; merged from bulk bookTicker
# --------------------------------------------------------------------------

_WEEX_24H = [{
    'symbol': 'ALABUSDT', 'lastPrice': '266.0', 'openPrice': '250.0',
    'highPrice': '270.0', 'lowPrice': '248.0', 'volume': '10',
    'quoteVolume': '2600', 'priceChangePercent': '6.4',
}]
_WEEX_BOOK = [{
    'symbol': 'ALABUSDT', 'bidPrice': '265.5', 'bidQty': '0.1',
    'askPrice': '265.7', 'askQty': '0.02',
}]


def test_weex_tickers_normalize_merges_book_ticker():
    sdk = _stub(_sdk(WeexFutureSdk),
                get_ticker=list(_WEEX_24H),
                get_book_ticker=list(_WEEX_BOOK))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'ALABUSDT')
    assert rec['bidPrice'] == pytest.approx(265.5)
    assert rec['askPrice'] == pytest.approx(265.7)
    assert rec['lastPrice'] == pytest.approx(266.0)


@pytest.mark.parametrize('bid,ask', [
    ('0.02818', '0.00894'),  # crossed SIRENUSDT on the bulk feed
    ('0.00894', '0.00894'), ('0', '0.00894'), ('0.00894', None),
    ('NaN', '0.00894'), ('0.00894', 'inf'),
])
def test_weex_invalid_book_keeps_ticker_and_funding(bid, ask):
    sdk = _sdk(WeexFutureSdk)
    api = sdk.session_unauth = Mock()
    api.get_ticker.return_value = [{'symbol': 'SIRENUSDT', 'lastPrice': '0.00894'}]
    api.get_book_ticker.return_value = [
        {'symbol': 'SIRENUSDT', 'bidPrice': bid, 'askPrice': ask}]
    api.get_premium_index.return_value = [
        {'symbol': 'SIRENUSDT', 'forecastFundingRate': '0.00105090',
         'nextFundingTime': 4102444800000, 'markPrice': '0.00895'}]

    rec, = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 3
    assert rec['bidPrice'] == rec['askPrice'] == 0
    assert rec['lastPrice'] == 0.00894 and rec['mark_price'] == 0.00895
    assert rec['funding_rate'] == 0.00105090 and rec['next_funding_time'] == 4102444800000


def test_weex_tickers_normalize_survives_book_failure():
    sdk = _stub(_sdk(WeexFutureSdk),
                get_ticker=list(_WEEX_24H),
                get_book_ticker=ConnectionError('dead'))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'ALABUSDT')
    assert rec['bidPrice'] == 0 and rec['askPrice'] == 0
    assert rec['lastPrice'] == pytest.approx(266.0)


# --------------------------------------------------------------------------
# aster — 24hr feed has no book; merged from bulk bookTicker
# --------------------------------------------------------------------------

def test_aster_tickers_normalize_merges_book_ticker():
    day = [{'symbol': 'BTCUSDT', 'lastPrice': '80111.1', 'openPrice': '80753.6',
            'highPrice': '80917.8', 'lowPrice': '79337.0', 'volume': '2',
            'quoteVolume': '166100521', 'priceChangePercent': '-0.0076'}]
    book = [{'symbol': 'BTCUSDT', 'bidPrice': '80111.6', 'bidQty': '2.1',
             'askPrice': '80111.7', 'askQty': '0.7'}]
    sdk = _stub(_sdk(AsterFutureSdk), get_tickers=day, get_book_ticker=book)
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == pytest.approx(80111.6)
    assert rec['askPrice'] == pytest.approx(80111.7)
    assert rec['lastPrice'] == pytest.approx(80111.1)


# --------------------------------------------------------------------------
# xt — 24hr feed has no book; merged from the bulk ``ticker/books`` feed
# (plural!). The singular ``ticker/book`` requires a symbol, and the bulk
# feed still lists delisted contracts whose books stopped moving months
# ago — those must NOT become phantom bid/asks.
# --------------------------------------------------------------------------

import time as _time


_XT_OK = {'returnCode': 0, 'msgInfo': 'success', 'error': None}


def _xt_day():
    return [{'s': 'btc_usdt', 'c': '80111.1', 'o': '80753.6',
             'h': '80917.8', 'l': '79337.0', 'a': '2', 'v': '166',
             'r': '0.0074', 't': 1793033795357}]


def _xt_book(now_ms):
    return [
        # fresh book — merged
        {'s': 'btc_usdt', 't': int(now_ms) - 1000,
         'ap': '80111.7', 'aq': '152086', 'bp': '80111.3', 'bq': '19443'},
        # delisted phantom: book last moved months ago — dropped
        {'s': 'old_usdt', 't': 1600000000000,
         'ap': '9.99', 'aq': '1', 'bp': '9.98', 'bq': '1'},
    ]


def test_xt_tickers_normalize_merges_bulk_books():
    day = _xt_day()
    day.append({'s': 'dead_usdt', 'c': '1.0', 'o': '1.0', 'h': '1.0',
                'l': '1.0', 'a': '1', 'v': '1', 'r': '0', 't': 1793033795357})
    book = _xt_book(_time.time() * 1000)
    sdk = _stub(_sdk(XtFutureSdk),
                get_tickers={**_XT_OK, 'result': day},
                get_ticker_books={**_XT_OK, 'result': book})
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == pytest.approx(80111.3)
    assert rec['askPrice'] == pytest.approx(80111.7)
    assert rec['lastPrice'] == pytest.approx(80111.1)
    assert rec['priceChangePercent'] == pytest.approx(0.74)   # fraction * 100
    # stale-book symbol keeps bid/ask 0 (no phantom spread)
    dead = next(t for t in tickers if t['symbol'] == 'DEADUSDT')
    assert dead['bidPrice'] == 0 and dead['askPrice'] == 0


def test_xt_tickers_normalize_survives_book_failure():
    sdk = _stub(_sdk(XtFutureSdk), get_tickers={**_XT_OK, 'result': _xt_day()},
                get_ticker_books=ConnectionError('dead'))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == 0 and rec['askPrice'] == 0
    assert rec['lastPrice'] == pytest.approx(80111.1)


# --------------------------------------------------------------------------
# kucoin — allTickers is a level-1 snapshot (book only, NO 24h stats);
# volume/change merged from the bulk contracts/active feed
# --------------------------------------------------------------------------

def test_kucoin_tickers_normalize_merges_contract_stats():
    snapshot = [{
        'sequence': 1, 'symbol': 'XBTUSDTM', 'side': 'buy', 'size': 495,
        'tradeId': '1738726042521', 'price': '80232.7',
        'bestBidPrice': '80230', 'bestBidSize': 10963,
        'bestAskPrice': '80235', 'bestAskSize': 5720,
        'ts': 1793062410793000000,       # NANOSECONDS
    }]
    contracts = [{'symbol': 'XBTUSDTM', 'volumeOf24h': 4092.026,
                  'turnoverOf24h': 327380339.7, 'priceChgPct': 0.0027}]
    sdk = _stub(_sdk(KuCoinFutureSdk), get_tickers={'data': snapshot},
                get_contracts={'data': contracts})
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['bidPrice'] == pytest.approx(80230)
    assert rec['askPrice'] == pytest.approx(80235)
    assert rec['quoteVolume'] == pytest.approx(327380339.7)
    assert rec['volume'] == pytest.approx(4092.026)
    assert rec['priceChangePercent'] == pytest.approx(0.27)   # fraction * 100
    # ns -> ms; int(float(ns)) loses ~1ms at this magnitude, hence 792 not 793
    assert rec['timestamp'] == 1793062410792


def test_kucoin_bulk_funding_uses_matching_current_contract():
    future = 4_102_444_800_000
    contracts = [
        {'symbol': 'ETHUSDTM', 'fundingFeeRate': 0, 'markPrice': 'NaN'},
        {'symbol': 'XBTUSDTM', 'fundingFeeRate': '-0.0002', 'markPrice': '50000',
         'nextFundingRateTime': 123456, 'lastTimeFundingRate': 0.5},
        {'symbol': 'BADUSDTM', 'fundingFeeRate': 'NaN'},
        {'symbol': 'OLDUSDTM', 'fundingFeeRate': 0.1, 'nextFundingRateDateTime': 1600000000000},
        {'symbol': 'NULLUSDTM', 'fundingFeeRate': None, 'predictedFundingFeeRate': 0.1},
        {'symbol': 'TIMEUSDTM', 'fundingFeeRate': 0.1, 'nextFundingRateDateTime': None,
         'nextFundingRateTime': 123456},
        {'symbol': 'DATEDUSDTM', 'fundingFeeRate': 0.1, 'expireDate': future},
    ]
    for contract in contracts:
        contract.setdefault('nextFundingRateDateTime', future)
    symbols = ['OTHERUSDTM'] + [c['symbol'] for c in reversed(contracts)]
    tickers = [{'symbol': s, 'ts': 1700000000000000000, 'bestBidPrice': '1',
                'bestAskPrice': '2', 'lastTradePrice': '1.5'} for s in symbols]
    sdk = _stub(_sdk(KuCoinFutureSdk), get_tickers={'data': tickers},
                get_contracts={'data': contracts})
    rows = {r['symbol']: r for r in sdk.get_tickers_normalize(0)}
    assert len(rows) == len(symbols)
    assert rows['BTCUSDT']['timestamp'] == 1700000000000
    assert rows['BTCUSDT']['funding_rate'] == -0.0002
    assert rows['BTCUSDT']['next_funding_time'] == future
    assert rows['BTCUSDT']['mark_price'] == 50000
    assert rows['ETHUSDT']['funding_rate'] == 0
    assert 'mark_price' not in rows['ETHUSDT']
    for symbol, row in rows.items():
        if symbol not in ('BTCUSDT', 'ETHUSDT'):
            assert not {'funding_rate', 'next_funding_time', 'mark_price'}.intersection(row)


def test_kucoin_tickers_normalize_survives_contracts_failure():
    snapshot = [{'symbol': 'XBTUSDTM', 'price': '80232.7',
                 'bestBidPrice': '80230', 'bestAskPrice': '80235',
                 'ts': 1793062410793000000}]
    sdk = _stub(_sdk(KuCoinFutureSdk), get_tickers={'data': snapshot},
                get_contracts=ConnectionError('dead'))
    tickers = sdk.get_tickers_normalize()
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    # book survives, stats fall back to 0
    assert rec['bidPrice'] == pytest.approx(80230)
    assert rec['askPrice'] == pytest.approx(80235)
    assert rec['quoteVolume'] == 0


# --------------------------------------------------------------------------
# cryptocom — the 24h feed HAS a book (b/k) but 'c' is a change FRACTION
# (0.0065 = +0.65%); passed through unscaled it understated the unified
# priceChangePercent by 100x (same trap as xt's 'r', kucoin's priceChgPct).
# --------------------------------------------------------------------------

def test_cryptocom_tickers_normalize_scales_change_fraction():
    data = [
        # Spot instrument from the SAME shared /v1/public/get-tickers feed.
        # A futures board must not carry it (its cleaned name BTCUSDT would
        # also collide with the perp's canonical key).
        {'i': 'BTC_USDT', 'h': '78200.0', 'l': '77300.0', 'a': '78011.0',
         'v': '500.0', 'vv': '39005000.0', 'c': '0.0060',
         'b': '78010.0', 'k': '78012.0', 't': 1793553945100},
        {'i': 'BTCUSD-PERP', 'h': '78159.5', 'l': '77323.7',
         'a': '78019.4', 'v': '1418.4373', 'vv': '110330626.04',
         'c': '0.0065', 'b': '78016.6', 'k': '78016.7',
         't': 1793553945146},
    ]
    # real envelope: {'id': ..., 'method': 'public/get-tickers', 'code': 0,
    #                'result': {'data': [...]}} -- is_success keys on code==0
    sdk = _stub(_sdk(CryptocomFutureSdk),
                get_tickers={'id': -1, 'method': 'public/get-tickers',
                             'code': 0, 'result': {'data': data}})
    tickers = sdk.get_tickers_normalize()
    # perps only, and the USD-quoted perp takes the unified USDT form so it
    # can match other venues' books (get_precision already keys BTCUSDT)
    assert [t['symbol'] for t in tickers] == ['BTCUSDT']
    rec = tickers[0]
    assert rec['priceChangePercent'] == pytest.approx(0.65)   # fraction * 100
    assert rec['lastPrice'] == pytest.approx(78019.4)
    assert rec['bidPrice'] == pytest.approx(78016.6)          # 'b'
    assert rec['askPrice'] == pytest.approx(78016.7)          # 'k'
    assert rec['quoteVolume'] == pytest.approx(110330626.04)  # 'vv'
    # no open field in this feed — openPrice/priceChange stay 0
    assert rec['openPrice'] == 0 and rec['priceChange'] == 0


# --------------------------------------------------------------------------
# phemex — the v3 24hr feed's Rv/Rq suffixes LIE: volumeRq is the BASE coin
# amount and turnoverRv is the QUOTE (USDT) turnover (volumeRq * last ==
# turnoverRv across symbols). Mapped suffix-first, volume/quoteVolume were
# swapped (phemex BTC showed quoteVolume=606 instead of 47.4M, starving the
# scanner's liquidity filter). ALSO: timestamp is NANOSECONDS.
# --------------------------------------------------------------------------

_PHEMEX_RAW = {
    'error': None, 'id': 0,
    'result': [{
        'askRp': '78285.5', 'bidRp': '78285.4', 'fundingRateRr': '0.00006004',
        'highRp': '78844.4', 'indexRp': '78318.48693213', 'lastRp': '78282.9',
        'lowRp': '77597.8', 'markRp': '78282.9', 'openInterestRv': '2284.1079331',
        'openRp': '78192', 'predFundingRateRr': '0.00006004',
        'symbol': 'BTCUSDT',
        'timestamp': 1793610278891073724,          # nanoseconds
        'turnoverRv': '47402268.21828',            # QUOTE (USDT)
        'volumeRq': '606.6161',                    # BASE (BTC)
    }],
}


def test_phemex_tickers_normalize_volume_not_swapped():
    sdk = _stub(_sdk(PhemexFutureSdk), get_ticker_24hr_all=dict(_PHEMEX_RAW))
    tickers = sdk.get_tickers_normalize()
    assert tickers, 'phemex board must not be empty'
    rec = next(t for t in tickers if t['symbol'] == 'BTCUSDT')
    assert rec['volume'] == pytest.approx(606.6161)               # base BTC
    assert rec['quoteVolume'] == pytest.approx(47402268.21828)    # USDT
    assert rec['lastPrice'] == pytest.approx(78282.9)
    assert rec['bidPrice'] == pytest.approx(78285.4)              # bidRp
    assert rec['askPrice'] == pytest.approx(78285.5)              # askRp
    assert rec['openPrice'] == pytest.approx(78192)
    # ns -> ms
    assert rec['timestamp'] == 1793610278891


# --------------------------------------------------------------------------
# run_parallel helper (the concurrent two-request fetch used by the merges)
# --------------------------------------------------------------------------

def test_run_parallel_runs_both_legs_concurrently():
    import threading
    a_in = threading.Event()
    b_in = threading.Event()

    def _a():
        a_in.set()
        # Fails the leg (and the test) if B is not already in flight --
        # a sequential pool would block here until the 2s timeout.
        assert b_in.wait(2.0), 'leg B did not run concurrently'

    def _b():
        b_in.set()

    assert run_parallel(_a, _b) == (None, None)


def test_run_parallel_propagates_exceptions():
    def _boom():
        raise RuntimeError('leg failed')
    with pytest.raises(RuntimeError, match='leg failed'):
        run_parallel(lambda: 1, _boom)


def test_whitebit_tickers_use_position_and_precision_symbols():
    sdk = _sdk(WhiteBitFutureSdk)
    api = sdk.session_unauth = Mock()
    btc = {'ticker_id': 'BTC_PERP', 'last_price': '42', 'bid': '41', 'ask': '43',
           'funding_rate': '-0.0002', 'next_funding_rate_timestamp': '4102444800000',
           'mark_price': '42.5'}
    api.get_futures_markets.return_value = {'success': True, 'result': [
        btc, {'ticker_id': '1000PEPE_PERP'}, {'name': 'ETH-PERP'},
        {'symbol': 'SOLUSDT'}, {}, None]}

    rows = sdk.get_tickers_normalize(0)
    assert [r['symbol'] for r in rows] == ['BTCUSDT', '1000PEPEUSDT', 'ETHUSDT', 'SOLUSDT']
    assert sdk.reformat_symbol(rows[0]['symbol']) == 'BTC_PERP'
    assert (rows[0]['bidPrice'], rows[0]['askPrice'], rows[0]['lastPrice']) == (41, 43, 42)
    assert rows[0]['funding_rate'] == -0.0002 and rows[0]['next_funding_time'] == 4102444800000
    assert rows[0]['mark_price'] == 42.5
    assert 'symbol' not in btc and btc['ticker_id'] == 'BTC_PERP'
    api.get_futures_markets.assert_called_once_with()


@pytest.mark.parametrize('cls,rate,time,mark', [
    (BybitFutureSdk, 'fundingRate', 'nextFundingTime', 'markPrice'),
    (HotcoinFutureSdk, 'nextFundingRate', 'nextFundingRateTimestamp', 'markPrice'),
    (WhiteBitFutureSdk, 'funding_rate', 'next_funding_rate_timestamp', 'mark_price'),
    (ApexFutureSdk, 'fundingRate', 'nextFundingTime', 'markPrice'),
    (ExtendedFutureSdk, 'fundingRate', 'nextFundingTime', 'markPrice'),
    (OndoperpsFutureSdk, 'nextFundingRate', 'nextFundingRateTimestamp', 'markPrice'),
])
def test_inline_ticker_funding(cls, rate, time, mark, monkeypatch):
    sdk = _sdk(cls)
    future = 4102444800000
    base = {'symbol': 'BTCUSDT', 'tickerId': 'BTC_USDT', 'ticker_id': 'BTC_PERP',
            'market': 'BTC-USD', 'productType': 'perpetual', 'contractType': 0,
            'lastPrice': '42', 'fundingRate': '0.99', 'predictedFundingRate': '0.55',
            rate: '-0.0002', time: '2100-01-01T00:00:00Z', mark: '42.5'}
    rows = [base, {**base, rate: 0, mark: 'NaN'}, {**base, rate: 'NaN'},
            {**base, rate: None}, {**base, time: 1600000000000}, {**base, rate: False}]
    if cls is HotcoinFutureSdk:
        rows += [{**base, 'contractType': 1}, {**base, 'productType': 'delivery'}]
        monkeypatch.setattr(sdk, 'get_symbol_details', lambda delay: {'code': 200, 'data': []})
    payload = {'data': rows}
    if cls is BybitFutureSdk:
        payload = {'result': {'list': rows}}
    elif cls in (WhiteBitFutureSdk, OndoperpsFutureSdk):
        payload = {'result': rows}
    calls = []
    def snapshot(*args, **kwargs):
        calls.append(1)
        return payload
    monkeypatch.setattr(sdk, 'get_tickers', snapshot)
    normalized = sdk.get_tickers_normalize(0)
    assert len(calls) == 1 and len(normalized) == len(rows)
    assert normalized[0]['funding_rate'] == -0.0002
    assert normalized[0]['next_funding_time'] == future
    assert normalized[0]['mark_price'] == 42.5
    assert normalized[1]['funding_rate'] == 0
    assert 'mark_price' not in normalized[1]
    for row in normalized[2:]:
        assert not {'funding_rate', 'next_funding_time', 'mark_price'}.intersection(row)


@pytest.mark.parametrize('cls,method,rate,settle', [
    (BinanceFutureSdk, 'get_funding_rate', 'lastFundingRate', 'nextFundingTime'),
    (AsterFutureSdk, 'get_premium_index', 'lastFundingRate', 'nextFundingTime'),
    (MexcFutureSdk, 'funding_rates', 'fundingRate', 'nextSettleTime'),
    (WeexFutureSdk, 'get_premium_index', 'forecastFundingRate', 'nextFundingTime'),
    (BitunixFutureSdk, 'get_funding_rate_batch', 'fundingRate', 'nextFundingTime'),
    (ToobitFutureSdk, 'get_funding_rate', 'rate', 'nextFundingTime'),
])
def test_batch_funding_requires_native_match(cls, method, rate, settle, monkeypatch):
    future = 4102444800000
    suffix = '-SWAP-USDT' if cls is ToobitFutureSdk else '_USDT' if cls is MexcFutureSdk else 'USDT'
    books = [{'symbol': s + suffix, 's': s + suffix, 'lastPrice': '42', 'c': '42',
              'fundingRate': '0.99'} for s in ('BTC', 'ETH', 'OLD', 'BAD', 'MISS')]
    quotes = [{'symbol': s + suffix, 'lastFundingRate': '0.9', 'nextCalculateTime': future,
               rate: value, settle: str(ts), 'markPrice': '41.9'} for s, value, ts in [
                   ('ETH', 0, future), ('OLD', '0.01', 1600000000000),
                   ('BAD', None, future), ('BTC', '-0.001', future)]]
    def payload(data):
        return {'code': 0, 'success': True, 'data': data} if cls in (MexcFutureSdk, BitunixFutureSdk) else data
    sdk = _stub(_sdk(cls), **{method: payload(quotes)})
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: payload(books))
    rows = sdk.get_tickers_normalize(0)
    assert len(rows) == len(books)
    expected = -0.00001 if cls is BitunixFutureSdk else -0.001
    assert rows[0]['funding_rate'] == pytest.approx(expected)
    assert rows[0]['next_funding_time'] == future
    assert rows[1]['funding_rate'] == 0
    for row in rows[2:]:
        assert not {'funding_rate', 'next_funding_time', 'mark_price'}.intersection(row)
    _stub(sdk, **{method: ConnectionError('offline')})
    assert sdk.get_tickers_normalize(0) == [
        {k: v for k, v in r.items() if k not in ('funding_rate', 'next_funding_time', 'mark_price')}
        for r in rows]


def test_poloniex_ticker_suffix(monkeypatch):
    sdk = _sdk(PoloniexFutureSdk)
    native = ['BTC_USDT_PERP', 'PERP_USDT_PERP', 'ETH_USDC_PERP', 'BTC_USDT_PERP_27']
    payload = {'code': 200, 'data': [{'s': s, 'bPx': '41', 'aPx': '42'} for s in native]}
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: payload)
    monkeypatch.setattr(sdk, '_ct_val', lambda symbol: 1.0)
    rows = sdk.get_tickers_normalize(0)
    assert [r['symbol'] for r in rows] == ['BTCUSDT', 'PERPUSDT', 'ETHUSDC', 'BTCUSDTPERP27']
    assert all((r['bidPrice'], r['askPrice']) == (41, 42) for r in rows)


@pytest.mark.parametrize('stamp', [1798545342668999999, '1798545342668999999', 1798545342668])
def test_phemex_ticker_uses_base_volume_quote_turnover_and_exact_ms(stamp):
    payload = {'error': None, 'result': [{'symbol': 'BTCUSDT', 'lastRp': '42',
               'volumeRq': '1.25', 'turnoverRv': '52.5', 'timestamp': stamp}]}
    sdk = _stub(_sdk(PhemexFutureSdk), get_ticker_24hr_all=payload)
    row, = sdk.get_tickers_normalize(0)
    assert row['volume'] == 1.25 and row['quoteVolume'] == 52.5
    assert row['timestamp'] == 1798545342668


def test_kraken_live_relative_rate_not_absolute_prediction_or_history():
    btc = {'symbol': 'PF_XBTUSD', 'tag': 'perpetual', 'relativeFundingRate': '-0.000025',
           'fundingRate': -1.25, 'relativeFundingRatePrediction': 0.002, 'markPrice': '50000'}
    raw = {'result': 'success', 'tickers': [dict(btc, symbol='PF_ETHUSD', relativeFundingRate=1),
                                            dict(btc, tag='quarter', relativeFundingRate=2), btc]}
    sdk = _stub(_sdk(KrakenFutureSdk), get_tickers=raw)
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': -0.000025, 'next_funding_time': 0, 'mark_price': 50000.0}
    btc.update(relativeFundingRate=0, markPrice='NaN')
    assert sdk.get_funding_rate_normalize('PF_XBTUSD') == {
        'funding_rate': 0, 'next_funding_time': 0, 'mark_price': 0.0}
    for invalid in (None, '', 'NaN', 'inf', False):
        btc['relativeFundingRate'] = invalid
        assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message
    del btc['relativeFundingRate']
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message
    raw['tickers'].pop()
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


@pytest.mark.parametrize('percent, fraction', [
    ('0.008501', 0.00008501), (-0.01, -0.0001), ('0', 0.0),
    (None, None), ('NaN', None), ('inf', None), (False, None),
])
def test_bitunix_percent_to_fraction_once(percent, fraction, monkeypatch):
    quote = {'symbol': 'BTCUSDT', 'fundingRate': percent, 'markPrice': '42000',
             'nextFundingTime': '4102444800000'}
    raw = {'code': 0, 'data': quote}
    sdk = _stub(_sdk(BitunixFutureSdk), get_funding_rate=raw,
                get_funding_rate_batch={'code': 0, 'data': [quote]})
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: {
        'code': 0, 'data': [{'symbol': 'BTCUSDT', 'lastPrice': '42001'}]})
    single = sdk.get_funding_rate_normalize('BTCUSDT')
    ticker, = sdk.get_tickers_normalize(0)
    assert sdk.get_funding_rate('BTCUSDT')['data']['fundingRate'] == percent
    if fraction is None:
        assert single == sdk.error_message
        assert 'funding_rate' not in ticker and 'next_funding_time' not in ticker
    else:
        for row in (single, ticker):
            assert row['funding_rate'] == pytest.approx(fraction, rel=1e-12, abs=0)
            assert row['next_funding_time'] == 4102444800000
            assert row['mark_price'] == 42000


@pytest.mark.parametrize('failure', [
    [],
    {'returnCode': 1, 'msgInfo': 'unavailable'},
    ConnectionError('offline'),
])
def test_xt_metadata_request_budget(failure):
    sdk = _sdk(XtFutureSdk)
    sdk.error_waiting = 0
    api = sdk.session_unauth = Mock()
    day = _xt_day() + [dict(_xt_day()[0], s=f'asset{i}_usdt') for i in range(100)]
    api.get_tickers.return_value = {**_XT_OK, 'result': day}
    api.get_ticker_books.return_value = {**_XT_OK, 'result': _xt_book(_time.time() * 1000)}
    api.get_contracts_gecko.side_effect = [failure, [
        {'symbol': 'btc_usdt', 'contractSize': '0.001', 'product_type': 'PERPETUAL',
         'next_funding_rate': '-0.0001', 'next_funding_rate_timestamp': 4102444800000},
    ], failure]
    rows = sdk.get_tickers_normalize(0)
    assert len(rows) == len(day)
    assert rows[0]['volume'] == 2 and rows[0]['bidPrice'] == 80111.3
    assert len(api.method_calls) == 3
    api.get_contracts_gecko.assert_called_once_with({})
    assert 'funding_rate' not in rows[0]
    # Refresh funding on every call, reuse only sizes after a failed refresh.
    for has_quote in (True, False):
        api.reset_mock()
        rows = sdk.get_tickers_normalize(0)
        assert rows[0]['volume'] == pytest.approx(0.002)
        assert ('funding_rate' in rows[0]) == has_quote
        assert len(api.method_calls) == 3
        api.get_instruments_info.assert_not_called()


def test_okx_funding_uses_bulk_native_settlement_and_preserves_book():
    sdk = _sdk(OkxFutureSdk)
    api = sdk.session_unauth = Mock()
    api.get_tickers.return_value = {'code': '0', 'data': [
        {'instId': coin + '-USDT-SWAP', 'last': '42', 'bidPx': '41', 'askPx': '43',
         'volCcy24h': '2'} for coin in ('BTC', 'ETH', 'OLD', 'BAD', 'MISS')]}
    future = 4102444800000
    api.get_funding_rate.return_value = {'code': '0', 'data': [
        {'instId': name, 'fundingRate': rate, 'fundingTime': str(ts),
         'nextFundingTime': str(future + 3600000)} for name, rate, ts in [
             ('ETH-USDT-SWAP', 0, future), ('BTC-USD-SWAP', '0.4', future),
             ('BTC-USDT-SWAP', '-0.001', future), ('OLD-USDT-SWAP', '0.2', 1600000000000),
             ('BAD-USDT-SWAP', 'NaN', future)]]}
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 2
    api.get_funding_rate.assert_called_once_with({'instId': 'ANY'})
    assert len(rows) == 5 and rows[0]['symbol'] == 'BTCUSDT'
    assert rows[0]['funding_rate'] == -0.001 and rows[0]['next_funding_time'] == future
    assert rows[1]['funding_rate'] == 0
    assert all('funding_rate' not in row and 'next_funding_time' not in row for row in rows[2:])
    assert all((r['bidPrice'], r['askPrice'], r['quoteVolume']) == (41, 43, 84) for r in rows)
    api.reset_mock()
    api.get_funding_rate.side_effect = ConnectionError('offline')
    assert sdk.get_tickers_normalize(0) == [
        {k: v for k, v in row.items() if k not in ('funding_rate', 'next_funding_time')}
        for row in rows]
    assert len(api.method_calls) == 2


def test_polymarket_inline_funding_does_not_add_a_fourth_request():
    sdk = _sdk(PolymarketFutureSdk)
    api = sdk.session_unauth = Mock()
    future = 4102444800000
    api.get_tickers.return_value = [
        {'instrument_id': i, 'symbol': symbol + '-USD', 'last_price': '42',
         'mark_price': '42.5', 'funding_rate': rate, 'next_funding': ts}
        for i, (symbol, rate, ts) in enumerate([
            ('BTC', '-0.0001', future), ('ETH', 0, future), ('OLD', '0.2', 1600000000000),
            ('BAD', 'inf', future), ('MISS', '0.1', None)])]
    api.get_bbo.return_value = [{'instrument_id': 0, 'bid_price': '41', 'ask_price': '43'}]
    api.get_statistics.return_value = []
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 3
    api.get_tickers.assert_called_once_with({})
    api.get_bbo.assert_called_once_with({})
    api.get_statistics.assert_called_once_with({})
    assert len(rows) == 5
    assert (rows[0]['bidPrice'], rows[0]['askPrice']) == (41, 43)
    assert rows[0]['next_funding_time'] == future and rows[0]['funding_rate'] == -0.0001
    assert rows[0]['mark_price'] == 42.5 and rows[1]['funding_rate'] == 0
    for row in rows[2:]:
        assert not {'funding_rate', 'next_funding_time', 'mark_price'}.intersection(row)



def test_xt_contract_feed_pairs_only_current_perpetual_funding():
    day = [dict(_xt_day()[0], s=name) for name in
           ('btc_usdt', 'btc_usdt_270326', 'eth_usdt', 'sol_usdt', 'other_usdt')]
    contract = {'symbol': 'btc_usdt', 'product_type': 'PERPETUAL', 'contractSize': '0.001',
                'funding_rate': 0.99, 'next_funding_rate': '-0.0002',
                'next_funding_rate_timestamp': 4102444800000}
    sdk = _stub(_sdk(XtFutureSdk), get_tickers={**_XT_OK, 'result': day},
                get_ticker_books=ConnectionError('offline'), get_contracts_gecko=[
                    dict(contract, symbol='btc_usdt_270326', product_type='CURRENT_QUARTER'),
                    dict(contract, symbol='eth_usdt', next_funding_rate=0),
                    dict(contract, symbol='sol_usdt', next_funding_rate_timestamp=1000),
                    None, contract])
    rows = sdk.get_tickers_normalize(0)
    assert len(rows) == len(day)
    assert rows[0]['funding_rate'] == -0.0002 and rows[0]['next_funding_time'] == 4102444800000
    assert rows[2]['funding_rate'] == 0
    assert rows[1]['volume'] == pytest.approx(0.002)
    assert all('funding_rate' not in rows[i] for i in (1, 3, 4))


@pytest.mark.parametrize('page2', [None, ConnectionError('offline')])
def test_phemex_bulk_funding_two_page_budget(page2):
    sdk = _sdk(PhemexFutureSdk)
    api = sdk.session_unauth = Mock()
    api.get_ticker_24hr_all.return_value = {'error': None, 'result': [
        {'symbol': s, 'lastRp': '42', 'markRp': '42.5', 'bidRp': '41', 'askRp': '43'}
        for s in ('BTCUSDT', 'ETHUSDT', 'OLDUSDT', 'MISSUSDT')]}
    row = {'symbol': 'BTCUSDT', 'fundingRate': '0', 'nextfundingTime': 4102444800000,
           'toNextfundingInterval': 1200}
    first = {'code': 0, 'data': {'total': 3000, 'rows': [
        dict(row, symbol='OLDUSDT', nextfundingTime=1000), row]}}
    second = {'code': 0, 'data': {'total': 3000, 'rows': [
        dict(row, symbol='ETHUSDT', fundingRate='-0.0001')]}}
    api.get_real_funding_rates.side_effect = [first, page2 or second]
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 3
    assert [c.args[0]['pageNum'] for c in api.get_real_funding_rates.call_args_list] == [1, 2]
    assert len(rows) == 4 and rows[0]['funding_rate'] == 0
    assert rows[0]['next_funding_time'] == 4102444800000 and rows[0]['mark_price'] == 42.5
    assert all('funding_rate' not in r for r in rows[2:])
    assert rows[1].get('funding_rate') == (-0.0001 if page2 is None else None)
    api.reset_mock()
    api.get_real_funding_rates.side_effect = ConnectionError('offline')
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 2 and len(rows) == 4
    assert all(r['bidPrice'] == 41 and 'funding_rate' not in r for r in rows)


@pytest.mark.parametrize('cls,prefix', [(HyperliquidFutureSdk, ''), (TradexyzFutureSdk, 'xyz:')])
def test_hourly_funding_is_bound_to_fresh_active_snapshot(cls, prefix, monkeypatch):
    sdk = _sdk(cls)
    now = 1798606800  # UTC hour boundary
    monkeypatch.setattr('nexrade.sdk.future.hyperliquid.time.time', lambda: now)
    api = sdk.session_unauth = Mock()
    ctx = {'midPx': '99', 'funding': '-0.0000125', 'markPx': '100', 'impactPxs': ['98', '101']}
    universe = [{'name': prefix + k, 'isDelisted': k == 'OLD'}
                for k in ('LIVE', 'ZERO', 'OLD', 'NOBOOK', 'BAD')]
    api.get_meta_and_asset_ctxs.return_value = [{'universe': universe}, [
        ctx, dict(ctx, funding='0'), ctx, dict(ctx, midPx=None), dict(ctx, funding='NaN')]]
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 1 and len(rows) == 5
    assert rows[0]['funding_rate'] == -0.0000125 and rows[0]['mark_price'] == 100
    assert rows[0]['next_funding_time'] == (now + 3600) * 1000
    assert rows[1]['funding_rate'] == 0
    assert all('funding_rate' not in r for r in rows[2:])
    cached = sdk.get_tickers(0)
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: cached)
    now += 3600
    rows = sdk.get_tickers_normalize(7200)
    assert len(rows) == 5 and all('funding_rate' not in r for r in rows)


def test_kraken_hourly_ticker_funding_uses_snapshot_time(monkeypatch):
    sdk = _sdk(KrakenFutureSdk)
    now = 1798615800  # 2026-12-30 07:30 UTC
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: now)
    api = sdk.session_unauth = Mock()
    row = {'symbol': 'PF_XBTUSD', 'tag': 'perpetual', 'suspended': False,
           'bid': 41, 'ask': 43, 'last': 42, 'relativeFundingRate': '-0.000025',
           'relativeFundingRatePrediction': 0.1, 'fundingRate': 2, 'markPrice': '42.5',
           'lastTime': '2026-12-29T22:00:00Z'}
    snapshot = {'result': 'success', 'serverTime': '2026-12-30T07:30:00.64Z',
                'tickers': [row, dict(row, relativeFundingRate=0), dict(row, suspended=True),
                            dict(row, tag='quarter'), dict(row, relativeFundingRate='NaN'),
                            dict(row, relativeFundingRate=None)]}
    api.get_tickers.return_value = snapshot
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 1 and len(rows) == 6
    assert rows[0]['next_funding_time'] == 1798617600000
    assert rows[0]['funding_rate'] == -0.000025 and rows[0]['mark_price'] == 42.5
    assert rows[1]['funding_rate'] == 0
    assert all('funding_rate' not in r for r in rows[2:])
    # A cached response must not advance its funding to another hour.
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: snapshot)
    now += 1800
    for stamp in ('2026-12-30T07:30:00Z', None, 'bad'):
        snapshot['serverTime'] = stamp
        rows = sdk.get_tickers_normalize(7200)
        assert len(rows) == 6 and all('next_funding_time' not in r for r in rows)
        assert (rows[0]['bidPrice'], rows[0]['askPrice']) == (41, 43)


def test_lighter_hourly_ticker_funding_joins_own_market_ids(monkeypatch):
    sdk = _sdk(LighterFutureSdk)
    now = 1798615800
    monkeypatch.setattr('nexrade.sdk.future.lighter.time.time', lambda: now)
    api = sdk.session_unauth = Mock()
    api.get_order_book_details.return_value = {'code': 200, 'order_book_details': [
        {'market_id': i, 'symbol': sym, 'status': 'active', 'market_type': 'perp',
         'last_trade_price': '42', 'mark_price': '42.5'}
        for i, sym in enumerate(('ETH', 'BTC', 'BAD', 'MISS', 'OTHER'))]}
    api.get_funding_rates.return_value = {'code': 200, 'funding_rates': [
        {'exchange': 'lighter', 'market_id': 1, 'symbol': 'BTC', 'rate': 0},
        {'exchange': 'lighter', 'market_id': '0', 'symbol': 'ETH', 'rate': '-0.000096'},
        {'exchange': 'binance', 'market_id': 0, 'symbol': 'ETH', 'rate': 0.4},
        {'exchange': 'lighter', 'market_id': 2, 'rate': 'NaN'},
        {'exchange': 'lighter', 'symbol': 'MISS', 'rate': 1},
        {'exchange': 'lighter', 'market_id': 4, 'rate': False}, None]}
    rows = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 2 and len(rows) == 5
    api.get_funding_rates.assert_called_once_with({})
    api.get_order_book_details.assert_called_once_with({'filter': 'perp'})
    assert rows[0]['funding_rate'] == pytest.approx(-0.000012)
    assert rows[0]['next_funding_time'] == 1798617600000
    assert rows[0]['mark_price'] == 42.5 and rows[1]['funding_rate'] == 0
    assert all('funding_rate' not in row for row in rows[2:])
    assert all(row['bidPrice'] == row['askPrice'] == 0 for row in rows)
    api.reset_mock()
    api.get_funding_rates.side_effect = ConnectionError('offline')
    fallback = sdk.get_tickers_normalize(0)
    assert len(api.method_calls) == 2
    assert fallback == [{k: v for k, v in r.items() if k not in
                         ('funding_rate', 'next_funding_time', 'mark_price')} for r in rows]

    def crossing_hour(params):
        nonlocal now
        now += 1800
        return api.get_funding_rates.return_value

    api.get_funding_rates.side_effect = crossing_hour
    assert sdk.get_tickers_normalize(0) == fallback


@pytest.mark.parametrize('cls,prefix', [(HyperliquidFutureSdk, ''), (TradexyzFutureSdk, 'xyz:')])
def test_ticker_usd_pairs_preserve_multipliers(cls, prefix, monkeypatch):
    sdk = _sdk(cls)
    names = ['BTC', 'ETH', 'SOL', 'HYPE', 'ATOM', 'kPEPE', 'kBONK', 'PEPE', 'NVDA', 'BTC-USD']
    raw = {prefix + name: {'midPx': '42', 'prevDayPx': '41', 'funding': '-0.0001',
                           'nextFundingTime': 4102444800000, 'markPx': '42.5'} for name in names}
    monkeypatch.setattr(sdk, 'get_tickers', lambda delay: raw)
    rows = sdk.get_tickers_normalize(0)
    assert [r['symbol'] for r in rows] == [
        'BTCUSD', 'ETHUSD', 'SOLUSD', 'HYPEUSD', 'ATOMUSD', 'KPEPEUSD', 'KBONKUSD',
        'PEPEUSD', 'NVDAUSD', 'BTCUSD']
    assert all(r['lastPrice'] == 42 and r['funding_rate'] == -0.0001
               and r['next_funding_time'] == 4102444800000 for r in rows)
    assert list(raw) == [prefix + name for name in names]
