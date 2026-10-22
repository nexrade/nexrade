import json
import orjson
import time
import hmac
import hashlib
import random
import string
from urllib.parse import urlencode
import requests

import pyureq


class BitunixSpotApi:
    MAINNET_URL = "https://openapi.bitunix.com"
    TESTNET_URL = "https://openapi.bitunix.com"
    """
    Bitunix Spot API Client

    Base URL: https://openapi.bitunix.com
    Documentation: https://api-doc.bitunix.com/

    Auth: HMAC-SHA256 signature with api-key, nonce, timestamp, sign headers.
    Response format: {"code": 0, "data": ..., "msg": "Success"}

    Spot endpoints use /api/spot/v1/ prefix.
    Side values: 1 = Sell, 2 = Buy
    Order type: 1 = Limit, 2 = Market
    """


    def __init__(self, api_key="", api_secret="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.api_secret = api_secret or ""
        self.timeout = timeout
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _generate_nonce(self, length=32):
        """Generate random nonce string."""
        return ''.join(random.choices(string.ascii_letters + string.digits, k=length))

    def _generate_signature(self, nonce, timestamp, body_str):
        """
        Generate HMAC-SHA256 signature.
        Sign string = nonce + timestamp + api_key + body_str
        """
        sign_str = nonce + timestamp + self.api_key + body_str
        return hmac.new(
            self.api_secret.encode('utf-8'),
            sign_str.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

    def public_request(self, method, path, params=None):
        """
        Unauthenticated request.
        GET  -> params become query string
        POST -> params become JSON body
        """
        url = self.base_url + path
        params = params or {}
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        try:
            if method == "GET":
                resp = self.scraping.get(url, headers=headers, params=params,
                                         timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.scraping.post(url, headers=headers, json=params,
                                          timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        """
        Authenticated request.
        GET  -> params become query string; auth in headers
        POST -> params become JSON body; auth in headers
        """
        params = params or {}
        timestamp = str(int(time.time() * 1000))
        nonce = self._generate_nonce(32)

        # Build body string for signature
        if method == "GET":
            body_str = urlencode(sorted(params.items())) if params else ""
        else:
            body_str = orjson.dumps(params).decode('utf-8') if params else ""

        signature = self._generate_signature(nonce, timestamp, body_str)

        headers = {
            'api-key': self.api_key,
            'nonce': nonce,
            'timestamp': timestamp,
            'sign': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

        url = self.base_url + path
        try:
            if method == "GET":
                # Build the query string by hand so the bytes on the wire are
                # exactly urlencode(params) — the same form the signature is
                # computed over.
                if params:
                    url = f"{url}?{urlencode(params, doseq=True)}"
                resp = self.session.get(url, headers=headers,
                                        timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.session.post(url, headers=headers, json=params,
                                         timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (unauthenticated) — all (self, params) ───────────────────

    def get_last_price(self, params):
        """params: {'symbol': 'BTC_USDT'}"""
        return self.public_request("GET", "/api/spot/v1/market/last_price", params)

    def get_depth(self, params):
        """params: {'symbol': 'BTC_USDT', 'precision': ...}"""
        return self.public_request("GET", "/api/spot/v1/market/depth", params)

    def get_kline(self, params):
        """params: {'symbol': 'BTC_USDT', 'interval': '1'}"""
        return self.public_request("GET", "/api/spot/v1/market/kline", params)

    def get_kline_history(self, params):
        """params: {'symbol': ..., 'interval': ..., 'endTime': ..., 'limit': ...}"""
        return self.public_request("GET", "/api/spot/v1/market/kline/history", params)

    def get_coin_pairs(self, params):
        """params: {} — returns all trading pairs"""
        return self.public_request("GET", "/api/spot/v1/common/coin_pair/list", params)

    def get_rates(self, params):
        """params: {} — returns exchange rates"""
        return self.public_request("GET", "/api/spot/v1/common/rate/list", params)

    def get_coins(self, params):
        """params: {} — returns token/coin data with network details"""
        return self.public_request("GET", "/api/spot/v1/common/coin/coin_network/list", params)

    # ── Account (authenticated) — all (self, params) ─────────────────────────

    def get_account(self, params):
        """params: {} — returns account balance"""
        return self.sign_request("GET", "/api/spot/v1/user/account", params)

    def withdraw(self, params):
        """params: {'coin': ..., 'network': ..., 'address': ..., 'amount': ..., 'memo': ...}"""
        return self.sign_request("POST", "/api/spot/v1/withdraw", params)

    def cancel_withdraw(self, params):
        """params: {'withdrawId': ...}"""
        return self.sign_request("POST", "/api/spot/v1/withdraw/cancel", params)

    def inside_transfer(self, params):
        """params: {'coin': ..., 'amount': ..., 'toType': ..., ...}"""
        return self.sign_request("POST", "/api/spot/v1/inside_transfer", params)

    def cancel_inside_transfer(self, params):
        """params: {'insideTransferId': ...}"""
        return self.sign_request("POST", "/api/spot/v1/inside_transfer/cancel", params)

    def get_withdraw_transfer_history(self, params):
        """params: {'limit': 100, ...optional filters}"""
        return self.sign_request("POST", "/api/spot/v1/withdraw_transfer/page", params)

    def funds_transfer(self, params):
        """params: {'type': 'spot_futures'|'futures_spot', 'coin': ..., 'amount': ...}"""
        return self.sign_request("POST", "/api/spot/v1/funds_transfer", params)

    def get_deposit_history(self, params):
        """params: {'limit': 100, ...optional filters}"""
        return self.sign_request("POST", "/api/spot/v1/deposit/page", params)

    # ── Trading (authenticated) — all (self, params) ─────────────────────────

    def place_order(self, params):
        """
        params: {
            'symbol': 'BTC_USDT',
            'side': 1|2,        # 1=Sell, 2=Buy
            'type': 1|2,        # 1=Limit, 2=Market
            'volume': '0.01',
            'price': '50000'
        }
        """
        return self.sign_request("POST", "/api/spot/v1/order/place_order", params)

    def place_batch_orders(self, params):
        """params: {'orderList': [{...}, {...}]}"""
        return self.sign_request("POST", "/api/spot/v1/order/place_order/batch", params)

    def cancel_order(self, params):
        """params: {'orderIdList': [{'orderId': '...', 'symbol': '...'}]}"""
        return self.sign_request("POST", "/api/spot/v1/order/cancel", params)

    def get_order_deals(self, params):
        """params: {'orderId': ..., 'symbol': ...}"""
        return self.sign_request("POST", "/api/spot/v1/order/deal/list", params)

    def get_order_history(self, params):
        """
        params: {
            'symbol': ..., 'page': 1, 'pageSize': 100,
            'startTime': ..., 'endTime': ...,
            'status': ..., 'side': ..., 'type': ...
        }
        """
        return self.sign_request("POST", "/api/spot/v1/order/history/page", params)

    def get_open_orders(self, params):
        """params: {'symbol': ...}"""
        return self.sign_request("POST", "/api/spot/v1/order/pending/list", params)

    def get_order_detail(self, params):
        """params: {'orderId': ...}"""
        return self.sign_request("GET", "/api/spot/v1/order/detail", params)
