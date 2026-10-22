import json
import orjson
import time
import hmac
import hashlib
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

class CoinexSpotApi:
    MAINNET_URL = "https://api.coinex.com"
    TESTNET_URL = "https://api.coinex.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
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
   

    def sign_request(self, method, path, params=None, data=None):
        """
        Sign requests for CoinEx API according to their authentication process.
        
        Args:
            method (str): HTTP method (GET, POST, etc.)
            path (str): API endpoint path
            params (dict, optional): Query parameters for GET requests
            data (dict, optional): JSON body for POST requests
        
        Returns:
            dict: JSON response from the API
        """
        # Ensure method is uppercase
        method = method.upper()
        timestamp = str(int(time.time() * 1000))
        
        # Build request path with query string if params exist
        request_path = path
        if params and method in ['GET', 'DELETE']:
            query_string = urlencode(params)
            request_path = f"{path}?{query_string}"
        
        # Build the string to sign according to CoinEx requirements
        if method in ['GET', 'DELETE'] or not data:
            # No body for GET/DELETE or if data is None
            prepared_str = method + request_path + timestamp
            request_body = None
        else:
            # Include body for POST/PUT - ensure consistent JSON serialization
            if isinstance(data, dict):
                # Use consistent JSON serialization with sorted keys and no spaces
                body_str = orjson.dumps(data, option=orjson.OPT_SORT_KEYS).decode('utf-8')
            else:
                body_str = data
            prepared_str = method + request_path + body_str + timestamp
            request_body = body_str
        
        # Generate signature using HMAC-SHA256
        signature = hmac.new(
            bytes(self.api_secret, 'latin-1'),
            msg=bytes(prepared_str, 'latin-1'),
            digestmod=hashlib.sha256
        ).hexdigest().lower()
        
        # Prepare headers according to CoinEx requirements
        headers = {
            'X-COINEX-KEY': self.api_key,
            'X-COINEX-SIGN': signature,
            'X-COINEX-TIMESTAMP': timestamp,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        # Build URL
        url = self.base_url + path
        
        # Make the request
        if method in ['GET', 'DELETE']:
            response = self.session.request(
                method, 
                url, 
                headers=headers, 
                params=params, 
                timeout=self.timeout, 
                proxies=self.proxies,
            )
        else:
            # Use the exact JSON string used in signature calculation
            response = self.session.request(
                method, 
                url, 
                headers=headers, 
                data=request_body,  # Use data instead of json
                timeout=self.timeout, 
                proxies=self.proxies,
            )
        
        return response.json()

    # Market Data endpoints
    def get_market_info(self, market=None):
        params = {'market': market} if market else None
        return self.public_request('GET', '/v2/spot/market', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/v2/spot/ticker', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/v2/spot/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/v2/spot/deals', params)
    
    def get_klines(self, params):
        return self.public_request('GET', '/v2/spot/kline', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/v2/spot/order', data=params)
    
    def batch_place_orders(self, params):
        return self.sign_request('POST', '/v2/spot/batch-order', data=params)
    
    def cancel_order(self, params):
        return self.sign_request('POST', '/v2/spot/cancel-order', data=params)
    
    def batch_cancel_orders(self, params):
        return self.sign_request('POST', '/v2/spot/cancel-batch-order', data=params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/v2/spot/order', params)
    
    def get_open_orders(self, params):
        return self.sign_request('GET', '/v2/spot/pending-order', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/v2/spot/orders/history', params)

    def get_finish_order(self,params):
        return self.sign_request('GET', '/v2/spot/finished-order', params)
    # Account endpoints
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/v2/assets/spot/balance', params)
    
    def get_deposit_address(self, params):
        return self.sign_request('GET', '/v2/spot/deposit/address', params)
    
    def get_deposit_history(self, params):
        return self.sign_request('GET', '/v2/spot/deposit/history', params)
    
    def get_withdrawal_history(self, params):
        return self.sign_request('GET', '/v2/spot/withdraw/history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/v2/spot/withdraw', params)
    
    def get_currencies(self,params):
        return self.public_request('GET', '/v2/assets/all-deposit-withdraw-config', params)
