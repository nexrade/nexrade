"""
Ondo Perps — REST client (``https://api.ondoperps.xyz``).

Ondo Perps is a centralized, USD-settled perpetuals venue (tokenized equities,
indices, commodities and crypto). Credentials are API keys, not a wallet:

    ONDO-KEY-ID     ``ondoKeyId_<id>``      (SDK ``api_key``)
    ONDO-TIMESTAMP  Unix milliseconds
    ONDO-SIGN       hex(HMAC_SHA256(secret, timestamp + METHOD + path + body))

Two details are easy to get wrong and are handled here explicitly:

1. **The signed path includes the query string.** ``timestamp + GET +
   /v1/perps/orders`` is not the pre-image of a call that actually went out as
   ``/v1/perps/orders?market=AAPL-USD.P&limit=1000``. This client builds the
   query itself, signs the exact string it sends and passes the fully-formed
   URL to the session (no second encoding pass by ``requests``).
2. **The prefix is part of the HMAC key.** Both the key id and the secret carry
   their documented prefixes; raw values supplied by callers are prefixed here.

Public market data (contracts, depth, trades, funding, markets, symbol info)
rides ``self.scraping``. Everything private — including candles, which the
venue requires authentication for — rides ``self.session`` (``pyureq.Session``).

Every endpoint method takes ``(self, params)`` only. Path parameters such as
``orderID`` are consumed from ``params`` before the query is built.
"""

import hashlib
import hmac
import json
import time
from urllib.parse import quote, urlencode

import pyureq
import requests

KEY_PREFIX = 'ondoKeyId_'
SECRET_PREFIX = 'ondoApiSecret_'


class OndoperpsFutureApi:
    """Thin REST client for the Ondo Perps ``/v1/perps`` API."""

    MAINNET_URL = "https://api.ondoperps.xyz"
    TESTNET_URL = "https://api.ondoperps-sandbox.xyz"

    def __init__(self, api_key=None, secret=None, passphrase=None, timeout=10,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False, session=None):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        # Idempotent prefixing: env files in the wild store both the bare id
        # and the fully qualified value.
        self.key_id = self.api_key if str(self.api_key).startswith(KEY_PREFIX) \
            else KEY_PREFIX + str(self.api_key)
        self.api_secret = self.secret if str(self.secret).startswith(SECRET_PREFIX) \
            else SECRET_PREFIX + str(self.secret)
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.testnet = bool(testnet)
        self.base_url = self.TESTNET_URL if self.testnet else self.MAINNET_URL
        # Auth always goes through pyureq; public reads stay swappable.
        self.session = pyureq.Session()
        if session is not None:
            self.session = session

    # -- internals --------------------------------------------------------

    @staticmethod
    def _with_query(path, params):
        """Build the exact ``path?query`` that will be sent and signed."""
        items = [(k, v) for k, v in (params or {}).items() if v is not None]
        if not items:
            return path
        return path + "?" + urlencode(items, doseq=True)

    def _auth_headers(self, method, path_with_query, body):
        timestamp = str(int(time.time() * 1000))
        pre_image = timestamp + method.upper() + path_with_query + body
        signature = hmac.new(self.api_secret.encode('utf-8'),
                             pre_image.encode('utf-8'),
                             hashlib.sha256).hexdigest()
        return {
            'ONDO-KEY-ID': self.key_id,
            'ONDO-TIMESTAMP': timestamp,
            'ONDO-SIGN': signature,
            'Content-Type': 'application/json',
        }

    def _decode(self, response):
        try:
            if response.status_code == 204 or not response.text:
                return {"success": True}
            return response.json()
        except Exception as e:
            text = ""
            try:
                text = response.text
            except Exception:
                pass
            return {"error": text[:400] or str(e)}

    def public_request(self, method, path, params=None):
        """Unauthenticated request — uses the configurable ``scraping`` session."""
        params = dict(params or {})
        url = self.base_url + self._with_query(path, params)
        try:
            if method.upper() == 'GET':
                resp = self.scraping.get(url, timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.request(method, url, json=params,
                                             timeout=self.timeout,
                                             proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return self._decode(resp)
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        """Authenticated request — uses ``self.session`` (pyureq).

        GET/DELETE params go on the query string; POST params are serialized
        to compact JSON. The signature covers the exact bytes sent.
        """
        method = method.upper()
        params = dict(params or {})
        if method in ('GET', 'DELETE'):
            query = self._with_query(path, params)
            body = ""
            url = self.base_url + query
        else:
            query = path
            body = json.dumps(params, separators=(',', ':'),
                              ensure_ascii=False) if params else ""
            url = self.base_url + path
        headers = self._auth_headers(method, query, body)
        try:
            if method in ('GET', 'DELETE'):
                resp = self.session.request(method, url, headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            else:
                resp = self.session.request(method, url, data=body.encode('utf-8'),
                                            headers=headers, timeout=self.timeout,
                                            proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return self._decode(resp)
        except Exception as e:
            return {"error": str(e)}

    @staticmethod
    def _order_path(params, key='orderID'):
        data = dict(params or {})
        order_id = data.pop(key, None) or data.pop('orderId', None)
        if not order_id:
            return None, data
        # A client order id is addressed as ``client:<id>`` (the colon is part
        # of the path and must not be percent-encoded).
        return '/v1/perps/orders/' + quote(str(order_id), safe=':'), data

    # -- public market data ----------------------------------------------

    def get_status(self, params):
        return self.public_request('GET', '/status', params)

    def get_markets(self, params):
        """Contract increments, margin brackets and trading state."""
        return self.public_request('GET', '/v1/markets', params)

    def get_contracts(self, params):
        """Bulk ticker board (last/bid/ask/volume/funding for every market)."""
        return self.public_request('GET', '/v1/perps/contracts', params)

    def get_symbol_info(self, params):
        """TradingView UDF symbol metadata (parallel arrays)."""
        return self.public_request('GET', '/v1/perps/symbol_info', params)

    def get_depth(self, params):
        return self.public_request('GET', '/v1/perps/depth', params)

    def get_trades(self, params):
        return self.public_request('GET', '/v1/perps/trades', params)

    def get_funding_rate(self, params):
        return self.public_request('GET', '/v1/perps/funding_rates', params)

    def get_open_interest(self, params):
        return self.public_request('GET', '/v1/perps/open_interest', params)

    # -- authenticated market data ---------------------------------------

    def get_candles(self, params):
        """OHLCV candles — the venue rejects this route without auth."""
        return self.sign_request('GET', '/v1/perps/candles', params)

    # -- account / positions ---------------------------------------------

    def get_balance(self, params):
        return self.sign_request('GET', '/v1/perps/balance', params)

    def get_account(self, params):
        return self.sign_request('GET', '/v1/account', params)

    def get_positions(self, params):
        return self.sign_request('GET', '/v1/perps/positions', params)

    def get_orders_summaries(self, params):
        return self.sign_request('GET', '/v1/perps/orders_summaries', params)

    def get_stop_orders(self, params):
        return self.sign_request('GET', '/v1/perps/stop_order', params)

    # -- orders -----------------------------------------------------------

    def get_orders(self, params):
        return self.sign_request('GET', '/v1/perps/orders', params)

    def get_order(self, params):
        path, rest = self._order_path(params)
        if path is None:
            return {"error": "get_order requires orderID"}
        return self.sign_request('GET', path, rest)

    def place_order(self, params):
        return self.sign_request('POST', '/v1/perps/orders', params)

    def cancel_order(self, params):
        path, rest = self._order_path(params)
        if path is None:
            return {"error": "cancel_order requires orderID"}
        return self.sign_request('DELETE', path, rest)

    def cancel_orders(self, params):
        """Cancel all orders, optionally restricted to one market."""
        return self.sign_request('DELETE', '/v1/perps/orders', params)

    def cancel_all_orders(self, params):
        return self.sign_request('DELETE', '/v1/perps/orders', params)

    def cancel_orders_batch(self, params):
        return self.sign_request('DELETE', '/v1/perps/orders/batch', params)
