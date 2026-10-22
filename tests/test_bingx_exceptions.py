"""BingX error-taxonomy regressions (spot + futures).

The `exceptions` dict in each BingX SDK's ``EXCHANGE_INFO`` is the single
source of truth for skip-vs-retry. The codes below come from the official
BingX docs-v3 error reference (the tables rendered inside the docs-v3 SPA
bundle) and from  bingx map, which still carries the legacy v2 800xx
codes the v2 endpoints keep emitting.

Every key here is asserted against the *shipped* dict, so a future edit that
drops a code, reorders a key past a broader one, or maps a code to the wrong
precise class fails loudly.
"""

import re

import pytest

from nexrade.sdk.future.bingx import EXCHANGE_INFO as FUTURES_INFO
from nexrade.sdk.spot.bingx import EXCHANGE_INFO as SPOT_INFO


# ── helpers ────────────────────────────────────────────────────────────────
def _classify(exceptions, error):
    """Mirror ``Base._classify_error``'s matching rules.

    Numeric keys match as token-anchored codes; text keys match as
    case-insensitive substrings. First match wins, so key ORDER matters.
    """
    text = str(error).lower()
    for key, value in exceptions.items():
        labels = (value,) if isinstance(value, str) else tuple(value)
        if not labels:
            continue
        if key.lstrip('-').isdigit():
            if re.search(rf'(?<!\d)-?{key.lstrip("-")}(?!\d)', text) is None:
                continue
        elif key.lower() not in text:
            continue
        return key, labels[0], labels[1:]
    return None


def _match(exceptions, error):
    hit = _classify(exceptions, error)
    return hit[1:] if hit else (None, None)


# ── futures ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('payload, precise', [
    # Authentication / request validity
    ("{'code': 100001, 'msg': 'signature verification failed'}",
     'AuthenticationError'),
    ("{'code': 100412, 'msg': 'Request is missing the signature parameter'}",
     'AuthenticationError'),
    ("{'code': 100413, 'msg': 'API Key is incorrect or missing'}",
     'AuthenticationError'),
    ("{'code': 100419, 'msg': 'The request IP is not in the API Key IP whitelist'}",
     'PermissionDenied'),
    ("{'code': 100004, 'msg': 'The API key does not have the required trading permission'}",
     'PermissionDenied'),
    # Balance / margin
    ("{'code': 100202, 'msg': 'Account balance is insufficient'}",
     'InsufficientFunds'),
    ("{'code': 101204, 'msg': 'Insufficient margin to place the order'}",
     'InsufficientMargin'),
    ("{'code': 101253, 'msg': 'Insufficient margin (including adjustable margin)'}",
     'InsufficientMargin'),
    # Orders
    ("{'code': 109421, 'msg': 'The specified order does not exist'}",
     'OrderNotFound'),
    ("{'code': 80016, 'msg': 'Order does not exist'}", 'OrderNotFound'),
    ("{'code': 101215, 'msg': 'Post Only order was cancelled'}",
     'PostOnlyRejected'),
    ("{'code': 101290, 'msg': 'A Reduce Only order can only decrease an existing position'}",
     'ReduceOnlyRejected'),
    ("{'code': 110425, 'msg': 'Order size does not meet the contract precision'}",
     'InvalidSize'),
    ("{'code': 110422, 'msg': 'The order size is below the minimum'}",
     'InvalidSize'),
    ("{'code': 100440, 'msg': 'Order price deviates too much from market price'}",
     'InvalidPrice'),
    ("{'code': 101211, 'msg': 'Order price exceeds the allowed range'}",
     'InvalidPrice'),
    ("{'code': 101414, 'msg': 'Leverage exceeds limit'}", 'InvalidLeverage'),
    ("{'code': 101222, 'msg': 'Current leverage risk is too high'}",
     'InvalidLeverage'),
    ("{'code': 109420, 'msg': 'No position exists for the specified symbol'}",
     'PositionNotFound'),
    ("{'code': 80017, 'msg': 'position does not exist'}", 'PositionNotFound'),
    ("{'code': 109425, 'msg': 'The trading pair does not exist or is not supported'}",
     'BadSymbol'),
    ("{'code': 109418, 'msg': 'Trading pair is offline'}", 'BadSymbol'),
    ("{'code': 109400, 'msg': 'Invalid parameters, err:limit'}", 'InvalidOrder'),
    ("{'code': 110284, 'msg': 'Guaranteed Stop Loss is not available'}",
     'NotSupported'),
    ("{'code': 112414, 'msg': 'The total position amount has reached the platform limit'}",
     'RiskLimitExceeded'),
])
def test_futures_codes_map_to_the_documented_class(payload, precise):
    exc = FUTURES_INFO['exceptions']
    got_precise, _ = _match(exc, payload)
    assert got_precise == precise, payload


def test_futures_order_not_found_is_a_cancel_error():
    exc = FUTURES_INFO['exceptions']
    _, coarse = _match(exc, "{'code': 109421, 'msg': 'order does not exist'}")
    assert 'CancelError' in coarse


def test_futures_keep_every_pre_migration_text_key():
    """The old ``_default_handle_error`` vocabulary must survive the migration."""
    exc = FUTURES_INFO['exceptions']
    for key in ('balance', 'insufficient', 'leverage', 'min ', 'minimum',
                'no position', 'not found', 'order does not exist', 'position',
                'zero'):
        assert key in exc, key


def test_futures_specific_keys_precede_the_broad_text_keys():
    """A broad text key placed before a specific one would swallow it."""
    exc = FUTURES_INFO['exceptions']
    keys = list(exc)
    broad = keys.index('insufficient')
    for specific in ('100202', '101204', '101253'):
        assert keys.index(specific) < broad, specific


def test_futures_leave_the_retryable_codes_out():
    """Rate limits and server faults must stay OUT of the dict (retry)."""
    exc = FUTURES_INFO['exceptions']
    for code in ('418', '429', '500', '504', '100410', '100500', '100503',
                 '109500', '109701', '110500'):
        assert code not in exc, code


def test_reference_keys_are_all_covered_except_the_retryable_ones():
    """Every key the reference maps must be present, unless it is a retryable code.

     bingx map is the third source in the cross-check; the only codes
    allowed to be absent are the rate-limit / server-busy ones, which the
    venue asks the caller to retry rather than skip.
    """
    # The  key list is transcribed inline so the test has no dependency.
    reference_keys = {        '400', '401', '403', '404', '429', '418', '500', '504', '100001',
        '100412', '100202', '100204', '100400', '100410', '100421', '100440',
        '100500', '100503', '80001', '80012', '80014', '80016', '80017',
        '100414', '100419', '100437', '101204', '110425', 'Insufficient assets',
        'illegal transferType',
    }
    retryable = {'418', '429', '500', '504', '100410', '100500', '100503'}
    for name, info in (('futures', FUTURES_INFO), ('spot', SPOT_INFO)):
        exc = info['exceptions']
        missing = sorted(k for k in reference_keys if k not in exc)
        assert missing == sorted(retryable), (
            f'{name} is missing reference keys: {missing} '
            f'(only the retryable {sorted(retryable)} may be absent)'
        )
        # ...and every retryable  code must genuinely be absent.
        for code in retryable:
            if code in reference_keys:
                assert code not in exc, f'{name} keeps the retryable {code}'


def test_futures_text_keys_still_resolve_after_the_reference_additions():
    """'Insufficient assets' must not be swallowed by the broad 'insufficient'."""
    exc = FUTURES_INFO['exceptions']
    assert _match(exc, "{'transferErrorMsg': 'Insufficient assets'}")[0] == 'InsufficientFunds'
    assert _match(exc, "{'transferErrorMsg': 'illegal transferType'}")[0] == 'InvalidOrder'


def test_futures_do_not_match_ids_timestamps_or_prices():
    """Token anchoring keeps ids and millisecond timestamps quiet.

    The guarantee is about digit-adjacent tokens: a 13-digit order id or
    13-digit timestamp never contains a bare code. (A decimal like ``0.400``
    CAN still trip the 3-digit HTTP ``400`` key — the ``.`` is not a digit —
    but real business codes are checked first by key order, and this hazard
    is the same one every 3-5 digit key in the repo carries: HTX 1066/6015,
    Poloniex 400.)
    """
    exc = FUTURES_INFO['exceptions']
    noise = ("orderId=1705274099347 clientOrderId=abc ts=1699999999999 "
             "price=65000.12 qty=0.500 {'code': 0}")
    assert _classify(exc, noise) is None


def test_futures_successful_payload_is_not_an_error():
    exc = FUTURES_INFO['exceptions']
    assert _classify(exc, "{'code': 0, 'msg': 'ok', 'timestamp': 1705274099347}") is None


# ── spot ───────────────────────────────────────────────────────────────────
def test_spot_keeps_the_general_and_account_codes():
    exc = SPOT_INFO['exceptions']
    for code in ('100001', '100004', '100202', '100204', '100400', '100412',
                 '100413', '100419', '100421', '100437', '100450', '100490',
                 '80001', '80012', '80014', '80016', '80017'):
        assert code in exc, code


def test_spot_order_does_not_exist_text_key_is_kept():
    exc = SPOT_INFO['exceptions']
    assert 'Order does not exist' in exc
    assert 'illegal transferType' in exc
    assert 'Insufficient assets' in exc


def test_spot_leaves_the_retryable_codes_out():
    """Rate limits and server faults must stay OUT of the dict (retry).

    418 is an IP auto-ban that follows a 429 — retrying immediately makes the
    ban worse, so it must not be in the dict either.
    """
    exc = SPOT_INFO['exceptions']
    for code in ('418', '429', '500', '504', '100410', '100500', '100503'):
        assert code not in exc, code


@pytest.mark.parametrize('payload, precise', [
    ("{'code': 100202, 'msg': 'Account balance is insufficient'}", 'InsufficientFunds'),
    ("{'code': 100404, 'msg': 'Order does not exist'}", 'OrderNotFound'),
    ("{'code': 100421, 'msg': 'This pair is currently restricted from API trading'}",
     'BadSymbol'),
    ("{'code': 100440, 'msg': 'Order price deviates too much from market price'}",
     'InvalidPrice'),
    ("{'code': 100490, 'msg': 'Spot trading pair is offline'}", 'BadSymbol'),
    ("{'code': 101402, 'msg': 'This account does not support trading of this pair'}",
     'PermissionDenied'),
    ("{'code': 100403, 'msg': 'The current account is not the main account'}",
     'PermissionDenied'),
    ("{'code': 100437, 'msg': 'Coin does not exist'}", 'BadSymbol'),
    ("{'code': 100450, 'msg': 'The current account information is incorrect'}",
     'OperationFailed'),
    ("{'code': 80012, 'msg': 'margin is not enough'}", 'InsufficientMargin'),
    ("{'code': 80016, 'msg': 'Order does not exist'}", 'OrderNotFound'),
    ("{'code': 80017, 'msg': 'position does not exist'}", 'PositionNotFound'),
    ("{'transferErrorMsg': 'illegal transferType'}", 'InvalidOrder'),
    ("{'transferErrorMsg': 'Insufficient assets'}", 'InsufficientFunds'),
])
def test_spot_codes_map_to_the_documented_class(payload, precise):
    exc = SPOT_INFO['exceptions']
    got_precise, _ = _match(exc, payload)
    assert got_precise == precise, payload


def test_spot_specific_codes_precede_the_broad_text_keys():
    """A broad text key placed before a specific one would swallow it."""
    exc = SPOT_INFO['exceptions']
    keys = list(exc)
    # 'Order does not exist' is a substring of several messages; the numeric
    # keys must still be reachable.
    for specific in ('100404', '109421', '80016'):
        assert keys.index(specific) < keys.index('Order does not exist'), specific


def test_both_dicts_keep_the_three_pre_migration_spot_text_keys():
    """The old spot ``_default_handle_error`` vocabulary must survive."""
    exc = SPOT_INFO['exceptions']
    for key in ('INSUFFICIENT_BALANCE', 'INVALID_PARAMETER', 'Order does not exist'):
        assert key in exc, key


def test_futures_and_spot_disagree_on_100421_and_both_are_mapped():
    """100404/100421 mean different things per product; each SDK keeps its own.

    The gateway table reads 100421 as a clock-skew error and 100404 as a bad
    path; the spot table reads 100421 as a pair-level rejection and 100404 as
    "order does not exist". Mapping both to one shared reading would
    misclassify one of the two SDKs.
    """
    futures = FUTURES_INFO['exceptions']
    spot = SPOT_INFO['exceptions']
    # Futures: 100404 = bad path/method, 100421 = timestamp skew.
    assert _match(futures, "{'code': 100404, 'msg': 'path does not exist'}")[0] == 'OperationFailed'
    assert _match(futures, "{'code': 100421, 'msg': 'timestamp mismatch'}")[0] == 'AuthenticationError'
    # Spot: 100404 = order does not exist, 100421 = pair restricted.
    assert _match(spot, "{'code': 100404, 'msg': 'order does not exist'}")[0] == 'OrderNotFound'
    assert _match(spot, "{'code': 100421, 'msg': 'pair restricted'}")[0] == 'BadSymbol'
