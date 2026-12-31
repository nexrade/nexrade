"""BTSE Spot REST v3.3 with the separate v3.2 wallet balance endpoint."""

import hashlib
import hmac
import json
import time

import pyureq
import requests


class BtseSpotApi:
    MAINNET_URL = 'https://api.btse.com/spot'
    TESTNET_URL = 'https://testapi.btse.io/spot'

    def __init__(self, api_key='', secret='', timeout=10, scraping=requests,
                 proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ''
        self.secret = secret or ''
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.session = pyureq.Session()

    def _decode(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        status = response.status_code
        ok = 200 <= status < 300
        try:
            result = response.json()
        except ValueError:
            return {'error': 'Invalid BTSE JSON response' if ok else f'HTTP {status}'}

        # Preserve per-order statuses for the SDK, never echo an error body.
        fields = result if isinstance(result, dict) else {}
        code = fields.get('errorCode', fields.get('code'))
        if (not ok or fields.get('success') is False or fields.get('error')
                or code not in (None, 0, '0', 200, '200')
                or ((fields.get('message') or fields.get('msg')) and 'status' not in fields)
                or not isinstance(result, (dict, list))):
            error = f'HTTP {status}' if not ok else 'BTSE request failed'
            if isinstance(code, int):
                error += f': BTSE {code}'
            return {'error': error}
        return result

    def public_request(self, path, params):
        try:
            response = self.scraping.get(
                self.base_url + path, params=params, timeout=self.timeout,
                proxies=self.proxies, allow_redirects=False)
            return self._decode(response)
        except Exception as exc:
            return {'error': f'BTSE public request failed: {type(exc).__name__}'}

    def sign_request(self, method, path, params):
        if not all(isinstance(s, str) and s.strip() for s in (self.api_key, self.secret)):
            return {'error': 'Missing BTSE API credentials'}
        try:
            # Only the API path, millisecond nonce and exact body bytes are
            # signed. The /spot prefix and GET/DELETE queries are excluded.
            query = None
            body = b''
            if method in ('GET', 'DELETE'):
                query = {k: v for k, v in (params or {}).items() if v is not None}
            else:
                body = json.dumps(params or {}, separators=(',', ':'), allow_nan=False).encode()
            nonce = str(int(time.time() * 1000))
            message = (path + nonce).encode() + body
            headers = {
                'request-api': self.api_key,
                'request-nonce': nonce,
                'request-sign': hmac.new(self.secret.encode(), message, hashlib.sha384).hexdigest(),
                'Content-Type': 'application/json',
            }
            response = self.session.request(
                method, self.base_url + path, params=query, data=body or None,
                headers=headers, timeout=self.timeout, proxies=self.proxies,
                allow_redirects=False)
            return self._decode(response)
        except Exception as exc:
            return {'error': f'BTSE private request failed: {type(exc).__name__}'}

    def get_tickers(self, params):
        return self.public_request('/api/v3.3/market_summary', params)

    def get_orderbook(self, params):
        return self.public_request('/api/v3.3/orderbook/L2', params)

    def get_trades(self, params):
        return self.public_request('/api/v3.3/trades', params)

    def get_candlesticks(self, params):
        return self.public_request('/api/v3.3/ohlcv', params)

    def get_account_info(self, params):
        return self.sign_request('GET', '/api/v3.2/user/wallet', params)

    def create_order(self, params):
        return self.sign_request('POST', '/api/v3.3/order', params)

    def cancel_order(self, params):
        # BTSE treats missing IDs as a request to cancel the entire market.
        symbol = params.get('symbol') if isinstance(params, dict) else None
        if not isinstance(symbol, str) or not symbol.strip():
            return {'error': 'Missing BTSE cancellation symbol'}
        targets = [params[k] for k in ('orderID', 'clOrderID') if params.get(k) is not None]
        if len(targets) != 1 or not isinstance(targets[0], str) or not targets[0].strip():
            return {'error': 'Expected one BTSE cancellation target'}
        return self.sign_request('DELETE', '/api/v3.3/order', params)

    def get_order(self, params):
        return self.sign_request('GET', '/api/v3.3/order', params)

    def get_open_orders(self, params):
        return self.sign_request('GET', '/api/v3.3/user/open_orders', params)

    def get_trade_history(self, params):
        return self.sign_request('GET', '/api/v3.3/user/trade_history', params)
