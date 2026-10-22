import json
import time
import hmac
import hashlib
import base64
import requests
import threading
from urllib.parse import urlencode

import pyureq

class KrakenSpotApi:
    MAINNET_URL = "https://api.kraken.com"
    TESTNET_URL = "https://api.kraken.com"

    # Class-level nonce state shared across all instances with the same API key.
    # Prevents "EAPI:Invalid nonce" when multiple SDK instances are created
    # with identical credentials (each would otherwise have an independent
    # counter starting from 0, causing out-of-order nonces server-side).
    _shared_nonce_locks = {}   # api_key → threading.Lock
    _shared_last_nonces = {}   # api_key → int
    _registry_lock = threading.Lock()
    TIME_SYNC_INTERVAL = 60    # seconds between re-syncs against /0/public/Time

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False, enable_time_sync=False):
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
        self.enable_time_sync = enable_time_sync
        self._time_offset = 0.0        # Kraken server time − local time (seconds)
        self._last_time_sync = 0.0     # 0 forces a sync before the first nonce when enabled
        # Per-instance fallback (used only when api_key is empty/public calls)
        self._last_nonce = 0
        self._nonce_lock = threading.Lock()
        # Resolve shared nonce state for this api_key
        key = api_key or ""
        with KrakenSpotApi._registry_lock:
            if key not in KrakenSpotApi._shared_nonce_locks:
                KrakenSpotApi._shared_nonce_locks[key] = threading.Lock()
                KrakenSpotApi._shared_last_nonces[key] = 0
        self._shared_lock = KrakenSpotApi._shared_nonce_locks[key]
        self._shared_nonce_key = key

    def _sync_time_offset(self):
        """Measure local-clock skew against Kraken server time (public, no auth).

        offset = server_s − (before + after) / 2 in seconds; the round-trip
        midpoint cancels request latency. Nonces are then derived from the corrected clock
        so a drifting OS clock no longer emits nonces below the last value
        the server saw (EAPI:Invalid nonce).
        """
        try:
            before = time.time()
            response = self.scraping.request("GET", self.base_url + "/0/public/Time", timeout=self.timeout, proxies=self.proxies)
            after = time.time()
            result = (response.json().get("result") or {})
            server_s = float(result.get("time") or 0)
            if server_s > 0:
                self._time_offset = server_s - (before + after) / 2
        except Exception:
            pass  # keep the previous offset (or 0 if never synced)
        self._last_time_sync = time.time()
        return self._time_offset

    def _current_time_seconds(self):
        """Server-corrected clock when `enable_time_sync` is set, else the
        original raw local clock (default — no extra HTTP call, no behavior change).
        """
        if not self.enable_time_sync:
            return time.time()
        if time.time() - self._last_time_sync >= self.TIME_SYNC_INTERVAL:
            self._sync_time_offset()
        return time.time() + self._time_offset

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
        
        # Thread-safe nonce generation using class-level shared state.
        # All instances with the same api_key share one monotonic counter,
        # preventing "EAPI:Invalid nonce" from concurrent/multi-instance usage.
        # The time base is read outside the lock (a sync HTTP call must not
        # serialize all signed traffic); the max() below still guarantees
        # strict monotonicity regardless of compute order.
        base_nonce = int(self._current_time_seconds() * 100_000_000)
        with self._shared_lock:
            last = KrakenSpotApi._shared_last_nonces[self._shared_nonce_key]
            if base_nonce <= last:
                last += 1
            else:
                last = max(base_nonce, last + 1)
            KrakenSpotApi._shared_last_nonces[self._shared_nonce_key] = last
            nonce_int = last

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
            # Send the EXACT bytes that were signed. pyureq's ``json=`` emits
            # compact JSON (``{"a":1}``), while Kraken signs
            # ``json.dumps(params)`` (``{"a": 1}``) — so the signed string
            # goes on the wire verbatim instead.
            response = self.session.request(method, url, headers=headers, data=sign_data,
                                    timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers, data=post_data,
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