import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode

import pyureq

class GopaxSpotApi:
    MAINNET_URL = "https://api.gopax.co.kr"
    TESTNET_URL = "https://api.gopax.co.kr"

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
        
        response=self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        """Make authenticated API request"""
        url = self.base_url + path
        nonce = str(int(time.time() * 1000))
        
        # Construct the payload string
        payload = method + path + nonce
        
        # Add JSON body if applicable for POST requests
        if method == 'POST' and params:
            import json
            payload += json.dumps(params)
        
        # Compute HMAC-SHA512 signature
        signature = hmac.new(
            self.api_secret.encode(),
            payload.encode(),
            hashlib.sha512
        ).hexdigest()
        
        headers = {
            'API-KEY': self.api_key,
            'Signature': signature,
            'Nonce': nonce,
            'Content-Type': 'application/json'
        }
        
        if method == 'GET':
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, json=params, timeout=self.timeout, proxies=self.proxies)
        
        return response.json()

    # Market Data endpoints
    def get_trading_pairs(self):
        """Get all available trading pairs"""
        return self.public_request('GET', '/trading-pairs')
    
    def get_orderbook(self, trading_pair, level=None):
        """Get order book for a specific trading pair"""
        params = {}
        if level:
            params['level'] = level
        return self.public_request('GET', f'/trading-pairs/{trading_pair}/book', params)
    
    def get_trades(self, trading_pair, limit=None):
        """Get recent trades for a trading pair"""
        params = {}
        if limit:
            params['limit'] = limit
        return self.public_request('GET', f'/trading-pairs/{trading_pair}/trades', params)
    
    def get_ticker_24h(self, trading_pair):
        """Get 24-hour trading statistics for a trading pair"""
        return self.public_request('GET', f'/trading-pairs/{trading_pair}/stats')

    # Account endpoints
    def get_balances(self):
        """Get account balances"""
        return self.sign_request('GET', '/balances')
    
    def get_transactions(self, params=None):
        """Get deposit & withdrawal history"""
        return self.sign_request('GET', '/transactions', params)

    # Trading endpoints
    def create_order(self, params):
        """Place a new order"""
        return self.sign_request('POST', '/orders', params)
    
    def cancel_order(self, order_id):
        """Cancel an order"""
        return self.sign_request('DELETE', f'/orders/{order_id}')
    
    def get_order_history(self, params=None):
        """Get order history"""
        return self.sign_request('GET', '/orders', params)

    # Wallet endpoints
    def get_deposit_address(self, asset):
        """Get deposit address for an asset"""
        return self.sign_request('GET', f'/assets/{asset}/address')
    
    def withdraw(self, params):
        """Withdraw funds"""
        return self.sign_request('POST', '/withdrawals', params)

    # Batch operations
    def batch_orders(self, params):
        """Place multiple orders in a batch"""
        return self.sign_request('POST', '/batch-orders', params)
    
    def batch_cancel_orders(self, order_ids):
        """Cancel multiple orders in a batch"""
        return self.sign_request('DELETE', '/batch-orders', order_ids) 