from typing import Dict, Optional
import requests
import json
import time
import hmac
import hashlib
import base64

import urllib

import pyureq

class MexcSpotApi:
    MAINNET_URL = "https://api.mexc.com"
    TESTNET_URL = "https://api.mexc.com"

    def __init__(self, api_key, api_secret, timeout=20, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
        }
        response = requests.request(method, url, headers=headers, params=params, proxies=self.proxies, timeout=self.timeout)
        return response.json()

    def sign_request(self,method: str, endpoint: str, data) :
        
        def url_encode(s: str) -> str:
            return urllib.parse.quote(str(s), safe='').replace('+', '%20')

        def get_request_param_string(param: Optional[Dict] = None) -> str:
            if not param:
                return ""
            sorted_params = sorted(param.items())
            encoded_params = [f"{key}={url_encode(value)}" for key, value in sorted_params]
            return "&".join(encoded_params)

        def actual_signature(input_str: str, key: str) -> str:
            hmac_sha256 = hmac.new(key.encode('utf-8'), input_str.encode('utf-8'), hashlib.sha256)
            return hmac_sha256.hexdigest()

        req_time = str(int(time.time() * 1000))  # Current timestamp in milliseconds
        
        if method.upper() in ['GET', 'DELETE']:
            request_param = get_request_param_string(data)
        elif method.upper() == 'POST':
            request_param = json.dumps(data) if data else ""
        else:
            raise ValueError("Unsupported HTTP method")

        # Generate signature
        input_str = self.api_key + req_time + request_param
        signature = actual_signature(input_str, self.api_secret)
        
        # Prepare headers
        headers = {
            'ApiKey': self.api_key,
            'Request-Time': req_time,
            'Signature': signature,
            'Content-Type': 'application/json'
        }
        
        # Prepare URL
        full_url = f"{self.base_url
                      }{endpoint}"
        
        # Make the request
        try:
            if method.upper() in ['GET', 'DELETE']:
                # The signature covers the sorted, url-encoded query string,
                # so the URL is built by hand and sent verbatim.
                if data:
                    full_url = f"{full_url}?{request_param}"
                response = self.session.request(method, full_url, headers=headers, timeout=self.timeout)
            else:  # POST
                # ``data=`` a string sends the exact bytes that were signed.
                response = self.session.request(method, full_url, headers=headers, data=request_param, timeout=self.timeout)
            # response.raise_for_status()  # Raise an exception for bad status codes
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f"An error occurred: {e}")
            return None

    def ping(self, params=None):
        return self.public_request('GET', '/open/api/v2/common/ping', params)

    def time(self, params=None):
        return self.public_request('GET', '/open/api/v2/common/timestamp', params)

    def symbols(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/symbols', params)

    def servertime(self, params=None):
        return self.public_request('GET', '/open/api/v2/common/timestamp', params)

    def api_default_symbols(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/api_default_symbols', params)

    def ticker(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/ticker', params)

    def depth(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/depth', params)

    def deals(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/deals', params)

    def kline(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/kline', params)

    def coin_list(self, params=None):
        return self.public_request('GET', '/open/api/v2/market/coin/list', params)

    def account_info(self, params=None):
        return self.sign_request('GET', '/open/api/v2/account/info', params)

    def api_symbols(self, params=None):
        return self.sign_request('GET', '/open/api/v2/market/api_symbols', params)

    def account_transfer(self, params=None):
        return self.sign_request('POST', '/open/api/v2/asset/account/transfer', params)

    def subaccount(self, params=None):
        return self.sign_request('GET', '/open/api/v2/account/sub-account/list', params)

    def subaccount_record(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/account/transfer/record', params)

    def place_order(self, params=None):
        return self.sign_request('POST', '/open/api/v2/order/place', params)

    def cancel_order(self, params=None):
        return self.sign_request('DELETE', '/open/api/v2/order/cancel', params)

    def multi_place_order(self, params=None):
        return self.sign_request('POST', '/open/api/v2/order/place_batch', params)

    def get_open_order(self, params=None):
        return self.sign_request('GET', '/open/api/v2/order/open_orders', params)

    def get_all_orders(self, params=None):
        return self.sign_request('GET', '/open/api/v2/order/list', params)

    def query_order_by_id(self, params=None):
        return self.sign_request('GET', '/open/api/v2/order/query', params)

    def get_order_deal(self, params=None):
        return self.sign_request('GET', '/open/api/v2/order/deals', params)

    def query_order_deal_by_id(self, params=None):
        return self.sign_request('GET', '/open/api/v2/order/deal_detail', params)

    def cancel_by_symbol(self, params=None):
        return self.sign_request('DELETE', '/open/api/v2/order/cancel_by_symbol', params)

    def get_deposit_list(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/deposit/address/list', params)

    def get_deposit_record(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/deposit/list', params)

    def get_address_list(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/address/list', params)

    def get_withdraw_list(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/withdraw/list', params)

    def withdraw(self, params=None):
        return self.sign_request('POST', '/open/api/v2/asset/withdraw', params)

    def cancel_withdraw(self, params=None):
        return self.sign_request('DELETE', '/open/api/v2/asset/withdraw', params)

    def transfer(self, params=None):
        return self.sign_request('POST', '/open/api/v2/asset/internal/transfer', params)

    def get_transfer_record(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/internal/transfer/record', params)

    def get_avl_transfer(self, params=None):
        return self.sign_request('GET', '/open/api/v2/account/balance', params)

    def query_transfer_record_by_id(self, params=None):
        return self.sign_request('GET', '/open/api/v2/asset/internal/transfer/info', params)