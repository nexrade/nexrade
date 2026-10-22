import json
import orjson
import time
import hmac
import hashlib
import base64
import requests

import pyureq


class WhiteBitFutureApi:
    MAINNET_URL = 'https://whitebit.com'
    TESTNET_URL = 'https://whitebit.com'  # WhiteBit has no public testnet

    def __init__(self, api_key='', secret='', passphrase='', timeout=20,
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

    def _get_nonce(self):
        return int(time.time() * 1000)

    def _sign_payload(self, payload):
        return hmac.new(
            self.secret.encode('utf-8'),
            payload.encode('utf-8'),
            hashlib.sha512
        ).hexdigest()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        try:
            if method == 'GET':
                resp = self.scraping.get(url, params=params, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.scraping.post(url, json=params, headers=headers,
                                          timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, path, params=None):
        params = params or {}
        params['request'] = path
        params['nonce'] = self._get_nonce()
        params['nonceWindow'] = True

        body_json = orjson.dumps(params).decode('utf-8')
        payload = base64.b64encode(body_json.encode('utf-8')).decode('utf-8')
        signature = self._sign_payload(payload)

        headers = {
            'Content-type': 'application/json',
            'X-TXC-APIKEY': self.api_key,
            'X-TXC-PAYLOAD': payload,
            'X-TXC-SIGNATURE': signature,
        }
        url = self.base_url + path
        try:
            # ``data=`` a string sends the exact body bytes that were signed.
            resp = self.session.post(url, data=body_json, headers=headers,
                                     timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # -- Public --
    def get_markets(self, params=None):
        return self.public_request('GET', '/api/v4/public/markets', params)

    def get_futures_markets(self, params=None):
        return self.public_request('GET', '/api/v4/public/futures', params)

    def get_tickers(self, params=None):
        return self.public_request('GET', '/api/v4/public/ticker', params)

    def get_orderbook(self, params):
        market = params.get('market')
        query = {k: v for k, v in params.items() if k != 'market'}
        return self.public_request('GET', f'/api/v4/public/orderbook/{market}', query)

    def get_trades(self, params):
        market = params.get('market')
        query = {k: v for k, v in params.items() if k != 'market'}
        return self.public_request('GET', f'/api/v4/public/trades/{market}', query)

    def get_kline(self, params):
        return self.public_request('GET', '/api/v1/public/kline', params)

    def get_funding_history(self, params):
        market = params.get('market')
        query = {k: v for k, v in params.items() if k != 'market'}
        return self.public_request('GET', f'/api/v4/public/funding-history/{market}', query)

    # -- Private (collateral / futures) --
    def place_limit_order(self, params):
        return self.sign_request('/api/v4/order/collateral/limit', params)

    def place_market_order(self, params):
        return self.sign_request('/api/v4/order/collateral/market', params)

    def place_trigger_market_order(self, params):
        return self.sign_request('/api/v4/order/collateral/trigger-market', params)

    def place_stop_limit_order(self, params):
        return self.sign_request('/api/v4/order/collateral/stop-limit', params)

    def cancel_order(self, params):
        return self.sign_request('/api/v4/order/cancel', params)

    def cancel_all_orders(self, params=None):
        return self.sign_request('/api/v4/order/cancel/all', params)

    def get_open_orders(self, params=None):
        return self.sign_request('/api/v4/orders', params)

    def get_order_history(self, params=None):
        return self.sign_request('/api/v4/trade-account/order/history', params)

    def get_order(self, params):
        return self.sign_request('/api/v4/trade-account/order', params)

    def get_executed_history(self, params=None):
        return self.sign_request('/api/v4/trade-account/executed-history', params)

    # -- Collateral account --
    def get_collateral_balance(self, params=None):
        return self.sign_request('/api/v4/collateral-account/balance', params)

    def get_collateral_balance_summary(self, params=None):
        return self.sign_request('/api/v4/collateral-account/balance-summary', params)

    def set_leverage(self, params):
        return self.sign_request('/api/v4/collateral-account/leverage', params)

    def get_open_positions(self, params=None):
        return self.sign_request('/api/v4/collateral-account/positions/open', params)

    def get_positions_history(self, params=None):
        return self.sign_request('/api/v4/collateral-account/positions/history', params)
