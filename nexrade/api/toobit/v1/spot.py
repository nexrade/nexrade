import hashlib
import hmac
import time
import requests
from urllib.parse import urlencode
import sys
import os

# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class ToobitSpotApi:
    MAINNET_URL = "https://api.toobit.com"
    TESTNET_URL = "https://api.toobit.com"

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

    def _sign(self, params: dict) -> dict:
        """
        Sign request params with HMAC-SHA256.
        Returns augmented params dict with 'timestamp' and 'signature' added.
        Auth header X-BB-APIKEY must be set separately.
        """
        params = params.copy()
        params['timestamp'] = int(time.time() * 1000)
        query_string = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            query_string.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        params['signature'] = signature
        return params

    def public_request(self, method: str, path: str, params: dict = None):
        """
        Unauthenticated request.
        GET  → params become query string
        POST → params become JSON body
        """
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
        Authenticated request. Adds timestamp + signature to params.
        GET    → signed params become query string
        POST   → signed params become JSON body
        DELETE → signed params become query string
        """
        params = params or {}
        signed_params = self._sign(params)
        headers = {
            'X-BB-APIKEY': self.api_key,
            'Content-Type': 'application/json'
        }
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.session.get(url, params=signed_params, headers=headers,
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            elif method == "POST":
                resp = self.session.post(url, json=signed_params, headers=headers,
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            elif method == "DELETE":
                resp = self.session.delete(url, params=signed_params, headers=headers,
                                           timeout=self.timeout,
                                           proxies=self.proxies)
            else:
                resp = self.session.request(method, url, params=signed_params,
                                            headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def close(self):
        """Close the session when done"""
        self.session.close()

    # ── Market data (unauthenticated) ─────────────────────────────────────────

    def get_exchange_info(self, params=None):
        """
        GET /api/v1/exchangeInfo
        Returns symbols list with filters (LOT_SIZE, PRICE_FILTER, MIN_NOTIONAL, TRADE_AMOUNT).
        No params required.
        """
        return self.public_request("GET", "/api/v1/exchangeInfo", params or {})

    def get_orderbook(self, params):
        """
        GET /quote/v1/depth
        params: {'symbol': 'BTCUSDT', 'limit': 100}
        Response: {'t': ms, 'b': [[price, qty], ...], 'a': [[price, qty], ...]}
        """
        return self.public_request("GET", "/quote/v1/depth", params)

    def get_book_ticker(self, params=None):
        """
        GET /quote/v1/ticker/bookTicker
        Best bid/ask prices and quantities.
        params: {'symbol': 'BTCUSDT'} or {} for all symbols
        Response: {'t': ms, 's': symbol, 'b': bid_price, 'bq': bid_qty, 'a': ask_price, 'aq': ask_qty}
        """
        return self.public_request("GET", "/quote/v1/ticker/bookTicker", params or {})

    def get_ticker_24hr(self, params=None):
        """
        GET /quote/v1/ticker/24hr
        24-hour ticker statistics.
        params: {'symbol': 'BTCUSDT'} or {} for all symbols
        Response fields: t, s, c (close), o, h, l, v, qv, a (ask), b (bid), pc, pcp
        """
        return self.public_request("GET", "/quote/v1/ticker/24hr", params or {})

    def get_ticker_price(self, params=None):
        """
        GET /quote/v1/ticker/price
        Latest price for a symbol or all symbols.
        params: {'symbol': 'BTCUSDT'} or {} for all
        Response: {'s': symbol, 'p': price}
        """
        return self.public_request("GET", "/quote/v1/ticker/price", params or {})

    def get_trades(self, params):
        """
        GET /quote/v1/trades
        Recent market trades.
        params: {'symbol': 'BTCUSDT', 'limit': 60}
        Response: [{'p': price, 'q': qty, 't': ms, 'ibm': is_buyer_maker}, ...]
        """
        return self.public_request("GET", "/quote/v1/trades", params)

    def get_klines(self, params):
        """
        GET /quote/v1/klines
        Candlestick/OHLCV data.
        params: {'symbol': 'BTCUSDT', 'interval': '1m', 'startTime': ms, 'endTime': ms, 'limit': 1000}
        """
        return self.public_request("GET", "/quote/v1/klines", params)

    def get_server_time(self, params=None):
        """
        GET /api/v1/time
        Returns: {'serverTime': ms}
        """
        return self.public_request("GET", "/api/v1/time", {})

    # ── Spot trading (authenticated) ──────────────────────────────────────────

    def create_order(self, params):
        """
        POST /api/v1/spot/order
        params: {
            'symbol': 'BTCUSDT',
            'side': 'BUY' | 'SELL',
            'type': 'LIMIT' | 'MARKET' | 'LIMIT_MAKER',
            'quantity': '0.001',
            'price': '50000',          # required for LIMIT/LIMIT_MAKER
            'timeInForce': 'GTC',      # GTC | IOC | FOK
            'newClientOrderId': '...',  # optional
            'recvWindow': 5000          # optional
        }
        Response: accountId, symbol, clientOrderId, orderId, price, origQty,
                  executedQty, status, timeInForce, type, side, transactTime
        """
        return self.sign_request("POST", "/api/v1/spot/order", params)

    def create_order_test(self, params):
        """
        POST /api/v1/spot/orderTest
        Same params as create_order. Returns {} on success (validates only).
        """
        return self.sign_request("POST", "/api/v1/spot/orderTest", params)

    def batch_orders(self, params):
        """
        POST /api/v1/spot/batchOrders
        Place up to 20 orders (same symbol).
        params: {'list': [{symbol, side, type, quantity, price, newClientOrderId}, ...]}
        """
        return self.sign_request("POST", "/api/v1/spot/batchOrders", params)

    def cancel_order(self, params):
        """
        DELETE /api/v1/spot/order
        Cancel a single order by orderId or clientOrderId.
        params: {'orderId': 123} or {'clientOrderId': 'abc'}
        At least one of orderId / clientOrderId required.
        """
        return self.sign_request("DELETE", "/api/v1/spot/order", params)

    def cancel_all_orders(self, params=None):
        """
        DELETE /api/v1/spot/openOrders
        Cancel all open orders, optionally filtered by symbol and/or side.
        params: {'symbol': 'BTCUSDT', 'side': 'BUY'}  (both optional)
        Response: {'success': true}
        """
        return self.sign_request("DELETE", "/api/v1/spot/openOrders", params or {})

    def cancel_orders_by_ids(self, params):
        """
        DELETE /api/v1/spot/cancelOrderByIds
        Cancel multiple orders by comma-separated IDs (max 100).
        params: {'ids': '111,222,333'}
        """
        return self.sign_request("DELETE", "/api/v1/spot/cancelOrderByIds", params)

    def get_order(self, params):
        """
        GET /api/v1/spot/order
        Query a specific order.
        params: {'orderId': 123} or {'origClientOrderId': 'abc'}
        Response: accountId, symbol, clientOrderId, orderId, price, origQty,
                  executedQty, status, timeInForce, type, side, time, updateTime
        """
        return self.sign_request("GET", "/api/v1/spot/order", params)

    def get_open_orders(self, params=None):
        """
        GET /api/v1/spot/openOrders
        Get all current open orders.
        params: {'symbol': 'BTCUSDT', 'limit': 500, 'orderId': cursor_id}  (all optional)
        """
        return self.sign_request("GET", "/api/v1/spot/openOrders", params or {})

    def get_history_orders(self, params=None):
        """
        GET /api/v1/spot/tradeOrders
        Get historical orders (filled + cancelled).
        params: {'symbol': 'BTCUSDT', 'startTime': ms, 'endTime': ms, 'limit': 500}
        """
        return self.sign_request("GET", "/api/v1/spot/tradeOrders", params or {})

    # ── Account (authenticated) ───────────────────────────────────────────────

    def get_account_info(self, params=None):
        """
        GET /api/v1/account
        Returns account details and balances array.
        balances[]: {asset, assetId, assetName, total, free, locked}
        """
        return self.sign_request("GET", "/api/v1/account", params or {})

    def get_trade_history(self, params):
        """
        GET /api/v1/account/trades
        My trade fills.
        params: {
            'symbol': 'BTCUSDT',  # required
            'startTime': ms, 'endTime': ms,
            'fromId': id, 'toId': id,
            'limit': 500
        }
        """
        return self.sign_request("GET", "/api/v1/account/trades", params)

    def get_balance_flow(self, params=None):
        """
        GET /api/v1/account/balanceFlow
        Transaction/balance flow history.
        params: {'coin': 'USDT', 'startTime': ms, 'endTime': ms, 'limit': 100}
        """
        return self.sign_request("GET", "/api/v1/account/balanceFlow", params or {})
