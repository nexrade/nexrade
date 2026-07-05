import base64
import time
import hmac
import hashlib
import requests
from urllib.parse import urlencode
import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

if project_root not in sys.path:
    sys.path.insert(0, project_root)


class HTXFutureApi:
    MAINNET_URL = 'https://api.hbdm.com'
    TESTNET_URL = 'https://api.hbdm.com'  # HTX has no public futures testnet
    HOST = 'api.hbdm.com'

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.scraping = scraping
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        try:
            if method == 'GET':
                response = self.scraping.get(url, params=params, headers=headers,
                                             timeout=self.timeout, proxies=self.proxies)
            else:
                response = self.scraping.post(url, json=params, headers=headers,
                                              timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(response.headers)
            return response.json()
        except Exception as e:
            return {'error': str(e)}

    def _build_signed_query(self, method, path, query_params):
        sorted_qs = urlencode(sorted(query_params.items()))
        pre_signed = f'{method}\n{self.HOST}\n{path}\n{sorted_qs}'
        signature = base64.b64encode(
            hmac.new(self.api_secret.encode('utf-8'),
                     pre_signed.encode('utf-8'),
                     hashlib.sha256).digest()
        ).decode('utf-8')
        return {**query_params, 'Signature': signature}

    def sign_request(self, method, path, params=None):
        params = params or {}
        auth_params = {
            'AccessKeyId': self.api_key,
            'SignatureMethod': 'HmacSHA256',
            'SignatureVersion': '2',
            'Timestamp': time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime()),
        }
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        url = f'{self.base_url}{path}'
        try:
            if method == 'GET':
                signed = self._build_signed_query(method, path, {**auth_params, **params})
                response = self.scraping.get(url, params=signed, headers=headers,
                                             timeout=self.timeout, proxies=self.proxies)
            else:
                signed = self._build_signed_query(method, path, auth_params)
                response = self.scraping.post(f'{url}?{urlencode(signed)}', json=params,
                                              headers=headers,
                                              timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(response.headers)
            return response.json()
        except Exception as e:
            return {'error': str(e)}

    # ── Market Data (public) ─────────────────────────────────────────────

    def get_contract_info(self, params=None):
        return self.public_request('GET', '/linear-swap-api/v1/swap_contract_info', params)

    def get_orderbook(self, params):
        return self.public_request('GET', '/linear-swap-ex/market/depth', params)

    def get_tickers(self, params=None):
        return self.public_request('GET', '/linear-swap-ex/market/detail/batch_merged', params)

    def get_merged(self, params):
        return self.public_request('GET', '/linear-swap-ex/market/detail/merged', params)

    def get_kline(self, params):
        return self.public_request('GET', '/linear-swap-ex/market/history/kline', params)

    def get_market_trades(self, params):
        return self.public_request('GET', '/linear-swap-ex/market/history/trade', params)

    def get_funding_rate(self, params):
        return self.public_request('GET', '/linear-swap-api/v1/swap_funding_rate', params)

    # ── Trading (cross margin) ────────────────────────────────────────────

    def place_order(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_order', params)

    def cancel_order(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_cancel', params)

    def cancel_all_orders(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_cancelall', params)

    def get_open_orders(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_openorders', params)

    def get_order_detail(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_order_info', params)

    def get_order_history(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_hisorders', params)

    # ── Position / Account ────────────────────────────────────────────────

    def get_positions(self, params=None):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_position_info', params)

    def set_leverage(self, params):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_switch_lever_rate', params)

    def get_account_info(self, params=None):
        return self.sign_request('POST', '/linear-swap-api/v1/swap_cross_account_info', params)

    def get_financial_record(self, params):
        return self.sign_request('POST', '/linear-swap-api/v3/swap_financial_record', params)

    def get_close_pnl(self, params):
        return self.sign_request('POST', '/linear-swap-api/v3/swap_cross_position_history', params)
