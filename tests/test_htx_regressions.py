"""
HTX regression tests — three defect classes found against the live venue.

**1. Present-but-null fields.** HTX returns keys that exist with a ``null``
value. ``dict.get(key, default)`` only substitutes the default when the key
is MISSING, so ``int(data.get('next_funding_time', 0))`` handed ``int`` a
``None`` and raised ``TypeError``. ``next_funding_time`` is null on all 378
live contracts, so this fired on every funding lookup, not just odd ones.

**2. ``volume`` sent as a float.** HTX's order route takes an INTEGER contract
count (quoted as a string on V5) and answers ``err_code 1067 / "The volume
field is invalid. Please re-enter."`` for a float — including ``9.0`` for a
whole 9, because ``json.dumps`` preserves the float type. ``place_order``
built ``float(size)``, so every order on the venue failed, and it contradicted
``get_precision``'s own ``qtyPrecision: 0`` ("HTX rejects a fractional
volume"). No HTX live-probe script existed, which is why it survived.

**3. The v1 -> V5 retirement.** HTX retired the v1 linear-swap trading routes
for live accounts (``err_code 6023``) and moved the whole trading/account half
to ``/v5/...`` at the host root. Two of the response-shape changes are
silent killers rather than errors: ``state`` replaced the numeric ``status``
(so every order read as "neither filled nor dead" and ``open_position_fill``
cancel/re-created forever) and ``position_side`` names the POSITION rather
than the order side (so every close was submitted as an open on the opposite
leg). The V5 cases below pin the routes, the field mapping and the sentinels.

These are offline unit tests: the network layer is stubbed, no API is hit.

Run with:
    pytest --ignore=tests/termplot tests/test_htx_regressions.py -v
    # Offline:
    pytest --skip-integration tests/test_htx_regressions.py -v
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.htx import HTXFutureSdk


def _sdk() -> HTXFutureSdk:
    """An unauthenticated client with caching off — no API, no Redis."""
    return HTXFutureSdk({'create_symbol_details': False, 'debug': True,
                         'enable_cache': False})


def _auth(returns=None, capture: Dict[str, Any] = None, **methods):
    """A stand-in for ``sdk.session_auth``.

    Each named method records the params it was handed into ``capture`` (keyed
    by method name) and answers ``returns`` — a V5 success envelope by default.
    Methods are listed by name so a test stubs only what it exercises and a
    mis-spelled name surfaces as an ``AttributeError`` rather than a silent
    no-op that lets the test pass for the wrong reason.
    """
    payload = {'code': 200, 'data': {}} if returns is None else returns

    def _make(name):
        # A staticmethod reached through an INSTANCE attribute drops the
        # instance, so this takes exactly the params the SDK passes.
        def _call(params=None):
            if capture is not None:
                capture[name] = params
            return payload
        return staticmethod(_call)

    for name in methods:
        methods[name] = _make(name)
    return type('_S', (), methods)()


# The exact ``swap_funding_rate`` payload that surfaced the crash, captured
# live from AMGN-USDT: both ``estimated_rate`` and ``next_funding_time`` are
# present and null.
_NULL_FUNDING_PAYLOAD: Dict[str, Any] = {
    'status': 'ok',
    'data': {
        'estimated_rate': None,
        'funding_rate': '0E-18',
        'contract_code': 'AMGN-USDT',
        'symbol': 'AMGN',
        'fee_asset': 'USDT',
        'funding_time': '1791043200000',
        'next_funding_time': None,
        'trade_partition': 'USDT',
    },
    'ts': 1791030587618,
}


# --------------------------------------------------------------------------
# get_funding_rate_normalize
# --------------------------------------------------------------------------

@pytest.mark.parametrize("payload,expected_rate,expected_next", [
    # The next cycle is null, but funding_time is still upcoming.
    (_NULL_FUNDING_PAYLOAD, 0.0, 1791043200000),
    ({'status': 'ok', 'data': {'funding_time': '1791043200000',
                               'next_funding_time': '1791072000000'}}, 0.0, 1791043200000),
    ({'status': 'ok', 'data': {'funding_time': '1791014400000',
                               'next_funding_time': None}}, 0.0, 0),
    # Null rate as well as null next-funding.
    ({'status': 'ok', 'data': {'funding_rate': None, 'next_funding_time': None}},
     0.0, 0),
    # Key genuinely absent — the case .get(default) was always right about.
    ({'status': 'ok', 'data': {}}, 0.0, 0),
    ({'status': 'ok', 'data': None}, 0.0, 0),
    # No data key at all.
    ({'status': 'ok'}, 0.0, 0),
    # Healthy payload still parses, and the scientific-notation zero
    # ('0E-18') is a real zero rate, not a missing one.
    ({'status': 'ok', 'data': {'funding_rate': '0E-18', 'next_funding_time': None}},
     0.0, 0),
    ({'status': 'ok',
      'data': {'funding_rate': '0.000512', 'next_funding_time': '1791043200000'}},
     0.000512, 1791043200000),
])
def test_funding_rate_normalize_survives_nulls(payload, expected_rate, expected_next, monkeypatch):
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: _NULL_FUNDING_PAYLOAD['ts'] / 1000)
    sdk = _sdk()
    sdk.get_funding_rate = lambda symbol: payload

    out = sdk.get_funding_rate_normalize('BTCUSDT')

    # Must be the normalized dict, never the error sentinel.
    assert out != sdk.error_message
    assert out['funding_rate'] == expected_rate
    assert out['next_funding_time'] == expected_next


def test_funding_rate_normalize_still_sentinels_on_hard_failure():
    """A genuine API failure is unchanged — still the sentinel, not a dict."""
    sdk = _sdk()
    sdk.get_funding_rate = lambda symbol: {'status': 'error',
                                            'err-code': 'invalid-parameter',
                                            'err-msg': 'contract not found'}
    assert sdk.get_funding_rate_normalize('NOPEUSDT') == sdk.error_message


# --------------------------------------------------------------------------
# get_kline_normalize
# --------------------------------------------------------------------------

def test_kline_normalize_keeps_series_when_one_candle_is_nulled():
    """One nulled candle must not cost the caller the other bars.

    HTX nulls individual OHLC fields on contracts with thin history. The
    old code had no per-row guard, so a single None aborted the whole
    fetch and returned the error sentinel.
    """
    sdk = _sdk()
    sdk.get_klines = lambda *a, **k: {'status': 'ok', 'data': [
        {'id': '1791030000000', 'open': '1.0', 'high': '2.0', 'low': '0.5',
         'close': '1.5', 'amount': '10', 'trade_turnover': '15', 'count': None},
        {'id': '1791030060000', 'open': None, 'high': None, 'low': None,
         'close': None, 'amount': None, 'trade_turnover': None, 'count': 5},
        {'id': '1791030120000', 'open': '1.5', 'high': '3.0', 'low': '1.0',
         'close': '2.5', 'amount': '12', 'trade_turnover': '30', 'count': 7},
    ]}

    rows: List[list] = sdk.get_kline_normalize('BTCUSDT', '1m')

    assert rows != sdk.error_message
    assert len(rows) == 3, "a nulled candle dropped the entire series"

    # Nulls coerce to the neutral 0.0, every row keeps the 8-field schema.
    for row in rows:
        assert len(row) == 8
        assert all(isinstance(v, (int, float)) for v in row)

    # The healthy rows are untouched — the fix does not rewrite real data.
    assert rows[0] == [1791030000000, 1.0, 2.0, 0.5, 1.5, 10.0, 15.0, 0]
    assert rows[2] == [1791030120000, 1.5, 3.0, 1.0, 2.5, 12.0, 30.0, 7]


def test_kline_normalize_still_promotes_seconds_to_milliseconds():
    """Guarding the nulls must not disturb the seconds->ms normalization."""
    sdk = _sdk()
    sdk.get_klines = lambda *a, **k: {'status': 'ok', 'data': [
        {'id': '1791030000', 'open': '1', 'high': '2', 'low': '0.5',
         'close': '1.5', 'amount': '10', 'count': 3},
    ]}
    rows = sdk.get_kline_normalize('BTCUSDT', '1m')
    assert rows[0][0] == 1791030000000


# --------------------------------------------------------------------------
# get_funding_rates (bulk)
# --------------------------------------------------------------------------

def _batch_payload() -> Dict[str, Any]:
    """A trimmed copy of the live ``swap_batch_funding_rate`` response.

    Field shape and the always-null ``next_funding_time`` are verbatim.
    """
    def row(contract: str, rate: str) -> Dict[str, Any]:
        return {'estimated_rate': None, 'funding_rate': rate,
                'contract_code': contract, 'symbol': contract.split('-')[0],
                'fee_asset': 'USDT', 'funding_time': '1791043200000',
                'next_funding_time': None, 'trade_partition': 'USDT'}
    return {'status': 'ok', 'ts': 1791031525371, 'data': [
        row('BTC-USDT', '-0.000069404883153724'),
        row('DOGE-USDT', '-0.000913'),
        row('KUAISHOU-USDT', '0.003820'),
        row('AMGN-USDT', '0E-18'),
    ]}


def test_get_funding_rates_keys_unified_and_survives_nulls(monkeypatch):
    sdk = _sdk()
    payload = _batch_payload()
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: payload['ts'] / 1000)
    payload['data'][1]['funding_time'] = '1791014400000'
    payload['data'][2]['funding_time'] = None
    sdk.session_unauth = type('_S', (), {
        'get_batch_funding_rate': lambda self, params: payload})()

    rates = sdk.get_funding_rates()

    # Native BTC-USDT must be keyed BTCUSDT so it lines up with an assignment.
    assert sorted(rates) == ['AMGNUSDT', 'BTCUSDT', 'DOGEUSDT', 'KUAISHOUUSDT']
    assert rates['BTCUSDT']['funding_rate'] == pytest.approx(-0.000069404883153724)
    # The scientific-notation zero is a real 0.0 rate, not a missing one.
    assert rates['AMGNUSDT']['funding_rate'] == 0.0
    # funding_time is usable even when next_funding_time is null.
    assert rates['BTCUSDT']['next_funding_time'] == 1791043200000
    assert rates['AMGNUSDT']['next_funding_time'] == 1791043200000
    assert rates['DOGEUSDT']['next_funding_time'] == 0
    assert rates['KUAISHOUUSDT']['next_funding_time'] == 0
    # Percent scale the grid compares on (>0.3% excluded).
    assert rates['KUAISHOUUSDT']['funding_rate'] * 100 == pytest.approx(0.382)


def test_get_funding_rates_returns_empty_dict_not_sentinel_on_failure():
    """Callers iterate this map, so a failure must not yield {'msg': 'failed'}.

    ``log_error(e) or {}`` looks right but is not — ``error_message`` is a
    truthy dict, so it passes straight through and the grid would pick up a
    bogus ``'msg'`` symbol.
    """
    sdk = _sdk()
    sdk.session_unauth = type('_S', (), {
        'get_batch_funding_rate': lambda self, params: {'status': 'error'}})()

    out = sdk.get_funding_rates()

    assert out == {}
    assert out != sdk.error_message


def test_get_funding_rates_skips_junk_rows():
    sdk = _sdk()
    payload = _batch_payload()
    payload['data'] = payload['data'] + [
        {'contract_code': '', 'funding_rate': '0.001'},   # no symbol
        'not-a-dict',
        None,
    ]
    sdk.session_unauth = type('_S', (), {
        'get_batch_funding_rate': lambda self, params: payload})()

    assert sorted(sdk.get_funding_rates()) == ['AMGNUSDT', 'BTCUSDT',
                                                'DOGEUSDT', 'KUAISHOUUSDT']


def test_get_funding_rates_empty_data_returns_empty_map():
    sdk = _sdk()
    sdk.session_unauth = type('_S', (), {
        'get_batch_funding_rate': lambda self, params: {'status': 'ok', 'data': []}})()
    assert sdk.get_funding_rates() == {}


def test_get_funding_rates_never_touches_the_cache():
    """Deliberately uncached — every call must hit the wire.

    Funding rates re-base on a venue schedule and a stale rate is worse than
    a fresh request, so this method takes no ``delay`` and must neither read
    nor write redis. Pinned because a stale-rate failure mode is silent: the
    numbers look plausible.
    """
    import inspect

    sdk = _sdk()

    # No delay knob to misuse...
    assert list(inspect.signature(sdk.get_funding_rates).parameters) == []

    calls = []

    class _Tripwire:
        """Any cache access at all is a failure."""

        def __getattr__(self, name):
            raise AssertionError(f'get_funding_rates touched redis_cache.{name}')

    payload = _batch_payload()
    sdk.redis_cache = _Tripwire()
    sdk.session_unauth = type('_S', (), {
        'get_batch_funding_rate': lambda self, params: (
            calls.append(1) or payload)})()

    first = sdk.get_funding_rates()
    second = sdk.get_funding_rates()

    # ...and two consecutive calls make two requests, never a cache hit.
    assert len(calls) == 2
    assert first == second


# --------------------------------------------------------------------------
# place_order volume typing
# --------------------------------------------------------------------------

def test_place_order_sends_volume_as_a_whole_number_string():
    """HTX V5 types ``volume`` as a STRING holding a whole contract count.

    The wire form is what the venue parses, and it is unforgiving: a float —
    even a whole-valued one — comes back as ``code 1067 / "The volume field is
    invalid"`` because ``json.dumps`` preserves ``9.0`` as a float. V5 wants a
    string, so assert on the serialized payload rather than the Python type.
    """
    import json as _json

    sdk = _sdk()
    captured = {}

    def _capture(params):
        captured['params'] = params
        return {'code': 200, 'data': {'order_id': '12345'}}

    sdk.session_auth = type('_S', (), {'place_order': staticmethod(_capture)})()

    sdk.place_order('PENGUSDT', 9, 63.20, 'sell', False, clientOid='LIMITPENGUSDT1')

    volume = captured['params']['volume']
    assert isinstance(volume, str) and volume == '9', \
        f'volume must be a whole-number string, got {volume!r}'
    # The literal wire text must not carry a decimal point.
    body = _json.dumps(captured['params'])
    assert '"volume": "9"' in body
    assert '9.0' not in body


@pytest.mark.parametrize("size,expected", [
    (9, 9), (9.0, 9), (1, 1), ('4', 4), (3.9, 3), (0.5, 0), (7.999, 7),
])
def test_place_order_volume_truncates_to_whole_contracts(size, expected):
    """A fraction is not representable on this venue; truncate, don't round.

    Rounding down never exceeds the caller's intent on an open, and HTX
    positions are themselves whole contracts so a close is always whole.
    """
    sdk = _sdk()
    captured = {}
    sdk.session_auth = type('_S', (), {'place_order': staticmethod(
        lambda params: (captured.update(params) or
                        {'code': 200, 'data': {'order_id': '1'}}))})()

    sdk.place_order('BTCUSDT', size, 60000, 'buy', False, clientOid='LIMITBTCUSDT1')

    assert captured['volume'] == str(expected)
    assert type(captured['volume']) is str


# --------------------------------------------------------------------------
# place_order — V5 field mapping
# --------------------------------------------------------------------------

def _capturing_place_order(captured, order='OK'):
    """A stand-in for ``sdk.session_auth`` whose place_order records the params
    it was handed straight into ``captured`` — flat, not nested under a method
    name. These tests assert on the order fields themselves.
    """
    class _PlaceOrder:
        def place_order(_self, params=None):
            captured.update(params or {})
            return {'code': 200, 'data': {'order_id': order,
                                          'client_order_id': '1'}}
    return _PlaceOrder()


@pytest.mark.parametrize("side,reduce,hedged,expected", [
    # Dual-side: position_side names the POSITION, so a close carries the leg
    # it closes, not the leg the order points at. HTX's own /v5/trade/order
    # sample is the `buy`/`short` row: a buy that closes a short.
    ('buy', False, True, 'long'),
    ('sell', False, True, 'short'),
    ('sell', True, True, 'long'),
    ('buy', True, True, 'short'),
    # One-way mode: 'both' is the documented placeholder.
    ('buy', False, False, 'both'),
    ('sell', True, False, 'both'),
])
def test_place_order_position_side_names_the_position_not_the_order(side, reduce,
                                                                   hedged, expected):
    """Deriving ``position_side`` from ``side`` alone submits closes as opens.

    In dual-side mode a sell that closes a long carries ``position_side:
    long``. Copying the side through instead turned every close into an open
    on the opposite leg — the opposite of what the caller asked for, and one
    that moves real size before the mismatch is noticed.
    """
    sdk = _sdk()
    captured = {}
    sdk.session_auth = _capturing_place_order(captured)

    sdk.place_order('BTCUSDT', 1, 60000, side, reduce, clientOid='LIMITBTCUSDT1',
                    is_hedge=hedged)

    assert captured['position_side'] == expected
    # reduce_only is the open/close flag in one-way mode and is sent on a
    # close in either mode; an open must not carry it.
    if reduce:
        assert captured['reduce_only'] == 1
    else:
        assert 'reduce_only' not in captured


def test_place_order_one_way_mode_carries_the_v5_field_set():
    """Every field V5 requires, and none of the v1 ones it dropped."""
    sdk = _sdk()
    captured = {}
    sdk.session_auth = _capturing_place_order(captured)

    sdk.place_order('BTCUSDT', 3, 60000, 'buy', False, clientOid='LIMITBTCUSDT1',
                    force='gtc', orderType='limit', marginMode='cross',
                    is_hedge=False)

    params = captured
    assert params['contract_code'] == 'BTC-USDT'
    assert params['margin_mode'] == 'cross'          # required by V5
    assert params['side'] == 'buy'                   # was `direction`
    assert params['type'] == 'limit'                 # folded order_price_type
    assert params['price'] == '60000'
    assert params['client_order_id'] == '1'
    for gone in ('direction', 'offset', 'order_price_type', 'lever_rate'):
        assert gone not in params, f'v1-only field {gone} left in the V5 order'


def test_place_order_market_uses_price_match_not_a_price():
    """V5 dropped `order_price_type: optimal_N`; market orders take
    `price_match` instead, and it is mutually exclusive with `price`."""
    sdk = _sdk()
    captured = {}
    sdk.session_auth = _capturing_place_order(captured)

    sdk.place_order('BTCUSDT', 1, 60000, 'buy', False, clientOid='MARKETBTCUSDT1',
                    orderType='market', is_hedge=False)

    assert captured['type'] == 'market'
    assert captured['price_match'] == 'optimal_5'
    assert 'price' not in captured


def test_place_order_post_only_and_ioc_are_separate_v5_values():
    """post_only is its own `type`; ioc/fok ride on `time_in_force`."""
    sdk = _sdk()

    post_only = {}
    sdk.session_auth = _capturing_place_order(post_only)
    sdk.place_order('BTCUSDT', 1, 60000, 'buy', False, clientOid='LIMITBTCUSDT1',
                    force='post_only', is_hedge=False)
    assert post_only['type'] == 'post_only'
    assert post_only['price'] == '60000'
    assert 'time_in_force' not in post_only

    ioc = {}
    sdk.session_auth = _capturing_place_order(ioc)
    sdk.place_order('BTCUSDT', 1, 60000, 'buy', False, clientOid='LIMITBTCUSDT2',
                    force='ioc', is_hedge=False)
    assert ioc['type'] == 'limit'
    assert ioc['time_in_force'] == 'ioc'


# --------------------------------------------------------------------------
# err_code 6023 — retired endpoint (HTX wants the account on its new API)
# --------------------------------------------------------------------------

@contextmanager
def _no_sleep():
    """Neutralise the handler's back-off.

    The back-off lives in ``Base._default_handle_error`` -> ``sleep_custom``
    -> ``Base.sleep_custom``'s module-level ``sleep`` name, which is bound in
    ``nexrade.sdk.base`` — NOT in the htx module. Patching ``htx_module.sleep``
    no longer reaches it (the htx SDK no longer implements its own handler).
    """
    import nexrade.sdk.base as base_module
    real = base_module.sleep
    base_module.sleep = lambda s: None
    try:
        yield
    finally:
        base_module.sleep = real


def _leverage_sdk(response: Dict[str, Any]):
    """A debug=False SDK whose set_leverage answers `response`."""
    sdk = HTXFutureSdk({'create_symbol_details': False, 'debug': False})
    sdk.session_auth = type('_S', (), {
        'set_leverage': staticmethod(lambda params: response)})()
    return sdk


def test_version_expired_is_not_retried_and_does_not_sleep():
    """err_code 6023 is permanent, so the retry sleep must be skipped.

    ``set_leverage`` falls through every existing branch, so a 6023 used to
    sleep ``random(10, 20)``s on a condition no number of retries can fix —
    once per symbol, on every assignment change.
    """
    sdk = _leverage_sdk({
        'status': 'error', 'err_code': 6023,
        'err_msg': 'The current API version has expired. Please upgrade to '
                   'the V5 interface and try again.'})

    with _no_sleep():
        out = sdk.set_leverage('BTCUSDT', 5)

    assert out == sdk.skip_message, "6023 must map to skip, not the error sentinel"


def test_version_expired_recognised_from_the_message_without_the_code():
    """The message alone is enough; the payload shape may vary."""
    sdk = _leverage_sdk({'status': 'error',
                         'err-msg': 'the current api version has expired'})

    with _no_sleep():
        out = sdk.set_leverage('BTCUSDT', 5)

    assert out == sdk.skip_message


def test_genuine_leverage_error_still_returns_the_error_sentinel():
    """6023 handling must not swallow ordinary failures.

    A transient error must still back off and surface as error_message —
    otherwise the 6023 branch would make the SDK hide real faults.
    """
    import nexrade.sdk.base as base_module

    sdk = _leverage_sdk({'status': 'error', 'err_code': 1001,
                         'err_msg': 'lever rate exceeds the limit'})

    slept = []
    real = base_module.sleep
    base_module.sleep = lambda s: slept.append(s)
    try:
        out = sdk.set_leverage('BTCUSDT', 999)
    finally:
        base_module.sleep = real

    assert out == sdk.error_message
    assert slept, "an ordinary failure must still back off"


# --------------------------------------------------------------------------
# transport wiring
# --------------------------------------------------------------------------

def test_configured_scraping_reaches_the_auth_client():
    """The `scraping` transport must cover SIGNED requests, not just public ones.

    HTXFutureApi used to route ``sign_request`` through ``self.scraping`` too,
    so the SDK only had to pass ``scraping=`` to ``session_auth``. It now
    follows the repo-wide pyureq pattern (public reads on the configurable
    ``scraping``, signed calls on the sticky ``self.session``), so the test
    pins the wiring on that new boundary: signed calls reach a real network
    layer (they did NOT in the regression this guards against) and the
    configured transport still backs the public reads.
    """
    class _Recorder:
        def __init__(self):
            self.calls = []
        def get(self, url, params=None, headers=None, timeout=None, proxies=None):
            self.calls.append(url)
            return type('_R', (), {
                'headers': {},
                'json': staticmethod(lambda: {'status': 'ok', 'data': []})})()
        def post(self, url, json=None, headers=None, timeout=None, proxies=None):
            self.calls.append(url)
            return type('_R', (), {
                'headers': {},
                'json': staticmethod(lambda: {'status': 'ok', 'data': []})})()

    transport = _Recorder()
    sdk = HTXFutureSdk({'create_symbol_details': False,
                        'api_key': 'probe-key', 'secret': 'probe-secret',
                        'scraping': transport})

    assert sdk.session_unauth.scraping is transport
    assert sdk.session_auth.scraping is transport, \
        'the auth client dropped the configured public transport'
    # Signed calls now ride the sticky pyureq session, never the public one.
    assert sdk.session_auth.session is not None

    # Drive a real signed request through to the boundary. The session is
    # stubbed so the test stays offline — the point is WHICH transport the
    # signed path picks, not what the venue answers.
    signed_calls = []

    class _SignedSession:
        def post(self, url, json=None, headers=None, timeout=None, proxies=None):
            signed_calls.append(url)
            return type('_R', (), {
                'headers': {},
                'json': staticmethod(lambda: {'status': 'ok', 'data': []})})()

    sdk.session_auth.session = _SignedSession()
    sdk.place_order('BTCUSDT', 1, 60000, 'buy', False, clientOid='PROBE1')
    assert any('/v5/trade/order' in c for c in signed_calls), \
        'the signed order never reached the pyureq session'
    assert not any('/v5/trade/order' in c for c in transport.calls), \
        'signed calls must not ride the public scraping transport'

    # A public read must still use the configured transport (unauth client).
    sdk.session_unauth.get_contract_info(None)
    assert transport.calls, 'public reads bypass the configured transport'


# --------------------------------------------------------------------------
# V5 migration — every signed route moved off /linear-swap-api/v1
# --------------------------------------------------------------------------

def test_no_signed_route_still_points_at_the_retired_v1_surface():
    """HTX retired the v1 linear-swap trading routes for live accounts.

    ``swap_cross_switch_lever_rate`` answered ``err_code 6023 / "upgrade to the
    V5 interface"``, and the V5 platform replaced the whole trading/account
    half. Pin the route table so a half-finished migration cannot ship: every
    ``sign_request`` must sit under ``/v5/``.
    """
    import inspect

    from nexrade.api.htx.v1.future import HTXFutureApi

    src = inspect.getsource(HTXFutureApi)
    for line in src.splitlines():
        # The CALL form, not the `def` — the doc-comment block above the V5
        # route table names /linear-swap-api/ on purpose.
        if 'self.sign_request(' not in line:
            continue
        assert '/v5/' in line, f'signed request off the V5 surface: {line.strip()}'
        assert '/linear-swap-api/' not in line, f'retired v1 route: {line.strip()}'

    # And the public market half must NOT have moved — /v5 has no kline.
    assert 'linear-swap-ex/market/history/kline' in src


# --------------------------------------------------------------------------
# order state: v5 `state` string vs v1 numeric `status`
# --------------------------------------------------------------------------

@pytest.mark.parametrize("state,code", [
    ('new', 1), ('partially_filled', 4), ('filled', 6),
    ('partially_canceled', 5), ('canceled', 7),
])
def test_v5_order_state_string_maps_onto_the_legacy_numeric_codes(state, code):
    """V5 renamed the field AND the encoding.

    Every order route now returns ``state`` as a word and has no ``status`` at
    all, so reading the old key returned None for every live order — which
    ``open_position_fill`` reads as "neither filled nor dead" and answers with
    a cancel/re-create loop that never settles.
    """
    from nexrade.sdk.future.htx import _ORDER_DEAD, _ORDER_FILLED

    sdk = _sdk()
    detail = {'code': 200, 'data': {
        'order_id': '1', 'state': state, 'price': '60000',
        'contract_code': 'BTC-USDT', 'volume': '1'}}

    got, price = sdk._extract_order_status(detail)

    assert got == code, f'{state} should read as {code}, got {got}'
    assert price == '60000'
    # The translated code must land in the right legacy bucket, or the order
    # loops re-place a filled order or strand a canceled one.
    assert (code == _ORDER_FILLED) == (state == 'filled')
    assert (code in _ORDER_DEAD) == (state in ('partially_canceled', 'canceled'))


def test_v5_order_detail_is_an_object_not_a_single_element_list():
    """V5 /v5/trade/order returns `data` as one object; v1 returned a list."""
    sdk = _sdk()
    detail = {'code': 200, 'data': {'order_id': '7', 'state': 'filled',
                                    'price': '1', 'trade_avg_price': '2'}}
    assert sdk._extract_order_status(detail) == (6, '1')

    # The v1 shape still parses — the public method is not V5-exclusive.
    legacy = {'status': 'ok', 'data': [{'order_id': '7', 'status': 6,
                                        'price': '1'}]}
    assert sdk._extract_order_status(legacy) == (6, '1')


def test_order_normalize_reads_the_v5_state_field():
    sdk = _sdk()
    out = sdk.order_normalize({'code': 200, 'data': {
        'order_id': '1329854625038651392', 'state': 'filled',
        'price': '5000', 'trade_avg_price': '4998.5'}})

    assert out == {'orderId': '1329854625038651392',
                   'avgPrice': '4998.5', 'status': 'filled'}


def test_order_normalize_maps_every_v5_state_to_a_unified_name():
    sdk = _sdk()
    for state, name in [('new', 'open'), ('partially_filled', 'partially_filled'),
                        ('filled', 'filled'), ('partially_canceled',
                                               'partially_canceled'),
                        ('canceled', 'canceled')]:
        out = sdk.order_normalize({'code': 200, 'data': {
            'order_id': '1', 'state': state, 'price': '5000'}})
        assert out['status'] == name, f'{state} normalized to {out["status"]!r}'


# --------------------------------------------------------------------------
# cancel routing
# --------------------------------------------------------------------------

def _cancel_sdk(captured):
    sdk = _sdk()
    sdk.session_auth = _auth(capture=captured, cancel_order=None,
                             cancel_batch_orders=None)
    return sdk


def test_cancel_of_one_id_uses_the_single_route():
    sdk = _cancel_sdk(captured := {})
    assert sdk.is_success(sdk.cancel_order('BTCUSDT', '12345'))
    assert captured['cancel_order'] == {'contract_code': 'BTC-USDT',
                                        'order_id': '12345'}
    assert 'cancel_batch_orders' not in captured


def test_cancel_of_several_ids_uses_the_batch_route_with_an_array():
    """V5 dropped the comma-joined list v1 accepted.

    ``/v5/trade/cancel_order`` takes ONE id; the array form lives on
    ``cancel_batch_orders``. Comma-joining into the single route cancels the
    first id and answers "order does not exist" for the rest — the SDK's own
    ``cancel_side_orders`` hands over ten at a time, so every cancel past the
    first would be lost.
    """
    sdk = _cancel_sdk(captured := {})
    assert sdk.is_success(sdk.cancel_order('BTCUSDT', ['1', '2', '3']))

    assert 'cancel_order' not in captured
    assert captured['cancel_batch_orders'] == {'contract_code': 'BTC-USDT',
                                               'order_id': ['1', '2', '3']}


def test_cancel_batch_uses_client_order_ids_when_that_is_what_the_caller_has():
    sdk = _cancel_sdk(captured := {})
    assert sdk.is_success(sdk.cancel_order('BTCUSDT', None, ['7', '8']))
    assert captured['cancel_batch_orders'] == {'contract_code': 'BTC-USDT',
                                               'client_order_id': ['7', '8']}


# --------------------------------------------------------------------------
# cancel_side_orders — V5 open-order field names
# --------------------------------------------------------------------------

def _open_orders(rows):
    return {'code': 200, 'data': rows}


def test_cancel_side_orders_finds_v5_rows_by_side_and_reduce_only():
    """V5 open orders carry `side` and `reduce_only`; v1's `direction` and
    `offset` are both gone.

    Reading the missing `direction` made every row compare against '' and the
    whole loop match nothing — so the resting orders it exists to cancel were
    never pulled, and the caller went on to place a duplicate.
    """
    sdk = _sdk()
    captured = {}
    sdk.session_auth = _auth(capture=captured, cancel_order=None,
                             cancel_batch_orders=None)

    all_order = _open_orders([
        # a reduce SELL — the close resting on a long
        {'order_id': '11', 'contract_code': 'BTC-USDT', 'side': 'sell',
         'position_side': 'long', 'reduce_only': True, 'price': '60000'},
        # an opening BUY on the same symbol
        {'order_id': '12', 'contract_code': 'BTC-USDT', 'side': 'buy',
         'position_side': 'both', 'reduce_only': False, 'price': '59000'},
        # another symbol entirely
        {'order_id': '13', 'contract_code': 'ETH-USDT', 'side': 'sell',
         'position_side': 'long', 'reduce_only': True, 'price': '3000'},
    ])

    sdk.cancel_side_orders('BTCUSDT', reduce=True, side='SELL', all_order=all_order)

    # Only one row matches, so it legitimately leaves on the SINGLE route (the
    # batch route is for the 10-id chunks cancel_side_orders builds) — see the
    # routing tests above. What this pins is that the V5 field names matched it
    # at all: reading the retired `direction`/`offset` matched nothing.
    sent = captured.get('cancel_batch_orders') or captured.get('cancel_order')
    assert sent is not None, 'the resting close was not matched by its V5 fields'
    ids = sent['order_id']
    assert (ids if isinstance(ids, list) else [ids]) == ['11']


def test_cancel_side_orders_parses_reduce_only_without_truthiness_cheats():
    """V5 fills ``reduce_only`` as a bool, a 0/1, or an empty string.

    ``bool("false")`` is True, so a string-coerced read marks every resting
    order as a close and the open/close filter stops discriminating.
    """
    from nexrade.sdk.future.htx import HTXFutureSdk as _S

    assert _S._is_reduce_order({'reduce_only': True}) is True
    assert _S._is_reduce_order({'reduce_only': 1}) is True
    assert _S._is_reduce_order({'reduce_only': '1'}) is True
    assert _S._is_reduce_order({'reduce_only': False}) is False
    assert _S._is_reduce_order({'reduce_only': 0}) is False
    assert _S._is_reduce_order({'reduce_only': ''}) is False
    assert _S._is_reduce_order({'reduce_only': 'false'}) is False
    # Absent in V5 → fall back to v1's hedge marker.
    assert _S._is_reduce_order({'offset': 'close'}) is True
    assert _S._is_reduce_order({'offset': 'open'}) is False
    assert _S._is_reduce_order({}) is False
    assert _S._is_reduce_order(None) is False


# --------------------------------------------------------------------------
# set_leverage / position mode
# --------------------------------------------------------------------------

def _leverage_params(margin_mode='cross', position_side='both', response=None):
    captured = {}
    sdk = HTXFutureSdk({'create_symbol_details': False, 'debug': True,
                        'enable_cache': False})
    sdk.session_auth = _auth(returns=response, capture=captured,
                             set_leverage=None)
    sdk.set_leverage('BTCUSDT', 5, marginMode=margin_mode,
                     position_side=position_side)
    return captured['set_leverage']
    sdk.set_leverage('BTCUSDT', 5, marginMode=margin_mode,
                     position_side=position_side)
    return captured


def test_set_leverage_omits_position_side_in_cross_margin():
    """V5 only requires it for an ISOLATED position in dual-side mode.

    In cross margin long and short always share one leverage and the field
    must not be sent at all.
    """
    captured = _leverage_params()
    assert captured == {'contract_code': 'BTC-USDT', 'lever_rate': '5',
                        'margin_mode': 'cross'}


def test_set_leverage_forwards_position_side_in_isolated():
    captured = _leverage_params(margin_mode='isolated', position_side='long')
    assert captured['position_side'] == 'long'
    assert captured['margin_mode'] == 'isolated'


def test_get_position_mode_reports_one_way_or_hedge():
    """V5 finally exposes the one-way/two-way switch this SDK guessed at.

    ``is_hedge_mode`` used to be a config-only guess, and a wrong guess
    submits opens where closes were meant.
    """
    sdk = _sdk()
    sdk.session_auth = _auth(
        returns={'code': 200, 'data': {'position_mode': 'dual_side'}},
        get_position_mode=None)
    assert sdk.get_position_mode() == 'dual_side'

    sdk.session_auth = _auth(
        returns={'code': 200, 'data': {'position_mode': 'single_side'}},
        get_position_mode=None)
    assert sdk.get_position_mode() == 'single_side'


def test_get_position_mode_returns_empty_string_not_the_error_sentinel():
    sdk = _sdk()
    sdk.session_auth = _auth(
        returns={'code': 6023, 'message': 'version expired'},
        get_position_mode=None)
    out = sdk.get_position_mode()
    assert out == '', 'a failed lookup must not leak a dict into a str API'
    assert out != sdk.error_message


# --------------------------------------------------------------------------
# get_account_wallet — V5 has no margin_account selector
# --------------------------------------------------------------------------

def test_get_account_wallet_sends_no_parameters():
    """V1 needed margin_account='USDT' to pick a row out of a per-currency
    list; V5 returns one object with `details` per currency and no selector.
    """
    sdk = _sdk()
    captured = {}
    sdk.session_auth = _auth(
        returns={'code': 200, 'data': {'equity': '113.54', 'details': [
            {'currency': 'USDT', 'available': '113.54'}]}},
        capture=captured, get_account_info=None)

    out = sdk.get_account_wallet(0)

    assert captured['get_account_info'] == {}, 'the v1 margin_account selector is gone'
    assert sdk.is_success(out)
    # The V5 shape: equity at the top level, per-currency rows under details.
    assert out['data']['equity'] == '113.54'
    assert out['data']['details'][0]['available'] == '113.54'


def test_get_account_wallet_sentinels_on_failure():
    """A plain auth failure hands back error_message.

    6023 is NOT used here on purpose: that code is the retired-route signal,
    which the handler answers with skip_message (see the 6023 tests). This pins
    the ordinary failure path, which must stay the retry sentinel.
    """
    sdk = _sdk()
    sdk.session_auth = _auth(
        returns={'code': 1003, 'message': 'invalid api key'},
        get_account_info=None)
    assert sdk.get_account_wallet(0) == sdk.error_message


# --------------------------------------------------------------------------
# my_position_normalize — V5 position rows
# --------------------------------------------------------------------------

def test_position_rows_are_keyed_to_the_v5_field_names():
    """A trimmed /v5/trade/position/opens row, verbatim field shapes."""
    sdk = _sdk()
    sdk.my_position = lambda delay=-1: {'code': 200, 'data': [{
        'contract_code': 'ETH-USDT', 'position_side': 'both',
        'direction': 'buy', 'margin_mode': 'cross',
        'open_avg_price': '1672.36', 'volume': '10', 'available': '10',
        'lever_rate': 5, 'adl_risk_percent': None,
        'liquidation_price': '-6615323.17', 'initial_margin': '23.9516',
        'maintenance_margin': '0.4490925', 'margin': '0.91326',
        'profit_unreal': '-47.478', 'profit_rate': '-1.9822',
        'mark_price': '1197.58', 'margin_currency': 'USDT',
        'contract_type': 'swap', 'created_time': 1740451087505,
        'updated_time': 1740451897695,
    }]}

    rows = sdk.my_position_normalize(0)

    assert len(rows) == 1
    row = rows[0]
    assert row['symbol'] == 'ETHUSDT'
    assert row['side'] == 'long'                 # from `direction`
    assert row['positionSide'] == 'both'         # one-way mode
    assert row['contracts'] == 10.0              # `volume` is a STRING
    assert row['entryPrice'] == 1672.36          # v1's cost_open is now
    assert row['markPrice'] == 1197.58
    assert row['leverage'] == 5
    assert row['unrealizedPnl'] == -47.478
    assert row['liquidationPrice'] == -6615323.17
    assert row['marginMode'] == 'cross'
    # `updated_time` is the only timestamp V5 sends; without it the row
    # reported timestamp 0 and every position looked stale.
    assert row['timestamp'] == 1740451897695


def test_flat_position_rows_are_dropped_not_reported():
    sdk = _sdk()
    sdk.my_position = lambda delay=-1: {'code': 200, 'data': [{
        'contract_code': 'ETH-USDT', 'direction': 'buy', 'volume': '0'}]}
    assert sdk.my_position_normalize(0) == []


# --------------------------------------------------------------------------
# error classification
# --------------------------------------------------------------------------

def test_error_code_is_read_from_the_envelope_not_the_repr():
    """Both envelopes, and neither confused by a digit sequence elsewhere."""
    from nexrade.sdk.future.htx import HTXFutureSdk as _S

    assert _S._error_code({'status': 'error', 'err_code': 6023}) == 6023
    assert _S._error_code({'code': 6023, 'message': 'x'}) == 6023
    assert _S._error_code({'code': '1067', 'message': 'x'}) == 1067
    # A 1067 sitting in a contract code or a millisecond timestamp is not
    # the error code.
    assert _S._error_code({'status': 'error',
                           'err_msg': 'contract 1067 failed at 1791067023000'}) is None
    assert _S._error_code(Exception('boom')) is None
    assert _S._error_code(None) is None


@pytest.mark.parametrize("code", [1066, 1067, 6015, 6016, 14610, 14620])
def test_permanently_unfillable_orders_skip_instead_of_retrying(code):
    """A malformed or over-sized order is rejected the same way every time.

    Retrying burns the back-off and, in the loop_order_limit callers, spins
    forever on the same params. skip_message is the caller's stop signal.
    """
    sdk = _sdk()
    sdk.session_auth = _auth(
        returns={'code': code, 'message': 'rejected', 'data': None},
        place_order=None)

    with _no_sleep():
        out = sdk.place_order('BTCUSDT', 1, 60000, 'buy', False,
                              clientOid='LIMITBTCUSDT1')

    assert out == sdk.skip_message, f'code {code} must stop the caller, not retry'


def test_transient_order_failures_still_retry():
    """A capacity/latency error is worth retrying — it must not be skipped."""
    sdk = _sdk()
    sdk.session_auth = _auth(
        returns={'code': 6021, 'message': 'interface timeout'}, place_order=None)

    with _no_sleep():
        out = sdk.place_order('BTCUSDT', 1, 60000, 'buy', False,
                              clientOid='LIMITBTCUSDT1')

    assert out == sdk.error_message


# --------------------------------------------------------------------------
# get_market_trades_normalize / get_precision
# --------------------------------------------------------------------------

def test_market_trades_normalize_keeps_row_with_null_fields():
    """A null field should not silently drop the trade."""
    sdk = _sdk()
    sdk.session_unauth = type('_S', (), {
        'get_market_trades': lambda self, params: {
            'status': 'ok', 'data': [
                {'price': '1.5', 'amount': '10', 'ts': None, 'direction': 'buy'},
                {'price': None, 'amount': None, 'ts': '1791030060000',
                 'direction': 'sell'},
            ]}})()
    rows = sdk.get_market_trades_normalize('BTCUSDT')
    assert len(rows) == 2
    assert rows[0]['timestamp'] == 0 and rows[0]['price'] == 1.5
    assert rows[1]['price'] == 0.0


def test_get_precision_lists_contract_with_null_size_fields():
    """A null price_tick/contract_size must not drop the contract.

    The per-row guard in _entries() would previously swallow the TypeError
    and skip the contract entirely, hiding a tradable symbol.
    """
    sdk = _sdk()
    sdk.get_tickers = lambda delay=-1: {'status': 'ok', 'ticks': [
        {'contract_code': 'BTC-USDT', 'close': '100000'}]}
    sdk.get_symbol_details = lambda delay=-1: {'status': 'ok', 'data': [
        {'contract_code': 'BTC-USDT', 'contract_status': 1, 'business_type': 'swap',
         'price_tick': '0.1', 'contract_size': '0.001'},
        {'contract_code': 'ODD-USDT', 'contract_status': 1, 'business_type': 'swap',
         'price_tick': None, 'contract_size': None},
    ]}

    det = sdk.get_precision()

    assert 'ODDUSDT' in det, "null size fields dropped a tradable contract"
    assert det['ODDUSDT']['sizeMultiplier'] == 0
    assert det['BTCUSDT']['sizeMultiplier'] == 0.001

# --------------------------------------------------------------------------
# spot transfer_currency (the route htx_grid.py used to call by hand)
# --------------------------------------------------------------------------

def _spot_sdk():
    """An unauthenticated spot client with caching off — no API, no Redis."""
    from nexrade.sdk.spot.htx import HTXSpotSdk
    return HTXSpotSdk({'create_symbol_details': False, 'debug': True,
                       'enable_cache': False})


def _spot_auth(payload, capture=None):
    """A stand-in for ``HTXSpotSdk.session_auth`` exposing only ``transfer``."""
    class _S:
        def transfer(self, params):
            if capture is not None:
                capture.update(params)
            return payload
    return _S()


def test_transfer_currency_sends_the_documented_v2_params():
    """POST /v2/account/transfer takes from/to/currency/amount/margin-account.

    from/to are account-type NAMES ('linear-swap', 'spot'), never a numeric
    enum, and margin-account is REQUIRED by the endpoint (docs mark it
    required=true) — the hand-rolled call in htx_grid.py sent all five, and
    the SDK wrapper must not drop any of them.
    """
    sdk = _spot_sdk()
    capture = {}
    sdk.session_auth = _spot_auth(
        {'code': 200, 'data': 176104252, 'message': 'Succeed', 'success': True},
        capture)

    resp = sdk.transfer_currency('usdt', 'linear-swap', 'spot', 12.345)

    assert capture == {
        'from': 'linear-swap', 'to': 'spot', 'currency': 'usdt',
        'amount': '12.345', 'margin-account': 'USDT',
    }
    assert sdk.is_success(resp)
    assert resp['data'] == 176104252


def test_transfer_currency_overrides_margin_account():
    """A contract-level margin account ('btc-usdt') must reach the wire."""
    sdk = _spot_sdk()
    capture = {}
    sdk.session_auth = _spot_auth({'code': 200, 'success': True}, capture)

    sdk.transfer_currency('btc', 'spot', 'linear-swap', 1,
                          margin_account='btc-usdt')

    assert capture['margin-account'] == 'btc-usdt'
    assert capture['from'] == 'spot' and capture['to'] == 'linear-swap'


def test_transfer_currency_never_raises_on_failure():
    """A refused transfer must route through handle_error, not propagate.

    Bots call this inside a harvest loop; a raise (e.g. insufficient balance,
    err-code dw-insufficient-balance) would stall the caller instead of
    returning the error sentinel the caller already checks for.
    """
    sdk = _spot_sdk()
    sdk.is_show_error = False
    sdk.session_auth = _spot_auth(
        {'code': 400, 'err-code': 'dw-insufficient-balance',
         'err-msg': 'Insufficient balance'})

    out = sdk.transfer_currency('usdt', 'linear-swap', 'spot', 10**9)

    assert out == sdk.error_message
