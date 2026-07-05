import base64
import json
import time
import hmac
import hashlib
# import requests
import requests

from urllib.parse import urlencode





import sys
import os
import orjson
# Get the project root directory (3 levels up from this file)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(current_file))))

# Add to sys.path if not already there
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import pyureq 

class PoloniexSpotApi:
    MAINNET_URL = "https://api.poloniex.com"
    TESTNET_URL = "https://api.poloniex.com"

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
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return orjson.loads(response.content)
  
        
    def sign_request(self, method, path, params=None):
        timestamp = int(time.time() * 1000)  # Milliseconds since epoch
        params = params or {}
        
        # Handle GET requests differently from POST/DELETE
        if method.upper() == "GET":
            params["signTimestamp"] = timestamp
            # Sort parameters alphabetically as shown in the example
            sorted_params = sorted(params.items(), key=lambda x: x[0])
            query_string = urlencode(sorted_params)
            # Remove signTimestamp after generating query string
            del params["signTimestamp"]
        else:
            # For POST/DELETE, format as shown in example
            request_body = json.dumps(params)
            query_string = f"requestBody={request_body}&signTimestamp={timestamp}"

        # Create signature string
        sign_payload = f"{method.upper()}\n{path}\n{query_string}"
        
        # Generate signature using HMAC-SHA256 and base64 encoding
        signature = base64.b64encode(
            hmac.new(
                self.api_secret.encode('utf-8'),
                sign_payload.encode('utf-8'),
                hashlib.sha256
            ).digest()
        ).decode()

        # Prepare headers
        headers = {
            'key': self.api_key,
            'signTimestamp': str(timestamp),
            'signature': signature,
            'Content-Type': 'application/json'
        }

        # Make the request
        url = self.base_url + path
        if method.upper() == "GET":
            response = self.session.get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies
               
            )
        elif method.upper() == "POST":
            response = self.session.post(
                url,
                data=json.dumps(params),
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies
            )
        elif method.upper() == "DELETE":
            response = self.session.delete(
                url,
                data=json.dumps(params),
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies
            )
        else:
            raise ValueError(f"Unsupported HTTP method: {method}")
        if self.save_header:
            self.header = dict(response.headers)
        return orjson.loads(response.content)  

    # Market Data endpoints
    def get_symbols(self, params=None):
        return self.public_request('GET', '/markets', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/markets/ticker24h', params)
    
    def get_orderbook(self, params):
        symbol = params.pop('symbol', '')
        return self.public_request('GET', f'/markets/{symbol}/orderBook', params)
    
    def get_trades(self, params):
        symbol = params.pop('symbol', '')
        return self.public_request('GET', f'/markets/{symbol}/trades', params)
    
    def get_currencies(self, params):
        return self.public_request('GET', f'/currencies', params)
    
    def get_candlesticks(self, params):
        symbol = params.pop('symbol', '')
        return self.public_request('GET', f'/markets/{symbol}/candles', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/orders', params)
    
    def batch_order(self, params):
        return self.sign_request('POST', '/orders/batch', params)
    
    def cancel_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('DELETE', f'/orders/{order_id}', params)
    
    def cancel_orders(self, params):
        return self.sign_request('DELETE', '/orders/cancelByIds', params)
    
    def get_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('GET', f'/orders/{order_id}', params)
    
    def get_open_orders(self, params):
        return self.sign_request('GET', '/orders', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/orders/history', params)

    # Account endpoints
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/accounts/balances', params)
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/trades', params)

    # Wallet endpoints
    def get_deposit_address(self, params):
        return self.sign_request('GET', '/wallets/addresses', params)
    
    def get_withdrawals(self, params):
        return self.sign_request('GET', '/wallets/withdrawals', params)
    
    def get_deposits(self, params):
        return self.sign_request('GET', '/wallets/deposits', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/wallets/withdraw', params)