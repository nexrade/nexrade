import base64
import json
import time
import hmac
import hashlib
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


class PoloniexFutureApi:
    MAINNET_URL = "https://api.poloniex.com"
    TESTNET_URL = "https://api.poloniex.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping

        self.session = pyureq.Session()

    def public_request(self, method, path, params=None):
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        try:
            response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
            return orjson.loads(response.content)
        except Exception as e:
            return {"code": -1, "msg": str(e)}

    def sign_request(self, method, path, params=None):
        """Authenticated request — mirrors PoloniexSpotApi signing:
        HMAC-SHA256 over "{METHOD}\\n{path}\\n{query}" where query is the
        alphabetically sorted params (+ signTimestamp) for GET, or
        "requestBody={json}&signTimestamp={ts}" for POST/DELETE."""
        timestamp = int(time.time() * 1000)  # Milliseconds since epoch
        method = method.upper()
        params = params if params is not None else {}

        # Handle GET requests differently from POST/DELETE
        if method == "GET":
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
        sign_payload = f"{method}\n{path}\n{query_string}"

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
        try:
            if method == "GET":
                response = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                    proxies=self.proxies
                )
            elif method == "POST":
                response = self.session.post(
                    url,
                    data=json.dumps(params),
                    headers=headers,
                    timeout=self.timeout,
                    proxies=self.proxies
                )
            elif method == "DELETE":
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
        except Exception as e:
            return {"code": -1, "msg": str(e)}

    # -- Market Data Endpoints (Public) -- all (self, params) --

    def get_order_book(self, params):
        """GET /v3/market/orderBook — limit must be one of 5,10,20,100,150"""
        return self.public_request("GET", "/v3/market/orderBook", params)

    def get_tickers(self, params):
        """GET /v3/market/tickers — 24h market info (all symbols if no symbol)"""
        return self.public_request("GET", "/v3/market/tickers", params)

    def get_instruments(self, params):
        """GET /v3/market/instruments — product info (filterable by symbol)"""
        return self.public_request("GET", "/v3/market/instruments", params)

    def get_all_instruments(self, params):
        """GET /v3/market/allInstruments — full product info for all symbols"""
        return self.public_request("GET", "/v3/market/allInstruments", params)

    def get_candles(self, params):
        """GET /v3/market/candles — K-line data (interval MINUTE_1..WEEK_1)"""
        return self.public_request("GET", "/v3/market/candles", params)

    def get_trades(self, params):
        """GET /v3/market/trades — recent public trades"""
        return self.public_request("GET", "/v3/market/trades", params)

    def get_funding_rate(self, params):
        """GET /v3/market/fundingRate — current funding rate"""
        return self.public_request("GET", "/v3/market/fundingRate", params)

    # -- Trading Endpoints (Private) --

    def place_order(self, params):
        """POST /v3/trade/order"""
        return self.sign_request("POST", "/v3/trade/order", params)

    def cancel_order(self, params):
        """DELETE /v3/trade/order — body: {symbol, ordId|clOrdId}"""
        return self.sign_request("DELETE", "/v3/trade/order", params)

    def cancel_batch_orders(self, params):
        """DELETE /v3/trade/batchOrders — max 10 orders per request"""
        return self.sign_request("DELETE", "/v3/trade/batchOrders", params)

    def cancel_all_orders(self, params):
        """DELETE /v3/trade/allOrders — optional symbol/side filter"""
        return self.sign_request("DELETE", "/v3/trade/allOrders", params)

    def get_open_orders(self, params):
        """GET /v3/trade/order/opens — unfilled orders"""
        return self.sign_request("GET", "/v3/trade/order/opens", params)

    def get_order_details(self, params):
        """GET /v3/trade/order/details — by ordId or clOrdId"""
        return self.sign_request("GET", "/v3/trade/order/details", params)

    def get_order_history(self, params):
        """GET /v3/trade/order/history"""
        return self.sign_request("GET", "/v3/trade/order/history", params)

    # -- Position Endpoints (Private) --

    def get_positions(self, params):
        """GET /v3/trade/position/opens — currently open positions"""
        return self.sign_request("GET", "/v3/trade/position/opens", params)

    def get_position_history(self, params):
        """GET /v3/trade/position/history"""
        return self.sign_request("GET", "/v3/trade/position/history", params)

    def set_leverage(self, params):
        """POST /v3/position/leverage — body: {symbol, lever, mgnMode, posSide}"""
        return self.sign_request("POST", "/v3/position/leverage", params)

    # -- Account Endpoints (Private) --

    def get_account(self, params):
        """GET /v3/account/balance — futures account balance"""
        return self.sign_request("GET", "/v3/account/balance", params)
