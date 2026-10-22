import hashlib
import json
import orjson
import random
import string
import time

import requests

import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq


class BitunixFutureApi:
    """Low-level REST client for Bitunix USDT-M perpetual futures.

    Host is ``https://fapi.bitunix.com`` — a DIFFERENT host from the spot
    client's ``https://openapi.bitunix.com``. Paths are
    ``/api/v1/futures/...`` (spot uses ``/api/spot/v1/...``), and the two
    products keep separate API key sets. Docs:
    https://www.bitunix.com/api-docs/futures/common/introduction.html

    Signing is NOT the same as this repo's Bitunix spot client. The futures
    docs (*Signature Introduction*) specify a **double, unkeyed SHA-256**, not
    HMAC::

        digest = SHA256(nonce + timestamp + api-key + queryParams + body)
        sign   = SHA256(digest + secretKey)

    with ``queryParams`` the ASCII-sorted keys concatenated to their values
    with NO separators or ``=``/``&`` (``{id:1, uid:200}`` -> ``"id1uid200"``)
    and ``body`` the compact JSON with every space stripped. The docs warn the
    serialized body must be byte-identical to what is sent, so callers send
    ``data=payload`` rather than ``json=params``.

    Response envelope is ``{"code": 0, "data": ..., "msg": "Success"}`` and
    ``httpStatusCode`` is **always 200** — even for errors. Unknown routes do
    not return HTTP 404 either: they answer 200 with
    ``{"code":404,"data":null,"msg":"Not Found"}`` (live-verified). Every
    caller must therefore branch on ``code``, never on the status line.
    """

    MAINNET_URL = "https://fapi.bitunix.com"
    TESTNET_URL = "https://fapi.bitunix.com"  # no separate futures testnet
    PREFIX = "/api/v1/futures"

    def __init__(self, api_key=None, api_secret=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        """
        Args:
            api_key (str): Bitunix futures API key -> ``api-key`` header.
            api_secret (str): Secret folded into the second SHA-256 pass.
            timeout (int): Request timeout in seconds.
            scraping: Session/library used for PUBLIC endpoints.
            proxies (dict): Proxy settings.
            save_header (bool): Keep the last response headers on ``self.header``.
            testnet (bool): No-op — Bitunix publishes no futures testnet.
        """
        self.api_key = api_key or ""
        self.api_secret = api_secret or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session for authenticated calls — matches the repo-wide
        # convention so public reads stay swappable without touching auth.
        self.session = pyureq.Session()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sha256_hex(text):
        return hashlib.sha256(text.encode('utf-8')).hexdigest()

    @staticmethod
    def _generate_nonce(length=32):
        return ''.join(random.choices(string.ascii_letters + string.digits, k=length))

    @staticmethod
    def _query_to_sign(params):
        """ASCII-sort params and concatenate key+value with no separators.

        ``{'marginCoin': 'USDT', 'symbol': 'BTCUSDT'}`` ->
        ``'marginCoinUSDTsymbolBTCUSDT'``. Order matters to the server's own
        recomputation, so sorting is done on the raw key strings. ``None``
        values are dropped, booleans lowercased, numbers stringified.
        """
        if not params:
            return ''
        out = []
        for key in sorted(params.keys()):
            value = params[key]
            if value is None:
                continue
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            elif isinstance(value, float) and value.is_integer():
                value = str(int(value))
            else:
                value = str(value)
            out.append(f"{key}{value}")
        return ''.join(out)

    @staticmethod
    def _body_to_sign(params):
        """Compact JSON body with all spaces removed ('' when there is none)."""
        if params is None or params == {} or params == []:
            return ''
        return orjson.dumps(params).decode('utf-8')

    def _sign(self, nonce, timestamp, query_string, body_string):
        """Two-pass SHA-256: SHA256(SHA256(nonce+ts+key+query+body) + secret)."""
        digest = self._sha256_hex(nonce + timestamp + self.api_key
                                  + query_string + body_string)
        return self._sha256_hex(digest + self.api_secret)

    def _headers(self, method, path, params):
        """Build the signed header set plus the exact query/body strings to send.

        Returns ``(headers, query_string, body_string)``. The query string is
        built once and reused verbatim on the wire so the bytes the server
        re-hashes match the bytes that were hashed.
        """
        timestamp = str(int(time.time() * 1000))
        nonce = self._generate_nonce(32)
        params = params or {}

        if method in ('GET', 'DELETE'):
            query_string = self._query_to_sign(params)
            body_string = ''
        else:
            # Signed query for a POST/PUT is empty even when the transport
            # would carry one; keep params in the body only.
            query_string = ''
            body_string = self._body_to_sign(params)

        headers = {
            'api-key': self.api_key,
            'nonce': nonce,
            'timestamp': timestamp,
            'sign': self._sign(nonce, timestamp, query_string, body_string),
            'language': 'en-US',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        return headers, query_string, body_string

    @staticmethod
    def _encoded_query(params):
        """URL query built from the same sorted order used for the signature."""
        if not params:
            return ''
        pairs = []
        for key in sorted(params.keys()):
            value = params[key]
            if value is None:
                continue
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            elif isinstance(value, float) and value.is_integer():
                value = int(value)
            pairs.append(f"{key}={value}")
        return '&'.join(pairs)

    def public_request(self, method, path, params=None):
        """Public request — uses ``self.scraping`` (caller-configurable)."""
        url = self.base_url + path
        query = self._encoded_query(params)
        if query:
            url = f"{url}?{query}"
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        try:
            if method == 'GET':
                resp = self.scraping.get(url, headers=headers, timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.request(method, url, headers=headers,
                                             json=params or {}, timeout=self.timeout,
                                             proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        """Authenticated request — uses ``self.session`` (pyureq.Session)."""
        headers, _query_string, body_string = self._headers(method, path, params)
        url = self.base_url + path
        try:
            if method in ('GET', 'DELETE'):
                query = self._encoded_query(params)
                if query:
                    url = f"{url}?{query}"
                resp = self.session.request(method, url, headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            elif body_string:
                # Send the signed bytes verbatim — re-serializing here could
                # reorder keys or reintroduce whitespace and break the sign.
                resp = self.session.request(method, url, headers=headers,
                                            data=body_string, timeout=self.timeout,
                                            proxies=self.proxies)
            else:
                resp = self.session.request(method, url, headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_trading_pairs(self, params):
        """Contract metadata. GET /market/trading_pairs (``symbols`` CSV, optional)"""
        return self.public_request('GET', self.PREFIX + '/market/trading_pairs', params)

    def get_depth(self, params):
        """Order book. GET /market/depth — ``limit`` is an ENUM of 1/5/15/50/max."""
        return self.public_request('GET', self.PREFIX + '/market/depth', params)

    def get_kline(self, params):
        """OHLCV. GET /market/kline — returns DESCENDING, caller must sort."""
        return self.public_request('GET', self.PREFIX + '/market/kline', params)

    def get_tickers(self, params):
        """24h tickers. GET /market/tickers (``symbols`` CSV, optional)"""
        return self.public_request('GET', self.PREFIX + '/market/tickers', params)

    def get_funding_rate(self, params):
        """Current funding. GET /market/funding_rate — ``data`` is an OBJECT live."""
        return self.public_request('GET', self.PREFIX + '/market/funding_rate', params)

    def get_funding_rate_history(self, params):
        """Funding history. GET /market/get_funding_rate_history

        Note the ``get_`` in the path — every other market route omits it.
        """
        return self.public_request('GET', self.PREFIX + '/market/get_funding_rate_history',
                                   params)

    def get_funding_rate_batch(self, params):
        """Funding for many contracts. GET /market/get_funding_rate_batch"""
        return self.public_request('GET', self.PREFIX + '/market/get_funding_rate_batch',
                                   params)

    def get_position_tiers(self, params):
        """Risk limit tiers. GET /position/get_position_tiers (public, symbol required)"""
        return self.public_request('GET', self.PREFIX + '/position/get_position_tiers',
                                   params)

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_account(self, params):
        """Account balance. GET /account — ``marginCoin`` REQUIRED; data is a LIST."""
        return self.sign_request('GET', self.PREFIX + '/account', params)

    def change_leverage(self, params):
        """Set leverage. POST /account/change_leverage (marginCoin, symbol, leverage)"""
        return self.sign_request('POST', self.PREFIX + '/account/change_leverage', params)

    def change_margin_mode(self, params):
        """ISOLATION <-> CROSS. POST /account/change_margin_mode"""
        return self.sign_request('POST', self.PREFIX + '/account/change_margin_mode', params)

    def change_position_mode(self, params):
        """ONE_WAY <-> HEDGE. POST /account/change_position_mode (positionMode)"""
        return self.sign_request('POST', self.PREFIX + '/account/change_position_mode', params)

    def get_leverage_margin_mode(self, params):
        """Current leverage/margin mode. GET /account/get_leverage_margin_mode"""
        return self.sign_request('GET', self.PREFIX + '/account/get_leverage_margin_mode',
                                 params)

    def adjust_position_margin(self, params):
        """Add/remove isolated margin. POST /account/adjust_position_margin"""
        return self.sign_request('POST', self.PREFIX + '/account/adjust_position_margin',
                                  params)

    # ------------------------------------------------------------------
    # Positions (private)
    # ------------------------------------------------------------------

    def get_pending_positions(self, params):
        """Open positions. GET /position/get_pending_positions (data is a LIST)"""
        return self.sign_request('GET', self.PREFIX + '/position/get_pending_positions',
                                 params)

    def get_history_positions(self, params):
        """Closed positions. GET /position/get_history_positions (data.positionList)"""
        return self.sign_request('GET', self.PREFIX + '/position/get_history_positions',
                                 params)

    # ------------------------------------------------------------------
    # Orders (private)
    # ------------------------------------------------------------------

    def place_order(self, params):
        """Place order. POST /trade/place_order"""
        return self.sign_request('POST', self.PREFIX + '/trade/place_order', params)

    def batch_order(self, params):
        """Place up to 5 orders on one symbol. POST /trade/batch_order"""
        return self.sign_request('POST', self.PREFIX + '/trade/batch_order', params)

    def cancel_orders(self, params):
        """Cancel by list. POST /trade/cancel_orders (symbol + orderList[{orderId}])"""
        return self.sign_request('POST', self.PREFIX + '/trade/cancel_orders', params)

    def cancel_all_orders(self, params):
        """Cancel all. POST /trade/cancel_all_orders — omit ``symbol`` for every contract."""
        return self.sign_request('POST', self.PREFIX + '/trade/cancel_all_orders', params)

    def modify_order(self, params):
        """Amend. POST /trade/modify_order — ``qty`` and ``price`` are BOTH required."""
        return self.sign_request('POST', self.PREFIX + '/trade/modify_order', params)

    def get_order_detail(self, params):
        """Single order. GET /trade/get_order_detail (orderId or clientId)"""
        return self.sign_request('GET', self.PREFIX + '/trade/get_order_detail', params)

    def get_pending_orders(self, params):
        """Open orders. GET /trade/get_pending_orders (data.orderList + total)"""
        return self.sign_request('GET', self.PREFIX + '/trade/get_pending_orders', params)

    def get_history_orders(self, params):
        """Closed orders. GET /trade/get_history_orders"""
        return self.sign_request('GET', self.PREFIX + '/trade/get_history_orders', params)

    def get_history_trades(self, params):
        """Own fills. GET /trade/get_history_trades (data.tradeList + total)"""
        return self.sign_request('GET', self.PREFIX + '/trade/get_history_trades', params)

    def flash_close_position(self, params):
        """Market-close one position by id. POST /trade/flash_close_position"""
        return self.sign_request('POST', self.PREFIX + '/trade/flash_close_position', params)

    def close_all_position(self, params):
        """Market-close every position. POST /trade/close_all_position"""
        return self.sign_request('POST', self.PREFIX + '/trade/close_all_position', params)
