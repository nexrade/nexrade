import base64
import hashlib
import hmac
import json
import os
import sys
import time
import requests


current_file = os.path.abspath(__file__)
project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(current_file)))
)
if project_root not in sys.path:
    sys.path.insert(0, project_root)


class WeexSpotApi:
    """Low-level REST client for the WEEX Spot API (v3).

    Auth: HMAC-SHA256 over ``timestamp + METHOD + path + body`` (body appended
    only when non-empty), Base64 encoded into the ``ACCESS-SIGN`` header. The
    signed path is the URL path ONLY — no leading slash in front, no host,
    no protocol — exactly the form the docs work through. The signed path
    is appended to ``method + / + path`` because the API examples write it
    with a leading slash; matching that is the difference between 200 and
    401 on every authenticated call.

    Spot base URL is ``https://api-spot.weex.com`` (different from the
    futures host ``api-contract.weex.com`` and the deprecated
    ``api.weex.com``). The spot API lives under ``/api/v3/...``; the
    futures API lives under ``/capi/v2/...``. We only target the spot
    surface here.

    Headers: ``ACCESS-KEY``, ``ACCESS-SIGN``, ``ACCESS-PASSPHRASE``,
    ``ACCESS-TIMESTAMP``, ``Content-Type: application/json`` on bodies.
    Note: the docs example also includes a ``locale`` header, but WEEX does
    not require it (a 401-vs-200 round trip with a fake key produces the
    same "Invalid ACCESS_KEY" error with or without it).

    Every endpoint method takes ``(self, params)``. GETs build the query
    from params, POSTs put the JSON in the body. No exceptions to that rule
    in the spot surface.
    """

    MAINNET_URL = "https://api-spot.weex.com"
    TESTNET_URL = "https://api-spot.weex.com"  # WEEX spot has no public testnet

    def __init__(self, api_key, secret, passphrase="", timeout=15,
                 scraping=requests, proxies=None, save_header=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

    # ── Internal helpers ──────────────────────────────────────────────

    def _sign(self, timestamp: str, method: str, path: str, body: str = "") -> str:
        """Sign ``timestamp + method + path + body`` with HMAC-SHA256, base64.

        ``path`` is the URL path with no leading slash; the leading slash is
        inserted here to match the docs example (``method + / + path``).
        """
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
        headers = {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": self._sign(ts, method, path, body),
            "ACCESS-PASSPHRASE": self.passphrase,
            "ACCESS-TIMESTAMP": ts,
        }
        if body:
            headers["Content-Type"] = "application/json"
        return headers

    def public_request(self, method: str, path: str, params=None):
        """Unauthenticated GET/POST.

        GETs serialize params as a query string; POSTs JSON-encode them into
        the body. Empty params on a GET drops the ``?`` entirely.
        """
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
        """Authenticated request.

        Body, when present, is the JSON-stringified params dict, included
        verbatim in the signature payload. ``params`` is the same dict
        passed to ``public_request`` minus any keys WEEX doesn't accept.
        """
        params = params or {}
        body = json.dumps(params) if params else ""
        headers = self._signed_headers(method, path, body)
        url = self.MAINNET_URL + path
        try:
            if method.upper() == "GET":
                resp = self.scraping.get(
                    url, params=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.scraping.post(
                    url, data=body, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) ─────────────────────────────────────────────

    def get_server_time(self, params=None):
        return self.public_request("GET", "/api/v3/time", params)

    def get_exchange_info(self, params=None):
        """All tradable symbols and their filters. params: {symbol?}."""
        return self.public_request("GET", "/api/v3/exchangeInfo", params)

    def get_symbols(self, params=None):
        """Tradable symbols with their base/quote assets."""
        return self.public_request("GET", "/api/v3/apiTradingSymbols", params)

    def get_currency_pairs(self, params=None):
        """Spot symbols available for trading."""
        return self.public_request("GET", "/api/v3/exchangeInfo", params)

    def get_orderbook(self, params):
        """Order book depth. params: {symbol, limit?}; default limit is 100."""
        return self.public_request("GET", "/api/v3/market/depth", params)

    def get_klines(self, params):
        """Klines. params: {symbol, interval, startTime?, endTime?, limit?}."""
        return self.public_request("GET", "/api/v3/market/klines", params)

    def get_trades(self, params):
        """Recent public trades. params: {symbol, limit?}."""
        return self.public_request("GET", "/api/v3/market/trades", params)

    def get_ticker(self, params=None):
        """24h ticker for one symbol (or all if no symbol given)."""
        return self.public_request("GET", "/api/v3/market/ticker/24hr", params)

    def get_book_ticker(self, params=None):
        """Best bid/ask for one symbol (or all if no symbol given)."""
        return self.public_request("GET", "/api/v3/market/ticker/bookTicker", params)

    def get_price_ticker(self, params=None):
        """Latest price for one symbol (or all if no symbol given)."""
        return self.public_request("GET", "/api/v3/market/ticker/price", params)

    def get_currencies(self, params=None):
        """All supported currencies. params: {coin?}."""
        return self.public_request("GET", "/api/v3/coins", params)

    # ── Trading (authenticated) ─────────────────────────────────────────

    def place_order(self, params):
        """Place an order. params: {symbol, side, type, size, price?, ...}.

        Spot orders use ``type`` ('buy'/'sell'). Limit orders require
        ``price``; market orders do not. ``timeInForce`` is optional
        ('GTC'/'IOC'/'FOK'). ``clientOrderId`` is recommended for tracing.
        """
        return self.sign_request("POST", "/api/v3/order", params)

    def batch_order(self, params):
        """Batch place. params: {orders: [...]}."""
        return self.sign_request("POST", "/api/v3/order/batch", params)

    def cancel_order(self, params):
        """Cancel one. params: {symbol, orderId?} or {symbol, clientOrderId?}."""
        return self.sign_request("DELETE", "/api/v3/order", params)

    def cancel_orders(self, params):
        """Batch cancel. params: {symbol, orderIds?: [...], clientOrderIds?: [...]}."""
        return self.sign_request("DELETE", "/api/v3/openOrders", params)

    def cancel_all_orders(self, params=None):
        """Cancel every open order (account-wide)."""
        return self.sign_request("DELETE", "/api/v3/openOrders", params or {})

    def get_order(self, params):
        """One order. params: {symbol, orderId?} or {symbol, clientOrderId?}."""
        return self.sign_request("GET", "/api/v3/order", params)

    def get_open_orders(self, params=None):
        """Open orders; param ``symbol`` (optional) filters by pair."""
        return self.sign_request("GET", "/api/v3/openOrders", params)

    def get_all_orders(self, params=None):
        """Order history. params: {symbol, startTime?, endTime?, limit?}.

        Heavy endpoint — paginate via startTime.
        """
        return self.sign_request("GET", "/api/v3/allOrders", params)

    def get_my_trades(self, params=None):
        """My trade history. params: {symbol, startTime?, endTime?, limit?, fromId?}."""
        return self.sign_request("GET", "/api/v3/myTrades", params)

    # ── Account (authenticated) ───────────────────────────────────────

    def get_account(self, params=None):
        """Account info, balances, permissions. params: {accountType?: 'SPOT'}."""
        return self.sign_request("GET", "/api/v3/account", params)
