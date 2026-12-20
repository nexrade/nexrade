"""
Extended regression tests — the settlement-signing algorithm plus the venue's
non-obvious response quirks.

**1. The settlement hash is Poseidon over a StarkEx ``Order`` struct.** This
decides whether an order is accepted or silently rejected on chain, and it is
unforgiving: the hash primitive, the struct type name, the member order and the
signed-amount rounding all have to be exactly right.

Extended ships an official Python SDK (``x10xchange/python_sdk``, branch
``starknet``) whose signing delegates to ``fast-stark-crypto`` ->
``rust-crypto-lib-base``. Those publish known-answer vectors in their own test
suites; the cases below replay several of them verbatim, so the hash is pinned
against the exchange's reference implementation rather than against our own
reading of it. They are what caught the original reconstruction, which used
Pedersen over a ``LimitOrder`` struct with the public key hashed *inside* — a
plausible-looking but entirely wrong envelope.

**2. Rounding is signed-side dependent and must be Decimal, not float.** A BUY
rounds every leg UP and a SELL rounds them DOWN, so a fill can never settle for
less than the client committed to; the fee always rounds UP. Float arithmetic
lands on the wrong micro-unit often enough to matter: a 0.001 BTC fill at
43445.1168 settles 43_445_117 on a BUY and 43_445_116 on a SELL.

**3. ``status`` casing.** The markets feed reports ``"ACTIVE"``, but filtering
compared the lowercase literal against an uppercased value, so *every* market
was dropped and ``get_precision`` silently returned ``{}`` — no precision at
all, and no error to explain why.

**4. RFQ routing.** 327 of ~406 markets are ``isRfq`` and REQUIRE
``POST /user/order/rfq``. Sending one to ``/user/order`` (or a plain market to
``/rfq``) is rejected with ``ActionNotAllowed``.

**5. Off-tick prices.** Prices are integers in units of ``minPriceChange``; an
off-tick price comes back ``INVALID_PRICE``. The clamp and market-order
slippage arithmetic is binary floating point, so ``mark * 0.95`` on a 0.1-tick
market produces ``61054.01099999999``.

**6. HTTP 401 has an empty body.** A bare ``.json()`` on the account routes
throws out of a public method — and bots run these in tight loops, where a
raise becomes a hang.

**7. The rejection code is a nested int, not a message enum.** Business failures
arrive as ``{"status":"ERROR","error":{"code":1140,...}}``. Matching the message
text for enum spellings like ``invalid_qty`` never fires, so rejections the
exchange documents as permanent burned the full error sleep on every retry.

**8. Signature verifiability, not byte-equality.** ECDSA signatures are not
unique, so what the chain actually checks is that the signature verifies
against the signer's public key; the tests pin that, with a tampered
signature as a negative control.

These are offline unit tests: the network layer is stubbed, no API is hit, the
signing cases skip cleanly when ``starknet-py`` isn't installed.

Run with:
    pytest --ignore=tests/termplot tests/test_extended_regressions.py -v
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.api.extended.v1.future import (
    STARK_DOMAIN_MAINNET,
    STARK_DOMAIN_TESTNET,
    STARK_ORDER_SELECTOR,
    _poseidon,
    _round_stark,
    build_order_settlement,
    domain_hash,
    generate_nonce,
    order_hash,
    settlement_expiration,
)
from nexrade.sdk.future.extended import NON_RETRYABLE_CODES, ExtendedFutureSdk

pytest.importorskip(
    'starknet_py',
    reason='Extended settlement signing needs starknet-py '
           '(pip install "nexrade[starknet]")')

# ── Reference fixtures, lifted from the exchange's own SDK ──────────────────
#
# tests/fixtures/{account,market}.py + tests/signing/order_object/
# test_limit_order_object.py @ x10xchange/python_sdk branch `starknet`.
_STARK_PRIVATE_KEY = '0x7a7ff6fd3cab02ccdcd4a572563f5976f8976899b03a39773795a3c486d4986'
_STARK_PUBLIC_KEY = '0x61c5e7e8339b7d56f197f54ea91b776776690e3232313de0f2ecbd0ef76f466'
_VAULT_ID = 10002

_COLLATERAL_ID = '0x31857064564ed0ff978e687456963cba09c2c6985d8f9300a1de4962fafa054'
_SYNTHETIC_ID = '0x4254432d3600000000000000000000'

_BTC_USD_MARKET = {
    'name': 'BTC-USD',
    'type': 'PERPETUAL',
    'status': 'ACTIVE',
    'isRfq': False,
    'assetName': 'BTC',
    'assetPrecision': 5,
    'collateralAssetName': 'USD',
    'collateralAssetPrecision': 6,
    'active': True,
    'marketStats': {'markPrice': '64267.38', 'bidPrice': '64235.9',
                    'askPrice': '64268.2', 'lastPrice': '64280.0'},
    'tradingConfig': {
        'minOrderSize': '0.0001',
        'minOrderSizeChange': '0.00001',
        'minPriceChange': '0.1',
        'maxLeverage': '50.00',
        'maxPositionValue': '10000000',
        'maxLimitOrderValue': '5000000',
        'limitPriceCap': '0.05',
        'limitPriceFloor': '0.05',
    },
    'l2Config': {
        'type': 'STARKX',
        'collateralId': _COLLATERAL_ID,
        'syntheticId': _SYNTHETIC_ID,
        'syntheticResolution': 1000000,
        'collateralResolution': 1000000,
    },
}

# The frozen-clock order from the reference SDK's test suite: 0.001 BTC at
# 43445.1168, nonce 1473459052, expiring 2024-01-19T01:08:56.861Z.
_ORDER = {
    'market': 'BTC-USD',
    'side': 'BUY',
    'qty': '0.00100000',
    'price': '43445.11680000',
    'fee': '0.0005',
    'nonce': '1473459052',
    'expiryEpochMillis': 1705626536861,
}

_OK = {'status': 'OK'}
_UNAUTHORIZED = {'status': 'ERROR', 'error': 'HTTP 401', 'statusCode': 401}


def _sdk(**overrides) -> ExtendedFutureSdk:
    """An unauthenticated client — no API, no Redis, no error backoff."""
    config = {'create_symbol_details': False, 'debug': True,
              'enable_cache': False, 'error_waiting': 0, 'is_show_error': False}
    config.update(overrides)
    return ExtendedFutureSdk(config)


def _stub(session, capture: Dict[str, Any] = None, **payloads):
    """Replace transport methods on an API client with canned responses.

    Each keyword names a method and supplies the payload it answers with, so a
    mis-spelled stub surfaces as an ``AttributeError`` instead of silently
    letting the test pass for the wrong reason.
    """

    def _make(name, payload):
        def _call(params=None):
            if capture is not None:
                capture[name] = params
            return payload
        return staticmethod(_call)

    for name, payload in payloads.items():
        if not hasattr(type(session), name) and not hasattr(session, name):
            raise AttributeError(f"{type(session).__name__} has no method {name!r}")
        setattr(session, name, _make(name, payload))
    return session


def _markets_feed(*records) -> Dict[str, Any]:
    return {'status': 'OK', 'data': list(records)}


def _order_sdk(record: Dict[str, Any], capture: Dict[str, Any] = None, **extra):
    """A signing-capable client pinned to one market, with no network."""
    sdk = _sdk(secret=_STARK_PRIVATE_KEY, stark_public_key=_STARK_PUBLIC_KEY,
               vault_id=_VAULT_ID)
    sdk._market_index = {record['name']: record}
    sdk._symbol_alias = {'BTCUSDT': 'BTC-USD'}
    sdk._alias_loaded = True
    _stub(sdk.session_unauth,
          get_markets=_markets_feed(record),
          get_orderbook={'status': 'OK', 'data': {
              'bid': [{'price': '64235.9', 'qty': '0.008'}],
              'ask': [{'price': '64268.2', 'qty': '0.008'}]}})
    _stub(sdk.session_auth, capture,
          get_fees={'status': 'OK', 'data': [
              {'market': 'BTC-USD', 'makerFeeRate': '0.00000',
               'takerFeeRate': '0.00025', 'builderFeeRate': '0.0001'}]},
          get_open_orders={'status': 'OK', 'data': []},
          place_order=dict(_OK, data={'id': '1'}),
          place_rfq_order=dict(_OK, data={'id': '1'}),
          **extra)
    return sdk


# ═══════════════════════════════════════════════════════════════════════════
# 1. Settlement hash — known-answer vectors from the exchange's own SDK
# ═══════════════════════════════════════════════════════════════════════════

def test_domain_hash_matches_reference_vector():
    """``StarknetDomain{name,version,chainId,revision}`` Poseidon hash.

    Pinned against ``rust-crypto-lib-base``'s ``test_starknet_domain_hashing``.
    Note ``revision`` is typed as a short string in the SNIP-12 type string but
    hashed as the INTEGER 1 — hashing ``shortstr("1")`` (0x31) instead yields a
    different, wrong separator for every order.
    """
    assert domain_hash(STARK_DOMAIN_TESTNET) == (
        2788850828067604540663615870177667078542240404906059806659101905868929188327)


def test_domain_revision_accepts_the_string_or_int_spelling():
    """The config carries ``revision`` as a string; it hashes as the INTEGER 1.

    Hashing the text instead (``shortstr("1")`` == 0x31) yields a different —
    and wrong — domain separator for every order.
    """
    assert domain_hash({**STARK_DOMAIN_TESTNET, 'revision': 1}) == domain_hash(
        STARK_DOMAIN_TESTNET)


def test_order_struct_hash_matches_reference_vector():
    """The ten ``Order`` members, in order — ``test_order_hashing``.

    Also pins that the public key is NOT among them (it is folded in at the
    message level) and that a paid leg hashes as ``value mod p``.
    """
    from nexrade.api.extended.v1.future import STARK_ORDER_SELECTOR
    struct = _poseidon([STARK_ORDER_SELECTOR, 1, 2, 3, 4, 5, 6, 7, 8, 9])
    assert struct == (
        1329353150252109345267997901008558234696410103652961347079636617692652241760)


def test_order_message_hash_matches_reference_vector():
    """Full ``Poseidon("StarkNet Message", domain, publicKey, order)``.

    Two traps this pins: the prefix is ``"StarkNet Message"`` WITH a space (not
    ``"StarkNetMessage"``), and it enters as a raw short-string felt rather than
    the keccak selector SNIP-12 v1 used.
    """
    public_key = 1528491859474308181214583355362479091084733880193869257167008343298409336538
    digest = order_hash(1, '0x2', 3, '0x4', 5, '0x6', 7, 8, 9, public_key,
                        STARK_DOMAIN_TESTNET)
    # `rust-crypto-lib-base::test_message_hash_order`
    assert digest == (
        2788960362996410178586013462192086205585543858281504820767681025777602529597)
    # ...and it is not the bare struct hash, i.e. the public key really is
    # bound in at the message level.
    from nexrade.api.extended.v1.future import STARK_ORDER_SELECTOR
    assert digest != _poseidon([STARK_ORDER_SELECTOR, 1, 2, 3, 4, 5, 6, 7, 8, 9])


def test_negative_amounts_reduce_into_the_field():
    """``base_amount=-43445117`` must hash as ``p - 43445117``.

    Leaving the sign attached (or using Pedersen, or hashing the public key
    inside the struct) each produce a plausible-looking but wrong digest.
    """
    digest = order_hash(_VAULT_ID, _SYNTHETIC_ID, 1000, _COLLATERAL_ID,
                        -43445117, _COLLATERAL_ID, 21723, 1706836137, 1473459052,
                        _STARK_PUBLIC_KEY, STARK_DOMAIN_TESTNET)
    # `fast_stark_crypto.test_sdk_buy_order_value`
    assert digest == int(
        '0x58454e78c25644cbcab59444736d573f169fb0996dafe1900a05e2ac50567f0', 16)


def test_build_order_settlement_end_to_end():
    """Whole-pipeline digest for the reference BUY order.

    The same order the exchange's own test feeds through the wire-level entry
    point, so this pins the amount math, the rounding direction, the 14-day
    expiry buffer and the fee all at once.
    """
    digest, settlement = build_order_settlement(
        _ORDER, _BTC_USD_MARKET, _VAULT_ID, _STARK_PRIVATE_KEY,
        _STARK_PUBLIC_KEY, STARK_DOMAIN_TESTNET)

    assert digest == int(
        '0x58454e78c25644cbcab59444736d573f169fb0996dafe1900a05e2ac50567f0', 16)
    assert settlement['starkKey'] == _STARK_PUBLIC_KEY
    assert settlement['collateralPosition'] == _VAULT_ID
    assert settlement['signature']['r'].startswith('0x')
    assert settlement['signature']['s'].startswith('0x')


def test_buy_and_sell_mirror_the_paid_leg():
    """BUY pays collateral, SELL pays synthetic.

    Equal magnitude on both sides would let a BUY order settle as its SELL.
    """
    digests = {
        side: build_order_settlement(
            dict(_ORDER, side=side), _BTC_USD_MARKET, _VAULT_ID,
            _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY, STARK_DOMAIN_TESTNET)[0]
        for side in ('BUY', 'SELL')
    }
    assert digests['BUY'] != digests['SELL']


def test_signing_is_deterministic():
    """Same inputs -> same digest and signature.

    A clock read or a random nonce inside the hash would make an order
    unreproducible, and therefore unauditable.
    """
    args = (_ORDER, _BTC_USD_MARKET, _VAULT_ID, _STARK_PRIVATE_KEY,
            _STARK_PUBLIC_KEY, STARK_DOMAIN_TESTNET)
    assert build_order_settlement(*args) == build_order_settlement(*args)


def test_every_signed_field_changes_the_digest():
    """Each hashed member is actually bound in.

    A dropped member silently widens what the signature authorises, letting one
    order be replayed as another.
    """
    base, _ = build_order_settlement(_ORDER, _BTC_USD_MARKET, _VAULT_ID,
                                     _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY,
                                     STARK_DOMAIN_TESTNET)
    for order in (dict(_ORDER, qty='0.00200000'),
                  dict(_ORDER, price='43446.11680000'),
                  dict(_ORDER, fee='0.0006'),
                  dict(_ORDER, nonce='1473459053'),
                  dict(_ORDER, expiryEpochMillis=1705626538000)):
        other, _ = build_order_settlement(order, _BTC_USD_MARKET, _VAULT_ID,
                                          _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY,
                                          STARK_DOMAIN_TESTNET)
        assert other != base, f"changing {order} did not change the digest"

    # ...and the vault, which lives outside the order body entirely.
    other, _ = build_order_settlement(_ORDER, _BTC_USD_MARKET, 10001,
                                      _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY,
                                      STARK_DOMAIN_TESTNET)
    assert other != base


def test_mainnet_and_testnet_domains_hash_differently():
    from nexrade.api.extended.v1.future import STARK_DOMAIN_MAINNET
    assert domain_hash(STARK_DOMAIN_MAINNET) != domain_hash(STARK_DOMAIN_TESTNET)


# ═══════════════════════════════════════════════════════════════════════════
# 2. Amount math — rounding direction and Decimal precision
# ═══════════════════════════════════════════════════════════════════════════

def test_buy_rounds_up_and_sell_rounds_down():
    """0.001 BTC @ 43445.1168 is 43_445_116.8 micro-units of collateral.

    BUY must settle for at least what the client committed (43_445_117); SELL
    must not settle for more than it asked for (43_445_116). The two sides
    differ by exactly one unit, which is the whole point of the rule.
    """
    notional = Decimal('0.00100000') * Decimal('43445.11680000')
    assert _round_stark(notional, 10 ** 6, True) == 43_445_117   # BUY
    assert _round_stark(notional, 10 ** 6, False) == 43_445_116  # SELL


def test_fee_always_rounds_up():
    """0.0005 * 43.4451168 = 21_722.5584 micro-units -> 21_723.

    Rounding a fee DOWN under-signs the maximum the client is willing to pay
    and the exchange rejects the order as ``INVALID_FEE``.
    """
    fee = Decimal('0.0005') * Decimal('0.00100000') * Decimal('43445.11680000')
    assert _round_stark(fee, 10 ** 6, True) == 21_723
    assert _round_stark(fee, 10 ** 6, False) == 21_722  # not what we send


def test_amounts_use_decimal_not_float():
    """``0.001 * 43445.1168`` is not exact in binary floating point.

    The pipeline must go through ``Decimal``; a float multiply lands on
    43445116.79999999 or 43445116.800000004 depending on operand order, and the
    ceiling then rounds to the wrong unit.
    """
    exact = Decimal('0.00100000') * Decimal('43445.11680000')
    assert exact * 10 ** 6 == Decimal('43445116.8')
    assert (0.001 * 43445.1168 * 10 ** 6) != 43_445_116.8  # the float path drifts
    assert _round_stark(exact, 10 ** 6, False) == 43_445_116


def test_settlement_expiration_adds_14_days_and_rounds_up():
    """Signed expiry = ceil((order expiry + 14 days) / 1000), in SECONDS."""
    assert settlement_expiration(1705626536861) == 1706836137
    # A whole-second expiry must not gain a second from the division.
    assert settlement_expiration(1705626537000) == 1706836137
    # The signed window must outlive the order itself.
    assert settlement_expiration(1705626536861) > 1705626536861 // 1000


def test_nonce_is_in_range():
    assert all(0 <= generate_nonce() <= 2 ** 32 - 1 for _ in range(200))


def test_missing_l2_config_is_rejected_loudly():
    """A market record with no ``syntheticId`` cannot be signed.

    Say so rather than hashing asset id 0 and sending a doomed order.
    """
    with pytest.raises(ValueError, match='syntheticId'):
        build_order_settlement(_ORDER, {'name': 'BTC-USD'}, _VAULT_ID,
                               _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY,
                               STARK_DOMAIN_TESTNET)


# ═══════════════════════════════════════════════════════════════════════════
# 3. Precision — the market status casing that silently emptied the map
# ═══════════════════════════════════════════════════════════════════════════

_PRECISION_FEED = _markets_feed(
    _BTC_USD_MARKET,
    # Delisted perps and spot markets must not leak into the precision map.
    {'name': 'OLD-USD', 'type': 'PERPETUAL', 'status': 'DELISTED',
     'tradingConfig': {}, 'l2Config': {}, 'marketStats': {}},
    {'name': 'BTCSPOT', 'type': 'SPOT', 'status': 'ACTIVE',
     'tradingConfig': {}, 'l2Config': {}, 'marketStats': {}},
)


def test_get_precision_keeps_only_active_perpetuals():
    """``status`` is reported UPPERCASE (``"ACTIVE"``).

    Comparing the lowercase literal against an uppercased value filtered out
    every market, so ``get_precision()`` returned ``{}`` — no precision at all,
    and no error to explain why.
    """
    sdk = _sdk()
    _stub(sdk.session_unauth, get_markets=_PRECISION_FEED)

    precision = sdk.get_precision()
    assert list(precision) == ['BTCUSDT']
    entry = precision['BTCUSDT']
    assert entry['nativeSymbol'] == 'BTC-USD'
    assert entry['qtyPrecision'] == 5
    assert entry['pricePrecision'] == 1
    assert entry['minStepPrice'] == 0.1
    assert entry['minStepQty'] == 0.00001
    assert entry['maxLever'] == 50


def test_get_precision_single_lookup_accepts_both_spellings():
    sdk = _sdk()
    _stub(sdk.session_unauth, get_markets=_PRECISION_FEED)

    from_unified = sdk.get_precision('BTCUSDT')
    from_native = sdk.get_precision('BTC-USD')
    assert from_unified and from_unified == from_native
    # An unknown symbol is a miss, not a raise.
    assert sdk.get_precision('NOPEUSDT') == {}


def test_get_tickers_drops_non_active_markets():
    """The markets feed also quotes markets nothing can be traded on.

    ``/info/markets`` carries DELISTED / PRELISTED / REDUCE_ONLY perpetuals
    whose ``marketStats`` are frozen and which the venue's own UI hides
    (``visibleOnUi: false``). ``STORJ-USD`` is delisted at ``0.0436161`` while
    STORJ trades near ``0.0164`` elsewhere, so projecting it quoted a phantom
    ~165% spread against live books. A record with no ``status`` field is kept:
    the filter should degrade to the old behaviour on an older feed shape
    rather than empty the board.
    """
    frozen = {'markPrice': '0.043742', 'bidPrice': '0.0436161',
              'askPrice': '0.043742', 'lastPrice': '0.043742',
              'dailyHigh': '0', 'dailyLow': '0', 'dailyVolume': '0',
              'dailyVolumeBase': '0', 'dailyPriceChange': '0',
              'dailyPriceChangePercentage': '0'}
    feed = _markets_feed(
        _BTC_USD_MARKET,
        {'name': 'STORJ-USD', 'type': 'PERPETUAL', 'status': 'DELISTED',
         'active': False, 'visibleOnUi': False, 'marketStats': frozen},
        {'name': 'DOGE-USD', 'type': 'PERPETUAL', 'status': 'PRELISTED',
         'active': False, 'marketStats': frozen},
        {'name': 'ETH-USD', 'type': 'PERPETUAL', 'status': 'REDUCE_ONLY',
         'active': True, 'marketStats': frozen},
        {'name': 'XRP-USD', 'type': 'PERPETUAL', 'status': 'ACTIVE',
         'active': False, 'marketStats': frozen},
        {'name': 'LTC-USD', 'type': 'PERPETUAL', 'active': True,
         'marketStats': dict(frozen, lastPrice='61.2', bidPrice='61.1',
                             askPrice='61.3', dailyVolumeBase='12',
                             dailyVolume='740')},
        {'name': 'BTCSPOT', 'type': 'SPOT', 'status': 'ACTIVE',
         'active': True, 'marketStats': frozen},
    )
    sdk = _sdk()
    _stub(sdk.session_unauth, get_markets=feed)

    tickers = sdk.get_tickers(delay=0)
    assert [t['symbol'] for t in tickers['data']] == ['BTCUSDT', 'LTCUSDT']

    normalized = sdk.get_tickers_normalize(delay=0)
    assert [t['symbol'] for t in normalized] == ['BTCUSDT', 'LTCUSDT']
    # The live market keeps its real numbers.
    btc = tickers['data'][0]
    assert btc['bidPrice'] == 64235.9 and btc['lastPrice'] == 64280.0


# ═══════════════════════════════════════════════════════════════════════════
# 4. Order placement — routing, settlement, fees, price rounding
# ═══════════════════════════════════════════════════════════════════════════

def test_rfq_market_routes_to_the_rfq_endpoint():
    """~80% of listings are ``isRfq`` and only accept ``/user/order/rfq``.

    Sending an RFQ order to ``/user/order`` is rejected with
    ``ActionNotAllowed`` — and, symmetrically, a plain market to ``/rfq``.
    """
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=True), capture)
    assert sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False)['status'] == 'OK'
    assert 'place_rfq_order' in capture and 'place_order' not in capture
    assert capture['place_rfq_order']['market'] == 'BTC-USD'


def test_non_rfq_market_routes_to_the_standard_endpoint():
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    assert sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False)['status'] == 'OK'
    assert 'place_order' in capture and 'place_rfq_order' not in capture


def test_placed_order_carries_the_signed_settlement():
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False)

    body = capture['place_order']
    assert body['settlement']['starkKey'] == _STARK_PUBLIC_KEY
    assert body['settlement']['collateralPosition'] == _VAULT_ID
    assert body['settlement']['signature']['r'].startswith('0x')
    # Default external id is the decimal settlement hash.
    assert body['id'] == str(int(body['id']))
    # force defaults to 'post_only' -> maker rate, postOnly set.
    assert body['postOnly'] is True
    assert float(body['fee']) == 0.0


def test_post_only_uses_the_maker_fee_and_gtc_the_taker_fee():
    # Docs: use the maker fee for Post-only orders, the taker fee otherwise.
    # The published schedule is taker 0.025% / maker 0%.
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False, force='post_only')
    assert capture['place_order']['postOnly'] is True
    assert float(capture['place_order']['fee']) == 0.0

    capture.clear()
    sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False, force='gtc')
    assert capture['place_order']['postOnly'] is False
    assert float(capture['place_order']['fee']) == 0.00025


def test_client_oid_overrides_the_settlement_hash():
    """The external id is NOT in the signed payload, so any stable string is a
    valid substitute — this is how a caller keeps its own id bookkeeping."""
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False, clientOid='my-id-1')
    assert capture['place_order']['id'] == 'my-id-1'


def test_limit_price_is_clamped_and_snapped_to_the_tick():
    """A BUY above the mark is capped at ``mark * (1 + limitPriceCap)``.

    The clamp is binary floating point — ``64267.38 * 1.05`` drifts — and the
    exchange rejects an off-tick price as ``INVALID_PRICE``.
    """
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    sdk.place_order('BTCUSDT', 0.001, 100000, 'BUY', False)

    sent = float(capture['place_order']['price'])
    assert sent == pytest.approx(64267.38 * 1.05, abs=0.1)  # <= one tick above
    # A multiple of minPriceChange (0.1) — no float debris.
    assert abs(sent * 10 - round(sent * 10)) < 1e-6


def test_market_order_crosses_the_book_and_stays_inside_the_hard_cap():
    """A market order is submitted as a crossing limit: best ask x 1.015 (the
    exchange UI's own buffer), and never more than 5% past the mark."""
    capture: Dict[str, Any] = {}
    sdk = _order_sdk(dict(_BTC_USD_MARKET, isRfq=False), capture)
    sdk.place_order('BTCUSDT', 0.001, 0, 'BUY', False, orderType='market')

    body = capture['place_order']
    assert body['type'] == 'MARKET'
    assert body['timeInForce'] == 'IOC'
    sent = float(body['price'])
    assert sent == pytest.approx(64268.2 * 1.015, abs=0.1)  # <= one tick above
    assert sent <= 64267.38 * 1.05 + 0.1
    # Market orders are never post-only.
    assert body['postOnly'] is False


def test_round_price_snaps_to_the_market_tick():
    cfg = {'minPriceChange': '0.1'}
    assert ExtendedFutureSdk._round_price(61054.01099999999, cfg) == pytest.approx(61054.1)
    assert ExtendedFutureSdk._round_price(43445.1168, cfg) == pytest.approx(43445.2)
    # No usable tick -> left alone rather than snapped to something arbitrary.
    assert ExtendedFutureSdk._round_price(1.2345, {}) == 1.2345
    assert ExtendedFutureSdk._round_price(1.2345, {'minPriceChange': '0'}) == 1.2345


def test_place_order_skips_without_stark_credentials():
    """Reads work with just an API key; writes cannot. Skip, never raise."""
    sdk = _sdk()
    _stub(sdk.session_unauth, get_markets=_markets_feed(_BTC_USD_MARKET))
    sdk._market_index = {'BTC-USD': _BTC_USD_MARKET}
    sdk._symbol_alias = {'BTCUSDT': 'BTC-USD'}
    sdk._alias_loaded = True
    assert sdk.place_order('BTCUSDT', 0.001, 60000, 'BUY', False) == sdk.skip_message


# ═══════════════════════════════════════════════════════════════════════════
# 5. Symbol inversion
# ═══════════════════════════════════════════════════════════════════════════

def test_unified_key_collapses_every_spelling():
    sdk = _sdk()
    assert sdk._unified_key('BTC-USD') == 'BTCUSDT'
    assert sdk._unified_key('BTCUSDT') == 'BTCUSDT'
    assert sdk._unified_key('btc_usdt') == 'BTCUSDT'
    assert sdk._unified_key('IREN_24_5-USD') == 'IREN245USDT'
    assert sdk._unified_key('kNOT-USD') == 'KNOTUSDT'


def test_non_invertible_symbols_resolve_through_the_alias_table():
    """``IREN_24_5-USD`` cannot be reconstructed from ``IREN245USDT`` by any
    positional rule — only the markets feed knows the mapping.

    The feed reports names in their own casing (``kNOT-USD``), so the lookup
    has to be case-insensitive on the way in and faithful on the way out.
    """
    sdk = _sdk()
    _stub(sdk.session_unauth, get_markets=_markets_feed(
        {'name': 'IREN_24_5-USD', 'type': 'PERPETUAL', 'status': 'ACTIVE'},
        {'name': 'kNOT-USD', 'type': 'PERPETUAL', 'status': 'ACTIVE'},
    ))
    assert sdk.reformat_symbol('IREN245USDT') == 'IREN_24_5-USD'
    assert sdk.reformat_symbol('KNOTUSDT') == 'kNOT-USD'


def test_plain_symbols_fall_back_to_the_positional_rule():
    """With no feed available the ``BASE-USDT -> BASE-USD`` rule still handles
    every listing whose name is invertible."""
    sdk = _sdk()
    sdk._market_index = {}
    sdk._symbol_alias = {}
    sdk._alias_loaded = True  # lookup already exhausted — keep it off-network
    assert sdk.reformat_symbol('BTCUSDT') == 'BTC-USD'
    assert sdk.reformat_symbol('btc_usdt') == 'BTC-USD'


# ═══════════════════════════════════════════════════════════════════════════
# 6. Envelope, sentinels, credentials
# ═══════════════════════════════════════════════════════════════════════════

def test_is_success_ignores_a_missing_data_key():
    """Cancels are asynchronous and answer ``{"status": "OK"}`` with no data.

    Treating the absent ``data`` as failure makes every cancel look rejected.
    """
    sdk = _sdk()
    assert sdk.is_success(_OK) is True
    assert sdk.is_success({'status': 'OK', 'data': []}) is True
    assert sdk.is_success({'status': 'ERROR', 'error': {'code': 'X'}}) is False
    assert sdk.is_success({'status': 'ERROR'}) is False
    assert sdk.is_success('not a dict') is False


def test_unauthorised_calls_return_sentinels_and_never_raise():
    """The repo-wide contract: public methods return sentinels, never raise.

    Extended answers HTTP 401 with an EMPTY body, so a bare ``.json()`` throws
    a ``JSONDecodeError`` out of a public method.
    """
    sdk = _sdk()
    _stub(sdk.session_auth,
          get_balance=_UNAUTHORIZED, get_positions=_UNAUTHORIZED,
          get_open_orders=_UNAUTHORIZED, get_orders_history=_UNAUTHORIZED,
          get_leverage=_UNAUTHORIZED, get_account_info=_UNAUTHORIZED,
          get_order=_UNAUTHORIZED, get_user_trades=_UNAUTHORIZED)

    # A bad key is permanent: every dict-returning method SKIPs (never
    # retried) rather than backing off and hammering a dead credential.
    for result in (sdk.get_account_wallet(), sdk.my_position(),
                   sdk.get_pending_orders('BTCUSDT'), sdk.get_order('BTCUSDT', '1'),
                   sdk.cancel_order('BTCUSDT', '1'),
                   sdk.cancel_orders('BTCUSDT', '1'),
                   sdk.cancel_all_orders(), sdk.set_leverage('BTCUSDT', 2),
                   sdk.get_leverage('BTCUSDT'), sdk.get_historical_position()):
        assert result == sdk.skip_message, result
    # The numeric sentinel keeps its shape.
    assert sdk.get_balance() == (0, 0)


def test_empty_wallet_is_not_an_error():
    """A brand-new account holds nothing and the balance route 404s."""
    sdk = _sdk()
    _stub(sdk.session_auth, get_balance={
        'status': 'ERROR', 'error': {'code': 'NOT_FOUND', 'message': 'not found'}})
    wallet = sdk.get_account_wallet()
    assert wallet['status'] == 'OK'
    assert wallet['data']['balance'] == '0'


def test_api_key_never_appears_in_a_cache_key():
    """Anyone with ``redis-cli`` access to a shared instance sees the keys."""
    sdk = _sdk(api_key='SUPER-SECRET-KEY')
    assert 'SUPER-SECRET-KEY' not in sdk._user_key()
    assert 'SUPER-SECRET-KEY' not in sdk._cache_key()


def test_settlement_material_is_redacted_in_error_logs():
    sdk = _sdk(api_key='k', secret=_STARK_PRIVATE_KEY,
               stark_public_key=_STARK_PUBLIC_KEY, vault_id=_VAULT_ID)
    redacted = sdk.redact_sensitive({
        'secret': _STARK_PRIVATE_KEY,
        'settlement': {'signature': {'r': '0xabc', 's': '0xdef'}},
    })
    assert redacted['secret'] == '***'
    assert redacted['settlement']['signature'] == '***'
    assert _STARK_PRIVATE_KEY not in str(redacted)

# ═══════════════════════════════════════════════════════════════════════════
# 7. Error routing — the code is a nested int, not a message string
# ═══════════════════════════════════════════════════════════════════════════
#
# Extended answers a business failure with
#     {"status": "ERROR",
#      "error": {"code": 1140,
#                "message": "New order cost exceeds available balance",
#                "debugInfo": "..."}}
# so the code lives a level DOWN under `error`. Substring-matching the message
# for enum spellings like "invalid_qty" or "not_enough_funds" never fires, and
# a rejection that is permanent by the exchange's own docs ends up burning the
# full error sleep on every retry.

def _err_envelope(code, message=''):
    return {'status': 'ERROR', 'error': {'code': code, 'message': message}}


def test_error_code_is_read_from_the_nested_envelope():
    sdk = _sdk()
    assert sdk._error_code(_err_envelope(1140, 'no funds')) == 1140
    # The empty-body HTTP path never reaches the JSON parser, so the API client
    # synthesises this spelling instead.
    assert sdk._error_code(_UNAUTHORIZED) == 401
    # Missing, non-numeric, and non-dict errors must not raise.
    assert sdk._error_code({'status': 'ERROR'}) is None
    assert sdk._error_code({'status': 'ERROR', 'error': {'code': 'NOT_FOUND'}}) is None
    assert sdk._error_code('boom') is None
    assert sdk._error_code(None) is None


def test_documented_rejections_skip_instead_of_sleeping():
    sdk = _sdk()
    for code in (1001,   # market not found
                 1124,   # invalid price for the market's price movement
                 1140,   # insufficient funds
                 1101,   # Starknet signature rejected by the chain
                 1500):  # account not selected
        assert code in NON_RETRYABLE_CODES, code
        assert sdk._default_handle_error('place_order', _err_envelope(code)) \
            == sdk.skip_message


def test_transient_codes_still_back_off_and_retry():
    """1006 (application error) and 1010 (maintenance) must NOT skip."""
    sdk = _sdk()
    for code in (1006, 1010):
        assert code not in NON_RETRYABLE_CODES, code
        assert sdk._default_handle_error(
            'place_order', _err_envelope(code, 'try again')) == sdk.error_message


def test_market_data_never_returns_a_dict_for_a_rejected_market():
    """Callers parse these positions, so a skip_message here would break them.

    ``get_price('NOPEUSDT')`` on a market the exchange does not list must read
    as "no price" — never as a dict a caller would try to subscript.
    """
    sdk = _sdk()
    rejected = _err_envelope(1001, 'Market not found')
    assert sdk._default_handle_error('get_price', rejected) == 0
    assert sdk._default_handle_error('get_bid_ask', rejected) == (0, 0)
    assert sdk._default_handle_error('get_balance', rejected) == (0, 0)
    # An order path still skips.
    assert sdk._default_handle_error('place_order', rejected) == sdk.skip_message


def test_message_text_still_matches_as_a_backstop():
    """Legacy spellings stay matched for any error that carries no code."""
    sdk = _sdk()
    assert sdk._default_handle_error(
        'place_order', {'status': 'ERROR', 'error': 'invalid_price'}) \
        == sdk.skip_message
    assert sdk._default_handle_error(
        'place_order', 'market not found') == sdk.skip_message


# ═══════════════════════════════════════════════════════════════════════════
# 8. Signature verifiability
# ═══════════════════════════════════════════════════════════════════════════
#
# ECDSA signatures are not unique, so byte-equality between two signers is not
# the contract; what the chain checks is that the signature verifies against
# the signer's public key. That is pinned here, with a negative control so a
# verifier that accepts anything proves nothing.

def _ours(side, fee='0.00025'):
    return build_order_settlement(
        dict(_ORDER, market='BTC-USD', side=side, fee=fee),
        _BTC_USD_MARKET, _VAULT_ID, _STARK_PRIVATE_KEY, _STARK_PUBLIC_KEY,
        STARK_DOMAIN_MAINNET)


@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_our_signature_verifies_against_the_public_key(side):
    """Byte-equality is not the contract -- verifiability is."""
    from starknet_py.hash.utils import verify_message_signature

    digest, settlement = _ours(side)
    mine = [int(settlement['signature'][k], 16) for k in ('r', 's')]
    public_key = int(_STARK_PUBLIC_KEY, 16)
    assert verify_message_signature(digest, mine, public_key)

    # Negative control: a verifier that accepts anything proves nothing.
    assert not verify_message_signature(
        digest, [mine[0] ^ 1, mine[1]], public_key)


# ═══════════════════════════════════════════════════════════════════════════
# 9. Candle intervals
# ═══════════════════════════════════════════════════════════════════════════
#
# `interval` is an ISO-8601 duration. The plain spelling is interchangeable for
# the intraday bars (`1h` == `PT1H`) but HTTP 500s for weekly and monthly,
# which only resolve as `P7D` / `P30D`. Conversely `3m` and `6h` are served by
# NEITHER spelling and answer HTTP 200 with an empty list — the dangerous case,
# because a caller reads "no bars" as a quiet market.

def test_timeframe_map_is_the_set_the_venue_actually_serves():
    from nexrade.sdk.future.extended import _TIMEFRAME_MAP
    # Every interval is a valid ISO-8601 duration.
    assert all(iv[0] == 'P' and iv[1] == 'T' or iv.startswith('P')
               for iv in _TIMEFRAME_MAP.values())
    assert _TIMEFRAME_MAP['1w'] == 'P7D'
    assert _TIMEFRAME_MAP['1M'] == 'P30D'
    # Served by the venue (verified live 2026-10-11).
    assert set(_TIMEFRAME_MAP) == {
        '1m', '5m', '15m', '30m', '1h', '2h', '4h', '8h', '12h',
        '1d', '1w', '1M'}
    # Answer 200 + [] either way; refusing beats a silent empty list.
    assert '3m' not in _TIMEFRAME_MAP
    assert '6h' not in _TIMEFRAME_MAP


def test_unserved_timeframes_are_refused_not_silently_empty():
    sdk = _sdk()
    for tf in ('3m', '6h', '2d', 'bogus'):
        assert sdk.get_kline_normalize('BTCUSDT', tf) == sdk.error_message, tf
        assert sdk.get_klines('BTCUSDT', tf) == sdk.error_message, tf


def test_weekly_and_monthly_reach_the_iso_spelling():
    """Regression: `1w`/`1M` used to be refused outright as 500s."""
    sdk = _sdk()
    seen = {}
    _stub(sdk.session_unauth, get_candles={'status': 'OK', 'data': []},
          capture=seen)
    for tf, interval in (('1w', 'P7D'), ('1M', 'P30D')):
        sdk.get_klines('BTCUSDT', tf)
        assert seen['get_candles']['interval'] == interval


# ═══════════════════════════════════════════════════════════════════════════
# 10. Unified positions
# ═══════════════════════════════════════════════════════════════════════════
#
# Without a my_position_normalize, `Futures.all_positions_normalize()` drops
# Extended silently: that helper gates on hasattr() and omits any SDK without
# a normalizer, with no error and no log line.

_POSITIONS = {
    'status': 'OK',
    'data': [
        {'market': 'BTC-USD', 'side': 'LONG', 'leverage': '10', 'size': '0.1',
         'value': '4000', 'openPrice': '39000', 'markPrice': '40000',
         'liquidationPrice': '38200', 'unrealisedPnl': '1000',
         'createdAt': 1701563440000, 'updatedAt': 1701563440001},
        {'market': 'ETH-USD', 'side': 'SHORT', 'leverage': '5', 'size': '2',
         'value': '6000', 'openPrice': '3100', 'markPrice': '3000',
         'liquidationPrice': '3300', 'unrealisedPnl': '200',
         'createdAt': 1701563440000, 'updatedAt': 1701563440002},
        # Flat market — must not appear as a position.
        {'market': 'SOL-USD', 'side': 'LONG', 'leverage': '1', 'size': '0',
         'value': '0'},
        # Native casing is not canonical; the alias table has to survive it.
        {'market': 'kNOT-USD', 'side': 'LONG', 'leverage': '2', 'size': '5',
         'value': '10', 'openPrice': '2', 'markPrice': '2',
         'updatedAt': 1701563440003},
    ],
}


def test_my_position_normalize_emits_the_unified_schema():
    from nexrade.utils.normalize import _UNIFIED_POSITION_KEYS
    sdk = _sdk()
    _stub(sdk.session_auth, get_positions=_POSITIONS)
    rows = sdk.my_position_normalize(0)
    assert len(rows) == 3, rows          # the zero-size row is dropped
    for row in rows:
        assert tuple(row.keys()) == _UNIFIED_POSITION_KEYS


def test_position_rows_carry_LONGSHORT_not_BUYSELL():
    """Positions use LONG/SHORT where orders use BUY/SELL."""
    sdk = _sdk()
    _stub(sdk.session_auth, get_positions=_POSITIONS)
    rows = {r['symbol']: r for r in sdk.my_position_normalize(0)}
    assert rows['BTCUSDT']['side'] == 'long'
    assert rows['BTCUSDT']['positionSide'] == 'long'
    assert rows['ETHUSDT']['side'] == 'short'
    assert rows['ETHUSDT']['positionSide'] == 'short'
    # Extended has no isolated margin, so this is stamped, not read.
    assert all(r['marginMode'] == 'cross' for r in rows.values())


def test_position_symbols_join_with_the_unified_ticker_symbols():
    """``BTC-USD`` must become ``BTCUSDT``, not the clean_symbol ``BTCUSD``.

    Cross-exchange position tables only line up if the symbol is the same key
    the ticker, kline and precision surfaces emit.
    """
    sdk = _sdk()
    _stub(sdk.session_auth, get_positions=_POSITIONS)
    rows = {r['symbol']: r for r in sdk.my_position_normalize(0)}
    assert set(rows) == {'BTCUSDT', 'ETHUSDT', 'KNOTUSDT'}
    assert rows['KNOTUSDT']['contracts'] == 5.0   # native is `kNOT-USD`


def test_position_normalize_failed_read_raises():
    """A failed position read RAISES rather than returning ``[]``.

    ``[]`` reads as "no positions" — the most dangerous thing a bot can
    believe about a read that did not happen. Raising is also what
    ``Futures.all_positions_normalize()`` expects: it drops a venue whose
    method raises, and would otherwise store the error dict in place of the
    position list.
    """
    sdk = _sdk()
    _stub(sdk.session_auth, get_positions=_UNAUTHORIZED)
    with pytest.raises(Exception):
        sdk.my_position_normalize(0)


def test_position_normalize_degrades_to_empty_list():
    sdk = _sdk()
    _stub(sdk.session_auth, get_positions={'status': 'OK'})
    assert sdk.my_position_normalize(0) == []
    _stub(sdk.session_auth, get_positions={'status': 'OK', 'data': ['junk', 7]})
    assert sdk.my_position_normalize(0) == []
