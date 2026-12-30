import json
import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode

import pyureq

class PhemexFutureApi:
    MAINNET_URL = "https://api.phemex.com"
    TESTNET_URL = "https://testnet-api.phemex.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        
    def _generate_signature(self, path, query_string, body_str=""):
        """Generate HMAC SHA256 signature for Phemex API"""
        expiry = str(int(time.time()) + 60)  # 60 seconds expiry
        message = path + query_string + expiry + body_str
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            message.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        return signature, expiry
    
    def public_request(self, method, path, params=None):
        """Make public API request without authentication"""
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

        response = self.scraping.request(
            method,
            url,
            headers=headers,
            params=params,
            timeout=self.timeout,
            proxies=self.proxies
        )
        return response.json()

    def get_market_trades(self, params=None):
        """Public recent trades for a futures contract.
        Returns `{'result': {'trades_p': [[ts_ns, side, priceRp, sizeRq], ...]}}`.
        params: {'symbol': 'BTCUSDT'}
        """
        return self.public_request('GET', '/md/v2/trade', params)
    
    def sign_request(self, method, path, params=None):
        """Make authenticated API request"""
        params = params or {}
        
        # Build query string
        query_string = ''
        body_str = ''
        
        if method == 'GET' or method == 'DELETE':
            if params:
                query_string = '?' + urlencode(params)
        else:  # POST, PUT
            if params:
                body_str = json.dumps(params)
        
        # Generate signature
        signature, expiry = self._generate_signature(path, query_string, body_str)
        
        headers = {
            'x-phemex-access-token': self.api_key,
            'x-phemex-request-expiry': expiry,
            'x-phemex-request-signature': signature,
            'Content-Type': 'application/json'
        }
        
        url = self.base_url + path + query_string
        
        if method == 'GET' or method == 'DELETE':
            response = self.session.request(
                method,
                url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies
            )
        else:  # POST, PUT
            response = self.session.request(
                method,
                url,
                headers=headers,
                data=body_str,
                timeout=self.timeout,
                proxies=self.proxies
            )
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()
    
    # Market Data Endpoints (Public)
    def get_products(self, params=None):
        """Get all products/contracts information
        Returns perpProductsV2 for hedge mode support
        """
        return self.public_request('GET', '/public/products', params)
    
    def get_orderbook(self, params):
        """Get order book
        params: {'symbol': 'BTCUSDT'}
        Returns: orderbook_p with asks/bids arrays
        """
        return self.public_request('GET', '/md/v2/orderbook', params)
    
    def get_trades(self, params):
        """Get recent trades
        params: {'symbol': 'BTCUSDT'}
        Returns: trades_p array
        """
        return self.public_request('GET', '/md/v2/trade', params)
    
    def get_kline(self, params):
        """Get klines/candlesticks
        params: {'symbol': 'BTCUSDT', 'resolution': 60, 'limit': 100}
        resolution: 60(1m), 300(5m), 900(15m), 1800(30m), 3600(1h), 14400(4h), 86400(1d), 604800(1w), 2592000(1M)
        """
        return self.public_request('GET', '/exchange/public/md/v2/kline/last', params)
    
    def get_ticker_24hr(self, params=None):
        """Get 24hr ticker for all symbols (v3 recommended)
        params: {'symbol': 'BTCUSDT'} (optional)
        """
        return self.public_request('GET', '/md/v3/ticker/24hr', params)
    
    def get_ticker_24hr_all(self):
        """Get 24hr ticker for all symbols"""
        return self.public_request('GET', '/md/v3/ticker/24hr/all', None)
    
    def get_real_funding_rates(self, params):
        """Current funding rates and settlement times, paginated by symbol."""
        return self.public_request('GET', '/contract-biz/public/real-funding-rates', params)

    def get_funding_rate(self, params):
        """Get funding rate history
        params: {'symbol': 'BTCUSD'}
        """
        return self.public_request('GET', '/api-data/public/data/funding-rate-history', params)
    
    # Trading Endpoints (Private)
    def place_order(self, params):
        """Place a new order (POST method)
        params: {
            'symbol': 'BTCUSDT',
            'side': 'Buy' or 'Sell',
            'orderQtyRq': quantity (string),
            'ordType': 'Limit' or 'Market',
            'priceRp': price (string, for limit orders),
            'timeInForce': 'GoodTillCancel', 'PostOnly', 'ImmediateOrCancel', 'FillOrKill',
            'reduceOnly': False,
            'closeOnTrigger': False,
            'clOrdID': 'client order id (optional)'
            'posSide': 'Merged' (for oneway mode) or 'Long'/'Short' (for hedge mode)
        }
        """
        return self.sign_request('POST', '/g-orders', params)
    
    def place_order_put(self, params):
        """Place a new order (PUT method - preferred)
        params: same as place_order
        """
        return self.sign_request('PUT', '/g-orders/create', params)
    
    def amend_order(self, params):
        """Modify an existing order
        params: {
            'symbol': 'BTCUSD',
            'orderID': 'order_id',
            'priceRp': new_price,
            'orderQtyRq': new_quantity
        }
        """
        return self.sign_request('PUT', '/g-orders/replace', params)
    
    def cancel_order(self, params):
        """Cancel an order
        params: {'symbol': 'BTCUSDT', 'orderID': 'xxx', 'posSide': 'Long/Short/Merged'} 
        or {'symbol': 'BTCUSDT', 'clOrdID': 'xxx', 'posSide': 'Long/Short/Merged'}
        """
        return self.sign_request('DELETE', '/g-orders/cancel', params)
    
    def cancel_all_orders(self, params):
        """Cancel all orders
        params: {'symbol': 'BTCUSDT', 'untriggered': False}
        untriggered=false: cancel active orders
        untriggered=true: cancel conditional orders
        """
        return self.sign_request('DELETE', '/g-orders/all', params)
    
    def bulk_cancel_orders(self, params):
        """Bulk cancel orders
        params: {'symbol': 'BTCUSDT', 'orderID': 'id1,id2,id3', 'posSide': 'Long/Short/Merged'}
        """
        return self.sign_request('DELETE', '/g-orders', params)
    
    def get_open_orders(self, params=None):
        """Get open orders
        params: {'symbol': 'BTCUSDT'} (optional)
        """
        return self.sign_request('GET', '/g-orders/activeList', params)
    
    def get_order(self, params):
        """Query order by ID
        params: {'symbol': 'BTCUSD', 'orderID': 'xxx'} or {'symbol': 'BTCUSD', 'clOrdID': 'xxx'}
        """
        return self.sign_request('GET', '/exchange/order/v2/orderList', params)
    
    def get_order_history(self, params):
        """Get order history
        params: {'symbol': 'BTCUSD', 'start': timestamp, 'end': timestamp, 'limit': 100}
        """
        return self.sign_request('GET', '/exchange/order/v2/orderList', params)
    
    def get_user_trades(self, params):
        """Get user trade history
        params: {'symbol': 'BTCUSD', 'start': timestamp, 'end': timestamp, 'limit': 100}
        """
        return self.sign_request('GET', '/exchange/order/v2/tradingList', params)
    
    # Position Endpoints
    def get_positions(self, params=None):
        """Get positions with unrealized PNL
        params: {'currency': 'USDT'} (required)
        """
        return self.sign_request('GET', '/g-accounts/positions', params)
    
    def get_account_positions(self, params=None):
        """Get account and positions
        params: {'currency': 'USDT', 'symbol': 'BTCUSDT'} (currency required)
        """
        return self.sign_request('GET', '/g-accounts/accountPositions', params)
    
    def change_position_leverage(self, params):
        """Set leverage for a position
        params: {
            'symbol': 'BTCUSDT',
            'leverageRr': '10' (for merged/oneway mode),
            'longLeverageRr': '10' (for hedge mode long),
            'shortLeverageRr': '10' (for hedge mode short)
        }
        """
        return self.sign_request('PUT', '/g-positions/leverage', params)
    
    def switch_position_mode(self, params):
        """Switch position mode synchronously (one-way or hedge mode)
        params: {
            'symbol': 'BTCUSDT',
            'targetPosMode': 'Hedged' or 'OneWay'
        }
        """
        return self.sign_request('PUT', '/g-positions/switch-pos-mode-sync', params)
    
    def assign_position_balance(self, params):
        """Assign position balance
        params: {
            'symbol': 'BTCUSD',
            'posBalance': amount,
            'posSide': 'Long' or 'Short'
        }
        """
        return self.sign_request('POST', '/g-positions/assign', params)
    
    # Account Endpoints
    def get_account_positions(self, params=None):
        """Get account and positions info"""
        return self.sign_request('GET', '/accounts/accountPositions', params)
    
    def get_wallets(self, params=None):
        """Get wallet balance
        params: {'currency': 'BTC'} (optional)
        """
        return self.sign_request('GET', '/phemex-user/users/children', params)
    
    def get_account(self, params=None):
        """Get account information
        params: {'currency': 'USDT'} (required)
        """
        return self.sign_request('GET', '/g-accounts/accountPositions', params)

