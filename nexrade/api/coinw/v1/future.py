import base64
import hashlib
import hmac
import json
import time

import requests
import pyureq


class CoinWFutureApi:
    """CoinW USDT/USDC perpetual futures REST client.

    The futures API shares the spot host — ``https://api.coinw.com`` — and
    lives under ``/v1/perpum...`` paths (``perpumPublic`` for public reads).
    There is no separate futures testnet, so ``testnet=True`` keeps the same
    host (the flag is forwarded only to honour the repo-wide contract).

    Signing follows the official docs *Authentication & Code Snippet* section
    exactly: three headers — ``sign``/``api_key``/``timestamp`` — where

        sign = base64( HMAC-SHA256( secret, signText ) )

    and ``signText`` is

        GET:    timestamp + "GET" + path + "?" + "k=v&k2=v2"   (raw, unencoded)
        others: timestamp + method + path + json.dumps(params)  (default separators)

    Body params for POST/PUT/DELETE are serialized with ``json.dumps`` verbatim
    and sent as ``data=`` — the server signs the byte-identical body. DELETE
    endpoints MUST take their params in the body: a query-string DELETE falls
    through to an unauthenticated empty-200 handler (live-verified).

    Response envelope is ``{"code":0,"data":...,"msg":""}``; the HTTP status
    line is always 200, so callers branch on ``code`` (errors like
    ``{"code":6000,"message":"api error",...}`` and
    ``{"code":9012,"msg":"Position not found."}`` arrive in different shapes).
    """

    MAINNET_URL = "https://api.coinw.com"
    TESTNET_URL = "https://api.coinw.com"  # no separate futures testnet

    def __init__(self, api_key="", secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase  # unused by CoinW; kept for signature parity
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # pyureq.Session is the dedicated session for authenticated requests.
        # ``self.scraping`` stays as the public-request session so callers can
        # swap in a different library for public reads (proxies/retries/TLS).
        self.session = pyureq.Session()

    # ── Internal helpers ────────────────────────────────────────────────────

    def _sign(self, method: str, path: str, params: dict) -> dict:
        """Compute the three auth headers exactly as the docs' snippet does.

        GET signs the RAW ``k=v&...`` query (no URL-encoding); every other
        method signs ``json.dumps(params)`` with Python's default separators
        (spaces after ``:`` and ``,``) — the same bytes sent as ``data=``.
        """
        timestamp = str(int(time.time() * 1000))
        if method.upper() == "GET":
            query = "&".join(
                f"{k}={v}" for k, v in params.items() if v is not None)
            sign_text = (f"{timestamp}{method}{path}?{query}"
                         if query else f"{timestamp}{method}{path}")
        else:
            sign_text = f"{timestamp}{method}{path}{json.dumps(params)}"
        signature = base64.b64encode(
            hmac.new(self.secret.encode("utf-8"),
                     sign_text.encode("utf-8"), hashlib.sha256).digest()
        ).decode("US-ASCII")
        return {
            "sign": signature,
            "api_key": self.api_key,
            "timestamp": timestamp,
        }

    def public_request(self, method: str, path: str, params=None):
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params,
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.post(url, json=params or {},
                                          timeout=self.timeout,
                                          proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params=None):
        params = dict(params or {})
        headers = self._sign(method, path, params)
        url = self.base_url + path
        try:
            if method.upper() == "GET":
                resp = self.session.get(url, params=params, headers=headers,
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            else:
                # data=json.dumps(params) — the exact bytes that were signed.
                headers = dict(headers)
                headers["Content-type"] = "application/json"
                body = json.dumps(params)
                resp = self.session.request(
                    method.upper(), url, data=body, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ──────────────────────────

    def get_symbols(self, params):
        """Full contract list. Optional ``name`` (base coin) narrows to one."""
        return self.public_request("GET", "/v1/perpum/instruments", params)

    def get_ticker(self, params):
        """Single 24h ticker summary. ``instrument`` = base coin (BTC)."""
        return self.public_request("GET", "/v1/perpumPublic/ticker", params)

    def get_tickers(self, params):
        return self.public_request("GET", "/v1/perpumPublic/tickers", params)

    def get_klines(self, params):
        return self.public_request("GET", "/v1/perpumPublic/klines", params)

    def get_depth(self, params):
        return self.public_request("GET", "/v1/perpumPublic/depth", params)

    def get_trades(self, params):
        return self.public_request("GET", "/v1/perpumPublic/trades", params)

    def get_funding_rate(self, params):
        """Current funding rate. ``instrument`` = base coin (BTC)."""
        return self.public_request("GET", "/v1/perpum/fundingRate", params)

    # ── Trading (authenticated) — all (self, params) ────────────────────────

    def place_order(self, params):
        return self.sign_request("POST", "/v1/perpum/order", params)

    def amend_order(self, params):
        return self.sign_request("PUT", "/v1/perpum/order", params)

    def cancel_order(self, params):
        """Cancel one order: body ``{"id": <orderId>}``."""
        return self.sign_request("DELETE", "/v1/perpum/order", params)

    def cancel_orders(self, params):
        """Batch cancel: body ``{"sourceIds": [<orderId>, ...]}``."""
        return self.sign_request("DELETE", "/v1/perpum/batchOrders", params)

    def close_position(self, params):
        """Close a filled position: body ``{"id", "positionType",
        "closeNum"|"closeRate", "orderPrice"?}``. Returns an order id."""
        return self.sign_request("DELETE", "/v1/perpum/positions", params)

    def close_all_positions(self, params):
        """Close all positions for one instrument: body ``{"instrument"}``."""
        return self.sign_request("DELETE", "/v1/perpum/allpositions", params)

    def reverse_position(self, params):
        return self.sign_request("POST", "/v1/perpum/positions/reverse", params)

    def get_open_orders(self, params):
        """Paged open orders: ``{instrument, positionType, page, pageSize}``.
        ``data.rows`` is the order list."""
        return self.sign_request("GET", "/v1/perpum/orders/open", params)

    def get_order(self, params):
        """Orders by id: ``{instrument?, positionType, sourceIds}``.
        ``data`` is a bare array."""
        return self.sign_request("GET", "/v1/perpum/order", params)

    def get_order_history(self, params):
        """7-day order history: ``{instrument?, originType?, page, pageSize}``."""
        return self.sign_request("GET", "/v1/perpum/orders/history", params)

    def get_transactions(self, params):
        """3-day user trades: ``{instrument?, originType?, page, pageSize}``."""
        return self.sign_request("GET", "/v1/perpum/orders/deals", params)

    # ── Positions (authenticated) ───────────────────────────────────────────

    def get_positions(self, params):
        """Open positions; ``instrument`` optional (omitted = all)."""
        return self.sign_request("GET", "/v1/perpum/positions", params)

    def get_positions_all(self, params):
        return self.sign_request("GET", "/v1/perpum/positions/all", params)

    def get_position_history(self, params):
        return self.sign_request("GET", "/v1/perpum/positions/history", params)

    def get_position_leverage(self, params):
        return self.sign_request("GET", "/v1/perpum/positions/leverage", params)

    def get_margin_mode(self, params):
        return self.sign_request("GET", "/v1/perpum/positions/type", params)

    def set_margin_mode(self, params):
        return self.sign_request("POST", "/v1/perpum/positions/type", params)

    # ── Account (authenticated) ─────────────────────────────────────────────

    def get_balances(self, params):
        return self.sign_request("GET", "/v1/perpum/account/getUserAssets",
                                 params)

    def get_available(self, params):
        return self.sign_request("GET", "/v1/perpum/account/available", params)

    def get_fees(self, params):
        return self.sign_request("GET", "/v1/perpum/account/fees", params)