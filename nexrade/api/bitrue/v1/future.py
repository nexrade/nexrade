"""Bitrue USDⓈ-M futures REST client.

Auth differs from :class:`BitrueSpotApi` in every respect, so this client does
not share its signing code:

* spot signs a urlencoded query string and sends ``X-MBX-APIKEY`` (Binance style)
* futures signs ``timestamp + METHOD + path[?query] + body`` and sends three
  headers: ``X-CH-APIKEY`` / ``X-CH-TS`` / ``X-CH-SIGN``

The signed string is an *exact* concatenation — the query string must appear in
the signature in the same order it is sent on the wire, so this client formats
the query itself and passes the finished string through rather than handing a
dict to the HTTP layer (which could reorder it and silently break the
signature).

Only 20 endpoints exist on this API; the full set is implemented below. Notably
absent (verified against the official HTML reference, which enumerates every
route): any public market-trades feed, any bulk/all-symbol ticker, and any
dedicated positions endpoint — positions arrive nested inside ``/fapi/v2/account``.

Docs: https://github.com/Bitrue-exchange/USDT-M-Future-open-api-docs
"""

import hashlib
import hmac
import json
import orjson
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq


class BitrueFutureApi:
    """Thin HTTP wrapper. No caching, no retries — that is the SDK's job."""

    # Bitrue exposes no futures testnet; the same host serves both so the
    # ``testnet`` flag is accepted for interface parity and is a no-op.
    MAINNET_URL = "https://fapi.bitrue.com"
    TESTNET_URL = "https://fapi.bitrue.com"

    RECV_WINDOW = 5000

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        # Bitrue futures has no passphrase; accepted so every SDK can construct
        # its API clients with one uniform signature.
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()

    # ── internals ────────────────────────────────────────────────────────

    def _timestamp(self):
        return int(time.time() * 1000)

    @staticmethod
    def _clean(params):
        """Drop ``None`` values — Bitrue rejects the literal string 'None'."""
        if not params:
            return {}
        return {k: v for k, v in params.items() if v is not None}

    def _sign(self, method, path, params):
        """Build the signed headers plus the exact query/body actually sent.

        Returns ``(headers, query_string, body_string)``. The signature payload
        is ``ts + METHOD + path + ?query + body`` where query applies to
        GET/DELETE and body to POST/PUT — matching Bitrue's reference client.
        """
        params = self._clean(params)
        method = method.upper()
        query_string, body_string = '', ''
        if method in ('GET', 'DELETE'):
            if params:
                query_string = urlencode(params)
        elif params:
            # Compact separators so the signed bytes equal the sent bytes.
            body_string = orjson.dumps(params).decode('utf-8')

        ts = self._timestamp()
        payload = f"{ts}{method}{path}"
        if query_string:
            payload += f"?{query_string}"
        payload += body_string

        signature = hmac.new(
            (self.api_secret or '').encode('utf-8'),
            payload.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()

        headers = {
            'X-CH-APIKEY': self.api_key,
            'X-CH-TS': str(ts),
            'X-CH-SIGN': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        return headers, query_string, body_string

    def public_request(self, method, path, params=None):
        """Unauthenticated read — routed through ``self.scraping``."""
        url = self.base_url + path
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        response = self.scraping.request(
            method, url, headers=headers, params=self._clean(params),
            timeout=self.timeout, proxies=self.proxies,
        )
        if self.save_header:
            self.header = dict(response.headers)
        # Bitrue answers a valid-but-unsupported kline interval with HTTP 200
        # and a zero-length body, which would make .json() raise. Surface that
        # as a structured error so the SDK's is_success() can reject it.
        if not response.content:
            return {'code': '-1', 'msg': 'empty response body', 'data': None}
        return response.json()

    def sign_request(self, method, path, params=None):
        """Authenticated call — routed through ``self.session`` (pyureq)."""
        headers, query_string, body_string = self._sign(method, path, params)
        url = self.base_url + path
        if query_string:
            url = f"{url}?{query_string}"
        response = self.session.request(
            method, url,
            data=body_string.encode('utf-8') if body_string else None,
            headers=headers, timeout=self.timeout, proxies=self.proxies,
        )
        if self.save_header:
            self.header = dict(response.headers)
        if not response.content:
            return {'code': '-1', 'msg': 'empty response body', 'data': None}
        return response.json()

    # ── public / market data ─────────────────────────────────────────────

    def ping(self, params=None):
        return self.public_request('GET', '/fapi/v1/ping', params)

    def get_server_time(self, params=None):
        return self.public_request('GET', '/fapi/v1/time', params)

    def get_contracts(self, params=None):
        """All contract specs (bare JSON array). Params: none."""
        return self.public_request('GET', '/fapi/v1/contracts', params)

    def get_orderbook(self, params):
        """Depth. Params: contractName, limit (<=100)."""
        return self.public_request('GET', '/fapi/v1/depth', params)

    def get_ticker(self, params):
        """24h stats for ONE contract. Params: contractName.

        There is no all-symbols variant on this API.
        """
        return self.public_request('GET', '/fapi/v1/ticker', params)

    def get_index(self, params):
        """Index/mark price and funding rate. Params: contractName."""
        return self.public_request('GET', '/fapi/v1/index', params)

    def get_kline(self, params):
        """Klines. Params: contractName, interval, limit (<=300).

        ``interval`` must be an exchange-native string: 1min/3min/5min/15min/
        30min/60min/2h/4h/6h/8h/12h/1day/1week/1month.
        """
        return self.public_request('GET', '/fapi/v1/klines', params)

    # ── trading (signed) ─────────────────────────────────────────────────

    def place_order(self, params):
        """Create an order (v2). Params: contractName, side, type, positionType,
        open, volume, amount, price, leverage, clientOrderId, timeInForce."""
        return self.sign_request('POST', '/fapi/v2/order', params)

    def place_order_v1(self, params):
        """v1 order endpoint, kept for callers pinned to the older contract."""
        return self.sign_request('POST', '/fapi/v1/order', params)

    def cancel_order(self, params):
        """Cancel one order. Params: contractName, orderId or clientOrderId."""
        return self.sign_request('POST', '/fapi/v2/cancel', params)

    def cancel_all_orders(self, params):
        """Cancel every open order for ONE contract. Params: contractName.

        Bitrue has no account-wide cancel-all; contractName is required.
        """
        return self.sign_request('POST', '/fapi/v2/allOpenOrders', params)

    def get_order(self, params):
        """Order detail. Params: contractName, orderId or clientOrderId."""
        return self.sign_request('GET', '/fapi/v2/order', params)

    def get_open_orders(self, params):
        """Open orders for one contract. Params: contractName."""
        return self.sign_request('GET', '/fapi/v2/openOrders', params)

    def get_my_trades(self, params):
        """Account trade list. Params: contractName, fromId, limit, startTime, endTime."""
        return self.sign_request('GET', '/fapi/v2/myTrades', params)

    def set_leverage(self, params):
        """Change initial leverage. Params: contractName, leverage (1..125)."""
        return self.sign_request('POST', '/fapi/v2/level_edit', params)

    def set_position_margin(self, params):
        """Modify isolated-position margin. Params: contractName, amount."""
        return self.sign_request('POST', '/fapi/v2/positionMargin', params)

    # ── account (signed) ─────────────────────────────────────────────────

    def get_account(self, params=None):
        """Balances AND open positions (nested under ``data.account[].positionVos``)."""
        return self.sign_request('GET', '/fapi/v2/account', params)

    def get_leverage_bracket(self, params=None):
        """Notional and leverage brackets. Params: contractName."""
        return self.sign_request('GET', '/fapi/v2/leverageBracket', params)

    def get_commission_rate(self, params=None):
        """Maker/taker fee rates. Params: contractName."""
        return self.sign_request('GET', '/fapi/v2/commissionRate', params)

    def get_force_orders(self, params=None):
        """Liquidation history. Params: contractName, startTime, endTime, limit."""
        return self.sign_request('GET', '/fapi/v2/forceOrdersHistory', params)

    def futures_transfer(self, params):
        """Spot <-> futures transfer. Params: coinSymbol, amount, transferType."""
        return self.sign_request('POST', '/fapi/v2/futures_transfer', params)

    def get_transfer_history(self, params=None):
        """Transfer history. Params: coinSymbol, transferType, beginTime, endTime, page, limit."""
        return self.sign_request('GET', '/fapi/v2/futures_transfer_history', params)
