import os
import random
import re
import time
import requests
from time import sleep
from typing import Any, Dict

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.weex import WeexSpotApi
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record, unwrap_tickers_response
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# WEEX spot uses plain uppercase ``BTCUSDT`` on every route, so ``reformat_symbol``
# only has to normalise case and separators — there is no prefix to add or strip.
# (``api.weex.com`` v1/v2 is the retired host; the live spot box is
# ``api-spot.weex.com`` and only speaks ``/api/v3``.)

# klines take an ENUM interval, not a free string. These twelve are the whole
# list — live-probed across fourteen candidates: 3m, 3d and 1M are all -1142.
# Spot DOES serve 2h / 6h / 8h, which the futures side does not.
_TIMEFRAME_MAP = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "2h": "2h", "4h": "4h", "6h": "6h", "8h": "8h",
    "12h": "12h", "1d": "1d", "1w": "1w",
}

# /market/depth accepts 15 or 200 and nothing in between (5/20/100/201 are all
# -1142). Snap down to 15, up to 200 — a caller asking for 20 levels gets the
# 200-level book truncated to 20 rather than an outright rejection.
_DEPTH_LIMITS = (15, 200)

# Per-route page caps. /market/klines validates limit 1-1000 and then IGNORES
# it (always the same 301 rows); /market/historyKlines — the only route with a
# time window — caps at 100; /market/trades caps at 1000; /allOrders at 200.
_KLINES_MAX_LIMIT = 1000
_HISTORY_KLINES_MAX_LIMIT = 100
_TRADES_MAX_LIMIT = 1000
_ORDERS_MAX_LIMIT = 200

# Bar duration per interval, used to imply a missing startTime from an
# endTime-only request (historyKlines rejects a half-specified window).
_STEP_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}

# place_order ``force`` -> v3 ``timeInForce``. There is NO POST_ONLY on WEEX
# spot (the futures box has it; spot rejects it with -1115), so an unmatched
# force falls back to GTC rather than inventing a value.
_FORCE_MAP = {
    "gtc": "GTC",
    "ioc": "IOC",
    "fok": "FOK",
}

# ``newClientOrderId`` must be <= 40 characters with no special characters
# (-1180). The venue's own examples use ``[A-Za-z0-9_-]``, so the sanitizer
# keeps that set rather than stripping to bare alphanumerics.
_CLIENT_OID_MAX = 40
_CLIENT_OID_BAD = re.compile(r"[^0-9a-zA-Z_-]")

# Order status sets. UPPERCASE because ``_order_status`` normalises with
# ``str(...).upper()`` — WEEX reports a string enum (NEW / PARTIALLY_FILLED /
# FILLED / CANCELED / EXPIRED / REJECTED). Lowercase entries would never match,
# which silently disables the terminal-state guards in ``loop_cancel``.
_OPEN_STATUSES = frozenset(("NEW", "LIVE", "PENDING", "PARTIALLY_FILLED"))
_FILLED_STATUSES = frozenset(("FILLED",))
_CANCELLED_STATUSES = frozenset(("CANCELED", "CANCELLED", "REJECTED", "EXPIRED",
                                  "PENDING_CANCEL", "UNTRIGGERED"))


def _clamp(value, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return high


def _depth_limit(limit):
    """Snap an arbitrary requested depth onto the only two values v3 accepts."""
    try:
        want = int(limit)
    except (TypeError, ValueError):
        want = _DEPTH_LIMITS[0]
    return _DEPTH_LIMITS[0] if want <= _DEPTH_LIMITS[0] else _DEPTH_LIMITS[1]


def _avg_price(order):
    """Executed average price of a v3 spot order.

    WEEX spot publishes no ``avgPrice`` — the fill average lives in
    ``cummulativeQuoteQty / executedQty``. An untouched order has
    ``executedQty == 0``, so the ratio is undefined and the limit price is
    the right answer there.
    """
    try:
        executed = float(order.get("executedQty") or 0)
        quote = float(order.get("cummulativeQuoteQty") or 0)
        if executed > 0 and quote > 0:
            return str(quote / executed)
    except (TypeError, ValueError):
        pass
    return order.get("price")


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_balance': (0, 0),
        'get_bid_ask': (0, 0),
        'get_price': 0,
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'already filled': (ORDER_CLOSED, CANCEL_ERROR),
        'balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'cancel_all_orders': (OPERATION_FAILED, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        '-1040': (AUTHENTICATION, GENERAL_ERROR),
        '-1041': (AUTHENTICATION, GENERAL_ERROR),
        '-1042': (AUTHENTICATION, GENERAL_ERROR),
        '-1043': (AUTHENTICATION, GENERAL_ERROR),
        '-1044': (AUTHENTICATION, GENERAL_ERROR),
        '-1045': (INVALID_ORDER, TRADE_ERROR),
        '-1046': (INVALID_ORDER, TRADE_ERROR),
        '-1047': (AUTHENTICATION, GENERAL_ERROR),
        '-1049': (AUTHENTICATION, GENERAL_ERROR),
        '-1050': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1051': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1052': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1053': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1055': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1056': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1057': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1058': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1115': (INVALID_ORDER, TRADE_ERROR),
        '-1116': (INVALID_ORDER, TRADE_ERROR),
        '-1117': (INVALID_ORDER, TRADE_ERROR),
        '-1121': (BAD_SYMBOL, GENERAL_ERROR),
        '-1128': (INVALID_ORDER, TRADE_ERROR),
        '-1135': (INVALID_ORDER, TRADE_ERROR),
        '-1140': (INVALID_ORDER, TRADE_ERROR),
        '-1141': (INVALID_ORDER, TRADE_ERROR),
        '-1142': (INVALID_ORDER, TRADE_ERROR),
        '-1150': (INVALID_ORDER, TRADE_ERROR),
        '-1160': (INVALID_ORDER, TRADE_ERROR),
        '-1170': (INVALID_ORDER, TRADE_ERROR),
        '-1171': (INVALID_ORDER, TRADE_ERROR),
        '-1180': (INVALID_ORDER, TRADE_ERROR),
        '-1190': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2007': (BAD_SYMBOL, GENERAL_ERROR),
        '-2200': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-3006': (INVALID_ORDER, TRADE_ERROR),
        '-3007': (INVALID_ORDER, TRADE_ERROR),
        '-3200': (INVALID_ORDER, TRADE_ERROR),
        '-3235': (PERMISSION_DENIED, GENERAL_ERROR),
        '-3236': (PERMISSION_DENIED, GENERAL_ERROR),
        '-3313': (INVALID_ORDER, TRADE_ERROR),
        'amount not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'FAILED_ORDER_NOT_FOUND': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'INVALID_ARGUMENT': (INVALID_ORDER, TRADE_ERROR),
},
}

class WeexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required spot method is missing.
        # BaseSpot.REQUIRED_METHODS is the authoritative 31-method checklist.
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self._delays = {
            'get_bid_ask': 1,
            'get_orderbook': 1,
            'get_price': 1,
            'get_market_trades': 10,
            'get_my_trades': 10,
            'get_symbol_details': 10,
            'get_tickers': 10,
            'get_precision': 10000,
            'get_account_wallet': 100,
            'get_balance': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(
            {**config, "redis_index": self.redis_index})
        self.qtyPrecisions = {}
        self.session_unauth = WeexSpotApi(
            '', '', self.timeout, scraping=self.scraping,
            save_header=self.save_header)
        self.session_auth = WeexSpotApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        """Decode a v3 spot response.

        v3 has no single envelope. Three shapes reach this function:

        * ``{"code": -1142, "msg": "..."}`` — errors. ``code`` is ALWAYS a
          negative int on spot (there is no string-coded legacy here).
        * ``{"error": "..."}`` — a transport failure from the API layer.
        * a bare payload — depth, ``exchangeInfo``, the ``{symbol, price}``
          object from ``/ticker/price``, a single order object, an array of
          tickers. None of these carry a ``code``, so there is nothing that
          can have gone wrong.

        The batch routes answer ``{"orderList": [...]}`` where each element
        carries its own ``errorCode``/``errorMsg``, so those are inspected
        element-by-element rather than trusting the envelope.
        """
        if isinstance(json, list):
            # An array of per-order results. Any single failure fails the batch.
            flags = [item.get("errorCode") or item.get("errorMsg") for item in json
                     if isinstance(item, dict)
                     and ("errorCode" in item or "errorMsg" in item)]
            if flags:
                return not any(f for f in flags)
            return True
        if not isinstance(json, dict):
            return False
        if "error" in json:
            return False
        order_list = json.get("orderList")
        if isinstance(order_list, list):
            return not any(isinstance(item, dict)
                           and (item.get("errorCode") or item.get("errorMsg"))
                           for item in order_list)
        # The sentinels are dicts with no ``code``, so without this they fall
        # through to the "no envelope at all" branch below and read as
        # SUCCESS — which quietly disarms every ``if not self.is_success(x)``
        # guard in this SDK, including the one that stops
        # open_*_skip_existing from placing a duplicate order when the
        # preceding get_open_orders failed.
        if json is self.error_message or json is self.skip_message:
            return False
        code = json.get("code")
        if code is None:
            # No envelope at all — the payload is the answer.
            return True
        return str(code) in ("0", "200")

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             err = str(error).lower()
#             if "insufficient" in err or "balance not enough" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders', 'cancel_all_orders'):
#             err = str(error).lower()
#             if "not exist" in err or "not found" in err or "already filled" in err:
#                 return self.skip_message
#         # v3-specific permanent rejections. These come back as an HTTP 200 with
#         # a negative ``code``, so without an explicit skip they cost a 30-60s
#         # sleep on every retry loop and can never succeed. Matched on the
#         # documented WEEX messages:
#         #   -1121 INVALID_SYMBOL      -1058 NO_PERMISSION_TRADE_PAIR
#         #   -1060 API_KEY_SYMBOL_NOT_BOUND  -1115 INVALID_TIME_IN_FORCE
#         #   -1116 INVALID_ORDER_TYPE   -1121 INVALID_SIDE-adjacent symbol errors
#         #   -1160 DECIMAL_PRECISION_ERROR    -2200 SPOT_ORDER_NOT_EXIST
#         # ``-1142 Parameter 'x' is invalid`` is deliberately NOT matched here:
#         # the message names whichever field failed (``interval``, ``limit``,
#         # ``symbol``), and one token would mis-skip the others. Those are
#         # caught structurally instead — an unsupported interval never leaves
#         # the SDK (``_TIMEFRAME_MAP``) and a bad depth is snapped to 15/200 by
#         # ``_depth_limit`` before the request is built.
#         err = str(error).lower()
#         permanent = (
#             "invalid symbol",
#             "symbol does not exist",
#             "no_permission_trade_pair",
#             "the trading pair is not supported",
#             "not bound to the trading pair",
#             "invalid timeinforce",
#             "invalid_time_in_force",
#             "invalid order type",
#             "invalid_order_type",
#             "decimal precision error",
#             "order does not exist",
#             "quantity cannot exceed",
#             "insufficient balance",
#         )
#         if any(token in err for token in permanent):
#             return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Normalise a canonical symbol to the form v3 expects.

        v3 uses plain uppercase ``BTCUSDT`` on every route, so this is just
        case/separator cleanup via the shared ``clean_symbol``.

        Falsy input passes straight through (``None`` stays ``None``) so
        callers that use ``symbol=None`` to mean "all symbols" keep working.
        """
        if not symbol:
            return symbol
        return self.clean_symbol(symbol)

    # ── response unwrapping ────────────────────────────────────────────────

    def _order_list(self, response):
        """Extract the order list from a v3 order response.

        ``/api/v3/openOrders`` and ``/api/v3/allOrders`` answer with a
        top-level array. ``GET /api/v3/order`` answers with a single bare
        object, so it is wrapped into a one-element list to keep the call
        sites uniform.
        """
        if isinstance(response, list):
            return response
        if not isinstance(response, dict):
            return []
        order_list = response.get("orderList")
        if isinstance(order_list, list):
            return order_list
        data = response.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("list", "orders", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
            return [data]
        # A bare order object has orderId/status but no data wrapper.
        if response.get("orderId") is not None:
            return [response]
        return []

    def _order_status(self, order):
        """WEEX reports ``status`` as a string enum (NEW/FILLED/CANCELED/...)."""
        if not isinstance(order, dict):
            return ""
        return str(order.get("status") or order.get("state") or "").upper()

    def _first_record(self, response, symbol=None):
        """Pick one object out of a list-shaped response.

        The single-symbol ticker routes (``/ticker/price``,
        ``/ticker/bookTicker``, ``/ticker/24hr``) answer with a **bare object**
        when ``symbol`` is supplied and an array otherwise — verified live
        both ways. The old SDK assumed the array form everywhere, so
        ``get_price`` returned 0 and ``get_bid_ask`` returned ``(0, 0)`` on
        every call. Handle both shapes, and match on symbol when a list comes
        back anyway.
        """
        if isinstance(response, dict):
            return response
        if not isinstance(response, list):
            return None
        if not response:
            return None
        if symbol:
            wanted = self.clean_symbol(symbol)
            for item in response:
                if isinstance(item, dict) and self.clean_symbol(item.get("symbol")) == wanted:
                    return item
        first = response[0]
        return first if isinstance(first, dict) else None

    # ── cache helpers ─────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Build a WEEX-legal client order id.

        v3 caps ``newClientOrderId`` at 40 characters and rejects special
        characters (-1180), so the generated id is sanitised AND truncated.
        """
        random_suffix = str(common.random_digits(10))
        if is_custom:
            raw = f"{name_strategy}{random_suffix}"
        else:
            raw = f"{self.clean_symbol(symbol or '')}{random_suffix}"
        cleaned = _CLIENT_OID_BAD.sub("", raw)[:_CLIENT_OID_MAX]
        # A caller whose sanitising empties the string still needs a usable id.
        return cleaned or f"L{random_suffix}"[:_CLIENT_OID_MAX]

    # ── market data ────────────────────────────────────────────────────────

    def get_bid_ask(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {"symbol": self.reformat_symbol(symbol)}
            response = self.session_unauth.get_book_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            # /ticker/bookTicker?symbol=X answers a BARE object, not a list.
            best = self._first_record(response, symbol) or {}
            bid = float(best.get("bidPrice", 0) or 0)
            ask = float(best.get("askPrice", 0) or 0)
            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=15, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"symbol": self.reformat_symbol(symbol),
                      "limit": _depth_limit(limit)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=15):
        """Depth as ``{"bids": [[price, size], ...], "asks": [...]}``.

        The wire ``limit`` is snapped to 15 or 200 (the only two values v3
        accepts); the requested depth is applied by truncating the sorted
        result, so a caller asking for 20 levels out of a 200-level book
        still gets exactly 20 back.
        """
        try:
            params = {"symbol": self.reformat_symbol(symbol),
                      "limit": _depth_limit(limit)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response) or not isinstance(response, dict):
                return self.error_message
            raw_bids = response.get("bids") or []
            raw_asks = response.get("asks") or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                v = cache_dict["value"]
                if (v.get("bid") == "" or v.get("ask") == ""
                        or float(v["bid"]) >= float(v["ask"])):
                    return 0
                return float(v["ask"]) if is_ask else float(v["bid"])
        try:
            params = {"symbol": self.reformat_symbol(symbol)}
            response = self.session_unauth.get_price_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            # /ticker/price?symbol=X answers ``{"symbol": ..., "price": ...}``
            # — a bare object. The old SDK fed it to ``_order_list``, which
            # only knows lists, so every price came back 0.
            row = self._first_record(response, symbol) or {}
            price = float(row.get("price", 0) or 0)
            if price <= 0:
                # /ticker/price has no bid/ask; fall back to the orderbook
                # so get_price is useful even when only depth is cached.
                bid, ask = self.get_bid_ask(symbol)
                if bid <= 0 or ask <= 0:
                    return 0
                return ask if is_ask else bid
            # Deliberately NOT cached: /ticker/price carries no spread, so
            # the only pair available here is ``{bid: price, ask: price}``.
            # BEST_PRICE is a shared slot and every reader — get_price above
            # and get_bid_ask — rejects an entry where ``bid >= ask`` as a
            # locked book, so writing a degenerate pair here would make both
            # of them return 0 / (0, 0) for the whole 30 s TTL after a single
            # live get_price. Only a real spread may occupy that slot.
            return price
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"symbol": self.reformat_symbol(symbol),
                      "limit": _clamp(limit, 1, _TRADES_MAX_LIMIT)}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize recent public trades to unified format.

        v3 ``/market/trades`` returns ``{id, price, qty, quoteQty, time,
        isBuyerMaker, isBestMatch}`` — the maker flag is an explicit boolean
        here, so no side-string fallback is needed.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = response if isinstance(response, list) else self._order_list(response)
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                if not isinstance(trade, dict):
                    continue
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and "isBuyerMaker" in trade:
                        is_buyer_maker = bool(trade["isBuyerMaker"])
                    ts = int(trade.get("time") or trade.get("timestamp") or 0)
                    if 0 < ts < 10 ** 12:
                        ts *= 1000
                    normalized.append({
                        "price": float(trade.get("price", 0) or 0),
                        "quantity": float(trade.get("qty",
                                          trade.get("quantity",
                                                    trade.get("size", 0))) or 0),
                        "timestamp": ts,
                        "is_buyer_maker": is_buyer_maker
                            if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    # ── klines ─────────────────────────────────────────────────────────────

    def _kline_rows(self, symbol, timeframe, start_time, end_time, limit):
        """Fetch raw kline rows, honouring the time window when there is one.

        v3 splits this across two routes and that split is the whole reason
        this helper exists:

        * ``/market/klines`` — accepts NO ``startTime``/``endTime`` at all, and
          validates ``limit`` (1-1000) and then IGNORES it, always answering
          the same 301 rows. The old SDK passed start/end/limit here, so every
          "windowed" read silently returned recent bars.
        * ``/market/historyKlines`` — the only route with a time window. It
          caps at 100 rows per page, and has two rules the docs get wrong:
            - ``startTime`` and ``endTime`` must be sent TOGETHER. Either one
              alone is -1128, even though both are documented as optional, so
              a half-specified window is completed here rather than shipped.
            - ``endTime`` must not be in the future (-1142), so a caller
              passing "from here to whenever" gets clamped to now.

        **Both routes answer NEWEST-FIRST on spot** — verified live against
        BTCUSDT on ``/market/klines`` (301 rows, first ts 1791702000000, last
        ts 1790622000000) and ``/market/historyKlines``. That is the opposite
        of the futures box, where ``/market/klines`` answers oldest-first. The
        old SDK sorted on the normalize path so the bug was invisible there,
        but ``get_klines`` handed callers a descending list. Both paths are
        sorted ascending here.

        With no window, one cheap ``klines`` call serves up to 1000 recent
        bars. With a window, ``historyKlines`` is paged backwards from
        ``endTime`` in 100-bar pages until we have ``limit`` rows or run past
        ``startTime``. Records are deduped by open time and sorted ascending.
        """
        if timeframe not in _TIMEFRAME_MAP:
            return self.error_message
        native_tf = _TIMEFRAME_MAP[timeframe]
        re_symbol = self.reformat_symbol(symbol)
        want = _clamp(limit, 1, _KLINES_MAX_LIMIT)
        start_ms = self._to_ms(start_time)
        end_ms = self._to_ms(end_time)

        if start_ms is None and end_ms is None:
            response = self.session_unauth.get_kline({
                "symbol": re_symbol,
                "interval": native_tf,
                "limit": min(want, _KLINES_MAX_LIMIT),
            })
            if not self.is_success(response):
                return self.error_message
            rows = [bar for bar in (response if isinstance(response, list) else [])
                    if isinstance(bar, (list, tuple)) and bar]
            # Two things the route does that have to be undone here, both
            # live-verified on BTCUSDT:
            #   * it IGNORES ``limit`` — every value from 2 to 1000 answers the
            #     same 301 rows, so a caller asking for 10 bars got 301;
            #   * it answers NEWEST-FIRST, the opposite of the futures box.
            # Sort ascending and keep the last ``want`` so both windowed and
            # un-windowed callers get the same shape: oldest first, at most
            # ``want`` bars, ending at the present.
            try:
                rows.sort(key=lambda b: int(b[0]))
            except (TypeError, ValueError):
                # Unsorted, and the route answers NEWEST-FIRST — so the
                # newest ``want`` are the FIRST ones, not the last.
                return rows[:want]
            return rows[-want:]

        # historyKlines rejects a half-specified window, so complete it. The
        # step size lets an endTime-only request imply a startTime that covers
        # the bars actually asked for.
        #
        # Order matters: the future endTime has to be clamped BEFORE the implied
        # startTime is derived from it. Clamping afterwards leaves a caller who
        # says "from here to whenever" with a startTime in the year 2100 and an
        # endTime of now — an inverted window that drops the request entirely
        # instead of answering with the last ``limit`` bars.
        now_ms = int(time.time() * 1000)
        if end_ms is None:
            end_ms = now_ms
        else:
            end_ms = min(end_ms, now_ms)
        if start_ms is None:
            start_ms = end_ms - want * _STEP_MS[native_tf]
        if start_ms >= end_ms:
            return []

        collected = {}
        cursor = end_ms
        while len(collected) < want:
            page_size = min(want - len(collected), _HISTORY_KLINES_MAX_LIMIT)
            response = self.session_unauth.get_history_klines({
                "symbol": re_symbol,
                "interval": native_tf,
                "startTime": start_ms,
                "endTime": cursor,
                "limit": page_size,
            })
            if not self.is_success(response):
                if not collected:
                    return self.error_message
                break
            page = response if isinstance(response, list) else []
            fresh = 0
            oldest = None
            for bar in page:
                if not isinstance(bar, (list, tuple)) or not bar:
                    continue
                try:
                    open_ms = int(bar[0])
                except (TypeError, ValueError):
                    continue
                if open_ms in collected:
                    continue
                collected[open_ms] = bar
                fresh += 1
                if oldest is None or open_ms < oldest:
                    oldest = open_ms
            # A short page, or one that added nothing new, means the venue has
            # no more bars before ``cursor`` — paging further would spin.
            if fresh == 0 or len(page) < page_size:
                break
            cursor = oldest - 1

        rows = [collected[k] for k in sorted(collected)]
        # historyKlines can hand back bars outside the requested window when
        # the window is narrower than a page; enforce it here.
        rows = [b for b in rows if start_ms <= int(b[0]) <= end_ms]
        return rows[-want:]

    @staticmethod
    def _normalize_kline_rows(candles):
        """Map v3 kline arrays to ``[ts, o, h, l, c, v, qv, trades]``.

        v3 returns 11 fields:
          [ts_ms, open, high, low, close, volume, close_time, quote_volume,
           trades, taker_buy_volume, taker_buy_quote_volume]
        """
        normalized = []
        for c in candles or []:
            if isinstance(c, dict):
                try:
                    normalized.append([
                        int(c.get("time", 0)),
                        float(c.get("open", 0)),
                        float(c.get("high", 0)),
                        float(c.get("low", 0)),
                        float(c.get("close", 0)),
                        float(c.get("volume", 0)),
                        float(c.get("quoteVolume", c.get("amount", 0))),
                        int(c.get("trades", 0)),
                    ])
                except (TypeError, ValueError):
                    continue
                continue
            if isinstance(c, (list, tuple)) and len(c) >= 5:
                try:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    low = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                    qv = float(c[7]) if len(c) > 7 else 0.0
                    n = int(c[8]) if len(c) > 8 else 0
                except (TypeError, ValueError):
                    continue
                if 0 < ts < 10 ** 12:
                    ts *= 1000
                normalized.append([ts, o, h, low, cl, v, qv, n])
        return sorted(normalized, key=lambda x: x[0])

    def get_klines(self, symbol, timeframe='1m', start_time=None,
                   end_time=None, limit=200):
        try:
            rows = self._kline_rows(symbol, timeframe, start_time, end_time, limit)
            if rows is self.error_message or rows == self.error_message:
                return self.error_message
            return rows
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """Normalize klines to ``[ts,o,h,l,c,v,qv,trades]`` ascending.

        ``timeframe`` outside v3's twelve-value enum returns ``error_message``
        rather than being shipped and rejected with -1142. ``start_time`` /
        ``end_time`` are honoured via ``historyKlines`` (see ``_kline_rows``);
        with neither set, a single ``/market/klines`` call serves up to 1000
        recent bars.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            rows = self._kline_rows(symbol, timeframe, start_time, end_time, limit)
            if rows is self.error_message or rows == self.error_message:
                return self.error_message
            return self._normalize_kline_rows(rows)
        except Exception as e:
            return self.log_error(e)

    # ── symbol metadata ────────────────────────────────────────────────────

    def get_tickers(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            # No symbol -> array of every pair (live: 1820 rows).
            response = self.session_unauth.get_ticker({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All 24h tickers in the unified schema (empty list on error)."""
        try:
            raw = self.get_tickers(delay)
            records = unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # v3 keys: symbol/lastPrice/openPrice/highPrice/lowPrice/
                # bidPrice/askPrice/volume/quoteVolume/priceChange/
                # priceChangePercent — all covered by the default key tuples.
                rec = normalize_ticker_record(r)
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """Full symbol list from ``/api/v3/exchangeInfo``.

        Returns the raw ``{timezone, serverTime, rateLimits, symbols}`` — the
        only route on WEEX spot that publishes step sizes, so it backs both
        ``get_precision`` and ``load_symbols``.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_unauth.get_exchange_info({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Canonical spot precision struct, keyed by unified symbol (BTCUSDT).

        **Precision lives on FLAT fields here, not in a Binance-style
        ``filters`` array.** Live-checked: 0 of 3536 symbols carry a
        ``filters`` key. The old SDK iterated ``info['filters']`` for
        PRICE_FILTER/LOT_SIZE, so ``tickSize``/``stepSize`` both came back 0
        and it fell through to ``baseAssetPrecision`` / ``quotePrecision``.

        That fallback is also wrong: ``baseAssetPrecision`` disagrees with the
        real ``stepSize`` on 2128 of the 2142 tradeable pairs — WEEX reports 8
        for nearly everything regardless of the actual grid. Verified against
        the trade tape: every one of the last 200 CHILLGUYUSDT prints is a
        multiple of ``stepSize=0.1`` and NONE is on the 1e-8 grid that
        ``baseAssetPrecision=8`` implies. So the step strings are the source of
        truth and the decimal counts are derived from them.

        Live-verified field mapping:
          - ``tickSize`` / ``stepSize`` — string steps in quote / base units
          - ``minTradeAmount`` / ``maxTradeAmount`` — base-asset qty bounds
            (``minTradeAmount`` arrives as a NUMBER, not a string)
          - ``buyLimitPriceRatio`` / ``sellLimitPriceRatio`` — the real price
            bound (a band around the mark). There is no notional floor
            anywhere in ``exchangeInfo``, so ``mintradeAmount`` is priced off
            the live bid: ``minTradeAmount * bid``.
          - ``status`` TRADING and ``enableTrade`` are BOTH required — 1169
            pairs are ``HALT`` with ``enableTrade: false``.

        ``symbol=None`` returns every pair; a single symbol returns just that
        entry, falling back to the cached PRECISIONS record when the symbol
        list has no match. Unknown symbols return ``{}``. ``delay`` is the
        freshness window for the symbol list.
        """
        def _process_symbol_info(info, ticker):
            tick_size = str(info.get("tickSize") or "0")
            step_size = str(info.get("stepSize") or "0")
            min_qty = float(info.get("minTradeAmount") or 0)
            max_qty = float(info.get("maxTradeAmount") or 0) or None
            price_prec = common.decimals_from_step(tick_size) if float(tick_size) > 0 else 0
            qty_prec = common.decimals_from_step(step_size) if float(step_size) > 0 else 0
            # WEEX publishes NO notional floor — ``minTradeAmount`` is stated in
            # base-asset qty only — so the quote-side minimum is derived from
            # the live bid, as on every other SDK that has no notional field.
            bid = float((ticker or {}).get("bidPrice", 0) or 0)
            min_notional = round(min_qty * bid, 8) if bid > 0 else 0.0
            return {
                "pricePrecision": price_prec,
                "qtyPrecision": qty_prec,
                "minStepPrice": float(tick_size) if float(tick_size) > 0 else 0.0,
                "minStepQty": float(step_size) if float(step_size) > 0 else 0.0,
                "sizeMultiplier": float(step_size) if float(step_size) > 0 else 0.0,
                "tickSize": float(tick_size) if float(tick_size) > 0 else 0.0,
                "mintradeAmount": min_notional,
                "mintradingQty": min_qty,
                "mintradeUSDT": min_notional,
                "maxtradingQty": max_qty,
                "priceLimitRatio": float(info.get("buyLimitPriceRatio", 0) or 0) or None,
                "marketOpenLimitSize": float(info.get("marketBuyLimitSize", 0) or 0) or None,
                "makerFeeRate": float(info.get("apiMakerFeeRate",
                                              info.get("makerFeeRate", 0)) or 0) or None,
                "takerFeeRate": float(info.get("apiTakerFeeRate",
                                              info.get("takerFeeRate", 0)) or 0) or None,
                "allowTradingAPI": bool(info.get("enableTrade", True)),
                "base": info.get("baseAsset"),
                "quote": info.get("quoteAsset"),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get("symbol")
                key = self.clean_symbol(native) if native else ""
                if not key:
                    continue
                # ``enableTrade`` is the real gate: 1169 pairs are HALT with
                # trading disabled, and a precision entry for them invites an
                # order that cannot be placed.
                if not info.get("enableTrade", True):
                    continue
                if info.get("status") and info["status"] != "TRADING":
                    continue
                try:
                    yield key, native, _process_symbol_info(info, ticker_lookup.get(native))
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get("symbols") or []
        if not isinstance(items, list):
            return config

        ticker_lookup = {}
        tickers = self.get_tickers(9999)
        if self.is_success(tickers):
            for t in (tickers if isinstance(tickers, list) else []):
                if isinstance(t, dict) and t.get("symbol"):
                    ticker_lookup[t["symbol"]] = t

        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config

        wanted = self.clean_symbol(symbol)
        for key, _native, entry in _entries():
            if key == wanted:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict["value"]
        return config

    def get_currencies(self, delay=-1):
        """All coins with their deposit/withdraw switches.

        ``/api/v3/coins`` is metadata only — no balances (those live on
        ``/api/v3/account``).
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_unauth.get_currencies({})
            if not self.is_success(response):
                raise Exception(response)
            coins = response if isinstance(response, list) else self._order_list(response)
            result = {}
            for coin in coins:
                if not isinstance(coin, dict):
                    continue
                name = coin.get("coin") or coin.get("coinName")
                if not name:
                    continue
                result[str(name).upper()] = {
                    "depositAllEnable": bool(coin.get("depositAllEnable", False)),
                    "withdrawAllEnable": bool(coin.get("withdrawAllEnable", False)),
                    "networkList": coin.get("networkList") or [],
                }
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES, self._cache_key(), "",
                result, 9999)
            return result
        except Exception as e:
            return self.log_error(e) or {}

    # ── account ────────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        """Per-asset balance breakdown keyed by coin name.

        ``GET /api/v3/account`` answers ``{canTrade, canWithdraw,
        canDeposit, permissions, balances: [{asset, free, locked}], uid}``.
        ``locked`` is aliased to ``frozen`` so it matches every other SDK.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_auth.get_account({})
            if not self.is_success(response) or not isinstance(response, dict):
                return {}
            rows = response.get("balances") or []
            assets = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                coin = row.get("asset") or row.get("coinName") or row.get("ccy")
                if not coin:
                    continue
                assets[str(coin).upper()] = {
                    "free": float(row.get("free") or 0),
                    "frozen": float(row.get("locked") or 0),
                    "equity": float(row.get("equity", 0) or 0) or None,
                }
            self.redis_cache.save_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                assets, 100)
            return assets
        except Exception as e:
            return self.log_error(e) or {}

    def get_balance(self, token=None):
        """Single-token balance as ``(total, available)``.

        ``token`` is normalised to upper-case to match the asset keys in
        ``get_account_wallet``.
        """
        wallet = self.get_account_wallet()
        if not wallet:
            return 0, 0
        if token is None:
            token = next(iter(wallet), None)
        if token is None:
            return 0, 0
        entry = wallet.get(token.upper()) or {}
        free = float(entry.get("free", 0) or 0)
        frozen = float(entry.get("frozen", 0) or 0)
        return free + frozen, free

    def total_assets(self, skip_token=None):
        """Return ``(total_usd, usdt_free, assets_dict)``.

        WEEX spot's tickers carry ``lastPrice`` per symbol but no stable USDT
        valuation endpoint. We use the USDT-quoted price for each asset when
        available; non-USDT assets are skipped from the USD total rather than
        guessing at a value.
        """
        try:
            wallet = self.get_account_wallet()
            if not wallet:
                return 0, 0, {}
            assets = {}
            total_usd = 0.0
            usdt_free = float(wallet.get("USDT", {}).get("free", 0) or 0)
            symbols = self.get_tickers(9999)
            sym_to_price = {}
            for t in (symbols if isinstance(symbols, list) else []):
                if not isinstance(t, dict):
                    continue
                sym = t.get("symbol", "")
                last = float(t.get("lastPrice", 0) or 0)
                if sym and last > 0:
                    sym_to_price[sym] = last
            skip = {t.upper() for t in (skip_token or ["USDT"])}
            for coin, entry in wallet.items():
                cu = coin.upper()
                free = float(entry.get("free", 0) or 0)
                frozen = float(entry.get("frozen", 0) or 0)
                if cu == "USDT":
                    total_usd += free + frozen
                else:
                    # try USDT pairs first (BTCUSDT, ETHUSDT, ...)
                    price = sym_to_price.get(f"{cu}USDT")
                    if price is None and cu.endswith("USDT"):
                        # token whose base asset is itself USDT-quoted
                        # (e.g. WIFUSDT) - try WIF/USDT directly
                        base = cu[:-4]
                        price = sym_to_price.get(f"{base}USDT")
                    if price is not None:
                        total_usd += (free + frozen) * price
                if cu not in skip:
                    assets[cu] = [round(total_usd, 6), free, frozen]
            return round(total_usd, 6), usdt_free, assets
        except Exception as e:
            self.log_error(e)
            return 0, 0, {}

    # ── orders ─────────────────────────────────────────────────────────────

    def _client_oid(self, symbol, orderType, clientOid):
        """Build a WEEX-legal ``newClientOrderId`` when the caller gave none."""
        if clientOid:
            cleaned = _CLIENT_OID_BAD.sub("", str(clientOid))[:_CLIENT_OID_MAX]
            return cleaned or f"L{common.random_digits(10)}"[:_CLIENT_OID_MAX]
        prefix = "MARKET" if str(orderType).lower() == "market" else "LIMIT"
        stamp = str(common.random_digits(10))
        raw = prefix + self.clean_symbol(symbol or "") + stamp
        return raw[:_CLIENT_OID_MAX]

    def place_order(self, symbol, size, price, side, force='GTC',
                    orderType='limit', clientOid=None, **kwargs):
        """Place a spot order.

        v3 renamed three fields this used to send:

        * ``side`` and ``type`` are **UPPERCASE** enums (``BUY``/``SELL``,
          ``LIMIT``/``MARKET``). The lowercase spelling is -1117/-1116.
        * The client-order-id key is ``newClientOrderId``, not
          ``clientOrderId``. The RESPONSE still calls it ``clientOrderId``, so
          the asymmetry is the venue's, not a mistake here.
        * ``timeInForce`` is sent for LIMIT only — v3 documents it as
          conditional, and pairing it with ``type=MARKET`` is an invalid
          parameter combination (-1128).

        ``**kwargs`` remains a raw escape hatch — real v3 field names pass
        through untouched.
        """
        try:
            side = str(side).upper()
            if side not in ("BUY", "SELL"):
                raise Exception(f"Invalid side: {side}")
            is_limit = str(orderType).lower() != "market"
            params = {
                "symbol": self.reformat_symbol(symbol),
                "side": side,
                "type": "LIMIT" if is_limit else "MARKET",
                "quantity": common.float_to_str(size),
                "newClientOrderId": self._client_oid(symbol, orderType, clientOid),
            }
            if is_limit:
                params["price"] = common.float_to_str(price)
                params["timeInForce"] = _FORCE_MAP.get(str(force).lower(), "GTC")
            params.update({k: v for k, v in kwargs.items() if v is not None})
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, orders):
        """Batch place. ``orders`` is a list of single-order payloads.

        v3 takes ``{symbol, orderList: [...]}`` — the array key is
        ``orderList`` and ``symbol`` is a TOP-LEVEL sibling of it, not a field
        inside each element. The old SDK sent ``{'orders': orders}``, which
        answers -1140 "orderList must not be empty" on every call.

        Each element accepts the same fields as ``place_order`` minus
        ``symbol``, and is normalised the same way — lowercase ``side``/``type``
        upcased, ``timeInForce`` dropped for MARKET, and a legal
        ``newClientOrderId`` either passed through (under either spelling) or
        generated. The response is ``{orderList: [{orderId, clientOrderId,
        transactTime, errorCode?, errorMsg?}]}`` — a PER-ORDER verdict, so
        ``is_success`` fails the whole batch if any element carries an error.
        """
        try:
            if not orders:
                raise Exception("Null order list")
            order_list = []
            symbol = None
            for order in orders:
                if not isinstance(order, dict):
                    raise Exception(f"Invalid order payload: {order}")
                element = dict(order)
                sym = element.pop("symbol", None)
                if sym and symbol is None:
                    symbol = sym
                element["side"] = str(element.get("side", "")).upper()
                if "type" in element:
                    element["type"] = str(element["type"]).upper()
                # timeInForce is conditional on a LIMIT order; sending it
                # alongside MARKET is -1128.
                is_limit = str(element.get("type", "LIMIT")).upper() != "MARKET"
                if not is_limit:
                    element.pop("timeInForce", None)
                elif "timeInForce" in element:
                    element["timeInForce"] = _FORCE_MAP.get(
                        str(element["timeInForce"]).lower(),
                        str(element["timeInForce"]).upper())
                # Each element is normalised exactly like ``place_order``: the
                # caller may use either spelling, and a missing id is generated
                # so every element comes back with a clientOrderId the bot can
                # correlate. ``clientOrderId`` is popped, never forwarded —
                # v3 only accepts ``newClientOrderId`` on the way in.
                element["newClientOrderId"] = self._client_oid(
                    symbol or sym, element.get("type"),
                    element.pop("clientOrderId", None)
                    or element.get("newClientOrderId"))
                order_list.append({k: v for k, v in element.items() if v is not None})
            if not symbol:
                raise Exception("Batch order requires a symbol")
            response = self.session_auth.batch_order(
                {"symbol": self.reformat_symbol(symbol), "orderList": order_list})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0 and (orderId or clientOid):
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(orderId or clientOid))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {}
            if orderId is not None:
                params["orderId"] = str(orderId)
            elif clientOid is not None:
                # v3 renamed the client-id lookup key; ``clientOrderId`` is
                # -1142 on GET /api/v3/order.
                params["origClientOrderId"] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.ORDER_DETAIL, self._cache_key(),
                        self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(),
                self._user_key(symbol or ""))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.OPEN_ORDER, self._cache_key(),
                        self._user_key(symbol or ""), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, start_time=None, end_time=None,
                           limit=100, delay=-1):
        """Order history via ``GET /api/v3/allOrders``.

        ``symbol`` is REQUIRED by the route (-1141 without it). With no
        ``start_time``/``end_time`` the venue answers the last 7 days; the
        span may not exceed 90 days and only the last year is queryable
        (-1170). ``limit`` maxes at 200.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER, self._cache_key(),
                self._user_key(symbol or ""))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"limit": _clamp(limit, 1, _ORDERS_MAX_LIMIT)}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms
            response = self.session_auth.get_all_orders(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.ALL_ORDER, self._cache_key(),
                        self._user_key(symbol or ""), response, 100)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, start_time=None, end_time=None,
                      limit=100, delay=-1):
        """Account fills via ``GET /api/v3/myTrades``.

        ``symbol`` is required by the route. Same window rules as
        ``get_history_orders`` (7-day default, 90-day span, 1-year history);
        ``limit`` maxes at 200.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES, self._cache_key(),
                self._user_key(symbol or ""))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"limit": _clamp(limit, 1, _ORDERS_MAX_LIMIT)}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms
            response = self.session_auth.get_my_trades(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.MY_TRADES, self._cache_key(),
                        self._user_key(symbol or ""), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── cancellation ───────────────────────────────────────────────────────

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {}
            if orderId is not None:
                params["orderId"] = str(orderId)
            else:
                # v3 renamed the cancel-by-client-id key; ``clientOrderId`` is
                # -1142 on DELETE /api/v3/order.
                params["origClientOrderId"] = str(clientOid)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel a batch of orders on one symbol.

        v3's batch route is ``DELETE /api/v3/order/batch`` and its ids are
        **ARRAYS** (``orderIds`` / ``origClientOrderIds``). The old SDK
        comma-joined them into a string and posted to ``DELETE
        /api/v3/openOrders``, which is a different route with different
        semantics — it cancels by symbol, not by id.

        The response is ``{orderList: [{orderId, status, errorMsg?}]}``, a
        per-order verdict, so an order that was already filled reports its own
        error without failing the rest.
        """
        try:
            order_ids = [str(i) for i in (orderId or []) if i is not None]
            client_oids = [str(i) for i in (clientOid or []) if i is not None]
            if not order_ids and not client_oids:
                raise Exception("Null Id and Oid")
            params = {}
            if order_ids:
                params["orderIds"] = order_ids
            if client_oids:
                params["origClientOrderIds"] = client_oids
            response = self.session_auth.cancel_batch_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbol):
        """Cancel every open order on ONE symbol.

        v3's ``DELETE /api/v3/openOrders`` requires ``symbol`` (-1141 without
        it) — this is a cancel-by-symbol route, NOT the account-wide one the
        futures side offers. There is no symbol-less equivalent on spot.
        """
        try:
            if not symbol:
                raise Exception("Symbol is required for cancel-all on WEEX spot")
            response = self.session_auth.cancel_all_open_orders(
                {"symbol": self.reformat_symbol(symbol)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders=None):
        """Cancel open orders on one side.

        Filters orders by symbol + side, drops the first matching order at
        ``skip_price`` (used to keep one ref-price pin around), skips orders
        whose ``clientOrderId`` contains ``skip_text_id`` (when set), and
        cancels the rest. Batches are sized at 10 to match WEEX's batch-cancel
        quota.
        """
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in self._order_list(all_orders):
            if not isinstance(order, dict):
                continue
            if self.clean_symbol(order.get("symbol")) != re_symbol:
                continue
            if str(order.get("side", "")).upper() != str(side).upper():
                continue
            if skip_text_id is not None:
                text = order.get("clientOrderId", "") or order.get("text", "")
                if skip_text_id in str(text):
                    continue
            price = float(order.get("price", 0) or 0)
            if price == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            order_id = order.get("orderId") or order.get("id") or order.get("uuid")
            if order_id is not None:
                orders_id.append(str(order_id))

        if orders_id:
            # WEEX's batch-cancel quota is 10 ids per call, so a longer open
            # list has to be walked in slices. Slicing the SAME first 10 on
            # every pass (as this used to) cancelled the head of the list and
            # silently left the tail open.
            cancel_status = self.error_message
            while orders_id and cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:10])
                orders_id = orders_id[10:]
                sleep(1)
        return self.skip_message

    # ── Open/close helpers ─────────────────────────────────────────────────

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision,
                                ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            # Precision applied BEFORE comparing with existing orders.
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for order in self._order_list(all_orders):
                if not isinstance(order, dict):
                    continue
                if self.clean_symbol(order.get("symbol")) != re_symbol:
                    continue
                if str(order.get("side", "")).upper() != "SELL":
                    continue
                if skip_text_id is not None:
                    text = order.get("clientOrderId", "") or order.get("text", "")
                    if skip_text_id in str(text):
                        continue
                if float(order.get("price", 0) or 0) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision,
                               bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(1)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for order in self._order_list(all_orders):
                if not isinstance(order, dict):
                    continue
                if self.clean_symbol(order.get("symbol")) != re_symbol:
                    continue
                if str(order.get("side", "")).upper() != "BUY":
                    continue
                if skip_text_id is not None:
                    text = order.get("clientOrderId", "") or order.get("text", "")
                    if skip_text_id in str(text):
                        continue
                if float(order.get("price", 0) or 0) == float(bid_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    # ── position polling ───────────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                record = self._first_record(order) or {}
                if self._order_status(record) in _FILLED_STATUSES \
                        or self._order_status(record) in _CANCELLED_STATUSES:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    @staticmethod
    def order_normalize(raw):
        """Normalize a WEEX v3 spot order to the unified dict.

        Input: a FLAT v3 order object (``{orderId, clientOrderId, price,
        origQty, executedQty, cummulativeQuoteQty, status, side, type,
        time, updateTime, isWorking}``) — that is what ``GET /api/v3/order``,
        ``/openOrders`` and ``/allOrders`` all return. A ``data``-wrapped
        payload is still accepted.

        Output: ``{orderId, avgPrice, status}``, or None if this is not an
        order record.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if isinstance(data, dict) and raw.get("orderId") is None:
            raw = data
        oid = raw.get("orderId") or raw.get("order_id")
        if oid is None:
            return None
        return {
            "orderId": oid,
            # Spot publishes no avgPrice; the executed average is
            # cummulativeQuoteQty / executedQty. Fall back to the limit price
            # for an untouched order, where the fill quantity is 0.
            "avgPrice": _avg_price(raw),
            "status": raw.get("status") or raw.get("state"),
        }

    def get_commission_rate(self, symbol=None):
        """Maker/taker fees. ``symbol`` is required by the route."""
        try:
            params = {}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            response = self.session_auth.get_commission_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bills(self, start_time=None, end_time=None, limit=100, page=None):
        """Spot account ledger (``POST /api/v3/account/bills``).

        ``limit`` maxes at 100. Each record carries ``coinName``,
        ``bizType``, ``deltaAmount``, ``afterAmount``, ``fees``, ``cTime``.
        """
        try:
            params = {"limit": _clamp(limit, 1, _HISTORY_KLINES_MAX_LIMIT)}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params["after"] = start_ms
            if end_ms:
                params["before"] = end_ms
            if page:
                params["page"] = page
            response = self.session_auth.get_bills(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

WeexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
