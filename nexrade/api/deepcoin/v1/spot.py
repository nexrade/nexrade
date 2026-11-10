"""Deepcoin spot REST client — low-level HTTP layer.

Mirrors the futures client (``future.py``, same directory): same DC-*
HMAC-SHA256 signing, same dual-session pattern. Spot-specific semantics
live in the SDK wrapper (``nexrade/sdk/spot/deepcoin.py``):

- Orders use ``tdMode: 'cash'`` and ``tgtCcy`` ('base_ccy' default,
  'quote_ccy' for market-buy-by-cost); no posSide/mrgPosition/lever.
- Batch cancel / cancel-all / modify are swap-only on Deepcoin — the
  spot SDK cancels per-order instead, so this client exposes no batch
  or replace endpoints.

Every endpoint method takes exactly ``(self, params)`` — the ``params``
dict is the single source of truth; ``public_request`` / ``sign_request``
decide whether it becomes a query string (GET) or a JSON body (POST).
"""

import base64
import hashlib
import hmac
import json
import os
import sys
from datetime import datetime
from urllib.parse import urlencode

import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq


class DeepcoinSpotApi:
    MAINNET_URL = "https://api.deepcoin.com"
    TESTNET_URL = "https://api.deepcoin.com"  # No public testnet — same URL, flag is a no-op

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()

    def _get_timestamp(self):
        # ISO8601 UTC milliseconds, e.g. 2026-11-08T12:34:56.789Z — the same
        # value doubles as the signature payload prefix.
        now = datetime.utcnow()
        t = now.isoformat("T", "milliseconds")
        return t + "Z"

    def _generate_signature(self, timestamp, method, request_path, body=None):
        # Payload = timestamp + METHOD + '/' + requestPath (+ JSON body for
        # non-GET). ``request_path`` has NO leading slash — the '/' here is the
        # separator between the method and the path
        # (e.g. "GET/deepcoin/market/books?instId=BTC-USDT").
        payload = f"{timestamp}{method}/{request_path}"
        if body:
            payload += body
        signature = base64.b64encode(
            hmac.new(self.api_secret.encode(), payload.encode(), hashlib.sha256).digest()
        ).decode()
        return signature

    def public_request(self, method, path, params=None):
        url = f"{self.base_url}/{path}"
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        timestamp = self._get_timestamp()
        params = params or {}
        # Deepcoin signs the path INCLUDING the query string for GET, and the
        # exact JSON body for POST. The body must be byte-identical to the
        # signed string, so it is serialized once (compact separators) and sent
        # raw instead of letting the session re-encode it.
        request_path = path
        if method == 'GET' and params:
            # Drop None/'' exactly as the query builder does — keeping them
            # would sign a literal "x=None" that never reaches the wire.
            query = urlencode({k: v for k, v in params.items() if v not in ('', None)})
            if query:
                request_path = f"{path}?{query}"

        body = None
        if method != 'GET' and params:
            body = json.dumps(params, separators=(',', ':'))

        signature = self._generate_signature(timestamp, method, request_path, body)
        headers = {
            'DC-ACCESS-KEY': self.api_key,
            'DC-ACCESS-SIGN': signature,
            'DC-ACCESS-TIMESTAMP': timestamp,
            'DC-ACCESS-PASSPHRASE': self.passphrase,
            'appid': '200103',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

        url = f"{self.base_url}/{path}"
        if method == 'GET':
            response = self.session.get(url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.session.post(url, headers=headers, data=body, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # -- Market data (public) --
    def get_orderbook(self, params):
        # params: {'instId': 'BTC-USDT', 'sz': <=400}
        return self.public_request('GET', 'deepcoin/market/books', params)

    def get_candlesticks(self, params):
        # params: {'instId', 'bar', 'limit' (spot max 300), 'before', 'after'}
        return self.public_request('GET', 'deepcoin/market/candles', params)

    def get_index_candles(self, params):
        return self.public_request('GET', 'deepcoin/market/index-candles', params)

    def get_mark_price_candles(self, params):
        return self.public_request('GET', 'deepcoin/market/mark-price-candles', params)

    def get_mark_price(self, params):
        return self.public_request('GET', 'deepcoin/market/mark-price', params)

    def get_instruments(self, params):
        # params: {'instType': 'SPOT'} or {'instId': 'BTC-USDT'}
        return self.public_request('GET', 'deepcoin/market/instruments', params)

    def get_tickers(self, params):
        # params: {} (all spot tickers) or {'instId': 'BTC-USDT'}
        return self.public_request('GET', 'deepcoin/market/tickers', params)

    def get_trades(self, params):
        # params: {'instId', 'productGroup': 'Spot', 'limit': <=500}
        return self.public_request('GET', 'deepcoin/market/trades', params)

    # -- Account (private) --
    def get_balances(self, params):
        # params: {'instType': 'SPOT'} → [{ccy, bal, frozenBal, availBal}]
        return self.sign_request('GET', 'deepcoin/account/balances', params)

    def get_all_balances(self, params):
        return self.sign_request('GET', 'deepcoin/account/all-balances', params)

    def get_bills(self, params):
        return self.sign_request('GET', 'deepcoin/account/bills', params)

    def get_trade_fee(self, params):
        return self.sign_request('GET', 'deepcoin/account/trade-fee', params)

    # -- Trade reads (private) --
    def get_order(self, params):
        # Open (live / partially_filled) orders — params: {'instId', 'ordId'|'clOrdId'}
        return self.sign_request('GET', 'deepcoin/trade/orderByID', params)

    def get_finish_order(self, params):
        # Terminal-state orders (filled / canceled)
        return self.sign_request('GET', 'deepcoin/trade/finishOrderByID', params)

    def get_order_history(self, params):
        # params: {'instType': 'SPOT', 'instId'?, 'state'? ('canceled'/'filled'),
        #          'begin'?, 'end'?, 'limit' (default 100)}
        return self.sign_request('GET', 'deepcoin/trade/orders-history', params)

    def get_pending_orders(self, params):
        # v2 route — params: {'instId', 'index' (default 1), 'limit'}
        return self.sign_request('GET', 'deepcoin/trade/v2/orders-pending', params)

    def get_fills(self, params):
        # params: {'instType': 'SPOT', 'instId'?, 'begin'?, 'end'?, 'limit' (max 100)}
        return self.sign_request('GET', 'deepcoin/trade/fills', params)

    # -- Trading (private) --
    def place_order(self, params):
        # params: {'instId', 'tdMode': 'cash', 'side', 'ordType', 'sz',
        #          'px' (limit only), 'clOrdId', 'tgtCcy' (spot)}
        return self.sign_request('POST', 'deepcoin/trade/order', params)

    def cancel_order(self, params):
        # params: {'instId', 'ordId' | 'clOrdId'} — data is a dict with sCode
        return self.sign_request('POST', 'deepcoin/trade/cancel-order', params)
