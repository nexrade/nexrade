import json
import time
import hmac
import hashlib
# import requests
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


class GateSpotApi:
    MAINNET_URL = "https://api.gateio.ws"
    TESTNET_URL = "https://fx-api-testnet.gateio.ws"

    def __init__(self, api_key=None, api_secret=None, timeout=20, scraping=requests, proxies=None,save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header= None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = pyureq.Session()
    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params,timeout=self.timeout)
        return response.json()


    def sign_request(self, method, path, params=None):
        timestamp = str(time.time())  # Current time in seconds with decimal precision
        params = params or {}
        
        # Create query string for GET and DELETE requests
        query_string = ''
        payload_string = ''
        
        # For GET and DELETE requests, parameters go in the query string
        if method in ['GET', 'DELETE']:
            if params:
                query_string = urlencode(params)
        else:
            # For other requests (POST, PUT), convert params to JSON string
            payload_string = json.dumps(params) if params else ''

        # Create hash of the payload (for any request method)
        # FIX: Always compute the hash instead of using hardcoded value
        if not payload_string:
            # Compute hash of empty string
            hashed_payload = hashlib.sha512(b'').hexdigest()
        else:
            m = hashlib.sha512()
            m.update(payload_string.encode('utf-8'))
            hashed_payload = m.hexdigest()

        # Create the string to sign
        sign_payload = f'{method}\n{path}\n{query_string}\n{hashed_payload}\n{timestamp}'

        # Generate the signature
        signature = hmac.new(
            self.api_secret.encode(),
            sign_payload.encode(),
            hashlib.sha512
        ).hexdigest()

        # Create headers
        headers = {
            'KEY': self.api_key,
            'Timestamp': timestamp,
            'SIGN': signature,
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        # Create URL
        url = self.base_url + path
        
        # For GET and DELETE requests, append query string to URL
        if method in ['GET', 'DELETE'] and query_string:
            url = f"{url}?{query_string}"
            response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        else:
            # For other methods like POST and PUT
            # Only send data if there is payload to send
            if payload_string:
                response = self.session.request(method, url, headers=headers, data=payload_string, timeout=self.timeout, proxies=self.proxies)
            else:
                response = self.session.request(method, url, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()


    # Market Data endpoints
    def get_currency_pairs(self, params=None):
        return self.public_request('GET', '/api/v4/spot/currency_pairs', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/api/v4/spot/tickers', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/api/v4/spot/order_book', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/api/v4/spot/trades', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/api/v4/spot/candlesticks', params)
    
    def get_currencies(self, params):
        return self.public_request('GET', '/api/v4/spot/currencies', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/api/v4/spot/orders', params)
    
    def batch_order(self, params):
        return self.sign_request('POST', '/api/v4/spot/batch_orders', params)
    
    def cancel_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('DELETE', f'/api/v4/spot/orders/{order_id}', params)
    
    def cancel_orders(self, params):
        return self.sign_request('POST', '/api/v4/spot/cancel_batch_orders', params)
    
    def get_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('GET', f'/api/v4/spot/orders/{order_id}', params)
    
    def get_open_orders(self, params):
        return self.sign_request('GET', '/api/v4/spot/open_orders', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/api/v4/spot/orders', params)

    # Account endpoints
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/api/v4/spot/accounts', params)
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/api/v4/spot/my_trades', params)

    # Wallet endpoints
    def get_deposit_address(self, params):
        currency = params.pop('currency')
        return self.sign_request('GET', f'/api/v4/wallet/deposit_address/{currency}', params)
    
    def get_withdrawals(self, params):
        return self.sign_request('GET', '/api/v4/wallet/withdrawals', params)
    
    def get_deposits(self, params):
        return self.sign_request('GET', '/api/v4/wallet/deposits', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/api/v4/wallet/withdrawals', params)
    


    # Subaccount endpoints
    def get_subaccounts(self, params=None):
        return self.sign_request('GET', '/api/v4/sub_accounts', params)
    
    def create_subaccount(self, params):
        return self.sign_request('POST', '/api/v4/sub_accounts', params)
    
    def get_subaccount(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}', params)
    
    def get_subaccount_keys(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/keys', params)
    
    def create_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('POST', f'/api/v4/sub_accounts/{sub_uid}/keys', params)
    
    def update_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        key = params.pop('key')
        return self.sign_request('PUT', f'/api/v4/sub_accounts/{sub_uid}/keys/{key}', params)
    
    def delete_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        key = params.pop('key')
        return self.sign_request('DELETE', f'/api/v4/sub_accounts/{sub_uid}/keys/{key}', params)
    
    def get_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        key = params.pop('key')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/keys/{key}', params)
    
    def lock_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        key = params.pop('key')
        return self.sign_request('POST', f'/api/v4/sub_accounts/{sub_uid}/keys/{key}/lock', params)
    
    def unlock_subaccount_key(self, params):
        sub_uid = params.pop('sub_uid')
        key = params.pop('key')
        return self.sign_request('DELETE', f'/api/v4/sub_accounts/{sub_uid}/keys/{key}/lock', params)
    
    def transfer_subaccount(self, params):
        return self.sign_request('POST', '/api/v4/wallet/sub_account_transfers', params)
    
    def get_subaccount_transfers(self, params=None):
        return self.sign_request('GET', '/api/v4/wallet/sub_account_transfers', params)
    
    def get_subaccount_balances(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/balances', params)
    
    def get_subaccount_margin_balances(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/margin_balances', params)
    
    def get_subaccount_futures_balances(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/futures_balances', params)
    
    def get_subaccount_cross_margin_balances(self, params):
        sub_uid = params.pop('sub_uid')
        return self.sign_request('GET', f'/api/v4/sub_accounts/{sub_uid}/cross_margin_balances', params)
    
    def get_rate_limit(self, params=''):
        return self.sign_request('GET', f'/api/v4/account/rate_limit', params)
    