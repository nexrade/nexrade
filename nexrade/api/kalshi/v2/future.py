"""
Kalshi Perps — REST client.

Kalshi's margin/perpetuals product is a **centralized** venue (an off-exchange
FCM clearing member — you do not hold a wallet, you hold a Kalshi account) with
its own REST API rooted at

* REST  ``https://external-api.kalshi.com/trade-api/v2``  (perps under ``/margin/*``)
* demo ``https://external-api.demo.kalshi.co/trade-api/v2`` (separate credentials)

Three facts shape this client:

1. **Requests are signed with a private key, not a shared secret.** Three
   headers are sent on every private call:

   ``KALSHI-ACCESS-KEY``        the key id (== ``api_key``)
   ``KALSHI-ACCESS-TIMESTAMP``  milliseconds since the epoch
   ``KALSHI-ACCESS-SIGNATURE`` base64 of the signature over
                               ``timestamp + METHOD + path``

   The **path** is the full request path *including* the ``/trade-api/v2``
   prefix and **excluding** the query string. The signature is RSA-PSS with
   SHA-256 (salt length = digest length) for RSA keys, or plain Ed25519 for
   Ed25519 keys; the library detects which from the key itself. A private key
   is uploaded once on the Kalshi site and handed to the SDK as a PEM string.
2. **Everything is a fixed-point string.** Counts are 2 decimals (``"10.00"``),
   dollars up to 6. ``fractional_trading_enabled`` is ``false`` on the whole
   live universe, so a fractional count is rejected with ``invalid_order_size``.
3. **Errors are nested.** A failure is ``{"error": {"code", "message",
   "details"}}`` — the code lives one level down, and a 400 can also be a
   rejection that names its cause (``invalid_order_size``, ``invalid price``,
   ``stock_perps_application_required``, ...).

Every endpoint method takes ``(self, params)`` only; path parameters
(``ticker``, ``order_id``) are read out of the params dict before the query
string is built.

Public market data (markets, orderbooks, candlesticks, trades, funding,
risk parameters) is unauthenticated and rides ``self.scraping``; everything
private rides ``self.session`` (a ``pyureq.Session``).
"""

import base64
import time
from pathlib import Path
from urllib.parse import quote

import pyureq
import requests

#: Version prefix that is part of the **signed** path but not of the
#: per-exchange ``/margin/...`` paths used by the endpoint methods.
API_PREFIX = "/trade-api/v2"

MAINNET_URL = "https://external-api.kalshi.com"
#: Separate host, separate credentials: a prod key does not work here.
TESTNET_URL = "https://external-api.demo.kalshi.co"

#: ``DELETE /margin/orders`` (cancel-all) answers 204 with an empty body.
_NO_CONTENT = 204

#: Response keys that identify a real payload; used to tell a
#: ``{"msg": ...}`` failure apart from a legitimate dict reply.
_PAYLOAD_KEYS = (
    'markets', 'market', 'order', 'orders', 'positions', 'fills', 'trades',
    'candlesticks', 'subaccount_balances', 'funding_rates', 'funding_rate',
    'orderbook', 'orderbooks', 'enabled', 'status', 'risk_parameters',
)


class KalshiFutureApi:
    """Thin REST client for Kalshi Perps (``/margin/*``)."""

    MAINNET_URL = MAINNET_URL
    TESTNET_URL = TESTNET_URL

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False, session=None):
        """
        Args:
            api_key: ``KALSHI-ACCESS-KEY`` — the key id.
            secret: the private key. Accepts a PEM string (real newlines or
                    literal ``\\n``), the path to a ``.pem`` file, or the
                    base64 of a PEM. RSA and Ed25519 keys are both supported.
            passphrase: unused; kept for signature parity with other clients.
            timeout: request timeout in seconds.
            scraping: requests-compatible library used for public reads.
            proxies: proxy settings dict.
            save_header: keep the last response headers on ``self.header``.
            testnet: use the demo host (``external-api.demo.kalshi.co``).
            session: optional pre-built authenticated session.
        """
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}

        self.testnet = bool(testnet)
        self.base_url = self.TESTNET_URL if self.testnet else self.MAINNET_URL

        # Lazily parsed key — cryptography is imported only when a private
        # call is made, so a public-data install needs nothing new.
        self._private_key = None

        self.session = pyureq.Session()
        if session is not None:
            self.session = session

    # ── transports ───────────────────────────────────────────────────────

    @staticmethod
    def _decode(resp):
        """Parse a response, tolerating the 204 cancel-all reply."""
        try:
            if resp.status_code == _NO_CONTENT or not resp.text:
                return {"status": "ok"}
            return resp.json()
        except Exception as e:
            text = ""
            try:
                text = resp.text
            except Exception:
                pass
            return {"error": text[:400] or str(e)}

    def public_request(self, method: str, path: str, params: dict = None):
        """Unauthenticated request (uses ``self.scraping``)."""
        url = self.base_url + API_PREFIX + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params or {},
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.request(method, url, json=params or {},
                                             timeout=self.timeout,
                                             proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return self._decode(resp)
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params: dict = None,
                     body: dict = None):
        """Authenticated request (uses ``self.session``).

        ``path`` is the bare ``/margin/...`` path; the signature is computed
        over ``/trade-api/v2`` + path and the query string is excluded.
        """
        url = self.base_url + API_PREFIX + path
        headers = self._auth_headers(method, path)
        try:
            if method == "GET":
                resp = self.session.get(url, params=params or {},
                                        headers=headers,
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            else:
                resp = self.session.request(method, url, json=body if body is not None else (params or {}),
                                            headers=headers,
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return self._decode(resp)
        except Exception as e:
            return {"error": str(e)}

    # ── signing ──────────────────────────────────────────────────────────

    def _load_private_key(self):
        """Parse the configured private key once (RSA or Ed25519)."""
        if self._private_key is not None:
            return self._private_key
        raw = (self.secret or "").strip()
        if not raw:
            raise ValueError("no Kalshi private key configured")

        text = raw
        if "BEGIN" not in text:
            candidate = Path(raw)
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8", errors="replace")
            else:
                try:
                    text = base64.b64decode(raw, validate=True).decode("utf-8")
                except Exception:
                    text = raw
        if "BEGIN" in text and "\\n" in text:
            text = text.replace("\\n", "\n")

        from cryptography.hazmat.primitives.serialization import (
            load_pem_private_key,
        )
        self._private_key = load_pem_private_key(text.encode("utf-8"),
                                                 password=None)
        return self._private_key

    def _auth_headers(self, method: str, path: str):
        """The three ``KALSHI-ACCESS-*`` headers for one request."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding

        key = self._load_private_key()
        ts = str(int(time.time() * 1000))
        # Query string excluded on purpose: GET/DELETE carry their params on
        # the query and they are not part of the signed pre-image.
        message = f"{ts}{method.upper()}{API_PREFIX}{path}".encode("utf-8")

        if isinstance(key, ed25519.Ed25519PrivateKey):
            signature = key.sign(message)
        else:
            signature = key.sign(
                message,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                            salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )

        return {
            "KALSHI-ACCESS-KEY": self.api_key,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode("utf-8"),
        }

    # ── path helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _ticker(params):
        params = dict(params or {})
        return params.pop('ticker'), params

    @staticmethod
    def _order_id(params):
        params = dict(params or {})
        return params.pop('order_id'), params

    # ── market data (public) ─────────────────────────────────────────────

    def get_markets(self, params=None):
        """All margin markets in one call (no pagination on this route)."""
        return self.public_request("GET", "/margin/markets", params or {})

    def get_market(self, params):
        ticker, query = self._ticker(params)
        return self.public_request(
            "GET", f"/margin/markets/{quote(str(ticker), safe='')}", query)

    def get_orderbook(self, params):
        ticker, query = self._ticker(params)
        return self.public_request(
            "GET", f"/margin/markets/{quote(str(ticker), safe='')}/orderbook",
            query)

    def get_orderbooks(self, params=None):
        """Bulk top-of-book for up to 100 tickers (comma-separated)."""
        return self.public_request("GET", "/margin/markets/orderbooks",
                                   params or {})

    def get_candlesticks(self, params):
        ticker, query = self._ticker(params)
        return self.public_request(
            "GET", f"/margin/markets/{quote(str(ticker), safe='')}/candlesticks",
            query)

    def get_trades(self, params=None):
        """Public trades, optionally filtered by ``ticker``."""
        return self.public_request("GET", "/margin/trades", params or {})

    def get_risk_parameters(self, params=None):
        """System-wide margin parameters, incl. per-market initial multipliers."""
        return self.public_request("GET", "/margin/risk_parameters",
                                   params or {})

    def get_funding_estimate(self, params=None):
        """Provisional funding rate for the in-progress period."""
        return self.public_request("GET", "/margin/funding_rates/estimate",
                                   params or {})

    def get_funding_rates(self, params=None):
        """Settled historical funding rates."""
        return self.public_request("GET", "/margin/funding_rates/historical",
                                   params or {})

    def get_funding_history(self, params=None):
        """The account's own funding payments (needs ``start_date``/``end_date``)."""
        return self.sign_request("GET", "/margin/funding_history", params or {})

    def get_market_schedules(self, params=None):
        """Trading-hours cron + holidays, keyed by ticker."""
        return self.public_request("GET", "/margin/markets/schedules",
                                   params or {})

    def get_exchange_status(self, params=None):
        return self.public_request("GET", "/margin/exchange/status",
                                   params or {})

    # ── account reads (authenticated) ────────────────────────────────────

    def get_margin_enabled(self, params=None):
        return self.sign_request("GET", "/margin/enabled", params or {})

    def get_balance(self, params=None):
        """Balance breakdown. ``compute_available_balance=true`` costs 50 tokens."""
        return self.sign_request("GET", "/margin/balance", params or {})

    def get_positions(self, params=None):
        return self.sign_request("GET", "/margin/positions", params or {})

    def get_orders(self, params=None):
        return self.sign_request("GET", "/margin/orders", params or {})

    def get_order(self, params):
        order_id, query = self._order_id(params)
        return self.sign_request(
            "GET", f"/margin/orders/{quote(str(order_id), safe='')}", query)

    def get_fills(self, params=None):
        return self.sign_request("GET", "/margin/fills", params or {})

    def get_risk(self, params=None):
        """Per-position leverage and liquidation prices."""
        return self.sign_request("GET", "/margin/risk", params or {})

    def get_notional_risk_limit(self, params=None):
        return self.sign_request("GET", "/margin/notional_risk_limit",
                                 params or {})

    def get_fee_tiers(self, params=None):
        return self.sign_request("GET", "/margin/fee_tiers", params or {})

    def get_perps_limits(self, params=None):
        return self.sign_request("GET", "/account/limits/perps", params or {})

    # ── trading (authenticated) ──────────────────────────────────────────

    def create_order(self, params):
        return self.sign_request("POST", "/margin/orders", body=params or {})

    def cancel_all_orders(self, params=None):
        """204 on success; cancels *every* resting order on the account."""
        return self.sign_request("DELETE", "/margin/orders", params or {})

    def cancel_order(self, params):
        order_id, query = self._order_id(params)
        return self.sign_request(
            "DELETE", f"/margin/orders/{quote(str(order_id), safe='')}", query)

    def amend_order(self, params):
        """``order_id`` in the path; ``side``/``price``/``count`` in the body."""
        params = dict(params or {})
        order_id = params.pop('order_id')
        subaccount = params.pop('subaccount', None)
        query = {"subaccount": subaccount} if subaccount is not None else {}
        return self.sign_request(
            "POST", f"/margin/orders/{quote(str(order_id), safe='')}/amend",
            params=query, body=params)

    def decrease_order(self, params):
        """Decrease an order's size; ``reduce_by`` or ``reduce_to`` (exactly one)."""
        params = dict(params or {})
        order_id = params.pop('order_id')
        subaccount = params.pop('subaccount', None)
        query = {"subaccount": subaccount} if subaccount is not None else {}
        return self.sign_request(
            "POST", f"/margin/orders/{quote(str(order_id), safe='')}/decrease",
            params=query, body=params)

    # ── order groups (authenticated) ─────────────────────────────────────

    def create_order_group(self, params=None):
        return self.sign_request("POST", "/margin/order_groups/create",
                                 body=params or {})

    def trigger_order_group(self, params):
        params = dict(params or {})
        group_id = params.pop('order_group_id')
        return self.sign_request(
            "POST", f"/margin/order_groups/{quote(str(group_id), safe='')}/trigger",
            body=params)

    def reset_order_group(self, params):
        params = dict(params or {})
        group_id = params.pop('order_group_id')
        return self.sign_request(
            "POST", f"/margin/order_groups/{quote(str(group_id), safe='')}/reset",
            body=params)

    def delete_order_group(self, params):
        params = dict(params or {})
        group_id = params.pop('order_group_id')
        return self.sign_request(
            "DELETE", f"/margin/order_groups/{quote(str(group_id), safe='')}",
            params=params)
