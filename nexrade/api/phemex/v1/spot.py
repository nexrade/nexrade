import json
import orjson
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



class PhemexSpotApi:
    MAINNET_URL = "https://api.phemex.com"
    TESTNET_URL = "https://testnet-api.phemex.com"

    def __init__(self, api_key='', api_secret='', scraping=None, proxies=None, timeout=10, save_header=False, testnet=False):
        """
        Initialize Phemex Spot API
        
        Args:
            api_key: API key
            api_secret: API secret
            scraping: Request session object
            proxies: Proxy settings
            timeout: Request timeout
            save_header: Whether to save response headers
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.save_header = save_header
        self.proxies = proxies or {}
        self.timeout = timeout
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping

        self.session = pyureq.Session()
    
    def _get_signature(self, path, query_string, expiry, body=''):
        """
        Generate HMAC SHA256 signature
        
        Args:
            path: URL path
            query_string: Query string
            expiry: Request expiry timestamp
            body: Request body (JSON string)
            
        Returns:
            Hex signature string
        """
        # Signature formula: HMacSha256(path + query_string + expiry + body)
        message = path + query_string + str(expiry)
        if body:
            message += body
        
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            message.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        
        return signature
    
    def sign_request(self, method, path, params=None):
        """
        Make a signed private API request
        
        Args:
            method: HTTP method
            path: API endpoint path
            params: Request parameters
        """
        params = params or {}
        
        # Generate expiry (current time + 60 seconds)
        expiry = int(time.time()) + 60
        
        # Build query string and body
        query_string = ''
        body = ''
        
        if method.upper() == 'GET':
            if params:
                query_string = urlencode(sorted(params.items()))
        elif method.upper() == 'DELETE':
            if params:
                query_string = urlencode(sorted(params.items()))
        else:  # POST, PUT
            if params:
                import json
                body = orjson.dumps(params).decode('utf-8')
        
        # Generate signature
        signature = self._get_signature(path, query_string, expiry, body)
        
        # Build headers
        headers = {
            'x-phemex-access-token': self.api_key,
            'x-phemex-request-expiry': str(expiry),
            'x-phemex-request-signature': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        # Build URL
        url = f'{self.base_url}{path}'
        if query_string:
            url = f'{url}?{query_string}'
        
        # Make request
        if method.upper() == 'GET':
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        elif method.upper() in ['POST', 'PUT']:
            if body:
                response = self.session.request(method, url, headers=headers, data=body.encode('utf-8'), timeout=self.timeout, proxies=self.proxies)
            else:
                response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        elif method.upper() == 'DELETE':
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()
    
    def public_request(self, method, path, params=None):
        """
        Make a public API request
        
        Args:
            method: HTTP method
            path: API endpoint path
            params: Request parameters
        """
        params = params or {}
        
        url = f'{self.base_url}{path}'
        
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        if method.upper() == 'GET':
            if params:
                query_string = urlencode(params)
                url = f'{url}?{query_string}'
            response = self.scraping.request(method, url, headers=headers, timeout=self.timeout)
        else:
            response = self.scraping.request(method, url, headers=headers, timeout=self.timeout)
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()
    
    # -------------------------------------------------------------------------
    # Public Market Data Endpoints
    # -------------------------------------------------------------------------
    
    def get_products(self, params=None):
        """
        Get all available products
        
        Args:
            params: Optional dict (not used, for consistency)
        """
        params = params or {}
        return self.public_request('GET', '/public/products')
    
    def get_ticker(self, params):
        """
        Get 24hr ticker for a symbol
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required, e.g., 'sBTCUSDT')
        """
        request_params = {'symbol': params['symbol']}
        return self.public_request('GET', '/md/spot/ticker/24hr', request_params)
    
    def get_all_tickers(self, params=None):
        """
        Get 24hr ticker for all symbols
        
        Args:
            params: Optional dict (not used, for consistency)
        """
        params = params or {}
        return self.public_request('GET', '/md/spot/ticker/24hr/all')
    
    def get_orderbook(self, params):
        """
        Get orderbook for a symbol
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
        """
        request_params = {'symbol': params['symbol']}
        return self.public_request('GET', '/md/orderbook', request_params)
    
    def get_trades(self, params):
        """
        Get recent trades
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
        """
        request_params = {'symbol': params['symbol']}
        return self.public_request('GET', '/md/trade', request_params)
    
    def get_klines(self, params):
        """
        Get kline/candlestick data
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - resolution: Kline interval (required, e.g., 60, 300, 900, 1800, 3600, 14400, 86400)
                - from: Start time (optional)
                - to: End time (optional)
        """
        request_params = {
            'symbol': params['symbol'],
            'resolution': params['resolution'],
            'limit': params['limit']
        }
        if 'from' in params:
            request_params['from'] = params['from']
        if 'to' in params:
            request_params['to'] = params['to']
        return self.public_request('GET', '/exchange/public/md/v2/kline', request_params)
    
    # -------------------------------------------------------------------------
    # Private Account Endpoints
    # -------------------------------------------------------------------------
    
    def get_wallets(self, params=None):
        """
        Get wallet balances
        
        Args:
            params: Optional dict with keys:
                - currency: Filter by currency (optional)
        """
        params = params or {}
        request_params = {}
        if 'currency' in params:
            request_params['currency'] = params['currency']
        return self.sign_request('GET', '/spot/wallets', request_params)
    
    # -------------------------------------------------------------------------
    # Private Order Endpoints
    # -------------------------------------------------------------------------
    
    def place_order(self, params):
        """
        Place a new order
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - side: Order side - 'Buy' or 'Sell' (required)
                - qtyType: Quantity type - 'ByBase' or 'ByQuote' (required)
                - baseQtyEv: Base quantity scaled (required if qtyType='ByBase')
                - quoteQtyEv: Quote quantity scaled (required if qtyType='ByQuote')
                - priceEp: Price scaled (required for limit orders)
                - ordType: Order type - 'Limit', 'Market' (default: 'Limit')
                - timeInForce: Time in force - 'GoodTillCancel', 'PostOnly', 'ImmediateOrCancel', 'FillOrKill' (default: 'GoodTillCancel')
                - clOrdID: Client order ID (optional)
        """
        return self.sign_request('POST', '/spot/orders', params)
    
    def cancel_order(self, params):
        """
        Cancel an order
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - orderID: Order ID (optional, either orderID or clOrdID required)
                - clOrdID: Client order ID (optional)
        """
        return self.sign_request('DELETE', '/spot/orders', params)
    
    def cancel_all_orders(self, params):
        """
        Cancel all orders for a symbol
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - untriggered: Cancel conditional orders (optional, boolean)
        """
        return self.sign_request('DELETE', '/spot/orders/all', params)
    
    def get_open_orders(self, params=None):
        """
        Get all open orders
        
        Args:
            params: Optional dict with keys:
                - symbol: Filter by symbol (optional)
        """
        params = params or {}
        request_params = {}
        if 'symbol' in params:
            request_params['symbol'] = params['symbol']
        return self.sign_request('GET', '/spot/orders', request_params)
    
    def get_order(self, params):
        """
        Get a specific open order
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - orderID: Order ID (optional, either orderID or clOrdID required)
                - clOrdID: Client order ID (optional)
        """
        return self.sign_request('GET', '/spot/orders/active', params)
    
    def get_order_history(self, params):
        """
        Get order history
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - start: Start time in milliseconds (optional)
                - end: End time in milliseconds (optional)
                - offset: Page offset (optional, default 0)
                - limit: Page size (optional, default 20, max 200)
        """
        return self.sign_request('GET', '/api-data/spots/orders', params)
    
    def get_trade_history(self, params):
        """
        Get trade history
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - start: Start time in milliseconds (optional)
                - end: End time in milliseconds (optional)
                - offset: Page offset (optional, default 0)
                - limit: Page size (optional, default 20, max 200)
        """
        return self.sign_request('GET', '/api-data/spots/trades', params)
