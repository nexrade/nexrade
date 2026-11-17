"""
Polymarket Perps — REST client.

Polymarket's perpetuals venue is a separate, off-chain matching engine from
the prediction-market CLOB. It is addressed at

* REST  ``https://api.perpetuals.polymarket.com``
* WS    ``wss://ws.perpetuals.polymarket.com/v1/ws``

Three auth layers exist and they are easy to conflate:

1. **Public reads** (``/v1/info/*``) need nothing at all — instruments,
   tickers, BBO, order books, klines and trades are open.
2. **Account reads** (``/v1/account/*``) need a *proxy credential*: the
   headers ``polymarket-proxy`` (an EVM address) and ``polymarket-secret``.
   The secret is returned once, when the proxy is registered.
3. **Signed writes** (``/v1/trade/*``) need the proxy credential *and* an
   EIP-712 signature made with the proxy key over the operation hash.

The operation hash is ``keccak256(msgpack(compact_op))`` — MessagePack, not
JSON and not protobuf. The compact form is an array, *not* the JSON body:
see :data:`COMPACT_HELP` and :meth:`PolymarketFutureApi._compact_op`.

Proxy registration itself (``POST /v1/account/proxy``) is signed by the
*owner* wallet over a ``CreateProxy`` typed-data payload; the owner key never
signs a trade. See :meth:`PolymarketFutureApi.register_proxy`.

Every endpoint method takes ``(self, params)`` only.
"""

import os
import random
import time

import pyureq
import requests

# ── EIP-712 constants ────────────────────────────────────────────────────────
# Domain used for every Perps payload (proxy registration, Op, Withdraw).
EIP712_DOMAIN = {"name": "Polymarket", "version": "1", "chainId": 137}

#: Typed-data shape for a trade operation. ``data`` is the operation hash.
OP_TYPES = {
    "Op": [
        {"name": "data", "type": "bytes32"},
        {"name": "salt", "type": "uint64"},
        {"name": "ts", "type": "uint64"},
    ]
}

#: Typed-data shape for registering a proxy signer (signed by the owner).
CREATE_PROXY_TYPES = {
    "CreateProxy": [
        {"name": "addr", "type": "address"},
        {"name": "exp", "type": "uint64"},
        {"name": "salt", "type": "uint64"},
        {"name": "ts", "type": "uint64"},
    ]
}

COMPACT_HELP = """
compact operation forms (keccak256(msgpack(compact)) -> typed-data `data`):

  createOrders      ["createOrders", [[iid, buy, p, qty, tif, po, ro, c, tr]]]
  createOrders+TPSL ["createOrders", [entry, tp, sl], "order"|"position"]
  modifyOrders      ["modifyOrders", [[oid, "100.25", "7"]]]
  modifyOrdersCOID  ["modifyOrdersCOID", [["<coid>", "100.25", "7"]]]
  cancelOrders      ["cancelOrders", [<oid>, ...]]
  cancelOrdersCOID  ["cancelOrdersCOID", ["<coid>", ...]]
  cancelAll         ["cancelAll", []] | ["cancelAll", [<iid>]]
  autoCancel        ["autoCancel", [<deadline_ms>]]        (0 clears)
  updateLeverage    ["updateLeverage", [<iid>, <lev>, <cross>]]
  updateLeverages   ["updateLeverages", [[iid, lev, cross], ...]]
  updateMargin      ["updateMargin", [<iid>, <amount>]]
"""

#: The only accepted ``depth`` values on ``/v1/info/book``.
BOOK_DEPTHS = (10, 100, 500, 1000)

#: The only accepted kline intervals (live-verified 2026-11).
KLINE_INTERVALS = (
    "1s", "1m", "5m", "15m", "30m", "1h", "4h", "6h", "12h", "1d", "1w",
)

#: Default lifetime of a registered proxy credential (venue max is 1 week).
PROXY_LIFETIME_MS = 7 * 24 * 60 * 60 * 1000


class PolymarketFutureApi:
    """Thin REST client for Polymarket Perps."""

    MAINNET_URL = "https://api.perpetuals.polymarket.com"
    TESTNET_URL = "https://api.perpetuals.polymarket.com"  # no separate host

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False, proxy_address="", proxy_secret="",
                 proxy_key="", session=None):
        """
        Args:
            api_key: owner EVM address (0x...) — the Polymarket account.
            secret: owner EVM private key (0x...) — signs proxy registration
                    only. It never signs a trade.
            passphrase: unused; kept for signature parity.
            timeout: request timeout in seconds.
            scraping: requests-compatible library used for public reads.
            proxies: proxy settings dict.
            save_header: keep the last response headers on ``self.header``.
            testnet: no separate host exists; kept for signature parity.
            proxy_address: a pre-registered proxy EVM address.
            proxy_secret: the proxy secret returned at registration.
            proxy_key: the proxy private key (signs trades).
            session: optional pre-built authenticated session.
        """
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # Proxy credentials (auth headers + trade signer).
        self.proxy_address = proxy_address or ""
        self.proxy_secret = proxy_secret or ""
        self.proxy_key = proxy_key or ""

        # pyureq.Session for every authenticated call — consistent TLS
        # fingerprint / connection-pool behaviour with the rest of nexrade.
        self.session = pyureq.Session()
        if session is not None:
            self.session = session

    # ── transports ───────────────────────────────────────────────────────

    def public_request(self, method: str, path: str, params: dict = None):
        """Unauthenticated request (uses ``self.scraping``)."""
        url = self.base_url + path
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
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def _auth_headers(self):
        """Headers every private call carries.

        Omitted while empty — proxy registration is authenticated by its
        typed-data signature alone, and sending an empty
        ``polymarket-proxy`` reads as a malformed credential rather than an
        absent one.
        """
        headers = {}
        if self.proxy_address:
            headers["polymarket-proxy"] = self.proxy_address
        if self.proxy_secret:
            headers["polymarket-secret"] = self.proxy_secret
        return headers

    def sign_request(self, method: str, path: str, params: dict = None):
        """Authenticated read — proxy credential headers, no signature."""
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.session.get(url, params=params or {},
                                        headers=self._auth_headers(),
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            else:
                resp = self.session.request(method, url, json=params or {},
                                            headers=self._auth_headers(),
                                            timeout=self.timeout,
                                            proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def signed_request(self, method: str, path: str, body: dict):
        """Signed write — the caller built ``{"op","sig","salt","ts"}``."""
        url = self.base_url + path
        headers = self._auth_headers()
        headers["Content-Type"] = "application/json"
        try:
            resp = self.session.request(method, url, json=body, headers=headers,
                                        timeout=self.timeout,
                                        proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── signing helpers ──────────────────────────────────────────────────

    @staticmethod
    def _compact_op(op: dict):
        """Build the compact array form of an operation (see COMPACT_HELP)."""
        op_type = op.get("type")
        args = op.get("args")

        def _order(o):
            # [iid, buy, p, qty, tif, po, ro, c, tr] — drop undefined slots
            row = [o.get("iid"), o.get("buy"), o.get("p"), o.get("qty"),
                   o.get("tif"), o.get("po"), o.get("ro"), o.get("c"),
                   o.get("tr")]
            while row and row[-1] is None:
                row.pop()
            return row

        if op_type in ("createOrders",):
            if isinstance(args, list):
                rows = [_order(a) if isinstance(a, dict) else a for a in args]
                if op.get("grp"):
                    return [op_type, rows, op["grp"]]
                return [op_type, rows]
            return [op_type, args]
        if op_type == "modifyOrders":
            return [op_type, [[a.get("oid"), a.get("p"),
                               a.get("qty") if "qty" in a else a.get("size")]
                              for a in (args or [])]]
        if op_type == "modifyOrdersCOID":
            return [op_type, [[a.get("c"), a.get("p"),
                               a.get("qty") if "qty" in a else a.get("size")]
                              for a in (args or [])]]
        if op_type in ("cancelOrders", "cancelOrdersCOID"):
            return [op_type, list(args or [])]
        if op_type == "cancelAll":
            # The compact slot is a LIST of instrument ids (empty = account-wide).
            if isinstance(args, dict):
                iid = args.get("iid")
                return [op_type, [iid] if iid is not None else []]
            return [op_type, list(args) if args else []]
        if op_type == "autoCancel":
            deadline = args.get("deadline", 0) if isinstance(args, dict) else args
            return [op_type, [deadline or 0]]
        if op_type == "updateLeverage":
            return [op_type, [args.get("iid"), args.get("lev"), args.get("cross")]]
        if op_type == "updateLeverages":
            return [op_type, [[a.get("iid"), a.get("lev"), a.get("cross")]
                              for a in (args or [])]]
        if op_type == "updateMargin":
            return [op_type, [args.get("iid"), args.get("amt")]]
        raise ValueError(f"cannot build a compact form for op {op_type!r}")

    @staticmethod
    def _op_hash(compact) -> bytes:
        """``keccak256(msgpack(compact))`` — the typed-data ``data`` field."""
        import msgpack  # optional extra: pip install nexrade[perps]
        from eth_utils import keccak

        packed = msgpack.packb(compact, use_bin_type=True)
        return keccak(packed)

    def sign_op(self, op: dict, exp: int = None):
        """Sign one operation with the proxy key.

        Returns the full request body ``{"op","sig","salt","ts"[,"exp"]}``.
        """
        from eth_account import Account

        key = self.proxy_key or self.secret
        if not key:
            raise ValueError("no proxy key available to sign the operation")

        salt = random.randint(1, 2 ** 53)
        ts = int(time.time() * 1000)
        op_hash = self._op_hash(self._compact_op(op))

        signed = Account.sign_typed_data(
            key,
            domain_data=EIP712_DOMAIN,
            message_types=OP_TYPES,
            message_data={"data": op_hash, "salt": salt, "ts": ts},
        )
        body = {
            "op": op,
            "sig": signed.signature.hex() if hasattr(signed.signature, "hex")
            else str(signed.signature),
            "salt": salt,
            "ts": ts,
        }
        if exp:
            body["exp"] = int(exp)
        return body

    # ── proxy registration ───────────────────────────────────────────────

    def register_proxy(self, owner: str, proxy_key: str, expiry_ms: int = None):
        """Register a proxy signer for ``owner`` and return the credential.

        ``proxy_key`` is a locally held EVM private key; ``owner`` is the
        Polymarket account wallet. The owner signs a ``CreateProxy`` typed
        payload — this is the only place the owner key is used.
        """
        from eth_account import Account

        account = Account.from_key(proxy_key)
        proxy = account.address
        salt = random.randint(1, 2 ** 53)
        ts = int(time.time() * 1000)
        exp = int(expiry_ms or (ts + PROXY_LIFETIME_MS))

        signed = Account.sign_typed_data(
            self.secret,
            domain_data=EIP712_DOMAIN,
            message_types=CREATE_PROXY_TYPES,
            message_data={"addr": proxy, "exp": exp, "salt": salt, "ts": ts},
        )
        body = {
            "op": {"type": "createProxy",
                   "args": {"owner": owner, "proxy": proxy, "expiry": exp}},
            "sig": signed.signature.hex(),
            "salt": salt,
            "ts": ts,
        }
        response = self.signed_request("POST", "/v1/account/proxy", body)
        if isinstance(response, dict) and response.get("secret"):
            self.proxy_address = proxy
            self.proxy_secret = response["secret"]
            self.proxy_key = proxy_key
            return {"proxy": proxy, "secret": response["secret"], "expiry": exp}
        return response

    # ── market data (public) ─────────────────────────────────────────────

    def get_instruments(self, params):
        return self.public_request("GET", "/v1/info/instruments", params)

    def get_tickers(self, params):
        return self.public_request("GET", "/v1/info/tickers", params)

    def get_statistics(self, params=None):
        """24h stats for **every** instrument: quote volume, open, hourly bars.

        ``/v1/info/tickers`` carries no 24h OHLC or volume at all, so the
        ticker board is assembled from this feed.
        """
        return self.public_request("GET", "/v1/info/statistics", params or {})

    def get_bbo(self, params=None):
        """Best bid/offer for **every** instrument in one call."""
        return self.public_request("GET", "/v1/info/bbo", params)

    def get_orderbook(self, params):
        return self.public_request("GET", "/v1/info/book", params)

    def get_kline(self, params):
        return self.public_request("GET", "/v1/info/klines", params)

    def get_trades(self, params):
        return self.public_request("GET", "/v1/info/trades", params)

    def get_funding(self, params):
        return self.public_request("GET", "/v1/info/funding", params)

    def get_time(self, params=None):
        return self.public_request("GET", "/v1/info/time", params or {})

    def get_exchange(self, params=None):
        return self.public_request("GET", "/v1/info/exchange", params or {})

    def get_public_portfolio(self, params):
        return self.public_request("GET", "/v1/info/portfolio", params)

    # ── account reads (proxy credential) ─────────────────────────────────

    def get_portfolio(self, params=None):
        return self.sign_request("GET", "/v1/account/portfolio", params or {})

    def get_balances(self, params=None):
        return self.sign_request("GET", "/v1/account/balances", params or {})

    def get_open_orders(self, params=None):
        return self.sign_request("GET", "/v1/account/open-orders", params or {})

    def get_orders(self, params=None):
        return self.sign_request("GET", "/v1/account/orders", params or {})

    def get_fills(self, params=None):
        return self.sign_request("GET", "/v1/account/fills", params or {})

    def get_config(self, params=None):
        return self.sign_request("GET", "/v1/account/config", params or {})

    def get_auto_cancel(self, params=None):
        return self.sign_request("GET", "/v1/account/auto-cancel", params or {})

    def get_equity(self, params=None):
        return self.sign_request("GET", "/v1/account/equity", params or {})

    def get_pnl(self, params=None):
        return self.sign_request("GET", "/v1/account/pnl", params or {})

    # ── trading (signed) ─────────────────────────────────────────────────

    def place_order(self, body):
        """POST a pre-signed ``createOrders`` body."""
        return self.signed_request("POST", "/v1/trade/orders", body)

    def cancel_order(self, body):
        return self.signed_request("DELETE", "/v1/trade/orders", body)

    def cancel_orders_by_coid(self, body):
        return self.signed_request("DELETE", "/v1/trade/orders-coid", body)

    def cancel_all_orders(self, body):
        return self.signed_request("DELETE", "/v1/trade/orders/all", body)

    def modify_order(self, body):
        return self.signed_request("PATCH", "/v1/trade/orders", body)

    def modify_order_by_coid(self, body):
        return self.signed_request("PATCH", "/v1/trade/orders-coid", body)

    def set_leverage(self, body):
        return self.signed_request("PATCH", "/v1/trade/leverage", body)

    def set_leverages(self, body):
        return self.signed_request("PATCH", "/v1/trade/leverage/batch", body)

    def set_margin(self, body):
        return self.signed_request("PATCH", "/v1/trade/margin", body)

    def set_auto_cancel(self, body):
        return self.signed_request("PATCH", "/v1/trade/auto-cancel", body)
