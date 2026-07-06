import time
import hmac
import hashlib
import requests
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

class BitrueSpotApi:
    MAINNET_URL = "https://openapi.bitrue.com"
    TESTNET_URL = "https://openapi.bitrue.com"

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


    def _get_timestamp(self):
        """Get current timestamp in milliseconds"""
        return str(int(time.time() * 1000))

    def _generate_signature(self, query_string):
        """Generate HMAC SHA256 signature"""
        return hmac.new(
            self.api_secret.encode('utf-8'),
            query_string.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()


    def public_request(self, method, path, params=None):
        """Make public request using scraping parameter"""
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()


    def create_sign(self, req_time, sign_params=None):
        """Generate signature using latin-1 encoding"""
        if sign_params:
            # URL encode the parameters
            sign_params = urlencode(sign_params)
            to_sign = sign_params
        else:
            to_sign = "timestamp={}".format(req_time)
            
        # Create signature using latin-1 encoding for both key and message
        sign = hmac.new(
            self.api_secret.encode('latin-1'), 
            to_sign.encode('latin-1'), 
            hashlib.sha256
        ).hexdigest()
        
        return sign
    
    def _get_server_time(self):
        """Get current timestamp in milliseconds"""
        return int(time.time() * 1000)

    def sign_request(self, method, url, params=None):
        """Make a signed request to the Bitrue API"""
        # Construct full URL
        url = '{}{}'.format(self.base_url, url)
        
        # Get timestamp
        req_time = self._get_server_time()
        
        # Prepare parameters with timestamp
        temp_params = {}
        temp_params['timestamp'] = req_time
        
        # Prepare headers
        headers = {
            'X-MBX-APIKEY': self.api_key,
        }
        
        # Add additional parameters if provided
        if params:
            temp_params.update(params)
            
        # Generate signature
        temp_params['signature'] = self.create_sign(req_time=req_time, sign_params=temp_params)
        
        # Initialize body
        body = None
        
        # Handle POST/PUT differently from GET/DELETE
        if not (method == 'GET' or method == 'DELETE'):
            # Set content type headers for form data
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            headers['User-Agent'] = 'python-requests/2.28.2'
            headers['Accept-Encoding'] = 'gzip, deflate'
            headers['Accept'] = '*/*'
            headers['Connection'] = 'keep-alive'
            
            # Create form data body
            body = '&'.join([key + '=' + str(temp_params[key]) for key in temp_params])
            body = body.encode()
            
            # Clear URL parameters since they're now in the body
            temp_params = {}
        
        # Make the request
        response = self.session.request(
            method, 
            url, 
            params=temp_params,
            data=body, 
            headers=headers,
            timeout=self.timeout
        )
        if self.save_header:
            self.header = dict(response.headers)
        # Return the parsed JSON. If parsing fails, surface the error to the
        # caller instead of silently calling response.json() twice (the
        # original bare except / re-call masked real decode errors).
        return response.json()
    # Market Data endpoints
    def get_exchange_info(self):
        return self.public_request('GET', '/api/v1/exchangeInfo')

    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v1/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v1/trades', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v1/market/kline', params)
    
    def get_ticker_24hr(self, params=None):
        return self.public_request('GET', '/api/v1/ticker/24hr', params)
    
    def get_ticker_price(self, params=None):
        return self.public_request('GET', '/api/v1/ticker/price', params)
    
    def get_ticker_book(self, params=None):
        return self.public_request('GET', '/api/v1/ticker/bookTicker', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/v1/order', params)
    
    def cancel_order(self, params):
        return self.sign_request('DELETE', '/api/v1/order', params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/api/v1/order', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/api/v1/openOrders', params)
    
    def get_all_orders(self, params):
        return self.sign_request('GET', '/api/v1/allOrders', params)

    # Account endpoints
    def get_account_info(self):
        return self.sign_request('GET', '/api/v1/account')
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/api/v2/myTrades', params)
    
   # Wallet endpoints
    def get_deposit_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/deposit/hisrec', params)
    
    def get_withdraw_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/withdraw/history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/sapi/v1/capital/withdraw/apply', params)