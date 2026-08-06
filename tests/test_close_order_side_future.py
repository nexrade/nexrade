"""
Tests for the close-order side convention on bitget / mexc / phemex.

Most futures exchanges store a reduce-only ("closing") order with the side
of the literal closing action: closing a LONG produces a SELL order. Three
exchanges don't:

* ``bitget``  — hedge mode keeps leg identity (BUY), one-way flips (SELL)
* ``mexc``    — keeps leg identity, close intent rides on ``tradeSide``
* ``phemex``  — ``close_position_limit`` passes the leg straight through

Those three therefore expose ``get_close_order_side(is_long)`` and apply it
inside their own ``cancel_side_orders`` whenever ``reduce=True``, so callers
pass the POSITION'S OWN LEG and the SDK works out what to match:

    client.cancel_side_orders(symbol, True, "BUY" if is_long else "SELL", [], 0, {})
    client.close_position_limit(symbol, qty, prec, price, is_long)

IMPORTANT: this is scoped to those three SDKs only. Every other futures SDK
matches ``side`` literally, so closing a long there means passing ``'SELL'``.

These tests are fully offline: SDK instances are built with
``cls.__new__(cls)`` so no credentials, network, or redis are touched.

Run with:
    pytest --ignore=tests/termplot tests/test_close_order_side_future.py -v
"""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

import pytest

# Make sure the repo root is importable when pytest is invoked from any cwd.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# The only SDKs that translate a position leg inside cancel_side_orders.
LEG_TAKING_EXCHANGES = ['bitget', 'mexc', 'phemex']

# Everything else: `side` is matched literally, no get_close_order_side.
FLIP_EXCHANGES = [
    'aster', 'binance', 'bingx', 'bitmart', 'bitrue', 'bybit', 'coinex',
    'cryptocom', 'gate', 'grvt', 'htx', 'hyperliquid', 'kraken', 'kucoin',
    'okx', 'whitebit', 'xt',
]


def _sdk_class(exchange: str):
    """Import the SDK module and return its ``*Sdk`` class."""
    module = importlib.import_module(f'nexrade.sdk.future.{exchange}')
    for attr in dir(module):
        obj = getattr(module, attr)
        if isinstance(obj, type) and re.search(r'Sdk$', attr):
            return obj
    raise AssertionError(f'no *Sdk class found in nexrade.sdk.future.{exchange}')


def _bare_instance(exchange: str, is_hedge_mode: bool = False):
    """Build an SDK instance without running __init__ (no creds / no network)."""
    cls = _sdk_class(exchange)
    inst = cls.__new__(cls)
    inst.is_hedge_mode = is_hedge_mode
    return inst


@pytest.fixture
def no_sleep(monkeypatch):
    """Neutralize the real sleep() each SDK calls on the bail-out path."""
    for exchange in LEG_TAKING_EXCHANGES:
        module = importlib.import_module(f'nexrade.sdk.future.{exchange}')
        if hasattr(module, 'sleep'):
            monkeypatch.setattr(module, 'sleep', lambda _s: None)
    return None


# ── get_close_order_side ────────────────────────────────────────────────────


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_method_exists_and_returns_canonical_side(exchange):
    """The three SDKs expose the helper and return 'BUY' or 'SELL'."""
    inst = _bare_instance(exchange)
    for is_long in (True, False):
        side = inst.get_close_order_side(is_long)
        assert side in ('BUY', 'SELL'), (
            f'{exchange}.get_close_order_side({is_long}) returned {side!r}'
        )


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_long_and_short_are_opposites(exchange):
    """Closing a long and closing a short never use the same side."""
    inst = _bare_instance(exchange)
    assert inst.get_close_order_side(True) != inst.get_close_order_side(False)


@pytest.mark.parametrize('exchange', ['mexc', 'phemex'])
def test_keep_leg_convention(exchange):
    """mexc / phemex keep the leg identity: a long closes with BUY."""
    inst = _bare_instance(exchange)
    assert inst.get_close_order_side(True) == 'BUY'
    assert inst.get_close_order_side(False) == 'SELL'


def test_bitget_is_hedge_mode_aware():
    """bitget flips in one-way mode and keeps leg identity in hedge mode."""
    one_way = _bare_instance('bitget', is_hedge_mode=False)
    assert one_way.get_close_order_side(True) == 'SELL'
    assert one_way.get_close_order_side(False) == 'BUY'

    hedge = _bare_instance('bitget', is_hedge_mode=True)
    assert hedge.get_close_order_side(True) == 'BUY'
    assert hedge.get_close_order_side(False) == 'SELL'


def test_bitget_defaults_to_one_way_when_attribute_missing():
    """A bitget instance with no is_hedge_mode attribute must not raise."""
    cls = _sdk_class('bitget')
    inst = cls.__new__(cls)  # deliberately no is_hedge_mode
    assert inst.get_close_order_side(True) == 'SELL'


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_matches_side_that_close_position_limit_actually_sends(exchange):
    """The helper must equal the side close_position_limit passes to place_order.

    Read straight from the source so the test breaks if either side of the
    contract drifts. This is the invariant that makes cancel_side_orders work.
    """
    path = _ROOT / 'nexrade' / 'sdk' / 'future' / f'{exchange}.py'
    lines = path.read_text(encoding='utf-8').split('\n')

    current_fn, close_side = None, None
    for line in lines:
        fn = re.match(r'\s*def (\w+)\(', line)
        if fn:
            current_fn = fn.group(1)
        m = re.search(r'side\s*=\s*"(\w+)" if is_long else "(\w+)"', line)
        if m and current_fn == 'close_position_limit':
            close_side = m.group(1)  # value used when is_long is True
            break

    assert close_side is not None, f'{exchange}: close_position_limit side not found'

    # bitget's place_order flips internally in one-way mode, so compare
    # against hedge mode where `side` reaches the exchange unchanged.
    inst = _bare_instance(exchange, is_hedge_mode=(exchange == 'bitget'))
    assert close_side.upper() == inst.get_close_order_side(True), (
        f'{exchange}: close_position_limit sends {close_side!r} for a long but '
        f'get_close_order_side(True) says {inst.get_close_order_side(True)!r}'
    )


def test_truthy_non_bool_is_long_is_accepted():
    """Callers pass things like `single['holdSide'] == 'long'` or 1/0."""
    inst = _bare_instance('bitget')
    assert inst.get_close_order_side(1) == 'SELL'
    assert inst.get_close_order_side(0) == 'BUY'


# ── the reduce=True translation inside cancel_side_orders ────────────────────


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_translates_leg_when_reducing(exchange, no_sleep):
    """reduce=True must translate the leg via that exchange's convention."""
    for hedge in ((False, True) if exchange == 'bitget' else (False,)):
        for leg, is_long in (('BUY', True), ('SELL', False)):
            reference = _bare_instance(exchange, is_hedge_mode=hedge)
            expected = reference.get_close_order_side(is_long)

            inst = _bare_instance(exchange, is_hedge_mode=hedge)
            seen = {}
            inst.get_close_order_side = lambda b: seen.setdefault(
                'out', reference.get_close_order_side(b)) or seen['out']
            inst.get_pending_orders = lambda symbol=None: {'__stub__': True}
            inst.is_success = lambda _r: False  # bail right after the transform
            inst.cancel_side_orders('BTCUSDT', True, leg, [], 0, {})

            assert seen.get('out') == expected, (
                f'{exchange}(hedge={hedge}) leg={leg}: translated to '
                f'{seen.get("out")!r}, expected {expected!r}'
            )


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_leaves_side_alone_when_not_reducing(exchange, no_sleep):
    """reduce=False must NOT translate — the open-order path is unaffected."""
    inst = _bare_instance(exchange)
    called = []
    inst.get_close_order_side = lambda b: called.append(b) or 'BUY'
    inst.get_pending_orders = lambda symbol=None: {'__stub__': True}
    inst.is_success = lambda _r: False
    inst.cancel_side_orders('BTCUSDT', False, 'BUY', [], 0, {})
    assert called == [], (
        f'{exchange}: get_close_order_side was called with reduce=False'
    )


@pytest.mark.parametrize('exchange', LEG_TAKING_EXCHANGES)
def test_lowercase_leg_is_accepted(exchange, no_sleep):
    """Callers may pass 'buy'/'sell'; the comparison is case-insensitive."""
    reference = _bare_instance(exchange)
    expected = reference.get_close_order_side(True)

    inst = _bare_instance(exchange)
    seen = {}
    inst.get_close_order_side = lambda b: seen.setdefault(
        'out', reference.get_close_order_side(b)) or seen['out']
    inst.get_pending_orders = lambda symbol=None: {'__stub__': True}
    inst.is_success = lambda _r: False
    inst.cancel_side_orders('BTCUSDT', True, 'buy', [], 0, {})
    assert seen.get('out') == expected


def test_end_to_end_bitget_matches_the_right_leg():
    """Through bitget's REAL matching logic, hedge and one-way.

    The stored close side differs between the two modes, so this is the
    case most likely to silently cancel the wrong leg.
    """
    import nexrade.sdk.future.bitget as bitget_module

    def fresh(hedge):
        # In hedge mode the close keeps leg identity; one-way flips it.
        entrusted = [
            {'symbol': 'BTCUSDT', 'side': 'buy' if hedge else 'sell',
             'tradeSide': 'close' if hedge else 'open',
             'posMode': 'hedge_mode' if hedge else 'one_way_mode',
             'price': '70000', 'orderId': 'CLOSE-LONG'},
            {'symbol': 'BTCUSDT', 'side': 'sell' if hedge else 'buy',
             'tradeSide': 'close' if hedge else 'open',
             'posMode': 'hedge_mode' if hedge else 'one_way_mode',
             'price': '60000', 'orderId': 'CLOSE-SHORT'},
        ]
        inst = _bare_instance('bitget', is_hedge_mode=hedge)
        inst.get_pending_orders = lambda symbol=None: {
            'code': '00000',
            'data': {'entrustedList': [dict(o) for o in entrusted]}}
        inst.is_success = lambda r: isinstance(r, dict) and r.get('code') == '00000'
        inst.cancelled = []
        inst.cancel_orders = lambda s, ids: inst.cancelled.extend(ids)
        return inst

    original_sleep = bitget_module.sleep
    bitget_module.sleep = lambda _s: None
    try:
        for hedge in (False, True):
            for leg, expected in (('BUY', 'CLOSE-LONG'), ('SELL', 'CLOSE-SHORT')):
                inst = fresh(hedge)
                inst.cancel_side_orders('BTCUSDT', True, leg, [], 0, {})
                assert inst.cancelled == [expected], (
                    f'hedge={hedge} leg={leg}: cancelled {inst.cancelled}, '
                    f'expected [{expected}]'
                )
    finally:
        bitget_module.sleep = original_sleep


# ── scope guards ────────────────────────────────────────────────────────────


@pytest.mark.parametrize('exchange', FLIP_EXCHANGES)
def test_other_sdks_are_untouched(exchange):
    """The 17 flip-convention SDKs must NOT have gained the translation.

    They match `side` literally. If one grows a get_close_order_side call in
    cancel_side_orders without its callers being updated, closing a long
    there would start cancelling the wrong leg.
    """
    path = _ROOT / 'nexrade' / 'sdk' / 'future' / f'{exchange}.py'
    source = path.read_text(encoding='utf-8')
    assert 'get_close_order_side' not in source, (
        f'{exchange} gained a leg translation but is not in '
        f'LEG_TAKING_EXCHANGES — callers still pass the literal close side'
    )


def test_base_has_no_close_side_helpers():
    """The convention lives in the 3 SDKs, not on Base.

    Base is shared with ~29 spot SDKs whose cancel_side_orders has an
    incompatible signature (side is the 2nd param, no reduce), so a helper
    there would be wrong for them.
    """
    from nexrade.sdk.base import Base

    assert not hasattr(Base, 'get_close_order_side')
    assert not hasattr(Base, 'cancel_close_orders')
