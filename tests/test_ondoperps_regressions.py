"""Offline regressions for the Ondo Perps futures SDK.

Ondo Perps is a USD-settled centralized perps venue with tokenized equities,
API-key HMAC auth and ``<BASE>-USD.P`` market ids. A naive port breaks in
several invisible ways:

* the HMAC pre-image must contain the **exact query string that is sent**;
* both the key id and the HMAC secret carry their documented prefixes;
* candles are an authenticated route and return nanosecond ISO timestamps;
* the bulk ticker board is the contracts feed, with ``bid``/``ask`` (not
  ``bidPrice``/``askPrice``) and filtered disabled markets;
* increments live in ``/v1/markets``, not in the contracts feed;
* semantic error codes decide skip-vs-retry.

Everything below is offline — no credentials and no network.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime

import pytest

import nexrade
from nexrade.api.ondoperps import OndoperpsFutureApi
from nexrade.api.ondoperps.v1 import future as api_mod
from nexrade.sdk.errors import (
    INSUFFICIENT_MARGIN,
    INVALID_SIZE,
    ORDER_NOT_FOUND,
    POST_ONLY_REJECTED,
)
from nexrade.sdk.future import ondoperps as op_mod
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS
from nexrade.utils.redis_cache import NullCache

KEY, SECRET = 'ondoKeyId_KEY123', 'ondoApiSecret_SECRET456'

CONTRACTS = [
    {
        'market': 'BTC-USD.P', 'displayName': 'BTCUSD', 'productType': 'perpetual',
        'contractType': 'linear', 'baseCurrency': 'BTC', 'quoteCurrency': 'USD',
        'disabled': False, 'isClosed': False,
        'lastPrice': '60566', 'baseVolume': '275.8261',
        'quoteVolume': '16705683.5726', 'usdVolume': '16705683.57',
        'bid': '60564', 'ask': '60567', 'high': '61756', 'low': '57160',
        'priceChangePercent': '3.1086142322', 'fundingRate': '-0.0000003',
        'nextFundingRate': '0.0000125', 'nextFundingRateTimestamp': '2100-01-01T00:00:00Z',
    },
    {
        'market': 'AAPL-USD.P', 'displayName': 'AAPLUSD', 'productType': 'perpetual',
        'contractType': 'linear', 'baseCurrency': 'AAPL', 'quoteCurrency': 'USD',
        'disabled': False, 'isClosed': True,  # equity perps report this while live
        'lastPrice': '227.50', 'baseVolume': '12500', 'quoteVolume': '2843750',
        'usdVolume': '2843750', 'bid': '227.40', 'ask': '227.60',
        'high': '230', 'low': '225', 'priceChangePercent': '1.12',
        'fundingRate': '0.0000125',
    },
    {
        'market': 'DELISTED-USD.P', 'baseCurrency': 'DELISTED', 'disabled': True,
        'isClosed': True, 'lastPrice': '1', 'bid': '1', 'ask': '1',
    },
]

MARKETS = {
    'success': True,
    'result': {
        'perps': {'tradingPairs': [
            {
                'market': 'BTC-USD.P', 'pair': {'base': 'BTC', 'quote': 'USD'},
                'baseIncrement': '0.0001', 'quoteIncrement': '1',
                'tradingState': 'TRADING',
                'marginInfo': [{'maxLeverage': '40', 'maintenanceMarginRate': '0.0125'}],
                'defaultLeverage': '40', 'maxPositionBaseSize': '13',
            },
            {
                'market': 'AAPL-USD.P', 'pair': {'base': 'AAPL', 'quote': 'USD'},
                'baseIncrement': '0.01', 'quoteIncrement': '0.01',
                'tradingState': 'TRADING',
                'marginInfo': [{'maxLeverage': '5'}],
                'maxPositionBaseSize': '1700',
            },
            {
                'market': 'OFF-USD.P', 'baseIncrement': '0.01',
                'quoteIncrement': '0.01', 'tradingState': 'HALTED',
                'marginInfo': [{'maxLeverage': '5'}],
            },
        ]},
    },
}

BOOK = {
    'success': True,
    'result': {
        'market': 'BTC-USD.P',
        'bids': [['60564', '0.0165'], ['60561', '0.0494'], ['60560', '0.1355']],
        'asks': [['60572', '0.2524'], ['60573', '0.0494'], ['60575', '0.2903']],
    },
}

TRADES = {
    'success': True,
    'result': [
        {
            'market': 'BTC-USD.P', 'price': '60572', 'size': '0.0049',
            'cost': '296.8028', 'aggressor_side': 'sell',
            'time': '2026-11-26T08:09:50.115965234Z', 'id': 't1',
        },
        {
            'market': 'BTC-USD.P', 'price': '60567', 'size': '0.0009',
            'cost': '54.5103', 'aggressor_side': 'buy',
            'time': '2026-11-26T08:09:47.871958745Z', 'id': 't2',
        },
    ],
}

CANDLES = {
    'success': True,
    'result': [
        {
            'startTime': '2026-11-26T09:00:00Z', 'open': '228', 'high': '230',
            'low': '227', 'close': '229', 'volume': '12.5',
        },
        {
            'startTime': '2026-11-26T08:00:00.123456789Z', 'open': '226.8',
            'high': '228.1', 'low': '226.5', 'close': '227.5', 'volume': '10',
        },
    ],
}


class FakeApi:
    """Records calls and returns canned venue-shaped payloads."""

    def __init__(self, **overrides):
        self.calls = []
        self.contracts = overrides.get('contracts', CONTRACTS)
        self.markets = overrides.get('markets', MARKETS)
        self.book = overrides.get('book', BOOK)
        self.trades = overrides.get('trades', TRADES)
        self.candles = overrides.get('candles', CANDLES)
        self.balance = overrides.get('balance', {
            'success': True, 'result': {
                'walletBalance': '1000.00', 'availableMargin': '900.00',
                'leverage': '5',
            },
        })
        self.positions = overrides.get('positions', {
            'success': True, 'result': [{
                'market': 'BTC-USD.P', 'direction': 'long',
                'netQuantity': '0.01', 'averageEntryPrice': '60000',
            }],
        })
        self.orders = overrides.get('orders', {'success': True, 'result': []})
        self.order = overrides.get('order', {'success': True, 'result': {
            'orderId': 'oid-1', 'side': 'buy', 'price': '60000',
            'size': '0.01', 'market': 'BTC-USD.P', 'status': 'open',
            'reduceOnly': False, 'type': 'limit',
        }})
        self.place_ack = overrides.get('place_ack', {'success': True, 'result': {
            'orderId': 'oid-1', 'clientOrderId': 'cid-1', 'status': 'open',
        }})
        self.cancel_ack = overrides.get('cancel_ack', {'success': True})

    def _record(self, name, params):
        self.calls.append((name, dict(params or {})))

    def get_contracts(self, params):
        self._record('get_contracts', params)
        return {'success': True, 'result': self.contracts}

    def get_markets(self, params):
        self._record('get_markets', params)
        return self.markets

    def get_depth(self, params):
        self._record('get_depth', params)
        return self.book

    def get_trades(self, params):
        self._record('get_trades', params)
        return self.trades

    def get_candles(self, params):
        self._record('get_candles', params)
        return self.candles

    def get_funding_rate(self, params):
        self._record('get_funding_rate', params)
        return {'success': True, 'result': {'market': params['market'],
                                            'rate': '0.0000125'}}

    def get_balance(self, params):
        self._record('get_balance', params)
        return self.balance

    def get_positions(self, params):
        self._record('get_positions', params)
        return self.positions

    def get_orders(self, params):
        self._record('get_orders', params)
        return self.orders

    def get_order(self, params):
        self._record('get_order', params)
        return self.order

    def place_order(self, params):
        self._record('place_order', params)
        return self.place_ack

    def cancel_order(self, params):
        self._record('cancel_order', params)
        return self.cancel_ack

    def cancel_orders(self, params):
        self._record('cancel_orders', params)
        return self.cancel_ack

    def cancel_all_orders(self, params):
        self._record('cancel_all_orders', params)
        return self.cancel_ack


def make_sdk(api=None, **overrides):
    cfg = {'enable_cache': False, 'is_show_error': False, 'timeout': 1,
           'error_waiting': 0, 'debug': True}
    cfg.update(overrides)
    sdk = op_mod.OndoperpsFutureSdk(cfg)
    fake = api or FakeApi()
    sdk.session_unauth = fake
    sdk.session_auth = fake
    return sdk, fake


# ── registration / venue flags ───────────────────────────────────────────

def test_registry_entry_and_lazy_public_api():
    from nexrade.sdk.future.nexrade import _REGISTRY
    assert _REGISTRY['ondoperps'] == (
        'nexrade.sdk.future.ondoperps', 'OndoperpsFutureSdk')
    assert nexrade.ondoperps_future is op_mod.OndoperpsFutureSdk
    assert nexrade.future_exchange('ondoperps', {'enable_cache': False}).exchange \
        == 'ondoperps'


def test_all_required_futures_methods_present():
    from nexrade.sdk.base_future import BaseFuture
    missing = [m for m in BaseFuture.REQUIRED_METHODS
               if not callable(getattr(op_mod.OndoperpsFutureSdk, m, None))]
    assert missing == []
    assert callable(op_mod.OndoperpsFutureSdk.cancel_order)


def test_venue_flags_and_cache_namespace():
    sdk, _ = make_sdk()
    assert sdk._cache_key() == 'ondoperps-FUTURE'
    assert sdk.EXCHANGE_INFO['exchange'] == 'ondoperps'
    assert sdk.EXCHANGE_INFO['type'] == 'CEX'
    assert sdk.EXCHANGE_INFO['supports_hedge'] == 'false'
    assert sdk.EXCHANGE_INFO['supports_testnet'] == 'true'
    assert sdk.is_hedge_mode is False


def test_api_hosts_prefixes_and_testnet():
    assert OndoperpsFutureApi.MAINNET_URL == 'https://api.ondoperps.xyz'
    assert OndoperpsFutureApi.TESTNET_URL == 'https://api.ondoperps-sandbox.xyz'
    raw = OndoperpsFutureApi('KEY123', 'SECRET456')
    assert raw.key_id == KEY and raw.api_secret == SECRET
    prefixed = OndoperpsFutureApi(KEY, SECRET)
    assert prefixed.key_id == KEY and prefixed.api_secret == SECRET
    sdk = op_mod.OndoperpsFutureSdk(
        {'enable_cache': False, 'is_show_error': False, 'testnet': True})
    assert sdk.session_unauth.base_url.endswith('ondoperps-sandbox.xyz')
    assert sdk.session_auth.base_url.endswith('ondoperps-sandbox.xyz')


def test_is_success_envelope():
    sdk, _ = make_sdk()
    assert sdk.is_success({'success': True, 'result': []}) is True
    assert sdk.is_success({'s': 'ok', 'symbol': []}) is True
    assert sdk.is_success({'success': False, 'error_code': 'auth_missing'}) is False
    assert sdk.is_success({'msg': 'failed'}) is False
    assert sdk.is_success(None) is False


def test_unsupported_routes_are_sentinels():
    sdk, _ = make_sdk()
    assert 'set_leverage' in sdk.EXCHANGE_INFO['unsupported_methods']
    assert 'get_historical_position' in sdk.EXCHANGE_INFO['unsupported_methods']
    assert sdk.set_leverage('BTCUSDT', 5) == sdk.skip_message
    assert sdk.get_historical_position('BTCUSDT') == sdk.skip_message
    assert sdk.last_error_class == 'NotSupported'


# ── signing (the documented pre-image, offline) ──────────────────────────

class _Response:
    status_code = 200
    text = '{"success":true}'

    def json(self):
        return {'success': True}


class _StubSession:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, data=None, **kwargs):
        self.calls.append((method, url, dict(headers or {}), data))
        return _Response()


@pytest.mark.parametrize('method,params,expected_query,expected_body', [
    ('GET', {'market': 'AAPL-USD.P', 'limit': 1000},
     '?market=AAPL-USD.P&limit=1000', ''),
    ('GET', {}, '', ''),
    ('DELETE', {'orderIDs': 'a,b'}, '?orderIDs=a%2Cb', ''),
    ('POST', {'market': 'BTC-USD.P', 'side': 'buy', 'size': '0.01'},
     '', '{"market":"BTC-USD.P","side":"buy","size":"0.01"}'),
])
def test_signature_preimage_includes_query_and_exact_body(
        monkeypatch, method, params, expected_query, expected_body):
    monkeypatch.setattr(api_mod.time, 'time', lambda: 1770000000.123)
    api = OndoperpsFutureApi('KEY123', 'SECRET456')
    stub = _StubSession()
    api.session = stub
    path = '/v1/perps/orders'

    api.sign_request(method, path, params)

    sent_method, url, headers, data = stub.calls[0]
    assert sent_method == method
    assert url == api.MAINNET_URL + path + expected_query
    assert headers['ONDO-KEY-ID'] == KEY
    assert headers['ONDO-TIMESTAMP'] == '1770000000123'
    body = data.decode() if isinstance(data, bytes) else (data or '')
    assert body == expected_body
    expected = hmac.new(
        SECRET.encode(),
        ('1770000000123' + method + path + expected_query
         + expected_body).encode(), hashlib.sha256).hexdigest()
    assert headers['ONDO-SIGN'] == expected


def test_cancel_by_client_id_keeps_colon_in_signed_path(monkeypatch):
    monkeypatch.setattr(api_mod.time, 'time', lambda: 1770000000.0)
    api = OndoperpsFutureApi('KEY123', 'SECRET456')
    stub = _StubSession()
    api.session = stub

    api.cancel_order({'orderID': 'client:abc123'})

    method, url, headers, data = stub.calls[0]
    path = '/v1/perps/orders/client:abc123'
    assert url == api.MAINNET_URL + path
    assert headers['ONDO-SIGN'] == hmac.new(
        SECRET.encode(), ('1770000000000DELETE' + path).encode(),
        hashlib.sha256).hexdigest()


def test_order_endpoint_methods_reject_missing_id():
    api = OndoperpsFutureApi('KEY123', 'SECRET456')
    assert 'error' in api.get_order({})
    assert 'error' in api.cancel_order({})


# ── symbols ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('symbol,expected', [
    ('BTCUSDT', 'BTC-USD.P'),
    ('BTCUSD', 'BTC-USD.P'),
    ('btc_usdt', 'BTC-USD.P'),
    ('BTC', 'BTC-USD.P'),
    ('BTC-USD.P', 'BTC-USD.P'),
    ('BTCUSD.P', 'BTC-USD.P'),
    ('AAPL-USD.P', 'AAPL-USD.P'),
])
def test_reformat_symbol(symbol, expected):
    sdk, _ = make_sdk()
    assert sdk.reformat_symbol(symbol) == expected


def test_unified_symbol_for_cross_venue_fans():
    sdk, _ = make_sdk()
    assert sdk._unified_symbol('AAPL-USD.P') == 'AAPLUSDT'
    assert sdk._unified_symbol('BTCUSD.P') == 'BTCUSDT'
    assert sdk._unified_symbol('BTCUSDT') == 'BTCUSDT'


# ── market data normalization ────────────────────────────────────────────

def test_best_price_from_depth_and_crossed_book_guard():
    sdk, fake = make_sdk()
    assert sdk.get_price('BTCUSDT') == 60572
    assert sdk.get_price('BTCUSDT', is_ask=False) == 60564
    assert fake.calls[-1][1] == {'market': 'BTC-USD.P', 'depth': 1}
    sdk, fake = make_sdk(api=FakeApi(book={'success': True, 'result': {
        'bids': [['100', '1']], 'asks': [['99', '1']]}}))
    assert sdk.get_price('BTCUSDT') == 0


def test_orderbook_normalize_sorts_and_caps_depth():
    sdk, fake = make_sdk()
    book = sdk.get_orderbook_normalize('BTCUSDT', limit=2)
    assert fake.calls[-1][1]['depth'] == 2
    assert book['bids'] == [[60564, 0.0165], [60561, 0.0494]]
    assert book['asks'] == [[60572, 0.2524], [60573, 0.0494]]
    assert all(isinstance(level[0], float) and isinstance(level[1], float)
               for side in book.values() for level in side)
    sdk.get_orderbook_normalize('BTCUSDT', limit=500)
    assert fake.calls[-1][1]['depth'] == 100


def test_trades_normalize_aggressor_and_ns_timestamp():
    sdk, _ = make_sdk()
    rows = sdk.get_market_trades_normalize('BTCUSDT')
    assert len(rows) == 2
    assert rows[0] == {'price': 60572.0, 'quantity': 0.0049,
                       'timestamp': op_mod._iso_to_ms(
                           '2026-11-26T08:09:50.115965234Z'),
                       'is_buyer_maker': True}
    assert rows[1]['is_buyer_maker'] is False
    assert rows[0]['timestamp'] > rows[1]['timestamp']


def test_iso_to_ms_handles_seconds_and_nanoseconds():
    assert op_mod._iso_to_ms(1770000000) == 1770000000000
    assert op_mod._iso_to_ms(1770000000123) == 1770000000123
    assert op_mod._iso_to_ms('2026-11-26T08:00:00.123456789Z') == \
        op_mod._iso_to_ms('2026-11-26T08:00:00.123456Z')
    assert op_mod._iso_to_ms(None) == 0


def test_kline_normalize_resolution_seconds_and_ascending_output():
    sdk, fake = make_sdk()
    start = int(datetime.fromisoformat('2026-11-26T08:00:00+00:00').timestamp())
    end = start + 7200
    rows = sdk.get_kline_normalize('BTCUSDT', '1h', start, end, limit=10)
    assert fake.calls[-1][1] == {
        'market': 'BTC-USD.P', 'resolution': '60', 'from': start, 'to': end,
    }
    assert len(rows) == 2
    assert rows[0][0] < rows[1][0]
    assert rows[0][0] == op_mod._iso_to_ms(
        '2026-11-26T08:00:00.123456789Z')
    assert rows[0][1:6] == [226.8, 228.1, 226.5, 227.5, 10.0]
    assert rows[0][6:] == [0.0, 0]
    assert all(len(row) == 8 for row in rows)


def test_kline_timeframe_map_and_default_window():
    sdk, fake = make_sdk()
    assert sdk.get_kline_normalize('BTCUSDT', '7m') == sdk.error_message
    sdk.get_kline_normalize('BTCUSDT', '4h', limit=3)
    params = fake.calls[-1][1]
    assert params['resolution'] == '240'
    assert params['to'] - params['from'] == op_mod._TF_SECONDS['4h'] * 3


def test_tickers_normalize_unified_schema_and_disabled_filter():
    sdk, _ = make_sdk()
    rows = sdk.get_tickers_normalize()
    assert len(rows) == 2
    btc = next(r for r in rows if r['symbol'] == 'BTCUSDT')
    aapl = next(r for r in rows if r['symbol'] == 'AAPLUSDT')
    assert set(btc) == set(_UNIFIED_TICKER_KEYS) | {'funding_rate', 'next_funding_time'}
    assert btc['funding_rate'] == 0.0000125
    assert btc['next_funding_time'] == 4102444800000
    # A previous rate without an upcoming settlement must not add any fields.
    assert set(aapl) == set(_UNIFIED_TICKER_KEYS)
    assert btc['lastPrice'] == 60566
    assert btc['bidPrice'] == 60564 and btc['askPrice'] == 60567
    assert btc['volume'] == 275.8261
    assert btc['quoteVolume'] == 16705683.5726
    assert btc['priceChangePercent'] == 3.1086142322
    assert {r['symbol'] for r in rows} == {'BTCUSDT', 'AAPLUSDT'}


def test_funding_rate():
    sdk, fake = make_sdk()
    assert sdk.get_funding_rate('btc_usdt') == 0.0000125
    assert fake.calls[-1][1] == {'market': 'BTC-USD.P'}


# ── precision ────────────────────────────────────────────────────────────

def test_precision_map_from_markets_increments():
    sdk, _ = make_sdk()
    full = sdk.get_precision()
    assert set(full) == {'BTCUSDT', 'AAPLUSDT'}  # HALTED market filtered
    btc = full['BTCUSDT']
    assert btc['pricePrecision'] == 0 and btc['qtyPrecision'] == 4
    assert btc['minStepPrice'] == 1.0 and btc['minStepQty'] == 0.0001
    assert btc['sizeMultiplier'] == 0.0001
    assert btc['maxLever'] == 40 and btc['minLever'] == 1
    assert btc['maxtradingQty'] == 13.0
    assert btc['mintradeUSDT'] == 0.0
    assert btc['nativeSymbol'] == 'BTC-USD.P'


@pytest.mark.parametrize('symbol', ['BTCUSDT', 'btc_usdt', 'BTCUSD', 'BTC-USD.P'])
def test_precision_single_symbol_accepts_every_form(symbol):
    sdk, _ = make_sdk()
    assert sdk.get_precision(symbol)['BTCUSDT']['qtyPrecision'] == 4
    assert sdk.get_precision('UNKNOWNUSDT') == {}


def test_precision_unknown_falls_back_to_cache():
    class Cache(NullCache):
        def get_data(self, *args):
            if args[2] == 'UNKNOWNUSDT':
                assert args[1] == 'ondoperps-FUTURE'
            return ({'value': {'pricePrecision': 2}, 'timestamp': datetime.now()}
                    if args[2] == 'UNKNOWNUSDT' else None)

    sdk, _ = make_sdk()
    sdk.redis_cache = Cache()
    assert sdk.get_precision('UNKNOWNUSDT') == {'UNKNOWNUSDT': {
        'pricePrecision': 2}}


def test_symbol_details_sourced_from_markets_not_contracts():
    sdk, fake = make_sdk()
    details = sdk.get_symbol_details()
    assert details['result']['perps']['tradingPairs']
    assert fake.calls[-1][0] == 'get_markets'


# ── account / orders ─────────────────────────────────────────────────────

def test_wallet_and_positions():
    sdk, fake = make_sdk()
    assert sdk.get_account_wallet()['result']['walletBalance'] == '1000.00'
    assert fake.calls[-1][0] == 'get_balance'
    assert sdk.my_position()['result'][0]['direction'] == 'long'
    assert fake.calls[-1][0] == 'get_positions'


def test_cache_keys_never_leak_api_key():
    sdk, _ = make_sdk(api_key='SECRET-KEY-123')
    seen = []

    class SpyCache(NullCache):
        def get_data(self, *args, **kwargs):
            seen.append(args)
            return None

        def save_data(self, *args, **kwargs):
            seen.append(args)
            return True

    sdk.redis_cache = SpyCache()
    sdk.get_account_wallet(0)
    sdk.my_position(0)
    sdk.get_pending_orders('BTCUSDT', 0)
    sdk.get_order('BTCUSDT', orderId='oid-1', delay=0)
    assert seen
    for args in seen:
        assert 'SECRET-KEY-123' not in str(args)


def test_place_order_limit_market_and_reduce_mapping():
    sdk, fake = make_sdk()
    ack = sdk.place_order('BTCUSDT', 0.01, 60000, 'Buy', False)
    assert ack['result']['orderId'] == 'oid-1'
    limit = fake.calls[-1][1]
    assert limit['market'] == 'BTC-USD.P'
    assert limit['side'] == 'buy' and limit['size'] == '0.01'
    assert limit['price'] == '60000' and limit['type'] == 'limit'
    assert limit['timeInForce'] == 'GTC' and limit['postOnly'] is True
    assert 'reduceOnly' not in limit
    assert len(limit['clientOrderId']) <= 64

    sdk.place_order('BTCUSDT', 0.01, 60000, 'Sell', True,
                    force='ioc', orderType='market', clientOid='cid')
    market = fake.calls[-1][1]
    assert market['type'] == 'market' and market['side'] == 'sell'
    assert market['reduceOnly'] is True and market['clientOrderId'] == 'cid'
    assert 'price' not in market and 'timeInForce' not in market
    assert 'postOnly' not in market


def test_order_get_cancel_and_cancel_all_wire_shapes():
    sdk, fake = make_sdk()
    sdk.get_order('BTCUSDT', clientOid='abc')
    assert fake.calls[-1] == ('get_order', {'orderID': 'client:abc'})
    sdk.get_order('BTCUSDT', orderId='oid-1')
    assert fake.calls[-1] == ('get_order', {'orderID': 'oid-1'})
    sdk.cancel_order('BTCUSDT', orderId='oid-2')
    assert fake.calls[-1] == ('cancel_order', {'orderID': 'oid-2'})
    sdk.cancel_orders('BTCUSDT')
    assert fake.calls[-1] == ('cancel_orders', {'market': 'BTC-USD.P'})
    sdk.cancel_all_orders()
    assert fake.calls[-1] == ('cancel_all_orders', {})


def test_pending_orders_query():
    sdk, fake = make_sdk()
    sdk.get_pending_orders('BTCUSDT', 0)
    assert fake.calls[-1][1] == {
        'market': 'BTC-USD.P', 'status': 'open', 'limit': 1000}


def test_modify_order_emulates_cancel_and_replace():
    sdk, fake = make_sdk()
    result = sdk.modify_order('BTCUSDT', '60100', '0.02', orderId='oid-1')
    assert result['result']['orderId'] == 'oid-1'
    assert [c[0] for c in fake.calls[-3:]] == [
        'get_order', 'cancel_order', 'place_order']
    assert fake.calls[-1][1]['price'] == '60100'
    assert fake.calls[-1][1]['size'] == '0.02'


def test_cancel_side_orders_filters_side_reduce_and_price():
    orders = {'success': True, 'result': [
        {'orderId': 'keep-1', 'market': 'BTC-USD.P', 'side': 'buy',
         'price': '60000', 'reduceOnly': False},
        {'orderId': 'skip-1', 'market': 'BTC-USD.P', 'side': 'sell',
         'price': '60000', 'reduceOnly': False},
        {'orderId': 'skip-2', 'market': 'AAPL-USD.P', 'side': 'buy',
         'price': '60000', 'reduceOnly': False},
        {'orderId': 'skip-3', 'market': 'BTC-USD.P', 'side': 'buy',
         'price': '60100', 'reduceOnly': False},
    ]}
    sdk, fake = make_sdk(api=FakeApi(orders=orders))
    sdk.cancel_side_orders('BTCUSDT', side='BUY', skip_price=60100)
    cancelled = [p['orderID'] for n, p in fake.calls if n == 'cancel_order']
    assert cancelled == ['keep-1']


# ── error taxonomy ───────────────────────────────────────────────────────

@pytest.mark.parametrize('code,expected_class', [
    ('post_only_has_match', POST_ONLY_REJECTED),
    ('insufficient_balance', 'InsufficientFunds'),
    ('insufficient_margin', INSUFFICIENT_MARGIN),
    ('order_already_canceled', ORDER_NOT_FOUND),
])
def test_known_error_codes_skip(code, expected_class):
    sdk, fake = make_sdk()
    fake.place_ack = {'success': False, 'error': 'rejected', 'error_code': code}
    assert sdk.place_order('BTCUSDT', 1, 100, 'buy', False) == sdk.skip_message
    assert sdk.last_error_class == expected_class


def test_invalid_size_skip_and_rate_limit_retry():
    sdk, fake = make_sdk()
    fake.place_ack = {'success': False, 'error': 'bad size',
                      'error_code': 'invalid_order_size'}
    assert sdk.place_order('BTCUSDT', 0, 100, 'buy', False) == sdk.skip_message
    assert sdk.last_error_class == INVALID_SIZE
    fake.place_ack = {'success': False, 'error': 'slow down',
                      'error_code': 'too_many_requests'}
    assert sdk.place_order('BTCUSDT', 1, 100, 'buy', False) == sdk.error_message
    assert sdk.last_error_class == ''


def test_data_sentinels_win_over_skip_on_error():
    sdk, fake = make_sdk()
    fake.book = {'success': False, 'error': 'invalid_market',
                 'error_code': 'invalid_market'}
    assert sdk.get_price('BTCUSDT') == 0
    assert sdk.last_error_class == ''


def test_caller_exceptions_are_merged_not_replaced():
    sdk, _ = make_sdk(exceptions={'my_custom_error': ('Custom', 'TradeError')})
    assert 'post_only_has_match' in sdk.EXCHANGE_INFO['exceptions']
    assert 'my_custom_error' in sdk.EXCHANGE_INFO['exceptions']


def test_vendor_error_envelope_reports_json_wire_shape():
    # A representative sample of the documented error envelope — assert the
    # strings the taxonomy keys off actually appear in the raw reply.
    err = {'success': False, 'error': 'description', 'error_code': 'invalid_market'}
    assert not json.loads(json.dumps(err))['success']
    assert err['error_code'] in op_mod.EXCHANGE_INFO['exceptions']


# ── standard convenience surface ─────────────────────────────────────────

def test_bid_ask_uses_the_repo_tuple_order():
    sdk, _ = make_sdk()
    assert sdk.get_bid_ask('BTCUSDT') == (60564.0, 60572.0)


def test_balance_leverage_and_funding_normalize():
    sdk, _ = make_sdk()
    assert sdk.get_balance() == (1000.0, 900.0)
    assert sdk.get_leverage('BTCUSDT') == 5.0
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0000125, 'next_funding_time': 4102444800000, 'mark_price': 0.0,
    }


def test_position_normalize_signs_short_and_unifies_the_symbol():
    sdk, _ = make_sdk(api=FakeApi(positions={'success': True, 'result': [{
        'market': 'BTC-USD.P', 'direction': 'short',
        'netQuantity': '0.02', 'averageEntryPrice': '61000',
    }]}))
    rows = sdk.my_position_normalize()
    assert len(rows) == 1
    assert rows[0]['symbol'] == 'BTCUSDT'
    assert rows[0]['side'] == 'short'
    assert rows[0]['contracts'] == pytest.approx(0.02)


def test_order_normalize_preserves_client_id_and_status():
    sdk, fake = make_sdk()
    out = sdk.order_normalize(fake.order)
    assert out['orderId'] == 'oid-1'
    assert out['status'] == 'open'
    assert sdk.order_normalize({'result': {}}) is None
