import hashlib
from urllib.parse import urlencode

import requests
import pyureq


class CoinWSpotApi:
    """CoinW spot REST client.

    Spot is an OLDER-STYLE command API than the perpum futures one (and
    lives on the same ``https://api.coinw.com`` host): every route is the
    SAME url with a ``command`` query parameter — public reads on
    ``/api/v1/public``, private calls on ``/api/v1/private``. There is no
    testnet.

    Signing is MD5, NOT the futures HMAC scheme. Per the docs'
    *Spot > RESTful Private Interface* snippet::

        params["api_key"] = api_key
        sign_src  = "".join(f"{k}={v}&" for k, v in sorted(params.items()))
        sign_text = sign_src + "secret_key=" + secret
        sign      = md5(sign_text).hexdigest().upper()      # UPPERCASE hex
        url       = f"{host}{api_url}&sign={sign}&{urlencode(params)}"

    Three consequences that differ from every other client in this repo:
      * the API key travels in the QUERY STRING, not a header;
      * the request is POSTed with an EMPTY body — every parameter is in
        the URL (an unsigned private call answers HTTP 200 with an empty
        body, live-verified);
      * ``command`` lives in the url, not in ``params``, so it is NOT part
        of the signed string (same exclusion the C# client applies).

    Response envelope is ``{"code":"200","data":…,"msg":"SUCCESS",
    "success":true,"failed":false}`` — note ``code`` is the STRING "200".
    Auth failures come back on a different shape entirely
    (``{"code":6000,"message":"api error",...}``, an int code).
    """

    MAINNET_URL = "https://api.coinw.com"
    TESTNET_URL = "https://api.coinw.com"  # no separate spot testnet
    PUBLIC_PATH = "/api/v1/public"
    PRIVATE_PATH = "/api/v1/private"

    def __init__(self, api_key="", secret="", passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase  # unused by CoinW; kept for signature parity
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # pyureq.Session is the dedicated session for authenticated requests;
        # self.scraping stays the public-request session.
        self.session = pyureq.Session()

    # ── Internal helpers ────────────────────────────────────────────────────

    def _sign(self, params: dict) -> str:
        """MD5 signature over the alphabetically sorted params + secret.

        ``command`` and ``sign`` are excluded (neither is part of the
        outgoing parameter set — the command rides in the url).
        """
        sign_src = "".join(
            f"{k}={v}&" for k, v in sorted(params.items())
            if k not in ("command", "sign") and v is not None
        )
        return hashlib.md5(
            (sign_src + "secret_key=" + self.secret).encode("utf-8")
        ).hexdigest().upper()

    def public_request(self, command: str, params=None):
        query = dict(params or {})
        query = {k: v for k, v in query.items() if v is not None}
        query["command"] = command
        try:
            resp = self.scraping.get(
                self.base_url + self.PUBLIC_PATH, params=query,
                timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, command: str, params=None):
        query = dict(params or {})
        query = {k: v for k, v in query.items() if v is not None}
        query["api_key"] = self.api_key
        sign = self._sign(query)
        url = (f"{self.base_url}{self.PRIVATE_PATH}?command={command}"
               f"&sign={sign}&{urlencode(query)}")
        try:
            # Empty body: every parameter is already in the query string.
            resp = self.session.request(
                "POST", url, data="",
                headers={"Content-type": "application/json"},
                timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) — all (self, params) ───────────────────────────

    def get_tickers(self, params):
        """24h summary for EVERY pair, keyed by pair. ``symbol`` is ignored
        by the server (live-verified) — filter client-side."""
        return self.public_request("returnTicker", params)

    def get_symbols(self, params):
        """Trading-pair information (precision, min/max order, status)."""
        return self.public_request("returnSymbol", params)

    def get_currencies(self, params):
        """Asset list keyed by currency (deposit/withdraw flags, chain)."""
        return self.public_request("returnCurrencies", params)

    def get_orderbook(self, params):
        """``symbol`` (comma-separated pairs, max 20), ``size`` (5 or 20)."""
        return self.public_request("returnOrderBook", params)

    def get_trades(self, params):
        """``symbol``, optional ``start``/``end`` (unix ms)."""
        return self.public_request("returnTradeHistory", params)

    def get_klines(self, params):
        """``currencyPair``, ``period`` in SECONDS, optional start/end (ms)."""
        return self.public_request("returnChartData", params)

    # ── Trading (private) — all (self, params) ──────────────────────────────

    def place_order(self, params):
        """``symbol``, ``type`` ("0" buy / "1" sell), ``amount`` (base, limit),
        ``rate`` (limit only), ``funds`` (quote, market only), ``isMarket``
        ("true"/"false"), ``out_trade_no`` (client id, mandatory)."""
        return self.sign_request("doTrade", params)

    def cancel_order(self, params):
        """``orderNumber``. Returns ``data.clientOrderId`` on success."""
        return self.sign_request("cancelOrder", params)

    def cancel_all_orders(self, params):
        """``currencyPair`` (optional — omit to cancel every symbol)."""
        return self.sign_request("cancelAllOrder", params)

    def get_open_orders(self, params):
        """``currencyPair``, optional ``startAt``/``endAt`` (unix ms)."""
        return self.sign_request("returnOpenOrders", params)

    def get_order(self, params):
        """``orderNumber`` — fills for one order (order detail feed)."""
        return self.sign_request("returnOrderTrades", params)

    def get_order_history(self, params):
        """``currencyPair``, optional ``startAt``/``endAt`` (unix ms)."""
        return self.sign_request("returnUTradeHistory", params)

    def get_my_trades(self, params):
        """``symbol``, ``after``/``before`` trade ids, ``startAt``/``endAt``,
        ``limit``. Wrapped in ``data.list``."""
        return self.sign_request("getUserTrades", params)

    # ── Account (private) ───────────────────────────────────────────────────

    def get_balances(self, params):
        """Free balance per currency: ``{"BTC": 1.23, ...}``."""
        return self.sign_request("returnBalances", params)

    def get_complete_balances(self, params):
        """Balance per currency with reservations:
        ``{"BTC": {"available": .., "onOrders": ..}, ...}``."""
        return self.sign_request("returnCompleteBalances", params)