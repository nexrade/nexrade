import hashlib
import hmac
import time
import requests
import pyureq
from urllib.parse import urlencode


class ToobitFutureApi:
    """Toobit USDT-M futures REST client.

    Auth scheme (per https://api-docs.toobit.com/api/usdt-m-api-manual.html):
    identical to Binance Futures — HMAC-SHA256 over the URL-encoded param
    string (with ``timestamp`` appended, insertion order preserved) keyed by
    the api secret; ``signature`` travels as a query param and the key as the
    ``X-BB-APIKEY`` header. All signed requests send params as a QUERY STRING
    (GET/POST/DELETE alike) so the server sees exactly the bytes that were
    signed. Toobit rejects a request whose timestamp is more than 1000ms
    ahead of server time; ``recvWindow`` (default 5000ms) bounds staleness.
    """

    MAINNET_URL = "https://api.toobit.com"
    TESTNET_URL = "https://api.toobit.com"  # no separate futures testnet

    def __init__(self, api_key, secret, timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # pyureq.Session for authenticated traffic; self.scraping stays the
        # configurable session for public reads (Gate.io pattern).
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _sign(self, params: dict) -> dict:
        """Return a new dict with timestamp + signature appended.

        The signed payload is urlencode(params + timestamp) in insertion
        order — the server re-encodes the received query string the same way,
        so param ORDER must match between signing and sending (we build the
        query string from this very dict).
        """
        signed = dict(params or {})
        signed['timestamp'] = int(time.time() * 1000)
        payload = urlencode(signed)
        signature = hmac.new(
            self.secret.encode('utf-8'),
            payload.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        signed['signature'] = signature
        return signed

    def public_request(self, method: str, path: str, params: dict):
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params or {},
                                         timeout=self.timeout,
                                         proxies=self.proxies)
            else:
                resp = self.scraping.post(url, json=params or {},
                                          timeout=self.timeout,
                                          proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method: str, path: str, params: dict):
        """Signed request — params always travel as the query string.

        Toobit accepts both query-string and form-body signed POSTs, but the
        signature is computed over the encoded query string, so sending the
        same encoded params in the URL for every method keeps signing and
        transport identical (Binance-futures convention).
        """
        signed_params = self._sign(params or {})
        url = self.base_url + path
        headers = {"X-BB-APIKEY": self.api_key}
        try:
            resp = self.session.request(
                method, url, params=signed_params, headers=headers,
                timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (unauthenticated) — all (self, params) ────────────────────

    def get_server_time(self, params=None):
        """GET /api/v1/time → {"serverTime": 1673062952473}"""
        return self.public_request("GET", "/api/v1/time", params or {})

    def get_instruments_info(self, params=None):
        """GET /api/v1/exchangeInfo → top-level keys: symbols (SPOT),
        contracts (futures — USDT-M metadata lives here), coins, rateLimits."""
        return self.public_request("GET", "/api/v1/exchangeInfo", params or {})

    def get_orderbook(self, params):
        """GET /quote/v1/depth {'symbol': 'BTC-SWAP-USDT', 'limit': int}
        Response: {"t": ms, "b": [[price, qty], ...], "a": [[price, qty], ...]}
        """
        return self.public_request("GET", "/quote/v1/depth", params)

    def get_trades(self, params):
        """GET /quote/v1/trades {'symbol', 'limit'}
        Response: list of {"p": price, "q": qty, "t": ms, "ibm": isBuyerMaker}
        """
        return self.public_request("GET", "/quote/v1/trades", params)

    def get_kline(self, params):
        """GET /quote/v1/klines {'symbol', 'interval', 'startTime', 'endTime', 'limit'}
        Intervals: 1m 3m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 1w 1M; max limit 1000.
        Response: Binance-shaped arrays
        [openTime, open, high, low, close, volume, closeTime, quoteVol,
         nTrades, takerBuyBase, takerBuyQuote, ignore]
        """
        return self.public_request("GET", "/quote/v1/klines", params)

    def get_tickers(self, params):
        """GET /quote/v1/contract/ticker/24hr {'symbol'?}
        Response: list of {"t", "s", "b", "a", "c" last, "o" open, "h", "l",
        "v" qty, "qv" quote vol, "pc" change, "pcp" change percent}
        """
        return self.public_request("GET", "/quote/v1/contract/ticker/24hr", params)

    def get_price_tickers(self, params):
        """GET /quote/v1/contract/ticker/price {'symbol'?} → {"s", "p", "t"}"""
        return self.public_request("GET", "/quote/v1/contract/ticker/price", params)

    def get_book_tickers(self, params):
        """GET /quote/v1/contract/ticker/bookTicker {'symbol'?}
        Response: list of {"s", "b" best bid, "bq", "a" best ask, "aq", "t"}
        """
        return self.public_request("GET", "/quote/v1/contract/ticker/bookTicker", params)

    def get_funding_rate(self, params):
        """GET /api/v1/futures/fundingRate {'symbol'?}
        Response: list of {"symbol", "rate", "period", "nextFundingTime",
        "interest", "fundingRateCap", "fundingRateFloor"}
        """
        return self.public_request("GET", "/api/v1/futures/fundingRate", params)

    def get_risk_limits(self, params):
        """GET /api/v1/futures/riskLimits {'symbol'?} — leverage tiers."""
        return self.public_request("GET", "/api/v1/futures/riskLimits", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────────────

    def place_order(self, params):
        """POST /api/v1/futures/order
        Required: symbol, side (BUY_OPEN|SELL_OPEN|BUY_CLOSE|SELL_CLOSE),
        type (LIMIT|STOP only — market fills are LIMIT + priceType=MARKET),
        quantity (CONTRACT COUNT — contractMultiplier per contract),
        newClientOrderId (marked required); LIMIT also needs price +
        timeInForce (GTC|FOK|IOC|POST_ONLY).
        """
        return self.sign_request("POST", "/api/v1/futures/order", params)

    def query_order(self, params):
        """GET /api/v1/futures/order {'orderId'|'origClientOrderId', 'type'}
        type defaults to LIMIT; STOP queries hit the plan-order book instead.
        """
        return self.sign_request("GET", "/api/v1/futures/order", params)

    def amend_order(self, params):
        """POST /api/v1/futures/order/update
        Required: orderId|origClientOrderId, type, quantity, price.
        """
        return self.sign_request("POST", "/api/v1/futures/order/update", params)

    def cancel_order(self, params):
        """DELETE /api/v1/futures/order
        {'orderId'|'origClientOrderId', 'type' (default LIMIT), 'symbol'?}
        """
        return self.sign_request("DELETE", "/api/v1/futures/order", params)

    def cancel_all_orders(self, params):
        """DELETE /api/v1/futures/batchOrders
        {'symbol', 'side': 'BUY'|'SELL'} — cancels every open order for the
        symbol+side (both fields required; call twice for a full wipe).
        """
        return self.sign_request("DELETE", "/api/v1/futures/batchOrders", params)

    def cancel_order_by_ids(self, params):
        """DELETE /api/v1/futures/cancelOrderByIds {'ids': 'a,b,c'} (max 100)
        Response: {"code":200, "result":[failed {orderId, code}]}
        """
        return self.sign_request("DELETE", "/api/v1/futures/cancelOrderByIds", params)

    def get_open_orders(self, params):
        """GET /api/v1/futures/openOrders {'symbol'?} → list of order dicts."""
        return self.sign_request("GET", "/api/v1/futures/openOrders", params)

    def get_history_orders(self, params):
        """GET /api/v1/futures/historyOrders
        {'symbol', 'orderId'?, 'type', 'startTime'?, 'endTime'?, 'limit'?}
        startTime defaults to 3 days back.
        """
        return self.sign_request("GET", "/api/v1/futures/historyOrders", params)

    def get_user_trades(self, params):
        """GET /api/v1/futures/userTrades {'symbol', startTime?, endTime?,
        limit?, fromId?, toId?}"""
        return self.sign_request("GET", "/api/v1/futures/userTrades", params)

    # ── Position / account (authenticated) ────────────────────────────────────

    def get_positions(self, params):
        """GET /api/v1/futures/positions {'symbol'?, 'side' LONG|SHORT?}
        Response: list of {"symbol", "side", "avgPrice", "position",
        "available", "leverage", "positionValue", "margin", "unrealizedPnL",
        "marginType" ISOLATED|CROSS, "markPrice", ...}
        """
        return self.sign_request("GET", "/api/v1/futures/positions", params)

    def get_wallet_balance(self, params):
        """GET /api/v1/futures/balance → list of {"coin", "balance",
        "availableBalance", "positionMargin", "orderMargin",
        "crossUnRealizedPnl", "coupon"}"""
        return self.sign_request("GET", "/api/v1/futures/balance", params)

    def set_leverage(self, params):
        """POST /api/v1/futures/leverage {'symbol', 'leverage': int}
        Response: {"code":200, "symbolId", "leverage"}
        """
        return self.sign_request("POST", "/api/v1/futures/leverage", params)

    def get_account_leverage(self, params):
        """GET /api/v1/futures/accountLeverage → list of
        {"symbolId", "leverage", "marginType"}"""
        return self.sign_request("GET", "/api/v1/futures/accountLeverage", params)

    def set_margin_type(self, params):
        """POST /api/v1/futures/marginType {'symbol', 'marginType': ISOLATED|CROSS}"""
        return self.sign_request("POST", "/api/v1/futures/marginType", params)

    def get_close_position_history(self, params):
        """GET /api/v1/futures/historyPositions {'symbol'?, startTime?,
        endTime?, limit?} — closed positions with realizedPnL."""
        return self.sign_request("GET", "/api/v1/futures/historyPositions", params)

    def get_today_pnl(self, params):
        """GET /api/v1/futures/todayPnl → {"dayProfit", "dayProfitRate"}"""
        return self.sign_request("GET", "/api/v1/futures/todayPnl", params)

    def flash_close(self, params):
        """POST /api/v1/futures/flashClose {'symbol', 'side': LONG|SHORT}
        Cancels the position's pending orders then market-closes it.
        """
        return self.sign_request("POST", "/api/v1/futures/flashClose", params)

    def get_commission_rate(self, params):
        """GET /api/v1/futures/commissionRate → {"openMakerFee", "openTakerFee",
        "closeMakerFee", "closeTakerFee"}"""
        return self.sign_request("GET", "/api/v1/futures/commissionRate", params)
