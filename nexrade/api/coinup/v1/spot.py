import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode

import pyureq

class CoinUpSpotApi:
    MAINNET_URL = "https://api.coinup.com"
    TESTNET_URL = "https://api.coinup.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL  # Replace with actual CoinUp API URL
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
        params = params or {}
        params['api_key'] = self.api_key
        params['time'] = str(int(time.time() * 1000))
        
        # Sort parameters in ascending order by parameter name
        sorted_params = dict(sorted(params.items()))
        
        # Create signature string by concatenating all parameters in "keyvalue" format
        sign_string = ''
        for key, value in sorted_params.items():
            if value is not None:
                sign_string += f"{key}{value}"
        
        # Add secret key to the end
        sign_string += self.api_secret
        
        # Generate MD5 signature
        signature = hashlib.md5(sign_string.encode()).hexdigest()
        params['sign'] = signature
        
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
        }
        
        if method == 'GET':
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, data=params, timeout=self.timeout, proxies=self.proxies)
        
        return response.json()

    # Account endpoints
    def get_account_balance(self):
        """Get account balance"""
        return self.sign_request('GET', '/open/api/user/account')
    
    def get_all_orders(self, params):
        """Get all orders"""
        return self.sign_request('GET', '/open/api/v2/all_order', params)
    
    def get_all_trades(self, params):
        """Get all trade records"""
        return self.sign_request('GET', '/open/api/all_trade', params)

    # Trading endpoints
    def create_order(self, params):
        """Create a new order"""
        return self.sign_request('POST', '/open/api/create_order', params)
    
    def cancel_order(self, params):
        """Cancel an order"""
        return self.sign_request('POST', '/open/api/cancel_order', params)
    
    def cancel_all_orders(self, params):
        """Cancel all orders for a symbol"""
        return self.sign_request('POST', '/open/api/cancel_order_all', params)
    
    def batch_orders(self, params):
        """Place or cancel multiple orders in batch - V2"""
        return self.sign_request('POST', '/open/api/mass_replaceV2', params)
    
    def get_open_orders(self, params):
        """Get current open orders"""
        return self.sign_request('GET', '/open/api/v2/new_order', params)
    
    def get_order_info(self, params):
        """Get order details"""
        return self.sign_request('GET', '/open/api/order_info', params)

    # Market Data endpoints
    def get_all_tickers(self):
        """Get all trading pairs quotations"""
        return self.public_request('GET', '/open/api/get_allticker')
    
    def get_klines(self, params):
        """Get K-line data"""
        return self.public_request('GET', '/open/api/get_records', params)
    
    def get_ticker(self, params):
        """Get current market quotations"""
        return self.public_request('GET', '/open/api/get_ticker', params)
    
    def get_trades(self, params):
        """Get market transaction records"""
        return self.public_request('GET', '/open/api/get_trades', params)
    
    def get_market_prices(self):
        """Get latest transaction price of each pair"""
        return self.sign_request('GET', '/open/api/market')
    
    def get_depth(self, params):
        """Get order book depth"""
        return self.public_request('GET', '/open/api/market_dept', params)
    
    def get_symbols(self):
        """Get all supported trading pairs and precision"""
        return self.public_request('GET', '/open/api/common/symbols')
    
    def get_user_info(self, params):
        """Get user assets and recharge records"""
        return self.sign_request('POST', '/open/api/user_balance_info', params) 