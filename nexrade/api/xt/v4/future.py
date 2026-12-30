import hashlib
import hmac
import json
import orjson
import sys
import os
from urllib.parse import urlencode

import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class XtFutureApi:
    """Thin REST client for XT.com USDT-margined futures (``fapi.xt.com``).

    Signing (see XT docs → Access Description → Obtain Signature)::

        fixed_header      = "validate-appkey=${appkey}&validate-timestamp=${ts}"
        unencrypted_string = fixed_header + "#" + endpoint [+ "#" + payload]
        signature          = HMAC_SHA256(secret, unencrypted_string)

    ``payload`` is the alphabetically-sorted query string for GET/DELETE, or the
    exact JSON body string for POST/PUT. When there are no parameters the third
    ``#``-segment is omitted entirely.

    XT's own docs are inconsistent about the signature header name — the
    reference table says ``validate-signature`` while every curl example says
    ``validate-singature`` (sic). Both are sent so either gateway spelling
    validates.
    """

    MAINNET_URL = "https://fapi.xt.com"
    TESTNET_URL = "https://fapi.xt.com"  # XT exposes no public futures testnet

    RECV_WINDOW = "60000"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        # XT does not use a passphrase; accepted so the constructor signature
        # matches the other futures API clients (the SDK passes it positionally).
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping

        # Authenticated calls go through pyureq (consistent TLS fingerprint /
        # connection pooling); ``self.scraping`` stays swappable for public reads.
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────────

    def _timestamp(self):
        # `time` is imported lazily-by-module at call time so tests can monkeypatch.
        import time
        return str(int(time.time() * 1000))

    def _sign(self, method, path, params):
        """Build the signed header set plus the encoded payload to transmit.

        Returns ``(headers, query_string, body_string)``. Exactly one of
        ``query_string`` / ``body_string`` is non-empty (or both empty when the
        endpoint takes no parameters).
        """
        params = {k: v for k, v in (params or {}).items() if v is not None}
        timestamp = self._timestamp()

        query_string = ''
        body_string = ''
        if method in ('GET', 'DELETE'):
            if params:
                query_string = urlencode(sorted(params.items()))
        else:
            if params:
                body_string = orjson.dumps(params).decode('utf-8')

        fixed_header = f"validate-appkey={self.api_key}&validate-timestamp={timestamp}"
        payload = query_string or body_string
        unencrypted = f"{fixed_header}#{path}#{payload}" if payload else f"{fixed_header}#{path}"

        signature = hmac.new(
            (self.api_secret or '').encode(),
            unencrypted.encode(),
            hashlib.sha256,
        ).hexdigest()

        headers = {
            'validate-appkey': self.api_key,
            'validate-timestamp': timestamp,
            'validate-signature': signature,
            'validate-singature': signature,  # XT's docs' curl spelling
            'validate-recvwindow': self.RECV_WINDOW,
            'validate-algorithms': 'HmacSHA256',
            'Content-Type': 'application/json' if body_string else 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
        }
        return headers, query_string, body_string

    def public_request(self, method, path, params=None):
        """Public request — routed through ``self.scraping``."""
        url = self.base_url + path
        headers = {'Content-Type': 'application/x-www-form-urlencoded',
                   'Accept': 'application/json'}
        params = {k: v for k, v in (params or {}).items() if v is not None}
        response = self.scraping.request(method, url, headers=headers, params=params,
                                         timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def sign_request(self, method, path, params=None):
        """Authenticated request — routed through ``self.session`` (pyureq)."""
        headers, query_string, body_string = self._sign(method, path, params)
        url = self.base_url + path
        if query_string:
            url = f"{url}?{query_string}"

        if body_string:
            response = self.session.request(method, url, headers=headers, data=body_string,
                                            timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers,
                                            timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # ── Market data (public) ──────────────────────────────────────────────

    def get_orderbook(self, params):
        """Order book depth. Params: symbol, level (1-50)."""
        return self.public_request('GET', '/future/market/v1/public/q/depth', params)

    def get_tickers(self, params=None):
        """24h ticker stats for every contract."""
        return self.public_request('GET', '/future/market/v1/public/q/tickers', params)

    def get_ticker(self, params):
        """24h ticker stats for one contract. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/q/ticker', params)

    def get_ticker_book(self, params):
        """Best bid/ask (ap/aq/bp/bq). Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/q/ticker/book', params)

    def get_ticker_books(self, params=None):
        """Best bid/ask for EVERY contract (bulk; no symbol param needed)."""
        return self.public_request('GET', '/future/market/v1/public/q/ticker/books', params)

    def get_contracts_gecko(self, params):
        """All contract sizes and upcoming perpetual funding in one response."""
        return self.public_request('GET', '/future/market/v1/public/cg/contracts', params)

    def get_instruments_info(self, params=None):
        """Contract configuration for all listed symbols."""
        return self.public_request('GET', '/future/market/v3/public/symbol/list', params)

    def get_symbol_detail(self, params):
        """Contract configuration for one symbol. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/symbol/detail', params)

    def get_kline(self, params):
        """Candlesticks. Params: symbol, interval, startTime, endTime, limit."""
        return self.public_request('GET', '/future/market/v1/public/q/kline', params)

    def get_trades(self, params):
        """Recent public trades. Params: symbol, num."""
        return self.public_request('GET', '/future/market/v1/public/q/deal', params)

    def get_funding_rate(self, params):
        """Current funding rate. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/q/funding-rate', params)

    def get_funding_rate_record(self, params=None):
        """Historical funding rates. Params: symbol, direction, id, limit."""
        return self.public_request('GET', '/future/market/v1/public/q/funding-rate-record', params)

    def get_mark_price(self, params):
        """Mark price for one symbol. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/q/mark-price', params)

    def get_index_price(self, params):
        """Index price for one symbol. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/q/index-price', params)

    def get_leverage_bracket(self, params):
        """Leverage tiers for one symbol. Params: symbol."""
        return self.public_request('GET', '/future/market/v1/public/leverage/bracket/detail', params)

    def get_server_time(self, params=None):
        return self.public_request('GET', '/future/market/v1/public/time', params)

    # ── Trading (authenticated) ───────────────────────────────────────────

    def place_order(self, params):
        """Create an order. Params: symbol, orderSide, orderType, origQty,
        price, positionSide, timeInForce, clientOrderId."""
        return self.sign_request('POST', '/future/trade/v1/order/create', params)

    def batch_place_order(self, params):
        """Create several orders at once. Params: list."""
        return self.sign_request('POST', '/future/trade/v1/order/create-batch', params)

    def amend_order(self, params):
        """Modify a live order. Params: orderId, price, origQty."""
        return self.sign_request('POST', '/future/trade/v1/order/update', params)

    def cancel_order(self, params):
        """Cancel one order. Params: orderId."""
        return self.sign_request('POST', '/future/trade/v1/order/cancel', params)

    def batch_cancel_orders(self, params):
        """Cancel a list of orders. Params: orderIds (comma-separated)."""
        return self.sign_request('POST', '/future/trade/v1/order/cancel-batch', params)

    def cancel_all_orders(self, params=None):
        """Cancel every open order. Params: symbol ('' = all symbols)."""
        return self.sign_request('POST', '/future/trade/v1/order/cancel-all', params)

    def get_open_orders(self, params=None):
        """Live orders. Params: symbol."""
        return self.sign_request('POST', '/future/trade/v1/order/list-open-order', params)

    def get_order_detail(self, params):
        """One order by id. Params: orderId.

        XT exposes no lookup-by-clientOrderId endpoint on futures, so the SDK
        resolves a client id by scanning ``get_orders`` / ``get_open_orders``.
        """
        return self.sign_request('GET', '/future/trade/v1/order/detail', params)

    def get_orders(self, params=None):
        """Paged order list. Params: symbol, state, page, size, startTime, endTime."""
        return self.sign_request('GET', '/future/trade/v1/order/list', params)

    def get_my_trades(self, params=None):
        """Own fills. Params: symbol, page, size, startTime, endTime."""
        return self.sign_request('GET', '/future/trade/v1/order/trade-list', params)

    def get_trade_history(self, params=None):
        """Historical fills. Params: symbol, id, limit, startTime, endTime."""
        return self.sign_request('GET', '/future/trade/v1/order/trade-history', params)

    # ── Position (authenticated) ──────────────────────────────────────────

    def get_positions(self, params=None):
        """Open positions. Params: symbol (optional)."""
        return self.sign_request('GET', '/future/user/v1/position/list', params)

    def get_position_history(self, params=None):
        """Closed-position history. Params: symbol, id, limit, startTime, endTime."""
        return self.sign_request('GET', '/future/trade/v1/position/list-history', params)

    def set_leverage(self, params):
        """Adjust leverage. Params: symbol, positionSide, leverage."""
        return self.sign_request('POST', '/future/user/v1/position/adjust-leverage', params)

    def set_position_type(self, params):
        """Switch cross/isolated. Params: symbol, positionType."""
        return self.sign_request('POST', '/future/user/v1/position/change-type', params)

    def adjust_margin(self, params):
        """Add/remove isolated margin. Params: symbol, margin, positionSide, type."""
        return self.sign_request('POST', '/future/user/v1/position/margin', params)

    def close_all_positions(self, params=None):
        """Market-close every position. Params: symbol (optional)."""
        return self.sign_request('POST', '/future/user/v1/position/close-all', params)

    def get_leverage_info(self, params=None):
        """Per-symbol leverage/position-type settings. Params: symbol."""
        return self.sign_request('GET', '/future/trade/v1/position/leverage/list', params)

    # ── Account (authenticated) ───────────────────────────────────────────

    def get_wallet_balance(self, params=None):
        """Per-coin futures balances."""
        return self.sign_request('GET', '/future/user/v1/balance/list', params)

    def get_balance_detail(self, params):
        """One coin's balance. Params: coin."""
        return self.sign_request('GET', '/future/user/v1/balance/detail', params)

    def get_account_info(self, params=None):
        """Account status flags (trade/transfer/open allowed)."""
        return self.sign_request('GET', '/future/user/v1/account/info', params)

    def get_account_flow(self, params=None):
        """Account ledger. Params: coin, type, page, size, startTime, endTime."""
        return self.sign_request('GET', '/future/user/v1/balance/bills', params)

    def get_listen_key(self, params=None):
        """WebSocket listen key for the user data stream."""
        return self.sign_request('GET', '/future/user/v1/user/listen-key', params)
