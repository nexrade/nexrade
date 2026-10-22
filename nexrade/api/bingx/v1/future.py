import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode
import pyureq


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
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    # ── internal helpers ────────────────────────────────────────────────
    def _sign_headers(self, params):
        """Return ``(headers, signature)`` for ``params`` (timestamp included).

        The signature travels in the query string as ``&signature=...``, not
        in a header; only ``X-BX-APIKEY`` is a header. Sending it as a header
        leaves the request effectively unsigned.
        """
        query_string = urlencode(params or {})
        signature = hmac.new(
            (self.api_secret or '').encode(),
            query_string.encode(),
            hashlib.sha256,
        ).hexdigest()
        headers = {
            'X-BX-APIKEY': self.api_key or '',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        return headers, signature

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
        headers, signature = self._sign_headers(params)
        # Append the signature to the already-signed query string so the bytes
        # on the wire are exactly what was signed. Building the URL by hand
        # (rather than passing params=) keeps requests from re-encoding and
        # reordering the query, which would invalidate the signature.
        query_string = urlencode(params)
        url = f"{self.base_url}{path}?{query_string}&signature={signature}"
        try:
            resp = self.session.request(
                method, url, headers=headers,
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
        """Funding-rate history. params: symbol (required).

        Returns settled funding events (``data`` is a list of
        ``{symbol, fundingRate, fundingTime, markPrice}`` rows, newest first)
        — NOT the current rate. For the live rate/mark/index use
        ``get_premium_index``.
        """
        return self.public_request("GET", "/openApi/swap/v2/quote/fundingRate", params)

    def get_premium_index(self, params):
        """Mark price, index price and current funding rate.

        params: symbol (optional — omit for every contract). Live-verified
        (2026-09): with a symbol, ``data`` is ONE dict
        ``{symbol, markPrice, indexPrice, lastFundingRate, nextFundingTime,
        fundingIntervalHours, minFundingRate, maxFundingRate, updateTime}``;
        without, ``data`` is a list of those dicts (all contracts).
        """
        return self.public_request("GET", "/openApi/swap/v2/quote/premiumIndex", params)

    # ── Trade (authenticated) — all (self, params) ──────────────────────
    def place_order(self, params):
        return self.sign_request("POST", "/openApi/swap/v2/trade/order", params)

    def cancel_all_orders(self, params):
        """Cancel all open orders (account-wide when symbol is omitted)."""
        return self.sign_request("DELETE", "/openApi/swap/v2/trade/allOpenOrders", params)

    def batch_cancel_order(self, params):
        """Batch-cancel orders by id. params: symbol, orderIdList.

        Same path as the batch-place POST; the DELETE verb selects cancel.
        """
        return self.sign_request("DELETE", "/openApi/swap/v2/trade/batchOrders", params)

    def get_open_orders(self, params):
        """Current open orders. params: symbol, limit."""
        return self.sign_request("GET", "/openApi/swap/v2/trade/openOrders", params)

    def get_history_orders(self, params):
        """Order history (filled / cancelled). params: symbol, limit, startTime, endTime.

        The route is ``trade/allOrders``, not ``trade/historyOrders`` — the
        latter answers ``100400 "this api is not exist"`` on the live gateway
        (spot v1 has a ``historyOrders``; swap v2 does not). ``limit`` is
        required here, and the payload nests as ``data.orders``.
        """
        return self.sign_request("GET", "/openApi/swap/v2/trade/allOrders", params)

    def set_leverage(self, params):
        """Set leverage. params: symbol, side (LONG/SHORT), leverage.

        GET on the same path reads it back.
        """
        return self.sign_request("POST", "/openApi/swap/v2/trade/leverage", params)

    # ── Account / positions (authenticated) — all (self, params) ───────
    def get_positions(self, params):
        """Current open positions. params: symbol (optional)."""
        return self.sign_request("GET", "/openApi/swap/v2/user/positions", params)

    def get_position_history(self, params):
        """Closed-position history. params: symbol, limit, startTime, endTime.

        Lives under ``trade/``, not ``user/``, and post-dates BingX's
        published docs bundle.
        """
        return self.sign_request("GET", "/openApi/swap/v2/trade/positionHistory", params)

    def get_balance(self, params):
        """Perpetual-swap account balance."""
        return self.sign_request("GET", "/openApi/swap/v2/user/balance", params)
