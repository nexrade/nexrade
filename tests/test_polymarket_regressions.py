"""Offline regressions for the Polymarket Perps futures SDK.

Polymarket Perps is a pUSD-margined, off-chain-matched perp venue on Polygon
that lives at a *different* host from the prediction-market CLOB. What makes a
naive port wrong here:

* orders address a NUMERIC ``iid``, never a symbol;
* nothing but the account holder's proxy credential is needed to read, but
  every write carries an EIP-712 signature over
  ``keccak256(msgpack(compact_op))`` — MessagePack, not JSON;
* the compact form is an ARRAY that is not the JSON body;
* ``/v1/info/tickers`` has no bid/ask — top of book comes from
  ``/v1/info/bbo``;
* book depth is whitelisted to {10, 100, 500, 1000};
* kline intervals exclude 3m/2h/8h/3d/1M but include 1s and 6h.

All assertions are offline.
"""

from __future__ import annotations

import re

import pytest

import nexrade
from nexrade.api.polymarket.v1 import future as api_mod
from nexrade.sdk.errors import (
    INSUFFICIENT_MARGIN,
    INVALID_PRICE,
    INVALID_SIZE,
    ORDER_NOT_FOUND,
    POST_ONLY_REJECTED,
)
from nexrade.sdk.future import polymarket as pm_mod

INSTRUMENTS = [
    {'instrument_id': 6, 'symbol': 'BTC-USD', 'display_symbol': 'BTCUSD',
     'base_asset': 'BTC', 'quote_asset': 'pUSD', 'instrument_type': 'perpetual',
     'category': 'crypto', 'isolated_only': False, 'close_only': False,
     'quantity_decimals': 5, 'price_decimals': 1, 'min_notional': '10',
     'max_leverage': 50, 'risk_tiers': [{'lower_bound': '0', 'max_leverage': 50}]},
    {'instrument_id': 7, 'symbol': 'ETH-USD', 'display_symbol': 'ETHUSD',
     'base_asset': 'ETH', 'quote_asset': 'pUSD', 'instrument_type': 'perpetual',
     'category': 'crypto', 'isolated_only': True, 'close_only': False,
     'quantity_decimals': 4, 'price_decimals': 2, 'min_notional': '10',
     'max_leverage': 25, 'risk_tiers': [{'lower_bound': '0', 'max_leverage': 25}]},
]

TICKERS = [
    {'instrument_id': 6, 'symbol': 'BTC-USD', 'last_price': '64000',
     'mark_price': '64010', 'mid_price': '64005', 'index_price': '64000',
     'funding_rate': '0.00001', 'timestamp': 1_790_000_000_000},
    {'instrument_id': 7, 'symbol': 'ETH-USD', 'last_price': '3000',
     'mark_price': '3001', 'mid_price': '3000.5', 'index_price': '3000',
     'funding_rate': '0.00002', 'timestamp': 1_790_000_000_000},
]

BBO = [
    {'instrument_id': 6, 'bid_price': '63999', 'bid_quantity': '1.5',
     'ask_price': '64001', 'ask_quantity': '2.5'},
    {'instrument_id': 7, 'bid_price': '2999', 'bid_quantity': '3',
     'ask_price': '3002', 'ask_quantity': '4'},
]

#: 24h stats — quote volume, 24h open and the day's hourly bars.
STATISTICS = [
    {'instrument_id': 6, 'symbol': 'BTC-USD', 'volume': '640000',
     'open_price': '63000',
     'klines': [[1, '63000', '64500', '62000', '64000', '2', 10],
                [2, '64000', '65000', '63500', '64000', '3', 20]]},
    {'instrument_id': 7, 'symbol': 'ETH-USD', 'volume': '30000',
     'open_price': '3100',
     'klines': [[1, '3100', '3150', '2990', '3000', '5', 10]]},
]


class FakeApi:
    """Stand-in for the REST client — records calls, returns canned data."""

    def __init__(self, *, instruments=None, tickers=None, bbo=None, stats=None,
                 book=None, candles=None, orders=None, open_orders=None,
                 place_ack=None, bbo_fails=False, stats_fails=False):
        self.instruments = INSTRUMENTS if instruments is None else instruments
        self.tickers = TICKERS if tickers is None else tickers
        self.bbo = BBO if bbo is None else bbo
        self.stats = STATISTICS if stats is None else stats
        self.book = book if book is not None else {
            'bids': [['63999', '1.5'], ['63998', '2']],
            'asks': [['64001', '2.5'], ['64002', '1']],
        }
        self.candles = candles or []
        self.orders = orders or []
        self.open_orders = open_orders or []
        self.place_ack = place_ack
        self.bbo_fails = bbo_fails
        self.stats_fails = stats_fails
        self.calls = []
        # Credential state read by SDK._ensure_credentials().
        self.proxy_address = '0xproxy'
        self.proxy_secret = 'secret'
        self.proxy_key = '0xkey'

    # market data -------------------------------------------------------
    def get_instruments(self, params):
        self.calls.append(('get_instruments', dict(params)))
        return self.instruments

    def get_tickers(self, params):
        self.calls.append(('get_tickers', dict(params)))
        return self.tickers

    def get_bbo(self, params=None):
        self.calls.append(('get_bbo', dict(params or {})))
        if self.bbo_fails:
            raise RuntimeError('bbo down')
        return self.bbo

    def get_statistics(self, params=None):
        self.calls.append(('get_statistics', dict(params or {})))
        if self.stats_fails:
            raise RuntimeError('statistics down')
        return self.stats

    def get_orderbook(self, params):
        self.calls.append(('get_orderbook', dict(params)))
        return self.book

    def get_kline(self, params):
        self.calls.append(('get_kline', dict(params)))
        return self.candles

    def get_trades(self, params):
        self.calls.append(('get_trades', dict(params)))
        return {'data': []}

    # account reads ------------------------------------------------------
    def get_portfolio(self, params=None):
        self.calls.append(('get_portfolio', dict(params or {})))
        return {
            'margin': {'total_account_value': '1234.5',
                       'available_order_margin': '1000.25',
                       'total_initial_margin': '234.25',
                       'total_maintenance_margin': '50',
                       'total_position_value': '5000'},
            'positions': [{'instrument_id': 6, 'symbol': 'BTC-USD',
                           'size': '0.5', 'entry_price': '63000',
                           'leverage': '10', 'cross': True,
                           'unrealized_pnl': '500',
                           'liquidation_price': '58000',
                           'position_value': '32000'}],
            'withdrawable': '1000.25', 'in_liquidation': False,
            'fee_tier': 1, 'timestamp': 1_790_000_000_000,
        }

    def get_open_orders(self, params=None):
        self.calls.append(('get_open_orders', dict(params or {})))
        return self.open_orders

    def get_orders(self, params=None):
        self.calls.append(('get_orders', dict(params or {})))
        return self.orders

    def get_fills(self, params=None):
        self.calls.append(('get_fills', dict(params or {})))
        return {'data': []}

    # writes -------------------------------------------------------------
    def sign_op(self, op, exp=None):
        """Record the op and return the wire body the SDK should POST."""
        self.calls.append(('sign_op', op))
        body = {'op': op, 'sig': 'deadbeef', 'salt': 1, 'ts': 2}
        if exp:
            body['exp'] = exp
        return body

    def place_order(self, body):
        self.calls.append(('place_order', body.get('op')))
        if self.place_ack is not None:
            return self.place_ack
        return [{'status': 'ok', 'oid': 4242, 'coid': body['op']['args'][0]['c']}]

    def cancel_order(self, body):
        self.calls.append(('cancel_order', body.get('op')))
        return [{'status': 'ok', 'oid': 4242}]

    def cancel_orders_by_coid(self, body):
        self.calls.append(('cancel_orders_by_coid', body.get('op')))
        return [{'status': 'ok', 'coid': 'abc'}]

    def cancel_all_orders(self, body):
        self.calls.append(('cancel_all_orders', body.get('op')))
        return {'status': 'ok'}

    def modify_order(self, body):
        self.calls.append(('modify_order', body.get('op')))
        return [{'status': 'ok', 'oid': 4242}]

    def modify_order_by_coid(self, body):
        self.calls.append(('modify_order_by_coid', body.get('op')))
        return [{'status': 'ok'}]

    def set_leverage(self, body):
        self.calls.append(('set_leverage', body.get('op')))
        return {'status': 'ok', 'instrument_id': 6, 'leverage': 5, 'cross': True}

    def last(self, name):
        for call in reversed(self.calls):
            if call[0] == name:
                return call[1]
        return None


def make_sdk(**overrides):
    cfg = {'enable_cache': False, 'is_show_error': False, 'timeout': 1}
    cfg.update(overrides)
    sdk = pm_mod.PolymarketFutureSdk(cfg)
    fake = FakeApi()
    sdk.session_unauth = fake
    sdk.session_auth = fake
    return sdk, fake


# ── registration / flags ─────────────────────────────────────────────────

def test_registry_entry():
    from nexrade.sdk.future.nexrade import _REGISTRY
    assert _REGISTRY['polymarket'] == (
        'nexrade.sdk.future.polymarket', 'PolymarketFutureSdk')


def test_lazy_public_api():
    assert nexrade.PolymarketFuture is pm_mod.PolymarketFutureSdk
    assert nexrade.polymarket_future is pm_mod.PolymarketFutureSdk
    assert nexrade.future_exchange(
        'polymarket', {'enable_cache': False}).exchange == 'polymarket'


def test_cache_key_is_namespaced():
    sdk, _ = make_sdk()
    assert sdk._cache_key() == 'polymarket-FUTURE'


def test_venue_flags():
    sdk, _ = make_sdk()
    assert sdk.EXCHANGE_INFO['type'] == 'DEX'
    assert sdk.EXCHANGE_INFO['exchange'] == 'polymarket'
    assert sdk.EXCHANGE_INFO['supports_hedge'] == 'false'
    assert sdk.EXCHANGE_INFO['supports_testnet'] == 'false'
    # One position per instrument — hedge mode is not a venue concept.
    assert sdk.is_hedge_mode is False


def test_api_hosts_are_the_perps_venue():
    assert api_mod.PolymarketFutureApi.MAINNET_URL == \
        'https://api.perpetuals.polymarket.com'
    # No testnet host exists; the flag is a no-op rather than a wrong host.
    assert api_mod.PolymarketFutureApi.TESTNET_URL == \
        api_mod.PolymarketFutureApi.MAINNET_URL


# ── symbols ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('raw,expected', [
    ('BTCUSDT', 'BTC-USD'), ('btcusdt', 'BTC-USD'), ('BTCUSD', 'BTC-USD'),
    ('BTC_USD', 'BTC-USD'), ('BTC-USD', 'BTC-USD'), ('btc-usd', 'BTC-USD'),
])
def test_reformat_symbol_maps_to_the_venue_form(raw, expected):
    sdk, _ = make_sdk()
    assert sdk.reformat_symbol(raw) == expected


def test_symbol_key_collapses_every_spelling():
    sdk, _ = make_sdk()
    for spelling in ('BTC-USD', 'BTCUSD', 'btcusdt', 'BTC_USD'):
        assert sdk._symbol_key(spelling) == 'BTCUSD'


def test_instrument_ids_resolve_from_the_instrument_table():
    sdk, fake = make_sdk()
    for spelling in ('BTC-USD', 'BTCUSD', 'btcusdt'):
        assert sdk._instrument_id(spelling) == 6
    assert sdk._instrument_id('ETH-USD') == 7
    assert fake.last('get_instruments') is not None


def test_unknown_symbol_resolves_to_none():
    sdk, _ = make_sdk()
    assert sdk._instrument_id('NOPE-USD') is None


def test_precision_is_keyed_by_the_separator_free_symbol():
    sdk, _ = make_sdk()
    prec = sdk.get_precision('BTC-USD', -1)
    assert list(prec) == ['BTCUSD']
    entry = prec['BTCUSD']
    assert entry['asset_id'] == 6
    assert entry['pricePrecision'] == 1
    assert entry['qtyPrecision'] == 5
    assert entry['minStepPrice'] == pytest.approx(0.1)
    assert entry['minStepQty'] == pytest.approx(1e-05)
    assert entry['maxLever'] == 50
    assert entry['nativeSymbol'] == 'BTC-USD'

    eth = sdk.get_precision('ETHUSD', -1)['ETHUSD']
    assert eth['isolatedOnly'] is True


def test_unknown_symbol_has_no_precision():
    sdk, _ = make_sdk()
    assert sdk.get_precision('NOPE-USD', -1) == {}


# ── market data ──────────────────────────────────────────────────────────

def test_tickers_merge_the_bulk_bbo_feed():
    """``/v1/info/tickers`` has no bid/ask — the merge supplies them."""
    sdk, fake = make_sdk()
    rows = sdk.get_tickers(-1)
    assert len(rows) == 2
    btc = next(r for r in rows if r['instrument_id'] == 6)
    assert btc['bid_price'] == '63999'
    assert btc['ask_price'] == '64001'
    assert btc['last_price'] == '64000'
    # One bulk BBO call for the whole board, not one per instrument.
    assert len([c for c in fake.calls if c[0] == 'get_bbo']) == 1


def test_tickers_survive_a_dead_bbo_leg():
    """The BBO leg is optional — stats must still come back."""
    sdk, fake = make_sdk()
    fake.bbo_fails = True
    rows = sdk.get_tickers(-1)
    assert len(rows) == 2
    assert 'bid_price' not in rows[0]


def test_tickers_normalize_carries_bid_ask():
    sdk, _ = make_sdk()
    norm = sdk.get_tickers_normalize(-1)
    assert {n['symbol'] for n in norm} == {'BTCUSD', 'ETHUSD'}
    btc = next(n for n in norm if n['symbol'] == 'BTCUSD')
    assert btc['lastPrice'] == 64000.0
    assert btc['bidPrice'] == 63999.0
    assert btc['askPrice'] == 64001.0


def test_tickers_merge_the_daily_statistics_feed():
    """``/v1/info/tickers`` has no 24h OHLC or volume either — one bulk
    ``/v1/info/statistics`` call supplies them."""
    sdk, fake = make_sdk()
    rows = sdk.get_tickers(-1)
    btc = next(r for r in rows if r['instrument_id'] == 6)
    assert btc['open_price'] == 63000.0
    assert btc['high_price'] == 65000.0     # max of the day's bars
    assert btc['low_price'] == 62000.0      # min of the day's bars
    assert btc['volume'] == pytest.approx(5.0)          # base, summed
    assert btc['quote_volume'] == pytest.approx(640000.0)
    assert btc['price_change'] == pytest.approx(1000.0)
    # One bulk call for the whole board.
    assert len([c for c in fake.calls if c[0] == 'get_statistics']) == 1


def test_ticker_board_is_fully_populated():
    """A zero 24h volume would make a volume screen drop the venue."""
    sdk, _ = make_sdk()
    norm = sdk.get_tickers_normalize(-1)
    btc = next(n for n in norm if n['symbol'] == 'BTCUSD')
    assert btc['openPrice'] == 63000.0
    assert btc['highPrice'] == 65000.0
    assert btc['lowPrice'] == 62000.0
    assert btc['volume'] == pytest.approx(5.0)
    assert btc['quoteVolume'] == pytest.approx(640000.0)
    assert btc['priceChange'] == pytest.approx(1000.0)
    assert btc['priceChangePercent'] == pytest.approx(1000 / 63000 * 100)


def test_ticker_board_survives_a_dead_statistics_leg():
    sdk, fake = make_sdk()
    fake.stats_fails = True
    norm = sdk.get_tickers_normalize(-1)
    assert {n['symbol'] for n in norm} == {'BTCUSD', 'ETHUSD'}
    assert all(n['bidPrice'] for n in norm)


def test_ticker_board_survives_both_aux_legs_dying():
    sdk, fake = make_sdk()
    fake.bbo_fails = True
    fake.stats_fails = True
    rows = sdk.get_tickers(-1)
    assert len(rows) == 2
    assert rows[0]['last_price'] == '64000'


def test_price_and_bid_ask_read_the_venue_id():
    sdk, fake = make_sdk()
    assert sdk.get_price('BTCUSDT') == 64001.0          # ask by default
    assert sdk.get_price('BTCUSDT', is_ask=False) == 63999.0
    assert sdk.get_bid_ask('BTC-USD') == (63999.0, 64001.0)
    assert fake.last('get_bbo') == {'instrument_id': 6}


def test_price_is_zero_for_an_unknown_symbol():
    sdk, _ = make_sdk()
    assert sdk.get_price('NOPE-USD') == 0


@pytest.mark.parametrize('requested,expected', [
    (5, 10), (10, 10), (11, 100), (100, 100), (250, 500), (500, 500),
    (1000, 1000), (5000, 1000), (None, 10),
])
def test_book_depth_snaps_to_the_whitelist(requested, expected):
    sdk, _ = make_sdk()
    assert sdk._snap_depth(requested) == expected


def test_orderbook_request_sends_a_whitelisted_depth():
    sdk, fake = make_sdk()
    book = sdk.get_orderbook_normalize('BTC-USD', limit=250)
    assert fake.last('get_orderbook')['depth'] == 500
    assert fake.last('get_orderbook')['instrument_id'] == 6
    assert book['bids'] == [[63999.0, 1.5], [63998.0, 2.0]]
    assert book['asks'] == [[64001.0, 2.5], [64002.0, 1.0]]


def test_timeframes_are_the_live_whitelist():
    """Live-verified: 3m/2h/8h/3d/1M are refused; 1s and 6h exist."""
    assert pm_mod._TIMEFRAME_MAP == {
        '1s': '1s', '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
        '1h': '1h', '4h': '4h', '6h': '6h', '12h': '12h', '1d': '1d',
        '1w': '1w',
    }
    assert set(api_mod.KLINE_INTERVALS) == set(pm_mod._TIMEFRAME_MAP)
    for missing in ('3m', '2h', '8h', '3d', '1M'):
        assert missing not in pm_mod._TIMEFRAME_MAP


@pytest.mark.parametrize('tf', ['3m', '2h', '8h', '3d', '1M'])
def test_unsupported_timeframe_refuses_instead_of_a_400(tf):
    sdk, fake = make_sdk()
    assert sdk.get_kline_normalize('BTC-USD', tf) == sdk.error_message
    assert fake.last('get_kline') is None


def test_kline_normalize_maps_the_seven_field_row():
    sdk, fake = make_sdk()
    fake.candles = [[1_790_000_000_000, '100', '110', '95', '105', '7.5', 42]]
    out = sdk.get_kline_normalize('BTC-USD', '1h', limit=1)
    assert out == [[1_790_000_000_000, 100.0, 110.0, 95.0, 105.0, 7.5, 0.0, 42]]
    assert fake.last('get_kline')['interval'] == '1h'
    assert fake.last('get_kline')['instrument_id'] == 6


def test_kline_window_is_derived_when_start_is_omitted():
    """``start_timestamp`` is mandatory on this venue — it must never be None."""
    sdk, fake = make_sdk()
    fake.candles = []
    sdk.get_kline_normalize('BTC-USD', '1h', limit=10)
    params = fake.last('get_kline')
    assert isinstance(params['start_timestamp'], int)
    assert isinstance(params['end_timestamp'], int)
    assert params['end_timestamp'] - params['start_timestamp'] == 10 * 3_600_000


def test_kline_normalize_trims_to_the_requested_limit():
    sdk, fake = make_sdk()
    fake.candles = [[1_790_000_000_000 + i * 3_600_000, '1', '1', '1', '1', '1', i]
                    for i in range(5)]
    assert len(sdk.get_kline_normalize('BTC-USD', '1h', limit=3)) == 3


# ── compact ops & signing ────────────────────────────────────────────────

def test_create_orders_compact_form_drops_trailing_undefined_slots():
    compact = api_mod.PolymarketFutureApi._compact_op({
        'type': 'createOrders',
        'args': [{'iid': 6, 'buy': True, 'p': '100', 'qty': '1',
                  'tif': 'gtc', 'po': False, 'ro': False,
                  'c': 'a' * 32, 'tr': None}],
    })
    assert compact == ['createOrders', [[6, True, '100', '1', 'gtc', False,
                                         False, 'a' * 32]]]


def test_create_orders_group_is_carried_as_a_third_slot():
    compact = api_mod.PolymarketFutureApi._compact_op({
        'type': 'createOrders',
        'args': [{'iid': 6, 'buy': True}],
        'grp': 'normalTpsl',
    })
    assert compact[:2] == ['createOrders', [[6, True]]]
    assert compact[2] == 'normalTpsl'


@pytest.mark.parametrize('op,expected', [
    ({'type': 'modifyOrders', 'args': [{'oid': 1, 'p': '2', 'qty': '3'}]},
     ['modifyOrders', [[1, '2', '3']]]),
    ({'type': 'modifyOrdersCOID', 'args': [{'c': 'aa', 'p': '2', 'qty': '3'}]},
     ['modifyOrdersCOID', [['aa', '2', '3']]]),
    ({'type': 'cancelOrders', 'args': [1, 2]},
     ['cancelOrders', [1, 2]]),
    ({'type': 'cancelOrdersCOID', 'args': ['aa']},
     ['cancelOrdersCOID', ['aa']]),
    ({'type': 'cancelAll', 'args': []}, ['cancelAll', []]),
    ({'type': 'cancelAll', 'args': [6]}, ['cancelAll', [6]]),
    ({'type': 'updateLeverage', 'args': {'iid': 6, 'lev': 5, 'cross': True}},
     ['updateLeverage', [6, 5, True]]),
    ({'type': 'autoCancel', 'args': {'deadline': 0}}, ['autoCancel', [0]]),
])
def test_compact_op_forms(op, expected):
    assert api_mod.PolymarketFutureApi._compact_op(op) == expected


def test_compact_op_rejects_an_unknown_operation():
    with pytest.raises(ValueError):
        api_mod.PolymarketFutureApi._compact_op({'type': 'nope'})


def test_op_hash_is_keccak_over_messagepack():
    """The signed digest is msgpack of the ARRAY, not of the JSON body."""
    msgpack = pytest.importorskip('msgpack')
    from eth_utils import keccak
    compact = ['cancelOrders', [1]]
    expected = keccak(msgpack.packb(compact, use_bin_type=True)).hex()
    assert api_mod.PolymarketFutureApi._op_hash(compact).hex() == expected
    assert len(api_mod.PolymarketFutureApi._op_hash(compact)) == 32


def test_eip712_domain_is_the_polygon_venue():
    assert api_mod.EIP712_DOMAIN == {'name': 'Polymarket', 'version': '1',
                                     'chainId': 137}


def test_auth_headers_omit_empty_credentials():
    """Proxy registration runs with no credential yet — send no empty headers."""
    api = api_mod.PolymarketFutureApi('', '', '')
    assert api._auth_headers() == {}
    api.proxy_address, api.proxy_secret = '0xabc', 'sek'
    assert api._auth_headers() == {'polymarket-proxy': '0xabc',
                                  'polymarket-secret': 'sek'}


# ── orders ───────────────────────────────────────────────────────────────

def test_active_orders_use_a_numeric_instrument_id():
    sdk, fake = make_sdk()
    sdk.get_pending_orders('BTC-USD', -1)
    assert fake.last('get_open_orders') == {'instrument_id': 6}


def test_place_order_sends_the_compact_leg():
    sdk, fake = make_sdk()
    res = sdk.place_order('BTCUSDT', 0.5, 64000, 'BUY', False, force='limit')
    leg = fake.last('place_order')['args'][0]
    assert leg['iid'] == 6
    assert leg['buy'] is True
    assert leg['p'] == '64000'
    assert leg['qty'] == '0.5'
    assert leg['tif'] == 'gtc'
    assert leg['po'] is False
    assert leg['ro'] is False
    assert re.fullmatch(r'[0-9a-f]{32}', leg['c'])
    assert res['orderId'] == 4242


def test_generated_client_order_id_is_32_hex_chars():
    sdk, _ = make_sdk()
    coid = sdk._new_coid()
    assert re.fullmatch(r'[0-9a-f]{32}', coid)


def test_supplied_client_order_id_is_normalized_to_bare_hex():
    sdk, fake = make_sdk()
    sdk.place_order('BTC-USD', 1, 64000, 'BUY', False,
                    clientOid='0x' + 'A' * 32)
    assert fake.last('place_order')['args'][0]['c'] == 'a' * 32


def test_post_only_sets_the_flag_and_keeps_gtc():
    sdk, fake = make_sdk()
    sdk.place_order('BTC-USD', 1, 64000, 'SELL', True)
    leg = fake.last('place_order')['args'][0]
    assert leg['po'] is True
    assert leg['tif'] == 'gtc'
    assert leg['ro'] is True
    assert leg['buy'] is False


def test_market_order_drops_the_price_and_uses_ioc():
    sdk, fake = make_sdk()
    sdk.place_order('BTC-USD', 1, 0, 'BUY', False, force='ioc',
                    orderType='market')
    leg = fake.last('place_order')['args'][0]
    assert leg['tif'] == 'ioc'
    assert 'p' not in leg


def test_post_only_cannot_be_combined_with_market():
    sdk, fake = make_sdk()
    assert sdk.place_order('BTC-USD', 1, 0, 'BUY', False, orderType='market') \
        == sdk.skip_message
    assert fake.last('place_order') is None


def test_place_order_without_credentials_skips():
    """No proxy credential -> skip, not a crash or a retry storm."""
    sdk, fake = make_sdk()
    fake.proxy_address = fake.proxy_secret = fake.proxy_key = ''
    assert sdk.place_order('BTC-USD', 1, 64000, 'BUY', False) == sdk.skip_message
    assert fake.last('place_order') is None


def test_rejected_leg_routes_through_the_error_taxonomy():
    sdk, fake = make_sdk(debug=True)
    fake.place_ack = [{'status': 'err', 'error': 'insufficient_margin'}]
    assert sdk.place_order('BTC-USD', 1, 64000, 'BUY', False) == sdk.skip_message
    assert sdk.last_error_class == INSUFFICIENT_MARGIN


def test_cancel_order_by_id_uses_cancel_orders():
    sdk, fake = make_sdk()
    sdk.cancel_order('BTC-USD', orderId=4242)
    assert fake.last('cancel_order') == {'type': 'cancelOrders', 'args': [4242]}


def test_cancel_order_by_client_id_uses_the_coid_route():
    sdk, fake = make_sdk()
    sdk.cancel_order('BTC-USD', clientOid='0x' + 'B' * 32)
    assert fake.last('cancel_orders_by_coid') == {
        'type': 'cancelOrdersCOID', 'args': ['b' * 32]}


def test_cancel_orders_without_an_id_clears_the_instrument():
    sdk, fake = make_sdk()
    sdk.cancel_orders('BTC-USD')
    assert fake.last('cancel_all_orders') == {'type': 'cancelAll', 'args': [6]}


def test_cancel_all_orders_clears_the_account():
    sdk, fake = make_sdk()
    sdk.cancel_all_orders()
    assert fake.last('cancel_all_orders') == {'type': 'cancelAll', 'args': []}


def test_modify_order_by_id():
    sdk, fake = make_sdk()
    sdk.modify_order('BTC-USD', 65000, 0.25, orderId=4242)
    op = fake.last('modify_order')
    assert op['args'] == [{'oid': 4242, 'p': '65000', 'qty': '0.25'}]


def test_modify_order_by_client_id():
    sdk, fake = make_sdk()
    sdk.modify_order('BTC-USD', 65000, 0.25, clientOid='c' * 32)
    op = fake.last('modify_order_by_coid')
    assert op['args'] == [{'c': 'c' * 32, 'p': '65000', 'qty': '0.25'}]


@pytest.mark.parametrize('mode,cross', [('cross', True), ('isolated', False)])
def test_set_leverage_sends_the_margin_mode(mode, cross):
    sdk, fake = make_sdk()
    sdk.set_leverage('BTC-USD', 5, mode)
    assert fake.last('set_leverage') == {
        'type': 'updateLeverage',
        'args': {'iid': 6, 'lev': 5.0, 'cross': cross},
    }


def test_order_id_helpers_accept_a_list_or_a_dict():
    assert pm_mod.PolymarketFutureSdk._order_id([{'oid': 9}]) == 9
    assert pm_mod.PolymarketFutureSdk._order_id({'orderId': 9}) == 9
    assert pm_mod.PolymarketFutureSdk._order_id({'order_id': '9'}) == '9'
    assert pm_mod.PolymarketFutureSdk._order_id(None) is None


# ── account ──────────────────────────────────────────────────────────────

def test_balance_reads_the_margin_summary():
    sdk, _ = make_sdk()
    assert sdk.get_balance() == (1234.5, 1000.25)


def test_position_normalize_folds_the_signed_size():
    sdk, _ = make_sdk()
    rows = sdk.my_position_normalize(-1)
    assert len(rows) == 1
    assert rows[0]['symbol'] == 'BTCUSD'
    assert rows[0]['side'] == 'long'
    assert float(rows[0]['contracts']) == pytest.approx(0.5)


def test_pending_orders_wrap_the_rows():
    sdk, fake = make_sdk()
    fake.open_orders = [{'order_id': 1, 'buy': True, 'status': 'open'}]
    out = sdk.get_pending_orders('BTC-USD', -1)
    assert out['code'] == 200
    assert out['orders'][0]['order_id'] == 1


def test_cancel_side_orders_filters_by_side_and_reduce():
    sdk, fake = make_sdk()
    fake.open_orders = [
        {'order_id': 1, 'buy': True, 'ro': False, 'price': '1'},
        {'order_id': 2, 'buy': False, 'ro': False, 'price': '1'},
        {'order_id': 3, 'buy': True, 'ro': True, 'price': '1'},
    ]
    sdk.cancel_side_orders('BTC-USD', reduce=False, side='BUY',
                           all_order=sdk.get_pending_orders('BTC-USD', -1))
    cancels = [c[1] for c in fake.calls if c[0] == 'cancel_order']
    assert cancels == [{'type': 'cancelOrders', 'args': [1]}]


# ── predicate & error policy ─────────────────────────────────────────────

def test_predicate_treats_lists_as_data():
    sdk, _ = make_sdk()
    assert sdk.is_success([]) is True
    assert sdk.is_success([{'status': 'ok', 'oid': 1}]) is True
    assert sdk.is_success({'status': 'ok'}) is True
    assert sdk.is_success({'status': 'err', 'error': 'x'}) is False
    assert sdk.is_success({'error': 'timeout'}) is False
    assert sdk.is_success('nonsense') is False


@pytest.mark.parametrize('message,expected', [
    ('insufficient_margin', INSUFFICIENT_MARGIN),
    ('quantity must be positive', INVALID_SIZE),
    ('price exceeds allowed decimal places', INVALID_PRICE),
    ('order_not_found', ORDER_NOT_FOUND),
    ('ioc orders cannot be post-only', POST_ONLY_REJECTED),
])
def test_venue_rejections_skip(message, expected):
    sdk, _ = make_sdk(debug=True)
    assert sdk._default_handle_error('place_order', message) == sdk.skip_message
    assert sdk.last_error_class == expected


def test_unknown_error_is_retryable():
    sdk, _ = make_sdk(debug=True)
    assert sdk._default_handle_error('place_order', 'upstream hiccup') \
        == sdk.error_message


def test_sentinels_are_declared():
    sentinels = pm_mod.EXCHANGE_INFO['sentinels']
    assert sentinels['get_price'] == 0
    assert sentinels['get_bid_ask'] == (0, 0)
    assert sentinels['get_balance'] == (0, 0)
