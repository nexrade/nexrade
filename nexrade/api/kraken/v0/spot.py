import json
import time
import hmac
import hashlib
import base64
import requests
import threading
from urllib.parse import urlencode

class KrakenSpotApi:
    MAINNET_URL = "https://api.kraken.com"
    TESTNET_URL = "https://demo-futures.kraken.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self._last_nonce = 0
        self._nonce_lock = threading.Lock()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def _get_kraken_signature(self, url_path, data, nonce):
        return base64.b64encode(
            hmac.new(
                base64.b64decode(self.api_secret),
                url_path.encode()
                + hashlib.sha256((str(nonce) + data).encode()).digest(),
                hashlib.sha512,
            ).digest()
        ).decode()

    def sign_request(self, method, path, params=None, do_json=False):
        params = params or {}
        
        # Thread-safe nonce generation
        with self._nonce_lock:
            # Keep original microseconds to maintain compatibility
            base_nonce = int(time.time() * 100_000_000)
            
            if base_nonce <= self._last_nonce:
                self._last_nonce += 1
                nonce_int = self._last_nonce
            else:
                nonce_int = max(base_nonce, self._last_nonce + 1)
                self._last_nonce = nonce_int
        
        nonce_str = str(nonce_int)
        params['nonce'] = nonce_str
        
        if do_json:
            content_type = 'application/json; charset=utf-8'
            sign_data = json.dumps(params)
            post_data = None
        else:
            content_type = 'application/x-www-form-urlencoded'
            sign_data = urlencode(params)
            post_data = sign_data
        
        url_path = path
        signature = self._get_kraken_signature(url_path, sign_data, nonce_str)
        
        headers = {
            'API-Key': self.api_key,
            'API-Sign': signature,
            'Content-Type': content_type
        }
        
        url = self.base_url + path
        
        if do_json:
            response = requests.request(method, url, headers=headers, json=params, 
                                    timeout=self.timeout, proxies=self.proxies)
        else:
            response = requests.request(method, url, headers=headers, data=post_data, 
                                    timeout=self.timeout, proxies=self.proxies)
        
        if self.save_header:
            self.header = dict(response.headers)

        return response.json()

    # Market Data endpoints
    def get_system_status(self, params=None):
        return self.public_request('GET', '/0/public/SystemStatus', params)

    def get_assets(self, params=None):
        return self.public_request('GET', '/0/public/Assets', params)

    def get_asset_pairs(self, params=None):
        return self.public_request('GET', '/0/public/AssetPairs', params)
    
    def get_ticker(self, params=None):
        return self.public_request('GET', '/0/public/Ticker', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/0/public/Depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/0/public/Trades', params)
    
    def get_ohlc(self, params):
        return self.public_request('GET', '/0/public/OHLC', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/0/private/AddOrder', params)
    
    def batch_order(self, params):
        return self.sign_request('POST', '/0/private/AddOrderBatch', params, do_json=True)
    
    def cancel_order(self, params):
        return self.sign_request('POST', '/0/private/CancelOrder', params)
    
    def cancel_all_orders(self):
        return self.sign_request('POST', '/0/private/CancelAll')
    
    def cancel_orders(self, params):
        return self.sign_request('POST', '/0/private/CancelOrderBatch', params, do_json=True)
    
    def get_order(self, params):
        return self.sign_request('POST', '/0/private/QueryOrders', params)
    
    def get_open_orders(self, params=None):
        return self.sign_request('POST', '/0/private/OpenOrders', params)
    
    def get_closed_orders(self, params=None):
        return self.sign_request('POST', '/0/private/ClosedOrders', params)

    # Account endpoints
    def get_account_balance(self, params=None):
        return self.sign_request('POST', '/0/private/BalanceEx', params)
    
    def get_trade_balance(self, params=None):
        return self.sign_request('POST', '/0/private/TradeBalance', params)
    
    def get_trade_history(self, params):
        return self.sign_request('POST', '/0/private/TradesHistory', params)

    # Wallet endpoints
    def get_deposit_methods(self, params):
        return self.sign_request('POST', '/0/private/DepositMethods', params)
    
    def get_deposit_addresses(self, params):
        return self.sign_request('POST', '/0/private/DepositAddresses', params)
    
    def get_deposit_status(self, params):
        return self.sign_request('POST', '/0/private/DepositStatus', params)
    
    def withdraw_funds(self, params):
        return self.sign_request('POST', '/0/private/Withdraw', params)
    
    def get_withdrawal_info(self, params):
        return self.sign_request('POST', '/0/private/WithdrawInfo', params)
    
    def get_withdrawal_methods(self, params):
        return self.sign_request('POST', '/0/private/WithdrawMethods', params)
    
    def get_withdrawal_addresses(self, params):
        return self.sign_request('POST', '/0/private/WithdrawAddresses', params)
    
    def get_withdrawal_status(self, params):
        return self.sign_request('POST', '/0/private/WithdrawStatus', params)