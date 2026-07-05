import time
import hmac
import hashlib
import requests
from typing import Dict, Any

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

    def _get_nonce(self):
        """Generate nonce using current timestamp in milliseconds"""
        return str(int(time.time() * 1000))

    def _sign_request(self, endpoint: str, nonce: str) -> str:
        """Generate signature for authenticated requests"""
        message = endpoint + nonce
        signature = hmac.new(
            self.api_secret.encode(),
            message.encode(),
            hashlib.sha512
        ).hexdigest()
        return signature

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
        """Make authenticated API request"""
        url = self.base_url + path
        nonce = self._get_nonce()
        signature = self._sign_request(path, nonce)
        
        headers = {
            'Api-Key': self.api_key,
            'Api-Sign': signature,
            'Api-Nonce': nonce,
            'Content-Type': 'application/json'
        }

        response = requests.request(
            method,
            url,
            headers=headers,
            json=params if method == 'POST' else None,
            params=params if method == 'GET' else None,
            timeout=self.timeout,
            proxies=self.proxies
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