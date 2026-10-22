import time
import hmac
import hashlib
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

class ProbitSpotApi:
    MAINNET_URL = "https://api.probit.com"
    TESTNET_URL = "https://api.probit.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        

        self.session = pyureq.Session()
        self.access_token = None
        self.token_expiry = 0

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()
    def get_access_token(self):
        """Get OAuth 2.0 access token"""
        import base64
        import time
        
        # Check if token is still valid
        if self.access_token and time.time() < self.token_expiry:
            return self.access_token
        
        url = 'https://accounts.probit.com/token'
        credentials = f"{self.api_key}:{self.api_secret}"
        encoded_credentials = base64.b64encode(credentials.encode()).decode()
        
        headers = {
            'Authorization': f'Basic {encoded_credentials}',
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        payload = {'grant_type': 'client_credentials'}
        
        response = self.scraping.post(url, json=payload, headers=headers, 
                                      timeout=self.timeout, proxies=self.proxies)
        data = response.json()
        
        self.access_token = data['access_token']
        self.token_expiry = time.time() + data.get('expires_in', 3600) - 60  # Refresh 1 min early
        
        return self.access_token
    
    def sign_request(self, method, path, params=None):
        """Make authenticated request using OAuth Bearer token"""
        params = params or {}
        
        # Get valid access token
        token = self.get_access_token()
        
        headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        url = self.base_url + path
        
        if method == 'GET':
            response = self.session.request(method, url, params=params,
                                            headers=headers, timeout=self.timeout,
                                            proxies=self.proxies)
        else:
            response = self.session.request(method, url, json=params,
                                            headers=headers, timeout=self.timeout,
                                            proxies=self.proxies)
        
        return response.json()

    # Market Data endpoints
    def get_markets(self, params=None):
        return self.public_request('GET', '/api/exchange/v1/market', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/api/exchange/v1/ticker', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/api/exchange/v1/order_book', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/exchange/v1/trade', params)
    
    def get_candles(self, params):
        return self.public_request('GET', '/api/exchange/v1/candle', params)
    
    def get_currencies(self, params):
        return self.public_request('GET', '/api/exchange/v1/currency', params)

    

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/exchange/v1/new_order', params)
    
    def batch_orders(self, params):
        return self.sign_request('POST', '/api/exchange/v1/batch_orders', params)
    
    def cancel_order(self, params=None):

        return self.sign_request('POST', f'/api/exchange/v1/cancel_order', params)
    
    def cancel_orders(self, params):
        return self.sign_request('DELETE', '/api/exchange/v1/batch_orders', params)
    
    def get_order(self, order_id, params=None):
        return self.sign_request('GET', f'/api/exchange/v1/orders/{order_id}', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/api/exchange/v1/open_order', params)

    # Account endpoints
    def get_account_balances(self, params=None):
        return self.sign_request('GET', '/api/exchange/v1/balance', params)
    
    def get_account_activity(self, params=None):
        return self.sign_request('GET', '/api/exchange/v1/account_activity', params)

    # Wallet endpoints
    def get_deposit_address(self, params=None):
        params = params or {}
        return self.sign_request('GET', '/api/exchange/v1/deposit_address', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/api/exchange/v1/withdraw', params)