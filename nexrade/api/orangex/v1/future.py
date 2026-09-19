"""OrangeX perpetual-futures JSON-RPC client (``https://api.orangex.com/api/v1``).

OrangeX uses a **JSON-RPC 2.0** transport, not REST. Every request is either:

* **Public GET**: ``GET /api/v1/public/{method}?key=val&...`` — query params on
  the URL path, response is a JSON-RPC envelope.
* **Public POST**: ``POST /api/v1/public/{method}`` with a JSON-RPC body
  ``{"jsonrpc":"2.0","id":N,"method":"/public/{method}","params":{...}}``.
* **Private POST**: ``POST /api/v1/private/{method}`` with the same JSON-RPC
  body plus an ``Authorization: bearer <token>`` header.

Authentication is **OAuth bearer-token**, not per-request HMAC. Tokens are
obtained via ``POST /api/v1/public/auth`` using the ``client_signature`` grant:

    StringToSign = clientId + "\\n" + timestamp_ms + "\\n" + nonce + "\\n"
    signature = HEX(HMAC-SHA256(clientSecret, StringToSign))

The returned ``access_token`` is sent as ``Authorization: bearer <token>`` on
every private call. Tokens expire after ``expires_in`` seconds; the client
auto-refreshes when needed.

Response envelope::

    {"jsonrpc":"2.0","usIn":...,"usOut":...,"usDiff":...,"result":...}

Errors carry ``"error":{"code":N,"message":"..."}`` instead of ``"result"``.

Symbols are ``BTC-USDT-PERPETUAL``; each instrument also carries a
``show_name`` (``BTCUSDT``). Klines require auth (``/private/get_tradingview_chart_data``).

There is no testnet; ``TESTNET_URL`` mirrors mainnet.
"""

import hashlib
import hmac
import json
import time
import uuid
import requests
import pyureq

class OrangexFutureApi:
    MAINNET_URL = "https://api.orangex.com"
    TESTNET_URL = "https://api.orangex.com"

    PREFIX = "/api/v1"

    def __init__(self, api_key=None, secret=None, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        """
        Args:
            api_key: OrangeX ``client_id`` (access key).
            secret: OrangeX ``client_secret`` (HMAC signing key).
            passphrase: unused (accepted for SDK uniformity).
            timeout: request timeout in seconds.
            scraping: session/library used for PUBLIC endpoints.
            proxies: proxy settings dict.
            save_header: keep last response headers on ``self.header``.
            testnet: no-op — OrangeX has no futures testnet.
        """
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        self.session = pyureq.Session()

        # Bearer token state
        self._access_token = None
        self._token_expiry = 0.0
        self._rpc_id = 0

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    def _next_id(self):
        self._rpc_id += 1
        return self._rpc_id

    def _authenticate(self):
        """Obtain or refresh the OAuth bearer token via client_signature."""
        if not self.api_key or not self.secret:
            return
        now = time.time()
        if self._access_token and now < self._token_expiry - 30:
            return  # still valid

        ts = str(int(now * 1000))
        nonce = str(uuid.uuid4())
        string_to_sign = f"{self.api_key}\n{ts}\n{nonce}\n"
        signature = hmac.new(
            self.secret.encode('utf-8'),
            string_to_sign.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "/public/auth",
            "params": {
                "grant_type": "client_signature",
                "client_id": self.api_key,
                "timestamp": ts,
                "signature": signature,
                "nonce": nonce,
            }
        }, separators=(',', ':'))

        url = f"{self.base_url}{self.PREFIX}/public/auth"
        headers = {'Content-Type': 'application/json'}
        try:
            resp = self.session.post(url, data=body, headers=headers,
                                     timeout=self.timeout, proxies=self.proxies)
            data = resp.json()
            result = data.get('result', {})
            if result and 'access_token' in result:
                self._access_token = result['access_token']
                expires_in = int(result.get('expires_in', 3600))
                self._token_expiry = now + expires_in
        except Exception:
            pass

    def _auth_headers(self):
        """Return headers dict with bearer token, refreshing if needed."""
        self._authenticate()
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        if self._access_token:
            headers['Authorization'] = f'bearer {self._access_token}'
        return headers

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        try:
            return response.json()
        except Exception:
            text = ''
            try:
                text = (response.text or '')[:200]
            except Exception:
                pass
            return {'error': getattr(response, 'status_code', 0),
                    'html_error': text}

    def public_request(self, method, path, params=None):
        """Public GET request with query-string params.

        ``path`` should be like ``/public/get_order_book``.
        ``params`` are appended as query string.
        """
        url = f"{self.base_url}{self.PREFIX}{path}"
        kwargs = {
            'headers': {'Accept': 'application/json'},
            'timeout': self.timeout,
        }
        if params:
            # Filter out None values
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                kwargs['params'] = clean
        if self.proxies:
            kwargs['proxies'] = self.proxies
        response = self.scraping.get(url, **kwargs)
        return self._finish(response)

    def public_post(self, method, params=None):
        """Public POST request with JSON-RPC body."""
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }, separators=(',', ':'))
        url = f"{self.base_url}{self.PREFIX}{method}"
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        kwargs = {'data': body, 'headers': headers, 'timeout': self.timeout}
        if self.proxies:
            kwargs['proxies'] = self.proxies
        response = self.scraping.post(url, **kwargs)
        return self._finish(response)

    def sign_request(self, method, params=None):
        """Authenticated POST request with JSON-RPC body + bearer token.

        ``method`` is the full RPC method path, e.g. ``/private/buy``.
        """
        body_dict = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }
        body = json.dumps(body_dict, separators=(',', ':'))
        url = f"{self.base_url}{self.PREFIX}{method}"
        headers = self._auth_headers()
        try:
            response = self.session.post(url, data=body, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_instruments(self, params):
        """GET /public/get_instruments?kind=perpetual"""
        p = dict(params or {})
        p.setdefault('kind', 'perpetual')
        return self.public_request('/public/get_instruments', '/public/get_instruments', p)

    def get_order_book(self, params):
        """GET /public/get_order_book?instrument_name=...&depth=..."""
        return self.public_request('/public/get_order_book', '/public/get_order_book', params)

    def get_ticker(self, params):
        """GET /public/ticker?instrument_name=..."""
        return self.public_request('/public/ticker', '/public/ticker', params)

    def get_tickers(self, params):
        """POST /public/tickers with JSON-RPC body (params may include instrument_name)."""
        return self.public_post('/public/tickers', params)

    def get_last_trades(self, params):
        """GET /public/get_last_trades_by_instrument?instrument_name=...&count=..."""
        return self.public_request(
            '/public/get_last_trades_by_instrument',
            '/public/get_last_trades_by_instrument', params)

    def get_funding_rate(self, params):
        """GET /public/get_funding_rate_history (param shape TBD by live probe)."""
        return self.public_request(
            '/public/get_funding_rate_history',
            '/public/get_funding_rate_history', params)

    # ------------------------------------------------------------------
    # Klines (private — requires auth)
    # ------------------------------------------------------------------

    def get_klines(self, params):
        """POST /private/get_tradingview_chart_data (requires auth).

        Params: instrument_name, resolution ("1","5","60","D"),
        start_timestamp (seconds), end_timestamp (seconds).
        """
        return self.sign_request('/private/get_tradingview_chart_data', params)

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_assets_info(self, params):
        """POST /private/get_assets_info"""
        return self.sign_request('/private/get_assets_info', params)

    def get_positions(self, params):
        """POST /private/get_positions"""
        return self.sign_request('/private/get_positions', params)

    def get_account_msg(self, params):
        """POST /private/get_account_msg"""
        return self.sign_request('/private/get_account_msg', params)

    def get_perpetual_user_config(self, params):
        """POST /private/get_perpetual_user_config"""
        return self.sign_request('/private/get_perpetual_user_config', params)

    def adjust_leverage(self, params):
        """POST /private/adjust_perpetual_leverage"""
        return self.sign_request('/private/adjust_perpetual_leverage', params)

    def adjust_margin_type(self, params):
        """POST /private/adjust_perpetual_margin_type"""
        return self.sign_request('/private/adjust_perpetual_margin_type', params)

    # ------------------------------------------------------------------
    # Trading (private)
    # ------------------------------------------------------------------

    def buy(self, params):
        """POST /private/buy"""
        return self.sign_request('/private/buy', params)

    def sell(self, params):
        """POST /private/sell"""
        return self.sign_request('/private/sell', params)

    def cancel(self, params):
        """POST /private/cancel (by order_id)"""
        return self.sign_request('/private/cancel', params)

    def cancel_all_by_instrument(self, params):
        """POST /private/cancel_all_by_instrument"""
        return self.sign_request('/private/cancel_all_by_instrument', params)

    def cancel_all_by_currency(self, params):
        """POST /private/cancel_all_by_currency"""
        return self.sign_request('/private/cancel_all_by_currency', params)

    def get_order_state(self, params):
        """POST /private/get_order_state"""
        return self.sign_request('/private/get_order_state', params)

    def get_open_orders_by_instrument(self, params):
        """POST /private/get_open_orders_by_instrument"""
        return self.sign_request('/private/get_open_orders_by_instrument', params)

    def get_open_orders_by_currency(self, params):
        """POST /private/get_open_orders_by_currency"""
        return self.sign_request('/private/get_open_orders_by_currency', params)

    def get_order_history_by_instrument(self, params):
        """POST /private/get_order_history_by_instrument"""
        return self.sign_request('/private/get_order_history_by_instrument', params)

    def get_order_history_by_currency(self, params):
        """POST /private/get_order_history_by_currency"""
        return self.sign_request('/private/get_order_history_by_currency', params)

    def get_user_trades_by_instrument(self, params):
        """POST /private/get_user_trades_by_instrument"""
        return self.sign_request('/private/get_user_trades_by_instrument', params)

    def get_user_trades_by_currency(self, params):
        """POST /private/get_user_trades_by_currency"""
        return self.sign_request('/private/get_user_trades_by_currency', params)

    def close_position(self, params):
        """POST /private/close_position"""
        return self.sign_request('/private/close_position', params)
