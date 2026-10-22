import base64
import time
import requests
from typing import Optional

import pyureq

class BackpackSpotApi:
    MAINNET_URL = "https://api.backpack.exchange"
    TESTNET_URL = "https://api.backpack.exchange"

    def __init__(self, api_key="", secret="", timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.timeout = timeout
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

    # ── Signing ───────────────────────────────────────────────────────────────

    def _sign(self, instruction: str, params: dict, method: str) -> dict:
        """
        Build ED25519 signed headers for Backpack.
        Signature string: instruction=X&<sorted_params>&timestamp=T&window=W
        """
        timestamp = str(int(time.time() * 1000))
        window = "5000"

        if params:
            sorted_params = dict(sorted(params.items()))
            query_string = "&".join(f"{k}={v}" for k, v in sorted_params.items())
            signing_string = f"instruction={instruction}&{query_string}&timestamp={timestamp}&window={window}"
        else:
            signing_string = f"instruction={instruction}&timestamp={timestamp}&window={window}"

        try:
            import nacl.signing
            private_key_bytes = base64.b64decode(self.secret)
            signing_key = nacl.signing.SigningKey(private_key_bytes)
            signature = signing_key.sign(signing_string.encode()).signature
            signature_b64 = base64.b64encode(signature).decode()
        except ImportError:
            raise ImportError(
                "PyNaCl is required for ED25519 signatures. "
                "Install with: pip install pynacl"
            )

        return {
            "Content-Type": "application/json; charset=utf-8",
            "X-API-Key": self.api_key,
            "X-Timestamp": timestamp,
            "X-Window": window,
            "X-Signature": signature_b64,
        }

    # ── Transport helpers ─────────────────────────────────────────────────────

    def public_request(self, method: str, path: str, params: dict):
        """Unauthenticated request. GET → query string, POST → JSON body."""
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.scraping.get(
                    url, params=params, timeout=self.timeout, proxies=self.proxies
                )
            else:
                resp = self.scraping.post(
                    url, json=params, timeout=self.timeout, proxies=self.proxies
                )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, instruction: str, params: dict):
        """
        Authenticated request.
        GET/DELETE  → params become query string; auth in headers.
        POST        → params become JSON body; auth in headers.
        """
        headers = self._sign(instruction, params, method)
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.session.get(
                    url, params=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies
                )
            elif method == "DELETE":
                resp = self.session.delete(
                    url, params=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies
                )
            else:
                resp = self.session.post(
                    url, json=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies
                )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ─────────────────────────────

    def get_assets(self, params):
        """GET /api/v1/assets — all supported assets"""
        return self.public_request("GET", "/api/v1/assets", params)

    def get_markets(self, params):
        """GET /api/v1/markets — all markets"""
        return self.public_request("GET", "/api/v1/markets", params)

    def get_market(self, params):
        """GET /api/v1/market — single market. params: {'symbol': ...}"""
        return self.public_request("GET", "/api/v1/market", params)

    def get_ticker(self, params):
        """GET /api/v1/ticker — params: {'symbol': ...}"""
        return self.public_request("GET", "/api/v1/ticker", params)

    def get_tickers(self, params):
        """GET /api/v1/tickers — all tickers"""
        return self.public_request("GET", "/api/v1/tickers", params)

    def get_orderbook(self, params):
        """GET /api/v1/depth — params: {'symbol': ..., 'limit': ...}"""
        return self.public_request("GET", "/api/v1/depth", params)

    def get_trades(self, params):
        """GET /api/v1/trades — params: {'symbol': ..., 'limit': ...}"""
        return self.public_request("GET", "/api/v1/trades", params)

    def get_klines(self, params):
        """
        GET /api/v1/klines
        params: {'symbol': ..., 'interval': ..., 'startTime': ..., 'endTime': ..., 'limit': ...}
        """
        return self.public_request("GET", "/api/v1/klines", params)

    # ── Account (authenticated) — all (self, params) ──────────────────────────

    def get_account(self, params):
        """GET /api/v1/account"""
        return self.sign_request("GET", "/api/v1/account", "accountQuery", params)

    def get_balances(self, params):
        """GET /api/v1/capital — returns dict of {token: {available, locked, staked}}"""
        return self.sign_request("GET", "/api/v1/capital", "balanceQuery", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────────────

    def create_order(self, params):
        """
        POST /api/v1/order
        params: {'symbol':..., 'side':..., 'orderType':..., 'quantity':..., 'price':...,
                 'clientId':..., 'timeInForce':...}
        """
        return self.sign_request("POST", "/api/v1/order", "orderExecute", params)

    def cancel_order(self, params):
        """
        DELETE /api/v1/order
        params: {'symbol':..., 'orderId':...}  or  {'symbol':..., 'clientId':...}
        """
        return self.sign_request("DELETE", "/api/v1/order", "orderCancel", params)

    def cancel_all_orders(self, params):
        """DELETE /api/v1/orders — params: {'symbol':...} or {}"""
        return self.sign_request("DELETE", "/api/v1/orders", "orderCancelAll", params)

    def get_order(self, params):
        """GET /api/v1/order — params: {'orderId':...} or {'clientId':...}"""
        return self.sign_request("GET", "/api/v1/order", "orderQuery", params)

    def get_open_orders(self, params):
        """GET /api/v1/orders — params: {'symbol':...} or {}"""
        return self.sign_request("GET", "/api/v1/orders", "orderQueryAll", params)

    def get_order_history(self, params):
        """
        GET /api/v1/history/orders
        params: {'symbol':..., 'limit':..., 'offset':..., 'from':..., 'to':...}
        """
        return self.sign_request("GET", "/api/v1/history/orders", "orderHistoryQueryAll", params)

    def get_fills(self, params):
        """
        GET /api/v1/history/fills
        params: {'symbol':..., 'limit':..., 'offset':..., 'from':..., 'to':...}
        """
        return self.sign_request("GET", "/api/v1/history/fills", "fillHistoryQueryAll", params)

    # ── Wallet (authenticated) — all (self, params) ───────────────────────────

    def get_deposit_address(self, params):
        """GET /wapi/v1/capital/deposit/address — params: {'blockchain':...}"""
        return self.sign_request("GET", "/wapi/v1/capital/deposit/address", "depositAddressQuery", params)

    def get_deposits(self, params):
        """GET /wapi/v1/capital/deposits — params: {'limit':..., 'offset':...}"""
        return self.sign_request("GET", "/wapi/v1/capital/deposits", "depositQueryAll", params)

    def withdraw(self, params):
        """POST /wapi/v1/capital/withdrawals"""
        return self.sign_request("POST", "/wapi/v1/capital/withdrawals", "withdraw", params)

    def get_withdrawals(self, params):
        """GET /wapi/v1/capital/withdrawals"""
        return self.sign_request("GET", "/wapi/v1/capital/withdrawals", "withdrawalQueryAll", params)
