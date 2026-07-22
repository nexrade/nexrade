import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode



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
    MAINNET_URL = "https://open-api.bingx.com"
    TESTNET_URL = "https://open-api.bingx.com"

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

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        timestamp = str(int(time.time() * 1000))
        params = params or {}
        params['timestamp'] = timestamp

        query_string = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode(),
            query_string.encode(),
            hashlib.sha256
        ).hexdigest()

        headers = {
            'X-BX-APIKEY': self.api_key,
            'X-BX-SIGNATURE': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

        url = self.base_url + path
        response = self.session.request(method, url, params=params, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # Market Data endpoints
    def get_symbols(self, params=None):
        return self.public_request('GET', '/openApi/spot/v1/common/symbols', params)

    def get_tickers(self, params=None):
        return self.public_request('GET', '/openApi/spot/v1/ticker/24hr', params)


    def get_orderbook(self, params):
        return self.public_request('GET', '/openApi/spot/v1/market/depth', params)

    def get_trades(self, params):
        return self.public_request('GET', '/openApi/spot/v1/market/trades', params)

    def get_candlesticks(self, params):
        return self.public_request('GET', '/openApi/spot/v1/market/kline', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/openApi/spot/v1/trade/order', params)

    def batch_orders(self, params):
        return self.sign_request('POST', '/openApi/spot/v1/trade/batchOrders', params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/openApi/spot/v1/trade/cancel', params)

    def batch_cancel_orders(self, params):
        return self.sign_request('POST', '/openApi/spot/v1/trade/batchCancel', params)

    def get_order(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/trade/order', params)

    def get_open_orders(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/trade/openOrders', params)

    def get_order_history(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/trade/history', params)

    # Account endpoints
    def get_account_balances(self, params=None):
        return self.sign_request('GET', '/openApi/spot/v1/account/balances', params)

    def get_trade_history(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/trade/fills', params)

    # Wallet endpoints
    def get_deposit_address(self, params):
        currency = params.pop('currency')
        return self.sign_request('GET', f'/openApi/spot/v1/wallet/deposit/address/{currency}', params)

    def get_withdrawals(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/wallet/withdrawals', params)

    def get_deposits(self, params):
        return self.sign_request('GET', '/openApi/spot/v1/wallet/deposits', params)

    def withdraw(self, params):
        return self.sign_request('POST', '/openApi/spot/v1/wallet/withdraw', params)
