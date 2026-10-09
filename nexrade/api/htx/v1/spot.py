import base64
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

class HTXSpotApi:
    MAINNET_URL = "https://api.huobi.pro"
    TESTNET_URL = "https://api.huobi.pro"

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
        """
        Sign request with proper handling for both GET and POST methods
        
        Args:
            method (str): HTTP method ('GET' or 'POST')
            path (str): API endpoint path
            params (dict, optional): Request parameters
            
        Returns:
            dict: API response as JSON
        """
        timestamp = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())
        params = params or {}
        
        # For POST requests, we need to handle differently:
        # - Authentication params go in the query string
        # - Request data goes in the POST body
        if method == 'POST':
            # Create auth params (these go in the query string)
            auth_params = {
                'AccessKeyId': self.api_key,
                'SignatureMethod': 'HmacSHA256',
                'SignatureVersion': '2',
                'Timestamp': timestamp
            }
            
            # Step 4 & 5: Sort parameters by ASCII order and create a query string for signing
            query_string = urlencode(sorted(auth_params.items()))
            
            # Step 6: Create the pre-signed text according to the documentation
            pre_signed_text = f'{method}\n{self.base_url.replace("https://", "")}\n{path}\n{query_string}'
            
            # Step 7: Generate the signature using HMAC-SHA256 and encode with base64
            signature = base64.b64encode(
                hmac.new(
                    self.api_secret.encode('utf-8'),
                    pre_signed_text.encode('utf-8'),
                    hashlib.sha256
                ).digest()
            ).decode('utf-8')
            
            # Add the signature to auth params
            auth_params['Signature'] = signature
            
            headers = {
                'Content-Type': 'application/json',
                'Accept': 'application/json'
            }
            
            # For POST requests, the parameters are sent in the request body as JSON
            # while the authentication parameters are in the URL
            url = f"{self.base_url}{path}?{urlencode(auth_params)}"
            
            # Send the request with auth params in URL and order params in body
            response = self.session.post(
                url, 
                json=params,  # Order params go in the body as JSON
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies
            )
        else:  # GET request
            # Add required authentication parameters to the main params
            params.update({
                'AccessKeyId': self.api_key,
                'SignatureMethod': 'HmacSHA256',
                'SignatureVersion': '2',
                'Timestamp': timestamp
            })
            
            # Step 4 & 5: Sort parameters by ASCII order and create a query string
            params_sorted = sorted(params.items())
            query_string = urlencode(params_sorted)
            
            # Step 6: Create the pre-signed text according to the documentation
            pre_signed_text = f'{method}\n{self.base_url.replace("https://", "")}\n{path}\n{query_string}'
            
            # Step 7: Generate the signature using HMAC-SHA256 and encode with base64
            signature = base64.b64encode(
                hmac.new(
                    self.api_secret.encode('utf-8'),
                    pre_signed_text.encode('utf-8'),
                    hashlib.sha256
                ).digest()
            ).decode('utf-8')
            
            # Step 8: Add the signature to the request parameters
            params['Signature'] = signature
            
            headers = {
                'Content-Type': 'application/json',
                'Accept': 'application/json'
            }
            
            url = f"{self.base_url}{path}"
            response = self.session.get(url, params=params, headers=headers, timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    # Market Data endpoints
    def get_currency_pairs(self, params=None):
        return self.public_request('GET', '/v1/common/symbols', params)
    
    def get_tickers(self, params=None):
        return self.public_request('GET', '/market/tickers', params)
    
    def get_orderbook(self, params):
        return self.public_request('GET', '/market/depth', params)
    
    def get_trades(self, params):
        return self.public_request('GET', '/market/history/trade', params)
    
    def get_candlesticks(self, params):
        return self.public_request('GET', '/market/history/kline', params)
    
    def get_currencies(self, params):
        return self.public_request('GET', '/v2/reference/currencies', params)

    # Trading endpoints
    def create_order(self, params):
        return self.sign_request('POST', '/v1/order/orders/place', params)
    
    def batch_order(self, params):
        return self.sign_request('POST', '/v1/order/batch-orders', params)
    
    def cancel_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('POST', f'/v1/order/orders/{order_id}/submitcancel', params)
    
    def cancel_order_by_client_id(self, params):
        return self.sign_request('POST', f'/v1/order/orders/submitCancelClientOrder ', params)
    
    def cancel_orders(self, params):
        return self.sign_request('POST', '/v1/order/orders/batchcancel', params)
    
    def get_order(self, params):
        order_id = params.pop('order_id')
        return self.sign_request('GET', f'/v1/order/orders/{order_id}', params)
    
    def get_open_orders(self, params):
        return self.sign_request('GET', '/v1/order/openOrders', params)
    
    def get_order_history(self, params):
        return self.sign_request('GET', '/v1/order/history', params)

    # Account endpoints
    def get_account_info(self, params=None):
        return self.sign_request('GET', '/v1/account/accounts', params)
    
    def get_account_balance(self, account_id, params=None):
        return self.sign_request('GET', f'/v1/account/accounts/{account_id}/balance', params)
    
    def get_trade_history(self, params):
        return self.sign_request('GET', '/v1/order/matchresults', params)

    # Wallet endpoints
    def transfer(self, params):
        return self.sign_request('POST', '/v2/account/transfer', params)

    def get_deposit_address(self, params):
        currency = params.pop('currency')
        return self.sign_request('GET', f'/v2/account/deposit/address', {'currency': currency})
    
    def get_withdrawals(self, params):
        return self.sign_request('GET', '/v1/query/deposit-withdraw', params)
    
    def get_deposits(self, params):
        return self.sign_request('GET', '/v1/query/deposit-withdraw', params)
    
    def withdraw(self, params):
        return self.sign_request('POST', '/v1/dw/withdraw/api/create', params)