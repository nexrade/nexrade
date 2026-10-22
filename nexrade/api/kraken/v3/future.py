import hmac
import hashlib
import base64
import requests
from urllib.parse import urlencode

import pyureq


class KrakenFutureApi:
    """Kraken Futures REST API v3 client.

    Auth scheme (per  krakenfutures.sign() and Kraken docs):
    ``sha256(postData + "/api/" + [namespace + "/"] + endpoint)``,
    then ``hmac-sha512`` with base64-decoded api_secret, then
    base64-encode → ``Authent`` header.

    **No nonce is used.** Kraken Futures treats nonce as optional;
     omits it entirely, which avoids all nonce-ordering issues.
    """

    MAINNET_URL = "https://futures.kraken.com"
    TESTNET_URL = "https://demo-futures.kraken.com"
    DERIV_PATH = "/derivatives/api/v3"
    HISTORY_PATH = "/api/history/v3"
    CHARTS_PATH = "/api/charts/v1"

    def __init__(self, api_key, secret, passphrase=None, timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase
        self.timeout = timeout
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # Decode the secret once; signing runs on every authenticated request.
        try:
            self._secret_decoded = base64.b64decode(self.secret) if self.secret else b""
        except Exception:
            self._secret_decoded = b""

    def _sign(self, post_data: str, endpoint_path: str) -> str:
        """Compute the ``Authent`` header value.

        Matches  ``krakenfutures.sign()`` exactly::

            auth = postData + '/api/' + [namespace + '/'] + versionedEndpoint

        The namespace segment is inserted ONLY for the sub-APIs whose 
        section name is not ``private`` (i.e. ``history``).  For the main
        derivatives endpoints — which  keeps under the ``private``
        section — NO namespace is inserted: the signed path is simply the
        request path with ``/derivatives`` stripped.

        Path mapping examples::

            /derivatives/api/v3/sendorder  →  /api/v3/sendorder
            /api/history/v2/orders         →  /api/history/v2/orders

        Note this is *different* from Kraken **spot** auth, which prefixes
        the path with ``/0/api/`` and always HMAC-signs a nonce.
        """
        if endpoint_path.startswith("/derivatives"):
            signed_path = endpoint_path[len("/derivatives"):]
        elif endpoint_path.startswith("/api/"):
            signed_path = endpoint_path
        else:
            signed_path = "/" + endpoint_path.lstrip("/")

        auth = post_data + signed_path
        sha256_digest = hashlib.sha256(auth.encode("utf-8")).digest()
        mac = hmac.new(self._secret_decoded, sha256_digest, hashlib.sha512).digest()
        return base64.b64encode(mac).decode("utf-8")

    def _request(self, method: str, full_path: str, params: dict, signed: bool):
        params = params or {}
        url = self.base_url + full_path
        headers = {"Accept": "application/json"}

        # doseq=True repeats a key per list item (``orderIds=a&orderIds=b``),
        # matching  urlencode_with_array_repeat for the array-valued
        # orderIds / cliOrdIds params. A plain string is unaffected.
        post_data = urlencode(params, doseq=True)
        if signed:
            authent = self._sign(post_data, full_path)
            headers["APIKey"] = self.api_key
            headers["Authent"] = authent
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        try:
            if method == "GET":
                # The signature covers the url-encoded query string, so the
                # URL is built by hand and the query string is not re-encoded.
                resp = self.session.get(
                    url + (("?" + post_data) if post_data else ""),
                    headers=headers, timeout=self.timeout, proxies=self.proxies,
                )
            elif method == "PUT":
                resp = self.session.put(
                    url + (("?" + post_data) if post_data else ""),
                    headers=headers, timeout=self.timeout, proxies=self.proxies,
                )
            else:
                # Kraken Futures signs the URL-encoded query string, so POST params
                # must travel in the URL (not the body) for Authent to validate.
                resp = self.session.post(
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
        # /v3/historicalfundingrates is retired (404s);  pins this
        # endpoint to /v4. Everything else on the derivatives namespace stays
        # on /v3.
        return self.public_request(
            "GET", "/derivatives/api/v4/historicalfundingrates", params)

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
