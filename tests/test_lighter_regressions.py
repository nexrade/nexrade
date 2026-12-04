"""Offline regressions for the Lighter futures SDK.

Lighter (zkLighter) is a zk-rollup perps DEX with no api-key string: the
credentials are ``(account_index, api_key_index, api_private_key)``, writes
are L2 transactions signed by a compiled Go signer and POSTed to
``/sendTx``, and ``code: 200`` there means ACCEPTED, not executed.

These tests pin the traps a naive port gets wrong — the margin-fraction
scale, the nonce retry, the candle whitelist, the flat order feed, the
funding-feed filter and the ``(bid, ask)`` tuple order — without touching
the network or requiring the ``lighter`` package.

Run with:
    pytest --ignore=tests/termplot tests/test_lighter_regressions.py -v
    pytest --skip-integration tests/test_lighter_regressions.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.lighter import LighterFutureSdk


def _sdk() -> LighterFutureSdk:
    """Caching off, no error sleep, no network — a fresh instance per test."""
    return LighterFutureSdk({'create_symbol_details': False, 'debug': True,
                             'enable_cache': False, 'error_waiting': 0,
                             'is_show_error': False})


# ── live-shaped fixtures ─────────────────────────────────────────────────────
# orderBookDetails rows: perp ETH (20x ceiling: imf 500 in 1e4 scale),
# perp KIOXIA (a listing with NO quote suffix — the alias-table case), and a
# spot row that must never reach the perp precision map.
_DETAILS = {
    'code': 200,
    'order_book_details': [
        {'market_id': 0, 'symbol': 'ETH', 'market_type': 'perp',
         'status': 'active', 'supported_size_decimals': 4,
         'supported_price_decimals': 2, 'min_base_amount': '0.001',
         'min_quote_amount': '10', 'min_initial_margin_fraction': '500',
         'last_trade_price': '3024.66', 'daily_price_change': '3.66',
         'daily_price_high': '3100.0', 'daily_price_low': '2900.0',
         'daily_base_token_volume': '100.0',
         'daily_quote_token_volume': '300000.0', 'daily_trades_count': '42',
         'mark_price': '3024.5', 'index_price': '3024.4',
         'open_interest': '12.5'},
        {'market_id': 7, 'symbol': 'KIOXIA', 'market_type': 'perp',
         'status': 'active', 'supported_size_decimals': 0,
         'supported_price_decimals': 4, 'min_initial_margin_fraction': '2000',
         'last_trade_price': '5.0'},
        # settlement-stage market — excluded from precision and tickers
        {'market_id': 9, 'symbol': 'OLD', 'market_type': 'perp',
         'status': 'in-settlement', 'supported_size_decimals': 2},
        # spot pair on the same feed — not this SDK's board
        {'market_id': 2048, 'symbol': 'ETHUSDC', 'market_type': 'spot',
         'status': 'active', 'supported_size_decimals': 4},
    ],
}

# orderBookOrders is FLAT individual orders (remaining_base_amount per row).
_BOOK = {
    'code': 200,
    'bids': [
        {'price': '3024.0', 'remaining_base_amount': '0.5'},
        {'price': '3024.0', 'remaining_base_amount': '0.25'},
        {'price': '3023.9', 'remaining_base_amount': '1.0'},
    ],
    'asks': [
        {'price': '3024.4', 'remaining_base_amount': '0.2'},
        {'price': '3024.2', 'remaining_base_amount': '0.3'},
    ],
}

_FUNDING = {
    'code': 200,
    'funding_rates': [
        # the venue-level feed carries other venues' rates for the asset
        {'exchange': 'binance', 'symbol': 'ETH', 'rate': '0.000100'},
        {'exchange': 'lighter', 'symbol': 'ETH', 'rate': '0.000096'},
    ],
}


class _FakeUnauth:
    """Public-side stand-in. Records the params each route was handed."""

    def __init__(self, details=_DETAILS, book=_BOOK, funding=_FUNDING,
                 nonce=1700000000000):
        self.details = details
        self.book = book
        self.funding = funding
        self.nonce = nonce
        self.nonce_calls = 0
        self.candle_params = None
        self.book_params = None
        self.details_params = None

    def get_order_book_details(self, params):
        self.details_params = params
        return self.details

    def get_next_nonce(self, params):
        self.nonce_calls += 1
        return {'code': 200, 'nonce': self.nonce}

    def get_order_book_orders(self, params):
        self.book_params = params
        return self.book

    def get_candles(self, params):
        self.candle_params = params
        return {'code': 200, 'c': [{'t': 1793000000000, 'o': '3000', 'h': '3050',
                                    'l': '2990', 'c': '3024.66', 'v': '1.5',
                                    'V': '4500'}]}

    def get_funding_rates(self, params):
        return self.funding


class _FakeAuth:
    def __init__(self, responses=None):
        self.responses = list(responses or [{'code': 200, 'tx_hash': '0xabc'}])
        self.sent = []

    def send_tx(self, params):
        self.sent.append(params)
        return self.responses.pop(0) if len(self.responses) > 1 \
            else self.responses[0]


class _FakeSigner:
    """Minimal stand-in for the compiled Go signer's sync surface."""

    NIL_MARKET_INDEX = 255
    ORDER_TYPE_LIMIT = 0
    ORDER_TYPE_MARKET = 1
    ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL = 0
    ORDER_TIME_IN_FORCE_GOOD_TILL_TIME = 1
    ORDER_TIME_IN_FORCE_POST_ONLY = 2

    def __init__(self):
        self.leverage_calls = []
        self.order_calls = []

    def sign_update_leverage(self, market_id, fraction, margin_mode,
                             api_key_index=0, nonce=0):
        self.leverage_calls.append(((market_id, fraction, margin_mode),
                                    {'api_key_index': api_key_index,
                                     'nonce': nonce}))
        return (17, '{"tx": "leverage"}', '0xhashlev', None)

    def sign_create_order(self, *args, **kwargs):
        self.order_calls.append((args, kwargs))
        return (14, '{"tx": "order"}', '0xhashord', None)


def _wire(sdk, responses=None, **unauth):
    """Attach both fake sessions and a fake signer; returns them."""
    fake_u = _FakeUnauth(**unauth)
    fake_a = _FakeAuth(responses)
    signer = _FakeSigner()
    sdk.session_unauth = fake_u
    sdk.session_auth = fake_a
    sdk._signer = signer
    sdk._signer_error = ''
    sdk.account_index = 12345
    sdk.api_key_index = 0
    return fake_u, fake_a, signer


# ── envelope ────────────────────────────────────────────────────────────────

def test_is_success_accepts_200_and_0_but_not_business_codes():
    sdk = _sdk()
    assert sdk.is_success({'code': 200, 'ok': True}) is True
    assert sdk.is_success({'code': 0}) is True          # both spellings are success
    assert sdk.is_success({'code': 21109, 'message': 'api key not found'}) is False
    assert sdk.is_success({'error': 'connection reset'}) is False
    assert sdk.is_success([]) is False


# ── symbols ─────────────────────────────────────────────────────────────────

def test_reformat_symbol_resolves_through_the_alias_table():
    sdk = _sdk()
    sdk.session_unauth = _FakeUnauth()
    # A plain listing and one whose native name has no quote suffix at all.
    assert sdk.reformat_symbol('ETHUSDT') == 'ETH'
    assert sdk.reformat_symbol('ETH') == 'ETH'
    assert sdk.reformat_symbol('KIOXIA') == 'KIOXIA'
    assert sdk.reformat_symbol('KIOXIAUSDT') == 'KIOXIA'
    # Unknown listings fall back to the strip-quote rule.
    assert sdk.reformat_symbol('FOOUSDT') == 'FOO'


def test_precision_keys_are_unified_and_skip_non_perp_rows():
    sdk = _sdk()
    sdk.session_unauth = _FakeUnauth()
    config = sdk.get_precision()
    assert set(config) == {'ETHUSDT', 'KIOXIAUSDT'}     # spot + settlement out
    eth = config['ETHUSDT']
    # imf is 1e4-scaled on this route: 500 -> 500/10000 = 5% -> 20x
    assert eth['maxLever'] == 20
    assert eth['minStepPrice'] == pytest.approx(0.01)
    assert eth['minStepQty'] == pytest.approx(0.0001)
    assert eth['mintradeUSDT'] == pytest.approx(10.0)
    assert config['KIOXIAUSDT']['maxLever'] == 5


def test_zero_size_decimals_still_have_a_one_unit_step():
    """`supported_size_decimals: 0` means integer sizes, not an impossible step.

    Emitting a 0 step made `calculate_qty` refuse every whole-unit market.
    """
    sdk = _sdk()
    sdk.session_unauth = _FakeUnauth()
    kioxia = sdk.get_precision()['KIOXIAUSDT']
    assert kioxia['qtyPrecision'] == 0
    assert kioxia['minStepQty'] == pytest.approx(1.0)
    assert kioxia['sizeMultiplier'] == pytest.approx(1.0)


def test_integer_sized_market_is_sizable_at_the_one_unit_step():
    sdk = _sdk()
    sdk.session_unauth = _FakeUnauth()
    got = sdk.calculate_qty('KIOXIAUSDT', 10.0, price=5.0)
    assert got is not None
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['orderQty'] == pytest.approx(2.0)
    assert got['baseQty'] == pytest.approx(2.0)
    assert got['notional'] == pytest.approx(10.0)


# ── market data ─────────────────────────────────────────────────────────────

def test_candle_resolution_whitelist_refuses_unsupported_intervals():
    """Only 1m/5m/15m/30m/1h/4h/12h/1d exist; the venue answers HTTP 200 with
    an EMPTY list for anything else, so the SDK must refuse before sending."""
    sdk = _sdk()
    fake_u, _, _ = _wire(sdk)

    assert sdk.get_klines('ETHUSDT', '3m') == sdk.error_message
    assert sdk.get_klines('ETHUSDT', '6h') == sdk.error_message
    assert sdk.get_kline_normalize('ETHUSDT', '2h') == sdk.error_message
    assert fake_u.candle_params is None                # nothing hit the wire

    assert sdk.is_success(sdk.get_klines('ETHUSDT', '1m'))
    assert fake_u.candle_params['resolution'] == '1m'
    # both boundaries are mandatory on this route
    assert fake_u.candle_params['start_timestamp'] > 0
    assert fake_u.candle_params['end_timestamp'] > 0


def test_orderbook_normalize_aggregates_the_flat_order_feed():
    sdk = _sdk()
    fake_u, _, _ = _wire(sdk)

    book = sdk.get_orderbook_normalize('ETHUSDT', limit=5)

    assert fake_u.book_params['limit'] == 250          # the venue's own cap
    assert book['bids'][0] == [3024.0, pytest.approx(0.75)]   # two orders summed
    assert book['bids'][1] == [3023.9, pytest.approx(1.0)]
    assert book['asks'][0] == [3024.2, pytest.approx(0.3)]    # sorted ASC
    assert book['asks'][1] == [3024.4, pytest.approx(0.2)]


def test_get_bid_ask_returns_bid_first():
    """The repo-wide contract is ``(bid, ask)`` (examples/strategy/* unpack it
    that way); a reversed tuple silently inverts every spread read."""
    sdk = _sdk()
    _wire(sdk)

    bid, ask = sdk.get_bid_ask('ETHUSDT')

    assert bid == pytest.approx(3024.0)
    assert ask == pytest.approx(3024.2)
    assert bid < ask


def test_tickers_project_order_book_details_and_treat_change_as_absolute():
    """``daily_price_change`` is an ABSOLUTE move, not a percentage (reading
    it as a percentage puts the open below the 24h low): open = last - change."""
    sdk = _sdk()
    _wire(sdk)

    raw = next(r for r in sdk.get_tickers()['tickers']
               if r['symbol'] == 'ETHUSDT')
    rec = next(t for t in sdk.get_tickers_normalize() if t['symbol'] == 'ETHUSDT')

    assert rec['lastPrice'] == pytest.approx(3024.66)
    assert rec['openPrice'] == pytest.approx(3021.0)          # 3024.66 - 3.66
    assert rec['priceChange'] == pytest.approx(3.66)
    assert rec['priceChangePercent'] == pytest.approx(3.66 / 3021.0 * 100.0)
    assert rec['quoteVolume'] == pytest.approx(300000.0)
    # mark/index/open-interest are projections of the same row, carried in the
    # raw board (the unified ticker schema has no slots for them)
    assert raw['markPrice'] == pytest.approx(3024.5)
    assert raw['indexPrice'] == pytest.approx(3024.4)
    assert raw['openInterest'] == pytest.approx(12.5)
    # no bulk book route exists — the board legitimately carries zeros
    assert rec['bidPrice'] == 0 and rec['askPrice'] == 0
    assert 'OLDUSDT' not in {t['symbol'] for t in sdk.get_tickers_normalize()}


def test_funding_rate_keeps_only_the_lighter_row():
    sdk = _sdk()
    _wire(sdk)

    row = sdk.get_funding_rate('ETHUSDT')

    assert row['exchange'] == 'lighter'
    assert row['rate'] == '0.000096'
    assert sdk.get_funding_rate('KIOXIAUSDT') == sdk.error_message


# ── signing ─────────────────────────────────────────────────────────────────

def test_set_leverage_signs_the_initial_margin_fraction_in_percent_scale():
    """The UpdateLeverage tx takes 10000/leverage (20x -> 500), NOT 20 and not
    10**9. ``marginMode`` rides the same tx as 0 (cross) / 1 (isolated)."""
    sdk = _sdk()
    _, fake_a, signer = _wire(sdk)

    assert sdk.is_success(sdk.set_leverage('ETHUSDT', 20))
    (market_id, fraction, margin_mode), kwargs = signer.leverage_calls[0]
    assert (market_id, fraction, margin_mode) == (0, 500, 0)
    assert kwargs['nonce'] == 1700000000000
    assert fake_a.sent[0]['tx_type'] == 17

    assert sdk.is_success(sdk.set_leverage('ETHUSDT', 5, marginMode='isolated'))
    (market_id, fraction, margin_mode), _ = signer.leverage_calls[1]
    assert (fraction, margin_mode) == (2000, 1)


def test_send_tx_refetches_the_nonce_once_on_21104():
    """21104 (invalid nonce) is deliberately NOT in the taxonomy: the send path
    refetches /nextNonce and re-signs once instead of skipping the order."""
    sdk = _sdk()
    fake_u, fake_a, signer = _wire(
        sdk, responses=[{'code': 21104, 'message': 'invalid nonce'},
                        {'code': 200, 'tx_hash': '0xdef'}])

    out = sdk.set_leverage('ETHUSDT', 20)

    assert sdk.is_success(out)
    assert out['tx_hash'] == '0xdef'
    assert fake_u.nonce_calls == 2                     # refetched
    assert len(signer.leverage_calls) == 2             # re-signed
    assert len(fake_a.sent) == 2


def test_place_order_echoes_the_generated_client_order_index():
    """sendTx returns no order id, so the SDK generates a uint48 client order
    index and echoes it for the chasing loops to poll by."""
    sdk = _sdk()
    fake_u, _, signer = _wire(sdk, responses=[{'code': 200, 'tx_hash': '0xff'}])

    out = sdk.place_order('ETHUSDT', 0.01, 3024.0, 'BUY', False)

    assert sdk.is_success(out)
    client_index = out['client_order_index']
    assert 0 < client_index < (1 << 48)                # uint48
    assert out['order_index'] is None
    args, kwargs = signer.order_calls[0]
    # (market_id, client_order_index, base_amount, price_int, is_ask, ...)
    assert args[0] == 0 and args[1] == client_index
    assert args[2] == 100                              # 0.01 / 1e-4
    assert args[3] == 302400                           # 3024.00 / 1e-2
    assert args[4] == 0                                # BUY -> not an ask
    assert fake_u.book_params is None                  # limit order, no book read


def test_client_order_index_is_unique_within_a_millisecond():
    sdk = _sdk()
    first, second = sdk._next_client_order_index(), sdk._next_client_order_index()
    assert first != second
    assert first < (1 << 48) and second < (1 << 48)


# ── sentinels ───────────────────────────────────────────────────────────────

def test_public_methods_never_raise_on_an_unknown_market():
    sdk = _sdk()
    _wire(sdk)
    assert sdk.get_price('NOPEUSDT') == 0
    assert sdk.get_bid_ask('NOPEUSDT') == (0, 0)
