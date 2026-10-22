"""Blofin SPOT REST client (``https://openapi.blofin.com``, docs.blofin.com/spot.html).

Blofin exposes futures AND spot REST on the same host, but under separate
namespaces and with subtly different auth:

* Futures live at ``/api/v1/dex-futures``-style paths and sign with
  ``requestPath + method + timestamp + timestamp + body`` (ACCESS-NONCE ==
  ACCESS-TIMESTAMP).
* **Spot** lives at ``/api/v1/spot/...`` (``/api/v1/spot/market/...``,
  ``/api/v1/spot/trade/...``) and signs with
  ``requestPath(+?query) + method + timestamp + NONCE + body`` where
  ``NONCE`` is a **distinct** value (the docs use a UUID), not the timestamp.
  See the spot docs' *Signature* section.

Everything else matches the futures product: ACCESS-* headers
(``ACCESS-KEY``, ``ACCESS-PASSPHRASE``, ``ACCESS-TIMESTAMP``,
``ACCESS-NONCE``, ``ACCESS-SIGN``), the ``{"code": "0", "msg": "success",
"data": [...]}`` envelope (code is a STRING), and the 88-char
``BASE64(hex(HMAC-SHA256(...)))`` signature convention. ``instType=SPOT`` is
a REQUIRED query/body parameter on every endpoint.

There is no spot section in  ``blofin`` exchange (has.spot == False),
so this client follows the official docs page directly.
"""

import base64
import hashlib
import hmac
import json
import orjson
import time
import uuid

import requests

import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq  # noqa: E402


class BlofinSpotApi:
    MAINNET_URL = "https://openapi.blofin.com"
    TESTNET_URL = "https://demo-trading-openapi.blofin.com"

    PREFIX = "/api/v1"
    INST_TYPE = "SPOT"

    def __init__(self, api_key="", api_secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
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
        """``k=v&k2=v2`` query string in insertion order (None dropped)."""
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
              timestamp=None, nonce=None):
        """Return the ACCESS-* headers per the SPOT docs' Signature section.

        prehash = requestPath(+?query) + METHOD + timestamp + nonce + body
        ACCESS-SIGN = Base64( hex( HMAC-SHA256(secret, prehash) ) )
        ``nonce`` is a DISTINCT random value (UUID), NOT the timestamp — this
        is what separates the spot signer from the futures product.
        """
        ts = timestamp if timestamp is not None else str(int(time.time() * 1000))
        n = nonce if nonce is not None else str(uuid.uuid4())
        sign_path = path + (f"?{query_string}" if query_string else '')
        prehash = sign_path + method.upper() + ts + n + payload_string
        digest = hmac.new(self.api_secret.encode('utf-8'),
                          prehash.encode('utf-8'), hashlib.sha256).hexdigest()
        signature = base64.b64encode(digest.encode('utf-8')).decode('utf-8')
        return {
            'ACCESS-KEY': self.api_key,
            'ACCESS-PASSPHRASE': self.passphrase,
            'ACCESS-TIMESTAMP': ts,
            'ACCESS-NONCE': n,
            'ACCESS-SIGN': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        query_string = self._query_string(params)
        if query_string:
            url = f"{url}?{query_string}"
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        response = self.scraping.request(method, url, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
        return self._finish(response)

    def sign_request(self, method, path, params=None):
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
    # Market data (public) — instType=SPOT required
    # ------------------------------------------------------------------

    def get_instruments(self, params):
        """GET /api/v1/spot/market/instruments"""
        return self.public_request('GET', self._path('/spot/market/instruments'), params)

    def get_tickers(self, params):
        """GET /api/v1/spot/market/tickers"""
        return self.public_request('GET', self._path('/spot/market/tickers'), params)

    def get_books(self, params):
        """GET /api/v1/spot/market/books"""
        return self.public_request('GET', self._path('/spot/market/books'), params)

    def get_trades(self, params):
        """GET /api/v1/spot/market/trades"""
        return self.public_request('GET', self._path('/spot/market/trades'), params)

    def get_candles(self, params):
        """GET /api/v1/spot/market/candles"""
        return self.public_request('GET', self._path('/spot/market/candles'), params)

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_asset_balances(self, params):
        """GET /api/v1/asset/balances?accountType=spot"""
        return self.sign_request('GET', self._path('/asset/balances'), params)

    # ------------------------------------------------------------------
    # Orders (private) — /api/v1/spot/trade/...
    # ------------------------------------------------------------------

    def place_order(self, params):
        """POST /api/v1/spot/trade/order"""
        return self.sign_request('POST', self._path('/spot/trade/order'), params)

    def batch_orders(self, params):
        """POST /api/v1/spot/trade/batch-orders"""
        return self.sign_request('POST', self._path('/spot/trade/batch-orders'), params)

    def cancel_order(self, params):
        """POST /api/v1/spot/trade/cancel-order"""
        return self.sign_request('POST', self._path('/spot/trade/cancel-order'), params)

    def cancel_batch_orders(self, params):
        """POST /api/v1/spot/trade/cancel-batch-orders"""
        return self.sign_request('POST', self._path('/spot/trade/cancel-batch-orders'), params)

    def get_order_detail(self, params):
        """GET /api/v1/spot/trade/order-detail"""
        return self.sign_request('GET', self._path('/spot/trade/order-detail'), params)

    def get_open_orders(self, params):
        """GET /api/v1/spot/trade/orders-pending"""
        return self.sign_request('GET', self._path('/spot/trade/orders-pending'), params)

    def get_history_orders(self, params):
        """GET /api/v1/spot/trade/orders-history"""
        return self.sign_request('GET', self._path('/spot/trade/orders-history'), params)

    def get_fills(self, params):
        """GET /api/v1/spot/trade/fills-history"""
        return self.sign_request('GET', self._path('/spot/trade/fills-history'), params)