import os
import sys
import requests
import time
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.grvt import GrvtFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# GRVT candlestick intervals: CI_1_M, CI_5_M, CI_15_M, CI_30_M, CI_1_H, CI_2_H,
# CI_4_H, CI_1_D, CI_1_W. No native 3m/6h/12h/1M — closest supported bucket
# is used where the exchange has no exact match... but rather than silently
# lying about granularity, unsupported timeframes are simply absent from the
# map so get_kline_normalize returns self.error_message for them.
_TIMEFRAME_MAP = {
    '1m': 'CI_1_M', '5m': 'CI_5_M', '15m': 'CI_15_M', '30m': 'CI_30_M',
    '1h': 'CI_1_H', '2h': 'CI_2_H', '4h': 'CI_4_H',
    '1d': 'CI_1_D', '1w': 'CI_1_W',
}


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'supports_hedge': 'true',
    'supports_testnet': 'false',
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
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'no order': (OPERATION_FAILED, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'position size': (POSITION_NOT_FOUND, TRADE_ERROR),
        'unknown instrument': (OPERATION_FAILED, TRADE_ERROR),
        'wallet not initialized': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class GrvtFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')          # GRVT API key (session login only)
        self.secret = config.get('secret')             # trading_account_id / sub_account_id
        self.passphrase = config.get('passphrase')      # EVM private key (EIP-712 order signing)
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
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = GrvtFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = GrvtFutureApi(self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        # GRVT perpetuals are single-position (one-way) per sub-account per
        # instrument — there is no hedge/dual-position mode on this exchange.
        self.is_hedge_mode = False

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if 'error' in json and json.get('error'):
            return False
        # GRVT error responses carry a non-zero integer `code` (see GrvtError
        # in grvt-pysdk). Success responses either wrap the body under
        # `result` or return the object directly without a `code` field.
        code = json.get('code')
        if code is not None and code not in (0, '0', ''):
            return False
        return True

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
#         err = str(error).lower()
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if "insufficient" in err or "balance" in err:
#                 return self.skip_message
#             if "position size" in err or "no position" in err:
#                 return self.skip_message
#             if "unknown instrument" in err:
#                 return self.skip_message
#             if "wallet not initialized" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if "not found" in err or "no order" in err:
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Convert canonical 'BTCUSDT' -> GRVT native 'BTC_USDT_Perp'.
        Pass through symbols that already look native (contain '_Perp')."""
        if not symbol:
            return symbol
        if symbol.endswith('_Perp') or symbol.endswith('_PERP'):
            return symbol
        m = re.match(r'^(.+?)(USDT|USDC|USD)$', symbol)
        if m:
            return f"{m.group(1)}_{m.group(2)}_Perp"
        return symbol

    def unformat_symbol(self, native_symbol):
        """GRVT 'BTC_USDT_Perp' -> canonical 'BTCUSDT' (used by ticker/kline
        normalize; clean_symbol already strips '_' so this is mostly a
        pass-through, kept for readability at call sites)."""
        if not native_symbol:
            return native_symbol
        return re.sub(r'_Perp$', '', native_symbol, flags=re.IGNORECASE)

    # ── Market data ──────────────────────────────────────────────────────────

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'sub_account_id': self.secret}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(''), response, 30)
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
                raw, candidate_paths=[('result',), ('result', 'positions'), ('positions',)],
            )
            out = []
            for r in records:
                try:
                    # GRVT position fields (grvt-pysdk snake_case): instrument,
                    # size (signed), entry_price, mark_price, unrealized_pnl,
                    # notional, leverage — no explicit side field, direction
                    # lives in the sign of size.
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instrument', 'symbol'),
                        size_keys=('size', 'signed_size'),
                        side_from_sign=True,
                        entry_keys=('entry_price', 'avg_entry_price'),
                        mark_keys=('mark_price',),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealized_pnl', 'unrealised_pnl'),
                        liq_keys=('liquidation_price', 'est_liquidation_price'),
                        notional_keys=('notional', 'position_value'),
                        margin_mode_keys=('margin_type',),
                        ts_keys=('event_time', 'update_time', 'timestamp'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'depth': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'depth': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('result', response) if isinstance(response, dict) else {}
            if isinstance(data, list) and data:
                data = data[0]
            raw_bids = data.get('bids', []) if isinstance(data, dict) else []
            raw_asks = data.get('asks', []) if isinstance(data, dict) else []

            def _level(e):
                # GRVT levels may be dicts {price, size} or [price, size] arrays.
                if isinstance(e, dict):
                    return [float(e.get('price', 0)), float(e.get('size', 0))]
                return [float(e[0]), float(e[1])]

            bids = sorted([_level(e) for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([_level(e) for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0
                if float(v['bid']) > float(v['ask']):
                    return 0
                return float(v['ask']) if is_ask else float(v['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'depth': 1}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('result', response) if isinstance(response, dict) else {}
                if isinstance(data, list) and data:
                    data = data[0]
                raw_bids = data.get('bids', []) if isinstance(data, dict) else []
                raw_asks = data.get('asks', []) if isinstance(data, dict) else []
                if not raw_bids or not raw_asks:
                    return 0

                def _px(e):
                    return float(e.get('price', 0)) if isinstance(e, dict) else float(e[0])

                bid = _px(raw_bids[0])
                ask = _px(raw_asks[0])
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
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0, 0
                if float(v['bid']) >= float(v['ask']):
                    return 0, 0
                return float(v['bid']), float(v['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'depth': 1}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('result', response) if isinstance(response, dict) else {}
                if isinstance(data, list) and data:
                    data = data[0]
                raw_bids = data.get('bids', []) if isinstance(data, dict) else []
                raw_asks = data.get('asks', []) if isinstance(data, dict) else []
                if not raw_bids or not raw_asks:
                    return 0, 0

                def _px(e):
                    return float(e.get('price', 0)) if isinstance(e, dict) else float(e[0])

                bid = _px(raw_bids[0])
                ask = _px(raw_asks[0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'limit': 1}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 0, "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            items = raw.get('result', [])
            if not items:
                return self.error_message
            item = items[0]
            event_time = int(item.get('event_time', 0))
            # GRVT uses nanosecond timestamps — convert to ms
            if event_time > 1e15:
                event_time = event_time // 1_000_000
            return {
                'funding_rate': float(item.get('funding_rate', 0)),
                'next_funding_time': event_time,
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize market trades to [{'price','quantity','timestamp','is_buyer_maker'}, ...]."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('result',), ('result', 'trades')])
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side in ('sell', 's'))
                    ts_raw = trade.get('event_time', trade.get('time', trade.get('timestamp', 0)))
                    timestamp = int(ts_raw)
                    if timestamp > 10**15:      # nanoseconds
                        timestamp //= 1_000_000
                    elif timestamp < 10**12 and timestamp > 0:   # seconds
                        timestamp *= 1000
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('size', trade.get('qty', 0))),
                        'timestamp': timestamp,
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
            params = {
                'instrument': re_symbol,
                'interval': timeframe,
                'type': 'TRADE',
                'limit': limit,
            }
            if start_time:
                params['start_time'] = str(start_time)
            if end_time:
                params['end_time'] = str(end_time)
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
            # GRVT candlestick start/end are nanosecond timestamps.
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            start_ns = str(start_ms * 1_000_000) if start_ms else None
            end_ns = str(end_ms * 1_000_000) if end_ms else None

            re_symbol = self.reformat_symbol(symbol)
            params = {
                'instrument': re_symbol,
                'interval': native_tf,
                'type': 'TRADE',
                'limit': limit,
            }
            if start_ns:
                params['start_time'] = start_ns
            if end_ns:
                params['end_time'] = end_ns

            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('result', [])
            if not isinstance(candles, list):
                return self.error_message
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                ts_raw = int(c.get('start_time', c.get('timestamp', 0)))
                # start_time is nanoseconds; normalize to ms.
                ts = ts_raw // 1_000_000 if ts_raw > 10**15 else ts_raw
                if ts and ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('open', 0)),
                    float(c.get('high', 0)),
                    float(c.get('low', 0)),
                    float(c.get('close', 0)),
                    float(c.get('volume', 0)),
                    float(c.get('quote_volume', 0)),
                    int(c.get('trades', 0)),
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'is_active': True}
            response = self.session_unauth.get_instruments_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        GRVT tickers use snake_case fields: ``instrument`` (e.g. BTC_USDT_Perp),
        ``last_price``, ``best_bid_price`` / ``best_ask_price``,
        ``high_price_24h`` / ``low_price_24h``, ``volume_24h`` (base),
        ``volume_24h_quote`` (quote), ``mark_price``, and a nanosecond
        ``event_time``. ``clean_symbol`` strips the '_' separators and
        '_Perp' becomes 'PERP' in the unified symbol (matches the pattern
        used by other perpetual-suffixed exchanges like crypto.com).

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('result',), ('result', 'tickers')])
            normalized = [
                self.normalize_ticker_record(
                    r,
                    symbol_keys=('instrument', 'symbol'),
                    last_keys=('last_price', 'mark_price'),
                    bid_keys=('best_bid_price', 'bid_price'),
                    ask_keys=('best_ask_price', 'ask_price'),
                    open_keys=('open_price_24h', 'open_price'),
                    high_keys=('high_price_24h', 'high_price'),
                    low_keys=('low_price_24h', 'low_price'),
                    vol_keys=('volume_24h', 'volume'),
                    quote_vol_keys=('volume_24h_quote', 'quote_volume'),
                    change_keys=('price_change_24h', 'change_24h'),
                    change_pct_keys=('price_change_percent_24h', 'change_percent_24h'),
                    ts_keys=('event_time', 'timestamp'),
                )
                for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by the unified symbol (BTCUSDT — derived
        from the native BTC_USDT_Perp via ``unformat_symbol``).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.clean_symbol(self.unformat_symbol(native)) if native else ''

        def _process_symbol_info(info, native):
            base_decimals = int(info.get('base_decimals', 6) or 6)
            quote_decimals = int(info.get('quote_decimals', 6) or 6)
            tick_size = info.get('tick_size') or (10 ** -quote_decimals)
            min_size = info.get('min_size') or (10 ** -base_decimals)
            try:
                price_precision = common.get_precision_float(float(tick_size)) if float(tick_size) > 0 else quote_decimals
            except Exception:
                price_precision = quote_decimals
            try:
                qty_precision = common.get_precision_float(float(min_size)) if float(min_size) > 0 else base_decimals
            except Exception:
                qty_precision = base_decimals
            return {
                'instrument': native,
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': float(tick_size),
                'minStepQty': float(min_size),
                'sizeMultiplier': float(min_size),
                'mintradeUSDT': 5.0,
                'minLever': 1,
                'maxLever': int(info.get('max_leverage', 20) or 20),
                'maxtradingQty': None,
                'instrument_hash': info.get('instrument_hash'),
                'base_decimals': base_decimals,
                'quote_decimals': quote_decimals,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('instrument') or info.get('name')
                if not native:
                    continue
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info, native)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        instruments = symbol_details.get('result', [])
        if not isinstance(instruments, list):
            return config
        items = instruments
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
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'sub_account_id': self.secret}
            response = self.session_auth.get_wallet_balance(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Trading ──────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', symbol)
        return f"{cleaned}{random_suffix}"

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place a new order (EIP-712 signed by the API client's ``_sign_order``).

        ``side`` follows the same leg-identity convention as every other
        SDK: 'buy' when acting on the long leg, 'sell' on the short leg.
        GRVT has no hedge mode, so ``is_hedge`` is accepted for interface
        parity with other SDKs but has no effect here.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            is_buying = side.lower() == 'buy'

            # Short forms are accepted by the API client which maps them to
            # GRVT wire names (GOOD_TILL_TIME / IMMEDIATE_OR_CANCEL / FILL_OR_KILL).
            tif_map = {'post_only': 'GTC', 'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK'}
            tif = tif_map.get(force.lower(), 'GTC')
            post_only = (force.lower() == 'post_only')
            is_market = (orderType.lower() == 'market')
            # Market orders cannot be post-only — GRVT rejects that combo.
            if is_market:
                post_only = False
                if tif == 'GTC':
                    tif = 'IOC'

            if clientOid is None:
                clientOid = self.create_client_oid(symbol)

            order = {
                'sub_account_id': self.secret,
                'is_market': is_market,
                'time_in_force': tif,
                'post_only': post_only,
                'reduce_only': bool(reduce),
                'legs': [{
                    'instrument': re_symbol,
                    'size': common.float_to_str(size),
                    'limit_price': common.float_to_str(price) if not is_market else '0',
                    'is_buying_asset': is_buying,
                }],
                'metadata': {'client_order_id': str(clientOid)},
            }
            response = self.session_auth.place_order(order)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if "insufficient" in str(e).lower():
                return self.skip_message
            if "position size" in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol or ''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'sub_account_id': self.secret}
            if symbol:
                params['instrument'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol or ''), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {'sub_account_id': self.secret}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['client_order_id'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            # GRVT cancel requires both sub_account_id and a kind scope;
            # without kind the API scopes to all instruments and will reject
            # with sub_account_id missing when only futures are present.
            params = {
                'sub_account_id': self.secret,
                'kind': ['PERPETUAL'],
            }
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['client_order_id'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if "not found" in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel a set of orders. GRVT's cancel_order endpoint accepts one
        id at a time, so a list of ids is cancelled in a loop; falling back
        to cancel_all_orders when no ids are given (matches the majority
        futures-SDK convention: ``cancel_orders(symbol)`` with no ids cancels
        everything for that symbol/account)."""
        try:
            if not orderId and not clientOid:
                return self.cancel_all_orders()
            results = []
            for oid in (orderId or []):
                results.append(self.cancel_order(symbol, orderId=oid))
            for coid in (clientOid or []):
                results.append(self.cancel_order(symbol, clientOid=coid))
            for r in results:
                if self.is_success(r):
                    return {'result': results}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            params = {
                'sub_account_id': self.secret,
                'kind': ['PERPETUAL'],
            }
            result_cancel = self.session_auth.cancel_all_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if orders_id == [] or orders_id is None:
            orders_id = []
            order_list = all_order.get('result', []) if isinstance(all_order, dict) else []
            for single_order in order_list:
                leg = (single_order.get('legs') or [{}])[0]
                if leg.get('instrument') != re_symbol and single_order.get('instrument') != re_symbol:
                    continue
                order_side = 'BUY' if leg.get('is_buying_asset', True) else 'SELL'
                if order_side != side.upper():
                    continue
                order_reduce = bool(single_order.get('reduce_only', False))
                if order_reduce != reduce:
                    continue
                order_price = float(leg.get('limit_price', 0) or 0)
                if order_price == skip_price:
                    continue
                orders_id.append(single_order.get('order_id'))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, orderId=oid)
            sleep(1)

    def set_leverage(self, symbol, leverage):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'sub_account_id': self.secret,
                'instrument': re_symbol,
                'leverage': str(leverage),
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """GRVT has no native amend endpoint — cancel the stale order and let
        the caller's fill loop re-place at the refreshed price (Gate/BingX-style)."""
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            cancel_result = self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            if cancel_result == self.skip_message:
                return self.skip_message
            if not self.is_success(cancel_result):
                return self.error_message
            return {'result': 'order cancelled; re-place to amend'}
        except Exception as e:
            return self.log_error(e)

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

    def _extract_order_id(self, place_order_response):
        if not isinstance(place_order_response, dict):
            return None
        data = place_order_response.get('result', place_order_response)
        if isinstance(data, dict):
            return data.get('order_id') or data.get('client_order_id')
        return None

    def _extract_status(self, order_status_response):
        if not isinstance(order_status_response, dict):
            return ''
        # GRVT nests the order under 'result' (typed envelopes from
        # grvt-pysdk). Walk both shapes so older raw dicts still work.
        data = order_status_response.get('result', order_status_response)
        if isinstance(data, dict):
            # Newest GRVT schema wraps the status under ``state.status``;
            # legacy schemas expose it as a flat ``status`` / ``state``.
            state_obj = data.get('state') if isinstance(data.get('state'), dict) else None
            if state_obj:
                return state_obj.get('status', '')
            return data.get('state', data.get('status', ''))
        return ''

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._extract_order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status in ('OPEN', 'FILLED', 'PARTIALLY_FILLED'):
                    break
                elif status in ('CANCELLED', 'REJECTED', 'EXPIRED'):
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._extract_order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status in ('OPEN', 'FILLED', 'PARTIALLY_FILLED'):
                    break
                elif status in ('CANCELLED', 'REJECTED', 'EXPIRED'):
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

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
        """Normalize GRVT order response to unified dict.

        Input:  nested dict {result: {order_id, state: {status}, legs: [{limit_price}]}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        result = raw.get("result")
        if not isinstance(result, dict) or "order_id" not in result:
            return None
        # Status may be nested under state.status or directly as status
        state = result.get("state")
        if isinstance(state, dict):
            status = state.get("status")
        else:
            status = state or result.get("status")
        # Price is in legs[0].limit_price
        avg_price = None
        legs = result.get("legs")
        if isinstance(legs, list) and len(legs) > 0 and isinstance(legs[0], dict):
            avg_price = legs[0].get("limit_price")
        return {
            "orderId": result.get("order_id"),
            "avgPrice": avg_price,
            "status": status,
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
            order_id = self._extract_order_id(placeOrder)
            if order_id is None:
                return self.error_message
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status == 'FILLED':
                    return orderStatus
                elif status in ('CANCELLED', 'REJECTED', 'EXPIRED'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                data = orderStatus.get('result', orderStatus) if isinstance(orderStatus, dict) else {}
                cur_price = float((data.get('legs') or [{}])[0].get('limit_price', 0) or 0)
                if cur_price and float(tempPrice) != cur_price:
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
                    if self.is_success(replaceOrder):
                        placeOrder = self.place_order(symbol, qty, tempPrice, side, reduce, time_in_force='post_only' if not is_market else 'gtc', orderType='limit' if not is_market else 'market')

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
            order_id = self._extract_order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status == 'FILLED':
                    break
                elif status in ('CANCELLED', 'REJECTED', 'EXPIRED'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                data = orderStatus.get('result', orderStatus) if isinstance(orderStatus, dict) else {}
                cur_price = float((data.get('legs') or [{}])[0].get('limit_price', 0) or 0)
                if cur_price and float(tempPrice) != cur_price:
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
                    if self.is_success(replaceOrder):
                        placeOrder = self.place_order(symbol, qty, tempPrice, side, reduce, time_in_force='post_only' if not is_market else 'gtc', orderType='limit' if not is_market else 'market')
        return orderStatus

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = self._extract_status(order)
                if status in ('FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED'):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'sub_account_id': self.secret, 'limit': limit}
            if symbol:
                params['instrument'] = self.reformat_symbol(symbol)
            if startTime:
                params['start_time'] = str(self._to_ms(startTime) * 1_000_000)
            if endTime:
                params['end_time'] = str(self._to_ms(endTime) * 1_000_000)
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

GrvtFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO