"""Regression tests for the repo-wide pyureq auth-transport contract.

CLAUDE.md states the rule every API client must follow:

    Every API client uses ``pyureq.Session()`` for auth calls (mirrors Gate.io
    pattern). ``self.scraping`` is configurable for public reads.

The audit that motivated this file found 30 API clients that either never
created a ``pyureq.Session()`` at all, or created one but still routed their
SIGNED traffic through ``self.scraping`` / bare ``requests.*``.

The subtle part is the wire format. Moving a signed call from ``requests`` to
``pyureq`` is only safe when the bytes on the wire stay identical to the bytes
that were signed:

* ``requests`` encodes a space in a query value as ``+``; ``pyureq`` uses
  ``%20``. Decoding yields the same value, so this is safe ONLY when the
  signature is not computed over the raw query string.
* ``pyureq``'s ``json=`` emits COMPACT JSON (``{"a":1}``) while ``requests``
  emits ``{"a": 1}``. A signature over ``json.dumps(params)`` must therefore be
  sent with ``data=<the signed string>``, not ``json=params``.
* ``pyureq``'s ``params=`` cannot take a pre-encoded string (it unpacks it
  character by character), so a canonical query string must be appended to the
  URL by hand.
* A hand-built URL (``url + "?query" + signature``) is passed through
  byte-for-byte by ``pyureq`` — that is the safe way to carry a signature in
  the query string.

These tests pin all of that down.
"""
import ast
import inspect
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "nexrade" / "api"

# HTTP verbs a transport call can use.
VERBS = frozenset(
    ('get', 'post', 'put', 'delete', 'patch', 'head', 'options', 'request')
)


def _api_classes():
    """Yield ``(path, class)`` for every ``*Api`` client under nexrade/api."""
    for path in sorted(API_ROOT.rglob("*.py")):
        if path.name == "__init__.py":
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except SyntaxError:  # pragma: no cover - defensive
            continue
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name.endswith("Api"):
                yield path, node


def _transports(fn):
    """Return the transports a method calls: ``self.session``/``self.scraping``/``requests``."""
    found = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr not in VERBS:
            continue
        value = node.value
        if isinstance(value, ast.Attribute) and value.attr in (
                "scraping", "session", "_session"):
            found.add("self." + value.attr)
        elif isinstance(value, ast.Name) and value.id == "requests":
            found.add("requests")
    return found


def _looks_signed(fn):
    """Does this method carry an authenticated signature?"""
    name = fn.name.lower()
    if any(k in name for k in ("sign", "private", "auth")):
        return True
    src = ast.dump(fn)
    return any(k in src for k in (
        "hmac", "hashlib", "sha256", "sha512", "sha1", "signature"))


class TestEveryApiClientHasAPyureqSession:
    """Every API client must create a ``pyureq.Session()``."""

    def test_all_api_classes_create_a_pyureq_session(self):
        missing = []
        for path, cls in _api_classes():
            creates = False
            for node in ast.walk(cls):
                if not isinstance(node, ast.Assign):
                    continue
                if not any(isinstance(t, ast.Attribute) and t.attr == "session"
                           for t in node.targets):
                    continue
                if not isinstance(node.value, ast.Call):
                    continue
                func = node.value.func
                if getattr(func, "attr", "") != "Session":
                    continue
                if "pyureq" in ast.dump(func):
                    creates = True
            if not creates:
                missing.append(
                    f"{path.relative_to(REPO_ROOT)}::{cls.name}")
        assert not missing, (
            "these API clients never create a pyureq.Session(): "
            + ", ".join(missing)
        )

    def test_live_clients_expose_a_pyureq_session_instance(self):
        """A client that cannot be constructed hides the defect from the AST scan."""
        from nexrade.api.bingx import BingXFutureApi
        from nexrade.api.bitget import BitgetFutureApi
        from nexrade.api.htx.v1.future import HTXFutureApi
        from nexrade.api.kucoin import KuCoinFutureApi

        clients = (
            BingXFutureApi('K', 'S'),
            BitgetFutureApi('K', 'S', 'P'),
            HTXFutureApi('K', 'S', ''),
            KuCoinFutureApi('K', 'S', 'P'),
        )
        for api in clients:
            assert type(api.session).__module__.startswith('pyureq'), (
                f"{type(api).__name__}.session is not a pyureq session"
            )


class TestSignedCallsNeverUseThePublicTransport:
    """Signed requests must not ride ``self.scraping`` or bare ``requests``."""

    def test_no_signed_method_uses_scraping_or_raw_requests(self):
        offenders = []
        for path, cls in _api_classes():
            for fn in cls.body:
                if not isinstance(fn, ast.FunctionDef):
                    continue
                if not _looks_signed(fn):
                    continue
                transports = _transports(fn)
                wrong = transports - {"self.session"}
                if wrong:
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}::{cls.name}.{fn.name}"
                        f" -> {sorted(wrong)}"
                    )
        assert not offenders, (
            "signed calls must use self.session: " + "; ".join(offenders)
        )

    def test_public_reads_keep_the_configurable_transport(self):
        """The other half of the contract: public reads stay on ``scraping``."""
        from nexrade.api.bingx import BingXFutureApi
        from nexrade.api.htx.v1.future import HTXFutureApi

        for cls in (BingXFutureApi, HTXFutureApi):
            src = inspect.getsource(cls.public_request)
            assert 'self.scraping' in src, (
                f"{cls.__name__}.public_request must keep using self.scraping"
            )


class TestSignedWireFormatIsPreserved:
    """The bytes on the wire must match the bytes that were signed."""

    def test_coinex_get_signs_the_query_string_it_sends(self):
        """CoinEx signs ``method + path?query + timestamp``.

        The query string is part of the signature, so it must reach the wire
        verbatim — building the URL by hand, not letting the transport
        re-encode a ``params=`` dict.
        """
        import hmac
        import hashlib
        import time
        from nexrade.api.coinex import CoinexFutureApi

        secret = 'TESTSECRET'
        api = CoinexFutureApi('KEY', secret)
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'code': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

        api.session = FakeSession()

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('GET', '/v2/futures/pending-order',
                             {'market': 'BTCUSDT', 'market_type': 'FUTURES'})
        finally:
            time.time = real_time

        prepared = ('GET' + '/v2/futures/pending-order'
                    '?market=BTCUSDT&market_type=FUTURES' + '1700490703564')
        expected = hmac.new(bytes(secret, 'latin-1'),
                            msg=bytes(prepared, 'latin-1'),
                            digestmod=hashlib.sha256).hexdigest().lower()
        assert captured['headers']['X-COINEX-SIGN'] == expected
        # The URL carries the signed query string; no re-encoding happens.
        assert captured['url'].endswith(
            '/v2/futures/pending-order?market=BTCUSDT&market_type=FUTURES'
        )
        assert captured['params'] is None, (
            "the signed query string must not be re-encoded by the transport"
        )

    def test_bitmart_get_signs_the_query_string_it_sends(self):
        """Bitmart signs ``timestamp#memo#queryString`` for GET."""
        import hmac
        import hashlib
        import time
        from urllib.parse import urlencode
        from nexrade.api.bitmart import BitmartSpotApi

        secret = 'TESTSECRET'
        passphrase = 'MEMO'
        api = BitmartSpotApi('KEY', secret, passphrase)
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'code': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

        api.session = FakeSession()
        params = {'symbol': 'BTCUSDT', 'limit': 100}

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('GET', '/spot/v1/order', params)
        finally:
            time.time = real_time

        query_string = urlencode(params)
        payload = f'1700490703564#{passphrase}#{query_string}'
        expected = hmac.new(secret.encode(), payload.encode(),
                            hashlib.sha256).hexdigest()
        assert captured['headers']['X-BM-SIGN'] == expected
        assert captured['url'].endswith('/spot/v1/order?' + query_string)
        assert captured['params'] is None, (
            "the signed query string must not be re-encoded by the transport"
        )

    def test_bitmart_post_sends_the_exact_body_it_signed(self):
        """Bitmart signs ``timestamp#memo#body`` for POST — the body must be
        byte-identical on the wire."""
        import hmac
        import hashlib
        import json
        import time
        from nexrade.api.bitmart import BitmartSpotApi

        secret = 'TESTSECRET'
        passphrase = 'MEMO'
        api = BitmartSpotApi('KEY', secret, passphrase)
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'code': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers, data=data)
                return FakeResp()

        api.session = FakeSession()
        params = {'symbol': 'BTCUSDT', 'side': 'buy', 'size': '0.1'}

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('POST', '/spot/v1/order', params)
        finally:
            time.time = real_time

        body = json.dumps(params, separators=(',', ':'))
        payload = f'1700490703564#{passphrase}#{body}'
        expected = hmac.new(secret.encode(), payload.encode(),
                            hashlib.sha256).hexdigest()
        assert captured['headers']['X-BM-SIGN'] == expected
        assert captured['data'] == body

    def test_kraken_json_branch_sends_the_exact_bytes_it_signed(self):
        """Kraken signs ``sha256(nonce + post_data)``.

        ``pyureq``'s ``json=`` emits COMPACT JSON while Kraken signs
        ``json.dumps(params)`` (with spaces) — so the signed string has to go
        on the wire verbatim instead of through ``json=``.
        """
        import base64
        import hashlib
        import hmac
        import json
        from nexrade.api.kraken import KrakenSpotApi

        api_key = 'KEY'
        api_secret = base64.b64encode(b'rawsecret').decode()
        api = KrakenSpotApi(api_key, api_secret)
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'error': []}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        json=None, timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                data=data, json=json)
                return FakeResp()

        api.session = FakeSession()
        params = {'pair': 'XBTUSD', 'type': 'buy', 'ordertype': 'limit'}
        api.sign_request('POST', '/0/private/AddOrder', params, do_json=True)

        sign_data = json.dumps(params)
        assert captured['json'] is None, (
            "json= would re-serialize compactly and break the signature"
        )
        assert captured['data'] == sign_data

        # And the signature itself must be computed over those same bytes.
        # The nonce is injected into ``params`` before signing, so it is part
        # of ``sign_data`` — read it back from the signed payload.
        nonce = str(json.loads(sign_data)['nonce'])
        expected = base64.b64encode(
            hmac.new(base64.b64decode(api_secret),
                     b'/0/private/AddOrder'
                     + hashlib.sha256((nonce + sign_data).encode()).digest(),
                     hashlib.sha512).digest()
        ).decode()
        assert captured['headers']['API-Sign'] == expected

    def test_upbit_canonical_query_string_reaches_the_wire(self):
        """Upbit hashes the canonical form-encoded string.

        ``pyureq``'s ``params=`` cannot take a pre-encoded string, so the
        canonical string must be appended to the URL by hand.
        """
        import hashlib
        import jwt
        from urllib.parse import urlencode
        from nexrade.api.upbit import UpbitSpotApi

        api = UpbitSpotApi('KEY', 'SECRET')
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'status': 'ok'}

        class FakeSession:
            def _capture(self, method, url, headers=None, params=None, data=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                return self._capture(method, url, headers, params, data)

            def get(self, url, headers=None, timeout=None, proxies=None):
                return self._capture('GET', url, headers)

            def delete(self, url, headers=None, timeout=None, proxies=None):
                return self._capture('DELETE', url, headers)

            def post(self, url, headers=None, data=None, timeout=None,
                     proxies=None):
                return self._capture('POST', url, headers, None, data)

        api.session = FakeSession()
        params = {'market': 'KRW-BTC', 'side': 'bid'}
        canonical = urlencode(sorted(params.items()))
        api.sign_request('GET', '/v1/orders', params)

        assert captured['url'].endswith('/v1/orders?' + canonical)
        assert captured['params'] is None, (
            "a pre-encoded canonical string cannot be passed via params="
        )
        assert captured['headers']['Authorization'].startswith('Bearer ')
        # The JWT must carry the hash of the canonical string.
        token = captured['headers']['Authorization'][len('Bearer '):]
        payload = jwt.decode(token, 'SECRET', algorithms=['HS256'])
        assert payload['query_hash'] == hashlib.sha512(canonical.encode()).hexdigest()
        assert payload['query_hash_alg'] == 'SHA512'

    def test_bybit_get_sends_the_hand_built_signed_url(self):
        """Bybit signs the query string, so the URL must be hand-built."""
        import hmac
        import time
        from urllib.parse import urlencode
        from nexrade.api.bybit import BybitFutureApi

        api = BybitFutureApi('KEY', 'SECRET', '')
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'retCode': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

        api.session = FakeSession()
        params = {'category': 'linear', 'symbol': 'BTCUSDT'}

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('GET', '/v5/order/realtime', params)
        finally:
            time.time = real_time

        query_str = urlencode(params)
        prehash = f'1700490703564KEY5000{query_str}'
        expected = hmac.new(b'SECRET', prehash.encode(),
                            'sha256').hexdigest()
        assert captured['headers']['X-BAPI-SIGN'] == expected
        assert captured['url'].endswith('/v5/order/realtime?' + query_str)
        assert captured['params'] is None

    def test_bingx_signature_travels_in_the_query_string(self):
        """BingX puts the signature in the query string, never in a header."""
        import hmac
        import hashlib
        import time
        from urllib.parse import urlencode
        from nexrade.api.bingx import BingXFutureApi

        secret = 'TESTSECRET'
        api = BingXFutureApi('KEY', secret)
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'code': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

        api.session = FakeSession()
        params = {'symbol': 'BTC-USDT'}

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('POST', '/openApi/swap/v2/trade/order', params)
        finally:
            time.time = real_time

        signed_params = {**params, 'timestamp': '1700490703564'}
        query = urlencode(signed_params)
        expected = hmac.new(secret.encode(), query.encode(),
                            hashlib.sha256).hexdigest()
        assert captured['url'].endswith(f'&signature={expected}')
        assert 'X-BX-SIGNATURE' not in captured['headers']
        assert captured['params'] is None, (
            "the signed query string must not be re-encoded by the transport"
        )

    def test_bitget_futures_get_sends_the_hand_built_signed_url(self):
        """Bitget signs ``timestamp + method + request_path + body``.

        The query string is folded into ``request_path`` BEFORE the
        signature is computed, so the URL must go out as built.
        """
        import base64
        import hmac
        import time
        from hashlib import sha256
        from nexrade.api.bitget import BitgetFutureApi

        secret = 'TESTSECRET'
        api = BitgetFutureApi('KEY', secret, 'MEMO')
        captured = {}

        class FakeResp:
            headers = {}
            status_code = 200

            def json(self):
                return {'code': 0}

        class FakeSession:
            def request(self, method, url, headers=None, params=None, data=None,
                        timeout=None, proxies=None):
                captured.update(method=method, url=url, headers=headers,
                                params=params, data=data)
                return FakeResp()

            def get(self, url, headers=None, timeout=None, proxies=None):
                captured.update(method='GET', url=url, headers=headers)
                return FakeResp()

            def post(self, url, headers=None, data=None, timeout=None,
                     proxies=None):
                captured.update(method='POST', url=url, headers=headers, data=data)
                return FakeResp()

            def delete(self, url, headers=None, timeout=None, proxies=None):
                captured.update(method='DELETE', url=url, headers=headers)
                return FakeResp()

        api.session = FakeSession()
        params = {'symbol': 'BTCUSDT', 'productType': 'USDT-FUTURES'}

        real_time = time.time
        time.time = lambda: 1700490703.564
        try:
            api.sign_request('GET', '/api/mix/v1/order/current', params)
        finally:
            time.time = real_time

        # Bitget folds the params into the path with ``k=v&`` (no quoting).
        request_path = ('/api/mix/v1/order/current'
                        '?symbol=BTCUSDT&productType=USDT-FUTURES')
        prehash = '1700490703564' + 'GET' + request_path
        expected = base64.b64encode(
            hmac.new(secret.encode(), prehash.encode(), sha256).digest()
        )
        assert captured['headers']['ACCESS-SIGN'] == expected
        assert captured['url'].endswith(request_path)
        assert 'params' not in captured, (
            "the signed query string must not be re-encoded by the transport"
        )


class TestPyureqWireSemantics:
    """The transport differences this migration depends on."""

    def test_pyureq_params_cannot_take_a_pre_encoded_string(self):
        """A canonical query string must be appended to the URL by hand."""
        import pyureq
        with pytest.raises(ValueError):
            pyureq.Session().request('GET', 'http://127.0.0.1:1/x',
                                      params='a=1&b=2')

    def test_pyureq_json_is_compact_while_requests_is_spaced(self):
        """A signature over ``json.dumps(params)`` must not use ``json=``."""
        import json
        import pyureq.sessions as sessions
        payload = {'a': 1, 'b': 'x y'}
        assert json.dumps(payload) != json.dumps(payload, separators=(',', ':'))
        # pyureq's json= path uses the compact separators.
        assert sessions._prepare_body(None, payload)[0] == \
            json.dumps(payload, separators=(',', ':')).encode('utf-8')

    def test_pyureq_data_str_is_sent_verbatim(self):
        """``data=<str>`` must reach the wire byte-for-byte."""
        import pyureq.sessions as sessions
        body, content_type = sessions._prepare_body('a=1&b=x%20y', None)
        assert body == b'a=1&b=x%20y'
        assert content_type is None, (
            "an explicit Content-Type header must not be overridden"
        )

    def test_hand_built_urls_are_passed_through_verbatim(self):
        """A signature carried in the query string survives the transport."""
        import pyureq.sessions as sessions
        src = inspect.getsource(sessions._dispatch)
        assert 'params_list = params or None' in src
        assert "url=url" in src
