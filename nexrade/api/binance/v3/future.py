import hmac
import time
import requests
from hashlib import sha256
from urllib.parse import urlencode

import pyureq


class BinanceFutureApi:
    """Binance USDⓈ-M Futures REST client.

    Auth: HMAC-SHA256 over the URL-encoded query string (incl. timestamp & recvWindow).
    Signed requests put params in the query string for GET/DELETE/PUT and in either
    query or body for POST — Binance accepts both. We always pass via query for
    consistency with the signature payload.
    """

    MAINNET_URL = "https://fapi.binance.com"
    TESTNET_URL = "https://testnet.binancefuture.com"
    RECV_WINDOW = 5000

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase  # unused by Binance; kept for signature parity
        self.timeout = timeout
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    # ── Internal helpers ────────────────────────────────────────────────────
    def _sign(self, query_str: str) -> str:
        return hmac.new(
            self.secret.encode("utf-8"),
            query_str.encode("utf-8"),
            sha256,
        ).hexdigest()

    def public_request(self, method: str, path: str, params=None):
        url = self.base_url + path
        try:
            resp = self.scraping.request(
                method.upper(), url,
                params=params or {},
                timeout=self.timeout,
                proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params=None):
        url = self.base_url + path
        params = dict(params or {})
        params["timestamp"] = int(time.time() * 1000)
        params.setdefault("recvWindow", self.RECV_WINDOW)
        query_str = urlencode(params, doseq=True)
        signature = self._sign(query_str)
        final_url = f"{url}?{query_str}&signature={signature}"
        headers = {"X-MBX-APIKEY": self.api_key}
        try:
            # The URL is hand-built so the signed query string reaches the wire
            # byte-for-byte — pyureq passes a pre-built query through verbatim.
            resp = self.session.request(
                method.upper(), final_url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) ────────────────────────────────────────────────
    def get_orderbook(self, params):
        return self.public_request("GET", "/fapi/v1/depth", params)

    def get_book_ticker(self, params):
        return self.public_request("GET", "/fapi/v1/ticker/bookTicker", params)

    def get_tickers(self, params):
        return self.public_request("GET", "/fapi/v1/ticker/24hr", params)

    def get_instruments_info(self, params=None):
        return self.public_request("GET", "/fapi/v1/exchangeInfo", params)

    def get_kline(self, params):
        return self.public_request("GET", "/fapi/v1/klines", params)

    def get_funding_rate(self, params):
        return self.public_request("GET", "/fapi/v1/premiumIndex", params)

    def get_trades(self, params):
        return self.public_request("GET", "/fapi/v1/trades", params)

    # ── Trading (signed) ────────────────────────────────────────────────────
    def place_order(self, params):
        return self.sign_request("POST", "/fapi/v1/order", params)

    def amend_order(self, params):
        return self.sign_request("PUT", "/fapi/v1/order", params)

    def cancel_order(self, params):
        return self.sign_request("DELETE", "/fapi/v1/order", params)

    def cancel_all_orders(self, params):
        return self.sign_request("DELETE", "/fapi/v1/allOpenOrders", params)

    def get_open_orders(self, params):
        return self.sign_request("GET", "/fapi/v1/openOrders", params)

    def query_order(self, params):
        return self.sign_request("GET", "/fapi/v1/order", params)

    def get_order_history(self, params):
        return self.sign_request("GET", "/fapi/v1/allOrders", params)

    # ── Position / leverage (signed) ────────────────────────────────────────
    def get_positions(self, params=None):
        """Position risk. Deliberately still on v2.

        v2 is deprecated (announced 2024-07-24, no sunset date) but is not
        interchangeable with v3: v3 omits ``leverage`` and ``marginType``,
        which the unified position schema reports, so switching would zero
        those fields. Revisit when Binance announces a cutoff.
        """
        return self.sign_request("GET", "/fapi/v2/positionRisk", params or {})

    def set_leverage(self, params):
        return self.sign_request("POST", "/fapi/v1/leverage", params)

    def set_margin_type(self, params):
        return self.sign_request("POST", "/fapi/v1/marginType", params)

    def get_close_pnl(self, params):
        # Binance exposes realized PnL via the income endpoint with type=REALIZED_PNL
        params = dict(params or {})
        params.setdefault("incomeType", "REALIZED_PNL")
        return self.sign_request("GET", "/fapi/v1/income", params)

    # ── Account (signed) ────────────────────────────────────────────────────
    def get_wallet_balance(self, params=None):
        return self.sign_request("GET", "/fapi/v2/balance", params or {})

    def get_account_info(self, params=None):
        return self.sign_request("GET", "/fapi/v2/account", params or {})
