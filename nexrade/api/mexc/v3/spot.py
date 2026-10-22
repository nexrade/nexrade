import json
import time
import hmac
import hashlib
# import requests
import requests
from urllib.parse import urlencode
import urllib



import sys
import os

# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 


class MexcSpotApi:
    MAINNET_URL = "https://api.mexc.com"
    TESTNET_URL = "https://api.mexc.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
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
      
    def close(self):
        """Close the session when done"""
        self.session.close()
        
    def sign_request(self, method, path, params=None):
        timestamp = str(int(time.time() * 1000))
        params = params or {}
        
        # Add timestamp and recvWindow to params
        params['timestamp'] = timestamp
        params['recvWindow'] = 15000
        
        # Create the query string for signature calculation
        query_string = urlencode(params)
        
        # Generate signature
        signature = hmac.new(
            self.api_secret.encode(),
            query_string.encode(),
            hashlib.sha256
        ).hexdigest()
        
        # Add signature to params
        params['signature'] = signature
        
        headers = {
            'X-MEXC-APIKEY': self.api_key
        }

        
        url = self.base_url + path
        if method == 'GET' or method == 'DELETE':
            # For GET and DELETE, all params in query string
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:  # POST
            # For POST to /api/v3/order, all params go in query string (not JSON body)
            # if path == '/api/v3/order':

            headers['Content-Type'] = 'application/json'
            response = self.session.post(url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
            # else:
            #     # For other POST endpoints, follow the general approach
            #     headers['Content-Type'] = 'application/json'
            #     response = requests.post(url, headers=headers, json=params, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()
    def sign_request_batch(self, method, path, params=None):
        """
        Special signing function for batch orders
        
        Args:
            orders: List of order dictionaries or JSON string
        """
        timestamp = str(int(time.time() * 1000))
        
        # Convert orders to a JSON string if it's not already
        # if not isinstance(params, str):
        #     batch_orders = json.dumps(params)
        # else:
        #     batch_orders = params
        
        # Create params with batchOrders as a string
        params['timestamp'] = timestamp
        params['recvWindow'] = 5000
        # params = {
        #     'timestamp': timestamp,
        #     'recvWindow': 5000
        # }
        
        # For batch orders, URL encode each parameter value
        query_str = "&".join([f"{key}={urllib.parse.quote(str(value))}" for key, value in params.items()])
        
        # Generate signature
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            query_str.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        
        # Add signature to params
        params['signature'] = signature
        
        headers = {
            'X-MEXC-APIKEY': self.api_key,
            'Content-Type': 'application/json'
        }
        
        url = self.base_url + path
        response = self.session.request(method, url, params=params, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()
    # Market Data endpoints
    def get_exchange_info(self, params=None):
        return self.public_request('GET', '/api/v3/exchangeInfo', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v3/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v3/trades', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v3/klines', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/api/v3/ticker/24hr', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/v3/order', params)
    
    def batch_orders(self, params):
        return self.sign_request_batch('POST', '/api/v3/batchOrders', params)
    
    def cancel_order(self, params):
        return self.sign_request('DELETE', '/api/v3/order', params)
    
    def cancel_all_orders(self, params):
        return self.sign_request('DELETE', '/api/v3/openOrders', params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/api/v3/order', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/api/v3/openOrders', params)
    
    def get_all_orders(self, params):
        return self.sign_request('GET', '/api/v3/allOrders', params)

    # Account endpoints
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/api/v3/account', params)
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/api/v3/myTrades', params)

    # Wallet endpoints  
    def get_deposit_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/deposit/hisrec', params)
    
    def get_withdraw_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/withdraw/history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/sapi/v1/capital/withdraw/apply', params)
    
    def get_currencies(self, params):
        return self.sign_request('GET', '/api/v3/capital/config/getall', params)