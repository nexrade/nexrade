"""Offline regressions for the Kalshi Perps futures SDK.

Kalshi Perps is a **centralized**, USD-settled margin venue (a CFTC-regulated
contract market), not a prediction-market CLOB and not a wallet DEX. What makes
a naive port wrong here:

* markets are addressed by a **ticker** (``KXBTCPERP`` / ``KXBRENTFUTURE``),
  and the suffix is not derivable from the base;
* every private call is **signed with a private key** over
  ``timestamp + METHOD + /trade-api/v2 + path`` — the query string is excluded
  even though the venue sends it;
* the order book is **worst-first on both sides** (best level is LAST);
* everything is a **fixed-point string** — counts 2dp, dollars up to 6dp — and
  fractional counts are rejected universe-wide;
* native candles exist only at 1m / 1h / 1d;
* there is no leverage endpoint and no position side;
* errors are nested one level down: ``{"error": {"code", "message"}}``.

All assertions are offline.
"""

from __future__ import annotations

import base64

import pytest

import nexrade
from nexrade.api.kalshi.v2 import future as api_mod
from nexrade.sdk.errors import (
    AUTHENTICATION,
    INSUFFICIENT_FUNDS,
    INVALID_PRICE,
    INVALID_SIZE,
    ORDER_NOT_FOUND,
    PERMISSION_DENIED,
    POST_ONLY_REJECTED,
    REDUCE_ONLY_REJECTED,
)
from nexrade.sdk.future import kalshi as ks_mod

#: Two markets with the live feed's shape (strings, fixed point, no status in
#: the order row, `leverage_estimate` on the market itself).
MARKETS = [
    {
        'ticker': 'KXBTCPERP', 'title': 'BTC', 'status': 'active',
        'bid': '6.4800', 'ask': '6.4802', 'price': '6.4801',
        'tick_size': '0.0001', 'fractional_trading_enabled': False,
        'minimum_quantity': '1.00', 'contract_size': '0.000100',
        'leverage_estimate': 6.3607,
        'leverage_estimates': {'1000': 6.3607, '10000': 6.3555},
        'volume_24h': '1155781.00',
        'volume_24h_notional_value_dollars': '8183865.099900',
        'open_interest': '131880.00', 'market_id': 'm-btc',
        'market_version': 3, 'asset_class': 'Crypto',
    },
    {
        'ticker': 'KXBRENTFUTURE', 'title': 'Brent', 'status': 'active',
        'bid': '70.01', 'ask': '70.03', 'price': '70.02',
        'tick_size': '0.01', 'fractional_trading_enabled': False,
        'minimum_quantity': '1.00', 'contract_size': '1.000000',
        'leverage_estimate': 4.9, 'leverage_estimates': {},
        'volume_24h': '10.00', 'volume_24h_notional_value_dollars': '700.20',
        'open_interest': '0.00', 'market_id': 'm-brent',
        'market_version': 1, 'asset_class': 'Commodities',
    },
    {
        'ticker': 'KXDELISTEDPERP', 'title': 'Gone', 'status': 'inactive',
        'bid': '0', 'ask': '0', 'price': '1.00', 'tick_size': '0.01',
        'fractional_trading_enabled': False, 'minimum_quantity': '1.00',
        'contract_size': '1.0', 'leverage_estimate': 1.0,
        'leverage_estimates': {}, 'volume_24h': '0.00',
        'volume_24h_notional_value_dollars': '0.00',
        'market_id': 'm-gone', 'market_version': 1, 'asset_class': 'Crypto',
    },
]

#: Worst-first on the wire: bids ascend, asks descend (best is the last item).
BOOK = {
    'bids': [['6.4789', '20.00'], ['6.4790', '5.00'], ['6.4791', '9.00']],
    'asks': [['6.4802', '14.00'], ['6.4801', '7.00'], ['6.4800', '3.00']],
}


def _hourly(end_seconds, prices):
    """Native 1h candles whose ``end_period_ts`` values are ``end_seconds``."""
    out = []
    for end, (o, h, l, c, v) in zip(end_seconds, prices):
        out.append({
            'end_period_ts': end,
            'price': {'open': str(o), 'high': str(h), 'low': str(l),
                      'close': str(c)},
            'volume': f'{v:.2f}',
            'volume_notional_value_dollars': f'{v * 6.5:.6f}',
        })
    return out


class FakeApi:
    """Stand-in for the REST client — records calls, returns canned payloads."""

    def __init__(self, *, markets=None, book=None, candles=None, trades=None,
                  funding=None, balance=None, positions=None, orders=None,
                  order=None, fills=None, place_ack=None,
                  cancel_ack=None, live_error=None):
        self.markets = MARKETS if markets is None else markets
        self.book = BOOK if book is None else book
        self.candles = candles or []
        self.trades = trades or {'trades': [], 'cursor': ''}
        self.funding = funding or {
            'funding_rate': 0.0001, 'mark_price': '6.4809',
            'market_ticker': 'KXBTCPERP',
            'next_funding_time': '2026-11-17T13:00:00Z',
        }
        self.balance = balance or {
            'settled_funds': '1234.56',
            'subaccount_balances': [{
                'subaccount': 0, 'account_equity': '1250.00',
                'available_balance': '1100.25',
            }],
        }
        self.positions = positions or {'positions': []}
        self.orders = orders if orders is not None else {'orders': []}
        self.order = order
        self.fills = fills or {'fills': [], 'cursor': ''}
        self.place_ack = place_ack or {
            'order_id': 'oid-1', 'client_order_id': 'cid-1',
            'fill_count': '0.00', 'remaining_count': '1.00',
        }
        self.cancel_ack = cancel_ack or {
            'order_id': 'oid-1', 'reduced_by': '1.00'}
        self.live_error = live_error
        self.calls = []

    # market data --------------------------------------------------------
    def get_markets(self, params=None):
        self.calls.append(('get_markets', dict(params or {})))
        if self.live_error:
            return self.live_error
        return {'markets': self.markets}

    def get_market(self, params):
        self.calls.append(('get_market', dict(params)))
        if self.live_error:
            return self.live_error
        ticker = params.get('ticker')
        for row in self.markets:
            if row.get('ticker') == ticker:
                return {'market': row}
        return {'error': {'code': 'market_not_found', 'message': 'no market'}}

    def get_orderbook(self, params):
        self.calls.append(('get_orderbook', dict(params)))
        if self.live_error:
            return self.live_error
        return {'orderbook': self.book}

    def get_candlesticks(self, params):
        self.calls.append(('get_candlesticks', dict(params)))
        if self.live_error:
            return self.live_error
        return {'candlesticks': self.candles}

    def get_trades(self, params=None):
        self.calls.append(('get_trades', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.trades

    def get_funding_estimate(self, params=None):
        self.calls.append(('get_funding_estimate', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.funding

    # account reads ------------------------------------------------------
    def get_balance(self, params=None):
        self.calls.append(('get_balance', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.balance

    def get_positions(self, params=None):
        self.calls.append(('get_positions', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.positions

    def get_orders(self, params=None):
        self.calls.append(('get_orders', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.orders

    def get_order(self, params):
        self.calls.append(('get_order', dict(params)))
        if self.live_error:
            return self.live_error
        if self.order is None:
            return {'error': {'code': 'order_not_found',
                              'message': 'no such order'}}
        return {'order': self.order}

    def get_fills(self, params=None):
        self.calls.append(('get_fills', dict(params or {})))
        if self.live_error:
            return self.live_error
        return self.fills

    # writes -------------------------------------------------------------
    def create_order(self, params):
        self.calls.append(('create_order', dict(params)))
        if self.live_error:
            return self.live_error
        return self.place_ack

    def cancel_order(self, params):
        self.calls.append(('cancel_order', dict(params)))
        return self.cancel_ack

    def cancel_all_orders(self, params=None):
        self.calls.append(('cancel_all_orders', dict(params or {})))
        return {'status': 'ok'}

    def amend_order(self, params):
        self.calls.append(('amend_order', dict(params)))
        return {'order_id': params.get('order_id'), 'remaining_count': '1.00'}

    def decrease_order(self, params):
        self.calls.append(('decrease_order', dict(params)))
        return {'order_id': params.get('order_id'), 'remaining_count': '1.00'}

    def last(self, name):
        for call in reversed(self.calls):
            if call[0] == name:
                return call[1]
        return None


def make_sdk(**overrides):
    cfg = {'enable_cache': False, 'is_show_error': False, 'timeout': 1,
           'error_waiting': 0}
    cfg.update(overrides)
    sdk = ks_mod.KalshiFutureSdk(cfg)
    fake = FakeApi()
    sdk.session_unauth = fake
    sdk.session_auth = fake
    return sdk, fake


def make_sdk_with(fake_factory=FakeApi, **overrides):
    cfg = {'enable_cache': False, 'is_show_error': False, 'timeout': 1,
           'error_waiting': 0}
    cfg.update(overrides)
    sdk = ks_mod.KalshiFutureSdk(cfg)
    fake = fake_factory()
    sdk.session_unauth = fake
    sdk.session_auth = fake
    return sdk, fake


def loaded_sdk(**overrides):
    """SDK whose market table is already expanded (no lazy fetch)."""
    sdk, fake = make_sdk(**overrides)
    sdk._rebuild_tables(fake.markets)
    return sdk, fake


# ── registration / flags ─────────────────────────────────────────────────

def test_registry_entry():
    from nexrade.sdk.future.nexrade import _REGISTRY
    assert _REGISTRY['kalshi'] == (
        'nexrade.sdk.future.kalshi', 'KalshiFutureSdk')


def test_lazy_public_api():
    assert nexrade.KalshiFuture is ks_mod.KalshiFutureSdk
    assert nexrade.kalshi_future is ks_mod.KalshiFutureSdk
    assert nexrade.future_exchange(
        'kalshi', {'enable_cache': False}).exchange == 'kalshi'


def test_cache_key_is_namespaced():
    sdk, _ = make_sdk()
    assert sdk._cache_key() == 'kalshi-FUTURE'


def test_venue_flags():
    sdk, _ = make_sdk()
    assert sdk.EXCHANGE_INFO['type'] == 'CEX'
    assert sdk.EXCHANGE_INFO['exchange'] == 'kalshi'
    assert sdk.EXCHANGE_INFO['supports_hedge'] == 'false'
    assert sdk.EXCHANGE_INFO['supports_testnet'] == 'true'
    assert sdk.is_hedge_mode is False


def test_api_hosts_and_signed_prefix():
    assert api_mod.KalshiFutureApi.MAINNET_URL == \
        'https://external-api.kalshi.com'
    assert api_mod.KalshiFutureApi.TESTNET_URL == \
        'https://external-api.demo.kalshi.co'
    assert api_mod.API_PREFIX == '/trade-api/v2'


def test_testnet_flag_switches_host():
    assert api_mod.KalshiFutureApi('', '', '').base_url == \
        api_mod.KalshiFutureApi.MAINNET_URL
    assert api_mod.KalshiFutureApi('', '', '', testnet=True).base_url == \
        api_mod.KalshiFutureApi.TESTNET_URL


def test_sdk_forwards_testnet():
    sdk = ks_mod.KalshiFutureSdk(
        {'enable_cache': False, 'is_show_error': False, 'testnet': True})
    assert sdk.session_unauth.base_url.endswith('demo.kalshi.co')
    assert sdk.session_auth.base_url.endswith('demo.kalshi.co')


def test_required_methods_declared():
    from nexrade.sdk.base_future import BaseFuture
    missing = [m for m in BaseFuture.REQUIRED_METHODS
               if not callable(getattr(ks_mod.KalshiFutureSdk, m, None))]
    assert missing == []


def test_leverage_is_declared_unsupported():
    sdk, _ = make_sdk()
    assert 'set_leverage' in sdk.EXCHANGE_INFO['unsupported_methods']
    assert sdk.set_leverage('BTCUSDT', 5) == sdk.skip_message
    assert sdk.last_error_class == 'NotSupported'


# ── symbols ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('raw,expected', [
    ('KXBTCPERP', 'KXBTCPERP'),
    ('kxbtcperp', 'KXBTCPERP'),
    ('KXBRENTFUTURE', 'KXBRENTFUTURE'),
])
def test_native_tickers_pass_through(raw, expected):
    sdk, _ = loaded_sdk()
    assert sdk.reformat_symbol(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ('BTCUSDT', 'KXBTCPERP'), ('btcusdt', 'KXBTCPERP'),
    ('BTCUSD', 'KXBTCPERP'), ('BTCUSDC', 'KXBTCPERP'),
    ('BTC_USDT', 'KXBTCPERP'), ('BTC-USDT', 'KXBTCPERP'),
    ('BTC', 'KXBTCPERP'), ('BRENTUSDT', 'KXBRENTFUTURE'),
])
def test_reformat_symbol_uses_the_live_table(raw, expected):
    """The PERP/FUTURE suffix comes from the venue, not from a formula."""
    sdk, _ = loaded_sdk()
    assert sdk.reformat_symbol(raw) == expected


def test_reformat_symbol_falls_back_to_perp_before_the_table_loads():
    sdk, _ = make_sdk()
    assert sdk._markets == {}
    assert sdk.reformat_symbol('BTCUSDT') == 'KXBTCPERP'


@pytest.mark.parametrize('spelling', ['BTCUSDT', 'btcusdt', 'BTCUSD',
                                      'BTC_USDT', 'KXBTCPERP'])
def test_symbol_key_collapses_every_spelling(spelling):
    sdk, _ = loaded_sdk()
    assert sdk._symbol_key(spelling) == 'BTCUSDT'


def test_display_symbol_is_the_unified_usdt_form():
    sdk, _ = make_sdk()
    assert sdk._display_symbol('KXBRENTFUTURE') == 'BRENTUSDT'
    assert sdk._display_symbol('KXBTCPERP') == 'BTCUSDT'


def test_unknown_symbol_resolves_to_none_once_loaded():
    sdk, _ = loaded_sdk()
    assert sdk._ticker_of('NOPEUSDT') is None


def test_unknown_symbol_is_still_a_ticker_before_loading():
    sdk, _ = make_sdk()
    assert sdk._ticker_of('NOPEUSDT') == 'KXNOPEPERP'


# ── order book ───────────────────────────────────────────────────────────

def test_book_is_resorted_best_first():
    sdk, _ = loaded_sdk()
    book = sdk.get_orderbook('BTCUSDT', limit=10)
    assert book['bids'][0][0] == 6.4791
    assert book['bids'][-1][0] == 6.4789
    assert book['asks'][0][0] == 6.4800
    assert book['asks'][-1][0] == 6.4802
    assert book['bids'][0][0] < book['asks'][0][0]


def test_sort_book_directly_handles_worst_first_arrays():
    rows = ks_mod.KalshiFutureSdk._sort_book(BOOK)
    assert [r[0] for r in rows['bids']] == [6.4791, 6.4790, 6.4789]
    assert [r[0] for r in rows['asks']] == [6.4800, 6.4801, 6.4802]


def test_sort_book_handles_malformed_levels():
    book = ks_mod.KalshiFutureSdk._sort_book({
        'bids': [['x', '1'], ['6.1', '2'], ['6.0']],
        'asks': [],
    })
    assert book['bids'] == [[6.1, 2.0]]
    assert book['asks'] == []


def test_orderbook_limit_is_requested_as_depth():
    sdk, fake = loaded_sdk()
    sdk.get_orderbook('BTCUSDT', limit=25)
    assert fake.last('get_orderbook')['depth'] == 25


def test_orderbook_normalize_is_best_first_and_capped():
    sdk, _ = loaded_sdk()
    book = sdk.get_orderbook_normalize('BTCUSDT', limit=2)
    assert book['bids'] == [[6.4791, 9.0], [6.4790, 5.0]]
    assert book['asks'] == [[6.4800, 3.0], [6.4801, 7.0]]


# ── price ────────────────────────────────────────────────────────────────

def test_get_price_defaults_to_ask():
    sdk, _ = loaded_sdk()
    assert sdk.get_price('BTCUSDT') == 6.4802
    assert sdk.get_price('BTCUSDT', is_ask=False) == 6.48


def test_get_bid_ask_tuple_order():
    sdk, _ = loaded_sdk()
    assert sdk.get_bid_ask('BTCUSDT') == (6.48, 6.4802)


def test_get_price_with_an_empty_book_is_zero():
    sdk, _ = loaded_sdk()
    sdk._markets['KXBTCPERP'] = dict(MARKETS[0], bid='0', ask='0')
    assert sdk.get_price('BTCUSDT') == 0


def test_get_price_uses_the_market_row_not_the_book():
    sdk, fake = loaded_sdk()
    sdk.get_price('BTCUSDT')
    assert fake.last('get_orderbook') is None


# ── candles ──────────────────────────────────────────────────────────────

def test_native_timeframes_request_their_own_period():
    sdk, fake = loaded_sdk()
    sdk.get_kline_normalize('BTCUSDT', '1h', limit=5)
    assert fake.last('get_candlesticks')['period_interval'] == 60
    sdk.get_kline_normalize('BTCUSDT', '1d', limit=5)
    assert fake.last('get_candlesticks')['period_interval'] == 1440


@pytest.mark.parametrize('tf,period', [
    ('3m', 1), ('5m', 1), ('15m', 1), ('30m', 1), ('2h', 60), ('4h', 60),
    ('6h', 60), ('8h', 60), ('12h', 60), ('1w', 1440),
])
def test_resampled_timeframes_fetch_their_base_interval(tf, period):
    sdk, fake = loaded_sdk()
    sdk.get_kline_normalize('BTCUSDT', tf, limit=3)
    assert fake.last('get_candlesticks')['period_interval'] == period


def test_unsupported_timeframe_is_refused():
    sdk, _ = loaded_sdk()
    assert sdk.get_klines('BTCUSDT', '7m') == sdk.error_message
    assert sdk.get_kline_normalize('BTCUSDT', '7m') == sdk.error_message


def test_kline_window_is_derived_from_limit_and_timeframe():
    sdk, fake = loaded_sdk()
    sdk.get_kline_normalize('BTCUSDT', '1h', limit=10)
    params = fake.last('get_candlesticks')
    span = params['end_ts'] - params['start_ts']
    assert span == 10 * 3600


def test_kline_explicit_window_is_honoured():
    sdk, fake = loaded_sdk()
    sdk.get_kline_normalize('BTCUSDT', '1h',
                            start_time=1_790_000_000_000,
                            end_time=1_790_003_600_000, limit=2)
    params = fake.last('get_candlesticks')
    assert params['start_ts'] == 1_790_000_000
    assert params['end_ts'] == 1_790_003_600


def test_candle_row_emits_the_bar_open_timestamp():
    row = ks_mod.KalshiFutureSdk._candle_row(
        {'end_period_ts': 1_790_003_600,
         'price': {'open': '1', 'high': '3', 'low': '0.5', 'close': '2'},
         'volume': '10.00', 'volume_notional_value_dollars': '65.00'}, 60)
    assert row[0] == 1_790_000_000 * 1000
    assert row[1:5] == [1.0, 3.0, 0.5, 2.0]
    assert row[5] == 10.0
    assert row[6] == 65.0


def test_candle_row_rejects_garbage():
    assert ks_mod.KalshiFutureSdk._candle_row({'price': {}}, 60) is None
    assert ks_mod.KalshiFutureSdk._candle_row({'end_period_ts': 0}, 60) is None


def test_resample_groups_base_bars_into_aligned_buckets():
    base = 14_400 * 124_305  # divisible by a 4h bucket
    ends = [base + 3600 * i for i in (1, 2, 3, 4, 5, 6, 7, 8)]
    prices = [(10, 12, 9, 11, 1), (11, 15, 10, 14, 2), (14, 16, 13, 15, 3),
              (15, 17, 14, 16, 4), (16, 18, 15, 17, 5), (17, 19, 16, 18, 6),
              (18, 20, 17, 19, 7), (19, 21, 18, 20, 8)]
    candles = _hourly(ends, prices)

    sdk, _ = loaded_sdk()
    sdk.session_unauth.candles = candles
    sdk_candles = sdk.get_kline_normalize('BTCUSDT', '4h', limit=2)
    assert len(sdk_candles) == 2
    # Opens are bucket-aligned starts.
    assert sdk_candles[0][0] % 14_400_000 == 0
    assert sdk_candles[1][0] - sdk_candles[0][0] == 14_400_000
    # First bucket: open of the first bar, high/low across four bars, close
    # of the fourth, volumes summed.
    assert sdk_candles[0][1:5] == [10.0, 17.0, 9.0, 16.0]
    assert sdk_candles[0][5] == pytest.approx(1 + 2 + 3 + 4)
    # Second bucket: bars five through eight.
    assert sdk_candles[1][1:5] == [16.0, 21.0, 15.0, 20.0]
    assert sdk_candles[1][5] == pytest.approx(5 + 6 + 7 + 8)
    assert candles  # the canned feed was actually used


def test_resample_is_identity_for_factor_one():
    base = 1_790_000_000
    candles = _hourly([base + 3600], [(1, 2, 0.5, 1.5, 4)])
    sdk, _ = loaded_sdk()
    sdk.session_unauth.candles = candles
    rows = sdk.get_kline_normalize('BTCUSDT', '1h', limit=1)
    assert rows[0][:5] == [base * 1000, 1.0, 2.0, 0.5, 1.5]


def test_raw_klines_returns_the_base_series():
    sdk, fake = loaded_sdk()
    sdk.session_unauth.candles = _hourly(
        [1_790_003_600], [(1, 2, 0.5, 1.5, 4)])
    raw = sdk.get_klines('BTCUSDT', '4h', limit=1)
    assert set(raw) == {'ticker', 'candlesticks'}
    assert fake.last('get_candlesticks')['period_interval'] == 60


def test_kline_rows_are_sorted_ascending():
    sdk, _ = loaded_sdk()
    sdk.session_unauth.candles = _hourly(
        [1_790_003_600, 1_790_000_000], [(1, 1, 1, 1, 1), (2, 2, 2, 2, 2)])
    rows = sdk.get_kline_normalize('BTCUSDT', '1h', limit=10)
    assert [r[0] for r in rows] == sorted(r[0] for r in rows)


# ── ticker board ─────────────────────────────────────────────────────────

def test_tickers_drop_inactive_markets():
    sdk, _ = loaded_sdk()
    rows = sdk.get_tickers(0)
    assert [r['ticker'] for r in rows] == ['KXBTCPERP', 'KXBRENTFUTURE']


def test_tickers_drop_a_market_outside_its_session():
    """An equity perp keeps ``status: active`` when its session closes."""
    closed = dict(MARKETS[0])
    closed['ticker'] = 'KXAAPLPERP'
    closed['schedule'] = {'is_open': False, 'next_open_ts': 1_794_960_000}
    still_open = dict(MARKETS[1])
    still_open['schedule'] = {'is_open': True}
    sdk, _ = make_sdk_with(
        lambda: FakeApi(markets=[closed, still_open]))
    assert [r['ticker'] for r in sdk.get_tickers(0)] == ['KXBRENTFUTURE']


def test_tickers_normalize_uses_the_unified_symbol():
    sdk, _ = loaded_sdk()
    rows = sdk.get_tickers_normalize(0)
    by_symbol = {r['symbol']: r for r in rows}
    assert set(by_symbol) == {'BTCUSDT', 'BRENTUSDT'}
    btc = by_symbol['BTCUSDT']
    assert btc['lastPrice'] == pytest.approx(6.4801)
    assert btc['bidPrice'] == pytest.approx(6.48)
    assert btc['askPrice'] == pytest.approx(6.4802)
    assert btc['volume'] == pytest.approx(1155781.0)
    assert btc['quoteVolume'] == pytest.approx(8183865.0999)
    assert btc['timestamp'] > 0


def test_tickers_empty_on_error():
    sdk, _ = make_sdk_with(lambda: FakeApi(live_error={'error': 'boom'}))
    assert sdk.get_tickers_normalize(0) == []


# ── precision ────────────────────────────────────────────────────────────

def test_precision_is_keyed_by_unified_symbol():
    sdk, _ = loaded_sdk()
    prec = sdk.get_precision('KXBTCPERP', -1)
    assert list(prec) == ['BTCUSDT']
    entry = prec['BTCUSDT']
    assert entry['pricePrecision'] == 4
    assert entry['qtyPrecision'] == 0  # fractional trading is off
    assert entry['minStepPrice'] == pytest.approx(0.0001)
    assert entry['minStepQty'] == 1.0
    assert entry['nativeSymbol'] == 'KXBTCPERP'
    assert entry['maxLever'] == 6
    assert entry['contractSize'] == pytest.approx(0.0001)
    assert entry['fractionalTrading'] is False
    assert entry['leverageTiers'][0]['maxLever'] == pytest.approx(6.3607)


def test_precision_all_markets():
    sdk, _ = loaded_sdk()
    prec = sdk.get_precision()
    assert set(prec) == {'BTCUSDT', 'BRENTUSDT', 'DELISTEDUSDT'}
    assert prec['BRENTUSDT']['pricePrecision'] == 2


def test_precision_unknown_symbol_falls_back_to_cache():
    sdk, _ = loaded_sdk()
    assert sdk.get_precision('NOPEUSDT', -1) == {}


def test_exchange_info_declares_price_per_contract():
    sdk, _ = make_sdk()
    assert sdk.EXCHANGE_INFO['price_per_contract'] is True


def test_calculate_qty_prices_kalshi_contracts_in_dollars():
    """A $10 budget buys ONE ~$6.48 BTC contract, not 15,570 of them.

    Kalshi's quote is already dollars per contract (`6.4802` for a 0.0001 BTC
    contract), so the USD sizing helper must not multiply by the face again.
    """
    sdk, _ = loaded_sdk()
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got is not None
    assert got['quantityType'] == 'contract'
    assert got['contractSize'] == pytest.approx(0.0001)
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['baseQty'] == pytest.approx(0.0001)
    assert got['notional'] == pytest.approx(6.4802)


# ── funding ──────────────────────────────────────────────────────────────

def test_funding_normalize(monkeypatch):
    # Replay the capture before its 13:00 UTC settlement.
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: 1_794_920_000)
    sdk, fake = loaded_sdk()
    fr = sdk.get_funding_rate_normalize('BTCUSDT')
    assert fr['funding_rate'] == pytest.approx(0.0001)
    assert fr['mark_price'] == pytest.approx(6.4809)
    assert fr['next_funding_time'] == 1_794_920_400_000
    assert fake.last('get_funding_estimate')['ticker'] == 'KXBTCPERP'


def test_funding_error_is_a_sentinel():
    sdk, _ = make_sdk_with(lambda: FakeApi(live_error={'error': 'boom'}))
    sdk._markets['KXBTCPERP'] = MARKETS[0]
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


# ── account ──────────────────────────────────────────────────────────────

def test_balance_returns_total_and_available():
    # `account_equity` is the reported total; `settled_funds` is the fallback.
    sdk, _ = make_sdk()
    assert sdk.get_balance() == (1250.0, 1100.25)


def test_balance_requests_available_balance_by_default():
    sdk, fake = make_sdk()
    sdk.get_balance()
    assert fake.last('get_balance')['compute_available_balance'] is True


def test_balance_can_opt_out_of_the_10x_endpoint():
    sdk, fake = make_sdk(compute_available_balance=False)
    sdk.get_balance()
    assert 'compute_available_balance' not in fake.last('get_balance')


def test_balance_falls_back_to_subaccount_equity():
    sdk, fake = make_sdk()
    fake.balance = {'settled_funds': '0', 'subaccount_balances': [
        {'subaccount': 0, 'account_equity': '50.5', 'available_balance': '40'}]}
    assert sdk.get_balance() == (50.5, 40.0)


def test_balance_error_returns_the_tuple_sentinel():
    sdk, _ = make_sdk_with(lambda: FakeApi(live_error={'error': 'boom'}))
    assert sdk.get_balance() == (0, 0)


def test_position_normalize_derives_side_from_the_signed_count():
    sdk, _ = make_sdk()
    sdk.session_auth.positions = {'positions': [
        {'market_ticker': 'KXBTCPERP', 'position': '-12.00',
         'entry_price': '6.4', 'unrealized_pnl': '1.25', 'fees': '0.1'},
    ]}
    rows = sdk.my_position_normalize(0)
    assert len(rows) == 1
    assert rows[0]['symbol'] == 'BTCUSDT'
    assert rows[0]['side'] == 'short'
    assert rows[0]['contracts'] == pytest.approx(12.0)
    assert rows[0]['entryPrice'] == pytest.approx(6.4)
    assert rows[0]['unrealizedPnl'] == pytest.approx(1.25)


def test_position_normalize_drops_flat_rows():
    sdk, _ = make_sdk()
    sdk.session_auth.positions = {'positions': [
        {'market_ticker': 'KXBTCPERP', 'position': '0.00',
         'entry_price': '6.4', 'unrealized_pnl': '0'}], }
    assert sdk.my_position_normalize(0) == []


def test_historical_position_filters_fills_and_pages_by_seconds():
    sdk, fake = make_sdk()
    fake.fills = {'fills': [
        {'ticker': 'KXBTCPERP', 'count': '1.00', 'price': '6.4'},
        {'ticker': 'KXBRENTFUTURE', 'count': '2.00', 'price': '70'},
    ], 'cursor': 'c1'}
    result = sdk.get_historical_position(
        'BTCUSDT', startTime=1_790_000_000_000,
        endTime=1_790_086_400_000, limit=50)
    assert [f['ticker'] for f in result['fills']] == ['KXBTCPERP']
    params = fake.last('get_fills')
    assert params['min_ts'] == 1_790_000_000
    assert params['max_ts'] == 1_790_086_400
    assert params['limit'] == 50


# ── signing ──────────────────────────────────────────────────────────────

def test_signed_pre_image_includes_the_prefix_and_excludes_the_query():
    """``ts + METHOD + /trade-api/v2 + path`` — the query string is not signed
    even though GET carries its params there."""
    cryptography = pytest.importorskip('cryptography')
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()

    client = api_mod.KalshiFutureApi('kid-1', pem)
    headers = client._auth_headers('GET', '/margin/orders')
    assert set(headers) == {'KALSHI-ACCESS-KEY', 'KALSHI-ACCESS-TIMESTAMP',
                            'KALSHI-ACCESS-SIGNATURE'}
    assert headers['KALSHI-ACCESS-KEY'] == 'kid-1'
    ts = headers['KALSHI-ACCESS-TIMESTAMP']
    pre_image = f"{ts}GET{api_mod.API_PREFIX}/margin/orders".encode()

    # RSA-PSS with digest-length salt must verify against the pre-image.
    key.public_key().verify(
        base64.b64decode(headers['KALSHI-ACCESS-SIGNATURE']),
        pre_image,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256())

    # A longer path yields a different signature over a different pre-image.
    other = client._auth_headers('POST', '/margin/orders')
    assert other['KALSHI-ACCESS-SIGNATURE'] != headers['KALSHI-ACCESS-SIGNATURE']


def test_ed25519_keys_sign_the_same_pre_image():
    pytest.importorskip('cryptography')
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key = ed25519.Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()

    client = api_mod.KalshiFutureApi('kid-2', pem)
    headers = client._auth_headers('DELETE', '/margin/orders/oid-9')
    ts = headers['KALSHI-ACCESS-TIMESTAMP']
    key.public_key().verify(
        base64.b64decode(headers['KALSHI-ACCESS-SIGNATURE']),
        f"{ts}DELETE{api_mod.API_PREFIX}/margin/orders/oid-9".encode())


def test_private_key_accepts_literal_backslash_n():
    pytest.importorskip('cryptography')
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    pem = ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    flattened = pem.replace('\n', '\\n')
    client = api_mod.KalshiFutureApi('kid', flattened)
    assert hasattr(client._load_private_key(), 'sign')


def test_missing_private_key_is_an_error_not_a_crash():
    client = api_mod.KalshiFutureApi('kid', '')
    with pytest.raises(ValueError):
        client._load_private_key()


def test_no_content_cancel_all_decodes_to_ok():
    class Resp:
        status_code = 204
        text = ''

    assert api_mod.KalshiFutureApi._decode(Resp()) == {'status': 'ok'}


# ── error envelope ───────────────────────────────────────────────────────

def test_nested_error_envelope_is_not_success():
    sdk, _ = make_sdk()
    assert sdk.is_success({'error': {'code': 'invalid_order_size',
                                     'message': 'bad'}}) is False
    assert sdk.is_success({'markets': []}) is True
    assert sdk.is_success([{'a': 1}]) is True
    assert sdk.is_success({'msg': 'something broke'}) is False
    assert sdk.is_success({'status': 'ok'}) is True


@pytest.mark.parametrize('code,cls', [
    ('insufficient_balance', INSUFFICIENT_FUNDS),
    ('invalid_order_size', INVALID_SIZE),
    ('invalid price', INVALID_PRICE),
    ('post_only_rejected', POST_ONLY_REJECTED),
    ('reduce_only_violation', REDUCE_ONLY_REJECTED),
    ('order_not_found', ORDER_NOT_FOUND),
    ('stock_perps_application_required', PERMISSION_DENIED),
    ('token_authentication_failure', AUTHENTICATION),
])
def test_taxonomy_routes_rejections_to_skip(code, cls):
    sdk, _ = loaded_sdk()
    sdk.session_auth.live_error = {'error': {'code': code, 'message': code}}
    result = sdk.place_order('BTCUSDT', 1, 6.4802, 'BUY', False,
                             force='ioc', orderType='market')
    assert result == sdk.skip_message
    assert sdk.last_error_class == cls


def test_rate_limits_stay_retryable():
    sdk, _ = loaded_sdk()
    sdk.session_auth.live_error = {
        'error': {'code': 'too_many_requests', 'message': 'slow down'}}
    result = sdk.place_order('BTCUSDT', 1, 6.4802, 'BUY', False,
                             force='ioc', orderType='market')
    assert result == sdk.error_message
    assert sdk.last_error_class == ''


def test_data_methods_return_their_sentinel_on_error():
    sdk, _ = make_sdk_with(lambda: FakeApi(live_error={'error': 'boom'}))
    assert sdk.get_price('BTCUSDT') == 0
    assert sdk.get_bid_ask('BTCUSDT') == (0, 0)
    assert sdk.get_balance() == (0, 0)


# ── order wire shapes ────────────────────────────────────────────────────

def test_place_order_wire_shape():
    sdk, fake = loaded_sdk()
    result = sdk.place_order('BTCUSDT', 10, 6.48023, 'BUY', False)
    assert result['code'] == 200
    assert result['orderId'] == 'oid-1'
    body = fake.last('create_order')
    assert body['ticker'] == 'KXBTCPERP'
    assert body['side'] == 'bid'
    assert body['count'] == '10.00'
    assert body['price'] == '6.4802'  # snapped to the 0.0001 tick
    assert body['time_in_force'] == 'good_till_canceled'
    assert body['post_only'] is True
    assert body['reduce_only'] is False
    assert body['self_trade_prevention_type'] == 'taker_at_cross'
    assert isinstance(body['client_order_id'], str) and body['client_order_id']


def test_place_order_floors_whole_contracts():
    sdk, fake = loaded_sdk()
    sdk.place_order('BTCUSDT', 2.9, 6.4802, 'SELL', False)
    body = fake.last('create_order')
    assert body['count'] == '2.00'
    assert body['side'] == 'ask'


def test_place_order_below_minimum_quantity_skips():
    sdk, fake = loaded_sdk()
    assert sdk.place_order('BTCUSDT', 0.5, 6.4802, 'BUY', False) == \
        sdk.skip_message
    assert fake.last('create_order') is None


def test_market_order_is_a_crossing_ioc_at_the_touch():
    sdk, fake = loaded_sdk()
    sdk.place_order('BTCUSDT', 1, 0, 'BUY', False, force='post_only',
                    orderType='market')
    body = fake.last('create_order')
    assert body['time_in_force'] == 'immediate_or_cancel'
    assert body['post_only'] is False
    assert body['price'] == '6.4802'  # the ask, since this is a buy


def test_fok_force_maps_to_fill_or_kill():
    sdk, fake = loaded_sdk()
    sdk.place_order('BTCUSDT', 1, 6.48, 'BUY', False, force='fok')
    assert fake.last('create_order')['time_in_force'] == 'fill_or_kill'


def test_reduce_only_forces_ioc_and_drops_post_only():
    sdk, fake = loaded_sdk()
    sdk.place_order('BTCUSDT', 1, 6.48, 'SELL', True)
    body = fake.last('create_order')
    assert body['reduce_only'] is True
    assert body['time_in_force'] == 'immediate_or_cancel'
    assert body['post_only'] is False


def test_place_order_rejects_zero_size_and_zero_price():
    sdk, fake = loaded_sdk()
    assert sdk.place_order('BTCUSDT', 0, 6.48, 'BUY', False) == sdk.skip_message
    assert sdk.place_order('BTCUSDT', 1, 0, 'BUY', False) == sdk.skip_message
    assert fake.last('create_order') is None


def test_place_order_passes_market_version_and_pause_flag():
    sdk, fake = loaded_sdk()
    sdk.place_order('BTCUSDT', 1, 6.48, 'BUY', False,
                    marketVersion=3, cancelOnPause=True)
    body = fake.last('create_order')
    assert body['market_version'] == 3
    assert body['cancel_order_on_pause'] is True


def test_get_order_by_id():
    sdk, fake = make_sdk()
    fake.order = {'order_id': 'oid-1', 'client_order_id': 'cid-1',
                  'remaining_count': '1.00', 'fill_count': '0.00',
                  'side': 'bid', 'price': '6.48', 'ticker': 'KXBTCPERP'}
    payload = sdk.get_order('BTCUSDT', orderId='oid-1')
    assert payload['orders'][0]['order_id'] == 'oid-1'
    assert fake.last('get_order') == {'order_id': 'oid-1'}


def test_get_order_by_client_id_scans_the_account_orders():
    sdk, fake = make_sdk()
    fake.orders = {'orders': [
        {'order_id': 'a', 'client_order_id': 'other'},
        {'order_id': 'b', 'client_order_id': 'cid-1'},
    ]}
    payload = sdk.get_order('BTCUSDT', clientOid='cid-1')
    assert payload['orders'][0]['order_id'] == 'b'


def test_get_order_missing_is_a_skip_not_an_error():
    sdk, _ = make_sdk()
    # The taxonomy names `order_not_found` as a permanent rejection.
    assert sdk.get_order('BTCUSDT', orderId='nope') == sdk.skip_message
    assert sdk.last_error_class == ORDER_NOT_FOUND


def test_pending_orders_keep_only_remaining_counts():
    sdk, _ = make_sdk()
    sdk.session_auth.orders = {'orders': [
        {'order_id': 'a', 'remaining_count': '2.00', 'fill_count': '0.00'},
        {'order_id': 'b', 'remaining_count': '0.00', 'fill_count': '1.00'},
    ]}
    payload = sdk.get_pending_orders('BTCUSDT')
    assert [o['order_id'] for o in payload['orders']] == ['a']


def test_status_derivation():
    status = ks_mod.KalshiFutureSdk._status_of
    assert status({'remaining_count': '1.00', 'fill_count': '0.00'}) == 'open'
    assert status({'remaining_count': '1.00', 'fill_count': '1.00'}) == \
        'partially_filled'
    assert status({'remaining_count': '0.00', 'fill_count': '2.00'}) == 'filled'
    assert status({'remaining_count': '0.00', 'fill_count': '0.00'}) == \
        'cancelled'
    assert status({}) == 'cancelled'


def test_cancel_order_by_id_deletes_that_order():
    sdk, fake = loaded_sdk()
    result = sdk.cancel_order('BTCUSDT', orderId='oid-1')
    assert result['orderId'] == 'oid-1'
    assert fake.last('cancel_order') == {'order_id': 'oid-1'}


def test_cancel_order_by_client_id_resolves_the_id_first():
    sdk, fake = loaded_sdk()
    fake.orders = {'orders': [{'order_id': 'b', 'client_order_id': 'cid-1'}]}
    result = sdk.cancel_order('BTCUSDT', clientOid='cid-1')
    assert result['orderId'] == 'b'
    assert fake.last('cancel_order') == {'order_id': 'b'}


def test_cancel_order_without_an_id_is_an_error():
    sdk, _ = loaded_sdk()
    assert sdk.cancel_order('BTCUSDT') == sdk.error_message


def test_cancel_all_orders_uses_the_collection_route():
    sdk, fake = loaded_sdk()
    result = sdk.cancel_all_orders()
    assert result['code'] == 200
    assert fake.last('cancel_all_orders') == {}


def test_cancel_orders_cancels_each_pending_order():
    sdk, fake = loaded_sdk()
    fake.orders = {'orders': [
        {'order_id': 'a', 'remaining_count': '1.00'},
        {'order_id': 'b', 'remaining_count': '3.00'},
    ]}
    result = sdk.cancel_orders('BTCUSDT')
    assert [c['orderId'] for c in result['cancelled']] == ['a', 'b']
    assert fake.last('cancel_order') == {'order_id': 'b'}


def test_modify_order_fetches_the_side_when_not_given():
    sdk, fake = loaded_sdk()
    fake.order = {'order_id': 'oid-1', 'side': 'ask',
                  'client_order_id': 'cid-1', 'remaining_count': '1.00',
                  'fill_count': '0.00'}
    result = sdk.modify_order('BTCUSDT', 6.49, 2, orderId='oid-1')
    assert result['code'] == 200
    body = fake.last('amend_order')
    assert body['order_id'] == 'oid-1'
    assert body['side'] == 'ask'
    assert body['price'] == '6.4900'
    assert body['count'] == '2.00'


def test_modify_order_skips_an_empty_amendment():
    sdk, fake = loaded_sdk()
    assert sdk.modify_order('BTCUSDT', 6.49, 0, orderId='oid-1',
                            side='bid') == sdk.skip_message
    assert fake.last('amend_order') is None


def test_decrease_order_requires_exactly_one_target():
    sdk, fake = loaded_sdk()
    assert sdk.decrease_order('BTCUSDT', 'oid-1') == sdk.skip_message
    assert sdk.decrease_order('BTCUSDT', 'oid-1', reduceBy=1,
                              reduceTo=2) == sdk.skip_message
    assert fake.last('decrease_order') is None
    sdk.decrease_order('BTCUSDT', 'oid-1', reduceBy=1)
    assert fake.last('decrease_order') == {'order_id': 'oid-1',
                                          'reduce_by': '1.00'}


# ── cache-key hygiene ────────────────────────────────────────────────────

def test_user_scoped_caches_never_carry_the_raw_api_key():
    from nexrade.utils.redis_cache import NullCache
    sdk, _ = make_sdk(api_key='SECRET-KEY-123')
    keys = []

    class SpyCache(NullCache):
        def get_data(self, *args, **kwargs):
            keys.append(args)
            return None

        def save_data(self, *args, **kwargs):
            keys.append(args)
            return True

    sdk.redis_cache = SpyCache()
    sdk.get_balance(0)
    sdk.my_position(0)
    assert keys
    for args in keys:
        assert 'SECRET-KEY-123' not in str(args)


def test_order_normalize_derives_state_from_remaining_counts():
    sdk, _ = make_sdk()
    out = sdk.order_normalize({
        'order_id': 'oid-1', 'client_order_id': 'cid-1',
        'remaining_count': '1.00', 'fill_count': '0.00',
    })
    assert out == {'orderId': 'oid-1', 'externalId': 'cid-1',
                   'avgPrice': 0.0, 'status': 'open'}
    assert sdk.order_normalize({}) is None
