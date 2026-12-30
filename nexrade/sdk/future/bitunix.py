import os
import sys
import requests
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep
from typing import Any, Dict
from datetime import datetime
import random

from math import isfinite
from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.bitunix import BitunixFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> Bitunix ``interval``. Supported by the API:
# 1m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 3d 1w 1M. There is no 3m interval
# server-side (Bitunix rejects it with code 10008); map it to the nearest
# smaller supported bucket, 1m.
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
}

# Bitunix depth limit is a STRICT enum: only "1", "5", "15", "50", "max" are
# accepted (any other value answers code 10008, e.g. limit=20 rejects with
# 'Parameter 20 does not match, alternative value ["1","5","15","50","max"]').
_VALID_DEPTH_LIMITS = (1, 5, 15, 50)

# Bitunix time-in-force ('effect') mapping.
_TIF_MAP = {
    'post_only': 'POST_ONLY',
    'gtc': 'GTC',
    'ioc': 'IOC',
    'fok': 'FOK',
}

# Bitunix error codes that will not fix themselves on retry — return skip_message
# so loops don't sleep error_waiting on bad inputs or business rejections.
_NON_RETRYABLE_CODES = {
    403, 10002, 10003, 10004, 10008, 20001, 20002, 20003, 20004, 20005,
    20006, 20007, 20008, 20009, 20011, 20012, 20015, 20016, 30001, 30002,
    30003, 30004, 30013, 30014, 30015, 30016, 30017, 30018, 30019, 30039,
    30040, 30042,
}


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
    # Numeric keys = _NON_RETRYABLE_CODES (see above); meanings per the official
    # open-api repo (Demo/Python/error_codes.py).
    'exceptions': {
        # General (1000x)
        '403': (PERMISSION_DENIED, GENERAL_ERROR),   # Forbidden (account/IP-level)
        '10002': (INVALID_ORDER, GENERAL_ERROR),     # Parameter Error
        '10003': (AUTHENTICATION, GENERAL_ERROR),    # api-key can't be empty
        '10004': (PERMISSION_DENIED, GENERAL_ERROR), # ip not in the apikey whitelist
        '10008': (INVALID_ORDER, GENERAL_ERROR),     # {value} does not comply with the rule
        # Market (2000x)
        '20001': (BAD_SYMBOL, GENERAL_ERROR),        # Market not exists
        '20002': (RISK_LIMIT_EXCEEDED, TRADE_ERROR), # positions beyond the open limit
        '20003': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # Insufficient balance
        '20004': (PERMISSION_DENIED, GENERAL_ERROR), # Insufficient Trader
        '20005': (INVALID_LEVERAGE, TRADE_ERROR),    # Invalid leverage
        '20006': (INVALID_LEVERAGE, TRADE_ERROR),    # can't change leverage with open orders
        '20007': (ORDER_NOT_FOUND, CANCEL_ERROR),    # Order not found
        '20008': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # Insufficient amount
        '20009': (OPERATION_FAILED, TRADE_ERROR),    # position mode locked by open positions
        '20011': (PERMISSION_DENIED, GENERAL_ERROR), # Account not allowed to trade
        '20012': (PERMISSION_DENIED, GENERAL_ERROR), # This futures does not allow trading
        '20015': (PERMISSION_DENIED, GENERAL_ERROR), # This futures is not supported
        '20016': (OPERATION_FAILED, GENERAL_ERROR),  # (no published meaning; kept from the set)
        # Trading (300xx)
        '30001': (INVALID_PRICE, TRADE_ERROR),       # order price may immediately liquidate
        '30002': (INVALID_PRICE, TRADE_ERROR),       # Price below liquidated price
        '30003': (INVALID_PRICE, TRADE_ERROR),       # Price above liquidated price
        '30004': (POSITION_NOT_FOUND, TRADE_ERROR),  # Position not exist
        '30013': (INVALID_SIZE, TRADE_ERROR),        # Exceeded max order quantity
        '30014': (INVALID_PRICE, TRADE_ERROR),       # Max Buy Order Price
        '30015': (INVALID_PRICE, TRADE_ERROR),       # Mini Sell Order Price
        '30016': (INVALID_SIZE, TRADE_ERROR),        # qty should be larger than
        '30017': (INVALID_SIZE, TRADE_ERROR),        # qty below the minimum
        '30018': (REDUCE_ONLY_REJECTED, TRADE_ERROR), # no position for a reduce-only order
        '30019': (REDUCE_ONLY_REJECTED, TRADE_ERROR), # reduce-only same direction as position
        '30039': (INVALID_SIZE, TRADE_ERROR),        # qty greater than the max order qty
        '30040': (PERMISSION_DENIED, TRADE_ERROR),   # Futures trading prohibited
        '30042': (OPERATION_FAILED, TRADE_ERROR),    # Client ID duplicate
        # Text keys — broad ones LAST so the numeric keys above match first.
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'balance is not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'position not exist': (POSITION_NOT_FOUND, TRADE_ERROR),
        'reduce-only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
    },
}

class BitunixFutureSdk(Base):
    """Bitunix USDT-M perpetual futures SDK (fapi.bitunix.com).

    Things that bite, all verified against the live API:

    * **Host & Signing differ from Spot**: spot uses openapi.bitunix.com with
      HMAC-SHA256; futures uses fapi.bitunix.com with double SHA-256
      (``sign = SHA256(SHA256(nonce+ts+key+query+body) + secret)``).
    * **HTTP status is ALWAYS 200**: even for errors, and unknown paths answer
      200 with ``{"code": 404, "msg": "Not Found"}``. Always branch on ``code``.
    * **Depth limit is an enum**: only 1, 5, 15, 50, or "max" are valid. The
      common limit=20 will be rejected with code 10008 unless clamped.
    * **No public trade feed**: Bitunix publishes no public trades endpoint
      (market/trades returns code 404); ``get_market_trades`` falls back to the
      account's own fills (``get_history_trades``), matching the Bitrue pattern.
    * **Kline order is DESCENDING**: raw klines arrive newest-first;
      ``get_kline_normalize`` reverses/sorts ascending.
    * **Symbols**: Bitunix uses uppercase no-separator symbols (``BTCUSDT``)
      natively, so ``reformat_symbol`` strips separators and uppercases.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')  # Bitunix futures uses only key+secret
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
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
        self.testnet = config.get('testnet', False)
        # Bitunix supports ONE_WAY and HEDGE. Accounts default to ONE_WAY;
        # switching requires no open positions or active orders.
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        self.margin_coin = config.get('margin_coin', 'USDT')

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
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}

        self.session_unauth = BitunixFutureApi(
            "", "", self.timeout, scraping=self.scraping, testnet=self.testnet
        )
        self.session_auth = BitunixFutureApi(
            self.api_key, self.secret, self.timeout, proxies=self.proxies,
            save_header=self.save_header, testnet=self.testnet
        )

        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Core helpers
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Map canonical ``BTCUSDT`` or separated ``BTC_USDT`` -> ``BTCUSDT``.

        Bitunix futures uses uppercase unified symbols with no separator.
        """
        if not symbol:
            return symbol
        return str(symbol).upper().replace('_', '').replace('-', '').replace('/', '')

    def is_success(self, response):
        """Bitunix envelopes everything in ``{"code": 0, "data": ..., "msg": "Success"}``.

        HTTP status code is 200 even on errors, so ``code == 0`` is the only
        authoritative success check.
        """
        if not isinstance(response, dict):
            return False
        return response.get('code') == 0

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
#
#         err_str = str(error).lower()
#
#         # Non-retryable error patterns
#         if any(code in str(error) for code in (
#             'insufficient balance', 'balance is not enough', 'position not exist',
#             'no position', 'order not found', '20003', '20007', '30004', '30018'
#         )):
#             return self.skip_message
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if any(s in err_str for s in (
#                 'insufficient', 'balance', 'minimum', 'exceed', 'not exist',
#                 'reduce-only', 'position'
#             )):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if 'not found' in err_str or 'canceled' in err_str or '20007' in str(error):
#                 return self.skip_message
#
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def _clamp_depth_limit(self, limit):
        """Clamp caller limit to Bitunix's strict gear enum: 1, 5, 15, 50, or 'max'."""
        try:
            lim = int(limit)
            for gear in _VALID_DEPTH_LIMITS:
                if lim <= gear:
                    return str(gear)
            return '50'
        except (ValueError, TypeError):
            return 'max'

    # ------------------------------------------------------------------
    # Market Data
    # ------------------------------------------------------------------

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask (or bid) as float. Returns 0 on empty book or bid >= ask."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {'symbol': re_sym, 'limit': '5'}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data') or {}
                bids = data.get('bids') or []
                asks = data.get('asks') or []
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30
                )
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val.get('bid', 0), val.get('ask', 0)
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {'symbol': re_sym, 'limit': '5'}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data') or {}
                bids = data.get('bids') or []
                asks = data.get('asks') or []
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30
                )
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=15, delay=-1):
        """Raw orderbook response from Bitunix."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_sym = self.reformat_symbol(symbol)
            clamped = self._clamp_depth_limit(limit)
            params = {'symbol': re_sym, 'limit': clamped}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Normalized orderbook: ``{"bids": [[p, q], ...], "asks": [...]}``."""
        try:
            re_sym = self.reformat_symbol(symbol)
            # Bitunix only accepts 1, 5, 15, 50, max. For a request of 20, use 50 and slice.
            clamped = self._clamp_depth_limit(limit if limit in _VALID_DEPTH_LIMITS else 50)
            params = {'symbol': re_sym, 'limit': clamped}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') or {}
            raw_bids = data.get('bids') or []
            raw_asks = data.get('asks') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Recent trades for ``symbol``.

        Bitunix publishes **no public recent-trades endpoint** on futures
        (``/api/v1/futures/market/trades`` returns code 404). Following the
        repo's Bitrue precedent, this falls back to the authenticated account's
        own fill history (``get_history_trades``).
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {'symbol': re_sym, 'limit': min(int(limit or 100), 100)}
            response = self.session_auth.get_history_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(),
                    self._user_key(symbol), response, 60
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize trades to ``[{'price', 'quantity', 'timestamp', 'is_buyer_maker'}]``.

        Falls back to account fills since Bitunix has no public trade feed.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('data', 'tradeList'), ('data',)]
            )
            if not isinstance(trades, list):
                return []
            normalized = []
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    price = float(t.get('price') or 0)
                    qty = float(t.get('qty') or 0)
                    ts = int(t.get('ctime') or t.get('time') or 0)
                    side = str(t.get('side', '')).upper()
                    role = str(t.get('roleType', '')).upper()
                    # If roleType is MAKER and side is BUY -> buyer was maker
                    if role:
                        is_buyer_maker = (role == 'MAKER' and side == 'BUY') or (role == 'TAKER' and side == 'SELL')
                    else:
                        is_buyer_maker = (side == 'SELL')
                    normalized.append({
                        'price': price,
                        'quantity': qty,
                        'timestamp': ts,
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Raw klines from Bitunix. Returns descending order."""
        try:
            re_sym = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP.get(timeframe, '1m')
            params = {
                'symbol': re_sym,
                'interval': native_tf,
                'limit': min(int(limit or 100), 200)
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """8-field array ``[ts_ms, open, high, low, close, volume, quote_volume, trades]`` sorted ASCENDING."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            re_sym = self.reformat_symbol(symbol)
            params = {
                'symbol': re_sym,
                'interval': native_tf,
                'limit': min(int(limit or 100), 200)
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)

            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            raw_candles = response.get('data') or []
            normalized = []
            for c in raw_candles:
                try:
                    ts = int(c.get('time') or 0)
                    normalized.append([
                        ts,
                        float(c.get('open') or 0),
                        float(c.get('high') or 0),
                        float(c.get('low') or 0),
                        float(c.get('close') or 0),
                        float(c.get('baseVol') or 0),   # base coin volume
                        float(c.get('quoteVol') or 0),  # quote USDT volume
                        0,  # Bitunix does not expose trade count in klines
                    ])
                except (ValueError, TypeError, IndexError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """Raw tickers array."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade schema."""
        try:
            def _funding():
                try:
                    quotes = self.session_unauth.get_funding_rate_batch({})
                    if not self.is_success(quotes):
                        return {}
                    quotes = quotes.get('data')
                    if not isinstance(quotes, list):
                        return {}
                    return {q['symbol']: q for q in quotes if isinstance(q, dict)
                            and isinstance(q.get('symbol'), str) and q['symbol']}
                except Exception:
                    # A failed supplementary feed must not hide the ticker book.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('data',)])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # Bitunix ticker fields: symbol, markPrice, lastPrice, open, high, low, baseVol, quoteVol
                enriched = dict(r)
                try:
                    last_p = float(enriched.get('lastPrice') or enriched.get('last') or 0)
                    open_p = float(enriched.get('open') or 0)
                    if last_p > 0 and open_p > 0:
                        diff = last_p - open_p
                        enriched['priceChange'] = diff
                        enriched['priceChangePercent'] = (diff / open_p) * 100.0
                except (ValueError, TypeError):
                    pass

                rec = self.normalize_ticker_record(
                    enriched,
                    symbol_keys=('symbol',),
                    last_keys=('lastPrice', 'last'),
                    open_keys=('open',),
                    high_keys=('high',),
                    low_keys=('low',),
                    vol_keys=('baseVol',),
                    quote_vol_keys=('quoteVol',),
                    change_keys=('priceChange',),
                    change_pct_keys=('priceChangePercent',),
                )
                if rec:
                    q = funding.get(r.get('symbol'))
                    if q:
                        self._attach_ticker_funding(
                            rec, self._funding_fraction(q.get('fundingRate')),
                            q.get('nextFundingTime'), q.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """Raw contract metadata list (GET /market/trading_pairs)."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_trading_pairs({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Canonical precision struct (MEXC template).

        Keys are UNIFIED symbols without separators (``BTCUSDT``).
        Bitunix provides ``basePrecision`` and ``quotePrecision`` as direct integers,
        and ``minTradeVolume`` as the minimum opening amount in base currency.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            quote_prec = int(info.get('quotePrecision', 2))
            base_prec = int(info.get('basePrecision', 4))
            min_trade_vol = float(info.get('minTradeVolume', 0.001))
            min_step_price = 10 ** (-quote_prec) if quote_prec > 0 else 1.0
            min_step_qty = 10 ** (-base_prec) if base_prec > 0 else 1.0

            return {
                'pricePrecision': quote_prec,
                'qtyPrecision': base_prec,
                'minStepPrice': min_step_price,
                'minStepQty': min_step_qty,
                'sizeMultiplier': 1.0,  # Bitunix trading is base-coin denominated
                'mintradeUSDT': 0.0,    # Will be priced from tickers if available
                'mintradingQty': min_trade_vol,
                'minLever': int(info.get('minLeverage', 1)),
                'maxLever': int(info.get('maxLeverage', 100)),
                'maxtradingQty': float(info.get('maxLimitOrderVolume', 0)) or None,
                'orderSizeMin': min_trade_vol,
                'isApiSupported': bool(info.get('isApiSupported', True)),
                'symbolStatus': info.get('symbolStatus', 'OPEN'),
                'nativeSymbol': info.get('symbol', ''),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                # Skip delisted or non-trading contracts
                if info.get('symbolStatus') not in ('OPEN', None):
                    continue
                native = info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('data') or []
        if not isinstance(items, list):
            return config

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
            self.redis_cache.PRECISIONS, self._cache_key(), wanted
        )
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    @staticmethod
    def _funding_fraction(value):
        """Both Bitunix funding feeds use percentage points, not fractions."""
        if isinstance(value, bool):
            return None
        try:
            percent = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return percent / 100.0 if isfinite(percent) else None

    def get_funding_rate(self, symbol):
        """Fetch current funding rate."""
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {'symbol': re_sym}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict."""
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('data') or {}
            # data can be list or dict depending on endpoint
            item = data[0] if isinstance(data, list) and data else data
            rate = self._funding_fraction(item.get('fundingRate'))
            if rate is None:
                return self.error_message
            return {
                'funding_rate': rate,
                'next_funding_time': self._next_funding_ms(item.get('nextFundingTime')),
                'mark_price': float(item.get('markPrice') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Account & Positions (Authenticated)
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        """Fetch account wallet info. Cache key WALLET, keyed by _user_key()."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key()
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'marginCoin': self.margin_coin}
            response = self.session_auth.get_account(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Fetch all open positions. Cache key MY_POSITION."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key()
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_pending_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(),
                    response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return positions in the unified nexrade position schema."""
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(raw, candidate_paths=[('data',)])
            out = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('symbol',),
                        size_keys=('qty',),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'long': 'long', 'short': 'short', 'buy': 'long', 'sell': 'short'},
                        entry_keys=('avgOpenPrice',),
                        mark_keys=(),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealizedPNL',),
                        liq_keys=('liqPrice',),
                        notional_keys=('entryValue',),
                        margin_mode_keys=('marginMode',),
                        margin_mode_map={'ISOLATION': 'isolated', 'CROSS': 'cross'},
                        position_side_keys=('positionMode',),
                        ts_keys=('mtime', 'ctime'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Fetch historical closed positions."""
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'limit': min(int(limit or 10), 100)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_auth.get_history_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key,
                    response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Change leverage for a symbol."""
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {
                'marginCoin': self.margin_coin,
                'symbol': re_sym,
                'leverage': int(leverage),
            }
            response = self.session_auth.change_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_margin_mode(self, symbol, mode='CROSS'):
        """Change margin mode: 'CROSS' or 'ISOLATION'."""
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {
                'marginCoin': self.margin_coin,
                'symbol': re_sym,
                'marginMode': str(mode).upper(),
            }
            response = self.session_auth.change_margin_mode(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_position_mode(self, mode='ONE_WAY'):
        """Change position mode: 'ONE_WAY' or 'HEDGE'."""
        try:
            params = {'positionMode': str(mode).upper()}
            response = self.session_auth.change_position_mode(params)
            if self.is_success(response):
                self.is_hedge_mode = (str(mode).upper() == 'HEDGE')
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders (Authenticated)
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        """Core order placement method.

        Bitunix wire fields:
          symbol, qty (base amount string), price (string), side (BUY/SELL),
          orderType (LIMIT/MARKET), effect (GTC/IOC/FOK/POST_ONLY),
          tradeSide (OPEN/CLOSE in hedge mode), reduceOnly (bool).
        """
        try:
            re_sym = self.reformat_symbol(symbol)
            side_upper = str(side).upper()
            is_market = str(orderType).lower() == 'market'
            effect = _TIF_MAP.get(str(force).lower(), 'GTC')

            if clientOid is None:
                prefix = 'MARKET' if is_market else 'LIMIT'
                clientOid = prefix + re_sym + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))

            params = {
                'symbol': re_sym,
                'qty': common.float_to_str(size),
                'side': side_upper,
                'orderType': 'MARKET' if is_market else 'LIMIT',
                'effect': effect if not is_market else 'GTC',
                'clientId': str(clientOid)[:32],
                'reduceOnly': bool(reduce),
            }
            if not is_market:
                params['price'] = common.float_to_str(price)

            # In hedge mode, Bitunix requires tradeSide: 'OPEN' or 'CLOSE'
            if self.is_hedge_mode:
                params['tradeSide'] = 'CLOSE' if reduce else 'OPEN'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if any(s in str(e).lower() for s in (
                'insufficient balance', 'position size is zero', 'no position opened',
                'cannot be in the same direction'
            )):
                return self.skip_message
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Fetch single order detail by orderId or clientOid."""
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['clientId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid),
                    response, 300
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Fetch active open orders for a symbol."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_sym = self.reformat_symbol(symbol)
            params = {'symbol': re_sym, 'limit': 100}
            response = self.session_auth.get_pending_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol),
                    response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order."""
        try:
            re_sym = self.reformat_symbol(symbol)
            order_entry = {}
            if orderId:
                order_entry['orderId'] = str(orderId)
            elif clientOid:
                order_entry['clientId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            params = {'symbol': re_sym, 'orderList': [order_entry]}
            response = self.session_auth.cancel_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel orders on a symbol.

        If orderId/clientOid is provided, cancel those specific orders.
        Otherwise, cancel all open orders on that symbol.
        """
        try:
            re_sym = self.reformat_symbol(symbol)
            if orderId or clientOid:
                order_list = []
                ids = orderId if isinstance(orderId, list) else ([orderId] if orderId else [])
                c_ids = clientOid if isinstance(clientOid, list) else ([clientOid] if clientOid else [])
                for oid in ids:
                    order_list.append({'orderId': str(oid)})
                for coid in c_ids:
                    order_list.append({'clientId': str(coid)})
                params = {'symbol': re_sym, 'orderList': order_list}
                response = self.session_auth.cancel_orders(params)
            else:
                params = {'symbol': re_sym}
                response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all open orders across all symbols."""
        try:
            response = self.session_auth.cancel_all_orders({})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Amend an active limit order in place."""
        try:
            params = {
                'qty': common.float_to_str(newSize),
                'price': common.float_to_str(newPrice),
            }
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['clientId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.modify_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize Bitunix order response to ``{orderId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        data = raw.get('data') or raw
        if not isinstance(data, dict) or 'orderId' not in data:
            return None
        return {
            'orderId': data.get('orderId'),
            'avgPrice': data.get('price'),
            'status': data.get('status'),
        }

    # ------------------------------------------------------------------
    # Position Lifecycle & Chasing Loops
    # ------------------------------------------------------------------

    def loop_cancel(self, symbol, orderid):
        """Retry cancel loop until order is confirmed canceled/filled."""
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderId=orderid)
            if self.is_success(order):
                data = order.get('data') or {}
                status = str(data.get('status', '')).upper()
                if status in ('CANCELED', 'FILLED', 'EXPIRED', 'PART_FILLED_CANCELED'):
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel orders on one side of a symbol."""
        skip_new_order = False
        re_sym = self.reformat_symbol(symbol)
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skip_new_order
        if not orders_id:
            orders_id = []
            data = all_order.get('data') or {}
            order_list = data.get('orderList') if isinstance(data, dict) else (all_order if isinstance(all_order, list) else [])
            for order in (order_list or []):
                if not isinstance(order, dict):
                    continue
                if order.get('symbol') != re_sym:
                    continue
                if str(order.get('side', '')).upper() != str(side).upper():
                    continue
                if bool(order.get('reduceOnly')) != bool(reduce):
                    continue
                if skip_price and float(order.get('price', 0)) == float(skip_price):
                    continue
                orders_id.append(order.get('orderId'))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, orderId=oid)
            sleep(1)
        return skip_new_order

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        """Place a limit order in a retry loop, refreshing price each attempt."""
        place_order_res = self.error_message
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, reduce if is_long else not reduce)
            if current_price == 0:
                sleep(0.5)
                continue
            current_price = common.compare_price(is_long, reduce, temp_price, current_price)
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side, reduce)
            sleep(1)
        return place_order_res

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Open a position with a limit order and wait for acceptance/fill."""
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            data = place_order_res.get('data') or {}
            oid = data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status in ('NEW', 'PART_FILLED', 'FILLED'):
                    break
                elif status in ('CANCELED', 'EXPIRED'):
                    place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Close a position with a reduce-only limit order and wait."""
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            data = place_order_res.get('data') or {}
            oid = data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status in ('NEW', 'PART_FILLED', 'FILLED'):
                    break
                elif status in ('CANCELED', 'EXPIRED'):
                    place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        """Fill an order with price-chasing or immediate market execution."""
        place_order_res = self.error_message
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        order_type = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'gtc'
            order_type = 'market'
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, is_ask)
            if current_price == 0:
                sleep(0.4)
                continue
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side, reduce, time_in_force, order_type)
            if place_order_res == self.skip_message:
                return place_order_res
            if not self.is_success(place_order_res):
                place_order_res = self.error_message
            sleep(0.09)
        return place_order_res

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open a position and chase price to fill."""
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if place_order_res == self.skip_message:
                return self.skip_message
            data = place_order_res.get('data') or {}
            oid = data.get('orderId')
            if not oid:
                return self.error_message
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status == 'FILLED':
                    return order_status
                elif status in ('CANCELED', 'EXPIRED'):
                    place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.05)
                    continue
                current_order_price = odata.get('price')
                if current_order_price and float(temp_price) != float(current_order_price):
                    replace_order = self.modify_order(
                        symbol, common.float_to_str(temp_price), common.float_to_str(qty), orderId=oid
                    )
                    if replace_order == self.skip_message:
                        return order_status

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close a position and chase price to fill."""
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if place_order_res == self.skip_message:
                break
            data = place_order_res.get('data') or {}
            oid = data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status == 'FILLED':
                    break
                elif status in ('CANCELED', 'EXPIRED'):
                    place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.4)
                    continue
                current_order_price = odata.get('price')
                if current_order_price and float(temp_price) != float(current_order_price):
                    replace_order = self.modify_order(
                        symbol, common.float_to_str(temp_price), common.float_to_str(qty), orderId=oid
                    )
                    if replace_order == self.skip_message:
                        return order_status
        return order_status


if __name__ == "__main__":
    sdk = BitunixFutureSdk({'enable_cache': False, 'is_show_error': True})
    print(sdk.get_price('BTCUSDT'))
    print(sdk.get_bid_ask('BTCUSDT'))

BitunixFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO