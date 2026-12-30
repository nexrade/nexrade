"""Offline regressions for the trade.xyz futures SDK.

trade.xyz is Hyperliquid's HIP-3 builder dex ``xyz``: same signing, same
order schema, same candle set, but its own universe and its own asset-id
offset (``110000 + <position in perpDexs> * 10000 + <index>``).

These tests pin the parts that a naive port would get wrong — the offset,
the ``xyz:`` coin prefix, the per-market margin mode and the order id
format — without touching the network.
"""

from __future__ import annotations

import re

import pytest

import nexrade
from nexrade.sdk.errors import (
    INSUFFICIENT_FUNDS,
    INVALID_PRICE,
    POST_ONLY_REJECTED,
    RISK_LIMIT_EXCEEDED,
)
from nexrade.sdk.future import hyperliquid as hl_mod
from nexrade.sdk.future import tradexyz as tx_mod

OFFSET = 110000
NVDA_ID = OFFSET + 2  # xyz:NVDA is universe index 2 in the live dex

META = {
    'universe': [
        {'name': 'xyz:XYZ100', 'szDecimals': 4, 'maxLeverage': 30},
        {'name': 'xyz:TSLA', 'szDecimals': 3, 'maxLeverage': 20},
        {'name': 'xyz:NVDA', 'szDecimals': 3, 'maxLeverage': 20},
        {'name': 'xyz:HOOD', 'szDecimals': 3, 'maxLeverage': 10,
         'onlyIsolated': True, 'marginMode': 'noCross'},
    ],
}

PERP_DEXES = [None, {'name': 'xyz'}, {'name': 'other'}]

CTXS_PAIR = [
    META,
    [
        {'funding': '0.0', 'openInterest': '1.0', 'prevDayPx': '100.0',
         'dayNtlVlm': '10.0', 'dayBaseVlm': '5.0', 'oraclePx': '101.0',
         'markPx': '102.0', 'midPx': '101.5', 'impactPxs': ['101.4', '101.6']},
        {'funding': '0.0', 'openInterest': '1.0', 'prevDayPx': '200.0',
         'dayNtlVlm': '10.0', 'dayBaseVlm': '5.0', 'oraclePx': '201.0',
         'markPx': '202.0', 'midPx': '201.5', 'impactPxs': ['201.4', '201.6']},
        {'funding': '0.0', 'openInterest': '1.0', 'prevDayPx': '300.0',
         'dayNtlVlm': '10.0', 'dayBaseVlm': '5.0', 'oraclePx': '301.0',
         'markPx': '302.0', 'midPx': '301.5', 'impactPxs': ['301.4', '301.6']},
        {'funding': '0.0', 'openInterest': '1.0', 'prevDayPx': '400.0',
         'dayNtlVlm': '10.0', 'dayBaseVlm': '5.0', 'oraclePx': '401.0',
         'markPx': '402.0', 'midPx': '401.5', 'impactPxs': ['401.4', '401.6']},
    ],
]


class FakeApi:
    """Stand-in for the REST client — records calls, returns canned data."""

    dex = ''

    def __init__(self, *, meta=None, perp_dexs=None, ctxs=None, book=None,
                 candles=None, dex='', raise_on=None):
        self.meta = meta
        self.perp_dexs = perp_dexs
        self.ctxs = ctxs
        self.book = book
        self.candles = candles or []
        self.dex = dex
        self.raise_on = raise_on or {}
        self.calls = []

    def get_meta(self, params):
        self.calls.append(('get_meta', dict(params)))
        return self.meta

    def get_perp_dexs(self, params):
        self.calls.append(('get_perp_dexs', dict(params)))
        return self.perp_dexs

    def get_meta_and_asset_ctxs(self, params):
        self.calls.append(('get_meta_and_asset_ctxs', dict(params)))
        return self.ctxs

    def get_orderbook(self, params):
        self.calls.append(('get_orderbook', dict(params)))
        return self.book

    def get_trades(self, params):
        self.calls.append(('get_trades', dict(params)))
        return []

    def get_kline(self, params):
        self.calls.append(('get_kline', dict(params)))
        return self.candles

    def set_leverage(self, params):
        self.calls.append(('set_leverage', dict(params)))
        return {'status': 'ok'}

    def place_order(self, params):
        self.calls.append(('place_order', dict(params)))
        if 'place_order' in self.raise_on:
            return {'error': self.raise_on['place_order']}
        return {'status': 'ok'}

    def cancel_order(self, params):
        self.calls.append(('cancel_order', dict(params)))
        return {'status': 'ok'}

    def get_open_orders(self, params):
        self.calls.append(('get_open_orders', dict(params)))
        return self.open_orders

    open_orders = []


def make_sdk(**overrides):
    """A tradexyz SDK wired to a FakeApi and a NullCache (no Redis)."""
    cfg = {'enable_cache': False, 'is_show_error': False, 'timeout': 1}
    cfg.update(overrides)
    sdk = tx_mod.TradexyzFutureSdk(cfg)
    fake = FakeApi(meta=META, perp_dexs=PERP_DEXES, ctxs=CTXS_PAIR,
                   book={'levels': [[{'px': '100.0', 'sz': '1.0'}],
                                    [{'px': '101.0', 'sz': '1.0'}]]},
                   dex='xyz')
    sdk.session_unauth = fake
    sdk.session_auth = fake
    return sdk, fake


# ── registration / public API ────────────────────────────────────────────

def test_registry_entry():
    from nexrade.sdk.future.nexrade import _REGISTRY
    assert 'tradexyz' in _REGISTRY
    assert _REGISTRY['tradexyz'] == (
        'nexrade.sdk.future.tradexyz', 'TradexyzFutureSdk')


def test_lazy_public_api():
    assert nexrade.TradexyzFuture is tx_mod.TradexyzFutureSdk
    assert nexrade.tradexyz_future is tx_mod.TradexyzFutureSdk
    assert nexrade.future_exchange('tradexyz', {'enable_cache': False}).exchange == 'tradexyz'


def test_cache_key_is_namespaced():
    """tradexyz and hyperliquid must never share a Redis namespace."""
    sdk, _ = make_sdk()
    assert sdk.exchange == 'tradexyz'
    assert sdk._cache_key() == 'tradexyz-FUTURE'
    hl = hl_mod.HyperliquidFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert hl.exchange == 'hyperliquid'
    assert hl._cache_key() == 'hyperliquid-FUTURE'
    assert hl.dex == ''


def test_venue_flags():
    sdk, _ = make_sdk()
    assert sdk.dex == 'xyz'
    assert sdk.is_hedge_mode is False
    assert sdk.EXCHANGE_INFO['type'] == 'DEX'
    assert sdk.EXCHANGE_INFO['supports_testnet'] == 'false'
    assert sdk.EXCHANGE_INFO['exchange'] == 'tradexyz'
    assert sdk.session_unauth.dex == 'xyz'
    assert sdk.session_auth.dex == 'xyz'


def test_predicate_is_inherited_from_the_hyperliquid_base():
    """trade.xyz is the same venue, so it reuses Hyperliquid's is_success.

    The gateway-error guard lives in that predicate, so inheriting it is
    what keeps a nexrade_req transport failure from reading as success.
    """
    assert 'is_success' not in tx_mod.TradexyzFutureSdk.__dict__
    assert tx_mod.TradexyzFutureSdk.is_success is hl_mod.HyperliquidFutureSdk.is_success
    sdk, _ = make_sdk()
    for envelope in ({'error': 'timeout'},
                     {'error': 'all proxy attempts failed'},
                     {'error': 'upstream response body could not be read'}):
        assert sdk.is_success(envelope) is False
    assert sdk.is_success({'status': 'ok'}) is True


# ── symbol / asset-id mapping ─────────────────────────────────────────────

def test_reformat_symbol_is_idempotent():
    sdk, _ = make_sdk()
    assert sdk.reformat_symbol('NVDA') == 'xyz:NVDA'
    assert sdk.reformat_symbol('nvda') == 'xyz:NVDA'
    assert sdk.reformat_symbol('xyz:NVDA') == 'xyz:NVDA'
    assert sdk.reformat_symbol('xyz:nvda') == 'xyz:NVDA'
    # The main-dex SDK is the identity.
    hl = hl_mod.HyperliquidFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert hl.reformat_symbol('BTC') == 'BTC'


@pytest.mark.parametrize('symbol,key', [
    ('NVDA', 'NVDA'), ('nvda', 'NVDA'), ('xyz:NVDA', 'NVDA'),
    ('xyz:nvda', 'NVDA'), ('xyz:NVDA', 'NVDA'),
])
def test_asset_key_collapses_spellings(symbol, key):
    sdk, _ = make_sdk()
    assert sdk._asset_key(symbol) == key


def test_dex_offset_is_first_builder_dex():
    """`xyz` is perpDexs[1] → offset 110000 (the first builder dex)."""
    sdk, fake = make_sdk()
    assert sdk._dex_offset() == OFFSET
    assert ('get_perp_dexs', {}) in fake.calls


def test_dex_offset_second_builder_dex():
    """A later dex adds 10000 per position — the dex name alone is not enough."""
    sdk, _ = make_sdk(dex='other')
    assert sdk._dex_offset() == OFFSET + 10000


def test_dex_offset_missing_listing_falls_back():
    sdk, fake = make_sdk()
    fake.perp_dexs = None
    assert sdk._dex_offset() == OFFSET


def test_asset_ids_carry_the_offset():
    sdk, _ = make_sdk()
    assert sdk._get_asset_id('NVDA') == NVDA_ID
    assert sdk._get_asset_id('xyz:NVDA') == NVDA_ID
    assert sdk._get_asset_id('XYZ100') == OFFSET
    assert sdk._get_asset_id('HOOD') == OFFSET + 3


def test_main_dex_asset_ids_are_unchanged():
    """The refactor must not shift the main dex's 0..N numbering."""
    hl = hl_mod.HyperliquidFutureSdk({'enable_cache': False, 'is_show_error': False})
    assert hl._dex_offset() == 0
    assert hl.reformat_symbol('BTC') == 'BTC'
    assert hl._asset_key('BTC') == 'BTC'


def test_precision_is_keyed_by_bare_name():
    sdk, _ = make_sdk()
    prec = sdk.get_precision('NVDA', -1)
    assert list(prec) == ['NVDA']
    assert prec['NVDA']['asset_id'] == NVDA_ID
    assert prec['NVDA']['qtyPrecision'] == 3
    assert prec['NVDA']['pricePrecision'] == 3
    assert prec['NVDA']['maxLever'] == 20


def test_precision_accepts_the_prefixed_spelling():
    sdk, _ = make_sdk()
    assert list(sdk.get_precision('xyz:NVDA', -1)) == ['NVDA']


def test_precision_carries_the_venues_sizing_and_price_rules():
    """Hyperliquid publishes only szDecimals; the unified names are aliases.

    Sizes are base-asset units (no contract multiplier), the tick price is
    the same step as ``minStepPrice``, a price may carry at most five
    significant figures, and $10 is the venue's minimum order value.
    """
    sdk, _ = make_sdk()
    entry = sdk.get_precision('NVDA', -1)['NVDA']
    assert entry['qtyStep'] == entry['minStepQty'] == 10 ** -3
    assert entry['minQty'] == entry['minStepQty']
    assert entry['tickSize'] == entry['minStepPrice']
    assert entry['priceSigFigs'] == 5
    assert entry['minTradeUSDT'] == entry['mintradeUSDT'] == 10.0
    # Unit-sized: a contract multiplier would make the venue look like a
    # contract venue to every sizing consumer.
    assert tx_mod.EXCHANGE_INFO['quantity_type'] == 'unit'
    assert tx_mod.EXCHANGE_INFO['contract_size_field'] is None


# ── wire names ────────────────────────────────────────────────────────────

def test_market_data_reads_send_the_prefixed_coin():
    sdk, fake = make_sdk()
    assert sdk.get_price('NVDA') == 101.0
    assert fake.calls[-1] == ('get_orderbook', {'symbol': 'xyz:NVDA'})
    assert sdk.get_orderbook_normalize('NVDA', limit=2)['bids'][0][0] == 100.0
    assert fake.calls[-1] == ('get_orderbook', {'symbol': 'xyz:NVDA'})
    assert sdk.get_market_trades('NVDA') == []
    assert fake.calls[-1] == ('get_trades', {'symbol': 'xyz:NVDA'})


def test_tickers_keep_raw_names_and_normalize_to_usd_pairs():
    sdk, _ = make_sdk()
    raw = sdk.get_tickers(-1)
    assert set(raw) == {'XYZ100', 'TSLA', 'NVDA', 'HOOD'}
    norm = sdk.get_tickers_normalize(-1)
    assert {n['symbol'] for n in norm} == {'XYZ100USD', 'TSLAUSD', 'NVDAUSD', 'HOODUSD'}
    nvda = next(n for n in norm if n['symbol'] == 'NVDAUSD')
    assert nvda['lastPrice'] == 301.5
    assert nvda['bidPrice'] == 301.4
    assert nvda['askPrice'] == 301.6
    assert nvda['openPrice'] == 300.0


# ── orders ────────────────────────────────────────────────────────────────

def test_placed_order_uses_the_builder_asset_id():
    sdk, fake = make_sdk()
    res = sdk.place_order('NVDA', 1.0, 160.0, 'BUY', False)
    assert res == {'status': 'ok'}
    params = fake.calls[-1][1]
    assert params['asset_id'] == NVDA_ID
    assert params['is_buy'] is True


def test_generated_cloid_is_a_128_bit_hex_string():
    """Hyperliquid rejects a free-form cloid — it must be 0x + 32 hex."""
    sdk, fake = make_sdk()
    sdk.place_order('NVDA', 1.0, 160.0, 'BUY', False)
    cloid = fake.calls[-1][1]['cloid']
    assert isinstance(cloid, str)
    assert re.fullmatch(r'0x[0-9a-f]{32}', cloid), cloid


def test_supplied_cloid_is_passed_through():
    sdk, fake = make_sdk()
    sdk.place_order('NVDA', 1.0, 160.0, 'BUY', False, clientOid='0x' + 'b' * 32)
    assert fake.calls[-1][1]['cloid'] == '0x' + 'b' * 32


def test_pending_orders_filter_on_bare_name():
    """frontendOpenOrders returns the prefixed coin; callers pass the bare one."""
    sdk, fake = make_sdk()
    fake.get_open_orders = lambda params: [
        {'coin': 'xyz:NVDA', 'oid': 1, 'side': 'B'},
        {'coin': 'xyz:TSLA', 'oid': 2, 'side': 'B'},
    ]
    assert [o['oid'] for o in sdk.get_pending_orders('NVDA', -1)] == [1]
    assert [o['oid'] for o in sdk.get_pending_orders('xyz:NVDA', -1)] == [1]


def test_cancel_side_orders_matches_the_prefixed_coin():
    sdk, fake = make_sdk()
    fake.get_open_orders = lambda params: [
        {'coin': 'xyz:NVDA', 'oid': 1, 'side': 'B', 'limitPx': '1.0',
         'reduceOnly': False},
        {'coin': 'xyz:NVDA', 'oid': 2, 'side': 'A', 'limitPx': '1.0',
         'reduceOnly': False},
    ]
    fake.cancel_order = lambda params: (
        fake.calls.append(('cancel_order', dict(params))) or {'status': 'ok'})
    sdk.cancel_side_orders('NVDA', reduce=False, side='BUY', all_order=fake.get_open_orders(None))
    cancels = [c for c in fake.calls if c[0] == 'cancel_order']
    assert [c[1]['order_id'] for c in cancels] == [1]
    assert cancels[0][1]['asset_id'] == NVDA_ID


# ── per-market margin mode ────────────────────────────────────────────────

def test_margin_mode_is_read_from_market_meta():
    sdk, _ = make_sdk()
    assert sdk._market_margin_mode('NVDA') == 'cross'
    assert sdk._market_margin_mode('HOOD') == 'isolated'


def test_set_leverage_defaults_to_the_market_mode():
    sdk, fake = make_sdk()
    assert sdk.set_leverage('NVDA', 5) == {'status': 'ok'}
    assert fake.calls[-1][1]['is_cross'] is True
    assert sdk.set_leverage('HOOD', 5) == {'status': 'ok'}
    assert fake.calls[-1][1]['is_cross'] is False


def test_set_leverage_can_be_forced():
    sdk, fake = make_sdk()
    sdk.set_leverage('NVDA', 5, margin_mode='isolated')
    assert fake.calls[-1][1]['is_cross'] is False
    sdk.set_leverage('HOOD', 5, margin_mode='cross')
    assert fake.calls[-1][1]['is_cross'] is True


# ── error taxonomy ────────────────────────────────────────────────────────

@pytest.mark.parametrize('message,expected', [
    ('Insufficient margin to place order.', INSUFFICIENT_FUNDS),
    ('Price must be divisible by tick size.', INVALID_PRICE),
    ('Post only order would have immediately matched,', POST_ONLY_REJECTED),
    ('Open interest cap exceeded for xyz:NVDA', RISK_LIMIT_EXCEEDED),
])
def test_venue_rejections_skip(message, expected):
    sdk, _ = make_sdk(debug=True)
    got = sdk._default_handle_error('place_order', message)
    assert got == sdk.skip_message
    assert sdk.last_error_class == expected


def test_unknown_error_is_retryable():
    sdk, _ = make_sdk(debug=True)
    got = sdk._default_handle_error('place_order', 'some transport hiccup')
    assert got == sdk.error_message


def test_order_rejection_routes_to_skip_not_retry():
    sdk, fake = make_sdk(debug=True)
    fake.raise_on = {'place_order': 'Insufficient margin to place order.'}
    assert sdk.place_order('NVDA', 1.0, 160.0, 'BUY', False) == sdk.skip_message
    assert sdk.last_error_class == INSUFFICIENT_FUNDS


# ── candle set ────────────────────────────────────────────────────────────

def test_timeframes_match_the_live_venue():
    """Live-verified 2026-11: 8h/1M exist; 6h is rejected with a 422."""
    tfs = tx_mod._TIMEFRAME_MAP
    assert '6h' not in tfs
    for tf in ('1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '8h',
               '12h', '1d', '3d', '1w', '1M'):
        assert tf in tfs, tf
        assert tfs[tf] == tf
    assert tx_mod._TIMEFRAME_MAP == hl_mod._TIMEFRAME_MAP


def test_kline_reads_send_the_prefixed_coin_and_interval():
    sdk, fake = make_sdk()
    fake.candles = [
        {'t': 1, 'o': '1', 'h': '2', 'l': '0.5', 'c': '1.5', 'v': '9', 'n': 3},
    ]
    out = sdk.get_kline_normalize('NVDA', '8h', limit=1)
    assert fake.calls[-1][1]['symbol'] == 'xyz:NVDA'
    assert fake.calls[-1][1]['interval'] == '8h'
    assert out[0][1:] == [1.0, 2.0, 0.5, 1.5, 9.0, 0.0, 3]
    # 6h is not a venue interval — refuse it instead of shipping a 422.
    assert sdk.get_kline_normalize('NVDA', '6h') == sdk.error_message
