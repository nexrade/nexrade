"""GateDEX DEX perpetual-futures REST client (``https://api.gatedex.com/api/v1``).

GateDEX's perp API is a Gate.io-lineage gateway: same HMAC-SHA512 signature
string, same ``KEY`` / ``Timestamp`` / ``SIGN`` headers, same bare-JSON
responses with ``{"label": ..., "message": ...}`` on error. The paths live
under ``/api/v1/dex_futures/{settle}/...`` instead of Gate's
``/api/v4/futures/{settle}/...``.

Signing (per the docs' *API Signature string generation* section)::

    METHOD + "\\n" + URL_PATH + "\\n" + QUERY_STRING + "\\n"
           + HexEncode(SHA512(BODY)) + "\\n" + TIMESTAMP

``URL_PATH`` includes the ``/api/v1`` prefix (e.g.
``/api/v1/dex_futures/usdt/orders``); ``QUERY_STRING`` is the raw,
**unencoded** query string in request order ("" when there are no query
params); ``TIMESTAMP`` is Unix **seconds** and must equal the ``Timestamp``
header byte-for-byte. An empty body hashes to the well-known SHA-512 of ""
(``cf83e1...da3e``), not to an empty string.

Two request styles coexist on this gateway, so ``sign_request`` takes an
explicit ``params_in``:

* ``'body'``  — JSON payload, empty query string (orders, batch orders,
  amend, countdown cancel, ``cross_mode``).
* ``'query'`` — params on the URL with an **empty** body. GateDEX puts
  ``change`` / ``leverage`` / ``risk_limit`` / ``dual_mode`` on the query
  string of a POST rather than in the body, so signing the body would fail.

Every endpoint method takes ``(self, params)``. Path parameters
(``contract``, ``order_id``, ``index``) are pulled out of the dict; the rest
become the query string or JSON body. The dict is copied, never mutated.

``settle`` has a single enumerated value, ``usdt``; it is a constructor
argument so callers can still override it. There is no public testnet, so
``TESTNET_URL`` mirrors mainnet and ``testnet`` is a harmless no-op —
matching the repo-wide convention.
"""

import hashlib
import hmac
import json
import orjson
import time
from urllib.parse import quote

import requests

import sys
import os

# Project root (nexrade/api/gateperpdex/v1/future.py -> repo root)
current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq  # noqa: E402


class GateperpdexFutureApi:
    MAINNET_URL = "https://api.gatedex.com"
    TESTNET_URL = "https://api.gatedex.com"  # no separate DEX-futures testnet

    PREFIX = "/api/v1"

    # SHA-512 of the empty string — what GateDEX expects in the signature when a
    # request carries no body. Computed rather than inlined: the repo forbids
    # hardcoded digest literals (pre-commit check), and this is the documented
    # constant an operator would otherwise have to trust a copy-paste of.
    EMPTY_BODY_HASH = hashlib.sha512(b'').hexdigest()

    def __init__(self, api_key=None, secret=None, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False, settle='usdt'):
        """
        Args:
            api_key (str): GateDEX API key — sent verbatim in the ``KEY`` header.
            secret (str): GateDEX API secret — HMAC-SHA512 signing key.
            passphrase (str): unused. GateDEX authenticates with key+secret only
                (no passphrase header), but the parameter is kept so the
                constructor matches the other futures clients and the SDK can
                forward ``config['passphrase']`` uniformly.
            timeout (int): request timeout in seconds.
            scraping: session/library used for PUBLIC endpoints.
            proxies (dict): proxy settings.
            save_header (bool): keep the last response headers on ``self.header``.
            testnet (bool): no-op — GateDEX publishes no futures testnet.
            settle (str): settlement currency. Only ``usdt`` is enumerated.
        """
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.settle = settle or 'usdt'
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session for authenticated calls — keeps TLS fingerprint /
        # connection-pool behaviour consistent with the rest of the SDK.
        self.session = pyureq.Session()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _path(self, endpoint):
        """Full signed path, e.g. ``/api/v1/dex_futures/usdt/orders``."""
        if not endpoint.startswith('/'):
            endpoint = '/' + endpoint
        return f"{self.PREFIX}/dex_futures/{self.settle}{endpoint}"

    @staticmethod
    def _query_string(params):
        """Raw (unencoded) query string in insertion order.

        GateDEX signs the *unencoded* string, and booleans must serialise as
        lowercase ``true``/``false`` (Python's ``True`` would not match what
        the server expects). ``None`` values are dropped.
        """
        if not params:
            return ''
        parts = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            parts.append(f"{key}={value}")
        return '&'.join(parts)

    @staticmethod
    def _encode_query(query_string):
        """Percent-encode a raw query string for the wire, preserving order."""
        if not query_string:
            return ''
        encoded = []
        for pair in query_string.split('&'):
            if '=' not in pair:
                encoded.append(quote(pair, safe=''))
                continue
            key, _, value = pair.partition('=')
            encoded.append(f"{quote(key, safe='')}={quote(value, safe='')}")
        return '&'.join(encoded)

    @staticmethod
    def _body_string(params):
        """JSON payload exactly as it will be sent (and therefore hashed)."""
        if params is None or params == {} or params == []:
            return ''
        return orjson.dumps(params).decode('utf-8')

    def _sign(self, method, path, query_string='', payload_string='',
              timestamp=None):
        """Return the signed request headers.

        ``path`` must already include the ``/api/v1`` prefix.

        The timestamp is the RAW ``time.time()`` float, matching the venue's
        own ``gen_sign`` reference implementation and Gate's client — both use
        ``t = time.time()`` and put that untruncated value in both the
        signature string and the header. Do NOT truncate it to ``int()``:
        GateDEX parses the ``Timestamp`` header as a number and re-renders it
        into its own copy of the signature string, so an integer is re-emitted
        as e.g. ``"1792232664.0"`` while the client signed ``"1792232664"``.
        The two pre-images then differ and every signed call is rejected with
        ``INVALID_SIGNATURE``. The float round-trips identically under both
        readings of that step (verbatim, or parsed-and-re-rendered), which is
        why it is the only safe form.
        """
        ts = timestamp if timestamp is not None else str(time.time())
        hashed_payload = (hashlib.sha512(payload_string.encode('utf-8')).hexdigest()
                          if payload_string else self.EMPTY_BODY_HASH)
        sign_payload = f'{method}\n{path}\n{query_string or ""}\n{hashed_payload}\n{ts}'
        signature = hmac.new(self.secret.encode('utf-8'),
                             sign_payload.encode('utf-8'),
                             hashlib.sha512).hexdigest()
        return {
            'KEY': self.api_key,
            'Timestamp': ts,
            'SIGN': signature,
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        }

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        return response.json()

    def public_request(self, method, path, params=None):
        """Public request — uses ``self.scraping`` (caller-configurable)."""
        query_string = self._query_string(params)
        url = self.base_url + path
        if query_string:
            url = f"{url}?{self._encode_query(query_string)}"
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        response = self.scraping.request(method, url, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
        return self._finish(response)

    def sign_request(self, method, path, params=None, params_in=None):
        """Authenticated request — uses ``self.session`` (pyureq).

        Args:
            method: HTTP verb.
            path: signed path INCLUDING the ``/api/v1`` prefix.
            params: request parameters.
            params_in: ``'body'`` sends ``params`` as a JSON payload with an
                empty query string; ``'query'`` puts them on the URL and
                signs an empty body. GateDEX uses the latter for the
                margin/leverage/risk_limit/dual_mode POSTs.

        ``params_in=None`` (the default) derives the routing from the verb,
        matching the Gate client this SDK was ported from: **GET and DELETE
        always carry their parameters in the query string**, and only
        POST/PUT sign a JSON body. Routing a GET's params into the body
        instead sends a request the server cannot reproduce — it rebuilds the
        signature pre-image from the (empty) query string and an empty body,
        so the two digests diverge and every such call is rejected with
        ``INVALID_SIGNATURE``. Pass ``params_in`` explicitly only to override
        the verb-derived default.
        """
        method = str(method).upper()
        if params_in is None:
            params_in = 'query' if method in ('GET', 'DELETE') else 'body'
        if params_in == 'query':
            query_string = self._query_string(params)
            payload_string = ''
        else:
            query_string = ''
            payload_string = self._body_string(params)

        headers = self._sign(method, path, query_string, payload_string)
        url = self.base_url + path
        if query_string:
            url = f"{url}?{self._encode_query(query_string)}"

        if payload_string:
            response = self.session.request(method, url, headers=headers,
                                            data=payload_string,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
        else:
            response = self.session.request(method, url, headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
        return self._finish(response)

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_contracts(self, params):
        """Query all perp contracts. GET /contracts"""
        return self.public_request('GET', self._path('/contracts'), params)

    def get_contract(self, params):
        """Query a single contract. GET /contracts/{contract}"""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.public_request('GET', self._path(f'/contracts/{contract}'), params)

    def get_order_book(self, params):
        """Perp market depth. GET /order_book (contract, limit, interval)"""
        return self.public_request('GET', self._path('/order_book'), params)

    def get_trades(self, params):
        """Public trade records. GET /trades (contract, limit, offset, last_id)"""
        return self.public_request('GET', self._path('/trades'), params)

    def get_candlesticks(self, params):
        """K-line. GET /candlesticks (contract, interval, limit | from/to)"""
        return self.public_request('GET', self._path('/candlesticks'), params)

    def get_premium_index(self, params):
        """Premium index K-line. GET /premium_index"""
        return self.public_request('GET', self._path('/premium_index'), params)

    def get_tickers(self, params):
        """All perp trading statistics. GET /tickers (optional contract)"""
        return self.public_request('GET', self._path('/tickers'), params)

    def get_funding_rate(self, params):
        """Historical funding rate. GET /funding_rate"""
        return self.public_request('GET', self._path('/funding_rate'), params)

    def get_insurance(self, params):
        """Insurance fund history. GET /insurance"""
        return self.public_request('GET', self._path('/insurance'), params)

    def get_contract_stats(self, params):
        """Perp statistics. GET /contract_stats"""
        return self.public_request('GET', self._path('/contract_stats'), params)

    def get_index_constituents(self, params):
        """Index constituents. GET /index_constituents/{index}"""
        params = dict(params or {})
        index = params.pop('index', params.pop('contract', ''))
        return self.public_request('GET', self._path(f'/index_constituents/{index}'), params)

    def get_liq_orders(self, params):
        """Liquidation order history. GET /liq_orders"""
        return self.public_request('GET', self._path('/liq_orders'), params)

    def get_risk_limit_tiers(self, params):
        """Risk limit tiers. GET /risk_limit_tiers"""
        return self.public_request('GET', self._path('/risk_limit_tiers'), params)

    def get_risk_limit_table(self, params):
        """Risk limit table by table_id. GET /risk_limit_table"""
        return self.public_request('GET', self._path('/risk_limit_table'), params)

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_account(self, params):
        """Perp account. GET /accounts"""
        return self.sign_request('GET', self._path('/accounts'), params)

    def get_account_book(self, params):
        """Account change history. GET /account_book"""
        return self.sign_request('GET', self._path('/account_book'), params)

    def get_fee_rates(self, params):
        """Trading fee rates. GET /fee"""
        return self.sign_request('GET', self._path('/fee'), params)

    # ------------------------------------------------------------------
    # Positions (private)
    # ------------------------------------------------------------------

    def list_positions(self, params):
        """Position list. GET /positions (holding, limit, offset)"""
        return self.sign_request('GET', self._path('/positions'), params)

    def get_position(self, params):
        """Single position (one-way). GET /positions/{contract}"""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('GET', self._path(f'/positions/{contract}'), params)

    def update_position_margin(self, params):
        """Update margin. POST /positions/{contract}/margin?change=...

        ``change`` travels on the QUERY string with an empty body.
        """
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST', self._path(f'/positions/{contract}/margin'),
                                 params, params_in='query')

    def update_position_leverage(self, params):
        """Update leverage. POST /positions/{contract}/leverage?leverage=...

        Query-string params, empty body. ``leverage=0`` selects CROSS margin
        and the multiple then comes from ``cross_leverage_limit``.
        """
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST', self._path(f'/positions/{contract}/leverage'),
                                 params, params_in='query')

    def update_position_risk_limit(self, params):
        """Update risk limit. POST /positions/{contract}/risk_limit?risk_limit=..."""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST', self._path(f'/positions/{contract}/risk_limit'),
                                 params, params_in='query')

    def set_cross_mode(self, params):
        """Switch margin mode. POST /positions/cross_mode (JSON body: mode, contract)"""
        return self.sign_request('POST', self._path('/positions/cross_mode'), params)

    def set_position_mode(self, params):
        """Set hedge/one-way mode. POST /dual_mode?dual_mode=true|false

        Query-string param, empty body. Requires no open positions or orders.
        """
        return self.sign_request('POST', self._path('/dual_mode'), params,
                                 params_in='query')

    # -- hedge (dual_comp) variants ------------------------------------

    def get_dual_position(self, params):
        """Position in hedge mode. GET /dual_comp/positions/{contract}"""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('GET',
                                 self._path(f'/dual_comp/positions/{contract}'), params)

    def update_dual_position_margin(self, params):
        """Hedge-mode margin. POST /dual_comp/positions/{contract}/margin

        Query params ``change`` + ``dual_side`` (``dual_long``/``dual_short``).
        """
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST',
                                 self._path(f'/dual_comp/positions/{contract}/margin'),
                                 params, params_in='query')

    def update_dual_position_leverage(self, params):
        """Hedge-mode leverage. POST /dual_comp/positions/{contract}/leverage"""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST',
                                 self._path(f'/dual_comp/positions/{contract}/leverage'),
                                 params, params_in='query')

    def update_dual_position_risk_limit(self, params):
        """Hedge-mode risk limit. POST /dual_comp/positions/{contract}/risk_limit"""
        params = dict(params or {})
        contract = params.pop('contract', '')
        return self.sign_request('POST',
                                 self._path(f'/dual_comp/positions/{contract}/risk_limit'),
                                 params, params_in='query')

    def set_dual_cross_mode(self, params):
        """Hedge-mode margin switch. POST /dual_comp/positions/cross_mode (body)"""
        return self.sign_request('POST',
                                 self._path('/dual_comp/positions/cross_mode'), params)

    # ------------------------------------------------------------------
    # Orders (private)
    # ------------------------------------------------------------------

    def create_order(self, params):
        """Place a perp order. POST /orders (JSON body).

        ``size`` is an INTEGER contract count, signed (positive buy / negative
        sell, 0 with ``close=true`` to close). ``price`` is a STRING; ``"0"``
        with ``tif=ioc`` is a market order.
        """
        return self.sign_request('POST', self._path('/orders'), params)

    def list_orders(self, params):
        """Query orders. GET /orders (``status`` is REQUIRED: open|finished)"""
        return self.sign_request('GET', self._path('/orders'), params)

    def list_orders_timerange(self, params):
        """Query orders by time range. GET /orders_timerange"""
        return self.sign_request('GET', self._path('/orders_timerange'), params)

    def cancel_all_orders(self, params):
        """Cancel all open orders. DELETE /orders

        Optional query params: ``contract`` (omit for every contract),
        ``side`` (``bid``/``ask``), ``exclude_reduce_only``, ``text``.
        """
        return self.sign_request('DELETE', self._path('/orders'), params,
                                 params_in='query')

    def create_batch_orders(self, params):
        """Place batch orders. POST /batch_orders — body is a JSON ARRAY."""
        return self.sign_request('POST', self._path('/batch_orders'), params)

    def get_order(self, params):
        """Single order. GET /orders/{order_id}

        ``order_id`` accepts the numeric id OR the user ``text`` client oid.
        """
        params = dict(params or {})
        order_id = params.pop('order_id', params.pop('id', ''))
        return self.sign_request('GET', self._path(f'/orders/{order_id}'), params)

    def cancel_order(self, params):
        """Cancel a single order. DELETE /orders/{order_id}

        ``order_id`` accepts the numeric id OR the ``text`` client oid.
        """
        params = dict(params or {})
        order_id = params.pop('order_id', params.pop('id', ''))
        return self.sign_request('DELETE', self._path(f'/orders/{order_id}'), params)

    def amend_order(self, params):
        """Amend a single order. PUT /orders/{order_id} (body: size, price)

        ``order_id`` accepts the numeric id OR the ``text`` client oid.
        """
        params = dict(params or {})
        order_id = params.pop('order_id', params.pop('id', ''))
        return self.sign_request('PUT', self._path(f'/orders/{order_id}'), params)

    def get_my_trades(self, params):
        """Personal trade records. GET /my_trades"""
        return self.sign_request('GET', self._path('/my_trades'), params)

    def get_my_trades_timerange(self, params):
        """Personal trades by time range. GET /my_trades_timerange"""
        return self.sign_request('GET', self._path('/my_trades_timerange'), params)

    def get_position_close(self, params):
        """Position close history. GET /position_close"""
        return self.sign_request('GET', self._path('/position_close'), params)

    def get_liquidates(self, params):
        """Liquidation history. GET /liquidates"""
        return self.sign_request('GET', self._path('/liquidates'), params)

    def get_auto_deleverages(self, params):
        """ADL order info. GET /auto_deleverages"""
        return self.sign_request('GET', self._path('/auto_deleverages'), params)

    def countdown_cancel_all(self, params):
        """Dead-man's switch. POST /countdown_cancel_all (body: timeout, contract)"""
        return self.sign_request('POST', self._path('/countdown_cancel_all'), params)

    def cancel_batch_orders(self, params):
        """Cancel a batch of orders. POST /batch_cancel_orders — body is an ARRAY of ids."""
        return self.sign_request('POST', self._path('/batch_cancel_orders'), params)

    def amend_batch_orders(self, params):
        """Batch amend. POST /batch_amend_orders — body is an ARRAY."""
        return self.sign_request('POST', self._path('/batch_amend_orders'), params)

    def create_bbo_order(self, params):
        """Level-based BBO order. POST /bbo_orders"""
        return self.sign_request('POST', self._path('/bbo_orders'), params)
