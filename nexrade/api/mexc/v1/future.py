import hmac
from typing import Dict, Optional
import requests
import json
import time
import hashlib
from urllib.parse import urlencode

import urllib

class MexcFutureApi:
    MAINNET_URL = "https://api.mexc.com/api/v1"
    TESTNET_URL = "https://api.mexc.com/api/v1"  # MEXC has no public testnet

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=10 , scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
    def public_request(self, method, path, params=None):
        if method == 'GET':
            return self.scraping.get(self.base_url + path, params=params, timeout=self.timeout, proxies=self.proxies).json()
        elif method == 'POST':
            return self.scraping.post(self.base_url + path, data=json.dumps(params), timeout=self.timeout, proxies=self.proxies).json()
        else:
            raise ValueError('Invalid method')

    def get_market_trades(self, params=None):
        """Public recent trades for a futures contract.
        The exchange requires the symbol embedded in the path; the same
        key is consumed from `params` and removed from the query string.
        params: {'symbol': 'BTC_USDT', 'limit': 50}
        """
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        if not symbol:
            raise ValueError('get_market_trades requires a "symbol" param')
        return self.public_request('GET', f'/contract/deals/{symbol}', params)
    def sign_request(self,method: str, endpoint: str, data) -> Dict:
        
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
                response = requests.request(method, full_url, headers=headers, params=data,timeout=self.timeout)
            else:  # POST
                response = requests.request(method, full_url, headers=headers, json=data,timeout=self.timeout)
            # response.raise_for_status()  # Raise an exception for bad status codes
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f"An error occurred: {e}")
            return None

    def ticker(self, params=None):

        return self.public_request('GET', f'/contract/ticker', params)

    def risk_reverse(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/risk_reverse/{symbol}', params)

    def risk_reverse_history(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.public_request('GET', f'/contract/risk_reverse/history', {'symbol':symbol,'page_num': page_num, 'page_size': page_size, **params})

    def funding_rate_history(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.public_request('GET', f'/contract/funding_rate/history', {'symbol':symbol,'page_num': page_num, 'page_size': page_size, **params})

    def assets(self, params=None):
        return self.sign_request('GET', '/private/account/assets', params)

    def asset_by_currency(self, params=None):
        if 'currency' in params:
            currency = params.pop('currency', None)
        return self.sign_request('GET', f'/private/account/asset/{currency}', params)

    def transfer_record(self, params=None):
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.sign_request('GET', '/private/account/transfer_record', {'page_num': page_num, 'page_size': page_size, **params})

    def history_positions(self, params=None):
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.sign_request('GET', '/private/position/list/history_positions', {'page_num': page_num, 'page_size': page_size, **params})

    def open_orders(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.sign_request('GET', f'/private/order/list/open_orders/{symbol}', {'page_num': page_num, 'page_size': page_size, **params})
    
    def create_order(self, params=None):
        return self.sign_request('POST', '/private/order/create', params)

    def cancel_order(self, params=None):
        if 'order_id' in params:
            order_id = params.pop('order_id', None)
        return self.sign_request('POST', f'/private/order/cancel', params)

    def cancel_all_orders(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        return self.sign_request('POST', f'/private/order/cancel_all/{symbol}', params)

    def get_order(self, params=None):
        if 'order_id' in params:
            order_id = params.pop('order_id', None)
        return self.sign_request('GET', f'/private/order/get/{order_id}', params)
    
    def mix_orderbook(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/depth/{symbol}', params)

    def get_kline(self, params=None):
        if 'symbol' in params:
            order_id = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/kline/{order_id}', params)

    def get_order_list(self, params=None):
        if 'symbol' in params:
            symbol = params.pop('symbol', None)
        if 'page_num' in params:
            page_num = params.pop('page_num', None)
        if 'page_size' in params:
            page_size = params.pop('page_size', None)
        return self.sign_request('GET', f'/private/order/list/order_deals', {'symbol':symbol,'page_num': page_num, 'page_size': page_size, **params})
