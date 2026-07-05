import threading
import time
import hmac
import hashlib
import requests
import random
import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq


class CryptocomFutureApi:
    MAINNET_URL = "https://api.crypto.com/exchange"
    TESTNET_URL = "https://api.crypto.com/exchange"  # Crypto.com uses sandbox flag in body, not URL

    def __init__(self, api_key=None, api_secret=None, passphrase=None,
                 timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.last_text = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()
        self._nonce_lock = threading.Lock()
        self._last_nonce = 0

    # -- Internal helpers --

    def params_to_str(self, obj, level=0):
        MAX_LEVEL = 3
        if level >= MAX_LEVEL:
            return str(obj)
        return_str = ""
        if isinstance(obj, dict):
            for key in sorted(obj.keys()):
                return_str += key
                if obj[key] is None:
                    return_str += 'null'
                elif isinstance(obj[key], list):
                    for sub_obj in obj[key]:
                        return_str += self.params_to_str(sub_obj, level + 1)
                else:
                    return_str += str(obj[key])
        return return_str

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        try:
            response = self.scraping.request(
                method, url, headers=headers, params=params,
                timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(response.headers)
            return response.json()
        except Exception as e:
            return {'error': str(e)}

    def sign_request(self, method, path, params=None):
        request_id = random.randint(1, 9223372036854775807)
        with self._nonce_lock:
            nonce = int(time.time() * 1000) + 100
            if nonce <= self._last_nonce:
                nonce = self._last_nonce + 1
            self._last_nonce = nonce

        method_name = path.replace('/v1/', '')
        request_body = {
            "id": request_id,
            "method": method_name,
            "api_key": self.api_key,
            "params": params if params else {},
            "nonce": nonce,
        }
        param_str = self.params_to_str(request_body["params"])
        sig_payload = (
            request_body["method"]
            + str(request_body["id"])
            + request_body["api_key"]
            + param_str
            + str(request_body["nonce"])
        )
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            sig_payload.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        request_body["sig"] = signature

        url = self.base_url + path
        headers = {'Content-Type': 'application/json'}
        data = {'msg': 'failed'}
        try:
            response = self.session.post(
                url, json=request_body, headers=headers,
                timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(response.headers)
            try:
                data = response.json()
            except Exception:
                if self.save_header:
                    self.last_text = response.text
            return data
        except Exception as e:
            return {'error': str(e)}

    # -- Market data (unauthenticated) --

    def get_instruments(self, params=None):
        return self.public_request('GET', '/v1/public/get-instruments', params)

    def get_tickers(self, params=None):
        return self.public_request('GET', '/v1/public/get-tickers', params)

    def get_orderbook(self, params):
        return self.public_request('GET', '/v1/public/get-book', params)

    def get_trades(self, params):
        return self.public_request('GET', '/v1/public/get-trades', params)

    def get_candlesticks(self, params):
        return self.public_request('GET', '/v1/public/get-candlestick', params)

    def get_valuations(self, params):
        return self.public_request('GET', '/v1/public/get-valuations', params)

    # -- Trading (authenticated) --

    def create_order(self, params):
        return self.sign_request('POST', '/v1/private/create-order', params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/v1/private/cancel-order', params)

    def cancel_all_orders(self, params=None):
        return self.sign_request('POST', '/v1/private/cancel-all-orders', params or {})

    def amend_order(self, params):
        return self.sign_request('POST', '/v1/private/amend-order', params)

    def get_order_detail(self, params):
        return self.sign_request('POST', '/v1/private/get-order-detail', params)

    def get_open_orders(self, params=None):
        return self.sign_request('POST', '/v1/private/get-open-orders', params or {})

    def get_order_history(self, params=None):
        return self.sign_request('POST', '/v1/private/get-order-history', params or {})

    def close_position(self, params):
        return self.sign_request('POST', '/v1/private/close-position', params)

    # -- Position & account (authenticated) --

    def get_positions(self, params=None):
        return self.sign_request('POST', '/v1/private/get-positions', params or {})

    def change_account_leverage(self, params):
        return self.sign_request('POST', '/v1/private/change-account-leverage', params)

    def get_user_balance(self, params=None):
        return self.sign_request('POST', '/v1/private/user-balance', params or {})

    def get_account_summary(self, params=None):
        return self.sign_request('POST', '/v1/private/get-account-summary', params or {})
