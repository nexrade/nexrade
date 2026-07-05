import threading
import time
import hmac
import hashlib
import requests
import base64
from urllib.parse import urlencode
import random
import sys
import os

# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 

class CryptocomSpotApi:
    MAINNET_URL = "https://api.crypto.com/exchange"
    TESTNET_URL = "https://api.crypto.com/exchange"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header= None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.last_text= None
        

        self.session = pyureq.Session()


        self._nonce_lock = threading.Lock()
        self._last_nonce = 0
    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    
    def params_to_str(self, obj, level=0):
        """Convert params dict to sorted string"""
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

    def sign_request(self, method, path, params=None):
        """
        Crypto.com Exchange REST API authentication
        Send everything as JSON body, similar to WebSocket format
        """
        # Generate request ID and nonce
        request_id = random.randint(1, 9223372036854775807)
        nonce = int(time.time() * 1000) + 100
        
        # Extract method name from path
        # /v1/private/user-balance -> private/user-balance
        method_name = path.replace('/v1/', '').replace('/exchange/v1/', '')
        
        # Build request body
        request_body = {
            "id": request_id,
            "method": method_name,
            "api_key": self.api_key,
            "params": params if params else {},
            "nonce": nonce
        }
        
        # Generate param string
        param_str = self.params_to_str(request_body["params"])
        
        # Signature payload: method + id + api_key + param_str + nonce
        sig_payload = (
            request_body["method"] + 
            str(request_body["id"]) + 
            request_body["api_key"] + 
            param_str + 
            str(request_body["nonce"])
        )
        
        # Generate HMAC SHA256 signature as HEX string
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            sig_payload.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        
        # Add signature to request body
        request_body["sig"] = signature
        
        # Make the request - POST with JSON body
        url = self.base_url + path
        headers = {'Content-Type': 'application/json'}
        
        response = self.session.post(
            url,
            json=request_body,
            headers=headers,
            timeout=self.timeout,
            proxies=self.proxies,
        )
        
        if self.save_header:
            self.header = dict(response.headers)
        data = {'msg': 'failed'} 
        try:
            data = response.json()
        except :
            if self.save_header:
                self.last_text = response.text
        return data

    # Helper function to convert params to string (from documentation)


    # Market Data endpoints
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

    # Account endpoints
    def get_user_balance(self, params=None):
        return self.sign_request('POST', '/v1/private/user-balance', params or {})
    
    def get_account_trades(self, params):
        return self.sign_request('POST', '/v1/private/get-trades', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/v1/private/create-order', params)
    
    def batch_orders(self, params):
        return self.sign_request('POST', '/v1/private/advanced/create-oto', params)
    
    def cancel_order(self, params):
        return self.sign_request('POST', '/v1/private/cancel-order', params)
    
    def cancel_all_orders(self, params=None):
        return self.sign_request('POST', '/v1/private/cancel-all-orders', params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/v1/private/get-order-detail', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/v1/private/get-open-orders', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/v1/private/get-order-history', params)

    # Wallet endpoints
    def get_deposit_address(self, params):
        return self.sign_request('GET', '/v1/private/get-deposit-address', params)
    
    def get_currency_networks(self, params):
        return self.sign_request('POST', '/v1/private/get-currency-networks', params)
    

    def get_withdrawal_history(self, params):
        return self.sign_request('GET', '/v1/private/get-withdrawal-history', params)
    
    def get_deposit_history(self, params):
        return self.sign_request('GET', '/v1/private/get-deposit-history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/v1/private/withdraw', params)