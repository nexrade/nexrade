import json
import orjson
import time
import hmac
import hashlib
import base64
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


class WhiteBitSpotApi:
    MAINNET_URL = "https://whitebit.com"
    TESTNET_URL = "https://whitebit.com"  # WhiteBit has no public testnet

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping

        self.session = pyureq.Session()
        self.nonce = int(time.time() * 1000)

    def _get_nonce(self):
        """Generate an incrementing nonce (timestamp in milliseconds)"""
        self.nonce = int(time.time() * 1000)
        return self.nonce

    def _get_signature(self, payload):
        """
        Generate HMAC-SHA512 signature for the request
        
        Args:
            payload: Base64-encoded request body
            
        Returns:
            Hex-encoded signature
        """
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            payload.encode('utf-8'),
            hashlib.sha512
        ).hexdigest()
        return signature

    def public_request(self, method, path, params=None):
        """
        Make a public API request (no authentication required)
        
        Args:
            method: HTTP method (GET, POST, etc.)
            path: API endpoint path
            params: Query parameters for GET or body for POST
            
        Returns:
            JSON response
        """
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        if method == 'GET':
            response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        else:
            response = self.scraping.request(method, url, headers=headers, json=params, timeout=self.timeout)
        
        return response.json()

    def close(self):
        """Close the session when done"""
        self.session.close()

    def sign_request(self, path, params=None):
        """
        Make an authenticated API request (POST with signature)
        
        All authenticated requests in WhiteBit:
        - Use POST method
        - Include request body with: request, nonce, and endpoint-specific params
        - Headers: X-TXC-APIKEY, X-TXC-PAYLOAD (base64), X-TXC-SIGNATURE (hex HMAC-SHA512)
        
        Args:
            path: API endpoint path
            params: Request parameters
            
        Returns:
            JSON response
        """
        params = params or {}
        
        # Add required fields
        params['request'] = path
        params['nonce'] = self._get_nonce()
        params['nonceWindow'] = True
        
        # Convert to JSON string
        body_json = orjson.dumps(params).decode('utf-8')
        
        # Base64 encode the payload
        payload = base64.b64encode(body_json.encode('utf-8')).decode('utf-8')
        
        # Generate signature
        signature = self._get_signature(payload)
        
        # Set headers
        headers = {
            'Content-type': 'application/json',
            'X-TXC-APIKEY': self.api_key,
            'X-TXC-PAYLOAD': payload,
            'X-TXC-SIGNATURE': signature
        }
        
        url = self.base_url + path
        
        # All authenticated requests are POST
        response = self.session.post(
            url,
            data=body_json,
            headers=headers,
            timeout=self.timeout,
            proxies=self.proxies
        )
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()

    # Public endpoints
    def get_markets(self, params=None):
        """
        Get all available markets
        
        Returns:
            List of markets
        """
        return self.public_request('GET', '/api/v1/public/markets', params)

    def get_ticker(self, params=None):
        """
        Get 24h ticker for all or specific market
        
        Args:
            params: Optional dict with 'market' key (e.g., {'market': 'BTC_USDT'})
            
        Returns:
            Ticker data
        """
        return self.public_request('GET', '/api/v4/public/ticker', params)

    def get_orderbook(self, params):
        """
        Get orderbook for a market
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - limit: Depth quantity 0-100 (optional)
                - level: Aggregation level 0-5 (optional)
                
        Returns:
            Orderbook with bids and asks
        """
        market = params.get('market')
        query_params = {}
        if 'limit' in params:
            query_params['limit'] = params['limit']
        if 'level' in params:
            query_params['level'] = params['level']
        
        return self.public_request('GET', f'/api/v4/public/orderbook/{market}', query_params)

    def get_trades(self, params):
        """
        Get recent trades for a market
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - type: Trade type (optional)
                
        Returns:
            Recent trades
        """
        market = params.get('market')
        query_params = {k: v for k, v in params.items() if k != 'market'}
        return self.public_request('GET', f'/api/v4/public/trades/{market}', query_params)

    def get_assets(self, params=None):
        """
        Get information about all assets
        
        Returns:
            Asset information
        """
        return self.public_request('GET', '/api/v4/public/assets', params)

    def get_klines(self, params):
        """
        Get candlestick data
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - interval: Candle interval (e.g., '1m', '5m', '1h', '1d') [Required]
                - start: Start time in seconds (optional)
                - end: End time in seconds (optional)
                - limit: Number of candles (optional)
                
        Returns:
            Candlestick data
        """
        market = params.get('market')
        interval = params.get('interval')
        query_params = {k: v for k, v in params.items() if k not in ['market', 'interval']}
        
        return self.public_request('GET', f'/api/v1/public/kline?market={market}&interval={interval}', query_params)

    # Private endpoints (all use POST with authentication)
    def get_balance(self, params=None):
        """
        Get trading account balance
        
        Args:
            params: Optional dict with 'ticker' key to get specific balance
            
        Returns:
            Balance information
        """
        params = params or {}
        return self.sign_request('/api/v4/trade-account/balance', params)

    def place_order(self, params):
        """
        Place a new limit order
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - side: Order side 'buy' or 'sell' [Required]
                - amount: Amount of stock currency [Required]
                - price: Price in money currency [Required]
                - clientOrderId: Custom order identifier (optional)
                - postOnly: Post-only flag (optional)
                - ioc: Immediate or cancel flag (optional)
                
        Returns:
            Order information
        """
        return self.sign_request('/api/v4/order/new', params)

    def place_market_order(self, params):
        """
        Place a market order
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - side: Order side 'buy' or 'sell' [Required]
                - amount: Amount to trade [Required]
                - clientOrderId: Custom order identifier (optional)
                
        Returns:
            Order information
        """
        return self.sign_request('/api/v4/order/market', params)

    def batch_orders(self, params):
        """
        Place multiple orders at once
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - orders: List of order dicts [Required]
                
        Returns:
            Batch order results
        """
        return self.sign_request('/api/v4/order/bulk', params)

    def cancel_order(self, params):
        """
        Cancel a single order
        
        Args:
            params: Dict with keys:
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                - orderId: Order ID to cancel [Required]
                
        Returns:
            Cancellation result
        """
        return self.sign_request('/api/v4/order/cancel', params)

    def get_open_orders(self, params=None):
        """
        Get all open (unexecuted) orders
        
        Args:
            params: Optional dict with keys:
                - market: Filter by market (optional)
                - limit: Number of orders (optional)
                - offset: Pagination offset (optional)
                
        Returns:
            List of open orders
        """
        params = params or {}
        return self.sign_request('/api/v4/orders', params)

    def get_order_history(self, params=None):
        """
        Get order history (executed orders)
        
        Args:
            params: Optional dict with keys:
                - market: Filter by market (optional)
                - clientOrderId: Filter by client order ID (optional)
                - limit: Number of records (optional)
                - offset: Pagination offset (optional)
                
        Returns:
            Order history
        """
        params = params or {}
        return self.sign_request('/api/v4/trade-account/order/history', params)

    def get_order(self, params):
        """
        Get a specific order by ID
        
        Args:
            params: Dict with keys:
                - orderId: Order ID [Required]
                - market: Market pair (e.g., 'BTC_USDT') [Required]
                
        Returns:
            Order details
        """
        return self.sign_request('/api/v4/trade-account/order', params)

    def get_trade_history(self, params=None):
        """
        Get trade history (my trades)
        
        Args:
            params: Optional dict with keys:
                - market: Filter by market (optional)
                - limit: Number of records (optional)
                - offset: Pagination offset (optional)
                
        Returns:
            Trade history
        """
        params = params or {}
        return self.sign_request('/api/v4/trade-account/executed-history', params)

    def cancel_all_orders(self, params=None):
        """
        Cancel all orders for a market
        
        Args:
            params: Optional dict with 'market' key
            
        Returns:
            Cancellation result
        """
        params = params or {}
        return self.sign_request('/api/v4/order/cancel/all', params)

