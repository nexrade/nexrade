"""ApeX Omni Futures API Client V3.

Base URL: https://omni.apex.exchange
Documentation: https://api-docs.pro.apex.exchange

Authentication:
- Headers: APEX-API-KEY, APEX-SIGNATURE, APEX-TIMESTAMP, APEX-PASSPHRASE
- Signature: HMAC-SHA256 of (timestamp + method + path + dataString) keyed by base64(secret)
- For GET: query params are sorted and appended to path (?k1=v1&k2=v2)
- For POST: body is form-urlencoded with sorted key-value pairs
"""

import base64
import hashlib
import hmac
import time
import pyureq
import requests


class ApexFutureApi:
    MAINNET_URL = "https://omni.apex.exchange"
    TESTNET_URL = "https://testnet.omni.apex.exchange"
    PREFIX = "/api/v3"

    def __init__(self, api_key="", secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session is dedicated for authenticated calls
        self.session = pyureq.Session()

    def _sign(self, method: str, path: str, params: dict, timestamp: str):
        """Build request path, body, and signed headers for ApeX Omni."""
        method_upper = method.upper()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        sorted_items = sorted(clean_params.items(), key=lambda x: str(x[0]))

        if method_upper in ("GET", "DELETE"):
            if sorted_items:
                query_str = '&'.join(f"{k}={v}" for k, v in sorted_items)
                full_path = f"{path}?{query_str}"
            else:
                query_str = ""
                full_path = path
            message_string = timestamp + method_upper + full_path
            body_data = None
        else:
            full_path = path
            data_str = '&'.join(f"{k}={v}" for k, v in sorted_items)
            message_string = timestamp + method_upper + full_path + data_str
            body_data = data_str

        secret_b64 = base64.b64encode(self.secret.encode("utf-8"))
        signature = base64.b64encode(
            hmac.new(secret_b64, message_string.encode("utf-8"), hashlib.sha256).digest()
        ).decode("utf-8")

        headers = {
            "APEX-API-KEY": self.api_key,
            "APEX-SIGNATURE": signature,
            "APEX-TIMESTAMP": timestamp,
            "APEX-PASSPHRASE": self.passphrase,
            "Accept": "application/json",
        }
        if method_upper == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        return full_path, body_data, headers

    def public_request(self, method: str, path: str, params: dict = None):
        """Unauthenticated public request using self.scraping."""
        url = self.base_url + path
        params = params or {}
        clean_params = {k: v for k, v in params.items() if v is not None}
        try:
            if method.upper() == "GET":
                resp = self.scraping.get(
                    url, params=clean_params, timeout=self.timeout, proxies=self.proxies
                )
            else:
                resp = self.scraping.post(
                    url, data=clean_params, timeout=self.timeout, proxies=self.proxies
                )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params: dict = None):
        """Authenticated request using self.session (pyureq.Session)."""
        params = params or {}
        timestamp = str(int(time.time() * 1000))
        full_path, body_data, headers = self._sign(method, path, params, timestamp)
        url = self.base_url + full_path
        try:
            method_upper = method.upper()
            if method_upper == "GET":
                resp = self.session.get(
                    url, headers=headers, timeout=self.timeout, proxies=self.proxies
                )
            elif method_upper == "POST":
                resp = self.session.post(
                    url, data=body_data or "", headers=headers, timeout=self.timeout, proxies=self.proxies
                )
            elif method_upper == "DELETE":
                resp = self.session.delete(
                    url, headers=headers, timeout=self.timeout, proxies=self.proxies
                )
            else:
                resp = self.session.request(
                    method_upper, url, data=body_data, headers=headers, timeout=self.timeout, proxies=self.proxies
                )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market Data (Public) ──────────────────────────────────────────────────

    def get_time(self, params=None):
        """GET /api/v3/time"""
        return self.public_request("GET", self.PREFIX + "/time", params)

    def get_symbols(self, params=None):
        """GET /api/v3/symbols"""
        return self.public_request("GET", self.PREFIX + "/symbols", params)

    def get_depth(self, params):
        """GET /api/v3/depth"""
        return self.public_request("GET", self.PREFIX + "/depth", params)

    def get_trades(self, params):
        """GET /api/v3/trades"""
        return self.public_request("GET", self.PREFIX + "/trades", params)

    def get_klines(self, params):
        """GET /api/v3/klines"""
        return self.public_request("GET", self.PREFIX + "/klines", params)

    def get_ticker(self, params):
        """GET /api/v3/ticker"""
        return self.public_request("GET", self.PREFIX + "/ticker", params)

    def get_all_ticker_info(self, params=None):
        """GET /api/v3/data/all-ticker-info — bulk tickers for every market.

        One request returns ~360 rows (slower, ~8s, but avoids a per-symbol
        fan-out). Same endpoint  uses for fetchTickers.
        """
        return self.public_request("GET", self.PREFIX + "/data/all-ticker-info", params)

    def get_history_funding(self, params):
        """GET /api/v3/history-funding"""
        return self.public_request("GET", self.PREFIX + "/history-funding", params)

    # ── Account & Positions (Private) ─────────────────────────────────────────

    def get_account(self, params=None):
        """GET /api/v3/account"""
        return self.sign_request("GET", self.PREFIX + "/account", params)

    def get_account_balance(self, params=None):
        """GET /api/v3/account-balance"""
        return self.sign_request("GET", self.PREFIX + "/account-balance", params)

    def set_initial_margin_rate(self, params):
        """POST /api/v3/set-initial-margin-rate"""
        return self.sign_request("POST", self.PREFIX + "/set-initial-margin-rate", params)

    # ── Orders & Trades (Private) ─────────────────────────────────────────────

    def place_order(self, params):
        """POST /api/v3/order"""
        return self.sign_request("POST", self.PREFIX + "/order", params)

    def cancel_order(self, params):
        """POST /api/v3/delete-order"""
        return self.sign_request("POST", self.PREFIX + "/delete-order", params)

    def cancel_order_by_client_id(self, params):
        """POST /api/v3/delete-client-order-id"""
        return self.sign_request("POST", self.PREFIX + "/delete-client-order-id", params)

    def cancel_all_orders(self, params=None):
        """POST /api/v3/delete-open-orders"""
        return self.sign_request("POST", self.PREFIX + "/delete-open-orders", params)

    def cancel_batch_orders(self, params):
        """POST /api/v3/delete-orders"""
        return self.sign_request("POST", self.PREFIX + "/delete-orders", params)

    def get_order(self, params):
        """GET /api/v3/order"""
        return self.sign_request("GET", self.PREFIX + "/order", params)

    def get_order_by_client_id(self, params):
        """GET /api/v3/order-by-client-order-id"""
        return self.sign_request("GET", self.PREFIX + "/order-by-client-order-id", params)

    def get_open_orders(self, params=None):
        """GET /api/v3/open-orders"""
        return self.sign_request("GET", self.PREFIX + "/open-orders", params)

    def get_history_orders(self, params=None):
        """GET /api/v3/history-orders"""
        return self.sign_request("GET", self.PREFIX + "/history-orders", params)

    def get_fills(self, params=None):
        """GET /api/v3/fills"""
        return self.sign_request("GET", self.PREFIX + "/fills", params)

    def get_historical_pnl(self, params=None):
        """GET /api/v3/historical-pnl"""
        return self.sign_request("GET", self.PREFIX + "/historical-pnl", params)
