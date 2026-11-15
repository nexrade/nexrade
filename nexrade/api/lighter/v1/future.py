"""Lighter (zkLighter) perpetual-futures REST client.

Thin HTTP wrapper — no caching, no retries, no business logic. The SDK
wrapper in ``nexrade/sdk/future/lighter.py`` owns all of that.

Lighter has NO api-key/secret string pair. Writes are EIP-712-signed L2
transactions produced by the official ``lighter`` package's compiled Go
signer (``SignerClient``), and authenticated reads take a short-lived
``Authorization`` token that the same signer generates
(``{expiry}:{account_index}:{api_key_index}:{random_hex}``). This client
therefore holds a prepared signer object (set via :meth:`set_signer`)
instead of raw credentials, and derives the read token from it per call.

Every endpoint method takes ``(self, params)`` only.
"""

import os
import sys
from datetime import datetime, timedelta

import pyureq
import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


class LighterFutureApi:
    MAINNET_URL = "https://mainnet.zklighter.elliot.ai"
    TESTNET_URL = "https://testnet.zklighter.elliot.ai"

    PREFIX = "/api/v1"

    # Auth tokens are long-lived (~8h); cache one and regenerate shortly
    # before it lapses instead of re-signing on every authed read.
    AUTH_TOKEN_EXPIRY_SEC = 8 * 3600
    AUTH_TOKEN_REFRESH_MARGIN_SEC = 120

    def __init__(self, signer=None, timeout=20, scraping=requests,
                 proxies=None, save_header=False, testnet=False):
        """
        Args:
            signer: prepared ``lighter.SignerClient`` (optional). When absent
                    only public endpoints work; auth reads return an error
                    dict instead of raising.
            timeout: request timeout in seconds.
            scraping: session/library used for PUBLIC endpoints.
            proxies: proxy settings dict.
            save_header: keep last response headers on ``self.header``.
            testnet: use the testnet host.
        """
        self.signer = signer
        self.api_key_index = 0
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.testnet = testnet
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.header = {}
        self._auth_token = None
        self._auth_token_deadline = 0
        # Authenticated transport (auth reads + sendTx). TLS fingerprint /
        # connection-pool behaviour stays consistent with the rest of the
        # SDKs; ``self.scraping`` remains the swappable public-read session.
        self.session = pyureq.Session()

    def set_signer(self, signer, api_key_index=0):
        """Attach a prepared ``SignerClient`` after construction.

        ``api_key_index`` selects which of the account's API keys signs the
        read token — the token embeds it and the venue answers 21109/21110
        when the index has no registered key.
        """
        self.signer = signer
        self.api_key_index = api_key_index

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        try:
            return response.json()
        except Exception:
            # Non-JSON body (proxy error page, empty 4xx/5xx) — surface the
            # HTTP status instead of letting a JSONDecodeError escape.
            status = getattr(response, 'status_code', '?')
            body = (getattr(response, 'text', '') or '').strip()[:300]
            return {'error': f'HTTP {status}' + (f': {body}' if body else ''),
                    'status_code': status}

    def _auth_header(self):
        """Cached short-lived Authorization token from the signer.

        The token embeds its own expiry (~``AUTH_TOKEN_EXPIRY_SEC``); it is
        regenerated when within ``AUTH_TOKEN_REFRESH_MARGIN_SEC`` of lapsing.
        Returns ``{}`` when no signer is attached so public-only installs
        degrade to an explicit error dict from the endpoint call.
        """
        if self.signer is None:
            return {}
        now = datetime.now()
        if (self._auth_token is None
                or now >= self._auth_token_deadline):
            try:
                token, error = self.signer.create_auth_token_with_expiry(
                    self.AUTH_TOKEN_EXPIRY_SEC,
                    api_key_index=int(self.api_key_index))
                if error or not token:
                    return {}
                self._auth_token = token
                self._auth_token_deadline = (
                    now + timedelta(seconds=self.AUTH_TOKEN_EXPIRY_SEC
                                    - self.AUTH_TOKEN_REFRESH_MARGIN_SEC))
            except Exception:
                return {}
        return {'Authorization': self._auth_token}

    def public_request(self, method, path, params=None):
        """Public GET via ``self.scraping`` — never raises."""
        url = self.base_url + path
        query = self._query_string(params)
        if query:
            url = f"{url}?{query}"
        try:
            response = self.scraping.get(url, timeout=self.timeout,
                                         proxies=self.proxies)
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        """Authenticated GET — Authorization header from the signer.

        Rides ``self.session`` (pyureq) like every other client; the signer
        supplies the token, the session supplies the transport.
        """
        url = self.base_url + path
        query = self._query_string(params)
        if query:
            url = f"{url}?{query}"
        try:
            response = self.session.get(url, headers=self._auth_header(),
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    @staticmethod
    def _query_string(params):
        """``k=v&k2=v2`` in insertion order, ``None`` values dropped."""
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

    # ------------------------------------------------------------------
    # Public market data
    # ------------------------------------------------------------------

    def get_order_book_details(self, params):
        """Per-market metadata + precision + 24h stats. GET /orderBookDetails"""
        return self.public_request('GET', '/api/v1/orderBookDetails', params)

    def get_order_book_orders(self, params):
        """Flat individual resting orders for one market. GET /orderBookOrders"""
        return self.public_request('GET', '/api/v1/orderBookOrders', params)

    def get_recent_trades(self, params):
        """Recent public trades for one market. GET /recentTrades"""
        return self.public_request('GET', '/api/v1/recentTrades', params)

    def get_candles(self, params):
        """OHLCV candles (max 500/call). GET /candles"""
        return self.public_request('GET', '/api/v1/candles', params)

    def get_funding_rates(self, params):
        """Current funding rates across venues. GET /funding-rates"""
        return self.public_request('GET', '/api/v1/funding-rates', params)

    def get_fundings(self, params):
        """Historical funding payments. GET /fundings"""
        return self.public_request('GET', '/api/v1/fundings', params)

    def get_account(self, params):
        """Public account snapshot by index/l1_address. GET /account"""
        return self.public_request('GET', '/api/v1/account', params)

    def get_next_nonce(self, params):
        """Next nonce for an account/api-key pair. GET /nextNonce"""
        return self.public_request('GET', '/api/v1/nextNonce', params)

    # ------------------------------------------------------------------
    # Transaction submission
    # ------------------------------------------------------------------

    def send_tx(self, params):
        """Submit a signed L2 transaction. POST /sendTx (form-urlencoded).

        ``params`` must carry ``tx_type`` (int) and ``tx_info`` (the JSON
        string produced by the signer, passed through UNCHANGED); an
        optional ``price_protection`` bool defaults to True on the venue.

        The response is ``RespSendTx`` — ``code == 200`` means accepted
        (not yet executed); errors come back as ``{"code": ..., "message": ...}``.
        """
        url = self.base_url + '/api/v1/sendTx'
        data = {}
        for key, value in (params or {}).items():
            if value is None:
                continue
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            data[key] = value
        try:
            response = self.session.post(url, data=data,
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # Authenticated reads (Authorization header from the signer)
    # ------------------------------------------------------------------

    def get_account_active_orders(self, params):
        return self.sign_request('GET', '/api/v1/accountActiveOrders', params)

    def get_account_inactive_orders(self, params):
        return self.sign_request('GET', '/api/v1/accountInactiveOrders', params)

    def get_account_order_fills(self, params):
        return self.sign_request('GET', '/api/v1/accountOrderFills', params)

    def get_transfer_list(self, params):
        return self.sign_request('GET', '/api/v1/transferList', params)
