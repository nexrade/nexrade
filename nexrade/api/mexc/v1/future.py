import json
import time
import hmac
import hashlib
import requests
import urllib
import pyureq
from typing import Dict, Optional


class MexcFutureApi:
    """MEXC contract (USDT-M) REST client — /api/v1 on contract.mexc.com.

    Auth (differs from Bybit — do NOT copy the Bybit scheme):
      signature input = api_key + req_time + request_param, HMAC-SHA256 hex
      keyed by api_secret. GET/DELETE: request_param is the URL-encoded param
      string sorted by key; POST: the raw JSON body as serialized here.
      Headers: ApiKey / Request-Time / Signature.

    The User-Agent matters: MEXC's edge WAF answers 403 "Access Denied" HTML
    (which fails response.json()) to python-requests' default UA on private
    POST endpoints — GETs pass regardless, which is why wallet reads work
    while order placement mysteriously fails. Signed requests below always
    send 'Mozilla/5.0'; failures return an {"error": ...} dict so the SDK's
    is_success() reports a cause instead of crashing on None.
    """

    MAINNET_URL = "https://contract.mexc.com/api/v1"
    TESTNET_URL = "https://contract.mexc.com/api/v1"  # MEXC has no public testnet

    def __init__(self, api_key=None, api_secret=None, passphrase=None, timeout=10,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    # -- Internal helpers --

    def public_request(self, method, path, params=None):
        params = dict(params or {})
        url = self.base_url + path
        if method == 'GET':
            response = self.scraping.get(url, params=params, timeout=self.timeout, proxies=self.proxies)
        elif method == 'POST':
            response = self.scraping.post(url, data=json.dumps(params), timeout=self.timeout, proxies=self.proxies)
        else:
            raise ValueError('Invalid method')
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    @staticmethod
    def _url_encode(s) -> str:
        return urllib.parse.quote(str(s), safe='').replace('+', '%20')

    @classmethod
    def _get_request_param_string(cls, param: Optional[Dict] = None) -> str:
        if not param:
            return ""
        # None values must be dropped on BOTH sides: requests strips them
        # from the wire query but a naive sign of the dict embeds the
        # literal string "None" -> signature mismatch -> 401.
        encoded = [f"{k}={cls._url_encode(v)}" for k, v in sorted(param.items()) if v is not None]
        return "&".join(encoded)

    def sign_request(self, method: str, endpoint: str, data) -> Dict:
        req_time = str(int(time.time() * 1000))  # Current timestamp in milliseconds

        if method.upper() in ['GET', 'DELETE']:
            request_param = self._get_request_param_string(data)
        elif method.upper() == 'POST':
            request_param = json.dumps(data) if data else ""
        else:
            raise ValueError("Unsupported HTTP method")

        input_str = self.api_key + req_time + request_param
        signature = hmac.new(self.api_secret.encode('utf-8'),
                             input_str.encode('utf-8'), hashlib.sha256).hexdigest()

        headers = {
            'ApiKey': self.api_key,
            'Request-Time': req_time,
            'Signature': signature,
            'Content-Type': 'application/json',
            'User-Agent': 'Mozilla/5.0',
        }

        full_url = f"{self.base_url}{endpoint}"
        if method.upper() in ['GET', 'DELETE']:
            response = self.session.request(method, full_url, headers=headers,
                                            params=data, timeout=self.timeout, proxies=self.proxies)
        else:  # POST — send the exact bytes that were signed
            response = self.session.request(method, full_url, headers=headers,
                                            data=request_param,
                                            timeout=self.timeout, proxies=self.proxies)
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()
   

    # -- Market data (unauthenticated) -- all (self, params) --

    def ticker(self, params=None):
        """24hr ticker for one contract. GET /contract/ticker?symbol=..."""
        return self.public_request('GET', '/contract/ticker', params)

    def risk_reverse(self, params=None):
        """Latest risk reverse (open interest) for one contract.
        GET /contract/risk_reverse/{symbol} — returns a dict.
        The bare /contract/risk_reverse (query ?symbol=, all contracts,
        returns a list) is also live but unused here."""
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        if not symbol:
            raise ValueError('risk_reverse requires a "symbol" param')
        return self.public_request('GET', f'/contract/risk_reverse/{symbol}', params)

    def risk_reverse_history(self, params=None):
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        page_num = params.pop('page_num', None)
        page_size = params.pop('page_size', None)
        return self.public_request('GET', f'/contract/risk_reverse/history', {'symbol':symbol,'page_num': page_num, 'page_size': page_size, **params})

    def funding_rate_history(self, params=None):
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        page_num = params.pop('page_num', None)
        page_size = params.pop('page_size', None)
        return self.public_request('GET', f'/contract/funding_rate/history', {'symbol':symbol,'page_num': page_num, 'page_size': page_size, **params})

    def funding_rates(self):
        """Current funding and settlement timestamps for all contracts."""
        return self.public_request('GET', '/contract/funding_rate', {})

    def funding_rate(self, params=None):
        """Current funding rate for one contract. GET /contract/funding_rate/{symbol}."""
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/funding_rate/{symbol}', params)

    def contracts(self, params=None):
        """Contract details list. GET /contract/detail (optional ?symbol=)."""
        return self.public_request('GET', '/contract/detail', params)

    def mix_orderbook(self, params=None):
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/depth/{symbol}', params)

    def get_kline(self, params=None):
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        return self.public_request('GET', f'/contract/kline/{symbol}', params)

    def get_market_trades(self, params=None):
        """Public recent trades for a futures contract.
        The exchange requires the symbol embedded in the path; the same
        key is consumed from `params` and removed from the query string.
        params: {'symbol': 'BTC_USDT', 'limit': 50}
        """
        params = dict(params or {})
        symbol = params.pop('symbol', None)
        if not symbol:
            raise ValueError('get_market_trades requires a "symbol" param')
        return self.public_request('GET', f'/contract/deals/{symbol}', params)

    # -- Account (authenticated) --

    def assets(self, params=None):
        return self.sign_request('GET', '/private/account/assets', params)

    def asset_by_currency(self, params=None):
        params = dict(params or {})
        currency = params.pop('currency', None)
        return self.sign_request('GET', f'/private/account/asset/{currency}', params)

    def transfer_record(self, params=None):
        # Pure pass-through: None values are dropped by the signer (and by
        # requests on the wire), so pre-injecting page_num/page_size=None
        # would only desync sign vs send.
        return self.sign_request('GET', '/private/account/transfer_record', dict(params or {}))

    # -- Position (authenticated) --

    def all_position(self, params=None):
        """Open positions. GET /private/position/open_positions."""
        return self.sign_request('GET', '/private/position/open_positions', params)

    def history_positions(self, params=None):
        """GET /private/position/list/history_positions — docs params: symbol,
        type, start_time, end_time, page_num (def 1), page_size (def 20, max 100)."""
        return self.sign_request('GET', '/private/position/list/history_positions', dict(params or {}))

    def change_leverage(self, params=None):
        """POST /private/position/change_leverage {symbol, leverage, openType, positionMode?}."""
        return self.sign_request('POST', '/private/position/change_leverage', params)

    def position_mode(self, params=None):
        """GET /private/position/position_mode — Get User Position Mode.

        Takes no request params. Returns {"success": true, "code": 0,
        "data": <int>} where data is 1 = hedge, 2 = one-way.
        Requires trading permission."""
        return self.sign_request('GET', '/private/position/position_mode', dict(params or {}))

    def change_position_mode(self, params=None):
        """POST /private/position/change_position_mode — Modify User Position Mode.

        Body: {positionMode} (int, REQUIRED) — 1 = hedge, 2 = one-way.
        Returns {"success": true, "code": 0}.

        Preconditions per docs: the account must have NO active orders, NO
        planned orders and NO unfinished positions. Switching to one-way also
        resets the risk-limit level to 1.
        """
        return self.sign_request('POST', '/private/position/change_position_mode',
                                 {'positionMode': (params or {}).get('positionMode')})

    # -- Orders (authenticated) --

    def open_orders(self, params=None):
        """GET /private/order/list/open_orders — current (open) orders.

        Per https://www.mexc.com/api-docs/futures/account-and-trading-endpoints/get-current-orders:
        params are QUERY ('symbol'?, 'page_num'?, 'page_size'?) — no symbol-in-path.
        page_size default 20, max 100. None values are dropped: they would be
        signed as the literal string "None" while the wire sends them empty,
        breaking the signature match.
        """
        params = dict(params or {})
        query = {k: v for k, v in params.items() if v is not None}
        return self.sign_request('GET', '/private/order/list/open_orders', query)

    def create_order(self, params=None):
        """POST /private/order/create {symbol, price, vol, side(1 open-long/
        2 close-short/3 open-short/4 close-long), type, openType(1isolated/
        2cross), externalOid?, positionId?, leverage?, reduceOnly?(one-way
        only), positionMode?(1 hedge/2 one-way)}."""
        return self.sign_request('POST', '/private/order/create', params)

    def cancel_order(self, params=None):
        """POST /private/order/cancel — body is a JSON ARRAY of order ids (max 50)."""
        order_ids = (params or {}).get('orderIds', [])
        return self.sign_request('POST', '/private/order/cancel', order_ids)

    def cancel_with_external(self, params=None):
        """POST /private/order/cancel_with_external — docs wire format is an
        ARRAY of {symbol, externalOid} objects even for a single cancel:
        [{"symbol":"BTC_USDT","externalOid":"ext_11"}]. A bare object is
        rejected, so wrap dicts here; callers may also pass a list directly."""
        if isinstance(params, dict):
            params = [params]
        return self.sign_request('POST', '/private/order/cancel_with_external', params)

    def cancel_all_orders(self, params=None):
        """POST /private/order/cancel_all {symbol}.

        Docs mark 'symbol' REQUIRED: a contract name cancels only that
        contract's open orders; the empty string '' is the documented token
        for cancelling across ALL contracts. Omitting the key entirely is
        rejected — live-verified {'success': False, 'code': 600, 'message':
        'Parameter error'}. So always send
        the key, defaulting to ''."""
        body = dict(params or {})
        symbol = body.get('symbol')
        return self.sign_request('POST', '/private/order/cancel_all',
                                 {'symbol': symbol if symbol is not None else ''})

    def get_order(self, params=None):
        params = dict(params or {})
        order_id = params.pop('order_id', None)
        return self.sign_request('GET', f'/private/order/get/{order_id}', params)

    def get_order_list(self, params=None):
        """GET /private/order/list/order_deals — filled-trade history.
        Docs params: symbol, order_id, start_time, end_time, page_num, page_size."""
        return self.sign_request('GET', '/private/order/list/order_deals', dict(params or {}))
