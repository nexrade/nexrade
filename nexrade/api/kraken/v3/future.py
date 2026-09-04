import time
import hmac
import hashlib
import base64
import threading
import requests
from datetime import datetime
from urllib.parse import urlencode


class KrakenFutureApi:
    """Kraken Futures REST API v3 client.

    Auth scheme (per https://docs.kraken.com/api/docs/guides/futures-rest):
    sha256(postData + nonce + endpointPath), then hmac-sha512 with
    base64-decoded api_secret, then base64-encode → Authent header.
    """

    MAINNET_URL = "https://futures.kraken.com"
    TESTNET_URL = "https://demo-futures.kraken.com"
    DERIV_PATH = "/derivatives/api/v3"
    HISTORY_PATH = "/api/history/v3"
    CHARTS_PATH = "/api/charts/v1"

    # Class-level nonce state shared across all instances with the same API key.
    _shared_nonce_locks = {}
    _shared_last_nonces = {}
    _registry_lock = threading.Lock()
    TIME_SYNC_INTERVAL = 60    # seconds between re-syncs against serverTime

    def __init__(self, api_key, secret, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False,
                 enable_time_sync=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.enable_time_sync = enable_time_sync
        self._time_offset = 0.0        # Kraken server time − local time (seconds)
        self._last_time_sync = 0.0     # 0 forces a sync before the first nonce when enabled
        # Decode the secret once; signing runs on every authenticated request.
        try:
            self._secret_decoded = base64.b64decode(self.secret) if self.secret else b""
        except Exception:
            self._secret_decoded = b""
        # Resolve shared nonce state for this api_key
        key = self.api_key
        with KrakenFutureApi._registry_lock:
            if key not in KrakenFutureApi._shared_nonce_locks:
                KrakenFutureApi._shared_nonce_locks[key] = threading.Lock()
                KrakenFutureApi._shared_last_nonces[key] = 0
        self._shared_lock = KrakenFutureApi._shared_nonce_locks[key]
        self._shared_nonce_key = key

    def _sync_time_offset(self):
        """Measure local-clock skew against Kraken futures server time.

        Public endpoint, no auth; every futures API envelope carries
        ``serverTime``. offset = server_s − (before + after) / 2 in seconds;
        the round-trip midpoint cancels request latency (same approach as
        ccxt's loadTimeDifference). Nonces are then derived from the
        corrected clock so a drifting OS clock no longer emits nonces below
        Kraken's server-time threshold (nonceBelowThreshold / duplicate).
        """
        try:
            before = time.time()
            response = self.scraping.get(
                self.base_url + self.DERIV_PATH + "/tickers",
                params={'symbol': 'PF_XBTUSD'},
                timeout=self.timeout, proxies=self.proxies,
            )
            after = time.time()
            server_time = (response.json() or {}).get('serverTime')
            if server_time:
                server_s = datetime.fromisoformat(str(server_time).replace('Z', '+00:00')).timestamp()
                self._time_offset = server_s - (before + after) / 2
        except Exception:
            pass  # keep the previous offset (or 0 if never synced)
        self._last_time_sync = time.time()
        return self._time_offset

    def _current_time_seconds(self):
        """Server-corrected clock when `enable_time_sync` is set, else the
        original raw local clock (default — no extra HTTP call, no behavior change).
        """
        if not self.enable_time_sync:
            return time.time()
        if time.time() - self._last_time_sync >= self.TIME_SYNC_INTERVAL:
            self._sync_time_offset()
        return time.time() + self._time_offset

    def _nonce(self) -> str:
        # Kraken requires a strictly monotonic nonce; microsecond resolution
        # avoids the ms collisions that happen when two signed requests fire
        # in the same ms. Uses class-level shared state so multiple instances
        # with the same api_key never produce duplicate/out-of-order nonces.
        # The time base is read outside the lock (a sync HTTP call must not
        # serialize all signed traffic); the bump below still guarantees
        # strict monotonicity regardless of compute order.
        n = int(self._current_time_seconds() * 1_000_000)
        with self._shared_lock:
            last = KrakenFutureApi._shared_last_nonces[self._shared_nonce_key]
            if n <= last:
                n = last + 1
            KrakenFutureApi._shared_last_nonces[self._shared_nonce_key] = n
            return str(n)

    def _sign(self, post_data: str, nonce: str, endpoint_path: str) -> str:
        """Compute the ``Authent`` header.

        The signed ``endpointPath`` must NOT include the ``/derivatives``
        prefix even though the request URL does — Kraken's own reference
        client strips it before hashing, and the docs' example path is
        ``/api/v3/orderbook``. Signing the full ``/derivatives/api/v3/...``
        produces a valid-looking but non-verifying signature, which the API
        rejects with a generic ``authenticationError`` indistinguishable from
        a bad key, so the failure is easy to misdiagnose as a credentials
        problem.
        """
        if endpoint_path.startswith("/derivatives"):
            endpoint_path = endpoint_path[len("/derivatives"):]
        sha256_digest = hashlib.sha256((post_data + nonce + endpoint_path).encode("utf-8")).digest()
        mac = hmac.new(self._secret_decoded, sha256_digest, hashlib.sha512).digest()
        return base64.b64encode(mac).decode("utf-8")

    def _request(self, method: str, full_path: str, params: dict, signed: bool):
        params = params or {}
        url = self.base_url + full_path
        headers = {"Accept": "application/json"}

        post_data = urlencode(params)
        if signed:
            nonce = self._nonce()
            authent = self._sign(post_data, nonce, full_path)
            headers["APIKey"] = self.api_key
            headers["Authent"] = authent
            headers["Nonce"] = nonce

        try:
            if method == "GET":
                resp = self.scraping.get(
                    url, params=params, headers=headers,
                    timeout=self.timeout, proxies=self.proxies,
                )
            elif method == "PUT":
                resp = self.scraping.put(
                    url + (("?" + post_data) if post_data else ""),
                    headers=headers, timeout=self.timeout, proxies=self.proxies,
                )
            else:
                # Kraken Futures signs the URL-encoded query string, so POST params
                # must travel in the URL (not the body) for Authent to validate.
                resp = self.scraping.post(
                    url + (("?" + post_data) if post_data else ""),
                    headers=headers, timeout=self.timeout, proxies=self.proxies,
                )
            if self.save_header:
                self.header = dict(resp.headers)
            try:
                return resp.json()
            except Exception:
                return {"error": resp.text}
        except Exception as e:
            return {"error": str(e)}

    def public_request(self, method: str, path: str, params: dict):
        return self._request(method, path, params, signed=False)

    def sign_request(self, method: str, path: str, params: dict):
        return self._request(method, path, params, signed=True)

    def get_orderbook(self, params):
        return self.public_request("GET", f"{self.DERIV_PATH}/orderbook", params)

    def get_tickers(self, params):
        return self.public_request("GET", f"{self.DERIV_PATH}/tickers", params)

    def get_instruments_info(self, params):
        return self.public_request("GET", f"{self.DERIV_PATH}/instruments", params)

    def get_kline(self, params):
        tick_type = params.pop("tick_type", "trade")
        symbol = params.pop("symbol", "")
        resolution = params.pop("resolution", "1m")
        path = f"{self.CHARTS_PATH}/{tick_type}/{symbol}/{resolution}"
        return self.public_request("GET", path, params)

    def get_funding_rate(self, params):
        return self.public_request("GET", f"{self.DERIV_PATH}/historicalfundingrates", params)

    def get_trades(self, params):
        return self.public_request("GET", f"{self.DERIV_PATH}/history", params)

    def place_order(self, params):
        return self.sign_request("POST", f"{self.DERIV_PATH}/sendorder", params)

    def cancel_order(self, params):
        return self.sign_request("POST", f"{self.DERIV_PATH}/cancelorder", params)

    def cancel_all_orders(self, params):
        return self.sign_request("POST", f"{self.DERIV_PATH}/cancelallorders", params)

    def amend_order(self, params):
        return self.sign_request("POST", f"{self.DERIV_PATH}/editorder", params)

    def get_open_orders(self, params):
        return self.sign_request("GET", f"{self.DERIV_PATH}/openorders", params)

    def get_order_status(self, params):
        return self.sign_request("POST", f"{self.DERIV_PATH}/orders/status", params)

    def get_order_history(self, params):
        return self.sign_request("GET", f"{self.HISTORY_PATH}/orders", params)

    def get_fills(self, params):
        return self.sign_request("GET", f"{self.DERIV_PATH}/fills", params)

    def get_positions(self, params):
        return self.sign_request("GET", f"{self.DERIV_PATH}/openpositions", params)

    def set_leverage(self, params):
        return self._request("PUT", f"{self.DERIV_PATH}/leveragepreferences", params, signed=True)

    def get_leverage(self, params):
        return self.sign_request("GET", f"{self.DERIV_PATH}/leveragepreferences", params)

    def get_close_pnl(self, params):
        return self.sign_request("GET", f"{self.HISTORY_PATH}/account-log", params)

    def get_wallet_balance(self, params):
        return self.sign_request("GET", f"{self.DERIV_PATH}/accounts", params)
