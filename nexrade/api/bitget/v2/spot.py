import json
import time
import hmac
import base64
import datetime
# import requests
import requests
from hashlib import sha256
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



class BitgetSpotApi:
    MAINNET_URL = "https://api.bitget.com"
    TESTNET_URL = "https://api.bitget.com"

    def __init__(self, api_key, api_secret, passphrase, timeout=20,scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header= None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping=scraping

        self.session = pyureq.Session()

   
    def _request(self, method, request_path, params):
        def get_header(api_key, sign, timestamp, passphrase):
            header = dict()
            header['Content-Type'] = 'application/json'
            header['ACCESS-KEY'] = api_key
            header['ACCESS-SIGN'] = sign
            header['ACCESS-TIMESTAMP'] = str(timestamp)
            header['ACCESS-PASSPHRASE'] = passphrase
            return header

        def parse_params_to_str(params):
            url = '?'
            for key, value in params.items():
                url = url + str(key) + '=' + str(value) + '&'
            return url[0:-1]
        def get_timestamp():
            return str(int(time.time() * 1000))
        def sign(message, secret_key):
            mac = hmac.new(bytes(secret_key, encoding='utf8'), bytes(message, encoding='utf-8'), digestmod='sha256')
            d = mac.digest()
            return base64.b64encode(d)
        def pre_hash(timestamp, method, request_path, body):
            return str(timestamp) + str.upper(method) + request_path + body
        
        if method == "GET":
            request_path = request_path + parse_params_to_str(params)
        url = self.base_url + request_path

        timestamp = get_timestamp()
        body = json.dumps(params) if method == "POST" else ""
        sign = sign(pre_hash(timestamp, method, request_path, str(body)), self.api_secret)
        header = get_header(self.api_key, sign, timestamp, self.passphrase)

        response = None
        if method == "GET":
            response = self.session.get(url, headers=header,timeout=self.timeout, proxies=self.proxies)
        elif method == "POST":
            response = self.session.post(url, data=body, headers=header,timeout=self.timeout, proxies=self.proxies)
        elif method == "DELETE":
            response = self.session.delete(url, headers=header,timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        json_data = response.json()
            
        # ✅ CRITICAL: Delete response immediately after extraction
        del response
        
        return json_data
 

    def _request_without_params(self, method, request_path):
        return self._request(method, request_path, {})
    
    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()


    def sign_request(self, method, request_path, params):
        return self._request(method, request_path, params)



    # Spot API methods
    def spot_history_orders(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/history-orders', params)

    def spot_order_info(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/orderInfo', params)
    
    def spot_place_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/place-order', params)

    def spot_batch_orders(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/batch-orders', params)

    def spot_cancel_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/cancel-order', params)

    def spot_batch_cancel_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/batch-cancel-order', params)

    def spot_unfilled_orders(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/unfilled-orders', params)

    def spot_history_orders(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/history-orders', params)

    def spot_fills(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/fills', params)
    
    

    def spot_place_plan_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/place-plan-order', params)

    def spot_modify_plan_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/modify-plan-order', params)

    def spot_cancel_plan_order(self, params):
        return self.sign_request("POST", '/api/v2/spot/trade/cancel-plan-order', params)

    def spot_current_plan_order(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/current-plan-order', params)

    def spot_history_plan_order(self, params):
        return self.sign_request("GET", '/api/v2/spot/trade/history-plan-order', params)

    # Spot Account API methods
    def spot_account_assets(self, params):
        return self.sign_request("GET", '/api/v2/spot/account/assets', params)

    def spot_account_bills(self, params):
        return self.sign_request("GET", '/api/v2/spot/account/bills', params)

    def spot_account_transfer_records(self, params):
        return self.sign_request("GET", '/api/v2/spot/account/transferRecords', params)

    # Spot Market API methods
    def spot_coins(self, params):
        return self.public_request("GET", '/api/v2/spot/public/coins', params)

    def spot_symbols(self, params):
        return self.public_request("GET", '/api/v2/spot/public/symbols', params)

    def spot_recent_fills(self, params):
        return self.public_request("GET", '/api/v2/spot/market/fills', params)
    
    def spot_market_fills(self, params):
        return self.public_request("GET", '/api/v2/spot/market/fills-history', params)

    def spot_orderbook(self, params):
        return self.public_request("GET", '/api/v2/spot/market/orderbook', params)

    def spot_tickers(self, params):
        return self.public_request("GET", '/api/v2/spot/market/tickers', params)

    def spot_candles(self, params):
        return self.public_request("GET", '/api/v2/spot/market/candles', params)
    
    def get_currencies(self,params):
        return self.public_request("GET", '/api/v2/spot/public/coins', params)

    # Spot Wallet API methods
    def spot_transfer(self, params):
        return self.sign_request("POST", '/api/v2/spot/wallet/transfer', params)

    def spot_deposit_address(self, params):
        return self.sign_request("GET", '/api/v2/spot/wallet/deposit-address', params)

    def spot_withdrawal(self, params):
        return self.sign_request("POST", '/api/v2/spot/wallet/withdrawal', params)

    def spot_withdrawal_records(self, params):
        return self.sign_request("GET", '/api/v2/spot/wallet/withdrawal-records', params)

    def spot_deposit_records(self, params):
        return self.sign_request("GET", '/api/v2/spot/wallet/deposit-records', params)