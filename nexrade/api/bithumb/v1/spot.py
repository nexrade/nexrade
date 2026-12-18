import base64
import time
import hmac
import hashlib
import requests
from typing import Dict, Any
from urllib.parse import urlencode

import pyureq

class BithumbSpotApi:
    MAINNET_URL = "https://api.bithumb.com"
    TESTNET_URL = "https://api.bithumb.com"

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

    def _get_nonce(self):
        """Generate nonce using current timestamp in milliseconds"""
        return str(int(time.time() * 1000))

    def _sign_request(self, endpoint: str, body: str, nonce: str) -> str:
        """Generate signature for authenticated requests.

        Signs ``endpoint + "\\0" + body + "\\0" + nonce`` with HMAC-SHA512 and
        base64-encodes the digest. The body is the URL-encoded form payload
        with the ``endpoint`` field already merged in; spaces are rewritten
        from ``%20`` to ``+`` to match PHP's ``http_build_query`` convention
        that Bithumb's signature verifier expects.
        """
        # PHP http_build_query encodes spaces as '+'; match it here.
        body = body.replace('%20', '+')
        auth = endpoint + "\0" + body + "\0" + nonce
        digest = hmac.new(
            self.api_secret.encode(),
            auth.encode(),
            hashlib.sha512,
        ).digest()
        return base64.b64encode(digest).decode()

    def public_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make public API request"""
        url = self.base_url + path
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()


    def sign_request(self, method: str, path: str, params: Dict[str, Any] = None) -> Dict:
        """Make authenticated API request.

        Builds an ``application/x-www-form-urlencoded`` body that includes
        the ``endpoint`` field so the signature covers the request shape
        Bithumb verifies. ``/info/balance`` and other body-less endpoints
        still work because ``urlencode({'endpoint': path})`` produces a
        stable, well-defined body string.
        """
        url = self.base_url + path
        nonce = self._get_nonce()
        # endpoint must be part of the signed body for Bithumb's verifier.
        payload = dict(params or {})
        payload['endpoint'] = path
        body = urlencode(payload, doseq=True)
        signature = self._sign_request(path, body, nonce)

        headers = {
            'Api-Key': self.api_key,
            'Api-Sign': signature,
            'Api-Nonce': nonce,
            'Accept': 'application/json',
            'Content-Type': 'application/x-www-form-urlencoded',
        }

        response = self.session.request(
            method,
            url,
            headers=headers,
            data=body,
            timeout=self.timeout,
            proxies=self.proxies,
        )
        return response.json()

    # Market Data Endpoints
    def get_ticker(self, order_currency: str, payment_currency: str = 'KRW') -> Dict:
        """Get ticker information"""
        path = f'/public/ticker/{order_currency}_{payment_currency}'
        return self.public_request('GET', path)

    def get_orderbook(self, order_currency: str, payment_currency: str = 'KRW') -> Dict:
        """Get order book"""
        path = f'/public/orderbook/{order_currency}_{payment_currency}'
        return self.public_request('GET', path)

    def get_trades(self, order_currency: str, payment_currency: str = 'KRW') -> Dict:
        """Get recent trades"""
        path = f'/public/transaction_history/{order_currency}_{payment_currency}'
        return self.public_request('GET', path)

    # Account Endpoints
    def get_balance(self) -> Dict:
        """Get account balance"""
        return self.sign_request('POST', '/info/balance')

    def get_account_info(self) -> Dict:
        """Get account information"""
        return self.sign_request('POST', '/info/account')

    def get_order_detail(self, params: Dict[str, Any] = None) -> Dict:
        """List orders (open and/or completed): POST /info/orders.

        Documented parameters: ``order_currency`` (required), ``payment_currency``,
        ``order_id``, ``type`` (bid/ask), ``count`` (1-1000, default 100) and
        ``after`` (ms). Supplying ``order_id`` or ``type`` makes BOTH mandatory.
        """
        return self.sign_request('POST', '/info/orders', params)

    # Trading Endpoints
    def create_order(self, params: Dict[str, Any]) -> Dict:
        """Place a new order"""
        return self.sign_request('POST', '/trade/place', params)

    def cancel_order(self, params: Dict[str, Any]) -> Dict:
        """Cancel an existing order"""
        return self.sign_request('POST', '/trade/cancel', params)

    def batch_orders(self, params: Dict[str, Any]) -> Dict:
        """Place multiple orders"""
        return self.sign_request('POST', '/trade/batch_orders', params)

    # Wallet Endpoints
    def get_deposit_address(self, params: Dict[str, Any]) -> Dict:
        """Get deposit address"""
        return self.sign_request('POST', '/info/wallet_address', params)

    def withdraw(self, params: Dict[str, Any]) -> Dict:
        """Withdraw cryptocurrency"""
        return self.sign_request('POST', '/trade/btc_withdrawal', params)