import base64
from datetime import datetime
import time
import hmac
import hashlib
import requests
import json

import sys
import os
# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 

class OkxSpotApi:
    MAINNET_URL = "https://www.okx.com"
    TESTNET_URL = "https://www.okx.com"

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
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()

    def _get_timestamp(self):
        now = datetime.utcnow()
        t = now.isoformat("T", "milliseconds")
        return t + "Z"
    def _generate_signature(self, timestamp, method, path, body=None):
        # Create the prehash string
        if method == 'GET':
            payload = f"{timestamp}{method}{path}"
        else:
            payload = f"{timestamp}{method}{path}{body if body else ''}"
        
        # Sign using HMAC-SHA256 and encode with Base64 (this was missing in your original code)
        signature = base64.b64encode(
            hmac.new(
                self.api_secret.encode(),
                payload.encode(),
                hashlib.sha256
            ).digest()
        ).decode()
        
        return signature

    def sign_request(self, method, path, params=None):
        timestamp = self._get_timestamp()
        
        # For GET requests, add the params to the path for signature calculation
        request_path = path
        if method == 'GET' and params:
            # Convert params dict to query string format
            query_string = '?'
            for key, value in params.items():
                if value != '':
                    query_string += f"{key}={value}&"
            query_string = query_string[:-1]  # Remove the trailing '&'
            request_path = path + query_string
        
        # Create body for POST requests
        body = ''
        if method == 'POST' and params:
            body = json.dumps(params)
        
        # Generate signature
        signature = self._generate_signature(timestamp, method, request_path, body)
        
        # Create headers
        headers = {
            'OK-ACCESS-KEY': self.api_key,
            'OK-ACCESS-SIGN': signature,
            'OK-ACCESS-TIMESTAMP': timestamp,
            'OK-ACCESS-PASSPHRASE': self.passphrase,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        # Make the request
        url = self.base_url + path
        response = None
        
        if method == 'GET':
            response = self.session.get(url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        elif method == 'POST':
            response = self.session.post(url, headers=headers, data=body, timeout=self.timeout, proxies=self.proxies)
        
        # if not str(response.status_code).startswith('2'):
        #     raise Exception(f"API request failed: {response.text}")
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # Market Data endpoints
    def get_tickers(self, params=None):
        return self.public_request('GET', '/api/v5/market/tickers', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v5/market/books', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v5/market/trades', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v5/market/candles', params)

    def get_instruments(self, params=None):
        return self.public_request('GET', '/api/v5/public/instruments', params)

    # Trading endpoints

    def batch_place_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/batch-orders', params)

    def create_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/order', params)
    
    def cancel_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/cancel-order', params)
    
    def batch_cancel_order(self, params):
        return self.sign_request('POST', '/api/v5/trade/cancel-batch-orders', params)


    def get_order(self, params):
        return self.sign_request('GET', '/api/v5/trade/order', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/api/v5/trade/orders-pending', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/api/v5/trade/orders-history-archive', params)
    
    # Account endpoints
    def get_account_balance(self, params=None):
        return self.sign_request('GET', '/api/v5/account/balance', params)
    
    def get_positions(self, params=None):
        return self.sign_request('GET', '/api/v5/account/positions', params)
    
    def get_bills(self, params=None):
        return self.sign_request('GET', '/api/v5/account/bills', params)

    # Funding endpoints
    def get_deposit_address(self, params):
        return self.sign_request('GET', '/api/v5/asset/deposit-address', params)
    
    def get_withdrawal_history(self, params=None):
        return self.sign_request('GET', '/api/v5/asset/withdrawal-history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/api/v5/asset/withdrawal', params)
    
    def get_currencies(self, params):
        return self.sign_request('GET', '/api/v5/asset/currencies', params)