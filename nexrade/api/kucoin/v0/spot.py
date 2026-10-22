import json
import orjson
import time
import hmac
import hashlib
import base64
# import requests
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

class KuCoinApi:
    MAINNET_URL = "https://api.kucoin.com"
    TESTNET_URL = "https://api-sandbox.kucoin.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header= None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        

        self.session = pyureq.Session()

        
    def public_request(self, method, path, params=None):
        """Make a public request using the scraping client"""
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        if params and method == 'GET':
            url += '?' + urlencode(params)
            response = self.scraping.request(method, url, headers=headers,timeout=self.timeout)
            return response.json()
        else:
            response = self.scraping.request(method, url, headers=headers, json=params,timeout=self.timeout)
            return response.json()
        # else:

        # return response.json()

    def sign_request(self, method, path, params=None):
        """Make a signed private request"""
        timestamp = str(int(time.time() * 1000))
        
        url = self.base_url + path
        
        if params and method == 'GET':
            query_string = urlencode(params)
            url = url + '?' + query_string
            str_to_sign = timestamp + method + path + '?' + query_string
            request_body = None
        else:
            # For POST/PUT/DELETE requests, ensure consistent JSON serialization
            if params:
                # Use consistent JSON serialization with sorted keys and no spaces
                json_params = orjson.dumps(params, option=orjson.OPT_SORT_KEYS).decode('utf-8')
                str_to_sign = timestamp + method + path + json_params
                request_body = json_params
            else:
                str_to_sign = timestamp + method + path
                request_body = None
            
        signature = base64.b64encode(
            hmac.new(
                self.api_secret.encode('utf-8'),
                str_to_sign.encode('utf-8'),
                hashlib.sha256
            ).digest()
        ).decode()
        
        passphrase = base64.b64encode(
            hmac.new(
                self.api_secret.encode('utf-8'),
                self.passphrase.encode('utf-8'),
                hashlib.sha256
            ).digest()
        ).decode()
        
        headers = {
            'KC-API-KEY': self.api_key,
            'KC-API-SIGN': signature,
            'KC-API-TIMESTAMP': timestamp,
            'KC-API-PASSPHRASE': passphrase,
            'KC-API-KEY-VERSION': '2',
            'Content-Type': 'application/json'
        }
        
        if method == 'GET':
            response = self.session.get(
                url, 
                headers=headers, 
                timeout=self.timeout, 
                proxies=self.proxies
            )
        else:
            # Send the exact JSON string used in signature calculation
            response = self.session.request(
                method, 
                url, 
                headers=headers, 
                data=request_body,  # Use data instead of json
                timeout=self.timeout, 
                proxies=self.proxies
            )
        
        return response.json()
    # Market Data endpoints
    def get_symbols(self):
        return self.public_request('GET', '/api/v1/symbols')
        
    def get_tickers(self):
        return self.public_request('GET', '/api/v1/market/allTickers')
    
    def get_orderbook(self, params):
        return self.public_request('GET', f'/api/v1/market/orderbook/level2_{params.get("depth", "100")}', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v1/market/histories', params)
    
    def get_klines(self, params):
        return self.public_request('GET', '/api/v1/market/candles', params)

    def get_currencies(self, params):
        return self.public_request('GET', '/api/v3/currencies', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/v1/orders', params)
    
    def batch_create_order(self, params):
        return self.sign_request('POST', '/api/v1/orders/multi', params)
    
    def cancel_order(self, order_id):
        return self.sign_request('DELETE', f'/api/v1/orders/{order_id}')
    
    def cancel_all_orders(self, params=None):
        return self.sign_request('DELETE', '/api/v1/orders', params)
    
    def get_orders(self, params):
        return self.sign_request('GET', '/api/v1/orders', params)
    
    def get_order(self, order_id):
        return self.sign_request('GET', f'/api/v1/orders/{order_id}')
    
    def get_fills(self, params):
        return self.sign_request('GET', '/api/v1/fills', params)

    # Account endpoints
    def spot_transfer(self,params):
        return self.sign_request('POST', '/api/v3/accounts/universal-transfer',params)

    def get_account_info(self,params):
        return self.sign_request('GET', '/api/v1/accounts',params)
    
    def get_account_balance(self, account_id):
        return self.sign_request('GET', f'/api/v1/accounts/{account_id}')
    
    def get_deposit_address(self, currency):
        return self.sign_request('GET', f'/api/v1/deposit-addresses', {'currency': currency})
    
    def get_withdrawals(self, params):
        return self.sign_request('GET', '/api/v1/withdrawals', params)
    
    def get_deposits(self, params):
        return self.sign_request('GET', '/api/v1/deposits', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/api/v1/withdrawals', params)