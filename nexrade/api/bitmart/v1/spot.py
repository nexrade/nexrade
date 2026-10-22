import json
import orjson
import time
import hmac
import hashlib
from urllib.parse import urlencode
import requests

import pyureq


class BitmartSpotApi:
    MAINNET_URL = "https://api-cloud-v2.bitmart.com"
    TESTNET_URL = "https://api-cloud-v2.bitmart.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        if method == 'GET':
            response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        else:
            response = self.scraping.request(method, url, headers=headers, json=params, timeout=self.timeout)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def sign_request(self, method, path, params=None):
        timestamp = str(int(time.time() * 1000))
        body = None
        url = self.base_url + path

        if method == 'GET' and params:
            # For GET: timestamp#memo#queryString
            query_string = urlencode(params)
            sign_payload = f'{timestamp}#{self.passphrase}#{query_string}'
            # Build the URL by hand so the query string on the wire is
            # byte-for-byte the one that was signed.
            url = f'{url}?{query_string}'
        elif method == 'POST' and params:
            # For POST: timestamp#memo#body
            # CRITICAL: Use the exact same body string for both signature and request
            body = orjson.dumps(params).decode('utf-8')  # No spaces
            sign_payload = f'{timestamp}#{self.passphrase}#{body}'
        else:
            # No params
            sign_payload = f'{timestamp}#{self.passphrase}#'

        signature = hmac.new(
            self.api_secret.encode(),
            sign_payload.encode(),
            hashlib.sha256
        ).hexdigest()

        headers = {
            'X-BM-KEY': self.api_key,
            'X-BM-SIGN': signature,
            'X-BM-TIMESTAMP': timestamp,
            'Content-Type': 'application/json'
        }

        if method == 'GET':
            # The query string is already part of the URL.
            response = self.session.request(method, url, headers=headers,
                                             timeout=self.timeout, proxies=self.proxies)
        else:
            # For POST, send the EXACT body string we used for signature
            response = self.session.request(method, url, headers=headers, data=body,
                                             timeout=self.timeout, proxies=self.proxies)

        if self.save_header:
            self.header = dict(response.headers)

        return response.json()

    # System/Server endpoints
    def fetch_time(self, params=None):
        """Get server time"""
        return self.public_request('GET', '/system/time', params)
    
    def fetch_status(self, params=None):
        """Get system status"""
        return self.public_request('GET', '/system/service', params)

    # Market Data endpoints 
    def fetch_markets(self, params=None):
        """Get trading symbols """
        return self.public_request('GET', '/spot/v1/symbols', params)
    
    def get_symbols(self):
        """Legacy method - use fetch_markets"""
        return self.fetch_markets()
    
    def get_currencies(self, params=None):
        """Get currency details"""
        return self.public_request('GET', '/spot/v1/currencies', params)
    
    def get_symbol_details(self):
        """Get symbol details"""
        return self.public_request('GET', '/spot/v1/symbols/details')
    
    def get_orderbook(self, params):
        """Get orderbook V3 - uses /spot/quotation/v3/books
        Response: data.asks=[[price,amount],...], data.bids=[[price,amount],...]
        """
        return self.public_request('GET', '/spot/quotation/v3/books', params)

    def get_orderbook_v1(self, params):
        """Get orderbook V1 (legacy) - uses /spot/v1/symbols/book
        Response: data.buys=[{price,amount},...], data.sells=[{price,amount},...]
        """
        return self.public_request('GET', '/spot/v1/symbols/book', params)

    def fetch_trades(self, params):
        """Get recent trades V3 
        Response: data=[[symbol, ts, price, size, side],...]
        """
        return self.public_request('GET', '/spot/quotation/v3/trades', params)

    def get_trades(self, params):
        """Legacy method - use fetch_trades"""
        return self.fetch_trades(params)

    def fetch_ohlcv(self, params):
        """Get latest OHLCV/kline data V3 
        Params: symbol, step(minutes), limit(max 200)
        Response: data=[[t,o,h,l,c,v,qv],...]
        """
        return self.public_request('GET', '/spot/quotation/v3/lite-klines', params)

    def fetch_history_klines(self, params):
        """Get history OHLCV/kline data V3
        Params: symbol, before(ts seconds), after(ts seconds), step(minutes), limit(max 200)
        Response: data=[[t,o,h,l,c,v,qv],...]
        """
        return self.public_request('GET', '/spot/quotation/v3/klines', params)

    def get_klines(self, params):
        """Legacy method - use fetch_ohlcv or fetch_history_klines"""
        return self.fetch_ohlcv(params)
    
    def fetch_ticker(self, params=None):
        """Get single ticker """
        return self.public_request('GET', '/spot/v1/ticker', params)
    
    def fetch_tickers(self, params=None):
        """Get all tickers (v3)
        Response: data=[[symbol, last, v_24h, qv_24h, open_24h, high_24h, low_24h, fluctuation,
                         bid_px, bid_sz, ask_px, ask_sz, ts], ...]
        """
        return self.public_request('GET', '/spot/quotation/v3/tickers', params)
    
    def get_tickers(self, params=None):
        """Legacy method - use fetch_tickers"""
        return self.fetch_tickers(params)

    # Trading endpoints 
    def create_order(self, params):
        """Create new order 
        Params: symbol, side(buy/sell), type(limit/market), size, price, client_order_id(optional)
        """
        return self.sign_request('POST', '/spot/v2/submit_order', params)

    def batch_orders(self, params):
        """Place batch orders using V4 API (up to 10 orders)
        Params: symbol, orderParams[{clientOrderId, size, price, side, type}], recvWindow(optional)
        Response: data.orderIds=[]
        """
        return self.sign_request('POST', '/spot/v4/batch_orders', params)
    
    def create_market_buy_order(self, params):
        """Create market buy order"""
        order_params = {**params, 'type': 'market', 'side': 'buy'}
        return self.create_order(order_params)
    
    def create_market_sell_order(self, params):
        """Create market sell order"""
        order_params = {**params, 'type': 'market', 'side': 'sell'}
        return self.create_order(order_params)
    
    def create_limit_buy_order(self, params):
        """Create limit buy order"""
        order_params = {**params, 'type': 'limit', 'side': 'buy'}
        return self.create_order(order_params)
    
    def create_limit_sell_order(self, params):
        """Create limit sell order"""
        order_params = {**params, 'type': 'limit', 'side': 'sell'}
        return self.create_order(order_params)
    
    def cancel_order(self, params):
        """Cancel order """
        return self.sign_request('POST', '/spot/v3/cancel_order', params)
    
    def batch_cancel_order(self, params):
        return self.sign_request('POST', '/spot/v4/cancel_orders', params)
    
    def cancel_all_orders(self, params):
        """Cancel all orders"""
        return self.sign_request('POST', '/spot/v1/cancel_orders', params)
    
    def fetch_order(self, params):
        """Get order details """
        return self.sign_request('GET', '/spot/v1/order_detail', params)
    
    def get_order(self, params):
        """Legacy method - use fetch_order"""
        return self.fetch_order(params)
    
    def get_open_orders(self, params):
        """Legacy method - use fetch_open_orders"""
        return self.sign_request('POST', '/spot/v4/query/open-orders', params)
    
    def fetch_closed_orders(self, params):
        """Get closed orders"""
        return self.sign_request('POST', '/spot/v1/order_history', params)
    
    def fetch_orders(self, params):
        """Get all orders (open + closed)"""
        return self.sign_request('POST', '/spot/v1/order_history', params)
    
    def fetch_my_trades(self, params):
        """Get account trade history """
        return self.sign_request('POST', '/spot/v4/query/trades', params)
    
    def get_order_history(self, params):
        """Legacy method - use fetch_my_trades"""
        return self.fetch_my_trades(params)

    # Account endpoints 
    def fetch_balance(self, params=None):
        """Get account balance """
        return self.sign_request('GET', '/spot/v1/wallet', params)
    
    def get_account_balance(self):
        """Legacy method - use fetch_balance"""
        return self.fetch_balance()
    
    def fetch_trading_fees(self, params=None):
        """Get trading fees"""
        return self.sign_request('GET', '/spot/v1/trade_fee', params)
    
    def fetch_deposit_address(self, params):
        """Get deposit address """
        return self.sign_request('GET', '/spot/v1/deposit_address', params)
    
    def get_deposit_address(self, params):
        """Legacy method - use fetch_deposit_address"""
        return self.fetch_deposit_address(params)
    
    def fetch_deposits(self, params=None):
        """Get deposit history """
        return self.sign_request('GET', '/spot/v1/deposit_history', params)
    
    def get_deposit_history(self, params=None):
        """Legacy method - use fetch_deposits"""
        return self.fetch_deposits(params)
    
    def fetch_withdrawals(self, params=None):
        """Get withdrawal history """
        return self.sign_request('GET', '/spot/v1/withdraw_history', params)
    
    def get_withdrawal_history(self, params=None):
        """Legacy method - use fetch_withdrawals"""
        return self.fetch_withdrawals(params)
    
    def withdraw(self, params):
        """Make withdrawal """
        return self.sign_request('POST', '/spot/v1/submit_withdraw', params)

    def fetch_deposit_withdraw_fees(self, params=None):
        """Get deposit/withdrawal fees"""
        return self.sign_request('GET', '/spot/v1/withdraw_charge', params)
    
    def fetch_positions(self, params=None):
        """Get account positions"""
        return self.sign_request('GET', '/spot/v1/wallet', params)
    
    def fetch_funding_history(self, params=None):
        """Get funding history"""
        return self.sign_request('GET', '/spot/v1/deposit_history', params)
    
    # V4 API endpoints (newer)
    def fetch_open_orders_v4(self, params=None):
        """Get open orders using V4 API (no symbol required)"""
        return self.sign_request('POST', '/spot/v4/query/open-orders', params)
    
    def fetch_my_trades_v4(self, params=None):
        """Get trade history using V4 API (no symbol required)"""
        return self.sign_request('POST', '/spot/v4/query/trades', params)
    
    def fetch_order_history_v4(self, params=None):
        """Get order history using V4 API"""
        return self.sign_request('POST', '/spot/v4/query/history-orders', params)