import json
import time
import hmac
import hashlib
import base64
import requests
from urllib.parse import urlencode

class KuCoinFutureApi:
    MAINNET_URL = "https://api-futures.kucoin.com"
    TESTNET_URL = "https://api-sandbox-futures.kucoin.com"

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=20, scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.scraping = scraping
        self.session = requests.Session() if hasattr(requests, 'Session') else None
        
  
        
    def public_request(self, method, path, params=None):
        """Make a public request"""
        url = self.base_url + path
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }
        
        if params and method == 'GET':
            url += '?' + urlencode(params)
            response = self.scraping.request(method, url, headers=headers, timeout=self.timeout)
        else:
            response = self.scraping.request(method, url, headers=headers, json=params, timeout=self.timeout)
        
        return response.json()

    def sign_request(self, method, path, params=None):
        """Make a signed private request"""
        timestamp = str(int(time.time() * 1000))
        
        url = self.base_url + path
        
        if params and method == 'GET':
            query_string = urlencode(params)
            url = url + '?' + query_string
            str_to_sign = timestamp + method + path + '?' + query_string
            request_body = None
        else:
            if params:
                json_params = json.dumps(params, separators=(',', ':'), sort_keys=True)
                str_to_sign = timestamp + method + path + json_params
                request_body = json_params
            else:
                str_to_sign = timestamp + method + path
                request_body = None
        
        signature = base64.b64encode(
            hmac.new(
                self.api_secret.encode('utf-8'),
                str_to_sign.encode('utf-8'),
                hashlib.sha256
            ).digest()
        ).decode()
        
        passphrase = base64.b64encode(
            hmac.new(
                self.api_secret.encode('utf-8'),
                self.passphrase.encode('utf-8'),
                hashlib.sha256
            ).digest()
        ).decode()
        
        headers = {
            'KC-API-KEY': self.api_key,
            'KC-API-SIGN': signature,
            'KC-API-TIMESTAMP': timestamp,
            'KC-API-PASSPHRASE': passphrase,
            'KC-API-KEY-VERSION': '2',
            'Content-Type': 'application/json'
        }
        
        if self.session:
            if method == 'GET':
                response = self.session.get(url, headers=headers, timeout=self.timeout, proxies=self.proxies)
            else:
                response = self.session.request(method, url, headers=headers, data=request_body, timeout=self.timeout, proxies=self.proxies)
        else:
            if method == 'GET':
                response = requests.get(url, headers=headers, timeout=self.timeout, proxies=self.proxies)
            else:
                response = requests.request(method, url, headers=headers, data=request_body, timeout=self.timeout, proxies=self.proxies)
        
        if self.save_header:
            self.header = dict(response.headers)
        
        return response.json()
    
    # Market Data Endpoints (Public)
    def get_contracts(self):
        """Get all open contracts"""
        return self.public_request('GET', '/api/v1/contracts/active', None)
    
    def get_contract(self, symbol):
        """Get contract details"""
        return self.public_request('GET', f'/api/v1/contracts/{symbol}', None)
    
    def get_ticker(self, params):
        """Get real-time ticker
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.public_request('GET', '/api/v1/ticker', params)
    
    def get_tickers(self):
        """Get all tickers"""
        return self.public_request('GET', '/api/v1/allTickers', None)
    
    def get_orderbook(self, params):
        """Get full order book (aggregated) Level 2
        params: {'symbol': 'XBTUSDTM'}
        """
        symbol = params.get('symbol')
        return self.public_request('GET', f'/api/v1/level2/snapshot', {'symbol': symbol})
    
    def get_orderbook_depth(self, params):
        """Get order book depth (20 or 100)
        params: {'symbol': 'XBTUSDTM', 'depth': 20}
        """
        symbol = params.get('symbol')
        depth = params.get('depth', 20)
        return self.public_request('GET', f'/api/v1/level2/depth{depth}', {'symbol': symbol})
    
    def get_trades(self, params):
        """Get trade history
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.public_request('GET', '/api/v1/trade/history', params)
    
    def get_klines(self, params):
        """Get klines/candlesticks
        params: {'symbol': 'XBTUSDTM', 'granularity': 1, 'from': start, 'to': end}
        granularity: 1, 5, 15, 30, 60, 120, 240, 480, 720, 1440, 10080 (minutes)
        """
        return self.public_request('GET', '/api/v1/kline/query', params)
    
    def get_funding_rate(self, params):
        """Get current funding rate
        params: {'symbol': 'XBTUSDTM'}
        """
        symbol = params.pop('symbol')
        return self.public_request('GET', f'/api/v1/funding-rate/{symbol}/current', params or None)
    
    def get_funding_history(self, params):
        """Get funding rate history
        params: {'symbol': 'XBTUSDTM', 'from': start, 'to': end}
        """
        return self.public_request('GET', '/api/v1/contract/funding-rates', params)
    
    # Trading Endpoints (Private)
    def place_order(self, params):
        """Place a new order
        params: {
            'clientOid': 'client order id',
            'side': 'buy' or 'sell',
            'symbol': 'XBTUSDTM',
            'type': 'limit' or 'market',
            'leverage': '5',
            'size': 1,
            'price': '50000',
            'timeInForce': 'GTC',
            'postOnly': False,
            'reduceOnly': False,
            'closeOrder': False
        }
        """
        return self.sign_request('POST', '/api/v1/orders', params)
    
    def cancel_order(self, order_id):
        """Cancel an order by order ID"""
        return self.sign_request('DELETE', f'/api/v1/orders/{order_id}', None)
    
    def cancel_order_by_client_oid(self, params):
        """Cancel order by client order ID
        params: {'symbol': 'XBTUSDTM', 'clientOid': 'xxx'}
        """
        return self.sign_request('DELETE', f'/api/v1/orders/client-order/{params["clientOid"]}', {'symbol': params['symbol']})
    
    def batch_cancel_orders(self, params=None):
        """Batch all orders
        params: {'orderIdsList': [...]}
        """
        return self.sign_request('DELETE', '/api/v1/orders/multi-cancel', params)

    def cancel_all_orders(self, params=None):
        """Cancel all orders
        params: {'symbol': 'XBTUSDTM'} (optional)
        """
        return self.sign_request('DELETE', '/api/v1/orders', params)
    
    def cancel_all_stop_orders(self, params=None):
        """Cancel all stop orders
        params: {'symbol': 'XBTUSDTM'} (optional)
        """
        return self.sign_request('DELETE', '/api/v1/stopOrders', params)
    
    def get_orders(self, params=None):
        """Get order list
        params: {'status': 'active', 'symbol': 'XBTUSDTM'}
        status: active, done
        """
        return self.sign_request('GET', '/api/v1/orders', params)
    
    def get_untriggered_stop_orders(self, params=None):
        """Get untriggered stop orders
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.sign_request('GET', '/api/v1/stopOrders', params)
    
    def get_order_by_id(self, order_id):
        """Get single order by order ID"""
        return self.sign_request('GET', f'/api/v1/orders/{order_id}', None)
    
    def get_order_by_client_oid(self, client_oid):
        """Get single order by client order ID"""
        return self.sign_request('GET', f'/api/v1/orders/byClientOid', {'clientOid': client_oid})
    
    def get_recent_done_orders(self, params=None):
        """Get recent filled orders (last 24 hours)
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.sign_request('GET', '/api/v1/recentDoneOrders', params)
    
    def get_fills(self, params=None):
        """Get fills (trade history)
        params: {'symbol': 'XBTUSDTM', 'orderId': 'xxx', 'side': 'buy', 'type': 'limit'}
        """
        return self.sign_request('GET', '/api/v1/fills', params)
    
    def get_recent_fills(self, params=None):
        """Get recent fills (last 24 hours)
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.sign_request('GET', '/api/v1/recentFills', params)

    def get_market_trades(self, params=None):
        """Public market trade history for a futures contract.
        Returns the last 100 transactions; `symbol` required.
        params: {'symbol': 'XBTUSDM'}
        """
        return self.public_request('GET', '/api/v1/trade/history', params)
    
    def get_open_order_stats(self, params):
        """Get open order statistics
        params: {'symbol': 'XBTUSDTM'}
        """
        return self.sign_request('GET', '/api/v1/openOrderStatistics', params)
    
    # Position Endpoints
    def get_position(self, symbol):
        """Get position details"""
        return self.sign_request('GET', f'/api/v1/position', {'symbol': symbol})
    
    def get_positions(self):
        """Get all positions"""
        return self.sign_request('GET', '/api/v1/positions', None)
    
    def get_position_history(self, params=None):
        """Get position history
        params: {'symbol': 'XBTUSDTM', 'from': start, 'to': end}
        """
        return self.sign_request('GET', '/api/v1/history-positions', params)
    
    def set_auto_deposit_margin(self, params):
        """Enable/disable auto-deposit margin
        params: {'symbol': 'XBTUSDTM', 'status': True/False}
        """
        return self.sign_request('POST', '/api/v1/position/margin/auto-deposit-status', params)
    
    def add_margin(self, params):
        """Manually add margin to a position
        params: {'symbol': 'XBTUSDTM', 'margin': 0.01, 'bizNo': 'unique_id'}
        """
        return self.sign_request('POST', '/api/v1/position/margin/deposit-margin', params)
    
    def get_max_open_size(self, params):
        """Get maximum open position size
        params: {'symbol': 'XBTUSDTM', 'price': 50000, 'leverage': 5}
        """
        return self.sign_request('GET', '/api/v2/getMaxOpenSize', params)
    
    def modify_cross_margin_leverage(self,params):
        """Modify cross margin leverage
        params: {'symbol': 'XBTUSDTM', 'leverage': 10}
        """
        return self.sign_request('POST', '/api/v2/changeCrossUserLeverage', params)
    
    # Risk Limit
    def get_risk_limit(self, symbol):
        """Get risk limit level"""
        return self.sign_request('GET', f'/api/v1/contracts/risk-limit/{symbol}', None)
    
    def change_risk_limit(self, params):
        """Adjust risk limit level
        params: {'symbol': 'XBTUSDTM', 'level': 2}
        """
        return self.sign_request('POST', '/api/v1/position/risk-limit-level/change', params)
    
    # Funding Fees
    def get_funding_history(self, params):
        """Get funding history
        params: {'symbol': 'XBTUSDTM', 'from': start, 'to': end}
        """
        return self.sign_request('GET', '/api/v1/funding-history', params)
    
    # Account Endpoints
    def get_account_overview(self, params=None):
        """Get account overview
        params: {'currency': 'USDT'} (optional)
        """
        return self.sign_request('GET', '/api/v1/account-overview', params)
    
    def get_transaction_history(self, params=None):
        """Get transaction history
        params: {'currency': 'USDT', 'type': 'RealisedPNL', 'from': start, 'to': end}
        """
        return self.sign_request('GET', '/api/v1/transaction-history', params)

