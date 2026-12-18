import time
import hashlib
import uuid
import jwt
import requests
from typing import Dict, Any
from urllib.parse import urlencode

import pyureq

class BithumbSpotApiV2:
    """Bithumb Open API v2 spot client (JWT authentication).

    The v2 surface replaces the legacy ``Api-Key``/``Api-Sign``/``Api-Nonce``
    scheme with a Bearer JWT (the same scheme Upbit uses): the token payload
    carries ``access_key``, ``nonce`` (uuid4), ``timestamp`` (ms) and, when
    the request has parameters, ``query_hash`` — the SHA-512 hex digest of
    the canonical parameter string. The canonical string uses RAW values
    (no URL encoding) exactly as the official docs build it; the same string
    is URL-encoded once for the wire.

    Endpoint base is the host root (``https://api.bithumb.com``) and paths
    carry their own ``/v1`` or ``/v2`` prefix, because Bithumb's v2 surface
    is not a strict version bump of v1: accounts stay under ``/v1/accounts``
    while the trading routes move to ``/v2/orders`` and ``/v2/order``.
    """

    MAINNET_URL = "https://api.bithumb.com"
    TESTNET_URL = "https://api.bithumb.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Public (unauthenticated) request — v2 public market data."""
        url = self.base_url + path
        headers = {'Accept': 'application/json'}
        # ``params`` may be a dict or a list of (key, value) tuples for
        # repeated keys (``markets=KRW-BTC&markets=KRW-ETH``).
        response = self.scraping.request(
            method, url, headers=headers, params=params,
            timeout=self.timeout, proxies=self.proxies,
        )
        return response.json()

    def sign_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Authenticated request with the JWT query-hash scheme.

        The docs' Python example builds the hashed string with raw
        ``f'{k}={v}'`` values joined by ``&`` (no URL encoding) and the wire
        query with ``urlencode`` — the two deliberately differ. We follow
        that exactly, matching Bithumb's verifier.
        """
        url = self.base_url + path
        params = params or {}

        # Canonical (raw) string: what the server hashes.
        raw_pairs = [f'{k}={v}' for k, v in params.items()]
        canonical_raw = '&'.join(raw_pairs)

        payload = {
            'access_key': self.api_key,
            'nonce': str(uuid.uuid4()),
            'timestamp': round(time.time() * 1000),
        }
        if canonical_raw:
            payload['query_hash'] = hashlib.sha512(canonical_raw.encode()).hexdigest()
            payload['query_hash_alg'] = 'SHA512'

        jwt_token = jwt.encode(payload, self.api_secret, algorithm='HS256')
        headers = {
            'Authorization': f'Bearer {jwt_token}',
            'Accept': 'application/json',
        }

        # Wire string: URL-encoded form of the same pairs.
        wire_query = urlencode(params) if params else ''

        if method == 'GET':
            if wire_query:
                url = f'{url}?{wire_query}'
            response = self.session.get(
                url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        elif method == 'DELETE':
            if wire_query:
                url = f'{url}?{wire_query}'
            response = self.session.delete(
                url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:  # POST — v2 trading routes take a JSON body
            headers['Content-Type'] = 'application/json'
            response = self.session.post(
                url, headers=headers, json=params,
                timeout=self.timeout, proxies=self.proxies)

        return response.json()

    # ── Public market data (v2 public API) ────────────────────────────────

    def get_markets(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/market/all — all tradable pairs (with KRW/BTC/USDT quotes)."""
        return self.public_request('GET', '/v1/market/all', params)

    def get_ticker(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/ticker — current-price info for one or more markets.

        ``markets`` is a repeated key (``markets=KRW-BTC&markets=KRW-ETH``);
        pass it as a pre-encoded list of tuples via ``params``.
        """
        return self.public_request('GET', '/v1/ticker', params)

    def get_orderbook(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/orderbook — order book for one or more markets."""
        return self.public_request('GET', '/v1/orderbook', params)

    def get_trades(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/trades/ticks — recent trades for a market."""
        return self.public_request('GET', '/v1/trades/ticks', params)

    def get_candles(self, path: str, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/candles/<path> — real candle data (minutes/hours/days...)."""
        return self.public_request('GET', f'/v1/candles/{path}', params)

    # ── Account (JWT) ─────────────────────────────────────────────────────

    def get_accounts(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/accounts — all balances (currency / balance / locked)."""
        return self.sign_request('GET', '/v1/accounts', params)

    def get_order_chance(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v1/orders/chance — per-market order limits and fees."""
        return self.sign_request('GET', '/v1/orders/chance', params)

    # ── Trading (v2, JWT) ─────────────────────────────────────────────────

    def create_order(self, params: Dict[str, Any] = None) -> Dict:
        """POST /v2/orders — place one order (JSON body)."""
        return self.sign_request('POST', '/v2/orders', params)

    def batch_orders(self, params: Dict[str, Any] = None) -> Dict:
        """POST /v2/orders/batch — place up to 30 orders in one request."""
        return self.sign_request('POST', '/v2/orders/batch', params)

    def cancel_order(self, params: Dict[str, Any] = None) -> Dict:
        """DELETE /v2/order — cancel by ``order_id`` or ``client_order_id``."""
        return self.sign_request('DELETE', '/v2/order', params)

    def get_order(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v2/order — single order by ``order_id`` or ``client_order_id``."""
        return self.sign_request('GET', '/v2/order', params)

    def get_pending_orders(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v2/orders/pending — open (wait/watch) orders, cursor-paged."""
        return self.sign_request('GET', '/v2/orders/pending', params)

    def get_history_orders(self, params: Dict[str, Any] = None) -> Dict:
        """GET /v2/orders/history — finished (done/cancel) orders."""
        return self.sign_request('GET', '/v2/orders/history', params)

    def search_orders(self, params: Dict[str, Any] = None) -> Dict:
        """POST /v2/orders/search — look up orders by ids."""
        return self.sign_request('POST', '/v2/orders/search', params)
