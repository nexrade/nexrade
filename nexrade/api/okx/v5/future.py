import base64
import hashlib
import hmac
import json
import os
import sys
from datetime import datetime
from urllib.parse import urlencode
import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class OkxFutureApi:
    MAINNET_URL = "https://www.okx.com"
    TESTNET_URL = "https://www.okx.com"  # OKX uses demo trading (same URL, different flag)

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()

    def _get_timestamp(self):
        now = datetime.utcnow()
        t = now.isoformat("T", "milliseconds")
        return t + "Z"

    def _generate_signature(self, timestamp, method, path, body=None):
        if method == 'GET':
            payload = f"{timestamp}{method}{path}"
        else:
            payload = f"{timestamp}{method}{path}{body if body else ''}"
        signature = base64.b64encode(
            hmac.new(self.api_secret.encode(), payload.encode(), hashlib.sha256).digest()
        ).decode()
        return signature

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        timestamp = self._get_timestamp()
        # OKX signs the path including the query string, so the query must be
        # URL-encoded to match the bytes actually sent.
        params = params or {}
        request_path = path
        if method == 'GET' and params:
            # Drop None/'' exactly as `requests` does when it builds the wire
            # query - keeping them would sign a literal "x=None" that never
            # appears in the sent URL, breaking the signature.
            query = urlencode({k: v for k, v in params.items() if v not in ('', None)})
            if query:
                request_path = f"{path}?{query}"

        body = ''
        if method == 'POST' and params:
            body = json.dumps(params)

        signature = self._generate_signature(timestamp, method, request_path, body)
        headers = {
            'OK-ACCESS-KEY': self.api_key,
            'OK-ACCESS-SIGN': signature,
            'OK-ACCESS-TIMESTAMP': timestamp,
            'OK-ACCESS-PASSPHRASE': self.passphrase,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

        url = self.base_url + path
        if method == 'GET':
            response = self.session.get(url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.post(url, headers=headers, data=body, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # -- Market data --
    def get_tickers(self, params):
        return self.public_request('GET', '/api/v5/market/tickers', params)

    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v5/market/books', params)

    def get_trades(self, params):
        return self.public_request('GET', '/api/v5/market/trades', params)

    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v5/market/candles', params)

    def get_instruments(self, params):
        return self.public_request('GET', '/api/v5/public/instruments', params)

    def get_funding_rate(self, params):
        return self.public_request('GET', '/api/v5/public/funding-rate', params)

    # -- Trading --
    def place_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/order', params)

    def batch_place_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/batch-orders', params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/cancel-order', params)

    def batch_cancel_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/cancel-batch-orders', params)

    def amend_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/amend-order', params)

    def get_order(self, params):
        return self.sign_request('GET', '/api/v5/trade/order', params)

    def get_open_orders(self, params):
        return self.sign_request('GET', '/api/v5/trade/orders-pending', params)

    def get_order_history(self, params):
        return self.sign_request('GET', '/api/v5/trade/orders-history-archive', params)

    # -- Account / Position --
    def get_positions(self, params):
        return self.sign_request('GET', '/api/v5/account/positions', params)

    def get_positions_history(self, params):
        return self.sign_request('GET', '/api/v5/account/positions-history', params)

    def set_leverage(self, params):
        return self.sign_request('POST', '/api/v5/account/set-leverage', params)

    def get_account_balance(self, params=None):
        return self.sign_request('GET', '/api/v5/account/balance', params)

    def set_position_mode(self, params):
        return self.sign_request('POST', '/api/v5/account/set-position-mode', params)

    def get_account_config(self, params=None):
        return self.sign_request('GET', '/api/v5/account/config', params)
