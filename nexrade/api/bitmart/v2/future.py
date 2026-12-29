import json
import orjson
import time
import hmac
import hashlib
from urllib.parse import urlencode
import requests

import pyureq


class BitmartFutureApi:
    MAINNET_URL = 'https://api-cloud-v2.bitmart.com'
    TESTNET_URL = 'https://api-cloud-v2.bitmart.com'  # Bitmart has no public testnet

    def __init__(self, api_key=None, secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    def _sign_headers(self, method: str, params):
        timestamp = str(int(time.time() * 1000))
        body_str = ''
        if method == 'GET':
            if params:
                body_str = urlencode(params)
        else:
            if params:
                body_str = orjson.dumps(params).decode('utf-8')
        sign_payload = f'{timestamp}#{self.passphrase}#{body_str}'
        signature = hmac.new(
            self.secret.encode(),
            sign_payload.encode(),
            hashlib.sha256
        ).hexdigest()
        return {
            'X-BM-KEY': self.api_key,
            'X-BM-SIGN': signature,
            'X-BM-TIMESTAMP': timestamp,
            'Content-Type': 'application/json',
        }, body_str

    def public_request(self, method: str, path: str, params=None):
        url = self.base_url + path
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
       
        if method == 'GET':
            resp = self.scraping.get(url, headers=headers, params=params,
                                        timeout=self.timeout, proxies=self.proxies)
        else:
            resp = self.scraping.post(url, headers=headers, json=params,
                                        timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(resp.headers)
        return resp.json()
     

    def sign_request(self, method: str, path: str, params=None):
        headers, body_str = self._sign_headers(method, params)
        url = self.base_url + path
        try:
            if method == 'GET':
                # The signature covers urlencode(params); build the URL by hand
                # so the query string on the wire is byte-for-byte the one
                # that was signed.
                if params:
                    url = f'{url}?{urlencode(params)}'
                resp = self.session.get(url, headers=headers,
                                        timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.session.post(url, headers=headers, data=body_str,
                                         timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {'error': str(e)}

    # ── Public market data ──────────────────────────────────────────────────
    def get_orderbook(self, params):
        return self.public_request('GET', '/contract/public/depth', params)

    def get_symbols_details(self, params):
        return self.public_request('GET', '/contract/public/details', params)

    def get_kline(self, params):
        return self.public_request('GET', '/contract/public/kline', params)

    def get_funding_rate(self, params):
        return self.public_request('GET', '/contract/public/funding-rate', params)

    def get_funding_rate_history(self, params):
        return self.public_request('GET', '/contract/public/funding-rate-history', params)

    def get_market_trades(self, params):
        """Recent public trades for a futures contract.
        Returns `{code: 1000, data: [{symbol, price, qty, quote_qty, time, is_buyer_maker}]}`.
        `time` is in **seconds** (epoch); `is_buyer_maker` is provided directly.
        params: {'symbol': 'BTCUSDT', 'limit': 50}
        """
        return self.public_request('GET', '/contract/public/market-trade', params)

    def get_trades(self, params):
        """Recent public trades for a futures contract."""
        return self.public_request('GET', '/contract/public/trades', params)

    # ── Private account / position ──────────────────────────────────────────
    def get_assets_detail(self, params):
        return self.sign_request('GET', '/contract/private/assets-detail', params)

    def get_position(self, params):
        return self.sign_request('GET', '/contract/private/position-v2', params)

    # ── Private orders ──────────────────────────────────────────────────────
    def get_order(self, params):
        return self.sign_request('GET', '/contract/private/order', params)

    def get_open_orders(self, params):
        return self.sign_request('GET', '/contract/private/get-open-orders', params)

    def get_order_history(self, params):
        return self.sign_request('GET', '/contract/private/order-history', params)

    def submit_order(self, params):
        return self.sign_request('POST', '/contract/private/submit-order', params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/contract/private/cancel-order', params)

    def cancel_orders(self, params):
        return self.sign_request('POST', '/contract/private/cancel-orders', params)

    def modify_limit_order(self, params):
        return self.sign_request('POST', '/contract/private/modify-limit-order', params)

    def submit_leverage(self, params):
        return self.sign_request('POST', '/contract/private/submit-leverage', params)
