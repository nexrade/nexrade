import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode


class BingXFutureApi:
    """Low-level REST client for the BingX Perpetual Swap (USDT-M) API v2.

    Auth is identical to the BingX spot client (``nexrade/api/bingx/v1/spot.py``):
    append a ``timestamp`` (ms) to the params, sign ``urlencode(params)`` with
    HMAC-SHA256(secret), and carry the API key / signature in the
    ``X-BX-APIKEY`` / ``X-BX-SIGNATURE`` headers. BingX swap passes **every**
    parameter — POST bodies included — in the URL query string, so the string
    that is signed is exactly the query string that is sent.

    Endpoint paths follow BingX's perpetual-swap v2 layout:
      * market data  -> ``/openApi/swap/v2/quote/...``   (public)
      * trading      -> ``/openApi/swap/v2/trade/...``   (signed)
      * account/user -> ``/openApi/swap/v2/user/...``    (signed)

    Every endpoint method takes ``(self, params)`` only — the helpers consume
    the params dict wholesale to build the request, so named arguments would
    break the generic routing layer.
    """

    MAINNET_URL = "https://open-api.bingx.com"
    TESTNET_URL = "https://open-api.bingx.com"  # BingX has no public testnet

    def __init__(self, api_key=None, api_secret=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    # ── internal helpers ────────────────────────────────────────────────
    def _sign_headers(self, params):
        """Return the signed headers for ``params`` (already includes timestamp)."""
        query_string = urlencode(params or {})
        signature = hmac.new(
            (self.api_secret or '').encode(),
            query_string.encode(),
            hashlib.sha256,
        ).hexdigest()
        return {
            'X-BX-APIKEY': self.api_key or '',
            'X-BX-SIGNATURE': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        try:
            resp = self.scraping.request(
                method, url, headers=headers, params=params,
                timeout=self.timeout,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        params = dict(params or {})
        params['timestamp'] = str(int(time.time() * 1000))
        headers = self._sign_headers(params)
        url = self.base_url + path
        try:
            # BingX swap sends every param (POST included) in the query string;
            # the signed string above is exactly what is sent.
            resp = self.scraping.request(
                method, url, params=params, headers=headers,
                timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ───────────────────────
    def get_contracts(self, params):
        """All perpetual-swap contract specs (instruments info)."""
        return self.public_request("GET", "/openApi/swap/v2/quote/contracts", params)

    def get_depth(self, params):
        """Order book depth. params: symbol, limit."""
        return self.public_request("GET", "/openApi/swap/v2/quote/depth", params)

    def get_ticker(self, params):
        """24h ticker(s). params: symbol (optional)."""
        return self.public_request("GET", "/openApi/swap/v2/quote/ticker", params)

    def get_kline(self, params):
        """K-line / candlesticks. params: symbol, interval, startTime, endTime, limit."""
        return self.public_request("GET", "/openApi/swap/v2/quote/klines", params)

    def get_trades(self, params):
        """Recent market trades. params: symbol, limit."""
        return self.public_request("GET", "/openApi/swap/v2/quote/trades", params)

    def get_funding_rate(self, params):
        """Current funding rate. params: symbol."""
        return self.public_request("GET", "/openApi/swap/v2/quote/fundingRate", params)

    # ── Trade (authenticated) — all (self, params) ──────────────────────
    def place_order(self, params):
        return self.sign_request("POST", "/openApi/swap/v2/trade/order", params)

    def cancel_all_orders(self, params):
        """Cancel all open orders (account-wide when symbol is omitted)."""
        return self.sign_request("POST", "/openApi/swap/v2/trade/cancelAllOrders", params)

    def batch_cancel_order(self, params):
        """Batch-cancel orders by id. params: symbol, orderIds (comma-separated)."""
        return self.sign_request("POST", "/openApi/swap/v2/trade/batchCancelOrder", params)

    def get_open_orders(self, params):
        """Current open orders. params: symbol, limit."""
        return self.sign_request("GET", "/openApi/swap/v2/trade/openOrders", params)

    def get_history_orders(self, params):
        """Order history (filled / cancelled). params: symbol, limit, startTime, endTime."""
        return self.sign_request("GET", "/openApi/swap/v2/trade/historyOrders", params)

    def set_leverage(self, params):
        return self.sign_request("POST", "/openApi/swap/v2/trade/setLeverage", params)

    # ── Account / positions (authenticated) — all (self, params) ───────
    def get_positions(self, params):
        """Current open positions. params: symbol (optional)."""
        return self.sign_request("GET", "/openApi/swap/v2/user/positions", params)

    def get_position_history(self, params):
        """Closed-position history. params: symbol, limit, startTime, endTime."""
        return self.sign_request("GET", "/openApi/swap/v2/user/positionHistory", params)

    def get_balance(self, params):
        """Perpetual-swap account balance."""
        return self.sign_request("GET", "/openApi/swap/v2/user/balance", params)
