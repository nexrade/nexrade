import time
import hmac
import hashlib
import requests
from urllib.parse import quote



import sys
import os

# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class BingXSpotApi:
    """Low-level REST client for the BingX Spot v1 API.

    Auth (``docs-v3`` -> *SignAuth*): the API key travels in the
    ``X-BX-APIKEY`` header, but the **signature travels in the request
    parameters** as ``&signature=`` appended to the query string - there is no
    ``X-BX-SIGNATURE`` header in BingX's docs bundle (it appears zero times
    there, while ``signature=`` appears 24 times). Sending it as a header
    leaves the request effectively unsigned and every authenticated call
    fails.

    Signing rules taken from the docs bundle:
      * ``timestamp`` (ms) is a normal parameter: signed *and* sent.
      * all parameters are sorted by key in ASCII ascending order.
      * the signature is computed over the **raw, un-URL-encoded**
        ``key=value&...`` string.
      * in the request URL only the *values* are URL-encoded (the example URL
        for ``batchOrders`` sends ``data=%5B%7B...`` while the signature is
        taken over the un-encoded ``data=[{...}]``).

    The URL is therefore assembled by hand rather than via ``params=``, so
    ``requests`` cannot re-encode or reorder the query out from under the
    signature. Mirrors ``nexrade/api/bingx/v1/future.py``.
    """

    MAINNET_URL = "https://open-api.bingx.com"
    TESTNET_URL = "https://open-api.bingx.com"  # BingX has no public spot testnet

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests,
                 proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # Authed requests route through a sticky pyureq session so cookies
        # / connection pool stay consistent with the rest of the SDK
        # (mirrors GateSpotApi).
        self.session = pyureq.Session()

    # ── internal helpers ────────────────────────────────────────────────
    @staticmethod
    def _needs_url_encoding(text):
        """True when a raw param string must be percent-encoded on the wire.

        BingX's rule: values are URL-encoded only when the original text
        contains ``[`` or ``{`` (JSON/array payloads); everything else is
        sent verbatim. Commas in a ``orderIds`` list, for example, stay raw.
        """
        return ('[' in text) or ('{' in text)

    def _signed_query(self, params):
        """Return ``query_string`` with ``&signature=`` already appended.

        ``params`` is never mutated; a local ``timestamp`` is added.

        Returns a string whose *signature* covers the raw parameter text and
        whose *wire* form percent-encodes values only when the raw text
        carries ``[``/``{`` — the two may legitimately differ.
        """
        params = dict(params or {})
        params['timestamp'] = str(int(time.time() * 1000))
        # Docs: sort every parameter (business params + timestamp) by key in
        # ASCII ascending order before building the signature source.
        items = sorted(params.items(), key=lambda kv: kv[0])
        # Signature is always computed over the RAW parameters, before any
        # URL encoding.
        raw = '&'.join(f"{key}={value}" for key, value in items)
        signature = hmac.new(
            (self.api_secret or '').encode(),
            raw.encode(),
            hashlib.sha256,
        ).hexdigest()
        if self._needs_url_encoding(raw):
            # Only *values* are encoded; keys are plain identifiers.
            query = '&'.join(
                f"{key}={quote(str(value), safe='')}" for key, value in items
            )
        else:
            query = raw
        return f"{query}&signature={signature}"

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        url = f"{self.base_url}{path}?{self._signed_query(params)}"
        headers = {
            'X-BX-APIKEY': self.api_key or '',
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        # POST bodies go in the query string too (BingX accepts query-string
        # transmission for POST), which is what the signed string covers.
        response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # ── Market Data endpoints (public) ─────────────────────────────────
    def get_symbols(self, params=None):
        """Spot trading symbols. params: symbol (optional)."""
        return self.public_request('GET', '/openApi/spot/v1/common/symbols', params)

    def get_tickers(self, params=None):
        """24h ticker(s). params: symbol (optional)."""
        return self.public_request('GET', '/openApi/spot/v1/ticker/24hr', params)

    def get_orderbook(self, params):
        """Order book depth. params: symbol, limit (max 1000)."""
        return self.public_request('GET', '/openApi/spot/v1/market/depth', params)

    def get_trades(self, params):
        """Recent market trades. params: symbol, limit (max 500)."""
        return self.public_request('GET', '/openApi/spot/v2/quote/trades', params)

    def get_candlesticks(self, params):
        """K-line / candlesticks. params: symbol, interval, startTime, endTime, limit."""
        return self.public_request('GET', '/openApi/spot/v2/market/kline', params)

    # ── Trading endpoints (signed) ─────────────────────────────────────
    def create_order(self, params):
        """Place an order. params: symbol, side, type, quantity|quoteOrderQty,
        price, newClientOrderId, timeInForce."""
        return self.sign_request('POST', '/openApi/spot/v1/trade/order', params)

    def batch_orders(self, params):
        """Place up to 5 orders at once. params: data (JSON array string), sync."""
        return self.sign_request('POST', '/openApi/spot/v1/trade/batchOrders', params)

    def cancel_order(self, params):
        """Cancel one order. params: symbol, orderId, clientOrderID."""
        return self.sign_request('POST', '/openApi/spot/v1/trade/cancel', params)

    def batch_cancel_orders(self, params):
        """Cancel several orders. params: symbol, orderIds / clientOrderIDs.

        The id lists are **comma-joined strings**, not JSON arrays, and
        ``symbol`` is required.
        """
        return self.sign_request('POST', '/openApi/spot/v1/trade/cancelOrders', params)

    def get_order(self, params):
        """Query one order. params: symbol, orderId, clientOrderID."""
        return self.sign_request('GET', '/openApi/spot/v1/trade/query', params)

    def get_open_orders(self, params):
        """Current open orders. params: symbol (optional)."""
        return self.sign_request('GET', '/openApi/spot/v1/trade/openOrders', params)

    def get_order_history(self, params):
        """Order history (filled / cancelled). params: symbol, startTime,
        endTime, pageIndex, pageSize."""
        return self.sign_request('GET', '/openApi/spot/v1/trade/historyOrders', params)

    # ── Account endpoints (signed) ─────────────────────────────────────
    def get_account_balances(self, params=None):
        """Spot account balances. Response ``data`` is ``{balances: [...]}``."""
        return self.sign_request('GET', '/openApi/spot/v1/account/balance', params)

    def get_trade_history(self, params):
        """My fills. params: symbol, orderId, startTime, endTime, fromId, limit (max 500)."""
        return self.sign_request('GET', '/openApi/spot/v1/trade/myTrades', params)

    # ── Wallet endpoints (signed) ──────────────────────────────────────
    def get_deposit_address(self, params):
        """Deposit address for a coin. params: coin (required), offset, limit."""
        return self.sign_request('GET', '/openApi/wallets/v1/capital/deposit/address', params)

    def get_withdrawals(self, params):
        """Withdrawal history. params: coin, status, startTime, endTime, offset, limit."""
        return self.sign_request('GET', '/openApi/api/v3/capital/withdraw/history', params)

    def get_deposits(self, params):
        """Deposit history. params: coin, status, startTime, endTime, txId, offset, limit."""
        return self.sign_request('GET', '/openApi/api/v3/capital/deposit/hisrec', params)

    def withdraw(self, params):
        """Submit a withdrawal. params: coin, network, address, amount, walletType."""
        return self.sign_request('POST', '/openApi/wallets/v1/capital/withdraw/apply', params)