import hashlib
import hmac
import json
import orjson
import time
import requests
from urllib.parse import urlencode
import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class PionexSpotApi:
    MAINNET_URL = "https://api.pionex.com"
    TESTNET_URL = "https://api.pionex.com"

    def __init__(self, api_key=None, api_secret=None, timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _sign(self, params: dict, method: str, path: str) -> dict:
        """
        Pionex HMAC-SHA256 signing.

        Signing steps:
          1. Add `timestamp` (ms) to params.
          2. Sort all params alphabetically, join as key=val&...  (no URL encoding for values).
          3. Build PATH_URL = path + '?' + sorted_query.
          4. For GET:     string = METHOD + PATH_URL
             For POST/DELETE: string = METHOD + PATH_URL + JSON_body
          5. HMAC-SHA256 with api_secret → hex → PIONEX-SIGNATURE header.

        Returns headers dict.
        """
        timestamp = str(int(time.time() * 1000))
        params = dict(params)
        params['timestamp'] = timestamp

        # Sort params alphabetically, join without URL-encoding values
        sorted_query = '&'.join(f"{k}={v}" for k, v in sorted(params.items()))
        path_url = f"{path}?{sorted_query}"

        if method == "GET":
            sign_string = f"GET{path_url}"
        else:
            body = orjson.dumps(params).decode('utf-8')
            sign_string = f"{method}{path_url}{body}"

        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            sign_string.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        return {
            'PIONEX-KEY': self.api_key,
            'PIONEX-SIGNATURE': signature,
            'Content-Type': 'application/json',
        }, timestamp

    def public_request(self, method: str, path: str, params: dict = None):
        """Unauthenticated. GET → query string, POST → JSON body."""
        url = self.base_url + path
        params = params or {}
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params,
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.post(url, json=params,
                                          timeout=self.timeout,
                                          proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params: dict = None):
        """
        Authenticated. timestamp injected into params.
        GET    → signed params as query string.
        POST/DELETE → signed params as JSON body.
        """
        params = dict(params or {})
        headers, timestamp = self._sign(params, method, path)
        params['timestamp'] = timestamp
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.session.get(url, params=params, headers=headers,
                                        timeout=self.timeout, proxies=self.proxies)
            elif method == "DELETE":
                resp = self.session.delete(url, json=params, headers=headers,
                                           timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.session.post(url, json=params, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def close(self):
        self.session.close()

    # ── Market data (unauthenticated) ─────────────────────────────────────────

    def get_symbols(self, params=None):
        """
        GET /api/v1/common/symbols
        Returns all spot trading pairs with precision and min order info.
        Response data.symbols[]: {symbol, baseCurrency, quoteCurrency,
                                   basePrecision, quotePrecision, minAmount, minOrderValue, ...}
        """
        return self.public_request("GET", "/api/v1/common/symbols", params or {})

    def get_orderbook(self, params):
        """
        GET /api/v1/market/depth
        params: {'symbol': 'BTC_USDT', 'limit': 20}
        Response: {result, data: {bids: [[price, size]], asks: [[price, size]], updateTime}}
        """
        return self.public_request("GET", "/api/v1/market/depth", params)

    def get_tickers(self, params=None):
        """
        GET /api/v1/market/tickers
        params: {} for all, or {'symbol': 'BTC_USDT', 'type': 'SPOT'}
        Response: {result, data: {tickers: [{symbol, open, close, high, low, volume, amount}]}}
        """
        return self.public_request("GET", "/api/v1/market/tickers", params or {'type': 'SPOT'})

    def get_trades(self, params):
        """
        GET /api/v1/market/trades
        params: {'symbol': 'BTC_USDT', 'limit': 60}
        Response: {result, data: {trades: [{price, size, side, time}]}}
        """
        return self.public_request("GET", "/api/v1/market/trades", params)

    def get_klines(self, params):
        """
        GET /api/v1/market/klines
        params: {'symbol': 'BTC_USDT', 'interval': '1M', 'startTime': ms, 'endTime': ms, 'limit': 200}
        Response: {result, data: {klines: [[time, open, high, low, close, volume, amount]]}}
        """
        return self.public_request("GET", "/api/v1/market/klines", params)

    # ── Trading (authenticated) ───────────────────────────────────────────────

    def create_order(self, params):
        """
        POST /api/v1/trade/order
        params: {
            'symbol': 'BTC_USDT',
            'side': 'BUY' | 'SELL',
            'type': 'LIMIT' | 'MARKET',
            'size': '0.001',           # base qty
            'price': '50000',          # required for LIMIT
            'amount': '50',            # quote amount (market buy only)
            'clientOrderId': '...',    # optional
            'IOC': False,              # optional
        }
        Response: {result, data: {orderId, ...}}
        """
        return self.sign_request("POST", "/api/v1/trade/order", params)

    def batch_order(self, params):
        """
        POST /api/v1/trade/massOrder
        params: {'orders': [{symbol, side, type, size, price, clientOrderId}, ...]}
        """
        return self.sign_request("POST", "/api/v1/trade/massOrder", params)

    def cancel_order(self, params):
        """
        DELETE /api/v1/trade/order
        params: {'symbol': 'BTC_USDT', 'orderId': 123456789}
        Response: {result, timestamp}
        """
        return self.sign_request("DELETE", "/api/v1/trade/order", params)

    def cancel_all_orders(self, params=None):
        """
        DELETE /api/v1/trade/allOrders
        params: {'symbol': 'BTC_USDT'}  (optional)
        """
        return self.sign_request("DELETE", "/api/v1/trade/allOrders", params or {})

    def get_order(self, params):
        """
        GET /api/v1/trade/order
        params: {'symbol': 'BTC_USDT', 'orderId': 123456789}
        Response: {result, data: {orderId, symbol, type, side, price, size, filledSize, status, ...}}
        """
        return self.sign_request("GET", "/api/v1/trade/order", params)

    def get_open_orders(self, params=None):
        """
        GET /api/v1/trade/openOrders
        params: {'symbol': 'BTC_USDT'} or {} for all symbols
        Response: {result, data: {orders: [...]}}
        """
        return self.sign_request("GET", "/api/v1/trade/openOrders", params or {})

    def get_history_orders(self, params=None):
        """
        GET /api/v1/trade/allOrders
        params: {'symbol': 'BTC_USDT', 'startTime': ms, 'endTime': ms, 'limit': 50}
        Response: {result, data: {orders: [...]}}
        """
        return self.sign_request("GET", "/api/v1/trade/allOrders", params or {})

    def get_trade_history(self, params):
        """
        GET /api/v1/trade/myTrades
        params: {'symbol': 'BTC_USDT', 'startTime': ms, 'endTime': ms, 'limit': 200}
        Response: {result, data: {trades: [...]}}
        """
        return self.sign_request("GET", "/api/v1/trade/myTrades", params)

    # ── Account (authenticated) ───────────────────────────────────────────────

    def get_account_balances(self, params=None):
        """
        GET /api/v1/account/balances
        Response: {result, data: {balances: [{coin, free, frozen}]}}
        """
        return self.sign_request("GET", "/api/v1/account/balances", params or {})
