import json
import time
import requests
import hmac
import base64
import datetime
from hashlib import sha256
from urllib.parse import urlencode
from hashlib import sha256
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


class BitgetFutureApi:
    MAINNET_URL = "https://api.bitget.com"
    TESTNET_URL = "https://api.bitget.com"  # Bitget has no separate testnet URL

    def __init__(self, api_key, api_secret, passphrase, timeout=20,scraping=requests,proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.passphrase = passphrase
        self.save_header = save_header
        self.header= None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping=scraping

        self.session = pyureq.Session()

   
    def _request(self, method, request_path, params):
        def get_header(api_key, sign, timestamp, passphrase):
            header = dict()
            header['Content-Type'] = 'application/json'
            header['ACCESS-KEY'] = api_key
            header['ACCESS-SIGN'] = sign
            header['ACCESS-TIMESTAMP'] = str(timestamp)
            header['ACCESS-PASSPHRASE'] = passphrase
            return header

        def parse_params_to_str(params):
            url = '?'
            for key, value in params.items():
                url = url + str(key) + '=' + str(value) + '&'
            return url[0:-1]
        def get_timestamp():
            return str(int(time.time() * 1000))
        def sign(message, secret_key):
            mac = hmac.new(bytes(secret_key, encoding='utf8'), bytes(message, encoding='utf-8'), digestmod='sha256')
            d = mac.digest()
            return base64.b64encode(d)
        def pre_hash(timestamp, method, request_path, body):
            return str(timestamp) + str.upper(method) + request_path + body
        
        if method == "GET":
            request_path = request_path + parse_params_to_str(params)
        url = self.base_url + request_path

        timestamp = get_timestamp()
        body = json.dumps(params) if method == "POST" else ""
        sign = sign(pre_hash(timestamp, method, request_path, str(body)), self.api_secret)
        header = get_header(self.api_key, sign, timestamp, self.passphrase)

        response = None
        if method == "GET":
            response = self.session.get(url, headers=header,timeout=self.timeout, proxies=self.proxies)
        elif method == "POST":
            response = self.session.post(url, data=body, headers=header,timeout=self.timeout, proxies=self.proxies)
        elif method == "DELETE":
            response = self.session.delete(url, headers=header,timeout=self.timeout, proxies=self.proxies)

        if self.save_header:
            self.header = dict(response.headers)
            
        return response.json()

    def _request_without_params(self, method, request_path):
        return self._request(method, request_path, {})
    
    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()


    def sign_request(self, method, request_path, params):
        return self._request(method, request_path, params)

    # Mix API methods
    def mix_place_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/place-order', params)

    def mix_batch_place_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/batch-place-order', params)

    def mix_cancel_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/cancel-order', params)

    def mix_batch_cancel_orders(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/batch-cancel-orders', params)

    def mix_close_positions(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/close-positions', params)

    def mix_orders_history(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/orders-history', params)

    def mix_orders_pending(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/orders-pending', params)

    def mix_order_detail(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/detail', params)

    def mix_fills(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/fills', params)

    def mix_place_plan_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/place-plan-order', params)
    
    def mix_modify_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/modify-order', params)

    def mix_cancel_plan_order(self, params):
        return self.sign_request("POST", '/api/v2/mix/order/cancel-plan-order', params)

    def mix_orders_plan_pending(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/orders-plan-pending', params)

    def mix_orders_plan_history(self, params):
        return self.sign_request("GET", '/api/v2/mix/order/orders-plan-history', params)

    # Mix Account API methods
    def mix_account(self, params):
        return self.sign_request("GET", '/api/v2/mix/account/account', params)

    def mix_accounts(self, params):
        return self.sign_request("GET", '/api/v2/mix/account/accounts', params)

    def mix_set_leverage(self, params):
        return self.sign_request("POST", '/api/v2/mix/account/set-leverage', params)

    def mix_set_margin(self, params):
        return self.sign_request("POST", '/api/v2/mix/account/set-margin', params)

    def mix_set_margin_mode(self, params):
        return self.sign_request("POST", '/api/v2/mix/account/set-margin-mode', params)

    def mix_set_position_mode(self, params):
        return self.sign_request("POST", '/api/v2/mix/account/set-position-mode', params)

    def mix_open_count(self, params):
        return self.sign_request("GET", '/api/v2/mix/account/open-count', params)

    def mix_single_position(self, params):
        return self.sign_request("GET", '/api/v2/mix/position/single-position', params)

    def mix_all_position(self, params):
        return self.sign_request("GET", '/api/v2/mix/position/all-position', params)
    
    def mix_historical_position(self, params):
        return self.sign_request("GET", '/api/v2/mix/position/history-position', params)

    # Mix Market API methods
    def mix_contracts(self, params):
        return self.public_request("GET", '/api/v2/mix/market/contracts', params)

    def mix_orderbook(self, params):
        return self.public_request("GET", '/api/v2/mix/market/merge-depth', params)

    def mix_tickers(self, params):
        return self.public_request("GET", '/api/v2/mix/market/tickers', params)
    
    def mix_ticker(self, params):
        return self.public_request("GET", '/api/v2/mix/market/ticker', params)

    def mix_fills(self, params):
        return self.public_request("GET", '/api/v2/mix/market/fills', params)

    def mix_candles(self, params):
        return self.public_request("GET", '/api/v2/mix/market/candles', params)
    
    def mix_next_funding_time(self, params):
        return self.public_request("GET", '/api/v2/mix/market/funding-time', params)
    
    def mix_funding_rate(self, params):
        return self.public_request("GET", '/api/v2/mix/market/current-fund-rate', params)

  