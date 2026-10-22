import json
import orjson
import time
import requests
import hmac
import hashlib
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

class GateDeliveryApi:
    def __init__(self, api_key=None, api_secret=None, timeout=30, scraping=requests, proxies=None, save_header=False, settle='usdt'):
        """
        Initialize the Gate.io Delivery Futures API client

        Args:
            api_key (str): Your Gate.io API key
            api_secret (str): Your Gate.io API secret
            settle (str): Settlement currency ('usdt' or 'btc')
            timeout (int): Request timeout in seconds
            scraping (requests): Request library to use for public endpoints
            proxies (dict): Proxy settings for requests
            save_header (bool): Whether to save response headers
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.settle = settle
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = 'https://api.gateio.ws'
        self.session = pyureq.Session()  
        
  

    def public_request(self, method, path, params=None):
        """Make public request using scraping library"""
        url = f"{self.base_url}{path}"
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        """Make authenticated request using session wrapper - matches spot API format"""
        timestamp = str(time.time())  # Current time in seconds with decimal precision
        params = params or {}

        # Create query string for GET and DELETE requests
        query_string = ''  # For signature calculation (raw)
        url_query_string = ''  # For HTTP request (URL encoded)
        payload_string = ''

        # For GET and DELETE requests, parameters go in the query string
        if method in ['GET', 'DELETE']:
            if params:
                # For signature: raw query string with special character handling
                query_parts = []
                for key, value in params.items():
                    query_parts.append(f"{key}={value}")
                query_string = '&'.join(query_parts)
                # For HTTP request: URL encode
                url_query_string = urlencode(params, safe='')
        else:
            # For other requests (POST, PUT), convert params to JSON string
            payload_string = orjson.dumps(params).decode('utf-8') if params else ''

        # Create hash of the payload (for any request method)
        m = hashlib.sha512()
        m.update(payload_string.encode('utf-8'))
        hashed_payload = m.hexdigest()

        # If payload is empty, use the predefined hash for empty string
        if not payload_string:
            hashed_payload = hashlib.sha512(b'').hexdigest()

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
        if method in ['GET', 'DELETE'] and url_query_string:
            url = f"{url}?{url_query_string}"
            response = self.session.get(url, headers=headers, timeout=self.timeout, proxies=self.proxies)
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

    def _sign_request_with_query_params(self, method, path, query_params=None):
        """Special method for requests that need query parameters in POST/PUT requests"""
        timestamp = str(time.time())
        query_params = query_params or {}

        # For query parameters, they go in the query string even for POST
        # For signature: raw query string
        query_string = ''
        if query_params:
            query_parts = [f"{key}={value}" for key, value in query_params.items()]
            query_string = '&'.join(query_parts)
        # For HTTP request: URL encoded
        url_query_string = urlencode(query_params) if query_params else ''

        # For POST body, it's empty since params go in query
        payload_string = ''

        # Create hash of the payload (empty for this case)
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

        # Create URL with query parameters
        url = self.base_url + path
        if url_query_string:
            url = f"{url}?{url_query_string}"

        # Make the request (POST but with empty body since params are in query)
        response = self.session.post(url, headers=headers, timeout=self.timeout, proxies=self.proxies)

        if self.save_header:
            self.header = dict(response.headers)

        return response.json()

    # Market Data Endpoints (Public) - Delivery Futures
    def get_contracts(self, params=None):
        """List all delivery futures contracts"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/contracts'
        return self.public_request('GET', path, params)

    def get_contract(self, contract):
        """Get a single delivery contract"""
        path = f'/api/v4/delivery/{self.settle}/contracts/{contract}'
        return self.public_request('GET', path)

    def get_order_book(self, params):
        """Get delivery futures order book"""
        path = f'/api/v4/delivery/{self.settle}/order_book'
        default_params = {
            'interval': '0',
            'limit': 10,
        }
        default_params.update(params)
        return self.public_request('GET', path, default_params)

    def get_trades(self, params):
        """Get delivery futures trading history"""
        path = f'/api/v4/delivery/{self.settle}/trades'
        default_params = {'limit': 100}
        default_params.update(params)
        return self.public_request('GET', path, default_params)

    def get_candlesticks(self, params):
        """Get delivery futures candlesticks"""
        path = f'/api/v4/delivery/{self.settle}/candlesticks'

        # Extract parameters from params dict
        contract = params.get('contract')
        interval = params.get('interval', '5m')
        from_time = params.get('from_time') or params.get('from')
        to_time = params.get('to_time') or params.get('to')
        limit = params.get('limit', 100)

        request_params = {
            'contract': contract,
            'interval': interval
        }

        # Gate.io API doesn't allow limit when from/to are specified
        if from_time is not None or to_time is not None:
            if from_time is not None:
                request_params['from'] = from_time
            if to_time is not None:
                request_params['to'] = to_time
            # Explicitly do NOT include limit when using time range
        else:
            # Only include limit when not using time range
            request_params['limit'] = limit

        return self.public_request('GET', path, request_params)

    def get_tickers(self, params=None):
        """List delivery futures tickers"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/tickers'
        return self.public_request('GET', path, params)

    def get_settlement_history(self, params=None):
        """Get delivery futures settlement history"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/settlements'
        default_params = {'limit': 100}
        default_params.update(params)
        return self.public_request('GET', path, default_params)

    # Trading Endpoints (Private) - Delivery Futures
    def list_positions(self, params=None):
        """List delivery futures positions"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/positions'
        return self.sign_request('GET', path, params)

    def get_position(self, contract):
        """Get single delivery futures position"""
        path = f'/api/v4/delivery/{self.settle}/positions/{contract}'
        return self.sign_request('GET', path)

    def update_position_margin(self, contract, change):
        """Update delivery futures position margin"""
        path = f'/api/v4/delivery/{self.settle}/positions/{contract}/margin'
        params = {'change': change}
        return self.sign_request('POST', path, params)

    def update_position_leverage(self, params):
        """Update delivery futures position leverage"""
        contract = params.pop('contract')  # Remove contract from params since it's in the path
        path = f'/api/v4/delivery/{self.settle}/positions/{contract}/leverage'

        # Extract leverage parameters from params
        leverage_params = {}
        if 'leverage' in params:
            leverage_params['leverage'] = params.pop('leverage')
        if 'cross_leverage_limit' in params:
            leverage_params['cross_leverage_limit'] = params.pop('cross_leverage_limit')
        if 'pid' in params:
            leverage_params['pid'] = params.pop('pid')

        # Create custom sign_request call for this specific case
        return self._sign_request_with_query_params('POST', path, leverage_params)

    def create_order(self, params):
        """
        Create a delivery futures order

        Args:
            params (dict): Order parameters including contract, size, price, etc.
        """
        path = f'/api/v4/delivery/{self.settle}/orders'

        # Ensure required fields are present
        data = params.copy()

        # Convert price to string if present
        if 'price' in data and data['price'] is not None:
            data['price'] = str(data['price'])

        return self.sign_request('POST', path, data)

    def get_order(self, order_id):
        """Get a single delivery futures order"""
        path = f'/api/v4/delivery/{self.settle}/orders/{order_id}'
        return self.sign_request('GET', path)

    def cancel_order(self, order_id):
        """Cancel a single delivery futures order"""
        path = f'/api/v4/delivery/{self.settle}/orders/{order_id}'
        return self.sign_request('DELETE', path)

    def cancel_all_orders(self, params=None):
        """Cancel all open delivery futures orders"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/orders'
        return self.sign_request('DELETE', path, params)

    def list_orders(self, params=None):
        """List delivery futures orders"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/orders'
        default_params = {
            'status': 'open',
            'limit': 100,
            'offset': 0
        }
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    # Account Endpoints (Private) - Delivery Futures
    def get_account(self):
        """Query delivery futures account"""
        path = f'/api/v4/delivery/{self.settle}/accounts'
        return self.sign_request('GET', path)

    def get_account_book(self, params=None):
        """Query delivery futures account book"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/account_book'
        default_params = {
            'limit': 100,
            'offset': 0
        }
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    # Trading History Endpoints - Delivery Futures
    def get_my_trades(self, params=None):
        """List personal delivery futures trading history"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/my_trades'
        default_params = {'limit': 100, 'offset': 0}
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    def get_my_trades_timerange(self, params=None):
        """List personal delivery futures trading history by time range"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/my_trades_timerange'
        default_params = {'limit': 100, 'offset': 0}
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    def get_position_close(self, params=None):
        """List delivery futures position close history"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/position_close'
        default_params = {'limit': 100, 'offset': 0}
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    def get_liquidates(self, params=None):
        """List delivery futures liquidation history"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/liquidates'
        default_params = {'limit': 100}
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    def get_settlements(self, params=None):
        """List delivery futures settlement history"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/settlements'
        default_params = {'limit': 100}
        default_params.update(params)
        return self.sign_request('GET', path, default_params)

    def get_fee_rates(self, params=None):
        """Query user delivery futures trading fee rates"""
        if params is None:
            params = {}
        path = f'/api/v4/delivery/{self.settle}/fee'
        return self.sign_request('GET', path, params)

    def cancel_batch_orders(self, params):
        """Cancel a batch of delivery futures orders with an ID list"""
        path = f'/api/v4/delivery/{self.settle}/batch_cancel_orders'
        return self.sign_request('POST', path, params)

    def amend_batch_orders(self, params):
        """Batch modify delivery futures orders with specified IDs"""
        path = f'/api/v4/delivery/{self.settle}/batch_amend_orders'
        return self.sign_request('POST', path, params)

    # Price-triggered Order Endpoints - Delivery Futures
    def create_price_triggered_order(self, params):
        """Create a price-triggered delivery futures order"""
        path = f'/api/v4/delivery/{self.settle}/price_orders'
        return self.sign_request('POST', path, params)
