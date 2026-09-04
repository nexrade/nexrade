import hashlib
import hmac
import json
import time
import requests
import sys
import os
import threading
from urllib.parse import urlencode
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 

class BitfinexSpotApi:
    PUB_URL  = "https://api-pub.bitfinex.com"
    AUTH_URL = "https://api.bitfinex.com"

    # Class-level nonce state shared across all instances with the same API key.
    # Prevents "nonce: small" (10114) when multiple SDK instances are created
    # with identical credentials — per-instance counters interleave and a late
    # small nonce arrives under the last value Bitfinex accepted. Bitfinex
    # requires strictly increasing nonces per API key; the shared monotonic
    # counter keeps generation ordered for every instance in the process
    # (same registry pattern as KrakenSpotApi / KrakenFutureApi).
    _shared_nonce_locks = {}   # api_key → threading.Lock
    _shared_last_nonces = {}   # api_key → int
    _registry_lock = threading.Lock()

    def __init__(self, api_key, secret, timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header

        self.header = {}
        self.session = pyureq.Session()
        # Resolve shared nonce state for this api_key
        key = api_key or ""
        with BitfinexSpotApi._registry_lock:
            if key not in BitfinexSpotApi._shared_nonce_locks:
                BitfinexSpotApi._shared_nonce_locks[key] = threading.Lock()
                BitfinexSpotApi._shared_last_nonces[key] = 0
        self._shared_lock = BitfinexSpotApi._shared_nonce_locks[key]
        self._shared_nonce_key = key
    # ── Internal helpers ──────────────────────────────────────────────────────

    def _sign(self, params: dict, path: str) -> dict:
        """Return signed headers for authenticated requests (HMAC-SHA384)."""
        # BFX requires strictly increasing nonce; wall-clock alone collides
        # within OS timer granularity (or across processes sharing the key).
        # The counter is class-level shared per api_key so concurrent SDK
        # instances never emit interleaved nonces.
        with self._shared_lock:
            nonce = max(BitfinexSpotApi._shared_last_nonces[self._shared_nonce_key] + 1,
                        int(time.time() * 1_000_000))
            BitfinexSpotApi._shared_last_nonces[self._shared_nonce_key] = nonce
        body = json.dumps(params) if params else ""
        signature_payload = f"/api{path}{nonce}{body}"
        signature = hmac.new(
            self.secret.encode("utf-8"),
            signature_payload.encode("utf-8"),
            hashlib.sha384
        ).hexdigest()
        return {
            "bfx-nonce": str(nonce),
            "bfx-apikey": self.api_key,
            "bfx-signature": signature,
            "Content-Type": "application/json",
        }

    def public_request(self, method: str, path: str, params: dict):
        """
        Unauthenticated request.
        GET  → params become query string
        POST → params become JSON body
        """
        url = (self.AUTH_URL if path.startswith("/v1/") else self.PUB_URL) + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params or {},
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

    def sign_request(self, method: str, path: str, params: dict):
        """
        Authenticated request.
        GET  → params become query string; auth in headers
        POST → params become JSON body; auth in headers
        """
        headers = self._sign(params, path)
        url = self.AUTH_URL + path
        body_data = json.dumps(params) if params else None
        try:
            if method == "GET":
                resp = self.session.get(url, params=params or {},
                                         headers=headers,
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.session.post(url, data=body_data,
                                          headers=headers,
                                          timeout=self.timeout,
                                          proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}


    # ── Market data (unauthenticated) — all (self, params) ───────────────────

    def get_orderbook(self, params):
        """
        params: {'symbol': 'BTCUSDT', 'precision': 'P0', 'len': 25}
        Bitfinex path: /v2/book/{symbol}/{precision}?len={len}
        Response: array of [PRICE, COUNT, AMOUNT] — bids have AMOUNT>0, asks AMOUNT<0
        """
        symbol = params.get("symbol", "")
        precision = params.get("precision", "P0")
        query = {}
        if "len" in params:
            query["len"] = params["len"]
        return self.public_request("GET", f"/v2/book/{symbol}/{precision}", query)

    def get_trades(self, params):
        """
        params: {'symbol': 'BTCUSDT', 'limit': 100, 'sort': -1}
        Response: array of [ID, MTS, AMOUNT, PRICE] — AMOUNT>0 buy, AMOUNT<0 sell
        """
        symbol = params.get("symbol", "")
        query = {k: v for k, v in params.items() if k not in ("symbol",)}
        return self.public_request("GET", f"/v2/trades/{symbol}/hist", query)

    def get_candlesticks(self, params):
        """
        params: {'symbol': 'BTCUSDT', 'timeframe': '1h', 'start': ms, 'end': ms, 'limit': 200, 'sort': 1}
        Response: array of [MTS, OPEN, CLOSE, HIGH, LOW, VOLUME]
        Note: Bitfinex OHLCV order is [MTS, OPEN, CLOSE, HIGH, LOW, VOL] (close is index 2, not 4)
        """
        symbol = params.get("symbol", "")
        timeframe = params.get("timeframe", "1h")
        query = {}
        for k in ("limit", "start", "end", "sort"):
            if k in params:
                query[k] = params[k]
        return self.public_request("GET", f"/v2/candles/trade:{timeframe}:{symbol}/hist", query)

    def get_tickers(self, params):
        """
        params: {} for all tickers, or {'symbols': 'tBTCUSD,tETHUSD'}
        Response: array of [SYMBOL, BID, BID_SIZE, ASK, ASK_SIZE, DAILY_CHANGE, ...]
        """
        query = {}
        if "symbols" in params:
            query["symbols"] = params["symbols"]
        else:
            query["symbols"] = "ALL"
        return self.public_request("GET", "/v2/tickers", query)

    def get_ticker(self, params):
        """
        params: {'symbol': 'BTCUSDT'}
        Response: [BID, BID_SIZE, ASK, ASK_SIZE, DAILY_CHANGE, DAILY_CHANGE_RELATIVE,
                   LAST_PRICE, VOLUME, HIGH, LOW]
        """
        symbol = params.get("symbol", "")
        return self.public_request("GET", f"/v2/ticker/{symbol}", {})

    def get_currency_pairs(self, params):
        """
        params: {}
        Response: array of symbol strings e.g. ['btcusd', 'ethusd', ...]
        """
        return self.public_request("GET", "/v1/symbols", {})

    def get_symbols_details(self, params):
        """
        params: {}
        Response: array of dicts with price_precision, minimum_order_size, etc.
        """
        return self.public_request("GET", "/v1/symbols_details", {})

    def get_currencies(self, params):
        """
        params: {}
        Response: list of currency strings
        """
        return self.public_request("GET", "/v2/conf/pub:list:currency", {})

    def get_tx_methods(self, params):
        """
        params: {}
        Response: [[METHOD, [symbols...]], ...] e.g. [["BITCOIN", ["BTC"]], ...]
        """
        return self.public_request("GET", "/v2/conf/pub:map:tx:method", params)

    def get_tx_status(self, params):
        """
        params: {}
        Response: [[METHOD, DEP_STATUS, WD_STATUS, ...], ...] (1 = active, 0 = maintenance)
        """
        return self.public_request("GET", "/v2/conf/pub:info:tx:status", params)

    # ── Trading (authenticated) — all (self, params) ─────────────────────────

    def create_order(self, params):
        """
        params: {
            'type': 'EXCHANGE LIMIT',
            'symbol': 'tBTCUSD',
            'amount': '0.001',        # positive=buy, negative=sell
            'price': '30000',
            'cid': 12345,             # client order id (int)
            'flags': 0
        }
        Response: [MTS, TYPE, MESSAGE_ID, null, [ORDER_ARRAY], CODE, STATUS, TEXT]
        ORDER_ARRAY[0] = order ID
        """
        return self.sign_request("POST", "/v2/auth/w/order/submit", params)

    def batch_order(self, params):
        """
        params: {'ops': [[op_type, {order_params}], ...]}
        Uses order multi-op endpoint.
        """
        return self.sign_request("POST", "/v2/auth/w/order/multi", params)

    def cancel_order(self, params):
        """
        params: {'id': order_id}  or  {'cid': client_order_id, 'cid_date': 'YYYY-MM-DD'}
        Response: [MTS, TYPE, MESSAGE_ID, null, [ORDER_ARRAY], CODE, STATUS, TEXT]
        """
        return self.sign_request("POST", "/v2/auth/w/order/cancel", params)

    def cancel_orders(self, params):
        """
        params: {'id': [id1, id2, ...]}  — cancel multiple by ID list
        """
        return self.sign_request("POST", "/v2/auth/w/order/cancel/multi", params)

    def get_order(self, params):
        """
        params: {'id': [order_id]}   — retrieve single order from active orders
        """
        return self.sign_request("POST", "/v2/auth/r/orders", params)

    def get_open_orders(self, params):
        """
        params: {} for all, or {'symbol': 'tBTCUSD'} to filter by symbol
        GET path changes based on symbol presence.
        Response: array of order arrays
        """
        symbol = params.get("symbol", "")
        if symbol:
            path = f"/v2/auth/r/orders/{symbol}"
        else:
            path = "/v2/auth/r/orders"
        return self.sign_request("POST", path, {})

    def get_order_history(self, params):
        """
        params: {'symbol': 'tBTCUSD', 'start': ms, 'end': ms, 'limit': 100}
        """
        symbol = params.get("symbol", "")
        body = {k: v for k, v in params.items() if k != "symbol"}
        if symbol:
            path = f"/v2/auth/r/orders/{symbol}/hist"
        else:
            path = "/v2/auth/r/orders/hist"
        return self.sign_request("POST", path, body)

    def get_trade_history(self, params):
        """
        params: {'symbol': 'tBTCUSD', 'start': ms, 'end': ms, 'limit': 100}
        Response: array of trade arrays
        """
        symbol = params.get("symbol", "")
        body = {k: v for k, v in params.items() if k != "symbol"}
        if symbol:
            path = f"/v2/auth/r/trades/{symbol}/hist"
        else:
            path = "/v2/auth/r/trades/hist"
        return self.sign_request("POST", path, body)

    def get_account_info(self, params):
        """
        params: {'wallet_type': 'exchange'} or {} for all wallets
        Response: array of [WALLET_TYPE, CURRENCY, BALANCE, UNSETTLED_INTEREST, AVAILABLE_BALANCE]
        wallet_type: 'exchange' (spot), 'margin', 'funding'
        """
        return self.sign_request("POST", "/v2/auth/r/wallets", params)
