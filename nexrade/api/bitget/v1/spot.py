import json
import time
import requests
import hmac
import base64
import datetime
from hashlib import sha256
from urllib.parse import urlencode

import pyureq

class BitgetSpotApi:
    MAINNET_URL = "https://api.bitget.com"
    TESTNET_URL = "https://api.bitget.com"

    def __init__(self, api_key, api_secret, passphrase, timeout=20, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.passphrase = passphrase
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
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
            response = self.session.get(url, headers=header,timeout=self.timeout)
        elif method == "POST":
            response = self.session.post(url, data=body, headers=header,timeout=self.timeout)
        elif method == "DELETE":
            response = self.session.delete(url, headers=header,timeout=self.timeout)

        return response.json()
 

    def _request_without_params(self, method, request_path):
        return self._request(method, request_path, {})
    
    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
        }
        response = requests.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()

    def sign_request(self, method, request_path, params):
        return self._request(method, request_path, params)



    def spot_place_order(self, params):
        return self.sign_request("POST", '/api/spot/v1/trade/orders', params)

    def spot_batch_orders(self, params):
        return self.sign_request("POST", '/api/spot/v1/trade/batch-orders', params)

    def spot_cancel_order(self, params):
        return self.sign_request("POST", '/api/spot/v1/trade/cancel-order', params)

    def spot_batch_cancel_order(self, params):
        return self.sign_request("POST", '/api/spot/v1/trade/cancel-batch-orders', params)

    def spot_open_orders(self, params):
        return self.sign_request("GET", '/api/spot/v1/trade/open-orders', params)

    def spot_history_orders(self, params):
        return self.sign_request("GET", '/api/spot/v1/trade/history', params)

    def spot_fills(self, params):
        return self.sign_request("GET", '/api/spot/v1/trade/fills', params)

    def spot_place_plan_order(self, params):
        return self.sign_request("POST", '/api/spot/v1/plan/placePlan', params)

    def spot_cancel_plan_order(self, params):
        return self.sign_request("POST", '/api/spot/v1/plan/cancelPlan', params)

    # Spot Account API methods
    def spot_account_assets(self, params):
        return self.sign_request("GET", '/api/spot/v1/account/assets-lite', params)

    def spot_account_bills(self, params):
        return self.sign_request("GET", '/api/spot/v1/account/bills', params)

    def spot_account_transfer_records(self, params):
        return self.sign_request("GET", '/api/spot/v1/account/transferRecords', params)

    # Spot Market API methods
    def spot_currencies(self, params):
        return self.public_request("GET", '/api/spot/v1/public/currencies', params)

    def spot_products(self, params):
        return self.public_request("GET", '/api/spot/v1/public/products', params)

    def spot_product(self, params):
        return self.public_request("GET", '/api/spot/v1/public/product', params)

    def spot_fills(self, params):
        return self.public_request("GET", '/api/spot/v1/market/fills', params)

    def spot_depth(self, params):
        return self.public_request("GET", '/api/spot/v1/market/depth', params)

    def spot_ticker(self, params):
        return self.public_request("GET", '/api/spot/v1/market/ticker', params)

    def spot_tickers(self, params):
        return self.public_request("GET", '/api/spot/v1/market/tickers', params)

    def spot_candles(self, params):
        return self.public_request("GET", '/api/spot/v1/market/candles', params)

    # Spot Wallet API methods
    def spot_transfer(self, params):
        return self.sign_request("POST", '/api/spot/v1/wallet/transfer', params)

    def spot_deposit_address(self, params):
        return self.sign_request("GET", '/api/spot/v1/wallet/deposit-address', params)

    def spot_withdrawal(self, params):
        return self.sign_request("POST", '/api/spot/v1/wallet/withdrawal', params)

    def spot_withdrawal_records(self, params):
        return self.sign_request("GET", '/api/spot/v1/wallet/withdrawal-list', params)

    def spot_deposit_records(self, params):
        return self.sign_request("GET", '/api/spot/v1/wallet/deposit-list', params)