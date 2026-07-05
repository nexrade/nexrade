import time
import hmac
import hashlib
import base64
import json
import requests
from urllib.parse import urlencode
import pyureq 
class AscendEXSpotApi:
    MAINNET_URL = "https://api.ascendex.com"
    TESTNET_URL = "https://api.ascendex.com"
    """
    AscendEX Spot API client
    
    Base URL: https://ascendex.com
    
    Authentication:
    - x-auth-key: API key
    - x-auth-timestamp: UTC timestamp in milliseconds
    - x-auth-signature: base64(HMAC-SHA256(timestamp+api_path, secret))
    """
    
    def __init__(self, api_key=None, api_secret=None, account_group=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.account_group = account_group or '1'  # Default account group
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.scraping = scraping
        
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.session = pyureq.Session()
    
    def public_request(self, method, path, params=None):
        """Make a public API request"""
        url = self.base_url + path
        headers = {
            'Accept': 'application/json'
        }
        
        if method == 'GET':
            if params:
                query_string = urlencode(params)
                url = f"{url}?{query_string}"
            response = self.scraping.request(method, url, headers=headers, timeout=self.timeout)
        else:
            response = self.scraping.request(method, url, headers=headers, json=params, timeout=self.timeout)
        
        return response.json()
    
    def _get_signature(self, timestamp, api_path):
        """
        Creates the signature for AscendEX API.
        
        Signature = base64(HMAC-SHA256(timestamp+api_path, base64_decode(secret)))
        
        Args:
            timestamp: The timestamp in milliseconds
            api_path: The API path (e.g., 'info', 'cash/balance', 'cash/order/open')
            
        Returns:
            Base64-encoded signature string
        """
        # Match the user's working example exactly
        message = f"{timestamp}+{api_path}"
        msg = bytearray(message.encode("utf-8"))
        hmac_key = base64.b64decode(self.api_secret)
        signature = hmac.new(hmac_key, msg, hashlib.sha256)
        signature_b64 = base64.b64encode(signature.digest()).decode("utf-8")
        return signature_b64
    
    def sign_request(self, method, path, params=None, uri_account=None, include_group=True):
        """
        Make a signed private API request (matching working example structure)
        
        Args:
            method: HTTP method
            path: Base API path (e.g., 'info', 'balance', 'order/open')
            params: Query params (GET) or body params (POST/DELETE)
            uri_account: Account category ('cash' or 'margin')
            include_group: Whether to include account group in path
        """
        params = params or {}
        
        # Generate timestamp
        timestamp = int(time.time() * 1000)
        
        # Generate signature with BASE path BEFORE modification (like working example)
        signature = self._get_signature(timestamp, path)
        
        headers = {
            'x-auth-key': self.api_key,
            'x-auth-timestamp': str(timestamp),
            'x-auth-signature': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        # NOW modify path after signature is created (like working example)
        if uri_account:
            path = f'{uri_account}/{path}'
        
        # Check if path already contains version or data prefix
        if path.startswith('v1/') or path.startswith('v2/') or path.startswith('data/'):
            # Path already has version/data prefix, don't add v1
            if include_group:
                path = f'{self.account_group}/api/pro/{path}'
            else:
                path = f'api/pro/{path}'
        else:
            # Default to v1 for backward compatibility
            if include_group:
                path = f'{self.account_group}/api/pro/v1/{path}'
            else:
                path = f'api/pro/v1/{path}'
        
        url = f'{self.base_url}/{path}'
        
        if method.upper() == 'GET':
            if params:
                query_string = urlencode(params)
                url = f"{url}?{query_string}"
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        elif method.upper() in ['POST', 'PUT', 'DELETE']:
            # Manually encode JSON data as bytes like in the working example
            if params:
                data = json.dumps(params, separators=(',', ':')).encode('utf-8')
            else:
                data = None
            response = self.session.request(method, url, headers=headers, data=data, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()
    
    # -------------------------------------------------------------------------
    # Public Market Data Endpoints
    # -------------------------------------------------------------------------
    
    def get_products(self, params=None):
        """
        Get all available products for an account category
        
        Args:
            params: Dict with optional keys:
                - account_category: 'cash' or 'margin' (default: 'cash')
        """
        params = params or {}
        account_category = params.get('account_category', 'cash')
        return self.public_request('GET', f'/api/pro/v1/{account_category}/products')
    
    def get_ticker(self, params=None):
        """
        Get ticker information
        
        Args:
            params: Dict with optional keys:
                - symbol: Single symbol like 'BTC/USDT', comma-separated like 'BTC/USDT,ETH/USDT', or None for all
        """
        params = params or {}
        request_params = {}
        if 'symbol' in params:
            request_params['symbol'] = params['symbol']
        return self.public_request('GET', '/api/pro/v1/ticker', request_params)
    
    def get_orderbook(self, params):
        """
        Get orderbook depth for a symbol
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
        """
        request_params = {'symbol': params['symbol']}
        return self.public_request('GET', '/api/pro/v1/depth', request_params)
    
    def get_trades(self, params):
        """
        Get recent market trades
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - limit: Number of trades to return (default: 100, max: 100)
        """
        request_params = {
            'symbol': params['symbol'],
            'n': min(params.get('limit', 100), 100)
        }
        return self.public_request('GET', '/api/pro/v1/trades', request_params)
    
    def get_klines(self, params):
        """
        Get candlestick/kline data
        
        Args:
            params: Dict with keys:
                - symbol: Trading symbol (required)
                - interval: 1, 5, 15, 30, 60, 120, 240, 360, 1d, 1w, 1m (required)
                - from: Start time in milliseconds
                - to: End time in milliseconds
                - n: Number of klines to return (default: 500)
        """
        request_params = {
            'symbol': params['symbol'],
            'interval': params['interval'],
            'n': params.get('n', 500)
        }
        if 'from' in params:
            request_params['from'] = params['from']
        if 'to' in params:
            request_params['to'] = params['to']
        return self.public_request('GET', '/api/pro/v1/barhist', request_params)
    
    # -------------------------------------------------------------------------
    # Private Account Endpoints
    # -------------------------------------------------------------------------
    
    def get_account_info(self, params=None):
        """
        Get account information
        
        Args:
            params: Optional dict (not used, for consistency)
        """
        params = params or {}
        return self.sign_request('GET', 'info', include_group=True)
    
    def get_balance(self, params=None):
        """
        Get account balance
        
        Args:
            params: Dict with optional keys:
                - account_category: 'cash' or 'margin' (default: 'cash')
                - asset: Specific asset to query (e.g., 'USDT'), None for all
                - showAll: Include zero balances (bool)
        """
        params = params or {}
        account_category = params.get('account_category', 'cash')
        
        request_params = {}
        if 'asset' in params:
            request_params['asset'] = params['asset']
        if params.get('showAll'):
            request_params['showAll'] = 'true'
        return self.sign_request('GET', 'balance', request_params, uri_account=account_category, include_group=True)
    
    # -------------------------------------------------------------------------
    # Private Trading Endpoints
    # -------------------------------------------------------------------------
    
    def place_order(self, params):
        """
        Place a new order
        
        Required params:
        - symbol: Trading symbol (e.g., 'BTC/USDT')
        - time: Timestamp in milliseconds
        - orderQty: Order quantity
        - orderType: 'limit', 'market', 'stop_market', 'stop_limit'
        - side: 'buy' or 'sell'
        - orderPrice: Limit price (required for limit orders)
        
        Optional params:
        - id: Client order ID
        - postOnly: true/false
        - timeInForce: 'GTC', 'IOC', 'FOK'
        - respInst: 'ACK', 'ACCEPT', 'DONE'
        """
        account_category = params.get('account', 'cash')
        return self.sign_request('POST', 'order', params, uri_account=account_category, include_group=True)
    
    def cancel_order(self, params):
        """
        Cancel an order
        
        Required params:
        - symbol: Trading symbol
        - orderId: Order ID to cancel
        - time: Timestamp in milliseconds
        """
        account_category = params.get('account', 'cash')
        return self.sign_request('DELETE', 'order', params, uri_account=account_category, include_group=True)
    
    def cancel_all_orders(self, params=None):
        """
        Cancel all orders for a symbol or all symbols
        
        Args:
            params: Dict with optional keys:
                - symbol: Trading symbol to cancel orders for
                - account_category: 'cash' or 'margin' (default: 'cash')
        """
        params = params or {}
        account_category = params.get('account_category', 'cash')
        
        request_params = {}
        if 'symbol' in params:
            request_params['symbol'] = params['symbol']
        return self.sign_request('DELETE', 'order/all', request_params, uri_account=account_category, include_group=True)
    
    def get_open_orders(self, params=None):
        """
        Get all open orders
        
        Args:
            params: Dict with optional keys:
                - account_category: 'cash' or 'margin' (default: 'cash')
        """
        params = params or {}
        account_category = params.get('account_category', 'cash')
        return self.sign_request('GET', 'order/open', uri_account=account_category, include_group=True)
    
    def get_order_history(self, params=None):
        """
        Get order history
        
        Args:
            params: Dict with optional keys:
                - account_category: 'cash' or 'margin' (default: 'cash')
                - symbol: Filter by symbol
                - limit: Maximum number of orders (default: 100)
                - executedOnly: Only include orders with non-zero filled quantities (bool)
        """
        params = params or {}
        account_category = params.get('account_category', 'cash')
        
        request_params = {}
        if 'symbol' in params:
            request_params['symbol'] = params['symbol']
        if 'limit' in params:
            request_params['n'] = params['limit']
        if params.get('executedOnly'):
            request_params['executedOnly'] = 'true'
        return self.sign_request('GET', 'order/hist/current', request_params, uri_account=account_category, include_group=True)
    
    def get_order_history_v2(self, params=None):
        """
        Get order history (v2 - more detailed)
        
        Args:
            params: Dict with optional keys:
                - account_category: 'cash' or 'margin' (default: 'cash')
                - symbol: Filter by symbol
                - startTime: Start time in milliseconds
                - endTime: End time in milliseconds
                - seqNum: Sequence number to search from
                - limit: Maximum number of orders (default 500, max 1000)
        """
        params = params or {}
        
        request_params = {'account': params.get('account_category', 'cash')}
        if 'symbol' in params:
            request_params['symbol'] = params['symbol']
        if 'startTime' in params:
            request_params['startTime'] = params['startTime']
        if 'endTime' in params:
            request_params['endTime'] = params['endTime']
        if 'seqNum' in params:
            request_params['seqNum'] = params['seqNum']
        if 'limit' in params:
            request_params['limit'] = params['limit']
        # URL: https://ascendex.com/api/pro/data/v2/order/hist (NO group prefix!)
        # Signature path: 'data/v2/order/hist'
        return self.sign_request('GET', 'data/v2/order/hist', request_params, include_group=False)
    
    def batch_place_orders(self, params):
        """
        Place multiple orders at once
        
        Args:
            params: Dict with keys:
                - orders: List of order parameters
                - account_category: 'cash' or 'margin' (default: 'cash')
        """
        account_category = params.get('account_category', 'cash')
        request_params = {'orders': params.get('orders', [])}
        return self.sign_request('POST', 'order/batch', request_params, uri_account=account_category, include_group=True)
    
    def batch_cancel_orders(self, params):
        """
        Cancel multiple orders at once
        
        Args:
            params: Dict with keys:
                - orders: List of order cancellation parameters
                - account_category: 'cash' or 'margin' (default: 'cash')
        """
        account_category = params.get('account_category', 'cash')
        request_params = {'orders': params.get('orders', [])}
        return self.sign_request('DELETE', 'order/batch', request_params, uri_account=account_category, include_group=True)
    
    # -------------------------------------------------------------------------
    # Additional Endpoints
    # -------------------------------------------------------------------------
    
    def get_assets(self, params=None):
        """
        Get all supported assets
        
        Args:
            params: Optional dict (not used, for consistency)
        """
        params = params or {}
        return self.public_request('GET', '/api/pro/v1/assets')
    
    def get_deposit_address(self, params):
        """
        Get deposit address for an asset
        
        Args:
            params: Dict with keys:
                - asset: Asset code (required)
                - blockchain: Blockchain network (optional)
        """
        request_params = {'asset': params['asset']}
        if 'blockchain' in params:
            request_params['blockchain'] = params['blockchain']
        return self.sign_request('GET', 'wallet/deposit/address', request_params, include_group=True)

