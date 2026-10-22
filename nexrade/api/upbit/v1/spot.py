import time
import hmac
import hashlib
import jwt
import requests
from typing import Dict, Any
from urllib.parse import urlencode

import pyureq

class UpbitSpotApi:
    MAINNET_URL = "https://api.upbit.com"
    TESTNET_URL = "https://api.upbit.com"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make public API request using configured scraping method"""
        url = self.base_url + path
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()


    def sign_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make authenticated API request.

        Upbit's verifier requires ``query_hash`` (SHA-512 over the canonical
        sorted form-encoded query/body string) on **every** signed call —
        GET and POST alike. The previous implementation only hashed GET
        requests, which caused every authenticated POST/DELETE to return
        401 ``invalid token``.

        The canonical form is ``urlencode(sorted(params.items()))``. We
        pass that exact string as ``params=`` (for GET/DELETE) or
        ``data=`` (for POST) so what the server sees in the request
        matches what we hashed. ``requests`` does no further encoding
        when ``params`` is a string.

        PyJWT 2.x requires the algorithm to be pinned explicitly — the
        older implicit-HS256 default was removed.
        """
        url = self.base_url + path
        params = params or {}
        # Canonical (sorted) form-encoded string is what Upbit hashes
        # server-side; same string goes on the wire so the two match.
        canonical = urlencode(sorted(params.items())) if params else ''

        payload = {
            'access_key': self.api_key,
            'nonce': str(int(time.time() * 1000)),
        }
        if canonical:
            payload['query_hash'] = hashlib.sha512(canonical.encode()).hexdigest()
            payload['query_hash_alg'] = 'SHA512'

        jwt_token = jwt.encode(payload, self.api_secret, algorithm='HS256')
        headers = {
            'Authorization': f'Bearer {jwt_token}',
            'Accept': 'application/json',
        }

        # The canonical string is already url-encoded, so it is appended to the
        # URL by hand — pyureq's ``params=`` cannot take a pre-encoded string.
        if canonical:
            url = f'{url}?{canonical}'

        if method == 'GET':
            response = self.session.get(
                url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies,
            )
        elif method == 'DELETE':
            response = self.session.delete(
                url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies,
            )
        else:  # POST
            # Upbit private POSTs accept form-urlencoded bodies; sending
            # JSON here would break both the hash and the wire format.
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            response = self.session.post(
                url,
                headers=headers,
                data=canonical,
                timeout=self.timeout,
                proxies=self.proxies,
            )

        return response.json()





    # Market Data endpoints
    def get_markets(self):
        """Get list of available markets"""
        return self.public_request('GET', '/v1/market/all')

    def get_tickers(self, params=None):
        """Get ticker information for specified markets"""
        return self.public_request('GET', '/v1/ticker', params )

    def get_orderbook(self, params):
        """Get orderbook for specified markets"""
        return self.public_request('GET', '/v1/orderbook', params)

    def get_trades(self, params=None):
        """Get recent trades for a market"""
        return self.public_request('GET', '/v1/trades/ticks', params)
    
    def get_candles(self, params=None):
        return self.public_request('GET', '/v1/candles/months', params)
    

    def get_candles_minutes(self, params=None):
        """Get minute candlestick data
        
        params:
            - market: Market code
            - unit: Minute unit (1, 3, 5, 15, 10, 30, 60, 240)
            - to: Last candle time 
            - count: Number of candles
        """
        if params and 'unit' in params:
            unit = params.pop('unit')
        else:
            unit = 1
        return self.public_request('GET', f'/v1/candles/minutes/{unit}', params)

    def get_candles_days(self, params=None):
        """Get daily candlestick data
        
        params:
            - market: Market code
            - to: Last candle time 
            - count: Number of candles
            - converting_price_unit: Convert price unit for KRW markets
        """
        return self.public_request('GET', '/v1/candles/days', params)

    def get_candles_weeks(self, params=None):
        """Get weekly candlestick data
        
        params:
            - market: Market code
            - to: Last candle time 
            - count: Number of candles
        """
        return self.public_request('GET', '/v1/candles/weeks', params)

    def get_candles_months(self, params=None):
        """Get monthly candlestick data
        
        params:
            - market: Market code
            - to: Last candle time 
            - count: Number of candles
        """
        return self.public_request('GET', '/v1/candles/months', params)

    def get_candles_years(self, params=None):
        """Get yearly candlestick data
        
        params:
            - market: Market code
            - to: Last candle time 
            - count: Number of candles
        """
        return self.public_request('GET', '/v1/candles/years', params)

    # Account endpoints
    def get_accounts(self):
        """Get account information"""
        return self.sign_request('GET', '/v1/accounts')

    def get_order(self, params):
        """Get specific order details"""
        return self.sign_request('GET', '/v1/order', params)

    def get_orders(self, params=None):
        """Get list of orders"""
        return self.sign_request('GET', '/v1/orders', params)

    # Trading endpoints
    def create_order(self, params):
        """Create a new order"""
        return self.sign_request('POST', '/v1/orders', params)

    def cancel_order(self, params):
        """Cancel an existing order"""
        return self.sign_request('DELETE', '/v1/order', params)

    def batch_orders(self, orders):
        """Place multiple orders"""
        return self.sign_request('POST', '/v1/orders', orders)

    # Wallet endpoints
    def get_deposit_address(self, params):
        """Get deposit address for currency"""
        return self.sign_request('GET', '/v1/deposits/coin_address',params)

    def get_withdraws(self, params=None):
        """Get withdrawal history"""
        return self.sign_request('GET', '/v1/withdraws', params)

    def get_deposits(self, params=None):
        """Get deposit history"""
        return self.sign_request('GET', '/v1/deposits', params)

    def withdraw(self, params):
        """Request cryptocurrency withdrawal"""
        return self.sign_request('POST', '/v1/withdraws/coin', params)