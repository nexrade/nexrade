import json
import orjson
import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode

import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq


class CoinexFutureApi:
    MAINNET_URL = "https://api.coinex.com"
    TESTNET_URL = "https://api.coinex.com"  # CoinEx has no public testnet

    def __init__(self, api_key=None, secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        try:
            if method.upper() == 'GET':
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

    def sign_request(self, method, path, params=None, data=None):
        method = method.upper()
        timestamp = str(int(time.time() * 1000))

        request_path = path
        if params and method in ['GET', 'DELETE']:
            query_string = urlencode(params)
            request_path = f"{path}?{query_string}"

        if method in ['GET', 'DELETE'] or not data:
            prepared_str = method + request_path + timestamp
            request_body = None
        else:
            if isinstance(data, dict):
                body_str = orjson.dumps(data, option=orjson.OPT_SORT_KEYS).decode('utf-8')
            else:
                body_str = data
            prepared_str = method + request_path + body_str + timestamp
            request_body = body_str

        signature = hmac.new(
            bytes(self.secret, 'latin-1'),
            msg=bytes(prepared_str, 'latin-1'),
            digestmod=hashlib.sha256
        ).hexdigest().lower()

        headers = {
            'X-COINEX-KEY': self.api_key,
            'X-COINEX-SIGN': signature,
            'X-COINEX-TIMESTAMP': timestamp,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

        url = self.base_url + path

        try:
            if method in ['GET', 'DELETE']:
                # The signature covers ``path?query`` — build the URL by hand so
                # the query string on the wire is byte-for-byte the one that
                # was signed.
                if params:
                    url = f'{url}?{query_string}'
                resp = self.session.request(
                    method, url, headers=headers,
                    timeout=self.timeout, proxies=self.proxies,
                )
            else:
                # ``data=`` a string sends the exact bytes that were signed.
                resp = self.session.request(
                    method, url, headers=headers, data=request_body,
                    timeout=self.timeout, proxies=self.proxies,
                )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # -- Market data (public) --

    def get_market(self, params=None):
        return self.public_request('GET', '/v2/futures/market', params)

    def get_tickers(self, params=None):
        return self.public_request('GET', '/v2/futures/ticker', params)

    def get_orderbook(self, params):
        return self.public_request('GET', '/v2/futures/depth', params)

    def get_klines(self, params):
        return self.public_request('GET', '/v2/futures/kline', params)

    def get_market_trades(self, params):
        return self.public_request('GET', '/v2/futures/deals', params)

    def get_funding_rate(self, params=None):
        return self.public_request('GET', '/v2/futures/funding-rate', params)

    def get_position_level(self, params=None):
        return self.public_request('GET', '/v2/futures/position-level', params)

    # -- Trading (signed) --

    def place_order(self, params):
        return self.sign_request('POST', '/v2/futures/order', data=params)

    def close_position(self, params):
        return self.sign_request('POST', '/v2/futures/close-position', data=params)

    def modify_order(self, params):
        return self.sign_request('POST', '/v2/futures/modify-order', data=params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/v2/futures/cancel-order', data=params)

    def cancel_order_by_client_id(self, params):
        return self.sign_request('POST', '/v2/futures/cancel-order-by-client-id', data=params)

    def cancel_batch_orders(self, params):
        return self.sign_request('POST', '/v2/futures/cancel-batch-order', data=params)

    def cancel_all_orders(self, params):
        return self.sign_request('POST', '/v2/futures/cancel-all-order', data=params)

    def get_order_status(self, params):
        return self.sign_request('GET', '/v2/futures/order-status', params)

    def get_pending_orders(self, params):
        return self.sign_request('GET', '/v2/futures/pending-order', params)

    def get_finished_orders(self, params):
        return self.sign_request('GET', '/v2/futures/finished-order', params)

    # -- Position (signed) --

    def get_pending_position(self, params):
        return self.sign_request('GET', '/v2/futures/pending-position', params)

    def get_finished_position(self, params):
        return self.sign_request('GET', '/v2/futures/finished-position', params)

    def adjust_leverage(self, params):
        return self.sign_request('POST', '/v2/futures/adjust-position-leverage', data=params)

    # -- Account (signed) --

    def get_balance(self, params=None):
        return self.sign_request('GET', '/v2/assets/futures/balance', params)
