"""WEEX Futures (USDT-margined perpetual swap) REST client — **v3**.

The v2 surface (``/capi/v2/...``) was withdrawn by the venue: every route now
answers ``{"code": "40018", "msg": "The v2 service has been discontinued..."}``.
v3 (``/capi/v3/...``) is the only live contract API and is what this client
targets.

**Signing.** ``ACCESS-SIGN`` is ``BASE64(HMAC_SHA256(secret,
    timestamp + METHOD + requestPath + "?" + queryString + body))`` — the
``"?"`` is present only when there is a query string. ``requestPath`` already
carries its leading slash, so the pre-image is built by plain concatenation;
inserting another slash (as the old client did) produces a signature the
server never computes.

The query string is serialised *once* here and appended to the URL, so the
bytes we sign are byte-for-byte the bytes we send. Handing ``params`` to the
HTTP client and signing a separately-encoded copy risks a mismatch whenever
the two encoders disagree on ordering or escaping.

``timestamp`` is milliseconds (not seconds) and the server rejects anything
more than 30s away from its own clock.

Base URL is ``https://api-contract.weex.com`` (the spot host is a different
box entirely — see ``api/weex/v3/spot.py``). Symbols are plain uppercase
``BTCUSDT``: the ``cmt_``-prefixed lowercase form was a v2-only convention and
is rejected by every v3 route.

Every endpoint method takes ``(self, params)`` only — see the nexrade
``/create-future-sdk`` skill for the rationale.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import time
from urllib.parse import urlencode

import pyureq
import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(current_file)))
)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# WEEX rejects any ``limit`` outside these two on /market/depth with -1142.
# There is no in-between: 20, 50 and 100 are all invalid, not rounded.
DEPTH_LIMITS = (15, 200)

# The only kline intervals v3 accepts. Anything else is -1142.
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "1w")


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

        # pyureq.Session for authenticated calls — see nexrade/api/gate/v4/future.py
        # for why a dedicated session for auth matters.
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────────

    def _sign(self, timestamp: str, method: str, path: str,
              query: str = "", body: str = "") -> str:
        """Return the ``ACCESS-SIGN`` value (HMAC-SHA256 + base64).

        ``path`` is the endpoint path *including* its leading slash — the
        docs pre-image is ``...GET/api/v3/market/depth?symbol=BTCUSDT``,
        i.e. the path and the method are simply concatenated.
        """
        payload = f"{timestamp}{method.upper()}{path}"
        if query:
            payload += f"?{query}"
        payload += body
        return base64.b64encode(
            hmac.new(self.secret.encode("utf-8"),
                    payload.encode("utf-8"),
                    hashlib.sha256).digest()
        ).decode()

    def _timestamp(self) -> str:
        return str(int(time.time() * 1000))

    def _signed_headers(self, method: str, path: str,
                        query: str = "", body: str = "") -> dict:
        ts = self._timestamp()
        headers = {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": self._sign(ts, method, path, query, body),
            "ACCESS-PASSPHRASE": self.passphrase,
            "ACCESS-TIMESTAMP": ts,
        }
        if body:
            headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def _clean(params):
        """Drop ``None`` values so they never reach the query string.

        ``?symbol=None`` is a hard error on WEEX (-1142), and a caller
        passing ``symbol=None`` to mean "all symbols" must get the bare path.
        """
        return {k: v for k, v in (params or {}).items() if v is not None}

    def public_request(self, method: str, path: str, params=None):
        """Public read — uses ``self.scraping`` so callers can swap the lib."""
        params = self._clean(params)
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

    def sign_request(self, method: str, path: str, params=None,
                     as_body: bool = None):
        """Authenticated call — uses ``self.session`` (pyureq).

        ``as_body`` picks the wire format and defaults to what the HTTP verb
        implies: GET always uses a query string, POST always uses a JSON
        body. DELETE is ambiguous — the docs say "queryString or a JSON body,
        according to the endpoint documentation" — so a handful of routes
        (batch cancel) pass ``as_body=True`` to send a JSON body instead.

        The signed ``query`` and the transmitted query are the same string,
        never two separately-encoded copies of the same dict.
        """
        method = method.upper()
        params = self._clean(params)
        if as_body is None:
            as_body = method == "POST"

        query, body = "", ""
        if params:
            if as_body:
                body = json.dumps(params)
            else:
                query = urlencode(params)

        url = self.MAINNET_URL + path
        if query:
            url += "?" + query
        headers = self._signed_headers(method, path, query, body)
        try:
            if method == "GET":
                resp = self.session.get(
                    url, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            elif method == "POST":
                resp = self.session.post(
                    url, data=body, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            elif method == "DELETE":
                resp = self.session.delete(
                    url, headers=headers,
                    timeout=self.timeout, proxies=self.proxies)
            else:
                return {"code": -1150,
                        "msg": f"Request method {method} not supported."}
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ─────────────────────────

    def get_server_time(self, params=None):
        """Server clock. params: {}. Used to correct signing skew."""
        return self.public_request("GET", "/capi/v3/market/time", params)

    def get_exchange_info(self, params=None):
        """Contract specs. params: {symbol?, contractType?, underlyingType?,
        underlyingSubType?}. Omitting ``symbol`` returns every contract —
        this is the only route that exposes price/quantity precision,
        min/max order size and leverage bounds, so it backs
        ``get_symbol_details`` and ``get_precision``."""
        return self.public_request("GET", "/capi/v3/market/exchangeInfo", params)

    def get_ticker(self, params=None):
        """24h ticker. params: {symbol?}; omit ``symbol`` for all pairs."""
        return self.public_request("GET", "/capi/v3/market/ticker/24hr", params)

    def get_book_ticker(self, params=None):
        """Best bid/ask. params: {symbol?}. Weight 1 — far cheaper than
        pulling a depth snapshot just to read the top of book."""
        return self.public_request("GET", "/capi/v3/market/ticker/bookTicker", params)

    def get_orderbook(self, params):
        """Depth. params: {symbol, limit?}. ``limit`` is an ENUM — only
        15 or 200 are accepted; anything else is -1142."""
        return self.public_request("GET", "/capi/v3/market/depth", params)

    def get_trades(self, params):
        """Recent public taker trades. params: {symbol, limit?} (1-1000)."""
        return self.public_request("GET", "/capi/v3/market/trades", params)

    def get_kline(self, params):
        """Recent klines. params: {symbol, interval, limit?} (1-1000).

        NOTE: this route takes **no time window at all** — no startTime, no
        endTime, no cursor. You get the most recent ``limit`` bars and
        nothing else, so a historical backfill has to page through
        ``historyKlines`` instead. ``interval`` is an enum limited to
        INTERVALS; anything else is -1142."""
        return self.public_request("GET", "/capi/v3/market/klines", params)

    def get_history_klines(self, params):
        """Historical klines. params: {symbol, interval, startTime?, endTime?,
        limit? (1-100), priceType?}. This is the only kline route with a
        time window — use it when start/end actually matter."""
        return self.public_request("GET", "/capi/v3/market/historyKlines", params)

    def get_mark_price_klines(self, params):
        """Mark-price klines. params: {symbol, interval, limit?}."""
        return self.public_request("GET", "/capi/v3/market/markPriceKlines", params)

    def get_index_price_klines(self, params):
        """Index-price klines. params: {symbol, interval, limit?}."""
        return self.public_request("GET", "/capi/v3/market/indexPriceKlines", params)

    def get_premium_index(self, params=None):
        """Mark/index price + next funding time. params: {symbol?}."""
        return self.public_request("GET", "/capi/v3/market/premiumIndex", params)

    def get_funding_rate(self, params):
        """Funding-rate history. params: {symbol, startTime?, endTime?, limit?}.
        The start/end span must not exceed 7 days; omitting both returns
        the most recent records."""
        return self.public_request("GET", "/capi/v3/market/fundingRate", params)

    def get_open_interest(self, params):
        """Open interest. params: {symbol}."""
        return self.public_request("GET", "/capi/v3/market/openInterest", params)

    def get_symbol_price(self, params=None):
        """Index price per symbol. params: {symbol?}."""
        return self.public_request("GET", "/capi/v3/market/symbolPrice", params)

    def get_api_trading_symbols(self, params=None):
        """Contracts the API may trade (weaker than a tradability filter —
        members here still fail to return klines). params: {}."""
        return self.public_request("GET", "/capi/v3/market/apiTradingSymbols", params)

    def get_risk_limits(self, params=None):
        """Notional/leverage brackets. params: {symbol?}."""
        return self.public_request("GET", "/capi/v3/market/riskLimits", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────────

    def place_order(self, params):
        """Place an order. params: {symbol, side, positionSide, type, quantity,
        newClientOrderId, timeInForce?, price?, reduceOnly?}.

        ``side`` and ``positionSide`` are independent and BOTH required:
        closing a long is ``side=SELL, positionSide=LONG``. ``type`` is
        LIMIT/MARKET; ``timeInForce`` is required for LIMIT and takes
        GTC/IOC/FOK/POST_ONLY. ``newClientOrderId`` is mandatory and must
        match ``[.A-Z:/a-z0-9_-]{1,36}``.

        Answers ``{orderId, clientOrderId, success, errorCode, errorMessage}``
        — note there is no ``code``/``msg`` envelope here, and ``success``
        is the flag to read."""
        return self.sign_request("POST", "/capi/v3/order", params)

    def place_batch_orders(self, params):
        """Place up to 5 orders. params: {batchOrders: [...]}. Answers a
        JSON array of per-order place-order responses."""
        return self.sign_request("POST", "/capi/v3/batchOrders", params)

    def cancel_order(self, params):
        """Cancel one order. params: {orderId} or {origClientOrderId}."""
        return self.sign_request("DELETE", "/capi/v3/order", params)

    def cancel_batch_orders(self, params):
        """Cancel up to 10 orders. params: {orderIdList: [...]} or
        {origClientOrderIdList: [...]}. This one takes a **JSON body on a
        DELETE** (arrays don't survive the query-string form cleanly), so
        ``as_body=True``."""
        return self.sign_request("DELETE", "/capi/v3/batchOrders", params,
                                 as_body=True)

    def cancel_all_open_orders(self, params=None):
        """Cancel every open order. params: {symbol?} — omitting ``symbol``
        cancels across all symbols in one call (the v2 client had to loop
        over the open-orders list to achieve this)."""
        return self.sign_request("DELETE", "/capi/v3/allOpenOrders", params)

    def close_positions(self, params=None):
        """Market-close positions. params: {symbol?, positionId?}.

        Neither key set closes the whole account; ``symbol`` alone closes
        both legs on that pair; both together close exactly one position
        and verify it belongs to ``symbol``. Answers an array of
        ``{positionId, success, successOrderId, errorMessage}``."""
        return self.sign_request("POST", "/capi/v3/closePositions", params)

    def get_order(self, params):
        """One order by id. params: {orderId}. Answers a bare order object
        (no envelope) — see ``SDK.order_normalize``."""
        return self.sign_request("GET", "/capi/v3/order", params)

    def get_open_orders(self, params=None):
        """Open orders. params: {symbol?, orderId?, startTime?, endTime?,
        limit? (1-100), page?}. Answers an array of order objects."""
        return self.sign_request("GET", "/capi/v3/openOrders", params)

    def get_order_history(self, params=None):
        """Order history. params: {symbol?, limit? (1-100), startTime?,
        endTime?, page?}. ``endTime`` must be within 90 days of
        ``startTime``."""
        return self.sign_request("GET", "/capi/v3/order/history", params)

    def get_user_trades(self, params=None):
        """Account fills. params: {symbol?, orderId?, startTime?, endTime?,
        limit? (1-100)}. Defaults to the last 7 days; the start/end span
        may not exceed 7 days; queryable up to 365 days back."""
        return self.sign_request("GET", "/capi/v3/userTrades", params)

    # ── Account (authenticated) — all (self, params) ──────────────────────

    def get_balance(self, params=None):
        """Collateral balances. params: {}. Answers an array of
        {asset, balance, availableBalance, frozen, unrealizePnl}."""
        return self.sign_request("GET", "/capi/v3/account/balance", params)

    def get_all_positions(self, params=None):
        """Every open position. params: {}. Answers an array — see
        ``SDK.my_position_normalize`` for the field mapping."""
        return self.sign_request("GET", "/capi/v3/account/position/allPosition",
                                 params)

    def get_single_position(self, params):
        """Positions on one pair. params: {symbol}. Answers an array (both
        legs may be open in SEPARATED mode), same shape as
        ``get_all_positions``."""
        return self.sign_request(
            "GET", "/capi/v3/account/position/singlePosition", params)

    def set_margin_type(self, params):
        """Switch margin/position mode. params: {symbol, marginType, separatedType?}.
        ``marginType`` is CROSSED/ISOLATED; ``separatedType`` is
        COMBINED (one-way) or SEPARATED (hedge)."""
        return self.sign_request("POST", "/capi/v3/account/marginType", params)

    def set_leverage(self, params):
        """Set leverage. params: {symbol, marginType?, crossLeverage?,
        isolatedLongLeverage?, isolatedShortLeverage?}. At least one of the
        three leverage keys must be present. Unlike v2 — which forced
        long+short as a pair — each leg is settable independently."""
        return self.sign_request("POST", "/capi/v3/account/leverage", params)

    def get_commission_rate(self, params=None):
        """Maker/taker fees. params: {symbol?}."""
        return self.sign_request("GET", "/capi/v3/account/commissionRate", params)

    def get_income(self, params=None):
        """Bills ledger. params: {asset?, symbol?, incomeType?, startTime?,
        endTime?, limit? (1-100), nextKeyId?, nextKeyTime?}. POST because
        the filters are numerous. Answers
        ``{hasNextPage, nextKey: {...}, items: [...]}``."""
        return self.sign_request("POST", "/capi/v3/account/income", params)

    def get_account_config(self, params=None):
        """Account-level config. params: {}."""
        return self.sign_request("GET", "/capi/v3/account/accountConfig", params)

    def adjust_position_margin(self, params):
        """Add/remove isolated margin. params: {isolatedPositionId, amount,
        type} where type is 1=increase / 2=decrease."""
        return self.sign_request("POST", "/capi/v3/account/positionMargin",
                                 params)
