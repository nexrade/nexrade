import json
import orjson
import time
import requests
import hmac
import base64
import datetime
from hashlib import sha256
from urllib.parse import urlencode

import pyureq

class BybitFutureApi:
    MAINNET_URL = "https://api.bybit.com"
    TESTNET_URL = "https://api-testnet.bybit.com"

    def __init__(self, api_key, api_secret, passphrase, timeout=20, scraping=requests, proxies=None, testnet=False, enable_time_sync=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.passphrase = passphrase
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.enable_time_sync = enable_time_sync
        self._time_offset = 0          # Bybit server time − local time (ms)
        self._last_time_sync = 0.0     # 0 forces a sync before the first signed call

    RECV_WINDOW = '5000'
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

    def _hmac_sign(self, payload: str) -> str:
        return hmac.new(
            bytes(self.api_secret, "utf-8"),
            bytes(payload, "utf-8"),
            sha256
        ).hexdigest()

    def public_request(self, method, path, params=None):
        """Make public request without authentication"""
        url = self.base_url + path
        headers = {'Content-Type': 'application/json'}
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        """Make authenticated request.

        Bybit V5 signature prehash:
          GET  : timestamp + apiKey + recvWindow + queryString   (sorted by key to match URL)
          POST : timestamp + apiKey + recvWindow + jsonBody      (must be byte-identical to sent body)
        """
        url = self.base_url + path
        timestamp = str(self._current_timestamp_ms())
        recv_window = self.RECV_WINDOW

        if method.upper() == "GET":
            # Build query string in the exact order we'll send to the server.
            query_str = urlencode(params) if params else ""
            prehash = f"{timestamp}{self.api_key}{recv_window}{query_str}"
            signature = self._hmac_sign(prehash)
            headers = {
                'Content-Type': 'application/json',
                'X-BAPI-API-KEY': self.api_key,
                'X-BAPI-SIGN': signature,
                'X-BAPI-TIMESTAMP': timestamp,
                'X-BAPI-RECV-WINDOW': recv_window,
            }
            final_url = f"{url}?{query_str}" if query_str else url
            # The URL is hand-built so the signed query string reaches the wire
            # byte-for-byte — pyureq passes a pre-built query through verbatim.
            response = self.session.request("GET", final_url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:
            # Serialize once; sign and send the exact same bytes.
            body_str = orjson.dumps(params if params is not None else {}).decode("utf-8")
            prehash = f"{timestamp}{self.api_key}{recv_window}{body_str}"
            signature = self._hmac_sign(prehash)
            headers = {
                'Content-Type': 'application/json',
                'X-BAPI-API-KEY': self.api_key,
                'X-BAPI-SIGN': signature,
                'X-BAPI-TIMESTAMP': timestamp,
                'X-BAPI-RECV-WINDOW': recv_window,
            }
            # ``data=`` a string sends the exact bytes that were signed.
            response = self.session.request(method.upper(), url, headers=headers, data=body_str, timeout=self.timeout, proxies=self.proxies)

        return response.json()

    # Market Data Methods
    def get_kline(self, params):
        return self.public_request("GET", "/v5/market/kline", params)

    def get_mark_price_kline(self, params):
        return self.public_request("GET", "/v5/market/mark-price-kline", params)

    def get_index_price_kline(self, params):
        return self.public_request("GET", "/v5/market/index-price-kline", params)

    def get_instruments_info(self, params):
        return self.public_request("GET", "/v5/market/instruments-info", params)

    def get_orderbook(self, params):
        return self.public_request("GET", "/v5/market/orderbook", params)

    def get_tickers(self, params):
        return self.public_request("GET", "/v5/market/tickers", params)

    def get_funding_rate_history(self, params):
        return self.public_request("GET", "/v5/market/funding/history", params)

    def get_trades(self, params):
        """Recent public trades (a.k.a. recent-trade).
        Requires `category` and `symbol` in params."""
        return self.public_request("GET", "/v5/market/recent-trade", params)

    # Trade Methods
    def place_order(self, params):
        return self.sign_request("POST", "/v5/order/create", params)

    def amend_order(self, params):
        return self.sign_request("POST", "/v5/order/amend", params)

    def cancel_order(self, params):
        return self.sign_request("POST", "/v5/order/cancel", params)

    def get_open_orders(self, params):
        return self.sign_request("GET", "/v5/order/realtime", params)

    def cancel_all_orders(self, params):
        return self.sign_request("POST", "/v5/order/cancel-all", params)

    def get_order_history(self, params):
        return self.sign_request("GET", "/v5/order/history", params)

    # Position Methods
    def get_positions(self, params):
        return self.sign_request("GET", "/v5/position/list", params)

    def set_leverage(self, params):
        return self.sign_request("POST", "/v5/position/set-leverage", params)

    def set_trading_stop(self, params):
        return self.sign_request("POST", "/v5/position/trading-stop", params)
    
    def get_close_pnl(self, params):
        return self.sign_request("GET", "/v5/position/closed-pnl", params)

    # Account Methods
    def get_wallet_balance(self, params):
        return self.sign_request("GET", "/v5/account/wallet-balance", params)

    def get_account_info(self, params):
        return self.sign_request("GET", "/v5/account/info", params)

    def get_fee_rates(self, params):
        return self.sign_request("GET", "/v5/account/fee-rate", params)

    # Asset Methods
    def get_coin_exchange_records(self, params):
        return self.sign_request("GET", "/v5/asset/exchange/order-record", params)

    def get_delivery_record(self, params):
        return self.sign_request("GET", "/v5/asset/delivery-record", params)

    def get_settlement_record(self, params):
        return self.sign_request("GET", "/v5/asset/settlement-record", params)

   