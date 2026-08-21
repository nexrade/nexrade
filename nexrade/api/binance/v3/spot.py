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

class BinanceSpotApi:
    MAINNET_URL = "https://api.binance.com"
    TESTNET_URL = "https://testnet.binance.vision"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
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

    def sign_request(self, method, path, params=None):
        timestamp = int(time.time() * 1000)
        params = params or {}
        params['timestamp'] = timestamp
        
        query_string = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode(),
            query_string.encode(),
            hashlib.sha256
        ).hexdigest()
        
        params['signature'] = signature
        headers = {
            'X-MBX-APIKEY': self.api_key,
            'Content-Type': 'application/x-www-form-urlencoded'
        }
        
        url = self.base_url + path
        if method == 'GET':
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, data=params, timeout=self.timeout, proxies=self.proxies)
        return response.json()

    # Market Data endpoints
    def get_exchange_info(self):
        return self.public_request('GET', '/api/v3/exchangeInfo')
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v3/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v3/trades', params)
    
    def get_historical_trades(self, params):
        return self.public_request('GET', '/api/v3/historicalTrades', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v3/klines', params)
    
    def get_ticker_24h(self, params=None):
        return self.public_request('GET', '/api/v3/ticker/24hr', params)
    
    def get_ticker_price(self, params=None):
        return self.public_request('GET', '/api/v3/ticker/price', params)
    
    def get_ticker_book(self, params=None):
        return self.public_request('GET', '/api/v3/ticker/bookTicker', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/v3/order', params)
    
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
    def get_account_info(self):
        return self.sign_request('GET', '/api/v3/account')
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/api/v3/myTrades', params)

    # Wallet endpoints
    def get_deposit_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/deposit/hisrec', params)
    
    def get_withdraw_history(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/withdraw/history', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/sapi/v1/capital/withdraw/apply', params)

    def get_currencies(self, params=None):
        return self.sign_request('GET', '/sapi/v1/capital/config/getall', params)