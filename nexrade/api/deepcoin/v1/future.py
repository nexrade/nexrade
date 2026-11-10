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


class DeepcoinFutureApi:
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
        # (e.g. "GET/deepcoin/market/books?instId=BTC-USDT-SWAP").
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
        return self.public_request('GET', 'deepcoin/market/books', params)

    def get_candlesticks(self, params):
        return self.public_request('GET', 'deepcoin/market/candles', params)

    def get_index_candles(self, params):
        return self.public_request('GET', 'deepcoin/market/index-candles', params)

    def get_mark_price_candles(self, params):
        return self.public_request('GET', 'deepcoin/market/mark-price-candles', params)

    def get_mark_price(self, params):
        return self.public_request('GET', 'deepcoin/market/mark-price', params)

    def get_instruments(self, params):
        return self.public_request('GET', 'deepcoin/market/instruments', params)

    def get_tickers(self, params):
        return self.public_request('GET', 'deepcoin/market/tickers', params)

    def get_trades(self, params):
        return self.public_request('GET', 'deepcoin/market/trades', params)

    def get_open_interest(self, params):
        return self.public_request('GET', 'deepcoin/market/open-interest-volume', params)

    def get_long_short_ratio(self, params):
        return self.public_request('GET', 'deepcoin/market/long-short-ratio', params)

    def get_taker_volume(self, params):
        return self.public_request('GET', 'deepcoin/market/taker-volume', params)

    def get_funding_rate(self, params):
        return self.public_request('GET', 'deepcoin/trade/fund-rate/current-funding-rate', params)

    def get_funding_rate_history(self, params):
        return self.public_request('GET', 'deepcoin/trade/fund-rate/history', params)

    # -- Account (private) --
    def get_balances(self, params):
        return self.sign_request('GET', 'deepcoin/account/balances', params)

    def get_all_balances(self, params):
        return self.sign_request('GET', 'deepcoin/account/all-balances', params)

    def get_bills(self, params):
        return self.sign_request('GET', 'deepcoin/account/bills', params)

    def get_positions(self, params):
        return self.sign_request('GET', 'deepcoin/account/positions', params)

    def get_positions_history(self, params):
        return self.sign_request('GET', 'deepcoin/account/positions-history', params)

    def get_leverage_info(self, params):
        return self.sign_request('GET', 'deepcoin/account/leverage-info', params)

    def get_trade_fee(self, params):
        return self.sign_request('GET', 'deepcoin/account/trade-fee', params)

    # -- Trade reads (private) --
    def get_order(self, params):
        # Open (live / partially_filled) orders
        return self.sign_request('GET', 'deepcoin/trade/orderByID', params)

    def get_finish_order(self, params):
        # Terminal-state orders (filled / canceled)
        return self.sign_request('GET', 'deepcoin/trade/finishOrderByID', params)

    def get_order_history(self, params):
        return self.sign_request('GET', 'deepcoin/trade/orders-history', params)

    def get_pending_orders(self, params):
        return self.sign_request('GET', 'deepcoin/trade/v2/orders-pending', params)

    def get_trigger_orders_pending(self, params):
        return self.sign_request('GET', 'deepcoin/trade/trigger-orders-pending', params)

    def get_trigger_orders_history(self, params):
        return self.sign_request('GET', 'deepcoin/trade/trigger-orders-history', params)

    def get_fills(self, params):
        return self.sign_request('GET', 'deepcoin/trade/fills', params)

    # -- Trading (private) --
    def place_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/order', params)

    def trigger_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/trigger-order', params)

    def cancel_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/cancel-order', params)

    def batch_cancel_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/batch-cancel-order', params)

    def cancel_trigger_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/cancel-trigger-order', params)

    def amend_trigger_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/amend-trigger-order', params)

    def swap_cancel_all(self, params):
        return self.sign_request('POST', 'deepcoin/trade/swap/cancel-all', params)

    def replace_order(self, params):
        return self.sign_request('POST', 'deepcoin/trade/replace-order', params)

    def replace_order_sltp(self, params):
        return self.sign_request('POST', 'deepcoin/trade/replace-order-sltp', params)

    def batch_close_position(self, params):
        return self.sign_request('POST', 'deepcoin/trade/batch-close-position', params)

    def close_position_by_ids(self, params):
        return self.sign_request('POST', 'deepcoin/trade/close-position-by-ids', params)

    def increase_position(self, params):
        return self.sign_request('POST', 'deepcoin/trade/increase-position', params)

    def merge_positions(self, params):
        return self.sign_request('POST', 'deepcoin/trade/merge-positions', params)

    def set_leverage(self, params):
        return self.sign_request('POST', 'deepcoin/account/set-leverage', params)
