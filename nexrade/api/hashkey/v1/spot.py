import time
import hmac
import hashlib
import json
import requests
from urllib.parse import urlencode

import pyureq
from typing import Dict, Any, Optional

class HashKeySpotApi:
    MAINNET_URL = "https://api.hashkey.com"
    TESTNET_URL = "https://api.hashkey.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method, path, params=None):
        """Make public API request"""
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None, data=None):
        """Make authenticated API request with HMAC SHA256 signature"""
        url = self.base_url + path
        timestamp = str(int(time.time() * 1000))
        
        # Create signature string
        query_string = ''
        if params:
            query_string = urlencode(sorted(params.items()))
            
        if method == 'GET':
            if query_string:
                signature_payload = f"{path}?{query_string}&timestamp={timestamp}"
            else:
                signature_payload = f"{path}?timestamp={timestamp}"
        else:
            if data:
                json_data = json.dumps(data)
                signature_payload = f"{path}?timestamp={timestamp}&{json_data}"
            else:
                signature_payload = f"{path}?timestamp={timestamp}"
        
        # Generate HMAC SHA256 signature
        signature = hmac.new(
            self.api_secret.encode(),
            signature_payload.encode(),
            hashlib.sha256
        ).hexdigest()
        
        # Add timestamp and signature to params
        if params is None:
            params = {}
        params['timestamp'] = timestamp
        params['signature'] = signature
        
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'X-HK-APIKEY': self.api_key
        }
        
        if method == 'GET':
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, json=data, params=params, timeout=self.timeout, proxies=self.proxies)
        
        return response.json()

    # Market Data endpoints
    def test_connectivity(self):
        return self.public_request('GET', '/api/v1/ping')
    
    def check_server_time(self):
        return self.public_request('GET', '/api/v1/time')
    
    def get_exchange_info(self, params=None):
        return self.public_request('GET', '/api/v1/exchangeInfo', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/quote/v1/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/quote/v1/trades', params)
    
    def get_historical_trades(self, params):
        return self.public_request('GET', '/api/v1/historicalTrades', params)
    
    def get_klines(self, params):
        return self.public_request('GET', '/quote/v1/klines', params)
    
    def get_ticker_24h(self, params=None):
        return self.public_request('GET', '/quote/v1/ticker/24hr', params)
    
    def get_ticker_price(self, params=None):
        return self.public_request('GET', '/quote/v1/ticker/price', params)
    
    def get_ticker_book(self, params=None):
        return self.public_request('GET', '/quote/v1/ticker/price', params)

    # Account endpoints
    def get_account(self, params=None):
        return self.sign_request('GET', '/api/v1/account', params=params)
    
    def get_trades_history(self, params):
        return self.sign_request('GET', '/api/v1/account/trades', params=params)

    # Order endpoints
    # def create_test_order(self, params):
    #     return self.sign_request('POST', '/api/v1/order/test', data=params)
    
    def create_order(self, params):
        return self.sign_request('POST', '/api/v1.1/spot/order', data=params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/api/v1/spot/order', params=params)
    
    def cancel_order(self, params):
        return self.sign_request('DELETE', '/api/v1/spot/order', data=params)
    
    def cancel_orders(self, params):
        return self.sign_request('DELETE', '/api/v1/spot/cancelOrderByIds', data=params)
    
    def cancel_all_orders(self, params):
        return self.sign_request('DELETE', '/api/v1/spot/openOrders', data=params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('GET', '/api/v1/spot/openOrders', params=params)
    
    def get_all_orders(self, params):
        return self.sign_request('GET', '/api/v1/spot/tradeOrders', params=params)

    # Wallet endpoints
  
    def withdraw(self, params):
        return self.sign_request('POST', '/api/v1/account/withdraw', data=params)
    
    def get_deposit_history(self, params=None):
        return self.sign_request('GET', '/api/v1/account/deposit/address', params=params)
    
    def get_withdraw_history(self, params=None):
        return self.sign_request('GET', '/api/v1/account/withdrawOrders', params=params) 