"""WEEX Futures (USDT-margined perpetual swap) REST client.

Auth is identical to the WEEX spot client: HMAC-SHA256 over
``timestamp + METHOD + / + path + body`` (or ``+ ? + query_string`` for
GET/DELETE) — body is appended only when non-empty. Signature is
base64-encoded into the ``ACCESS-SIGN`` header. We carry the secret as
``latin-1`` to match the docs example exactly.

The base URL is ``https://api-contract.weex.com`` (different from the spot
host) and the symbol format on the *v2* endpoints is lowercase with a
``cmt_`` prefix (``cmt_btcusdt``). The v3 endpoints we touch use
uppercase ``BTCUSDT`` (no prefix) — symbol format depends on the
endpoint family. ``reformat_symbol`` in the SDK normalises both.

WEEX spot (``nexrade/api/weex/v3/spot.py``) lives at
``api-spot.weex.com`` and reuses the same auth shape; this file is
separate to keep the public/endpoints separate.

Every endpoint method takes ``(self, params)`` only — see the
nexrade ``/create-future-sdk`` skill for the rationale.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import time

import pyureq
import requests
from urllib.parse import urlencode

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(current_file)))
)
if project_root not in sys.path:
    sys.path.insert(0, project_root)


class WeexFutureApi:
    MAINNET_URL = "https://api-contract.weex.com"
    TESTNET_URL = "https://api-contract.weex.com"  # WEEX has no public testnet

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

        # pyureq.Session for authenticated reads — see nexrade/api/gate/v4/future.py
        # for why a dedicated session for auth matters.
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────

    def _sign(self, timestamp: str, method: str, path: str, body: str = "") -> str:
        """Return the ``ACCESS-SIGN`` value (HMAC-SHA256 + base64)."""
        # Note the leading slash in the docs example: ``method + / + path``.
        payload = f"{timestamp}{method.upper()}/{path}{body}"
        return base64.b64encode(
            hmac.new(self.secret.encode("utf-8"),
                    payload.encode("utf-8"),
                    hashlib.sha256).digest()
        ).decode()

    def _timestamp(self) -> str:
        return str(int(time.time() * 1000))

    def _signed_headers(self, method: str, path: str, body: str = "") -> dict:
        ts = self._timestamp()
        return {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": self._sign(ts, method, path, body),
            "ACCESS-TIMESTAMP": ts,
            "ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
        }

    def public_request(self, method: str, path: str, params=None):
        """Public read — uses self.scraping so callers can swap the lib."""
        url = self.MAINNET_URL + path
        try:
            if method.upper() == "GET":
                resp = self.scraping.get(
                    url, params=params or {},
                    timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.scraping.post(
                    url, json=params or {},
                    timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params=None):
        """Authenticated read — uses self.session (pyureq).

        Auth header: ACCESS-KEY / ACCESS-SIGN / ACCESS-PASSPHRASE /
        ACCESS-TIMESTAMP. v2 paths include ``/capi/v2/...``; v3 paths use
        ``/capi/v3/...`` and the symbol format is uppercase without a ``cmt_``
        prefix. v2 endpoints return a custom error envelope with a numeric
        ``code`` (e.g. ``-1044``) inside ``data``; v3 returns ``{code, msg}``
        at the top level. Both are accepted by the SDK's ``is_success``.
        """
        params = params or {}
        body = json.dumps(params) if params else ""
        headers = self._signed_headers(method, path, body)
        url = self.MAINNET_URL + path
        try:
            if method.upper() == "GET":
                resp = self.session.get(
                    url, params=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.session.post(
                    url, data=body, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ─────────────────

    def get_ticker(self, params):
        """Single-symbol 24h ticker. params: {symbol}. v2 single-symbol."""
        return self.public_request("GET", "/capi/v2/market/ticker", params)

    def get_tickers(self, params=None):
        """All 24h tickers. params: {} (v3 all-symbol list)."""
        return self.public_request("GET", "/capi/v3/market/ticker/24hr", params)

    def get_orderbook(self, params):
        """Order book depth. params: {symbol, limit}. v2 single-symbol."""
        return self.public_request("GET", "/capi/v2/market/depth", params)

    def get_contracts(self, params):
        """Contract specs for a single symbol. params: {symbol}. v2."""
        return self.public_request("GET", "/capi/v2/market/contracts", params)

    def get_kline(self, params):
        """Klines. params: {symbol, interval, limit?, granularity?, start?, end?}.

        The *v2* path uses ``granularity`` for interval and only supports
        1h/4h/12h; the *v3* path uses ``interval`` and supports 1m/5m/15m/...
        Symbol format also differs: v2 wants ``cmt_btcusdt``; v3 wants
        ``BTCUSDT`` (no prefix). Use the matching pair; this method uses v3.
        """
        return self.public_request("GET", "/capi/v3/market/klines", params)

    def get_trades(self, params):
        """Recent public trades. params: {symbol, limit}. v2 single-symbol."""
        return self.public_request("GET", "/capi/v2/market/deals", params)

    def get_funding_rate(self, params):
        """Funding rate. v3 endpoint (uppercase symbol required).

        The v2 prefix paths for funding rate are 404 — the active endpoint
        is ``/capi/v3/market/fundingRate`` and expects the symbol without the
        ``cmt_`` prefix (e.g. ``BTCUSDT``, not ``cmt_btcusdt``).
        """
        return self.public_request("GET", "/capi/v3/market/fundingRate", params)

    # ── Trading (authenticated) — all (self, params) ─────────────────

    def place_order(self, params):
        """Place an order. params: {symbol, client_oid?, size, type, order_type,
        match_price, price, ...}. v2 endpoint.

        Order type codes: ``type``=1 (open), 2 (close); ``order_type``=0 (limit),
        1 (market). Close-position orders (``type=2``) close whatever position
        exists on the symbol; ``size`` is optional in that case (defaults to
        full position).
        """
        return self.sign_request("POST", "/capi/v2/order/placeOrder", params)

    def cancel_order(self, params):
        """Cancel by order_id. params: {orderId, symbol?}.

        WEEX expects POST for cancel.
        """
        return self.sign_request("POST", "/capi/v2/order/cancel_order", params)

    def cancel_all_orders(self, params=None):
        """Cancel all open orders on a symbol. params: {symbol}."""
        return self.sign_request("POST", "/capi/v2/order/cancel_all", params)

    def get_order(self, params):
        """Single order by order_id. params: {orderId}."""
        return self.sign_request("GET", "/capi/v2/order/order_info", params)

    def get_open_orders(self, params=None):
        """Open orders, optionally filtered by symbol. params: {symbol?}."""
        return self.sign_request("GET", "/capi/v2/order/orders_pending", params)

    def get_history_orders(self, params=None):
        """Order history. params: {symbol?, startTime?, endTime?, limit?}.

        Note: the v3 path returns both regular and algo orders.
        """
        return self.sign_request("GET", "/capi/v3/allOrders", params)

    # ── Position (authenticated) ────────────────────────────────

    def get_positions(self, params):
        """All open positions, or single symbol. params: {symbol?}."""
        return self.sign_request("GET", "/capi/v2/account/positions", params)

    def get_single_position(self, params):
        """Single-symbol position. params: {symbol}."""
        return self.sign_request(
            "GET", "/capi/v2/account/position/singlePosition", params)

    def set_leverage(self, params):
        """Set leverage. params: {symbol, marginMode, longLeverage, shortLeverage}.

        ``marginMode`` is 1=cross, 2=isolated. Both ``longLeverage`` and
        ``shortLeverage`` must be specified — WEEX always sets them as a
        pair; you cannot set one leg independently.
        """
        return self.sign_request("POST", "/capi/v2/account/leverage", params)

    def get_close_pnl(self, params):
        """Closed-position PnL. params: {symbol?, startTime?, endTime?, limit?}."""
        return self.sign_request("GET", "/capi/v2/account/close_position", params)

    def get_fills(self, params):
        """Account trade fills. params: {symbol?, startTime?, endTime?, limit?}."""
        return self.sign_request("GET", "/capi/v2/account/trade", params)

    # ── Account (authenticated) ────────────────────────────────

    def get_wallet_balance(self, params=None):
        """Per-asset wallet balance."""
        return self.sign_request("GET", "/capi/v2/account/balance", params)
