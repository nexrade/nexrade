import hashlib
import hmac
import time
import requests
from urllib.parse import urlencode

import pyureq


class LBankSpotApi:
    BASE_URL = "https://api.lbkex.com"

    def __init__(self, api_key, secret, timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.timeout = timeout
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _sign(self, params: dict) -> str:
        """
        Generate HmacSHA256 signature for LBank API.
        Steps:
        1. Sort params alphabetically
        2. Create query string
        3. Calculate MD5 hash (uppercase hex)
        4. Sign with HMAC-SHA256
        """
        sorted_params = sorted(params.items())
        query_string = '&'.join([f"{k}={v}" for k, v in sorted_params])

        md5_hash = hashlib.md5(query_string.encode('utf-8')).hexdigest().upper()

        signature = hmac.new(
            self.secret.encode('utf-8'),
            md5_hash.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        return signature

    def public_request(self, method: str, path: str, params: dict):
        """
        Unauthenticated request.
        GET  → params become query string (?key=val&...)
        POST → params become JSON body
        """
        url = self.BASE_URL + path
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

    def sign_request(self, method: str, path: str, params: dict):
        """
        Authenticated request for LBank.
        Uses application/x-www-form-urlencoded format with signature.
        """
        params_with_key = params.copy()
        params_with_key['api_key'] = self.api_key

        signature = self._sign(params_with_key)
        params_with_key['sign'] = signature

        url = self.BASE_URL + path
        try:
            headers = {'Content-Type': 'application/x-www-form-urlencoded'}
            if method == "GET":
                resp = self.session.get(url, params=params_with_key, headers=headers,
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            else:
                resp = self.session.post(url, data=params_with_key, headers=headers,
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
        Get orderbook depth.
        params: {'symbol': 'btc_usdt', 'size': 60}
        """
        return self.public_request("GET", "/v2/depth.do", params)

    def get_trades(self, params):
        """
        Get recent trades.
        params: {'symbol': 'btc_usdt', 'size': '100', 'time': ''}
        """
        return self.public_request("GET", "/v2/supplement/trades.do", params)

    def get_candlesticks(self, params):
        """
        Get kline/candlestick data.
        params: {'symbol': 'btc_usdt', 'size': 100, 'type': 'minute1', 'time': ''}
        """
        return self.public_request("GET", "/v2/kline.do", params)

    def get_tickers(self, params):
        """
        Get 24hr ticker data.
        params: {'symbol': 'all'} or {'symbol': 'btc_usdt'}
        """
        return self.public_request("GET", "/v2/ticker/24hr.do", params)

    def get_currency_pairs(self, params):
        """
        Get all available trading pairs.
        params: {}
        """
        return self.public_request("GET", "/v2/currencyPairs.do", params)

    def get_currencies(self, params):
        """
        Get per-chain withdrawal configs (the old /v2/supplement/currency_list.do is dead).
        params: {}
        Response: {'msg': 'Success', 'result': 'true',
                   'data': [{'assetCode', 'chain', 'canWithDraw', 'fee', 'min', ...}, ...]}
        """
        return self.public_request("GET", "/v2/withdrawConfigs.do", params)

    # ── Trading (authenticated) — all (self, params) ─────────────────────────

    def create_order(self, params):
        """
        Place an order.
        params: {'symbol': 'btc_usdt', 'type': 'buy', 'price': '50000', 'amount': '0.001', 'custom_id': '...'}
        """
        return self.sign_request("POST", "/v2/supplement/create_order.do", params)

    def batch_order(self, params):
        """
        Batch place orders.
        params: {'symbol': 'btc_usdt', 'orders': [...]}
        """
        return self.sign_request("POST", "/v2/supplement/batch_create_order.do", params)

    def cancel_order(self, params):
        """
        Cancel a single order.
        params: {'symbol': 'btc_usdt', 'orderId': '...'} or {'symbol': 'btc_usdt', 'origClientOrderId': '...'}
        """
        return self.sign_request("POST", "/v2/supplement/cancel_order.do", params)

    def cancel_orders(self, params):
        """
        Cancel all orders for a symbol.
        params: {'symbol': 'btc_usdt'}
        """
        return self.sign_request("POST", "/v2/supplement/cancel_order_by_symbol.do", params)

    def get_order(self, params):
        """
        Get order details.
        params: {'symbol': 'btc_usdt', 'orderId': '...'} or {'symbol': 'btc_usdt', 'origClientOrderId': '...'}
        """
        return self.sign_request("POST", "/v2/supplement/order_info.do", params)

    def get_open_orders(self, params):
        """
        Get open orders.
        params: {'symbol': 'btc_usdt', 'pageNo': '1', 'pageSize': '100'}
        """
        return self.sign_request("POST", "/v2/supplement/orders_info_no_deal.do", params)

    def get_order_history(self, params):
        """
        Get order history.
        params: {'symbol': 'btc_usdt', 'status': '2', 'pageNo': '1', 'pageSize': '100'}
        """
        return self.sign_request("POST", "/v2/supplement/orders_info_history.do", params)

    def get_trade_history(self, params):
        """
        Get user trade history.
        params: {'symbol': 'btc_usdt', 'pageNo': '1', 'pageSize': '100'}
        """
        return self.sign_request("POST", "/v2/supplement/user_trades.do", params)

    # ── Account (authenticated) — all (self, params) ─────────────────────────

    def get_account_info(self, params):
        """
        Get account information and balances.
        params: {}
        """
        return self.sign_request("POST", "/v2/supplement/user_info_account.do", params)
