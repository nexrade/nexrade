import os
import random
import re
import time
import requests
from time import sleep
from typing import Any, Dict
from datetime import datetime

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.weex import WeexFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.normalize import normalize_ticker_record, unwrap_tickers_response
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# WEEX v3 symbols are plain uppercase ``BTCUSDT`` on every route. The
# ``cmt_<base>usdt`` form was a v2-only convention and is rejected by v3, so
# there is no prefix to add or strip anymore — ``reformat_symbol`` only has to
# normalise case and separators.
#
# The v2 service was withdrawn by the venue (every /capi/v2/... route answers
# {"code": "40018", "msg": "The v2 service has been discontinued."}), which is
# why this SDK now speaks v3 exclusively.

# v3 klines take an ENUM interval, not a free string. These nine are the whole
# list — 2h/6h/8h/3d/1M/3m all return -1142, so they are rejected here rather
# than shipped and turned into a silent error_message downstream.
_TIMEFRAME_MAP = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "4h": "4h", "12h": "12h", "1d": "1d", "1w": "1w",
}

# /market/depth accepts 15 or 200 and nothing in between (20/50/100 are -1142).
# Snap down to 15, up to 200 — a caller asking for 20 levels gets the 200-level
# book truncated to 20 rather than an outright rejection.
_DEPTH_LIMITS = (15, 200)

# Per-route kline page caps. /market/klines tops out at 1000; /market/historyKlines
# — the only route with a time window — tops out at 100 and costs 5 weight
# instead of 1.
_KLINES_MAX_LIMIT = 1000
_HISTORY_KLINES_MAX_LIMIT = 100

# Bar duration per interval, used to imply a missing startTime from an
# endTime-only request (historyKlines rejects a half-specified window).
_STEP_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}

# place_order ``force`` -> v3 ``timeInForce`` enum. Post-only is a VALUE on
# WEEX v3 (there is no separate postOnly flag), so it has to land here.
_FORCE_MAP = {
    "post_only": "POST_ONLY",
    "gtc": "GTC",
    "ioc": "IOC",
    "fok": "FOK",
}

# ``newClientOrderId`` must match ^[.A-Z:/a-z0-9_-]{1,36}$
_CLIENT_OID_MAX = 36
_CLIENT_OID_BAD = re.compile(r"[^0-9a-zA-Z_:/.-]")

# Order status sets. These are UPPERCASE because ``_order_status`` normalises
# with ``str(...).upper()`` — WEEX reports a string enum (NEW / PARTIALLY_FILLED
# / FILLED / CANCELED / ...). Lowercase entries here never match anything, which
# silently disables the terminal-state guards in ``modify_order``, the cancel
# polling loop and ``loop_order_limit``.
_OPEN_STATUSES = frozenset(("NEW", "LIVE", "PENDING", "PARTIALLY_FILLED"))
_FILLED_STATUSES = frozenset(("FILLED",))
_CANCELLED_STATUSES = frozenset(("CANCELED", "CANCELLED", "REJECTED", "EXPIRED",
                                  "PENDING_CANCEL", "UNTRIGGERED", "UNACTIVATED"))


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


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    'supports_hedge': 'true',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'exceeded': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than': (OPERATION_FAILED, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'position size is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'unknown': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class WeexFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        # BaseFuture.REQUIRED_METHODS is the authoritative 31-method checklist.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get("api_key")
        self.secret = config.get("secret")
        self.passphrase = config.get("passphrase")
        self.debug = config.get("debug", False)
        self.timeout = config.get("timeout", 10)
        self.logger = config.get("logger")
        self.proxies = config.get("proxies", {})
        self.scraping = config.get("scraping", requests)
        self.is_show_error = config.get("is_show_error", True)
        self.redis_index = config.get("redis_index", 0)
        self.save_header = config.get("save_header", False)
        self.error_waiting = config.get("error_waiting", self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get("handle_error", None) or self._default_handle_error
        self.create_symbol_details = config.get("create_symbol_details", False)
        self._delays = {
            "get_bid_ask": 1,
            "get_orderbook": 1,
            "get_price": 1,
            "get_market_trades": 10,
            "get_my_trades": 10,
            "get_symbol_details": 10,
            "get_tickers": 10,
            "get_precision": 10000,
            "get_account_wallet": 100,
            "get_balance": 100,
            "get_all_order": 100,
            "get_open_orders": 10,
            "get_order": 30,
            "get_history_orders": 100,
            "get_currencies": 1000,
        }
        self.delays = config.get("delays", None) or self._delays
        self.market_type = "FUTURE"
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(
            {**config, "redis_index": self.redis_index})
        self.qtyPrecisions = {}
        self.session_unauth = WeexFutureApi(
            "", "", self.timeout, scraping=self.scraping)
        self.session_auth = WeexFutureApi(
            self.api_key, self.secret, self.passphrase,
            self.timeout, proxies=self.proxies)
        if self.create_symbol_details:
            self.load_symbols()
        # WEEX v3 supports BOTH position modes: COMBINED (one-way net
        # position, the default) and SEPARATED (independent long/short legs),
        # switched per-symbol through POST /capi/v3/account/marginType. The
        # old v2 SDK hardcoded False because v2 had no positionSide anywhere;
        # v3 requires positionSide on EVERY order regardless of mode, so the
        # flag is now genuinely configurable rather than a constant. Default
        # stays False to match the venue default.
        self.is_hedge_mode = config.get("is_hedge_mode", False)

    def is_success(self, json):
        """Decode a v3 response.

        v3 has no single envelope. Three shapes exist and all three appear
        below the SDK in normal operation:

        * ``{"code": -1142, "msg": "..."}``  — errors (always a negative int
          here; the withdrawn v2 service used the STRING ``'40018'``).
        * ``{"orderId": ..., "success": true, "errorCode": "", ...}`` — the
          place/cancel/close routes, which report failure in ``success``
          rather than in ``code``.
        * a bare payload with neither key — ``/market/depth``, an order
          object from ``GET /capi/v3/order``, ``exchangeInfo``, and the
          ``{code: "200", msg: "success"}`` reply from marginType.

        So: an explicit ``success`` flag wins; otherwise a ``code`` decides;
        otherwise there is nothing that can have gone wrong and the payload is
        returned as-is.
        """
        if isinstance(json, list):
            # Batch place/cancel and closePositions answer with an array of
            # per-item results. Any single failure fails the batch; an array
            # of plain records (open orders, trades) has no ``success`` key
            # and passes through.
            flags = [item.get("success") for item in json
                     if isinstance(item, dict) and "success" in item]
            if flags:
                return all(str(f).lower() == "true" for f in flags)
            return True
        if not isinstance(json, dict):
            return False
        if "success" in json:
            return str(json.get("success")).lower() == "true"
        # The sentinels are dicts with no ``code``, so without this they fall
        # through to the "no envelope at all" branch below and read as
        # SUCCESS — which quietly disarms every ``if not self.is_success(x)``
        # guard in this SDK, including the read-back guard in modify_order
        # that stops a cancel-then-replace from losing the original's side.
        if json is self.error_message or json is self.skip_message:
            return False
        code = json.get("code")
        if code is None:
            # No envelope at all — the payload is the answer.
            return True
        # ``0`` is the generic success code; marginType/leverage acknowledge
        # with the STRING "200".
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
#         if func == "get_price":
#             return 0
#         elif func == "get_bid_ask":
#             return 0, 0
#         elif func == "get_balance":
#             return 0, 0
#         elif func == "place_order":
#             err = str(error).lower()
#             if "balance" in err and ("insufficient" in err or "not enough" in err):
#                 return self.skip_message
#             if "no position" in err or "position size is zero" in err:
#                 return self.skip_message
#             if "minimum" in err or "less than" in err:
#                 return self.skip_message
#             if "exceeded" in err and "leverage" in err:
#                 return self.skip_message
#         elif func in ("cancel_order", "cancel_orders"):
#             err = str(error).lower()
#             if "not found" in err or "unknown" in err:
#                 return self.skip_message
#         # v3-specific permanent rejections. These come back as a 200-class
#         # response with a negative ``code``, so without an explicit skip they
#         # cost a 30-60s sleep on every retry loop and can never succeed —
#         # retrying an unsupported symbol or a bad timeInForce just re-sends
#         # the same rejection. Matched on the documented WEEX messages:
#         #   -1121 Invalid symbol             -1058 No permission trade pair
#         #   -1060 API key symbol not bound   -1115 Invalid timeInForce
#         #   -1116 Invalid order type
#         # ``-1142 Parameter 'x' is invalid`` is deliberately NOT matched here:
#         # the message names whichever field failed (``interval``, ``depth``,
#         # ``limit``), and a token for one of them would mis-skip the others.
#         # Those are caught structurally instead — an unsupported interval never
#         # leaves the SDK (see ``_TIMEFRAME_MAP``) and a bad depth is snapped
#         # to 15/200 by ``_depth_limit`` before the request is built.
#         err = str(error).lower()
#         permanent = (
#             "invalid symbol",
#             "no_permission_trade_pair",
#             "the trading pair is not supported",
#             "not bound to the trading pair",
#             "invalid timeinforce",
#             "invalid_time_in_force",
#             "invalid order type",
#             "invalid_order_type",
#             "decimal precision error",
#             "parameter validate error",
#             "param_validate_error",
#         )
#         if any(token in err for token in permanent):
#             return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Normalise a canonical symbol to the form v3 expects.

        v3 uses plain uppercase ``BTCUSDT`` on every route — the lowercase
        ``cmt_``-prefixed form belonged to the withdrawn v2 service. So this
        is just case/separator cleanup via the shared ``clean_symbol``; there
        is no prefix left to add.

        Falsy input passes straight through (``None`` stays ``None``) so
        callers that use ``symbol=None`` to mean "all symbols" keep working.
        """
        if not symbol:
            return symbol
        return self.clean_symbol(symbol)

    # ── response unwrapping ────────────────────────────────────────────────

    def _order_list(self, response):
        """Extract the order list from a v3 order response.

        ``/capi/v3/openOrders`` and ``/capi/v3/order/history`` answer with a
        top-level array. ``GET /capi/v3/order`` answers with a single bare
        object, so it is wrapped into a one-element list to keep the call
        sites uniform.
        """
        if isinstance(response, list):
            return response
        if not isinstance(response, dict):
            return []
        data = response.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("orders", "list", "items"):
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

        v3 wraps single-symbol reads in an array (``/ticker/bookTicker`` and
        friends answer ``[{...}]`` even when ``symbol`` was supplied). Match
        on the symbol when one was asked for and the caller is not sure the
        list is homogeneous; fall back to the first element otherwise.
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

    # ── market data ────────────────────────────────────────────────────────

    def get_orderbook(self, symbol, limit=20, delay=-1):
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

    def get_orderbook_normalize(self, symbol, limit=20):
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
            if not self.is_success(response):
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

    def get_market_trades(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"symbol": self.reformat_symbol(symbol),
                      "limit": _clamp(limit, 1, 1000)}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as as_e:
            return self.log_error(as_e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize recent public trades to unified format.

        v3 ``/market/trades`` returns ``{id, time, price, qty, quoteQty,
        isBestMatch, isBuyerMaker}`` — the maker flag is an explicit boolean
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
                    if is_buyer_maker is None and "side" in trade:
                        side = trade["side"].lower() if isinstance(trade["side"], str) else ""
                        is_buyer_maker = (side in ("sell", "s"))
                    normalized.append({
                        "price": float(trade.get("price", trade.get("p", 0))),
                        "quantity": float(trade.get("qty", trade.get("size",
                                       trade.get("quantity", 0)))),
                        "timestamp": int(trade.get("time", trade.get("ts", 0))),
                        "is_buyer_maker": is_buyer_maker if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_funding_rate(self, symbol):
        """Current funding rate from ``/market/premiumIndex``.

        v2's funding endpoint is gone; ``premiumIndex`` is the replacement and
        is strictly richer — it carries ``forecastFundingRate``,
        ``nextFundingTime`` and ``markPrice`` in one call instead of needing a
        second request for the mark.
        """
        try:
            params = {"symbol": self.reformat_symbol(symbol)}
            response = self.session_unauth.get_premium_index(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = self._first_record(raw, symbol)
            if not isinstance(data, dict):
                return self.error_message
            if data.get('symbol') and self.clean_symbol(data['symbol']) != self.clean_symbol(symbol):
                return self.error_message
            # lastFundingRate is the last settled rate, not the forecast.
            rate = data.get('forecastFundingRate')
            settlement = data.get('nextFundingTime')
            if rate in (None, ''):
                rate = data.get('lastFundingRate')
                settlement = None
            if rate in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(rate),
                'next_funding_time': self._next_funding_ms(settlement),
                'mark_price': float(data.get('markPrice', 0) or 0),
            }
        except Exception as e:
            return self.log_error(e)

    def _book_top(self, symbol):
        """Shared body of ``get_price`` / ``get_bid_ask``.

        Reads ``/market/ticker/bookTicker`` rather than a depth snapshot: same
        weight (1), but a single price pair instead of a 15- or 200-level
        book, and it is the endpoint WEEX actually publishes top-of-book on.
        Returns ``(bid, ask)``; ``(0, 0)`` when the book is unusable.
        """
        params = {"symbol": self.reformat_symbol(symbol)}
        response = self.session_unauth.get_book_ticker(params)
        if not self.is_success(response):
            raise Exception(response)
        rec = self._first_record(response, symbol)
        if not rec:
            return 0.0, 0.0
        bid = float(rec.get("bidPrice") or 0)
        ask = float(rec.get("askPrice") or 0)
        # A locked or crossed book is not a tradable price; the repo-wide
        # convention is to report it as unavailable rather than hand a caller
        # an ask below the bid.
        if bid <= 0 or ask <= 0 or bid >= ask:
            return 0.0, 0.0
        return bid, ask

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                v = cache_dict["value"]
                if v.get("bid") == "" or v.get("ask") == "" or float(v["bid"]) >= float(v["ask"]):
                    return 0
                return float(v["ask"]) if is_ask else float(v["bid"])
        try:
            bid, ask = self._book_top(symbol)
            if bid <= 0 or ask <= 0:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from the book ticker."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                v = cache_dict["value"]
                if v.get("bid") == "" or v.get("ask") == "" or float(v["bid"]) >= float(v["ask"]):
                    return 0, 0
                return float(v["bid"]), float(v["ask"])
        try:
            bid, ask = self._book_top(symbol)
            if bid <= 0 or ask <= 0:
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def _kline_rows(self, symbol, timeframe, start_time, end_time, limit):
        """Fetch raw kline rows, honouring the time window when there is one.

        v3 splits this across two routes and that split is the whole reason
        this helper exists:

        * ``/market/klines`` — no ``startTime``/``endTime``/cursor at all. It
          returns the most recent ``limit`` bars, up to 1000, at weight 1.
          The old SDK passed ``start``/``end`` here, which the route silently
          ignored, so every "windowed" read was quietly returning recent bars.
        * ``/market/historyKlines`` — the only route with a time window, but
          it caps at 100 rows per page, costs weight 5, and has two rules the
          docs get wrong:
            - ``startTime`` and ``endTime`` must be sent TOGETHER. Either one
              alone is -1128 "startTime and endTime must be provided
              together", even though the docs mark both as optional. A
              half-specified window is therefore completed here rather than
              shipped.
            - ``endTime`` must not be in the future (-1142), so a caller
              passing "from here to whenever" gets the window clamped to now.

        With no window, one cheap ``klines`` call serves up to 1000 recent
        bars. With a window, ``historyKlines`` is paged backwards from
        ``endTime`` in 100-bar pages until we have ``limit`` rows or run past
        ``startTime``. Records are deduped by open time and sorted ascending
        — the route answers newest-first, which is the opposite of what the
        un-windowed route does.

        The 1000-bar ceiling applies to BOTH paths: a wider request is
        clamped rather than paged, so a very large window costs 10 calls at
        weight 5 and not 50.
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
            rows = response if isinstance(response, list) else []
            # Futures is the well-behaved box: this route honours ``limit``
            # and already answers ascending (live-probed at 5/10/200). The
            # truncation is a no-op guard, kept because the SPOT box on the
            # same API family does the opposite — it validates ``limit`` and
            # then discards it, answering 301 newest-first rows regardless.
            # The two hosts are separate clients, so neither should have to be
            # reasoned about from memory of the other.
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
            # A future endTime is -1142 outright.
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
            # A short page, or a page that added nothing new, means the venue
            # has no more bars before ``cursor`` — paging further would spin.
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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            rows = self._kline_rows(symbol, timeframe, start_time, end_time, limit)
            if rows is self.error_message or not self.is_success(rows):
                return self.error_message
            return rows
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe="1m", start_time=None, end_time=None, limit=200):
        """Normalize klines to ``[ts,o,h,l,c,v,qv,trades]`` ascending.

        ``timeframe`` outside v3's nine-value enum returns ``error_message``
        rather than being shipped and rejected with -1142. ``start_time`` /
        ``end_time`` are honoured via ``historyKlines`` (see
        ``_kline_rows``); with neither set, a single ``/market/klines`` call
        serves up to 1000 recent bars.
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

    def get_tickers(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_unauth.get_ticker({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All 24h tickers in the unified schema (empty list on error).

        The 24h feed carries NO top-of-book (bid/ask absent). The board is
        merged with the bulk ``/capi/v3/market/ticker/bookTicker`` feed
        (one extra symbol-less request) which is Weex's only source of
        bid/ask for the whole board.
        """
        try:
            def _book():
                try:
                    return self.session_unauth.get_book_ticker({})
                except Exception:
                    return []

            def _funding():
                try:
                    quotes = self.session_unauth.get_premium_index({})
                    if not isinstance(quotes, list):
                        return {}
                    return {q['symbol']: q for q in quotes if isinstance(q, dict)
                            and isinstance(q.get('symbol'), str) and q['symbol']}
                except Exception:
                    # A failed supplementary feed must not hide the ticker book.
                    return {}

            raw, book_resp, funding = run_parallel(
                lambda: self.get_tickers(delay),
                _book,
                _funding,
            )
            records = unwrap_tickers_response(raw)
            book = {
                b.get('symbol'): b
                for b in (book_resp if isinstance(book_resp, list) else [])
                if isinstance(b, dict) and b.get('symbol')
            }
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # v3 keys: symbol/lastPrice/openPrice/highPrice/lowPrice/
                # volume/quoteVolume/priceChange/priceChangePercent/markPrice/
                # indexPrice — all covered by the default key tuples.
                sym = r.get('symbol')
                merged = {**r, **book.get(sym, {})} if sym and book else r
                rec = normalize_ticker_record(merged)
                if rec:
                    # WEEX can publish crossed books. Treat an invalid pair as
                    # unavailable without discarding the ticker or its funding.
                    if not 0 < rec['bidPrice'] < rec['askPrice'] < float('inf'):
                        rec['bidPrice'] = rec['askPrice'] = 0.0
                    q = funding.get(r.get('symbol'))
                    if q:
                        self._attach_ticker_funding(
                            rec, q.get('forecastFundingRate'), q.get('nextFundingTime'), q.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """Full contract list from ``/capi/v3/market/exchangeInfo``.

        Returns the raw response — ``{assets, rateLimits, symbols}``. The
        v2 SDK called ``/capi/v2/market/contracts``, which is withdrawn, and
        silently returned ``None`` on failure (no ``return`` on the error
        path), so a dead contract list looked like an empty one. Both are
        fixed here.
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
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Normalize v3 contract specs into the standard precision dict.

        v3 changed where precision lives. v2 exposed ``tick_size`` /
        ``size_increment`` as step STRINGS that had to be run back through
        ``decimals_from_step``; v3's ``exchangeInfo`` hands over the decimal
        COUNTS directly (``pricePrecision`` / ``quantityPrecision``), so the
        steps are ``10 ** -precision``. That is exact rather than inferred,
        and it removes the string-parsing failure mode entirely.

        **``quantityPrecision`` is NEGATIVE on 378 of the 1036 live
        contracts.** WEEX uses it to express a whole-unit step: DOGEUSDT
        reports ``-2``, i.e. quantity must be a multiple of ``10 ** 2 ==
        100`` (confirmed against the tape — all 200 recent DOGE prints are
        multiples of 100). So the step must be a plain power, not
        ``common.format_decimal_price``, which raises ``ValueError`` on a
        negative count and — because the entry loop below swallows
        ``ValueError`` — would silently drop 37% of the venue (DOGE, ADA,
        XRP, TRX, SUI, 1000PEPE, 1MBABYDOGE, …).

        Live-verified field mapping:
          - ``minOrderSize`` / ``maxOrderSize`` / ``maxPositionSize`` —
            base-asset qty bounds
          - ``marketOpenLimitSize`` — cap for a single market open
          - ``minLeverage`` / ``maxLeverage`` — per-contract leverage bounds
          - ``contractVal`` — contract size in base asset. It equals the qty
            step on every contract sampled, but it is reported separately
            rather than being allowed to define ``sizeMultiplier``, which
            stays the tradable step as on every other SDK.
          - ``buyLimitPriceRatio`` — WEEX's real price bound (a band around
            the mark price). There is no notional floor anywhere in
            ``exchangeInfo``, so ``mintradeUSDT`` is 0 and ``mintradingQty``
            is the field to gate orders on.
          - ``contractType`` — ``PERPETUAL`` (570) or ``TRADIFI_PERPETUAL``
            (466, the stock/TradFi perps). Both are tradable; neither is
            filtered out.
          - ``forwardContractFlag`` is NOT a filter — every live contract
            sets it, so skipping on it would empty the whole map.
          - there is no status/delisted field on the futures contract object;
            dead contracts are identified by ``exchangeInfo`` omitting them,
            and by ``lastPrice == 0 and volume == 0`` at read time.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        ``symbol=None`` returns every contract; a single symbol returns just
        that entry, falling back to the cached PRECISIONS record when the
        contract list has no match. Unknown symbols return ``{}``. ``delay``
        is the freshness window for the contract list.
        """
        def _precision_key(native):
            return self.clean_symbol(native) if native else ''

        def _process_symbol_info(info):
            price_prec = int(info.get("pricePrecision", 0) or 0)
            qty_prec = int(info.get("quantityPrecision", 0) or 0)
            # Steps are ``10 ** -precision``, computed with a plain power
            # rather than ``common.format_decimal_price`` because WEEX ships
            # a NEGATIVE quantityPrecision for 378 of its 1036 contracts:
            # DOGEUSDT reports -2, meaning "quantity is a multiple of 100".
            # format_decimal_price raises ValueError on a negative count, and
            # the entry below swallows ValueError — so using it here silently
            # dropped 37% of the venue (DOGE, ADA, XRP, TRX, SUI, 1000PEPE,
            # 1MBABYDOGE, ...) out of the precision map.
            # Verified against the trade tape: every one of the last 200 DOGE
            # prints is a multiple of 100, and of 0.0001 for BTC.
            price_step = 10.0 ** -price_prec if price_prec else 0.0
            qty_step = 10.0 ** -qty_prec
            min_qty = float(info.get("minOrderSize", 0) or 0)
            return {
                "pricePrecision": price_prec,
                "qtyPrecision": qty_prec,
                "minStepPrice": price_step,
                "minStepQty": qty_step,
                "sizeMultiplier": qty_step,
                "tickSize": price_step,
                # WEEX publishes NO notional floor — minOrderSize is stated
                # in base-asset qty only, and ``exchangeInfo`` carries no
                # index price to convert it with (the ``/market/symbolPrice``
                # route does, but that is a second call per contract). So this
                # stays 0 and ``mintradingQty`` is the field to gate on. The
                # venue's real price bound is the ``buyLimitPriceRatio`` /
                # ``sellLimitPriceRatio`` band around the mark price.
                "mintradeUSDT": 0.0,
                "mintradingQty": min_qty,
                "maxtradingQty": float(info.get("maxOrderSize", 0) or 0) or None,
                "marketOpenLimitSize": float(info.get("marketOpenLimitSize", 0) or 0) or None,
                "maxPositionSize": float(info.get("maxPositionSize", 0) or 0) or None,
                "priceLimitRatio": float(info.get("buyLimitPriceRatio", 0) or 0) or None,
                "minLever": int(info.get("minLeverage", 1) or 1),
                "maxLever": int(info.get("maxLeverage", 100) or 100),
                "contractType": info.get("contractType") or "",
                "contractSize": float(info.get("contractVal", 0) or 0),
                "allowTradingAPI": True,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get("symbol")
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get("symbols") or []
        if not isinstance(items, list):
            return config
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found

    # ── account & positions ────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_auth.get_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_auth.get_all_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(),
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade schema.

        v3 ``/capi/v3/account/position/allPosition`` returns a top-level array
        (no envelope) with a few field-name changes worth noting against v2:

        * ``side`` is the POSITION side (``LONG``/``SHORT``) and ``size`` is
          unsigned, so ``side_from_sign`` is off — the sign fallback would
          otherwise read every position as a long.
        * there is no entry price on the wire. It is ``openValue / size`` and
          is computed here; a zero-size record would divide by zero but those
          are dropped by ``skip_zero`` first.
        * ``marginType`` is the string ``CROSSED``/``ISOLATED``.
        * timestamps are ``createdTime``/``updatedTime`` (``updatedTime``, not
          the ``updateTime`` the default key list looks for).
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = raw if isinstance(raw, list) else self._order_list(raw)
            out = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                enriched = dict(r)
                try:
                    size = float(r.get("size") or 0)
                    if size > 0 and not r.get("entryPrice"):
                        enriched["entryPrice"] = float(r.get("openValue") or 0) / size
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
                rec = self.normalize_position_record(
                    enriched,
                    symbol_keys=("symbol",),
                    size_keys=("size",),
                    side_keys=("side",),
                    side_from_sign=False,
                    entry_keys=("entryPrice",),
                    mark_keys=("markPrice",),
                    liq_keys=("liquidatePrice",),
                    leverage_keys=("leverage",),
                    pnl_keys=("unrealizePnl",),
                    notional_keys=("openValue",),
                    margin_mode_keys=("marginType",),
                    position_side_keys=("side",),
                    ts_keys=("updatedTime", "createdTime"),
                )
                if rec:
                    out.append(rec)
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── orders ─────────────────────────────────────────────────────────────

    def _client_oid(self, symbol, orderType, clientOid):
        """Build a WEEX-legal ``newClientOrderId`` when the caller gave none.

        v3 makes ``newClientOrderId`` REQUIRED and constrains it to
        ``[.A-Z:/a-z0-9_-]{1,36}``. Anything outside that set is -1142, so
        the generated id is sanitised AND truncated to 36.
        """
        if clientOid:
            return _CLIENT_OID_BAD.sub("", str(clientOid))[:_CLIENT_OID_MAX]
        prefix = "MARKET" if str(orderType).lower() == "market" else "LIMIT"
        stamp = f"{datetime.now().hour:02d}{common.random_digits(10)}"
        raw = prefix + _CLIENT_OID_BAD.sub("", str(symbol or "")) + stamp
        return raw[:_CLIENT_OID_MAX]

    def place_order(self, symbol, size, price, side, reduce,
                    force="post_only", orderType="limit", marginMode="cross",
                    clientOid=None, is_hedge=None, **kwargs):
        """Place an order on the WEEX futures market.

        v3 replaced v2's numeric open/close codes with a Binance-style model
        where ``side`` and ``positionSide`` are separate, BOTH required fields.
        Closing a long is ``side=SELL, positionSide=LONG`` — so the leg is
        derived from the trade direction rather than from ``reduce`` alone::

            open  / buy  LONG : side=BUY  & positionSide=LONG
            close / sell LONG : side=SELL & positionSide=LONG
            open  / sell SHORT: side=SELL & positionSide=SHORT
            close / buy  SHORT: side=BUY  & positionSide=SHORT

        ``reduce`` additionally sets ``reduceOnly``, so a partial close that
        races the position size down cannot flip the account short.

        ``force`` maps onto the ``timeInForce`` enum (GTC/IOC/FOK/POST_ONLY);
        post-only is a VALUE here, not a separate flag. ``timeInForce`` is
        only sent for LIMIT orders — v3 documents it as conditional, and
        sending it alongside ``type=MARKET`` is an invalid parameter
        combination (-1128).

        ``is_hedge`` is accepted purely so exchange-agnostic callers keep the
        same signature as the hedging SDKs (KuCoin, MEXC, …). WEEX v3's
        COMBINED/SEPARATED choice is a per-symbol account setting made through
        ``/account/marginType``, not a per-order field, so it is ignored here.
        It must stay a NAMED parameter rather than falling into ``**kwargs``:
        the passthrough below forwards anything left in kwargs straight into
        the signed request body, which would ship a nexrade-local flag on the
        wire.

        ``**kwargs`` remains a raw escape hatch — real v3 field names
        (``tpTriggerPrice``, ``slTriggerPrice``, ``TpWorkingType``, …) pass
        through untouched now, which they could not on v2.
        """
        try:
            side = str(side).upper()
            if side not in ("BUY", "SELL"):
                raise Exception(f"Invalid side: {side}")
            is_limit = str(orderType).lower() != "market"
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "side": side,
                # Closing keeps the leg it closes: a SELL reducing a long is
                # still positionSide=LONG.
                "positionSide": "LONG" if (side == "BUY") != bool(reduce) else "SHORT",
                "type": "LIMIT" if is_limit else "MARKET",
                "quantity": common.float_to_str(size),
                "newClientOrderId": self._client_oid(symbol, orderType, clientOid),
                "reduceOnly": bool(reduce),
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

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {}
            if orderId is not None:
                params["orderId"] = str(orderId)
            else:
                # v3 renamed the cancel-by-client-id key; v2 sent
                # ``clientOrderId``, which v3 does not accept on DELETE.
                params["origClientOrderId"] = str(clientOid)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel every open order on one symbol."""
        try:
            params = {}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_all_open_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every open order across all symbols.

        v3 accepts a symbol-less ``DELETE /capi/v3/allOpenOrders``, so unlike
        the v2 SDK this is a single call — no need to list open orders and
        loop per symbol.
        """
        try:
            response = self.session_auth.cancel_all_open_orders({})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_batch_orders(self, orderIdList=None, clientOidList=None):
        """Cancel up to 10 orders in one call (v3 caps the batch at 10)."""
        orderIdList = list(orderIdList or [])
        clientOidList = list(clientOidList or [])
        try:
            if not orderIdList and not clientOidList:
                raise Exception("Null Id and Oid")
            params = {}
            if orderIdList:
                params["orderIdList"] = orderIdList
            if clientOidList:
                params["origClientOrderIdList"] = clientOidList
            response = self.session_auth.cancel_batch_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def close_positions(self, symbol=None, positionId=None):
        """Market-close positions via ``POST /capi/v3/closePositions``.

        ``symbol`` alone closes both legs on that pair; omitting both closes
        the whole account. Prefer this over a reduce-only market order when
        the intent is "flatten" — it cannot be rejected for size.
        """
        try:
            params = {}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            if positionId is not None:
                params["positionId"] = int(positionId)
            response = self.session_auth.close_positions(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode="cross"):
        """Set leverage.

        v2 forced ``longLeverage`` and ``shortLeverage`` as an inseparable
        pair. v3 replaces them with ``crossLeverage`` for CROSSED accounts and
        independent ``isolatedLongLeverage`` / ``isolatedShortLeverage`` for
        ISOLATED ones, and requires at least one of the three to be present —
        sending the v2 field names is silently ignored and leaves the account
        at its previous leverage, so the new names are mandatory.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            lev_str = str(int(leverage))
            params = {"symbol": re_symbol}
            if str(marginMode).lower() == "isolated":
                params["marginType"] = "ISOLATED"
                params["isolatedLongLeverage"] = lev_str
                params["isolatedShortLeverage"] = lev_str
            else:
                params["marginType"] = "CROSSED"
                params["crossLeverage"] = lev_str
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_margin_mode(self, symbol, marginMode="cross", separatedType=None):
        """Switch a symbol's margin mode and/or position mode.

        ``marginType`` is CROSSED/ISOLATED; ``separatedType`` is
        COMBINED (one-way, the default) or SEPARATED (hedge). Omit
        ``separatedType`` to change only the margin mode.
        """
        try:
            params = {
                "symbol": self.reformat_symbol(symbol),
                "marginType": "ISOLATED" if str(marginMode).lower() == "isolated" else "CROSSED",
            }
            if separatedType:
                params["separatedType"] = str(separatedType).upper()
            response = self.session_auth.set_margin_type(params)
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
            if not orderId:
                # ``GET /capi/v3/order`` takes ONLY ``orderId`` — there is no
                # client-order-id lookup on this route. Resolve it against the
                # open-order list instead of sending a parameter the API will
                # reject.
                if not clientOid:
                    raise Exception("Null Id and Oid")
                open_orders = self.get_pending_orders(symbol)
                match = next((o for o in self._order_list(open_orders)
                              if str(o.get("clientOrderId")) == str(clientOid)), None)
                if not match or not match.get("orderId"):
                    raise Exception(f"Unknown clientOid: {clientOid}")
                orderId = match["orderId"]
            params = {"orderId": str(orderId)}
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, startTime=None, endTime=None,
                           limit=100, delay=-1):
        cache_key = self._user_key(symbol or "")
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"limit": _clamp(limit, 1, 100)}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ALL_ORDER, self._cache_key(), cache_key,
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Closed-position / realised-PnL history.

        **WEEX v3 has no closed-position endpoint** — v2's
        ``/capi/v2/account/close_position` went away with the rest of v2 and
        nothing replaced it. The closest live equivalent is
        ``/capi/v3/userTrades``, where every fill carries ``realizedPnl``
        alongside its symbol, leg and time, so this returns those fills
        (newest first from the venue, filtered to the requested window).

        Callers wanting a per-symbol closed PnL total should sum
        ``realizedPnl`` over the returned rows rather than read a single
        aggregate field — WEEX does not publish one.

        Note the route's own limits: the ``startTime``/``endTime`` span may
        not exceed 7 days, and omitting both returns the last 7 days.
        """
        cache_key = self._user_key(symbol or "")
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"limit": _clamp(limit, 1, 100)}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms
            response = self.session_auth.get_user_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key,
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None,
                     newClientOid=None, side=None, origQty=None):
        """Reprice/resize an open order.

        **v3 removed the modify route entirely** — there is no ``PUT
        /capi/v3/order``, so the v2 ``amend_order`` call this used to make no
        longer exists. A modification is therefore cancel-then-replace: the
        original is read back to recover its ``side`` / ``positionSide`` /
        ``reduceOnly``, cancelled, and a fresh order placed with the same
        shape and the new price/size.

        That is a real behavioural difference, not a shim: the replacement
        loses queue priority at the old price. Callers looping on a chase
        order should treat the returned placement as a brand-new order id.

        Returns the new order's placement response. If the original order
        cannot be read back, ``skip_message`` is returned — replacing an
        order whose direction is unknown would risk flipping the position.
        """
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            existing = self.get_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(existing) or not isinstance(existing, dict):
                return self.skip_message
            if self._order_status(existing) in _FILLED_STATUSES | _CANCELLED_STATUSES:
                # Already terminal — there is nothing live left to replace.
                return self.skip_message

            original_side = str(side or existing.get("side") or "").upper()
            position_side = str(existing.get("positionSide") or "").upper()
            if original_side not in ("BUY", "SELL"):
                return self.skip_message
            # Recover ``reduce`` from the leg so the replacement keeps it.
            # A close keeps its leg: SELL + LONG is a long close.
            reduce = bool(existing.get("reduceOnly", False))
            if not reduce and position_side:
                reduce = (original_side == "SELL") == (position_side == "LONG")

            self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            return self.place_order(
                symbol,
                newSize if newSize is not None else origQty,
                newPrice,
                original_side,
                reduce,
                force=existing.get("timeInForce") or "gtc",
                orderType=str(existing.get("type") or "limit").lower(),
                clientOid=newClientOid,
            )
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side="BUY",
                           orders_id=None, skip_price=0, all_order={}):
        """Cancel open orders on one side.

        v3 open orders carry ``reduceOnly`` and ``positionSide`` directly, so
        reduce is matched there without any hedge-mode shim. ``side`` is
        matched literally against the order side.
        """
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id is None or orders_id == []:
            orders_id = []
            re_symbol = self.reformat_symbol(symbol)
            for single_order in self._order_list(all_order):
                if single_order.get("symbol") != re_symbol:
                    continue
                if str(single_order.get("side", "")).upper() != side.upper():
                    continue
                order_reduce = bool(single_order.get("reduceOnly", False))
                if order_reduce != reduce:
                    continue
                price = single_order.get("price") or single_order.get("limitPrice")
                if price is not None and float(price) == skip_price:
                    continue
                oid = single_order.get("orderId") or single_order.get("order_id")
                if oid is not None:
                    orders_id.append(oid)
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, orderId=oid)
            sleep(0.5)

    # ── position lifecycle ─────────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = self._order_status(order)
                if status in _FILLED_STATUSES or status in _CANCELLED_STATUSES:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not reduce)
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            sleep(1)
        return placeOrder

    def _wait_for_terminal(self, symbol, placeOrder, qty, side, reduce, is_long):
        """Poll a freshly placed limit order until it fills, dies, or needs a
        re-place. Shared by the open/close limit paths."""
        while True:
            sleep(1)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                return self.error_message
            orderStatus = self.get_order(symbol, orderId)
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status in _OPEN_STATUSES or status in _FILLED_STATUSES:
                    return orderStatus
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.place_order(
                        symbol, qty, self.get_price(symbol), side, reduce)
                    if placeOrder == self.error_message:
                        return self.error_message

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        return self._wait_for_terminal(symbol, placeOrder, qty, side, reduce, is_long)

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        return self._wait_for_terminal(symbol, placeOrder, qty, side, reduce, is_long)

    def _extract_order_id(self, place_order_response):
        """Extract order_id from a place_order response.

        v3 answers flat — ``{"orderId": "702...", "clientOrderId": "...",
        "success": true, "errorCode": "", "errorMessage": ""}`` — with no
        envelope, so the flat keys are checked first. The nested ``data``
        paths are kept as a fallback for callers that hand in a wrapped
        payload. Returns the string or None.
        """
        if not isinstance(place_order_response, dict):
            return None
        for key in ("orderId", "order_id"):
            if place_order_response.get(key) is not None:
                return str(place_order_response[key])
        for path in (("data", "orderId"), ("data", "order_id")):
            cur = place_order_response
            ok = True
            for key in path:
                if isinstance(cur, dict) and key in cur:
                    cur = cur[key]
                else:
                    ok = False
                    break
            if ok and cur is not None:
                return str(cur)
        return None

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = "post_only"
        is_ask = reduce if is_long else not reduce
        orderType = "limit"
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
            orderType = "market"
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce, time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    @staticmethod
    def order_normalize(raw):
        """Normalize a WEEX v3 order to the unified dict.

        Input: a FLAT v3 order object (``{orderId, avgPrice, status,
        executedQty, cumQuote, side, positionSide, type, ...}``) — that is
        what ``GET /capi/v3/order``, ``/openOrders`` and ``/order/history``
        all return. A ``data``-wrapped payload is still accepted.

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
            "avgPrice": raw.get("avgPrice") or raw.get("avg_price") or raw.get("price"),
            "status": raw.get("status") or raw.get("state"),
        }

    def _chase(self, symbol, qty, side, reduce, is_long, is_market):
        """Shared body of the fill-based open/close paths.

        Places an order, waits for it to reach a terminal state, and
        cancel-replaces it whenever the market has moved away from the
        resting price. ``modify_order`` is cancel-then-replace on v3, so a
        chase genuinely re-enters the book each time.
        """
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, 0, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        if is_market:
            is_ask = not is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                return self.error_message
            orderStatus = self.get_order(symbol, orderId)
            if not self.is_success(orderStatus):
                sleep(0.4)
                continue
            status = self._order_status(orderStatus)
            if status in _FILLED_STATUSES:
                return orderStatus
            if status in _CANCELLED_STATUSES:
                placeOrder = self.loop_order_fill(symbol, qty, side, reduce, 0, is_long, is_market)
                continue
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.05)
                continue
            cur = orderStatus.get("price") if isinstance(orderStatus, dict) else None
            if cur is not None and float(tempPrice) != float(cur):
                replaceOrder = self.modify_order(
                    symbol, common.float_to_str(tempPrice), common.float_to_str(qty),
                    orderId, None)
                if replaceOrder == self.skip_message:
                    return orderStatus
                if self.is_success(replaceOrder):
                    placeOrder = replaceOrder

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        return self._chase(symbol, qty, side, reduce, is_long, is_market)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        return self._chase(symbol, qty, side, reduce, is_long, is_market)


if __name__ == "__main__":
    import env

WeexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO