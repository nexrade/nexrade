import json
import time
import hmac
import hashlib
# import requests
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

class BybitSpotApi:
    MAINNET_URL = "https://api.bybit.com"
    TESTNET_URL = "https://api-testnet.bybit.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False, enable_time_sync=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()
        self.enable_time_sync = enable_time_sync
        self._time_offset = 0          # Bybit server time − local time (ms)
        self._last_time_sync = 0.0     # 0 forces a sync before the first signed call

    TIME_SYNC_INTERVAL = 60  # seconds between re-syncs against /v5/market/time

    def _sync_time_offset(self):
        """Measure local-clock skew against Bybit server time.

        offset = server_ms − (before + after) / 2 — the round-trip midpoint
        cancels request latency. Signed timestamps then use local + offset,
        so a drifting OS clock no longer trips retCode 10002
        ("check your server timestamp or recv_window").
        """
        try:
            before = int(time.time() * 1000)
            response = self.scraping.request("GET", self.base_url + "/v5/market/time", timeout=self.timeout, proxies=self.proxies)
            after = int(time.time() * 1000)
            server_ms = int(response.json().get("time") or 0)
            if server_ms > 0:
                self._time_offset = server_ms - (before + after) // 2
        except Exception:
            pass  # keep the previous offset (or 0 if never synced)
        self._last_time_sync = time.time()
        return self._time_offset

    def _current_timestamp_ms(self):
        """Server-corrected timestamp when `enable_time_sync` is set, else the
        original raw local clock (default — no extra HTTP call, no behavior change).
        """
        if not self.enable_time_sync:
            return int(time.time() * 1000)
        if time.time() - self._last_time_sync >= self.TIME_SYNC_INTERVAL:
            self._sync_time_offset()
        return int(time.time() * 1000) + self._time_offset

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        params = params or {}
        params['category'] = 'spot'  # Add spot category for V5 API
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()


    def sign_request_post_json(self, method, path, params=None):
        """Special handler for POST requests that need JSON body preserved"""
        timestamp = str(self._current_timestamp_ms())
        recv_window = '5000'
        
        # Prepare JSON payload without modifying it
        json_payload = json.dumps(params)
        
        # Create signature string (timestamp + API key + recv_window + JSON payload)
        signature_base = timestamp + self.api_key + recv_window + json_payload
        
        signature = hmac.new(
            self.api_secret.encode(),
            signature_base.encode(),
            hashlib.sha256
        ).hexdigest()
        
        # Headers for POST with authentication
        headers = {
            'Content-Type': 'application/json',
            'X-BAPI-API-KEY': self.api_key,
            'X-BAPI-TIMESTAMP': timestamp,
            'X-BAPI-RECV-WINDOW': recv_window,
            'X-BAPI-SIGN': signature
        }
        
        # Make POST request with JSON payload
        url = self.base_url + path
        response = self.session.post(url, data=json_payload, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def sign_request(self, method, path, params=None):
        
        
        timestamp = str(self._current_timestamp_ms())
        params = params or {}
        params.update({
            'api_key': self.api_key,
            'timestamp': timestamp,
            'category': 'spot'  # Add spot category for V5 API
        })
        
        # Sort parameters by key
        sorted_params = dict(sorted(params.items()))
        query_string = urlencode(sorted_params)
        
        # Create signature
        signature = hmac.new(
            self.api_secret.encode(),
            query_string.encode(),
            hashlib.sha256
        ).hexdigest()

        params['sign'] = signature
        
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        url = self.base_url + path
        
        if method == 'GET':
            response = self.session.request(method, url, params=params, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, json=params, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    
    def get_instruments(self, params=None):
        return self.public_request('GET', '/v5/market/instruments-info', params)
    
    # Market Data endpoints
    def get_klines(self, params):
        return self.public_request('GET', '/v5/market/kline', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/v5/market/orderbook', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/v5/market/tickers', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/v5/market/recent-trade', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/v5/order/create', params)
    
    def batch_orders(self, params):
        return self.sign_request_post_json('POST', '/v5/order/create-batch', params)
    
    def cancel_order(self, params):
        return self.sign_request('POST', '/v5/order/cancel', params)
    
    def cancel_batch_orders(self, params):
        return self.sign_request_post_json('POST', '/v5/order/cancel-batch', params)
    
    def get_order(self, params):
        return self.sign_request('GET', '/v5/order/history', params)
    
    def get_open_orders(self, params):
        params['orderStatus'] = 'New,PartiallyFilled'
        return self.sign_request('GET', '/v5/order/realtime', params)
    
    def get_order_history(self, params):
        params['orderStatus'] = 'Filled,Cancelled'
        return self.sign_request('GET', '/v5/order/history', params)
    
    def get_execution_trade(self,params):
        return self.sign_request('GET', '/v5/execution/list', params)

    # Account endpoints
    def get_wallet_balance(self, params=None):
        return self.sign_request('GET', '/v5/account/wallet-balance', params)
    
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/v5/account/info', params)
    
    def get_transaction_log(self, params):
        return self.sign_request('GET', '/v5/account/transaction-log', params)
    
    def get_currencies(self, params):
        return self.sign_request('GET', '/v5/asset/coin/query-info', params)



    # Wallet endpoints
    def get_deposit_address(self, params):
        coin = params.pop('coin')
        return self.sign_request('GET', f'/v5/asset/deposit/address', {'coin': coin, **params})
    
    def withdraw(self, params):
        return self.sign_request('POST', '/v5/asset/withdraw/create', params)

    def inter_transfer(self, params):
        # V5 JSON-body signed (X-BAPI-SIGN header), not the legacy query-style
        # sign_request. category is NOT required here — inter-transfer only
        # needs transferId/fromAccountType/toAccountType/coin/amount.
        return self.sign_request_post_json('POST', '/v5/asset/transfer/inter-transfer', params)