"""Blofin USDT/USDC-M perpetual-futures REST client (``https://openapi.blofin.com``).

Blofin is an OKX-lineage venue (founded by ex-OKX staff): same ``ACCESS-*``
header auth, same ``/api/v1/...`` REST tree, same
``{"code": "0", "msg": "success", "data": [...]}`` envelope — the code field
is a STRING on the wire and every single-item response is still a list. Unlike
OKX there is no ``v5`` and symbols use the *quote-currency* tail, e.g.
``BTC-USDT`` and ``BTC-USDC`` (no ``-SWAP`` suffix; Blofin rejects it).

Signing (per the docs, mirrored by  ``blofin`` exchange — the two agree):

    auth      = requestPath + method + timestamp + timestamp + body
    ACCESS-SIGN = Base64(HMAC-SHA256(secret, auth))

where ``requestPath`` is ``/api/v1/{path}`` (query params appended for GET, in
sorted order), ``timestamp`` appears TWICE (once for ACCESS-TIMESTAMP and once
for ACCESS-NONCE — both are the same milliseconds value), and ``body`` is the
compact JSON payload for POST (empty otherwise). Headers:

    ACCESS-KEY, ACCESS-PASSPHRASE, ACCESS-TIMESTAMP, ACCESS-NONCE, ACCESS-SIGN

Responses are bare JSON; errors come back with HTTP 200 and a non-zero ``code``
(same convention as OKX). There is no separate testnet contract host — the
demo-trading host mirrors it for the paper-trading tenant, and ``testnet``
selects it (repo convention).
"""

import base64
import hashlib
import hmac
import json
import orjson
import time

import requests

import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq  # noqa: E402


class BlofinFutureApi:
    MAINNET_URL = "https://openapi.blofin.com"
    TESTNET_URL = "https://demo-trading-openapi.blofin.com"

    PREFIX = "/api/v1"

    def __init__(self, api_key="", api_secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        """
        Args:
            api_key (str):       Blofin API key -> ``ACCESS-KEY`` header.
            api_secret (str):    HMAC-SHA256 signing key.
            passphrase (str):    API passphrase -> ``ACCESS-PASSPHRASE`` header
                                 (required by Blofin, unlike OKX it is a pass
                                 phrase set at key creation).
            timeout (int):       request timeout in seconds.
            scraping:            session/library used for PUBLIC endpoints.
            proxies (dict):      proxy settings.
            save_header (bool):  keep last response headers on ``self.header``.
            testnet (bool):      use demo-trading-openapi.blofin.com.
        """
        self.api_key = api_key or ""
        self.api_secret = api_secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        self.session = pyureq.Session()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _query_string(params):
        """``k=v&k2=v2`` query string in INSERTION order.

         (the live-validated reference) builds the signed GET path with its
        ``urlencode`` in *insertion* order — no key sorting — and Blofin signs
        exactly the query it sends. ``None`` values are dropped, booleans
        lowercased. NOTE: earlier this sorted keys;  does not, and the
        server recomputes the signature from the URL it received, so matching
         byte-for-byte is what keeps private GETs valid.
        """
        if not params:
            return ''
        parts = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            parts.append(f"{key}={value}")
        return '&'.join(parts)

    @staticmethod
    def _body_string(params):
        if params is None or params == {} or params == []:
            return ''
        return orjson.dumps(params).decode('utf-8')

    def _path(self, endpoint):
        if not endpoint.startswith('/'):
            endpoint = '/' + endpoint
        return f"{self.PREFIX}{endpoint}"

    def _sign(self, method, path, query_string='', payload_string='',
              timestamp=None):
        """Return the ACCESS-* headers.

        ``path`` is the /api/v1-prefixed request path (query appended for GET).

        The digest convention matters: ``ACCESS-SIGN`` is the Base64 of the
        HEX STRING of the HMAC digest, NOT Base64 of the raw bytes — verified
        against .blofin (whose live-validated ``sign`` does
        ``string_to_base64(self.hmac(...))`` with hmac returning hex). The two
        differ in length (88 vs 44 chars); the raw-bytes variant is what I
        originally shipped and would be rejected by the server.
        """
        ts = timestamp if timestamp is not None else str(int(time.time() * 1000))
        sign_path = path + (f"?{query_string}" if query_string else '')
        auth = sign_path + method.upper() + ts + ts + payload_string
        digest = hmac.new(self.api_secret.encode('utf-8'),
                          auth.encode('utf-8'), hashlib.sha256).hexdigest()
        signature = base64.b64encode(digest.encode('utf-8')).decode('utf-8')
        return {
            'ACCESS-KEY': self.api_key,
            'ACCESS-PASSPHRASE': self.passphrase,
            'ACCESS-TIMESTAMP': ts,
            'ACCESS-NONCE': ts,
            'ACCESS-SIGN': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def public_request(self, method, path, params=None):
        """Public request — uses ``self.scraping`` (caller-configurable)."""
        url = self.base_url + path
        query_string = self._query_string(params)
        if query_string:
            url = f"{url}?{query_string}"
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        response = self.scraping.request(method, url, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
        return self._finish(response)

    def sign_request(self, method, path, params=None):
        """Authenticated request — uses ``self.session`` (pyureq.Session).

        The query string/body is built ONCE, signed, and sent verbatim, so what
        the server re-hashes matches what was hashed.
        """
        method_upper = method.upper()
        if method_upper in ('GET', 'DELETE'):
            query_string = self._query_string(params)
            payload_string = ''
        else:
            query_string = ''
            payload_string = self._body_string(params)

        headers = self._sign(method_upper, path, query_string, payload_string)
        url = self.base_url + path
        if query_string:
            url = f"{url}?{query_string}"

        if payload_string:
            response = self.session.request(method_upper, url, headers=headers,
                                            data=payload_string,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
        else:
            response = self.session.request(method_upper, url, headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
        return self._finish(response)

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_instruments(self, params):
        """Contract metadata. GET /market/instruments (instType=SWAP)"""
        return self.public_request('GET', self._path('/market/instruments'), params)

    def get_tickers(self, params):
        """24h tickers. GET /market/tickers (instType=SWAP[, instId])"""
        return self.public_request('GET', self._path('/market/tickers'), params)

    def get_books(self, params):
        """Order book. GET /market/books (instId, size)"""
        return self.public_request('GET', self._path('/market/books'), params)

    def get_trades(self, params):
        """Public trades. GET /market/trades (instId[, limit])"""
        return self.public_request('GET', self._path('/market/trades'), params)

    def get_candles(self, params):
        """OHLCV. GET /market/candles (instId, bar[, limit]) — DESCENDING. 9 fields."""
        return self.public_request('GET', self._path('/market/candles'), params)

    def get_funding_rate(self, params):
        """Current funding. GET /market/funding-rate (instId)"""
        return self.public_request('GET', self._path('/market/funding-rate'), params)

    def get_funding_rate_history(self, params):
        """Funding history. GET /market/funding-rate-history (instId[, before/after/limit])"""
        return self.public_request('GET', self._path('/market/funding-rate-history'), params)

    def get_mark_price(self, params):
        """Mark price. GET /market/mark-price (instType[, instId])"""
        return self.public_request('GET', self._path('/market/mark-price'), params)

    def get_position_tiers(self, params):
        """Risk-limit tiers. GET /market/position-tiers (instType, tdMode[, instId])"""
        return self.public_request('GET', self._path('/market/position-tiers'), params)

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_account_balance(self, params):
        """Futures/swap account balance. GET /account/balance"""
        return self.sign_request('GET', self._path('/account/balance'), params)

    def get_asset_balances(self, params):
        """Funding account. GET /asset/balances (accountType)"""
        return self.sign_request('GET', self._path('/asset/balances'), params)

    def set_margin_mode(self, params):
        """Set cross/isolated. POST /account/set-margin-mode"""
        return self.sign_request('POST', self._path('/account/set-margin-mode'), params)

    def set_position_mode(self, params):
        """Set net/long_short. POST /account/set-position-mode"""
        return self.sign_request('POST', self._path('/account/set-position-mode'), params)

    def set_leverage(self, params):
        """Set leverage. POST /account/set-leverage (instId, leverage, marginMode)"""
        return self.sign_request('POST', self._path('/account/set-leverage'), params)

    def get_positions(self, params):
        """Open positions. GET /account/positions ([instId])"""
        return self.sign_request('GET', self._path('/account/positions'), params)

    def get_positions_history(self, params):
        """Closed positions. GET /account/positions-history"""
        return self.sign_request('GET', self._path('/account/positions-history'), params)

    # ------------------------------------------------------------------
    # Orders (private)
    # ------------------------------------------------------------------

    def place_order(self, params):
        """Place order. POST /trade/order (instId, side, orderType, size, marginMode, ...)"""
        return self.sign_request('POST', self._path('/trade/order'), params)

    def batch_orders(self, params):
        """Place up to 20 orders. POST /trade/batch-orders"""
        return self.sign_request('POST', self._path('/trade/batch-orders'), params)

    def cancel_order(self, params):
        """Cancel one order. POST /trade/cancel-order (instId, orderId|clientOrderId)"""
        return self.sign_request('POST', self._path('/trade/cancel-order'), params)

    def cancel_batch_orders(self, params):
        """Cancel by id list. POST /trade/cancel-batch-orders (instId, orderIds[]|clientOrderIds[])"""
        return self.sign_request('POST', self._path('/trade/cancel-batch-orders'), params)

    def get_order_detail(self, params):
        """Single order. GET /trade/order-detail (instId, orderId|clientOrderId)"""
        return self.sign_request('GET', self._path('/trade/order-detail'), params)

    def get_pending_orders(self, params):
        """Open orders. GET /trade/orders-pending ([instId, limit])"""
        return self.sign_request('GET', self._path('/trade/orders-pending'), params)

    def get_history_orders(self, params):
        """Closed orders. GET /trade/orders-history"""
        return self.sign_request('GET', self._path('/trade/orders-history'), params)

    def get_fills(self, params):
        """Own fills. GET /trade/fills-history ([instId, limit, end])"""
        return self.sign_request('GET', self._path('/trade/fills-history'), params)