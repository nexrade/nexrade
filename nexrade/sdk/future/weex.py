import os
import random
import re
import sys
import time
from pathlib import Path

import requests
from time import sleep
from typing import Any, Dict
from datetime import datetime

from nexrade.sdk.base import Base
from nexrade.sdk.base_future import BaseFuture
from nexrade.api.weex import WeexFutureApi
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record, unwrap_tickers_response
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# WEEX v2 single-symbol endpoints use ``cmt_<base>usdt`` (lowercase + cmt_ prefix);
# v3 endpoints (only kline + tickers-list) use ``BTCUSDT`` (uppercase, no prefix).
# Symbol on disk is what the caller provides (``BTCUSDT``); the SDK rewrites
# to whichever form the target endpoint expects.
_V2_SYMBOL_RE = re.compile(r"^([A-Z]+)(USDT|USDC)$")
_V2_PREFIX = "cmt_"

# Klines accept a narrow set of granularity strings on v2. The v3 path
# accepts a broader set of ``interval`` strings; the only call site
# (get_kline_normalize) passes standard nexrade canonical names, so the
# identity map works.
_TIMEFRAME_MAP = {
    "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "2h": "2h", "4h": "4h", "6h": "6h", "8h": "8h", "12h": "12h",
    "1d": "1d", "3d": "3d", "1w": "1w", "1M": "1M",
}

_OPEN_STATUSES = frozenset(("new", "live", "pending", "partially_filled"))
_FILLED_STATUSES = frozenset(("filled",))
_CANCELLED_STATUSES = frozenset(("canceled", "cancelled", "rejected", "expired", "pending_cancel"))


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
        self.redis_cache: RedisCache = config.get(
            "redis_cache", RedisCacheManager.get_instance(self.redis_index))
        self.qtyPrecisions = {}
        self.session_unauth = WeexFutureApi(
            "", "", self.timeout, scraping=self.scraping)
        self.session_auth = WeexFutureApi(
            self.api_key, self.secret, self.passphrase,
            self.timeout, proxies=self.proxies)
        if self.create_symbol_details:
            self.load_symbols()
        # WEEX is always one-way (no ``positionSide`` parameter anywhere in
        # the v2 docs), so is_hedge_mode is hardcoded False like XT/Phemex
        # where the exchange offers no alternative mode.
        self.is_hedge_mode = False

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # v3 returns ``{"code":"0","msg":"ok","data":...}`` at the top level.
        code = json.get("code")
        if code is not None and (str(code) == "0" or code == 0):
            return True
        # v2 returns ``{"code":<num>,"msg":"<text>","requestTime":...,"data":...}``
        # where ``code == 0`` means success and negative codes are errors.
        if isinstance(code, int) and code < 0:
            return False
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        if self.is_show_error:
            mess = f"*ERROR* {func} | {error}"
            if html_error := self.extract_html_error(error):
                mess += f" | html_error={html_error}"
            if params:
                mess += f" | params={params}"
            self.log(mess)
        if func == "get_price":
            return 0
        elif func == "get_bid_ask":
            return 0, 0
        elif func == "get_balance":
            return 0, 0
        elif func == "place_order":
            err = str(error).lower()
            if "balance" in err and ("insufficient" in err or "not enough" in err):
                return self.skip_message
            if "no position" in err or "position size is zero" in err:
                return self.skip_message
            if "minimum" in err or "less than" in err:
                return self.skip_message
            if "exceeded" in err and "leverage" in err:
                return self.skip_message
        elif func in ("cancel_order", "cancel_orders"):
            err = str(error).lower()
            if "not found" in err or "unknown" in err:
                return self.skip_message
        if self.debug is False:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    def reformat_symbol(self, symbol):
        """Convert canonical ``BTCUSDT`` to v2 form ``cmt_btcusdt``.

        The kline endpoint is v3 and uses the original ``BTCUSDT``;
        every other v2 endpoint requires the lowercase ``cmt_`` prefix.
        This mapper normalises to the v2 form (the dominant case);
        v3-only callers can skip the rewrite.
        """
        if not symbol:
            return symbol
        m = _V2_SYMBOL_RE.match(symbol)
        if m:
            return f"{_V2_PREFIX}{m.group(1).lower()}{m.group(2).lower()}"
        return symbol

    def _order_list(self, response):
        """Extract the order list from a WEEX order-history response.

        v2 uses a top-level list; v3 nests ``data.orders`` or wraps in
        ``data``. Some endpoints return a single object — wrap as a
        one-element list so the loop body stays uniform.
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
        return []

    def _order_status(self, order):
        """WEEX reports ``status`` as a string; numeric codes are a fallback."""
        return str(order.get("status") or order.get("state") or "").upper()

    def _position_list(self, response):
        """Extract a list of positions from a v2 ``/account/positions`` response.

        v2 returns a top-level list (or a single dict) of positions. v3
        returns ``{"data": [...]}`` (or single ``data`` dict).
        """
        if isinstance(response, list):
            return response
        if not isinstance(response, dict):
            return []
        data = response.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
        # v2 sometimes wraps in ``result.list``
        result = response.get("result")
        if isinstance(result, dict):
            for key in ("list", "items", "data"):
                if isinstance(result.get(key), list):
                    return result[key]
        return []

    def my_position(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_auth.get_positions({})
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

        WEEX v2 returns a top-level list of position dicts (no envelope).
        v2 ``/account/position/singlePosition`` returns a single object;
        it's already covered by the listing endpoint so we ignore it here.

        Field names are consistent with most other SDKs:
        ``position`` is signed; ``lever_rate`` is the leverage; the rest map
        to the unified schema directly. ``marginMode`` is 1=cross / 2=isolated.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self._position_list(raw)
            out = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_position_record(
                    r,
                    symbol_keys=("symbol",),
                    size_keys=("position",),
                    side_from_sign=True,
                    entry_keys=("entry_price",),
                    mark_keys=("mark_price",),
                    liq_keys=("liquidation_price",),
                    leverage_keys=("lever_rate",),
                    pnl_keys=("unrealized_profit",),
                    notional_keys=("position_value", "value"),
                    margin_mode_keys=("margin_mode",),
                    margin_mode_map={1: "cross", 2: "isolated"},
                    ts_keys=("updated_at", "created_at"),
                )
                if rec:
                    out.append(rec)
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            # WEEX v2 accepts only limit=15 — clamp to be safe.
            params = {"symbol": self.reformat_symbol(symbol), "limit": 15 if int(limit) != 15 else int(limit)}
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
        try:
            # WEEX v2 accepts only limit=15 — clamp to be safe.
            params = {"symbol": self.reformat_symbol(symbol), "limit": 15 if int(limit) != 15 else int(limit)}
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
            # WEEX v2 accepts only limit=15 — clamp to be safe.
            params = {"symbol": self.reformat_symbol(symbol), "limit": 15 if int(limit) != 15 else int(limit)}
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
        """Normalize recent public trades to unified format."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self._order_list(response)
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
                        "quantity": float(trade.get("size", trade.get("qty", trade.get("quantity", 0)))),
                        "timestamp": int(trade.get("time", trade.get("ts", 0))),
                        "is_buyer_maker": is_buyer_maker if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_funding_rate(self, symbol):
        try:
            params = {"symbol": self.reformat_symbol(symbol)}
            response = self.session_unauth.get_funding_rate(params)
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
            data = raw.get('data', {})
            if isinstance(data, list):
                data = data[0] if data else {}
            return {
                'funding_rate': float(data.get('fundingRate', 0)),
                'next_funding_time': int(data.get('nextFundingTime', 0)),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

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
            # WEEX v2 accepts only limit=15 — clamp to 15 to avoid -1142.
            params = {"symbol": self.reformat_symbol(symbol), "limit": 15}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get("bids") or []
                asks = response.get("asks") or []
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                v = cache_dict["value"]
                if v.get("bid") == "" or v.get("ask") == "" or float(v["bid"]) >= float(v["ask"]):
                    return 0, 0
                return float(v["bid"]), float(v["ask"])
        try:
            # WEEX v2 accepts only limit=15 — clamp to 15 to avoid -1142.
            params = {"symbol": self.reformat_symbol(symbol), "limit": 15}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get("bids") or []
                asks = response.get("asks") or []
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = symbol.upper()  # v3 path uses canonical form
            native_tf = _TIMEFRAME_MAP.get(timeframe, timeframe)
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "limit": int(limit),
            }
            if start_time:
                params["start"] = self._to_ms(start_time)
            if end_time:
                params["end"] = self._to_ms(end_time)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe="1m", start_time=None, end_time=None, limit=200):
        """Normalize klines to ``[ts,o,h,l,c,v,qv,trades]`` ascending.

        WEEX v3 kline returns 11 fields:
          [ts_ms, open, high, low, close, volume, close_time, quote_volume,
           trades, taker_buy_volume, taker_buy_quote_volume]
        ``ts`` is already in ms. Build params inside this method (no
        ``get_klines`` wrapper) because v3 only accepts the uppercase
        symbol form, while the rest of WEEX uses the v2 lowercase form.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            re_symbol = symbol.upper()  # v3-only accepts the canonical form
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "limit": int(limit),
            }
            if start_ms:
                params["start"] = start_ms
            if end_ms:
                params["end"] = end_ms
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            candles = response if isinstance(response, list) else (
                response.get("data") if isinstance(response, dict) else [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get("time", 0))
                    o = float(c.get("open", 0))
                    h = float(c.get("high", 0))
                    l = float(c.get("low", 0))
                    cl = float(c.get("close", 0))
                    v = float(c.get("volume", 0))
                    qv = float(c.get("quoteVolume", c.get("amount", 0)))
                    n = int(c.get("trades", 0))
                elif isinstance(c, list) and len(c) >= 5:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                    qv = float(c[7]) if len(c) > 7 else 0.0
                    n = int(c[8]) if len(c) > 8 else 0
                else:
                    continue
                if 0 < ts < 10 ** 12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, n])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        """All 24h tickers in the unified schema (empty list on error)."""
        try:
            raw = self.get_tickers(delay)
            records = unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # v3 keys: last/best_ask/best_bid/high_24h/low_24h/volume/
                # quoteVolume/priceChange/priceChangePercent/openPrice/
                # markPrice/indexPrice/symbol. The default key tuples cover
                # all of these; no override needed.
                rec = normalize_ticker_record(r)
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_unauth.get_contracts({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Normalize v2 contract specs into the standard precision dict.

        Each WEEX contract has ``size_increment`` (qty step), ``tick_size``
        (price step), ``minOrderSize`` / ``maxOrderSize``, ``minLeverage`` /
        ``maxLeverage`` and ``quote_currency``. ``forwardContractFlag`` is
        NOT filtered — live listings set it on every contract (compliance
        field), so skipping on it would empty the whole map. ``tick_size``
        and ``size_increment`` are string floats; ``decimals_from_step``
        recovers the decimal place.

        Keys are unified (BTCUSDT — the native ``cmt_btcusdt`` loses its
        prefix and case), matching what ``reformat_symbol`` accepts.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            s = str(native or '').upper()
            if s.startswith('CMT_'):
                s = s[len('CMT_'):]
            return s.replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            try:
                tick_size = float(info.get("tick_size", 0))
                size_inc = float(info.get("size_increment", 0))
                price_prec = common.decimals_from_step(tick_size) if tick_size else 0
                qty_prec = common.decimals_from_step(size_inc) if size_inc else 0
            except Exception:
                raise ValueError("bad step field")
            return {
                "pricePrecision": price_prec,
                "qtyPrecision": qty_prec,
                "minStepPrice": float(info.get("tick_size", 0) or 0),
                "minStepQty": float(info.get("size_increment", 0) or 0),
                "sizeMultiplier": float(info.get("size_increment", 0) or 0),
                "mintradeUSDT": float(info.get("minOrderSize", 0) or 0),
                "minLever": int(info.get("minLeverage", 1) or 1),
                "maxLever": int(info.get("maxLeverage", 100) or 100),
                "maxtradingQty": float(info.get("maxOrderSize", 0) or 0) or None,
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
        if not self.is_success(symbol_details):
            return config
        items = symbol_details if isinstance(symbol_details, list) else (
            symbol_details.get("data", []) if isinstance(symbol_details, dict) else [])
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            response = self.session_auth.get_wallet_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = self._order_status(order) if isinstance(order, dict) else ""
                if status in _FILLED_STATUSES or status in _CANCELLED_STATUSES:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def place_order(self, symbol, size, price, side, reduce,
                    force="post_only", orderType="limit", marginMode="cross",
                    clientOid=None, is_hedge=None, **kwargs):
        """Place an order on the WEEX futures market.

        WEEX has no hedge mode: ``type`` carries the open/close intent
        (1=open, 2=close) and ``order_type`` is limit/market. We derive
        ``type`` from ``reduce``. ``force`` maps onto ``timeInForce`` (0
        GTC / 1 IOC / 2 FOK / 3 GTX); the default GTC is fine for our
        callers. Close-position orders (``type=2``) close whatever position
        exists and ignore ``side``.

        ``is_hedge`` is accepted purely so exchange-agnostic callers keep the
        same signature as the hedging SDKs (KuCoin, MEXC, …) — WEEX has no
        ``positionSide`` or equivalent to drive, so it is ignored. It must
        stay a NAMED parameter rather than falling into ``**kwargs``: the
        ``params.update(kwargs)`` below forwards anything left in kwargs
        straight into the signed request body, which would ship a
        nexrade-local flag on the wire.
        """
        try:
            if clientOid is None:
                prefix = "MARKET" if orderType.lower() == "market" else "LIMIT"
                clientOid = (
                    prefix + re.sub(r"[^0-9a-zA-Z_-]", "", symbol)
                    + "{:0>2d}".format(datetime.now().hour)
                    + str(common.random_digits(10)))
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "client_oid": clientOid,
                "size": str(size),
                "type": 2 if reduce else 1,
                "order_type": 0 if orderType.lower() == "limit" else 1,
                "match_price": "0",
            }
            if orderType.lower() == "limit":
                params["price"] = str(price)
            params["marginMode"] = 1 if marginMode == "cross" else 2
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
            if clientOid is not None:
                params["clientOrderId"] = str(clientOid)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        try:
            response = self.session_auth.cancel_all_orders({"symbol": self.reformat_symbol(symbol)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all open orders. WEEX expects a symbol on cancel-all; loop
        over the open-orders list so the API never sees a request without
        a symbol.
        """
        try:
            open_orders = self.session_auth.get_open_orders({})
            if not self.is_success(open_orders):
                raise Exception(open_orders)
            orders = self._order_list(open_orders)
            symbols = sorted({o.get("symbol") for o in orders if o.get("symbol")})
            results = []
            for sym in symbols:
                r = self.session_auth.cancel_all_orders({"symbol": sym})
                if self.is_success(r):
                    results.append(r)
            return results
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode="cross"):
        """Set leverage. WEEX always sets ``longLeverage`` AND ``shortLeverage``
        together — passing only one returns 400.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            lev_str = str(int(leverage))
            response = self.session_auth.set_leverage({
                "symbol": re_symbol,
                "marginMode": 1 if marginMode == "cross" else 2,
                "longLeverage": lev_str,
                "shortLeverage": lev_str,
            })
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
            if orderId:
                params["orderId"] = str(orderId)
            elif clientOid:
                params["clientOrderId"] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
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
            params = {"symbol": self.reformat_symbol(symbol)}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        cache_key = self._user_key(symbol or "")
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict["value"]
        try:
            params = {"limit": int(limit)}
            if symbol:
                params["symbol"] = self.reformat_symbol(symbol)
            if startTime:
                params["startTime"] = self._to_ms(startTime)
            if endTime:
                params["endTime"] = self._to_ms(endTime)
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key,
                    response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None,
                     newClientOid=None, side=None, origQty=None):
        try:
            params = {"symbol": self.reformat_symbol(symbol)}
            if orderId:
                params["orderId"] = str(orderId)
            elif clientOid:
                params["clientOrderId"] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            if newPrice is not None:
                params["price"] = str(newPrice)
            if newSize is not None:
                params["size"] = str(newSize)
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side="BUY",
                           orders_id=None, skip_price=0, all_order={}):
        """Cancel open orders on one side.

        WEEX futures open orders carry ``reduceOnly`` (``true``/``false``)
        directly, so reduce is matched there without any hedge-mode shim.
        No positionSide exists in the v2 API. ``side`` is matched
        literally.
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
                orders_id.append(single_order.get("order_id") or single_order.get("orderId"))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, orderId=oid)
            sleep(0.5)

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

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                break
            orderStatus = self.get_order(symbol, orderId)
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status.lower() in _OPEN_STATUSES or status in _FILLED_STATUSES:
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                break
            orderStatus = self.get_order(symbol, orderId)
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status.lower() in _OPEN_STATUSES or status in _FILLED_STATUSES:
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def _extract_order_id(self, place_order_response):
        """Extract order_id from a place_order response.

        WEEX returns ``{"code": 0, "data": {"order_id": "<id>"}}``; the
        SDK's ``is_success`` returns True on the envelope but the inner
        ``data`` is what callers want. Returns the string or None.
        """
        if not isinstance(place_order_response, dict):
            return None
        # Common paths
        for path in (("data", "order_id"), ("data", "orderId"), ("order_id",), ("orderId",)):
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
        """Normalize WEEX order response to unified dict.

        Input:  nested dict {code, data: {order_id/orderId, price/avg_price, status/state}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict):
            return None
        oid = data.get("order_id") or data.get("orderId")
        if oid is None:
            return None
        return {
            "orderId": oid,
            "avgPrice": data.get("avg_price") or data.get("price"),
            "status": data.get("status") or data.get("state"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                return self.error_message
            orderStatus = self.get_order(symbol, orderId)
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status == "filled":
                    return orderStatus
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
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

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderId = self._extract_order_id(placeOrder)
            if not orderId:
                break
            orderStatus = self.get_order(symbol, orderId)
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status == "filled":
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur = orderStatus.get("price") if isinstance(orderStatus, dict) else None
                if cur is not None and float(tempPrice) != float(cur):
                    replaceOrder = self.modify_order(
                        symbol, common.float_to_str(tempPrice), common.float_to_str(qty),
                        orderId, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus


if __name__ == "__main__":
    import env
