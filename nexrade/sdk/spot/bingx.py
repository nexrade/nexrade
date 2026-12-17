import inspect
import os
import sys
from pathlib import Path
from typing import Any, Dict
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
import math
import random
import re
import requests

from nexrade.utils import common
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.bingx import BingXSpotApi
from nexrade.utils.normalize import clean_symbol
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# BingX spot depth accepts any integer ``limit`` in 1..1000 (docs: "default
# 20, max 1000"). A live probe returned exactly the requested count for 1/3/7/
# 15/150/500/1000 and only rejected 2000 with "limit must be between 0 and
# 1000".
_BINGX_MAX_BOOK_LEVEL = 1000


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
    # Sources cross-checked 2026-10-22: the official BingX docs-v3 error
    # reference (https://bingx-api.github.io/docs-v3/#/en/info — the SPA bundle
    # renders five separate tables: http / gateway / futures / spot / account;
    # the SPOT and ACCOUNT tables are the ones that apply here), bingx
    # exception map (which still carries the legacy v2 800xx codes), and this
    # file's pre-migration _default_handle_error skip vocabulary (kept
    # verbatim, nothing removed).
    'exceptions': {
        # Official HTTP-level codes
        '400': (INVALID_ORDER, GENERAL_ERROR),          # Bad Request — invalid request format
        '401': (AUTHENTICATION, GENERAL_ERROR),         # Unauthorized — invalid API Key
        '403': (PERMISSION_DENIED, GENERAL_ERROR),      # Forbidden — no access to the resource
        '404': (OPERATION_FAILED, GENERAL_ERROR),       # Not Found — the resource does not exist
        # Gateway (shared by every product)
        '100001': (AUTHENTICATION, GENERAL_ERROR),      # signature verification failed
        '100004': (PERMISSION_DENIED, GENERAL_ERROR),   # API key lacks trading permission
        '100205': (OPERATION_FAILED, GENERAL_ERROR),    # REPEAT_REQUEST (universal status code)
        '100400': (INVALID_ORDER, GENERAL_ERROR),       # routing error / illegal argument
        '100401': (AUTHENTICATION, GENERAL_ERROR),      # AUTHENTICATION_FAIL (universal status code)
        '100404': (ORDER_NOT_FOUND, CANCEL_ERROR),      # spot table: order does not exist
        '100412': (AUTHENTICATION, GENERAL_ERROR),      # request missing the signature parameter
        '100413': (AUTHENTICATION, GENERAL_ERROR),      # API Key incorrect or missing
        '100414': (AUTHENTICATION, GENERAL_ERROR),      # risk-control check fail (: AccountSuspended)
        '100419': (PERMISSION_DENIED, GENERAL_ERROR),   # IP not in the API Key whitelist
        # The gateway table reads 100421 as a clock-skew error, but the SPOT
        # table (and  observed msg, "This pair is currently restricted
        # from API trading") reads it as a pair-level rejection — the spot
        # meaning is the one that applies here.
        '100421': (BAD_SYMBOL, GENERAL_ERROR),
        # Spot trading errors
        '100202': (INSUFFICIENT_FUNDS, TRADE_ERROR),    # account balance / assets insufficient
        '100204': (OPERATION_FAILED, GENERAL_ERROR),    # requested data not found
        '100440': (INVALID_PRICE, TRADE_ERROR),         # order price deviates too far from market
        '100441': (PERMISSION_DENIED, GENERAL_ERROR),   # account abnormal / advanced KYC required
        '100490': (BAD_SYMBOL, GENERAL_ERROR),          # spot trading pair offline
        '101402': (PERMISSION_DENIED, GENERAL_ERROR),   # account not permitted for this pair
        # Account / wallet errors
        '100403': (PERMISSION_DENIED, GENERAL_ERROR),   # endpoint restricted to main accounts
        '100437': (BAD_SYMBOL, GENERAL_ERROR),          # coin does not exist / deposit-address query failed
        '100450': (OPERATION_FAILED, GENERAL_ERROR),    # account info incorrect (invalid sub-account UID)
        # Futures codes that a spot call can still surface ( map is
        # shared across products); kept so the class stays right if they land.
        '101204': (INSUFFICIENT_MARGIN, TRADE_ERROR),   # insufficient margin to place the order
        '109400': (INVALID_ORDER, GENERAL_ERROR),       # invalid request parameters
        '109418': (BAD_SYMBOL, GENERAL_ERROR),          # trading pair offline
        '109421': (ORDER_NOT_FOUND, CANCEL_ERROR),      # the specified order does not exist
        '109425': (BAD_SYMBOL, GENERAL_ERROR),          # trading pair does not exist / unsupported
        '110425': (INVALID_SIZE, TRADE_ERROR),          # size violates the contract precision / step
        # Legacy v2 business codes (still seen live;  keeps mapping them)
        '80001': (OPERATION_FAILED, GENERAL_ERROR),     # request failed
        '80012': (INSUFFICIENT_MARGIN, TRADE_ERROR),    # margin is not enough (nested Code:101253)
        '80014': (INVALID_ORDER, GENERAL_ERROR),        # invalid parameter
        '80016': (ORDER_NOT_FOUND, CANCEL_ERROR),       # order does not exist
        '80017': (POSITION_NOT_FOUND, TRADE_ERROR),     # position does not exist
        #  text keys (transfer-family errors the venue returns as free text)
        'illegal transferType': (INVALID_ORDER, TRADE_ERROR),
        'Insufficient assets': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Pre-existing text keys from the old _default_handle_error — kept
        # verbatim. They stay LAST: 'Order does not exist' is a substring of
        # several messages and would otherwise swallow the numeric codes
        # above (the matcher returns the FIRST key that matches).
        'INSUFFICIENT_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INVALID_PARAMETER': (OPERATION_FAILED, TRADE_ERROR),
        'Order does not exist': (OPERATION_FAILED, TRADE_ERROR),
    },
    # Deliberately omitted -> retry (the venue asks the caller to back off
    # and retry, or the fault is transient): 418 (IP auto-banned after 429 —
    # hammering it again makes the ban worse), 429, 500, 504, 100410 (rate
    # limit — "retry after the cooldown period"), 100500/100503/109500/110500
    # (server busy / internal server error), and the legacy 100503 SERVER_BUSY.
}

class BingXSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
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
            'get_all_orders': 100,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.testnet = config.get('testnet', False)
        # Eager get_precision() warm-up; trades startup time for hot-path latency.
        self.create_symbol_details = config.get('create_symbol_details', False)
        self.save_header = config.get('save_header', False)
        self.redis_index = config.get('redis_index', 0)
        self.redis_cache = resolve_cache(config)
        # Reserved attribute — shared strategy code expects it to exist.
        self.qtyPrecisions = {}
        self.session_unauth = BingXSpotApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet, save_header=self.save_header)
        self.session_auth = BingXSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet, save_header=self.save_header)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        # BingX envelope: {"code": 0, ...}. `code` is an int for every spot
        # v1 route but  reads it via safeString, so tolerate "0" too.
        if isinstance(json, dict) and 'code' in json:
            if str(json['code']) != '0':
                return False
            # Enveloped orderbook payload: empty books must be rejected.
            data = json.get('data')
            if isinstance(data, dict) and 'bids' in data and 'asks' in data:
                return len(data.get('bids', [])) > 0 and len(data.get('asks', [])) > 0
            return True
        # Orderbook payload: empty books must be rejected.
        if isinstance(json, dict) and 'bids' in json and 'asks' in json:
            return len(json.get('bids', [])) > 0 and len(json.get('asks', [])) > 0
        if isinstance(json, list) and len(json) > 0 and isinstance(json[0], dict):
            return True
        return False

    # ── internal helpers ────────────────────────────────────────────────
    def _clamp_book_level(self, limit):
        """BingX depth ``limit`` accepts **any** integer in 1..1000.

        The endpoint docs only state "default 20, max 1000" and a live probe
        confirms limit=1/3/7/15/150/500/1000 all round-trip exactly; only
        values above 1000 are rejected (``100400 limit must be between 0 and
        1000``). An older discrete set {5,10,20,50,100,500,1000} silently
        downgraded e.g. a request for 150 levels to 100.
        """
        try:
            requested = int(limit)
        except (TypeError, ValueError):
            return 20
        return max(1, min(requested, _BINGX_MAX_BOOK_LEVEL))

    def _balance_rows(self, response):
        """``account/balance`` nests balances one level down: ``data.balances``."""
        data = response.get('data', {}) if isinstance(response, dict) else {}
        if isinstance(data, dict):
            return data.get('balances') or []
        return data if isinstance(data, list) else []

    def _order_rows(self, response):
        """``openOrders`` / ``historyOrders`` return ``data.orders``, not ``data``.

        Iterating ``response['data']`` directly walks the *dict keys* (the
        string ``'orders'``), which then blows up on ``row['symbol']``.
        """
        data = response.get('data', {}) if isinstance(response, dict) else {}
        if isinstance(data, dict):
            return data.get('orders') or []
        return data if isinstance(data, list) else []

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
#         elif func == 'place_order':
#             if "INSUFFICIENT_BALANCE" in str(error):
#                 return self.skip_message
#             if "INVALID_PARAMETER" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_order':
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        if not symbol:
            return symbol
        # Idempotent: already-wire form (contains '-') is returned as-is.
        if '-' in symbol:
            return symbol
        # Longest-first match so 'USDT' wins over 'USD' on the same tail.
        for quote in ('USDT', 'USDC', 'USD', 'BTC', 'ETH', 'TRY'):
            if symbol.endswith(quote) and len(symbol) > len(quote):
                return f"{symbol[:-len(quote)]}-{quote}"
        return symbol

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '' or float(bid) >= float(ask):
                        return 0, 0
                    return bid, ask
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
                
            data = response.get('data', {})
            bids = data.get('bids', [])
            asks = data.get('asks', [])
            if not bids or not asks:
                return 0, 0
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
            if bid >= ask:
                return 0,0
                
            # Save to cache
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            
            return bid ,ask
            
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            # BingX expects milliseconds; ``_to_ms`` accepts seconds, ms, or datetime.
            params = {
                "symbol": re_symbol,
                "interval": timeframe,
                "startTime": self._to_ms(start_time),
                "endTime": self._to_ms(end_time),
                "limit": limit
            }

            response = self.session_unauth.get_candlesticks(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "limit": limit,
            }
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('time', 0))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('quoteVolume', 0))
                else:
                    # BingX arrays are [openTime, open, high, low, close,
                    # volume, closeTime, quoteVolume] — index 6 is the close
                    # timestamp, index 7 is the quote volume.
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5])
                    qv = float(c[7]) if len(c) > 7 else 0.0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            response = self.session_unauth.get_symbols()
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_currencies(self, delay=-1):
        """Get the symbol list as currency info.

        BingX spot has no public coin/withdraw-status endpoint, so this wraps
        get_symbols (same idiom as Bitrue wrapping get_exchange_info). Coins
        listed as base/quote in data.symbols[] are supported by the exchange.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_unauth.get_symbols()
            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "",
                response,
                99999
            )
            return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            # Public endpoint accepts only optional ``symbol``.
            response = self.session_unauth.get_tickers(params={})

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "",
                response,
                9999
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [self.normalize_ticker_record(r) for r in records]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []


    def get_precision(self, symbol=None, delay=999):
        """Get trading precision details for all symbols.

        Args:
            symbol: specific symbol to return (default: all symbols).
            delay: cache delay in seconds (default: 999).

        Live-verified notes (``GET /openApi/spot/v1/common/symbols``):

        * ``tickSize``/``stepSize`` arrive as JSON numbers and often in
          scientific notation (``1e-05``, ``1e-06``), so the decimal count
          must come from :func:`common.decimals_from_step` -- a
          ``str(float(...))`` round-trip collapses ``1e-05`` to ``"1e-05"``
          and reports **0** decimals. Doing that rounds BTC quantities to
          integers and every ``1e-05``-tick price to whole units.
        * ``status``: 0 offline, 1 online, 5 pre-open, 10 accessed,
          25 suspended, 29 pre-delisted, 30 delisted. Only ``1`` serves live
          market data (0/10 answer ``100204 symbol is not found``; 25 has a
          book but the docs define it as "suspended").
        * ``apiStateBuy`` / ``apiStateSell`` are the API order gates; 37 of
          the 649 online symbols have them both false, so they must be part
          of ``allowTradingAPI``.
        * ``minQty`` is documented as **deprecated** ("minQty =
          minNotional/price") and the returned snapshot is stale -- only
          44/648 online symbols actually match ``minNotional/price``. It is
          kept as a floor but combined with the live notional.

        ``symbol`` accepts either the native (``BTC-USDT``) or unified
        (``BTCUSDT``) spelling; keys are always unified. Unknown symbols
        return ``{}``.
        """
        wanted = clean_symbol(symbol) if symbol else None
        symbol_details = self.get_symbol_details(delay)

        config = {}
        if not self.is_success(symbol_details):
            return config

        # minNotional is the authoritative minimum order value, so the matching
        # base-qty floor needs a live price. One cached ticker call covers all
        # symbols; fall back to the (deprecated) minQty when no price is found.
        prices = {}
        tickers = self.get_tickers(9999)
        if self.is_success(tickers):
            for row in (tickers.get('data') or []):
                if isinstance(row, dict) and row.get('symbol'):
                    try:
                        prices[row['symbol'].replace('-', '').upper()] = float(row.get('lastPrice') or 0)
                    except (TypeError, ValueError):
                        pass

        for info in symbol_details['data']['symbols']:
            current_symbol = info['symbol'].replace("-", "")

            price_precision = common.decimals_from_step(info['tickSize'])
            qty_precision = common.decimals_from_step(info['stepSize'])

            min_step = float(info['stepSize'])
            min_qty = float(info['minQty'])
            price = prices.get(current_symbol, 0)
            if price > 0 and min_step > 0:
                # ``minQty`` is deprecated and its snapshot is stale (BTC
                # still reports 0.0001826 from a $5 notional at ~$27k),
                # so derive the floor from the live notional instead — but
                # round UP to the step, otherwise price*qty lands just under
                # minNotional and the venue rejects the order.
                min_qty = math.ceil(
                    float(info['minNotional']) / price / min_step
                ) * min_step
            elif min_step > 0:
                # Offline pair (no ticker): the reported minQty is still a
                # deprecated snapshot — align it to the step so the value is
                # a placeable order size.
                min_qty = math.ceil(min_qty / min_step) * min_step
            if min_step > 0:
                # Trim float noise so the value is an exact multiple of the
                # step (e.g. 70.23000000000001 -> 70.23).
                min_qty = round(min_qty, common.decimals_from_step(min_step))

            precision_info = {
                'mintradeAmount': float(info['minNotional']),
                'mintradingQty': min_qty,
                'minStepQty': min_step,
                'minStepPrice': float(info['tickSize']),
                'qtyPrecision': qty_precision,
                'pricePrecision': price_precision,
                'allowTradingAPI': (
                    info.get('status') == 1
                    and bool(info.get('apiStateBuy'))
                    and bool(info.get('apiStateSell'))
                ),
            }

            if wanted:
                if current_symbol == wanted:
                    return {current_symbol: precision_info}
            else:
                config[current_symbol] = precision_info

        return config

    def get_account_wallet(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key('')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            response = self.session_auth.get_account_balances()
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
self._user_key(''),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return float(cache_dict['value']['balance']), float(cache_dict['value']['available'])
        
        try:
            response = self.get_account_wallet(delay)

            if self.is_success(response):
                # ``/account/balance`` returns ``data: {balances: [...]}``,
                # not a bare list.
                for item in self._balance_rows(response):
                    if item['asset'] == token:
                        result = (float(item['free']) + float(item['locked'])), float(item['free'])
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': str(result[0]), 'available': str(result[1])},
                            9999
                        )
                        return result
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            normalized_type = order_type.upper()
            params = {
                "symbol": re_symbol,
                "quantity": str(size),
                "side": side.upper(),
                "type": normalized_type,
                # Place-order field is ``newClientOrderId``; sending
                # ``clientOrderId`` (the *cancel* spelling) is silently
                # dropped, so ids generated here never reach the exchange.
                "newClientOrderId": client_oid
            }
            # BingX V1 spot MARKET rejects ``price`` and ``timeInForce``.
            if normalized_type == 'LIMIT':
                params["price"] = str(price)
                params["timeInForce"] = force.upper()

            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "orderId": order_id
            }
            if client_oid:
                # Cancel/query use ``clientOrderID`` (capital D), not the
                # ``clientOrderId`` spelling used on place.
                params['clientOrderID'] = client_oid

            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=None, client_oids=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            # ``cancelOrders`` requires ``symbol`` and takes the ids as ONE
            # comma-joined string (docs payload: "1735964997957275648,..."),
            # not a JSON array. The client-id key is ``clientOrderIDs``.
            if order_ids:
                params = {"symbol": re_symbol, "orderIds": ",".join(str(i) for i in order_ids)}
            elif client_oids:
                params = {"symbol": re_symbol, "clientOrderIDs": ",".join(str(i) for i in client_oids)}
            else:
                raise Exception("No order IDs or client order IDs provided")

            response = self.session_auth.batch_cancel_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol
            }
            if order_id:
                params['orderId'] = order_id
            if client_oid:
                params['clientOrderID'] = client_oid

            response = self.session_auth.get_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
                
            response = self.session_auth.get_open_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "startTime": self._to_ms(start_time),
                "endTime": self._to_ms(end_time),
                # historyOrders paginates with ``pageSize``/``pageIndex``;
                # a ``limit`` key is silently ignored by the server.
                "pageSize": limit
            }

            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list, batch_mode='single'):
        try:
            for order in order_list:
                order['symbol'] = self.reformat_symbol(symbol)

            # batchOrders takes the array under ``data``, not ``orders``.
            response = self.session_auth.batch_orders({"data": order_list})
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''is_custom == True  => oid = strategy'''
        '''is_custom == False => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        # BingX newClientOrderId: "Only letters, numbers and _", max 40 chars.
        # convert_to_base64_short base64s anything non-alphanumeric, then the
        # sub drops the "-" that survives in "BTC-USDT".
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]
        cleaned_symbol = common.convert_to_base64_short(symbol.replace("$", ""))
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_]', '', cleaned_symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]
    
    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                self.sleep_custom(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                self.sleep_custom(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                self.sleep_custom(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)

            all_order = self.get_open_orders()
            if not self.is_success(all_order):
                self.sleep_custom(0.5)
                continue

            count_same_price = 0
            for single_order in self._order_rows(all_order):
                if single_order.get('symbol') not in [symbol, re_symbol]:
                    continue
                if float(single_order.get('price') or 0) == float(ask_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "SELL", [], 0, skip_text_id or "LOCKTR", all_order)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                self.sleep_custom(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_order = self.get_open_orders()
            if not self.is_success(all_order):
                self.sleep_custom(0.5)
                continue

            count_same_price = 0
            for single_order in self._order_rows(all_order):
                if single_order.get('symbol') not in [symbol, re_symbol]:
                    continue
                if float(single_order.get('price') or 0) == float(bid_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            # NB: ``"LOCKTR"`` must be passed positionally — omitting it binds
            # ``all_order`` to ``skip_text_id`` and silently drops the cache.
            self.cancel_side_orders(symbol, "BUY", [], 0, skip_text_id or "LOCKTR", all_order)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", orders_id=None, skip_price=0, skip_text_id="LOCKTR", all_order=None):
        # ``orders_id=[]`` / ``all_order={}`` were shared mutable defaults:
        # ``orders_id.append(...)`` below would leak cancelled ids into every
        # later call that omitted the argument.
        orders_id = list(orders_id or [])
        if not all_order:
            all_order = self.get_open_orders(symbol)

        if not self.is_success(all_order):
            self.sleep_custom(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        if not orders_id:
            # BingX returns client ids as ``clientOrderID``; older payloads
            # used ``clientOrderId``, and the exchange normalises them to
            # lower-case — so the prefix test must be case-insensitive.
            # Mirrors the symbol cleaning in ``create_client_oid`` so
            # ``BTC-USDT`` and ``BTCUSDT`` both match the generated id.
            oid_prefix = common.convert_to_base64_short(symbol.replace("$", ""))
            oid_prefix = re.sub(r'[^0-9a-zA-Z_]', '', oid_prefix).lower()
            count_same_price = 0
            for single_order in self._order_rows(all_order):
                if single_order.get('symbol') not in [symbol, re_symbol]:
                    continue

                if single_order.get('side', '').upper() != side.upper():
                    continue
                client_oid = single_order.get('clientOrderID') or single_order.get('clientOrderId')
                if client_oid:
                    # ``create_client_oid`` always prefixes the symbol; use
                    # startswith so OIDs that embed it as a substring don't
                    # get incorrectly skipped.
                    client_oid = str(client_oid).lower()
                    if oid_prefix and not client_oid.startswith(oid_prefix):
                        continue
                    if str(skip_text_id).lower() in client_oid:
                        continue

                if float(single_order.get('price') or 0) == skip_price and count_same_price == 0:
                    count_same_price += 1
                    continue

                if single_order.get('side', '').upper() == side.upper():
                    orders_id.append(single_order['orderId'])

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                # BingX cancelOrders takes up to 50 ids per call.
                cancel_status = self.cancel_orders(symbol, orders_id[:50])
                self.sleep_custom(1)

    def get_my_trades(self, symbol, limit=500, delay=-1):
        # BingX caps myTrades at 500 rows (docs: "limit=500").
        limit = max(1, min(int(limit or 500), 500))
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'limit': limit
            }
            
            response = self.session_auth.get_trade_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol),
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        price = {}
        
        if self.is_success(ticker):
            for item in ticker.get('data', []):
                symbol = item['symbol'].replace('-', '')
                price[symbol] = float(item.get('lastPrice', 0))
                
        if self.is_success(balances):
            for item in self._balance_rows(balances):
                if item['asset'] in skip_token:
                    continue

                if item['asset'] == 'USDT':
                    total += (float(item['free']) + float(item['locked']))
                    usdt = float(item['free'])
                else:
                    temp_symbol = item['asset'] + 'USDT'
                    # NB: ``dict.get``'s default is evaluated eagerly — call
                    # get_price only when the ticker map has no such pair.
                    quote_price = price.get(temp_symbol)
                    if not quote_price:
                        quote_price = self.get_price(temp_symbol)
                    amount = quote_price * (float(item['free']) + float(item['locked']))
                    assets[item['asset']] = amount
                    total += amount
                    
        return total, usdt, assets
            

    def get_orderbook(self, symbol, limit=150, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'limit': self._clamp_book_level(limit)
            }
            
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {'symbol': re_symbol, 'limit': self._clamp_book_level(limit)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', response)
            bids = [[float(b[0]), float(b[1])] for b in data.get('bids', [])]
            asks = [[float(a[0]), float(a[1])] for a in data.get('asks', [])]
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            re_symbol = self.reformat_symbol(symbol)
            # Trades max out at 500 rows (docs: "default 100, max 500"; a
            # live probe returned 500 for limit=500 and 500 for limit=1000,
            # i.e. the server silently truncates above that).
            params = {
                'symbol': re_symbol,
                'limit': max(1, min(int(limit), 500))
            }

            response = self.session_unauth.get_trades(params)

            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)


    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp', trade.get('ts', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)

                    normalized.append({
                        'price': price,
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '':
                        return 0
                    if float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
        
            data = response.get('data', {})
            bids = data.get('bids', [])
            asks = data.get('asks', [])
            if not bids or not asks:
                return 0  
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            if bid >= ask:
                return 0
                
            # Save to cache
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return  ask if is_ask else bid
            
        except Exception as e:
            return self.log_error(e)
        
if __name__ == "__main__":
    # import env
    import time

    import numpy as np
    
    spot_client =BingXSpotSdk({})
    print (spot_client.get_tickers_normalize())
    ticker=spot_client.get_tickers()
    # orderbook=spot_client.get_orderbook("BTCUSDT","100")
    b,a = spot_client.get_bid_ask("STOPUSDT")

    print (b,a)

BingXSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
