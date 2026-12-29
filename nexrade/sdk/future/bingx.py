import math
import os
import sys

import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root (nexrade/sdk/future -> repo root)
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.bingx import BingXFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# BingX perpetual swap kline `interval` accepts the canonical nexrade strings
# verbatim ("1m", "5m", "1h", "1d", ...), so the map is identity.
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# BingX swap order `status` is a string (live-verified via  swap samples:
# 'NEW', 'PENDING', 'PARTIALLY_FILLED', 'FILLED', 'CANCELED'/'CANCELLED').
# 'RUNNING' covers collect/order-algo payloads; 'FAILED' is  canceled
# bucket. The old numeric-code fallbacks ('1'..'5') were Binance spot legacy
# and matched nothing BingX emits.
_FILLED_STATUS = {'FILLED'}
_CANCEL_STATUS = {'CANCELED', 'CANCELLED', 'REJECTED', 'EXPIRED', 'FAILED'}
_OPEN_STATUS = {'NEW', 'PENDING', 'PARTIALLY_FILLED', 'LIVE', 'PENDING_NEW', 'ACCEPTED', 'RUNNING'}

# BingX swap depth accepts ONLY these levels — a live sweep of 1..60 plus
# 100/150/200/300/500/1000 shows every other value rejected with
# ``109400 Invalid parameters, err:limit``. (Spot is laxer and takes any
# integer 1..1000; swap is not.) The SDK's own default of 150 was therefore
# always rejected, returning the error sentinel on every call.
_BINGX_DEPTH_LEVELS = [5, 10, 20, 50, 100, 500, 1000]


def  _clamp_depth_level(limit):
    """Snap a requested depth to the largest allowed BingX swap level.

    Floored at the smallest allowed level (5) so a caller asking for 1-3
    still gets a usable book instead of an error.
    """
    try:
        requested = int(limit)
    except (TypeError, ValueError):
        return 20
    for level in reversed(_BINGX_DEPTH_LEVELS):
        if level <= requested:
            return level
    return _BINGX_DEPTH_LEVELS[0]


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
    # Sources cross-checked 2026-10-22: the official BingX docs-v3 error
    # reference (https://bingx-api.github.io/docs-v3/#/en/info — the SPA bundle
    # renders five separate tables: http / gateway / futures / spot / account;
    # the HTTP, GATEWAY and FUTURES tables are the ones that apply here),
    # bingx exception map (which still carries the legacy v2 800xx
    # codes), and this file's pre-migration _default_handle_error skip
    # vocabulary (kept verbatim below, nothing removed).
    'exceptions': {
        # Official HTTP-level codes (4xx/5xx families the docs tabulate)
        '400': (INVALID_ORDER, GENERAL_ERROR),          # Bad Request — invalid request format
        '401': (AUTHENTICATION, GENERAL_ERROR),         # Unauthorized — invalid API Key
        '403': (PERMISSION_DENIED, GENERAL_ERROR),      # Forbidden
        '404': (OPERATION_FAILED, GENERAL_ERROR),       # Not Found
        # Auth / request-validity (100001-1004xx)
        '100001': (AUTHENTICATION, GENERAL_ERROR),      # signature verification failed
        '100004': (PERMISSION_DENIED, GENERAL_ERROR),   # API key lacks trading permission
        '100205': (OPERATION_FAILED, GENERAL_ERROR),    # REPEAT_REQUEST (legacy v2 universal code)
        '100400': (INVALID_ORDER, GENERAL_ERROR),       # request parameter error / resource not found
        '100401': (AUTHENTICATION, GENERAL_ERROR),      # AUTHENTICATION_FAIL (legacy v2 universal code)
        '100404': (OPERATION_FAILED, GENERAL_ERROR),    # API path does not exist / wrong method
        #   (the docs-v3 SPOT table reuses 100404 for "order does not exist";
        #   the futures error reference routes order-level misses to 109421/80016,
        #   so the generic reading — path/method — is the one mapped here)
        '100412': (AUTHENTICATION, GENERAL_ERROR),      # request missing the signature parameter
        '100413': (AUTHENTICATION, GENERAL_ERROR),      # API key incorrect or missing
        '100414': (AUTHENTICATION, GENERAL_ERROR),      # risk-control check fail (: AccountSuspended)
        '100419': (PERMISSION_DENIED, GENERAL_ERROR),   # IP not in the API key whitelist
        '100421': (AUTHENTICATION, GENERAL_ERROR),      # null timestamp / clock skew (persistent — skip)
        #   (the docs-v3 SPOT table reuses 100421 for "request rejected / pair
        #   restricted from API trading"; the futures reading — timestamp — is
        #   the one mapped here)
        '100204': (OPERATION_FAILED, GENERAL_ERROR),    # requested data not found (symbol/data missing)
        '100440': (INVALID_PRICE, TRADE_ERROR),         # order price deviates too far from market (price protection)
        # Balance / margin / position (1002xx-101xxx)
        '100202': (INSUFFICIENT_FUNDS, TRADE_ERROR),    # account balance insufficient
        '101201': (INVALID_LEVERAGE, TRADE_ERROR),      # position too large for the requested leverage
        '101202': (INVALID_COST, TRADE_ERROR),          # order value below contract minimum
        '101204': (INSUFFICIENT_MARGIN, TRADE_ERROR),   # insufficient margin to place the order
        '101205': (POSITION_NOT_FOUND, TRADE_ERROR),    # no position to close
        '101206': (INSUFFICIENT_FUNDS, TRADE_ERROR),    # available balance insufficient
        '101209': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),   # max position value for the current leverage reached
        '101210': (PERMISSION_DENIED, GENERAL_ERROR),   # restricted region / account abnormal
        '101211': (INVALID_PRICE, TRADE_ERROR),         # order price outside allowed range
        '101212': (INSUFFICIENT_FUNDS, TRADE_ERROR),    # balance insufficient for this order
        '101215': (POST_ONLY_REJECTED, TRADE_ERROR),    # post-only cancelled (would have crossed)
        '101222': (INVALID_LEVERAGE, TRADE_ERROR),      # current leverage risk too high
        '101253': (INSUFFICIENT_MARGIN, TRADE_ERROR),   # insufficient margin (incl. adjustable)
        '101290': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # reduce-only exceeds current position size
        '101400': (INVALID_ORDER, TRADE_ERROR),         # order parameter validation failed
        # Trade-gating (leverage limits, suspended pairs, order/position caps)
        '101414': (INVALID_LEVERAGE, TRADE_ERROR),      # leverage exceeds limit
        '101415': (BAD_SYMBOL, GENERAL_ERROR),          # pair suspended from opening positions
        '101419': (INVALID_ORDER, TRADE_ERROR),         # pending orders reached the upper limit
        '101429': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),   # order exceeds the position limit
        '101434': (INVALID_ORDER, TRADE_ERROR),         # trial-fund account: both-side positions not allowed
        '101460': (INVALID_PRICE, TRADE_ERROR),         # long price must exceed est. liquidation price
        '101461': (INVALID_PRICE, TRADE_ERROR),         # short price must be below est. liquidation price
        '101479': (INVALID_ORDER, TRADE_ERROR),         # position not in isolated margin mode
        '101481': (OPERATION_FAILED, TRADE_ERROR),      # clientOrderID already used
        '101483': (PERMISSION_DENIED, GENERAL_ERROR),   # advanced KYC required
        '101484': (PERMISSION_DENIED, GENERAL_ERROR),   # restricted region / advanced KYC required
        '101485': (INVALID_SIZE, TRADE_ERROR),          # closing size below minimum
        '102201': (INSUFFICIENT_MARGIN, TRADE_ERROR),   # fill would push assets negative
        # Account-mode switches (position mode etc.)
        '104103': (OPERATION_FAILED, GENERAL_ERROR),    # cannot switch position mode with positions/open orders
        '104108': (OPERATION_FAILED, GENERAL_ERROR),    # one-way mode has no separate isolated margin
        '104414': (PERMISSION_DENIED, GENERAL_ERROR),   # feature unavailable to copy-trading lead traders
        # Request-parameter family (109xxx)
        '109201': (OPERATION_FAILED, TRADE_ERROR),      # same order number submitted twice in a short period
        '109400': (INVALID_ORDER, GENERAL_ERROR),       # invalid request params (symbol format, depth limit...)
        '109417': (BAD_SYMBOL, GENERAL_ERROR),          # pair in pre-launch status
        '109418': (BAD_SYMBOL, GENERAL_ERROR),          # pair offline (order via OpenAPI impossible)
        '109420': (POSITION_NOT_FOUND, TRADE_ERROR),    # no position for the symbol
        '109421': (ORDER_NOT_FOUND, CANCEL_ERROR),      # order does not exist (filled/cancelled/wrong id)
        '109425': (BAD_SYMBOL, GENERAL_ERROR),          # trading pair does not exist / unsupported
        '109430': (OPERATION_FAILED, GENERAL_ERROR),    # pending TWAP orders block the request
        '110203': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # available amount to close insufficient
        '110206': (INVALID_ORDER, TRADE_ERROR),         # TP/SL order count at maximum
        '110280': (BAD_SYMBOL, GENERAL_ERROR),          # pair suspended from opening positions
        '110284': (NOT_SUPPORTED, TRADE_ERROR),         # guaranteed stop loss unsupported for this pair/account
        '110287': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),   # max position value for the current leverage reached
        # Order/TP-SL parameter family (1104xx-1105xx)
        '110400': (INVALID_ORDER, TRADE_ERROR),         # order params invalid (price/quantity ...)
        '110402': (INVALID_PRICE, TRADE_ERROR),         # price below minimum
        '110406': (OPERATION_FAILED, TRADE_ERROR),      # SL order already exists for the position
        '110407': (OPERATION_FAILED, TRADE_ERROR),      # TP order already exists for the position
        '110411': (INVALID_PRICE, TRADE_ERROR),         # long SL price must be below current price
        '110412': (INVALID_PRICE, TRADE_ERROR),         # short SL price must be above current price
        '110413': (INVALID_PRICE, TRADE_ERROR),         # long TP price must be above current price
        '110414': (INVALID_PRICE, TRADE_ERROR),         # short TP price must be below current price
        '110415': (INVALID_PRICE, TRADE_ERROR),         # trailing-stop callback rate below minimum
        '110418': (INVALID_PRICE, TRADE_ERROR),         # trailing-stop distance exceeds maximum
        '110419': (INVALID_PRICE, TRADE_ERROR),         # short trailing activation vs Last/Mark
        '110420': (INVALID_PRICE, TRADE_ERROR),         # long trailing activation vs Last/Mark
        '110422': (INVALID_SIZE, TRADE_ERROR),          # order size below per-order minimum
        '110424': (INSUFFICIENT_FUNDS, TRADE_ERROR),    # order size exceeds available balance
        '110425': (INVALID_SIZE, TRADE_ERROR),          # size violates contract precision / step size
        '110426': (INVALID_ORDER, TRADE_ERROR),         # submitted order params invalid
        '110427': (INVALID_PRICE, TRADE_ERROR),         # SL limit price below allowed minimum
        '110428': (INVALID_PRICE, TRADE_ERROR),         # SL limit price above allowed maximum
        '112414': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),   # total position amount at platform limit
        # Account-scope / spot-leaked codes (kept for hot-portfolio coverage)
        '100403': (PERMISSION_DENIED, GENERAL_ERROR),   # endpoint restricted to main accounts
        '100437': (BAD_SYMBOL, GENERAL_ERROR),          # coin does not exist (deposit-address queries)
        '100441': (PERMISSION_DENIED, GENERAL_ERROR),   # account abnormal / advanced KYC required
        '100450': (OPERATION_FAILED, GENERAL_ERROR),    # account info incorrect (invalid sub-account UID)
        '100490': (BAD_SYMBOL, GENERAL_ERROR),          # spot trading pair offline
        '101402': (PERMISSION_DENIED, GENERAL_ERROR),   # account not permitted for this pair
        # Legacy v2 business codes (still seen live;  keeps mapping them)
        '80001': (OPERATION_FAILED, GENERAL_ERROR),     # request failed
        '80012': (INSUFFICIENT_MARGIN, TRADE_ERROR),    # margin is not enough (nested Code:101253)
        '80014': (INVALID_ORDER, GENERAL_ERROR),        # invalid parameter
        '80016': (ORDER_NOT_FOUND, CANCEL_ERROR),       # order does not exist
        '80017': (POSITION_NOT_FOUND, TRADE_ERROR),     # position does not exist
        #  text keys (transfer-family errors the venue returns as free
        # text). 'Insufficient assets' must come BEFORE the broad 'insufficient'
        # key below, or the broad one would swallow it.
        'transfertype': (INVALID_ORDER, GENERAL_ERROR),  # "illegal transferType"
        'illegal transferType': (INVALID_ORDER, GENERAL_ERROR),
        'Insufficient assets': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Pre-existing text keys from the old _default_handle_error (kept verbatim);
        # broad text keys stay LAST so the specific keys above are matched first.
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'min ': (OPERATION_FAILED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order does not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'zero': (OPERATION_FAILED, TRADE_ERROR),
    },
    # Deliberately omitted -> retry (the venue asks the caller to back off and
    # retry, or the fault is transient):
    #   http    — 418 (IP auto-banned after 429 — hammering it makes the ban
    #             worse), 429, 500, 504;
    #   gateway — 100410 (rate limit, "retry after the cooldown period"),
    #             100500 (system busy);
    #   futures — 101214 (funding-fee settlement in progress), 101219 (assets
    #             being processed), 101412 (account info changed — refresh and
    #             retry), 101413/104424 (non-trading hours — "retry during
    #             trading hours"), 109403/109429 (temporary risk-control
    #             throttle — fix the root cause, retry later), 109500 (internal
    #             server error), 109701 (network exception), 110500 (order
    #             system busy);
    #   legacy  — 100503 (SERVER_BUSY, per the v2 universal-status list).
}
class BingXFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.redis_cache = resolve_cache(config)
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
        self.testnet = config.get('testnet', False)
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
            'get_all_order': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        # BingX has no passphrase — same (api_key, secret) pair as the spot client.
        self.session_unauth = BingXFutureApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = BingXFutureApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        # BingX perpetual swap is always two-way: positionSide is LONG/SHORT
        # only (no BOTH), there is no reduceOnly parameter, and no endpoint
        # switches position mode. Hardcoded like grvt/kraken/xt rather than
        # read from config, because a caller passing False could not make
        # BingX behave one-way.
        self.is_hedge_mode = True

    # ── core infra ──────────────────────────────────────────────────────
    def is_success(self, json):
        if isinstance(json, dict):
            #  reads `code` via safeString, so tolerate "0" as well as 0.
            return str(json.get('code')) == '0'
        if isinstance(json, list):
            return True
        return False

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
#             err = str(error).lower()
#             if 'insufficient' in err or 'balance' in err:
#                 return self.skip_message
#             if 'no position' in err or ('position' in err and 'zero' in err):
#                 return self.skip_message
#             if 'minimum' in err or 'min ' in err:
#                 return self.skip_message
#             if 'leverage' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "order does not exist" in err or "not found" in err:
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── symbol format ───────────────────────────────────────────────────
    def reformat_symbol(self, symbol):
        """``BTCUSDT`` -> ``BTC-USDT`` (BingX swap uses a hyphenated symbol).
        Idempotent: a symbol that already contains ``-`` is returned unchanged.
        """
        if not symbol or '-' in symbol:
            return symbol
        return re.sub(r"(USDT|USDC)$", r"-\1", symbol)

    # ── small response helpers ──────────────────────────────────────────
    def _order_list(self, response):
        """Pull the list of orders out of a BingX open/history-orders response.

        BingX swap wraps in ``{'code':0,'data':[...]}``; ``openOrders`` /
        ``allOrders`` nest under ``data.orders``, a single order under
        ``data.order``, and ``allOpenOrders`` under ``data.success``.
        """
        if not isinstance(response, dict):
            return []
        data = response.get('data')
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ('orders', 'list', 'success', 'order', 'entrustedList'):
                value = data.get(key)
                if isinstance(value, list):
                    return value
                if isinstance(value, dict):
                    return [value]
        return []

    @staticmethod
    def _order_status_value(order):
        return str(order.get('status') or order.get('state') or '').upper()

    # ── market data ─────────────────────────────────────────────────────
    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 5}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data', {}) or {}
                bids = data.get('bids') or []
                asks = data.get('asks') or []
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 5}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data', {}) or {}
                bids = data.get('bids') or []
                asks = data.get('asks') or []
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': _clamp_depth_level(limit)}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': _clamp_depth_level(limit)}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', {}) or {}
            raw_bids = data.get('bids') or []
            raw_asks = data.get('asks') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # BingX rejects limit>1000 with 109400; the server returns up to
            # 1000 rows regardless, so cap rather than propagate the error.
            params = {'symbol': re_symbol, 'limit': max(1, min(int(limit), 1000))}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize market trades to ``[{price, quantity, timestamp, is_buyer_maker}, ...]``.

        BingX swap wraps trades in ``{'code':0,'data':[...]}``.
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
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side in ('sell', 's'))
                    normalized.append({
                        'price': float(trade.get('price', trade.get('p', 0))),
                        'quantity': float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('volume', 0))))),
                        'timestamp': int(trade.get('time', trade.get('timestamp', trade.get('ts', 0)))),
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'interval': timeframe, 'limit': limit}
            if start_time:
                params['startTime'] = self._to_ms(start_time)
            if end_time:
                params['endTime'] = self._to_ms(end_time)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            re_symbol = self.reformat_symbol(symbol)
            # Bypass get_klines and call the raw API directly (only inject
            # start/end when set — BingX rejects empty / 0 time params).
            params = {'symbol': re_symbol, 'interval': native_tf, 'limit': limit}
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', []) or []
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('time', 0))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('quoteVolume', c.get('turnover', 0)))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5])
                    qv = float(c[6]) if len(c) > 6 else 0.0
                if ts < 10**12:  # seconds -> ms
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_ticker({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade schema (empty list on error).

        BingX swap ``quote/ticker`` returns ``{'code':0,'data':[...]}``; each
        record carries ``symbol`` (``BTC-USDT``), ``lastPrice``, ``bidPrice``,
        ``askPrice``, ``highPrice``, ``lowPrice``, ``openPrice``, ``volume``,
        ``quoteVolume`` / ``turnover`` and ``priceChangePercent``. ``symbol`` is
        cleaned to ``BTCUSDT`` by ``normalize_ticker_record``.

        Include funding_rate and next_funding_time (epoch ms) only when the
        same native contract has a finite rate and an upcoming settlement.
        """
        try:
            def _funding():
                try:
                    response = self.session_unauth.get_premium_index({})
                    if not self.is_success(response):
                        return {}
                    return {q['symbol']: q for q in response.get('data') or []
                            if isinstance(q, dict) and isinstance(q.get('symbol'), str)
                            and q['symbol']}
                except Exception:
                    # Keep the book available if the supplementary feed fails.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    quote_vol_keys=('quoteVolume', 'turnover', 'qv', 'quote_volume', 'vv'),
                )
                if not rec:
                    continue
                normalized.append(rec)
                native = r.get('symbol')
                quote = funding.get(native) if isinstance(native, str) else None
                if not quote:
                    continue
                payment = self._next_funding_ms(quote.get('nextFundingTime'))
                rate = quote.get('lastFundingRate')
                if not payment or isinstance(rate, bool):
                    continue
                try:
                    rate = float(rate)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(rate):
                    continue
                rec.update(funding_rate=rate, next_funding_time=payment)
                mark = quote.get('markPrice')
                if mark is not None and not isinstance(mark, bool):
                    try:
                        mark = float(mark)
                        if 0 < mark < math.inf:
                            rec['mark_price'] = mark
                    except (TypeError, ValueError, OverflowError):
                        pass
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_funding_rate(self, symbol):
        """Fetch current funding rate / mark price for one USDT perpetual.

        Reads ``quote/premiumIndex`` (live-verified 2026-09): the current
        rate is ``lastFundingRate`` plus the NEXT settle ``nextFundingTime`` —
        the older ``quote/fundingRate`` endpoint returns settled history
        (``fundingTime`` already past) and has no next-settle field.
        Returns the raw API response; ``error_message`` on failure.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_premium_index({'symbol': re_symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 82950.1}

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
                'funding_rate': float(data.get('lastFundingRate', 0)),
                'next_funding_time': self._next_funding_ms(data.get('nextFundingTime')),
                'mark_price': float(data.get('markPrice', 0)),
            }
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Normalized precision dict keyed by the canonical (hyphen-stripped) symbol.

        BingX swap ``quote/contracts`` returns ``pricePrecision`` /
        ``quantityPrecision`` as integers directly, so they are used as-is;
        the step sizes are derived from those precisions (``10**-precision``).

        Live-verified field mapping (2026-10):
          - ``tradeMinUSDT`` (not ``minTradeAmount``) — min notional in USDT
          - ``tradeMinQuantity`` (not ``minTradeNum``) — min base qty
          - ``size`` — per-contract multiplier. It agrees with
            ``10**-quantityPrecision`` on 1242 of the 1246 live contracts, so
            it looks like the step; it is not one (see the note in
            ``_process_symbol_info``). Only 4 differ: SOL, YFI, UMA, ZBT.
          - ``status`` — integer: 1 = active, 25 = suspended/delisted
          - ``apiStateOpen`` — string ``"true"``/``"false"``: whether new
            orders are accepted via API (144 of 1246 contracts are ``"false"``,
            yet they still quote live market data)
          - ``apiStateClose`` — string ``"true"``/``"false"``: whether
            close-only is allowed via API

        ``allowTradingAPI`` requires **both** ``status == 1`` and
        ``apiStateOpen == "true"`` (897 contracts qualify): status 25 answers
        ``109415 "is pause currently"`` on every market read, while
        ``apiStateOpen == "false"`` still quotes a ticker but rejects orders.

        Contracts with ``status != 1`` are excluded (delisted). Keys are the
        UNIFIED symbol form with no separators (BTCUSDT). ``symbol=None``
        returns every active contract; a single symbol (BTCUSDT, btc_usdt or
        the native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.clean_symbol(native) if native else ''

        def _process_symbol_info(info):
            price_precision = int(info.get('pricePrecision', 0) or 0)
            qty_precision = int(info.get('quantityPrecision', 0) or 0)
            # apiStateOpen is a STRING "true"/"false", not a bool
            api_open = str(info.get('apiStateOpen', '')).lower() == 'true'
            status = info.get('status')
            # The tradable step is ``10 ** -quantityPrecision``, NOT ``size``.
            # ``size`` is the per-contract multiplier and agrees with the step
            # on 1242 of the 1246 live contracts, which is why it looks
            # authoritative; the four that differ are SOL (size 1, precision 2),
            # YFI (0.001 / 4), UMA (0.1 / 3) and ZBT (0.01 / 3). The trade tape
            # settles it: over 1000 recent prints on each, 100% are multiples
            # of ``10 ** -quantityPrecision`` while only 296-1000 are multiples
            # of ``size`` (YFI prints 0.0022, ZBT 312.105, SOL 16.60), and the
            # decimals always match ``quantityPrecision``. So ``quantity`` is
            # coin-denominated and ``size`` never constrains it; taking the step
            # from ``size`` would coarsen those four (SOL 1 instead of 0.01).
            step = common.format_decimal_price(qty_precision) if qty_precision else 1.0
            return {
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': common.format_decimal_price(price_precision) if price_precision else 0,
                'minStepQty': step,
                'sizeMultiplier': step,
                'tickSize': common.format_decimal_price(price_precision) if price_precision else 0,
                'mintradeUSDT': float(info.get('tradeMinUSDT', 0) or 0),
                'mintradingQty': float(info.get('tradeMinQuantity', 0) or 0),
                'maxtradingQty': None,
                'allowTradingAPI': api_open and status == 1,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('symbol') or info.get('contractName') or ''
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
        contracts = symbol_details.get('data', []) or []
        if isinstance(contracts, dict):
            contracts = contracts.get('contracts', contracts.get('list', []))
        items = contracts if isinstance(contracts, list) else []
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


    # ── account & positions ────────────────────────────────────────────
    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('data',), ('data', 'positions')],
            )
            out = []
            for r in records:
                try:
                    rec = self.normalize_position_record(
                        r,
                        side_keys=('positionSide', 'side'),
                        pnl_keys=('unrealizedProfit', 'unRealizedProfit', 'upl', 'unrealisedPnl'),
                        notional_keys=('positionValue', 'notional', 'value'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── orders ──────────────────────────────────────────────────────────
    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place an order.

        BingX is always two-way: ``positionSide`` accepts only ``LONG`` /
        ``SHORT``, there is no ``reduceOnly`` parameter, and no endpoint
        switches position mode. Closing keeps the leg and flips ``side``::

            open  / buy  LONG : side=BUY  & positionSide=LONG
            close / sell LONG : side=SELL & positionSide=LONG
            open  / sell SHORT: side=SELL & positionSide=SHORT
            close / buy  SHORT: side=BUY  & positionSide=SHORT

        ``is_hedge`` is accepted for interface parity with the other futures
        SDKs but has no effect, since BingX offers no alternative mode.
        """
        try:
            side = side.upper()
            re_symbol = self.reformat_symbol(symbol)
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = (prefix + re.sub(r'[^0-9a-zA-Z]', '', symbol) + str(common.random_digits(10)))[:32]
            params = {
                'symbol': re_symbol,
                'side': side,                  # BUY / SELL
                'type': orderType.upper(),     # LIMIT / MARKET
                'quantity': common.float_to_str(size),
                # BingX swap calls it ``clientOrderId`` (spot uses
                # ``newClientOrderId``); ``newClientOrderId`` here was
                # silently dropped, so every generated oid was lost.
                'clientOrderId': clientOid,
                # Post-only is a timeInForce VALUE on BingX -- there is no
                # ``postOnly`` parameter, so the flag was never applied and
                # post_only orders went through as plain GTC.
                'timeInForce': 'PostOnly' if force == 'post_only' else 'GTC',
            }
            if orderType.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            # A close keeps the leg it closes: a SELL reducing a long is
            # still positionSide=LONG.
            is_long_leg = (side == 'BUY') != reduce
            params['positionSide'] = 'LONG' if is_long_leg else 'SHORT'
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            err = str(e).lower()
            if "insufficient" in err or "balance" in err:
                return self.skip_message
            if "no position" in err or ("position" in err and "zero" in err):
                return self.skip_message
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order (thin wrapper over the batch endpoint)."""
        try:
            order_ids = [orderId] if orderId else []
            client_oids = [clientOid] if clientOid else []
            return self.cancel_orders(symbol, order_ids, client_oids)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Batch-cancel the given order ids. Raises if neither ids nor oids given.

        The body takes ``orderIdList`` / ``clientOrderIdList`` (JSON lists).
        The old ``ClientOrderIDList`` spelling was wrong -- the docs bundle
        lists ``clientOrderIdList`` (lower-case ``d``) alongside
        ``orderIdList``, so cancelling by client oid matched nothing.
        """
        orderId = list(orderId or [])
        clientOid = list(clientOid or [])
        try:
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            if len(orderId) > 0:
                params['orderIdList'] = '[' + ','.join(str(i) for i in orderId) + ']'
            else:
                params['clientOrderIdList'] = ('["'
                                               + '","'.join(str(i) for i in clientOid)
                                               + '"]')
            response = self.session_auth.batch_cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            result_cancel = self.session_auth.cancel_all_orders({})
            if self.is_success(result_cancel):
                return result_cancel
            raise Exception(result_cancel)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Query a single order by id.

        BingX swap exposes no dedicated single-order query, so the order is
        located in the open-orders list first, then in order history. A
        synthesized ``{'code':0,'data': order}`` envelope is returned so callers
        can read ``['data']['status']`` / ``['data']['price']`` uniformly.
        """
        if delay > 0 and (orderId or clientOid):
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)

            def matches(o):
                if orderId and str(o.get('orderId')) == str(orderId):
                    return True
                # BingX "will convert this field to lowercase", so the stored
                # id is lower-case while ``place_order`` generates an upper-case
                # one (e.g. LIMITBTCUSDT123). Compare case-insensitively or
                # every client-oid lookup misses and get_order 404s.
                if clientOid:
                    stored = o.get('clientOrderId') or o.get('clientOrderID')
                    if stored and str(stored).lower() == str(clientOid).lower():
                        return True
                return False

            order = None
            open_resp = self.session_auth.get_open_orders({'symbol': re_symbol, 'limit': 200})
            if self.is_success(open_resp):
                for o in self._order_list(open_resp):
                    if matches(o):
                        order = o
                        break
            if order is None:
                hist_resp = self.session_auth.get_history_orders({'symbol': re_symbol, 'limit': 200})
                if self.is_success(hist_resp):
                    for o in self._order_list(hist_resp):
                        if matches(o):
                            order = o
                            break
            if order is None:
                raise Exception(f"Order not found: {orderId or clientOid}")
            response = {'code': 0, 'data': order}
            if orderId or clientOid:
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 200}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            if startTime:
                params['startTime'] = self._to_ms(startTime)
            if endTime:
                params['endTime'] = self._to_ms(endTime)
            response = self.session_auth.get_position_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Set leverage on both legs.

        Leverage is per-leg on BingX, so ``side`` is required and omitting it
        would leave one leg unchanged. Returns the last successful response;
        a failure on either leg surfaces normally.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = None
            for leg in ('LONG', 'SHORT'):
                params = {'symbol': re_symbol, 'side': leg,
                          'leverage': str(leverage)}
                leg_response = self.session_auth.set_leverage(params)
                if not self.is_success(leg_response):
                    raise Exception(leg_response)
                response = leg_response
            return response
        except Exception as e:
            return self.log_error(e)

    # ── position lifecycle ──────────────────────────────────────────────
    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if self._order_status_value(order['data']) in _CANCEL_STATUS.union(_FILLED_STATUS):
                    break
            cancel_status = self.cancel_orders(symbol, [orderid])
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=None, skip_price=0, all_order=None):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): closing a long
        means passing ``'SELL'``.

        Reduce intent comes from ``positionSide``; BingX has no ``reduceOnly``
        flag and never returns one. An order reduces when its side opposes
        its leg (SELL on LONG, BUY on SHORT).
        """
        skipNewOrder = False
        # ``orders_id=[]`` / ``all_order={}`` were shared mutable defaults:
        # ``orders_id.append(...)`` leaked ids into every later call.
        orders_id = list(orders_id or [])
        if not all_order:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if not orders_id:
            for single_order in self._order_list(all_order):
                order_symbol = single_order.get('symbol')
                if order_symbol not in (symbol, re_symbol):
                    continue
                if str(single_order.get('side', '')).upper() != side.upper():
                    continue
                pos_side = str(single_order.get('positionSide') or '').upper()
                if pos_side in ('LONG', 'SHORT'):
                    is_buy = str(single_order.get('side', '')).upper() == 'BUY'
                    order_reduce = ((pos_side == 'LONG' and not is_buy)
                                    or (pos_side == 'SHORT' and is_buy))
                else:
                    # No leg reported: nothing distinguishes open from close,
                    # so don't filter rather than silently match nothing.
                    order_reduce = reduce
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price', 0) or 0) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))
        if orders_id:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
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
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or placeOrder == self.error_message:
                break
            if not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = self._order_status_value(orderStatus['data'])
                if status in _OPEN_STATUS.union(_FILLED_STATUS):
                    break
                elif status in _CANCEL_STATUS:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or placeOrder == self.error_message:
                break
            if not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = self._order_status_value(orderStatus['data'])
                if status in _OPEN_STATUS.union(_FILLED_STATUS):
                    break
                elif status in _CANCEL_STATUS:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """BingX swap has no native amend endpoint — cancel the stale order and
        let the caller's fill loop re-place at the refreshed price (Gate-style).
        Returns a success envelope on cancel; ``skip_message`` if the order is
        already gone."""
        try:
            order_ids = [orderId] if orderId else []
            client_oids = [clientOid] if clientOid else []
            if not order_ids and not client_oids:
                raise Exception("Null Id and Oid")
            cancel_result = self.cancel_orders(symbol, order_ids, client_oids)
            if cancel_result == self.skip_message:
                return self.skip_message
            if self.is_success(cancel_result):
                return {'code': 0, 'msg': 'order cancelled; re-place to amend'}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
            orderType = 'market'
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
        """Normalize BingX order response to unified dict.

        Input:  nested dict {code, data: {orderId, avgPrice, status, ...}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "orderId" not in data:
            return None
        return {
            "orderId": data.get("orderId"),
            "avgPrice": data.get("avgPrice") or data.get("price"),
            "status": data.get("status") or data.get("state"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            if placeOrder == self.error_message or not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                return self.error_message
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = self._order_status_value(orderStatus['data'])
                if status in _FILLED_STATUS:
                    return orderStatus
                elif status in _CANCEL_STATUS:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus['data'].get('price', 0) or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['data']['orderId'], None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            if placeOrder == self.error_message or not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = self._order_status_value(orderStatus['data'])
                if status in _FILLED_STATUS:
                    break
                elif status in _CANCEL_STATUS:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus['data'].get('price', 0) or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['data']['orderId'], None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus


if __name__ == "__main__":
    import env

BingXFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO