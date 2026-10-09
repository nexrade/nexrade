"""WEEX Spot REST client — **v3**.

Spot lives on its own host, ``https://api-spot.weex.com`` (the futures box is
``api-contract.weex.com``; ``api.weex.com`` is the retired v1/v2 name). Routes
are ``/api/v3/...``; the futures surface is ``/capi/v3/...``.

**Signing.** ``ACCESS-SIGN`` is ``BASE64(HMAC_SHA256(secret,
    timestamp + METHOD + requestPath + "?" + queryString + body))`` — the
    ``"?"`` is present only when there is a query string, and ``requestPath``
    already carries its leading slash. Inserting a second one (as this client
    previously did) produces a digest over a string the server never builds.

Two failures are baked in here because both were live:

* **The query string is signed.** Every authenticated GET and DELETE puts its
  parameters in the query, so signing only ``timestamp + METHOD + path + body``
  — which is what the old client did — leaves the query outside the digest on
  every single one of them.
* **The query is serialised once** here and appended to the URL by hand, so
  the bytes we sign are byte-for-byte the bytes we send. Handing ``params``
  to the HTTP client and signing a separately-encoded copy risks a mismatch
  whenever the two encoders disagree on ordering or escaping.

``timestamp`` is milliseconds and the server rejects anything more than 30 s
from its own clock.

Every endpoint method takes ``(self, params)`` only — see the nexrade
``/create-spot-sdk`` skill for the rationale.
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

# /market/depth accepts 15 or 200 and nothing in between. Live-probed: 5, 20,
# 100 and 201 all answer -1142 "Parameter 'limit' is invalid."
DEPTH_LIMITS = (15, 200)

# The kline interval enum. Unlike the FUTURES side — which skips 8h and 3m —
# spot serves 2h, 6h and 8h, and has no monthly bar: 1M is -1142. Live-probed
# across all fourteen candidates.
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h",
             "1d", "1w")

# /market/trades limit cap (1-1000, -1140 above it).
TRADES_MAX_LIMIT = 1000
# /market/klines validates limit (1-1000) and then IGNORES it, always answering
# the same 301 rows. The SDK clamps to 1000 so a caller asking for more is not
# rejected for a number the route discards anyway.
KLINES_MAX_LIMIT = 1000
# /market/historyKlines is the only route with a time window, and it caps at
# 100 rows per page (-1140 above it).
HISTORY_KLINES_MAX_LIMIT = 100
# /allOrders page cap.
ORDERS_MAX_LIMIT = 200


class WeexSpotApi:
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

        # pyureq.Session for authenticated calls — see nexrade/api/gate/v4/spot.py
        # for why a dedicated session for auth matters. The old client routed
        # signed calls through ``scraping``, which let a caller-supplied public
        # transport silently serve their orders too.
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────────

    def _sign(self, timestamp: str, method: str, path: str,
              query: str = "", body: str = "") -> str:
        """Return the ``ACCESS-SIGN`` value (HMAC-SHA256 + base64).

        ``path`` is the endpoint path *including* its leading slash — the docs
        pre-image is ``...GET/api/v3/market/depth?symbol=BTCUSDT&limit=20``,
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

        ``?symbol=None`` is -1141 "Parameter 'symbol' cannot be empty", and a
        caller passing ``symbol=None`` to mean "all symbols" must get the bare
        path.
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
        implies: GET always uses a query string, POST always uses a JSON body.
        DELETE is ambiguous — the docs say "queryString or a JSON body,
        according to the endpoint documentation" — so the batch-cancel route
        passes ``as_body=True`` because its ids are ARRAYS and do not survive
        the query-string form cleanly.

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
        return self.public_request("GET", "/api/v3/time", params)

    def ping(self, params=None):
        """Connectivity check. params: {}. Answers ``{}`` on success."""
        return self.public_request("GET", "/api/v3/ping", params)

    def get_exchange_info(self, params=None):
        """Contract specs. params: {symbol?, symbols?, symbolStatus?}.

        Omitting the filters returns all 3536 pairs. Note the shape: precision
        lives on FLAT fields (``tickSize`` / ``stepSize`` / ``minTradeAmount`` /
        ``maxTradeAmount``), **not** in a Binance-style ``filters`` array —
        live-checked, 0 of 3536 symbols carry one. This is the only route that
        publishes step sizes, so it backs ``get_symbol_details`` and
        ``get_precision``."""
        return self.public_request("GET", "/api/v3/exchangeInfo", params)

    def get_api_trading_symbols(self, params=None):
        """Symbols the API key may trade. params: {}.

        Answers a bare JSON array of SYMBOL STRINGS (``["0GUSDT", ...]``) —
        not objects — so it is a whitelist to test membership against, not a
        metadata source. 535 entries live, against 2367 with a price feed."""
        return self.public_request("GET", "/api/v3/apiTradingSymbols", params)

    def get_currency_pairs(self, params=None):
        """Alias of ``get_exchange_info`` — the spot symbol list."""
        return self.public_request("GET", "/api/v3/exchangeInfo", params)

    def get_currencies(self, params=None):
        """All coins. params: {coin?}. Answers a bare array of coin objects
        carrying ``coin``, ``depositAllEnable``, ``withdrawAllEnable`` and a
        ``networkList``; there are no balances here (those are on
        ``/api/v3/account``)."""
        return self.public_request("GET", "/api/v3/coins", params)

    def get_orderbook(self, params):
        """Depth. params: {symbol, limit?}. ``limit`` is an ENUM — only 15 or
        200 are accepted; anything else is -1142."""
        return self.public_request("GET", "/api/v3/market/depth", params)

    def get_trades(self, params):
        """Recent public taker trades. params: {symbol, limit?} (1-1000)."""
        return self.public_request("GET", "/api/v3/market/trades", params)

    def get_kline(self, params):
        """Recent klines. params: {symbol, interval, limit?}.

        Two traps, both live-probed:

        * The route accepts **no time window at all** — no startTime, no
          endTime. You get the most recent bars and nothing else, so a
          historical backfill has to page ``historyKlines`` instead.
        * ``limit`` is VALIDATED (1-1000, -1140 outside) and then
          **IGNORED**: every value from 2 to 1000 returns the same 301 rows.
          Passing it costs nothing and does nothing.
        """
        return self.public_request("GET", "/api/v3/market/klines", params)

    def get_history_klines(self, params):
        """Historical klines. params: {symbol, interval, startTime?, endTime?,
        limit? (1-100)}. The only kline route with a time window.

        Answers NEWEST-FIRST — the opposite of the un-windowed route — and has
        two rules the docs get wrong: ``startTime`` and ``endTime`` must be
        sent TOGETHER (either alone is -1128, even though both are marked
        optional), and ``endTime`` must not be in the future (-1142)."""
        return self.public_request("GET", "/api/v3/market/historyKlines", params)

    def get_ticker(self, params=None):
        """24h ticker. params: {symbol?} or {symbols?}; omit for all pairs.

        Returns a SINGLE OBJECT when ``symbol`` is supplied and an ARRAY
        otherwise. Live-checked both ways, so a caller must not assume a list.
        """
        return self.public_request("GET", "/api/v3/market/ticker/24hr", params)

    def get_book_ticker(self, params=None):
        """Best bid/ask. params: {symbol?} or {symbols?}. Weight 4 — far
        cheaper than pulling a depth snapshot just to read the top of book.

        Same single-object-vs-array split as ``get_ticker``."""
        return self.public_request("GET", "/api/v3/market/ticker/bookTicker", params)

    def get_price_ticker(self, params=None):
        """Latest price. params: {symbol?} or {symbols?}. Same shape split."""
        return self.public_request("GET", "/api/v3/market/ticker/price", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────────

    def place_order(self, params):
        """Place an order. params: {symbol, side, type, quantity, price?,
        timeInForce?, newClientOrderId?}.

        ``side`` is ``BUY``/``SELL`` and ``type`` is ``LIMIT``/``MARKET`` —
        both UPPERCASE; the lowercase spelling is -1117/-1116. ``price`` is
        required for LIMIT and must be omitted for MARKET, ``timeInForce``
        (GTC/IOC/FOK) is required for LIMIT. There is **no** POST_ONLY on spot
        (unlike futures) and no ``reduceOnly`` (spot has no positions).

        ``newClientOrderId`` is optional — the venue assigns one when omitted —
        and is capped at 40 characters (-1180). Note the asymmetric spelling:
        the REQUEST key is ``newClientOrderId`` but the RESPONSE field is
        ``clientOrderId``. Answers a bare ``{symbol, orderId, clientOrderId,
        transactTime}`` with no envelope."""
        return self.sign_request("POST", "/api/v3/order", params)

    def batch_order(self, params):
        """Place up to 10 orders. params: {symbol, orderList: [...]}.

        The array key is ``orderList`` and ``symbol`` is a TOP-LEVEL sibling
        of it, not a field inside each element. Sending ``orders`` instead
        answers -1140 "orderList must not be empty" on every call. Each
        element takes the same fields as ``place_order`` minus ``symbol``."""
        return self.sign_request("POST", "/api/v3/order/batch", params)

    def cancel_order(self, params):
        """Cancel one. params: {orderId} or {origClientOrderId}.

        The client-id key is ``origClientOrderId`` — the same rename the
        futures surface made. Answers a bare ``{orderId, status}``."""
        return self.sign_request("DELETE", "/api/v3/order", params)

    def cancel_batch_orders(self, params):
        """Cancel up to 10 orders. params: {symbol?, orderIdList?, ...}.

        The documented keys are ``orderIds`` and ``origClientOrderIds`` and
        both are **ARRAYS**, so this takes a JSON body on a DELETE (``as_body=
        True``). Answers ``{orderList: [{orderId, status, errorMsg?}]}`` —
        a per-order verdict, so a batch is only fully cancelled if every
        element reports it."""
        return self.sign_request("DELETE", "/api/v3/order/batch", params,
                                 as_body=True)

    def cancel_all_open_orders(self, params):
        """Cancel every open order on ONE symbol. params: {symbol}.

        ``symbol`` is REQUIRED here (-1141 otherwise) — this is a
        cancel-by-symbol route, not the futures-style account-wide one.
        Answers a bare array of ``{orderId, status}``."""
        return self.sign_request("DELETE", "/api/v3/openOrders", params)

    def get_order(self, params):
        """One order. params: {orderId} or {origClientOrderId}.

        Answers a bare order object with no envelope — see
        ``SDK.order_normalize``. Quantities are ``origQty`` / ``executedQty``,
        not ``quantity``, and ``side`` is uppercase."""
        return self.sign_request("GET", "/api/v3/order", params)

    def get_open_orders(self, params=None):
        """Open orders. params: {symbol?} — omitting it returns every symbol.
        Answers a bare array of order objects."""
        return self.sign_request("GET", "/api/v3/openOrders", params)

    def get_all_orders(self, params):
        """Order history. params: {symbol, startTime?, endTime?, limit?}.

        ``symbol`` is REQUIRED. ``limit`` defaults to 100 and maxes at 200.
        With no window the venue answers the last 7 days; the span may not
        exceed 90 days and only the last year is queryable (-1170)."""
        return self.sign_request("GET", "/api/v3/allOrders", params)

    def get_my_trades(self, params=None):
        """Account fills. params: {symbol?, startTime?, endTime?, limit?,
        fromId?, toId?}."""
        return self.sign_request("GET", "/api/v3/myTrades", params)

    # ── Account (authenticated) — all (self, params) ──────────────────────

    def get_account(self, params=None):
        """Account info + balances. params: {}.

        Answers ``{canTrade, canWithdraw, canDeposit, permissions,
        accountType, uid, balances: [{asset, free, locked}], ...}``. This is
        the only balance source on spot."""
        return self.sign_request("GET", "/api/v3/account", params)

    def get_commission_rate(self, params=None):
        """Maker/taker fees. params: {symbol?}."""
        return self.sign_request("GET", "/api/v3/account/commissionRate", params)

    def get_bills(self, params=None):
        """Spot account ledger. params: {asset?, symbol?, startTime?,
        endTime?, limit?, page?}. POST because the filters are numerous."""
        return self.sign_request("POST", "/api/v3/account/bills", params)

    def get_funding_bills(self, params=None):
        """Funding-account ledger (the spot side of a transfer). params:
        {asset?, startTime?, endTime?, limit?, page?}."""
        return self.sign_request("POST", "/api/v3/account/fundingBills", params)

    def get_transfer_records(self, params=None):
        """Transfer history. params: {asset?, startTime?, endTime?, limit?,
        page?}."""
        return self.sign_request("GET", "/api/v3/account/transferRecords",
                                 params)