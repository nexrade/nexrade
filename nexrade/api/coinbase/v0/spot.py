import time
import hmac
import hashlib
import base64
import requests
from typing import Dict, Any
import sys
import os

# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 

class CoinbaseSpotApi:
    MAINNET_URL = "https://api.coinbase.com"
    TESTNET_URL = "https://api.sandbox.coinbase.com"
    # Exchange (CDAX) host — still serves the legacy public market/currency paths
    EXCHANGE_MAINNET_URL = "https://api.exchange.coinbase.com"
    EXCHANGE_TESTNET_URL = "https://api.exchange.sandbox.coinbase.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.exchange_url = self.EXCHANGE_TESTNET_URL if testnet else self.EXCHANGE_MAINNET_URL
        self.other_url = 'https://api.coinbase.com'
        self.scraping = scraping
        self.session = pyureq.Session()

    def _get_timestamp(self):
        return str(int(time.time()))

    def _sign_request(self, timestamp: str, method: str, path: str, body: str = '') -> str:
        message = timestamp + method + path + (body or '')
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            message.encode('utf-8'),
            hashlib.sha256
        )
        return base64.b64encode(signature.digest()).decode('utf-8')

    def public_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make public API request"""
        url = self.base_url + path
        if 'exchange-rates' in path:
            url = self.other_url+ path
        if path.startswith('/exchange/'):
            url = self.exchange_url + path[len('/exchange'):]
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()


    def sign_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make authenticated API request"""
        url = self.base_url + path
        timestamp = self._get_timestamp()
        body = ''

        if method == 'GET' and params:
            path = path + '?' + '&'.join([f"{k}={v}" for k, v in params.items()])
        elif params:
            body = str(params)

        signature = self._sign_request(timestamp, method, path, body)

        headers = {
            'CB-ACCESS-KEY': self.api_key,
            'CB-ACCESS-SIGN': signature,
            'CB-ACCESS-TIMESTAMP': timestamp,
            'CB-ACCESS-PASSPHRASE': self.passphrase,
            'Content-Type': 'application/json'
        }

        response = self.session.request(
            method,
            url,
            headers=headers,
            json=params if method != 'GET' else None,
            params=params if method == 'GET' else None,
            timeout=self.timeout,
            proxies=self.proxies
        )
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # Market Data Endpoints
    def get_products(self, params=None):
        """Get list of available currency pairs for trading"""
        return self.public_request('GET', '/products', params)

    def get_product_order_book(self, product_id, params=None):
        """Get product order book"""
        return self.public_request('GET', f'/products/{product_id}/book', params)

    def get_product_ticker(self, product_id, params=None):
        """Get product ticker"""
        return self.public_request('GET', f'/products/{product_id}/ticker', params)

    def get_trades(self, product_id, params=None):
        """Get product trades"""
        return self.public_request('GET', f'/products/{product_id}/trades', params)
        
    def get_candles(self, product_id, params=None):
        """Get product candles"""
        return self.public_request('GET', f'/products/{product_id}/candles', params)
    

    def get_exchange_rates(self, params=None):
        """Get product candles"""
        return self.public_request('GET', f'/v2/exchange-rates', params)

    def get_currencies(self, params=None):
        """Get currencies with per-network status (public, Exchange host).

        Response: list of {id, status, supported_networks: [{id, name, status}, ...]}
        """
        return self.public_request('GET', '/exchange/currencies', params)
    
  

    # Trading Endpoints  
    def create_order(self, params):
        """Create a new order"""
        return self.sign_request('POST', '/orders', params)
        
    def cancel_order(self, order_id):
        """Cancel an open order"""
        return self.sign_request('DELETE', f'/orders/{order_id}')
        
    def cancel_all(self, params=None):
        """Cancel all open orders"""
        return self.sign_request('DELETE', '/orders', params)
        
    def get_orders(self, params=None):
        """Get list of orders"""
        return self.sign_request('GET', '/orders', params)
        
    def get_order(self, order_id):
        """Get a single order by id"""
        return self.sign_request('GET', f'/orders/{order_id}')
        
    def get_fills(self, params=None):
        """Get list of fills/trades"""
        return self.sign_request('GET', '/fills', params)

    # Account Endpoints
    def get_accounts(self):
        """Get list of trading accounts"""
        return self.sign_request('GET', '/accounts')
        
    def get_account(self, account_id):
        """Get information for a single account"""
        return self.sign_request('GET', f'/accounts/{account_id}')
        
    def get_account_history(self, account_id, params=None):
        """Get account history"""
        return self.sign_request('GET', f'/accounts/{account_id}/ledger', params)
        
    def get_account_holds(self, account_id, params=None):
        """Get account holds"""
        return self.sign_request('GET', f'/accounts/{account_id}/holds', params)

    # Fee Endpoints
    def get_fees(self):
        """Get current fees"""
        return self.sign_request('GET', '/fees')