"""Signing regression tests for the Gate-lineage DEX clients (GateDEX, Aden).

These run offline in the default pytest suite (no credentials, no network).

Why they exist
--------------
Both ``gateperpdex`` and ``aden`` shipped with TWO independent signing defects
that broke **every** authenticated call carrying params, surfacing only as
``{'label': 'INVALID_SIGNATURE', 'message': 'Signature mismatch'}``:

1. ``sign_request`` defaulted ``params_in='body'``, so a GET went out with a
   JSON body and **no query string** while the server rebuilt the pre-image
   from an empty query + empty body.
2. ``_sign`` truncated the timestamp with ``int()``, but the venue parses the
   ``Timestamp`` header as a number and re-renders it into its own pre-image
   (``'1792232664'`` -> ``'1792232664.0'``), so the two strings diverged.

Both were invisible to the suite for the same reason: the only tests touching
this code were ``manual_*_vs_gate_signing.py`` files (since deleted from the
tree), which pytest does **not** collect (default pattern is ``test_*.py``), and
which called ``_sign`` directly
with a hand-supplied timestamp constant — exercising the HMAC primitive while
skipping both the routing decision and the real timestamp format.

The oracle
----------
GateDEX's docs ship a reference ``gen_sign`` implementation. Reproduced
verbatim below from https://www.gatedex.com/docs/api/rest/en ("API Signature
string generation"). It is the venue's own code, so matching it proves the
client is correct without needing funded credentials — GateDEX checks the API
key *before* the signature, so its HMAC cannot be probed anonymously.

The two clients are asserted in lockstep because ``aden`` is a byte-identical
twin of ``gateperpdex`` and has drifted before.
"""

import hashlib
import hmac
import json
import time

from unittest.mock import Mock

import pytest

from nexrade.sdk.future.aden import AdenFutureSdk
from nexrade.sdk.future.gateperpdex import GateperpdexFutureSdk

from nexrade.api.aden import AdenFutureApi
from nexrade.api.gateperpdex import GateperpdexFutureApi

KEY, SECRET = 'probe_key', 'probe_secret'
CLIENTS = [GateperpdexFutureApi, AdenFutureApi]


def docs_gen_sign(method, url, query_string=None, payload_string=None):
    """GateDEX's documented reference signer, transcribed verbatim.

    From the docs' Authentication section::

        def gen_sign(method, url, query_string=None, payload_string=None):
            key = ''        # api_key
            secret = ''     # api_secret
            t = time.time()
            m = hashlib.sha512()
            m.update((payload_string or "").encode('utf-8'))
            hashed_payload = m.hexdigest()
            s = '%s\\n%s\\n%s\\n%s\\n%s' % (method, url, query_string or "",
                                            hashed_payload, t)
            sign = hmac.new(secret.encode('utf-8'), s.encode('utf-8'),
                            hashlib.sha512).hexdigest()
            return {'KEY': key, 'Timestamp': str(t), 'SIGN': sign}
    """
    t = time.time()
    m = hashlib.sha512()
    m.update((payload_string or "").encode('utf-8'))
    hashed_payload = m.hexdigest()
    s = '%s\n%s\n%s\n%s\n%s' % (method, url, query_string or "",
                                hashed_payload, t)
    sign = hmac.new(SECRET.encode('utf-8'), s.encode('utf-8'),
                    hashlib.sha512).hexdigest()
    return {'KEY': KEY, 'Timestamp': str(t), 'SIGN': sign}


# (label, method, path, expected query string, expected body)
SIGN_CASES = [
    ('GET with query params',
     'GET', '/api/v1/dex_futures/usdt/orders',
     'status=open&contract=Q_USDT&limit=100', ''),
    ('GET no params',
     'GET', '/api/v1/dex_futures/usdt/accounts', '', ''),
    ('DELETE with query params',
     'DELETE', '/api/v1/dex_futures/usdt/orders', 'contract=Q_USDT', ''),
    ('POST JSON body',
     'POST', '/api/v1/dex_futures/usdt/orders', '',
     '{"contract":"Q_USDT","size":100,"price":"0","tif":"ioc"}'),
    ('POST query-string params (leverage)',
     'POST', '/api/v1/dex_futures/usdt/positions/Q_USDT/leverage',
     'leverage=10', ''),
]


@pytest.mark.parametrize('client_cls', CLIENTS, ids=lambda c: c.__name__)
@pytest.mark.parametrize('label,method,path,query,body', SIGN_CASES,
                         ids=[c[0] for c in SIGN_CASES])
def test_signature_matches_docs_reference(client_cls, label, method, path,
                                         query, body):
    """``_sign`` must reproduce the venue's own reference signer exactly.

    ``time.time()`` is called independently on each side, so the two timestamps
    can differ by a fraction of a second. That is fine here: this asserts the
    *shape* is a raw float and that every other pre-image component is right.
    Determinism of the timestamp itself is covered by
    ``test_timestamp_is_raw_untruncated_float``.
    """
    api = client_cls(api_key=KEY, secret=SECRET)
    expected = docs_gen_sign(method, path, query or None, body or None)
    got = api._sign(method, path, query, body)

    assert got['KEY'] == expected['KEY']
    assert got['Timestamp'].count('.') == 1, (
        f"{label}: Timestamp must be the raw float from time.time(), got "
        f"{got['Timestamp']!r}")

    # Recompute the digest with OUR timestamp so the comparison isolates the
    # pre-image from clock skew between the two calls.
    hashed = hashlib.sha512(body.encode('utf-8')).hexdigest() if body else \
        hashlib.sha512(b'').hexdigest()
    sign_payload = f'{method}\n{path}\n{query}\n{hashed}\n{got["Timestamp"]}'
    expected_sign = hmac.new(SECRET.encode('utf-8'),
                             sign_payload.encode('utf-8'),
                             hashlib.sha512).hexdigest()
    assert got['SIGN'] == expected_sign, f"{label}: pre-image diverged"


@pytest.mark.parametrize('client_cls', CLIENTS, ids=lambda c: c.__name__)
def test_empty_body_hashes_to_sha512_of_empty_string(client_cls):
    """A GET with no payload must hash ``sha512("")``, not an empty string.

    The docs' ``gen_sign`` does ``sha512(payload_string or "")``, so a
    bodyless request signs the well-known empty digest ``cf83e1...da3e``.
    """
    api = client_cls(api_key=KEY, secret=SECRET)
    assert api.EMPTY_BODY_HASH == hashlib.sha512(b'').hexdigest()
    assert api.EMPTY_BODY_HASH.startswith('cf83e1357eefb8bd')
    assert api._body_string(None) == ''
    assert api._body_string({}) == ''


@pytest.mark.parametrize('client_cls', CLIENTS, ids=lambda c: c.__name__)
def test_timestamp_is_raw_untruncated_float(client_cls):
    """The timestamp must round-trip identically under both server readings.

    The docs' prose says "Unix time in seconds" and their cURL snippets use
    ``$(date +%s)`` (an integer), but the reference signer in the SAME section
    uses ``t = time.time()`` — a raw float — in both the pre-image and the
    header. A server that re-rendered the timestamp as an integer would reject
    its own reference implementation, so the float is the form consistent with
    both. It is also stable whether the server reads the header verbatim or
    parses-then-re-renders it, whereas an integer is only stable verbatim.
    """
    api = client_cls(api_key=KEY, secret=SECRET)
    ts = api._sign('GET', '/api/v1/dex_futures/usdt/accounts')['Timestamp']

    assert '.' in ts, f"timestamp truncated to int: {ts!r}"
    # Parsed and re-rendered by the server, this must still be byte-identical.
    assert str(float(ts)) == ts, (
        f"timestamp does not survive parse-and-re-render: {ts!r} -> "
        f"{str(float(ts))!r}")
    assert abs(float(ts) - time.time()) < 60, "docs require < 60s clock skew"


@pytest.mark.parametrize('client_cls', CLIENTS, ids=lambda c: c.__name__)
class TestParamsRouting:
    """``sign_request`` must route params by verb, not by a fixed default."""

    @staticmethod
    def _capture(client_cls, endpoint_name, method, params):
        """Invoke a named endpoint method with the HTTP session stubbed out."""
        captured = {}

        class _Resp:
            def json(self_inner):
                return {}

        class _Session:
            def request(self_inner, m, url, **kw):
                captured.update(method=m.upper(), url=url,
                                headers=dict(kw.get('headers') or {}),
                                body=kw.get('data'))
                return _Resp()

        api = client_cls(api_key=KEY, secret=SECRET)
        api.session = _Session()
        api.settle = 'usdt'
        getattr(api, endpoint_name)(params)
        return captured

    def test_get_puts_params_on_query_string_with_no_body(self, client_cls):
        got = self._capture(client_cls, 'list_orders', 'GET',
                            {'status': 'open', 'contract': 'Q_USDT',
                             'limit': 100})
        assert got['method'] == 'GET'
        assert 'status=open' in got['url'] and 'contract=Q_USDT' in got['url']
        assert got['body'] is None, (
            "a GET must not carry a body — the server rebuilds the pre-image "
            "from the query string and an empty payload")

    def test_delete_puts_params_on_query_string_with_no_body(self, client_cls):
        got = self._capture(client_cls, 'cancel_all_orders', 'DELETE',
                            {'contract': 'Q_USDT'})
        assert got['method'] == 'DELETE'
        assert 'contract=Q_USDT' in got['url']
        assert got['body'] is None

    def test_post_sends_json_body_with_empty_query(self, client_cls):
        payload = {'contract': 'Q_USDT', 'size': 100, 'price': '0',
                   'tif': 'ioc'}
        got = self._capture(client_cls, 'create_order', 'POST', payload)
        assert got['method'] == 'POST'
        assert '?' not in got['url'], "a body POST must not add a query string"
        assert json.loads(got['body']) == payload
        # The signed digest must be over the exact bytes that go on the wire.
        signed = hashlib.sha512(got['body'].encode('utf-8')).hexdigest()
        preimage = f"POST\n/api/v1/dex_futures/usdt/orders\n\n{signed}\n{got['headers']['Timestamp']}"
        assert hmac.new(SECRET.encode(), preimage.encode(),
                        hashlib.sha512).hexdigest() == got['headers']['SIGN']

    def test_post_leverage_uses_query_string_with_empty_body(self, client_cls):
        """GateDEX puts ``leverage`` on the query string of a POST.

        Signing the body here would fail — the documented example is
        ``gen_sign('POST', prefix + url, 'leverage=10')`` with no payload.
        """
        got = self._capture(client_cls, 'update_position_leverage', 'POST',
                            {'contract': 'Q_USDT', 'leverage': 10})
        assert got['method'] == 'POST'
        assert got['url'].startswith(
            'https://') and '/positions/Q_USDT/leverage' in got['url'], got['url']
        assert 'leverage=10' in got['url']
        assert got['body'] is None

@pytest.fixture(params=[AdenFutureSdk, GateperpdexFutureSdk])
def dex_sdk(request, monkeypatch):
    cls = request.param
    monkeypatch.setattr(cls.__module__ + '.sleep', lambda seconds: None)
    sdk = cls.__new__(cls)
    sdk.error_message = {'msg': 'error'}
    sdk.skip_message = {'msg': 'skip'}
    sdk.order_max_attempts = 4
    sdk.order_timeout_secs = 30
    sdk.session_auth = Mock()
    sdk.get_price = Mock(return_value=100)
    sdk.log_error = Mock(return_value=sdk.error_message)
    return sdk


@pytest.mark.parametrize('action', ['open', 'close'])
@pytest.mark.parametrize('kind', ['fill', 'limit'])
@pytest.mark.parametrize('long', [True, False])
def test_replacement_quantity(dex_sdk, action, kind, long):
    sdk = dex_sdk
    close = action == 'close'
    buy = long != close
    sdk.place_order = Mock(side_effect=[{'id': 1}, {'id': 2}, {'id': 3}])
    done = {'id': 3, 'status': 'finished', 'finish_as': 'filled'}
    sdk.get_order = Mock(side_effect=[
        {'id': 1, 'status': 'finished', 'size': 10 if buy else -10, 'left': '6', 'finish_as': 'ioc'},
        {'id': 2, 'status': 'finished', 'size': 6 if buy else -6, 'left': '2', 'finish_as': 'cancelled'},
        done,
    ])
    kwargs = {'price': 100} if kind == 'limit' else {}
    method = getattr(sdk, f'{action}_position_{kind}')
    assert method('BTCUSDT', 10, 2, is_long=long, **kwargs) == done
    assert [c.args[1] for c in sdk.place_order.call_args_list] == [10, 6, 2]
    for c in sdk.place_order.call_args_list:
        assert c.args[3:5] == ('buy' if buy else 'sell', close)
    sdk.log_error.assert_not_called()


@pytest.mark.parametrize('left', [None, 'bad', 'nan', 0, 11])
def test_no_resubmit_with_unknown_remainder(dex_sdk, left):
    sdk = dex_sdk
    sdk.place_order = Mock(return_value={'id': 1})
    sdk.get_order = Mock(return_value={'id': 1, 'status': 'finished', 'size': 10,
                                       'left': left, 'finish_as': 'ioc'})
    assert sdk.open_position_fill('BTCUSDT', 10, 2, True) == sdk.error_message
    sdk.place_order.assert_called_once()


def test_no_ambiguous_submit_or_unbounded_retry(dex_sdk, monkeypatch):
    sdk = dex_sdk
    sdk.place_order = Mock(return_value=sdk.error_message)
    assert sdk.open_position_fill('BTCUSDT', 10, 2, True) == sdk.error_message
    sdk.place_order.assert_called_once()
    sdk.get_order = Mock(return_value=sdk.error_message)
    assert sdk.loop_cancel('BTCUSDT', 1) == sdk.error_message
    assert sdk.get_order.call_count == sdk.order_max_attempts
    sdk.place_order.reset_mock()
    monkeypatch.setattr(type(sdk).__module__ + '.monotonic', Mock(side_effect=[0, 31]))
    assert sdk.open_position_limit('BTCUSDT', 10, 2, 100, True) == sdk.error_message
    sdk.place_order.assert_not_called()
    sdk.log_error.assert_not_called()


def test_targeted_cancel_never_expands_scope(dex_sdk):
    sdk = dex_sdk
    api = sdk.session_auth
    api.cancel_batch_orders.return_value = []
    rows = [{'contract': 'BTC_USDT', 'size': '0.25', 'id': 1},
            {'contract': 'BTC_USDT', 'size': '-0.25', 'id': 2},
            {'contract': 'BTC_USDT', 'size': '1'}]
    sdk.cancel_side_orders('BTCUSDT', side='SELL', all_order=rows)
    api.cancel_batch_orders.assert_called_once_with(['2'])
    api.reset_mock()
    sdk.cancel_side_orders('BTCUSDT', all_order=rows[-1:])
    for bad in ([None], ['ok', ''], [False], ['..'], [0]):
        assert sdk.cancel_orders('BTCUSDT', bad) == sdk.skip_message
    assert sdk.cancel_all_orders(' ') == sdk.skip_message
    assert not api.mock_calls
    sdk.cancel_orders('BTCUSDT', [12], 'client')
    api.cancel_batch_orders.assert_called_once_with(['12', 't-client'])
    api.cancel_all_orders.assert_not_called()


def test_amend_requires_confirmed_side(dex_sdk):
    sdk = dex_sdk
    api = sdk.session_auth
    for row in ({'label': 'NOT_FOUND'}, {}, {'id': 3, 'status': 'open', 'size': 4}):
        api.get_order.return_value = row
        assert sdk.modify_order('BTCUSDT', 101, 3, 1) in (sdk.error_message, sdk.skip_message)
    api.amend_order.assert_not_called()
    api.get_order.return_value = {'id': 1, 'status': 'open', 'size': '-4', 'text': 't-x'}
    api.amend_order.return_value = {'id': 1}
    sdk.modify_order('BTCUSDT', 101, 3, clientOid='t-x')
    api.amend_order.assert_called_once_with({'order_id': 't-x', 'size': '-3', 'price': '101'})


def test_balance_and_long_client_label(dex_sdk, monkeypatch):
    sdk = dex_sdk
    sdk.get_account_wallet = Mock(side_effect=[sdk.error_message, {'available': '0', 'total': '0'}])
    assert sdk.get_balance() == (0, 0)
    assert sdk.last_error_class == 'BalanceUnavailable'
    assert sdk.get_balance() == (0, 0)
    assert sdk.last_error_class == ''
    monkeypatch.setattr(type(sdk).__module__ + '.common.random_digits', lambda n: 1234567890)
    assert sdk.create_client_oid('A' * 35) == 't-' + 'A' * 18 + '1234567890'
