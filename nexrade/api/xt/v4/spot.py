import json
import orjson
import time
import hmac
import hashlib

# import requests
import requests
from urllib.parse import urlencode
import sys
import os
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 


class XtSpotApi:
    MAINNET_URL = "https://sapi.xt.com"
    TESTNET_URL = "https://sapi.xt.com"  # XT has no public testnet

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


    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        timestamp = str(int(time.time() * 1000))  # XT uses milliseconds
        params = params or {}

        # Create query string for GET and DELETE requests
        query_string = ''
        payload_string = ''

        # For GET and DELETE requests, parameters go in the query string
        if method in ['GET', 'DELETE']:
            if params:
                query_string = urlencode(sorted(params.items()))
        else:
            # For other requests (POST, PUT), convert params to JSON string
            payload_string = orjson.dumps(params).decode('utf-8') if params else ''

        # Build header string X (sorted alphabetically)
        header_params = {
            'validate-algorithms': 'HmacSHA256',
            'validate-appkey': self.api_key,
            'validate-recvwindow': '60000',
            'validate-timestamp': timestamp
        }
        header_string = '&'.join([f"{k}={v}" for k, v in sorted(header_params.items())])

        # Build request string Y
        if method in ['GET', 'DELETE'] and query_string:
            request_string = f'#{method}#{path}#{query_string}'
        elif payload_string:
            request_string = f'#{method}#{path}#{payload_string}'
        else:
            request_string = f'#{method}#{path}'

        # Combine X + Y for signature
        sign_payload = header_string + request_string

        # Generate the signature using HMAC-SHA256
        signature = hmac.new(
            self.api_secret.encode(),
            sign_payload.encode(),
            hashlib.sha256
        ).hexdigest()

        # Create headers
        headers = {
            'validate-algorithms': 'HmacSHA256',
            'validate-appkey': self.api_key,
            'validate-recvwindow': '60000',
            'validate-timestamp': timestamp,
            'validate-signature': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

        # Create URL
        url = self.base_url + path

        # For GET and DELETE requests, append query string to URL
        if method in ['GET', 'DELETE'] and query_string:
            url = f"{url}?{query_string}"
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:
            # For other methods like POST and PUT
            if payload_string:
                response = self.session.request(method, url, headers=headers, data=payload_string, timeout=self.timeout, proxies=self.proxies)
            else:
                response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)

        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # Market Data endpoints
    def get_symbols(self, params=None):
        """Get all trading symbols"""
        return self.public_request('GET', '/v4/public/symbol', params)
    
    def get_ticker(self, params=None):
        """Get ticker information"""
        return self.public_request('GET', '/v4/public/ticker', params)
    
    def get_depth(self, params):
        """Get order book depth"""
        return self.public_request('GET', '/v4/public/depth', params)
    
    def get_trades(self, params):
        """Get recent trades"""
        return self.public_request('GET', '/v4/public/trade/recent', params)
    
    def get_klines(self, params):
        """Get candlestick data"""
        return self.public_request('GET', '/v4/public/kline', params)
    
    def get_24hr_ticker(self, params=None):
        """Get 24hr ticker statistics"""
        return self.public_request('GET', '/v4/public/ticker/24h', params)

    # Trading endpoints
    def create_order(self, params):
        """Create a new order"""
        return self.sign_request('POST', '/v4/order', params)
    
    def cancel_order(self, params):
        """Cancel an order"""
        return self.sign_request('DELETE', '/v4/order', params)
    
    def cancel_orders(self, params):
        """Cancel multiple orders"""
        return self.sign_request('DELETE', '/v4/order/batch', params)
    
    def cancel_all_orders(self, params):
        """Cancel all orders"""
        return self.sign_request('DELETE', '/v4/order/all', params)
    
    def get_order(self, params):
        """Get order details"""
        return self.sign_request('GET', '/v4/order', params)
    
    def get_open_orders(self, params=None):
        """Get open orders"""
        return self.sign_request('GET', '/v4/open-order', params)
    
    def get_order_history(self, params=None):
        """Get order history"""
        return self.sign_request('GET', '/v4/order/history', params)
    
    def get_trade_history(self, params=None):
        """Get trade history"""
        return self.sign_request('GET', '/v4/trade', params)

    # Account endpoints
    def get_account_info(self, params=None):
        """Get account information"""
        return self.sign_request('GET', '/v4/balances', params)
    
    def get_balance(self, params=None):
        """Get account balance"""
        return self.sign_request('GET', '/v4/balance', params)

    # Wallet endpoints
    def get_deposit_address(self, params):
        """Get deposit address"""
        return self.sign_request('GET', '/v4/deposit/address', params)
    
    def get_deposit_history(self, params=None):
        """Get deposit history"""
        return self.sign_request('GET', '/v4/deposit/history', params)
    
    def get_withdraw_history(self, params=None):
        """Get withdrawal history"""
        return self.sign_request('GET', '/v4/withdraw/history', params)
    
    def withdraw(self, params):
        """Submit a withdrawal request"""
        return self.sign_request('POST', '/v4/withdraw', params)
    
    def get_currencies(self, params=None):
        """Get supported currencies"""
        return self.public_request('GET', '/v4/public/currencies', params)

    # Additional XT-specific endpoints
    def get_server_time(self):
        """Get server time"""
        return self.public_request('GET', '/v4/public/time')
    
    def get_exchange_info(self):
        """Get exchange information"""
        return self.public_request('GET', '/v4/public/symbol')
    
    def get_asset_detail(self, params=None):
        """Get asset details"""
        return self.sign_request('GET', '/v4/asset/detail', params)
    
    def get_transfer_history(self, params=None):
        """Get transfer history"""
        return self.sign_request('GET', '/v4/transfer/history', params)
    
    def internal_transfer(self, params):
        """Internal transfer between accounts"""
        return self.sign_request('POST', '/v4/transfer', params)
    
    def batch_order(self, params):
        """Place multiple orders in a single request"""
        return self.sign_request('POST', '/v4/batch-order', params)

    def get_ticker_book(self, params=None):
        """Get best bid/ask price ticker (bp, bq, ap, aq)"""
        return self.public_request('GET', '/v4/public/ticker/book', params)

    def get_listen_key(self):
        """Get listen key for user data stream"""
        return self.sign_request('POST', '/v4/listenKey')

    def ping_listen_key(self, params):
        """Ping/Keep-alive a listen key"""
        return self.sign_request('PUT', '/v4/listenKey', params)

    def close_listen_key(self, params):
        """Close a listen key"""
        return self.sign_request('DELETE', '/v4/listenKey', params)
