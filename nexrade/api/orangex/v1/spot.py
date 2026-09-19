"""OrangeX Spot API Client (JSON-RPC 2.0 venue, ``https://api.orangex.com``).

OrangeX spot uses the same JSON-RPC 2.0 transport and OAuth bearer-token
auth as its futures surface. Key differences from standard REST spot SDKs:

* **No bulk ticker endpoint**: ``/public/tickers`` returns ``[]`` for spot
  and ``/public/ticker`` rejects spot instrument names (error 5001).
  ``get_tickers`` fans out per-instrument order-book queries to synthesise
  last-price / bid / ask. Results are cached aggressively.
* **Klines require auth**: ``/private/get_tradingview_chart_data`` needs a
  bearer token despite serving public candle data.
* **Separate buy/sell**: ``/private/buy`` and ``/private/sell`` instead of
  a unified place-order. ``order_type`` is ``limit``/``market``; TIF rides
  in ``time_in_force`` (``good_til_cancelled``/``fill_or_kill``/
  ``immediate_or_cancel``); ``post_only`` is a boolean flag.
* **Instruments**: ``BTC-USDT-SPOT`` format; ``show_name`` = ``BTC/USDT``.
  ``reformat_symbol`` maps canonical ``BTCUSDT`` -> ``BTC-USDT-SPOT``.
* **Order states**: ``open``/``partially_filled`` (working), ``filled``
  (done), ``cancelled``/``rejected`` (gone).
* **Trades**: ``tick_direction`` field (``buy``/``sell``) indicates taker
  side; ``is_buyer_maker = (tick_direction == 'sell')``.
* **Balance**: ``/private/get_assets_info`` with ``asset_type=["SPOT"]``
  returns per-currency rows with ``available``/``frozen``/``total``.
* **custom_order_id** regex: ``^[\\.A-Z\\:/a-z0-9_-]{1,36}$``.
"""

import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Dict, Optional

import requests

import sys
import os

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq  # noqa: E402


class OrangexSpotApi:
    """Thin JSON-RPC 2.0 client for OrangeX spot (``https://api.orangex.com``).

    All calls POST ``{"jsonrpc":"2.0","id":N,"method":"...","params":{...}}``
    to ``/api/v1/{method_path}``. Auth is an OAuth bearer token obtained via
    ``/public/auth`` (``client_signature`` grant) and sent in the
    ``Authorization: bearer <token>`` header on private calls.

    ``self.scraping`` is used for PUBLIC endpoints (configurable session for
    proxies/retries/TLS). ``self.session`` (a ``pyureq.Session``) is used for
    AUTHENTICATED endpoints where TLS fingerprint / connection-pool hygiene
    matters most.

    There is no testnet; ``TESTNET_URL`` mirrors ``MAINNET_URL`` so the
    ``testnet`` flag is a no-op (repo convention).
    """

    MAINNET_URL = "https://api.orangex.com"
    TESTNET_URL = "https://api.orangex.com"
    PREFIX = "/api/v1"

    def __init__(self, api_key="", secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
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

        # Bearer token cache
        self._access_token: Optional[str] = None
        self._token_expiry: float = 0.0
        self._rpc_id: int = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def _rpc_request(self, method_path: str, params: dict = None,
                     auth: bool = False) -> Any:
        """Send a JSON-RPC 2.0 request to ``/api/v1/{method_path}``.

        Args:
            method_path: e.g. ``public/get_order_book`` or ``private/buy``.
            params: RPC parameters dict.
            auth: If True, attach bearer token (auto-obtained if needed).
        """
        url = f"{self.base_url}{self.PREFIX}/{method_path}"
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": f"/{method_path}",
            "params": params or {},
        }
        headers = {"Content-Type": "application/json"}
        if auth:
            token = self._ensure_token()
            if token:
                headers["Authorization"] = f"bearer {token}"

        transport = self.session if auth else self.scraping
        try:
            resp = transport.post(
                url, json=payload, headers=headers,
                timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def _ensure_token(self) -> Optional[str]:
        """Obtain or refresh the OAuth bearer token."""
        now = time.time()
        if self._access_token and now < self._token_expiry - 60:
            return self._access_token
        if not self.api_key or not self.secret:
            return None
        return self._authenticate()

    def _authenticate(self) -> Optional[str]:
        """Authenticate via ``/public/auth`` with ``client_signature`` grant.

        Signature = HEX(HMAC-SHA256(secret, clientId + "\\n" + ts + "\\n" + nonce + "\\n"))
        """
        ts = str(int(time.time() * 1000))
        nonce = str(uuid.uuid4())
        string_to_sign = f"{self.api_key}\n{ts}\n{nonce}\n"
        signature = hmac.new(
            self.secret.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        params = {
            "grant_type": "client_signature",
            "client_id": self.api_key,
            "timestamp": ts,
            "signature": signature,
            "nonce": nonce,
        }
        result = self._rpc_request("public/auth", params, auth=False)
        if isinstance(result, dict) and "result" in result:
            token_data = result["result"]
            self._access_token = token_data.get("access_token")
            expires_in = int(token_data.get("expires_in", 3600))
            self._token_expiry = time.time() + expires_in
            return self._access_token
        return None

    # ------------------------------------------------------------------
    # Public request / sign request wrappers (match repo convention)
    # ------------------------------------------------------------------

    def public_request(self, method_path: str, params: dict = None) -> Any:
        """Unauthenticated JSON-RPC call."""
        return self._rpc_request(method_path, params, auth=False)

    def sign_request(self, method_path: str, params: dict = None) -> Any:
        """Authenticated JSON-RPC call (auto-obtains bearer token)."""
        return self._rpc_request(method_path, params, auth=True)

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_instruments(self, params):
        """GET /public/get_instruments. Params: kind='spot'."""
        return self.public_request("public/get_instruments", params)

    def get_order_book(self, params):
        """GET /public/get_order_book. Params: instrument_name, depth."""
        return self.public_request("public/get_order_book", params)

    def get_last_trades(self, params):
        """GET /public/get_last_trades_by_instrument. Params: instrument_name, count."""
        return self.public_request("public/get_last_trades_by_instrument", params)

    def get_ticker(self, params):
        """POST /public/ticker. Note: returns error 5001 for spot instruments.
        The SDK synthesises tickers from order books instead."""
        return self.public_request("public/ticker", params)

    def ping(self, params=None):
        """GET /public/ping."""
        return self.public_request("public/ping", params)

    # ------------------------------------------------------------------
    # Trading (authenticated)
    # ------------------------------------------------------------------

    def buy(self, params):
        """POST /private/buy. Place a buy order."""
        return self.sign_request("private/buy", params)

    def sell(self, params):
        """POST /private/sell. Place a sell order."""
        return self.sign_request("private/sell", params)

    def cancel(self, params):
        """POST /private/cancel. Cancel by order_id."""
        return self.sign_request("private/cancel", params)

    def cancel_all_by_instrument(self, params):
        """POST /private/cancel_all_by_instrument."""
        return self.sign_request("private/cancel_all_by_instrument", params)

    def cancel_all_by_currency(self, params):
        """POST /private/cancel_all_by_currency."""
        return self.sign_request("private/cancel_all_by_currency", params)

    def get_order_state(self, params):
        """POST /private/get_order_state. Params: order_id."""
        return self.sign_request("private/get_order_state", params)

    def get_open_orders_by_instrument(self, params):
        """POST /private/get_open_orders_by_instrument."""
        return self.sign_request("private/get_open_orders_by_instrument", params)

    def get_open_orders_by_currency(self, params):
        """POST /private/get_open_orders_by_currency."""
        return self.sign_request("private/get_open_orders_by_currency", params)

    def get_order_history_by_instrument(self, params):
        """POST /private/get_order_history_by_instrument."""
        return self.sign_request("private/get_order_history_by_instrument", params)

    def get_order_history_by_currency(self, params):
        """POST /private/get_order_history_by_currency."""
        return self.sign_request("private/get_order_history_by_currency", params)

    def get_user_trades_by_instrument(self, params):
        """POST /private/get_user_trades_by_instrument."""
        return self.sign_request("private/get_user_trades_by_instrument", params)

    def get_user_trades_by_currency(self, params):
        """POST /private/get_user_trades_by_currency."""
        return self.sign_request("private/get_user_trades_by_currency", params)

    # ------------------------------------------------------------------
    # Account (authenticated)
    # ------------------------------------------------------------------

    def get_assets_info(self, params):
        """POST /private/get_assets_info. Params: asset_type=['SPOT']."""
        return self.sign_request("private/get_assets_info", params)

    def get_account_msg(self, params=None):
        """POST /private/get_account_msg."""
        return self.sign_request("private/get_account_msg", params)

    # ------------------------------------------------------------------
    # Klines (authenticated despite being market data!)
    # ------------------------------------------------------------------

    def get_tradingview_chart_data(self, params):
        """POST /private/get_tradingview_chart_data.
        Requires auth even though it serves public candle data.
        Params: instrument_name, resolution, start_timestamp, end_timestamp.
        Resolution values: '1','3','5','10','15','30','60','120','180','240','360','720','D'.
        Timestamps are in SECONDS since epoch."""
        return self.sign_request("private/get_tradingview_chart_data", params)
