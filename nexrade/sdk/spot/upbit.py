import inspect
import os
import re
import sys

from pathlib import Path

root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
from time import sleep
from typing import Dict, Any, Tuple
from datetime import datetime, timedelta, timezone
from nexrade.utils import common
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import random
from nexrade.api.upbit import UpbitSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': ('minutes', 1),
    '3m': ('minutes', 3),
    '5m': ('minutes', 5),
    '10m': ('minutes', 10),
    '15m': ('minutes', 15),
    '30m': ('minutes', 30),
    '1h': ('minutes', 60),
    '4h': ('minutes', 240),
    '1d': ('days', None),
    '1w': ('weeks', None),
    '1M': ('months', None),
}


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
        'insufficient_funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'min_total': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'under_min_total_ask': (OPERATION_FAILED, TRADE_ERROR),
        'under_min_total_bid': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        'invalid_access_key': (AUTHENTICATION, GENERAL_ERROR),
        'invalid_funds': (INVALID_ORDER, TRADE_ERROR),
        'jwt_verification': (AUTHENTICATION, GENERAL_ERROR),
        'Missing request parameter error. Check the required parameters!': (INVALID_ORDER, TRADE_ERROR),
        'order_not_found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'out_of_scope': (PERMISSION_DENIED, GENERAL_ERROR),
        'side is missing, side does not have a valid value': (INVALID_ORDER, TRADE_ERROR),
        'thirdparty_agreement_required': (PERMISSION_DENIED, GENERAL_ERROR),
        'This key has expired.': (AUTHENTICATION, GENERAL_ERROR),
        'volume_too_large': (INVALID_ORDER, TRADE_ERROR),
},
}

class UpbitSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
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
            'get_all_orders': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}

        # Initialize API clients
        self.session_unauth = UpbitSpotApi(None, None, self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = UpbitSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)

        if self.create_symbol_details:
            self.load_symbols()

    def reformat_symbol(self, symbol: str) -> str:
        """Convert unified ``BTCKRW`` → Upbit wire ``KRW-BTC``.

        Already-wire input (``KRW-BTC``) passes through unchanged — the
        greedy ``(.+)`` in the regex would otherwise mangle a
        ``QUOTE-BASE`` symbol into ``BASE-QUOTE-`` because the regex
        still finds a quote suffix inside the input.

        Empty / ``None`` pass through so callers don't need to guard.

        Upbit supports these quote currencies: USDT, USDC, BTC, ETH,
        USD, TRY, KRW. Anything that doesn't end in one of them is
        returned unchanged (a defensive default — call sites rely on the
        unified format elsewhere and shouldn't get a silently wrong
        wire string).
        """
        if not symbol or '-' in symbol:
            return symbol
        match = re.search("(.+)(USDT|USDC|BTC|ETH|USD|TRY|KRW)$", symbol)
        if not match:
            return symbol
        return f"{match.group(2)}-{match.group(1)}"

    def is_success(self, json: Any) -> bool:
        """Check if API response indicates success.

        Upbit envelopes either carry ``{"error": {"name": "...", "message": "..."}}``
        on failure or a success-shape payload (uuid / orderbook_units /
        market list / account list). The old code defaulted to ``True``
        for any dict without the literal ``error`` key, which let unknown
        envelopes and even ``{}`` slip through as success. We now require
        at least one known positive marker, and we explicitly check for
        ``error`` (Upbit's failure envelope) and the nested ``error.name``
        Upbit uses for sub-error categorization.
        """
        if json is None:
            return False
        if isinstance(json, dict):
            if 'error' in json:
                return False
            return any(
                k in json for k in (
                    'uuid', 'orderbook_units', 'market', 'markets',
                    'account_list', 'data', 'result', 'candle_acc_trade_volume',
                )
            )
        if isinstance(json, list):
            return True
        return False

    def log(self, message=""):
        """Logging utility function"""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         """Default error handler"""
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
#         elif func == 'place_order' or func == 'batch_place_orders':
#             err = str(error).lower()
#             if "insufficient_funds" in err:
#                 return self.skip_message
#             if "min_total" in err:
#                 return self.skip_message
#             if "under_min_total_ask" in err:
#                 return self.skip_message
#             if "under_min_total_bid" in err:
#                 return self.skip_message
#         elif func == 'cancel_order':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def get_bid_ask(self, symbol: str, delay=-1) -> Tuple[float, float]:
        """Get best bid/ask prices for a symbol"""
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
            params = {'markets': re_symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            if not response or not isinstance(response[0], dict):
                return 0, 0
            units = response[0].get('orderbook_units', [])
            if not units:
                return 0, 0
            orderbook = units[0]
            bid = float(orderbook.get('bid_price', 0))
            ask = float(orderbook.get('ask_price', 0))

            if bid >= ask:
                return 0, 0

            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return bid, ask

        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol: str, limit: int = 50, delay=-1) -> Dict:
        """Get order book for a symbol"""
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
            # Upbit's orderbook endpoint caps ``count`` at 15 levels.
            params = {'markets': re_symbol, 'count': min(int(limit), 15)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response[0],
                30
            )
            return response[0]

        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            # Same Upbit cap (15) — the caller's ``limit`` is honoured up
            # to that ceiling.
            params = {'markets': re_symbol, 'count': min(int(limit), 15)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            units = response[0]['orderbook_units'][:limit]
            bids = []
            asks = []
            for u in units:
                bids.append([float(u['bid_price']), float(u['bid_size'])])
                asks.append([float(u['ask_price']), float(u['ask_size'])])
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol: str, is_ask: bool = True, delay=-1) -> float:
        """Get current price for a symbol"""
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
                if not bid or not ask or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)

        try:
            bid, ask = self.get_bid_ask(symbol)
            return ask if is_ask else bid

        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol: str, limit: int = 100, delay=-1) -> Dict:
        """Get user's trades"""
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
                'market': re_symbol,
                'limit': limit,
                'state': 'done'
            }
            response = self.session_auth.get_orders(params)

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

    def get_market_trades(self, symbol: str, limit: int = 100, delay=-1) -> Dict:
        """Get market trades"""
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
            # Upbit's /v1/trades/ticks accepts count up to 500. Without a
            # clamp, a caller asking for ``limit=10000`` would either get
            # silently truncated by Upbit or rejected entirely.
            params = {'market': re_symbol, 'count': min(int(limit), 500)}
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
        Upbit uses: trade_price, trade_volume, timestamp, ask_bid

        Returns:
            List of dicts with keys: price, quantity, timestamp, is_buyer_maker
        """
        try:
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('trade_price', 0)),
                        'quantity': float(trade.get('trade_volume', 0)),
                        'timestamp': int(trade.get('timestamp', 0)),
                        'is_buyer_maker': trade.get('ask_bid', '').upper() == 'ASK'  # ASK = sell
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol: str, timeframe: str, start_time: int = None, end_time: int = None, limit: int = 200) -> Dict:
        """Get candlestick/kline data"""
        try:
            timeframe_map = {
                '1m': ('minutes', 1),
                '3m': ('minutes', 3),
                '5m': ('minutes', 5),
                '10m': ('minutes', 10),
                '15m': ('minutes', 15),
                '30m': ('minutes', 30),
                '1h': ('minutes', 60),
                '4h': ('minutes', 240),
                '1d': ('days', None),
                '1w': ('weeks', None),
                '1M': ('months', None),
                '1y': ('years', None)
            }

            if timeframe not in timeframe_map:
                raise ValueError(f"Invalid timeframe: {timeframe}. Supported: {list(timeframe_map.keys())}")

            interval_type, interval_value = timeframe_map[timeframe]

            params = {
                'market': self.reformat_symbol(symbol),
                'count': min(limit, 200)
            }

            if end_time:
                params['to'] = datetime.fromtimestamp(end_time).strftime('%Y-%m-%d %H:%M:%S')

            if interval_type == 'minutes':
                params['unit'] = interval_value

            method_map = {
                'minutes': self.session_unauth.get_candles_minutes,
                'days': self.session_unauth.get_candles_days,
                'weeks': self.session_unauth.get_candles_weeks,
                'months': self.session_unauth.get_candles_months,
                'years': self.session_unauth.get_candles_years
            }

            response = method_map[interval_type](params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            interval_type, interval_value = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                'market': re_symbol,
                'count': min(limit, 200),
            }
            if interval_type == 'minutes':
                params['unit'] = interval_value
            if end_ms:
                params['to'] = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

            method_map = {
                'minutes': self.session_unauth.get_candles_minutes,
                'days': self.session_unauth.get_candles_days,
                'weeks': self.session_unauth.get_candles_weeks,
                'months': self.session_unauth.get_candles_months,
            }
            response = method_map[interval_type](params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else response.get('data', [])
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                ts = int(c.get('timestamp', 0))
                if ts == 0:
                    dt_str = c.get('candle_date_time_utc', '')
                    if dt_str:
                        try:
                            dt = datetime.strptime(dt_str, '%Y-%m-%dT%H:%M:%S')
                            ts = int(dt.timestamp() * 1000)
                        except Exception:
                            ts = 0
                if ts < 10**12:
                    ts *= 1000
                if start_ms and ts < start_ms:
                    continue
                o = float(c.get('opening_price', 0))
                h = float(c.get('high_price', 0))
                l = float(c.get('low_price', 0))
                cl = float(c.get('trade_price', 0))
                v = float(c.get('candle_acc_trade_volume', 0))
                qv = float(c.get('candle_acc_trade_price', 0))
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1) -> Dict:
        """Get trading pair details"""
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
            response = self.session_unauth.get_markets()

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

    def get_precision(self, symbol=None, delay=999) -> Dict:
        """Get symbol precision details"""
        symbol_details = self.get_symbol_details(delay)

        config = {}
        if not self.is_success(symbol_details):
            return config

        for info in symbol_details:
            # Upbit market format: "QUOTE-BASE" (e.g., "KRW-BTC", "USDT-BTC")
            # Convert to unified format: "BASEQUOTE" (e.g., "BTCKRW", "BTCUSDT")
            market = info['market']
            if '-' in market:
                quote, base = market.split('-', 1)
                sym_key = f"{base}{quote}"
            else:
                sym_key = market.replace("-", "")

            # Upbit doesn't provide explicit precision info in market data
            # Using default values based on common configurations
            config[sym_key] = {
                'mintradeAmount': 0.00001,
                'mintradingQty': 0.00001,
                'minStepQty': 0.00001,
                'minStepPrice': 0.1,
                'qtyPrecision': 8,
                'pricePrecision': 2
            }

        if symbol:
            if symbol in config:
                return {symbol: config[symbol]}
            return {}
        return config

    def get_tickers(self, delay=-1) -> Dict:
        """Get ticker data"""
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
            markets = self.get_symbol_details(999)
            if not self.is_success(markets):
                raise Exception("Failed to get markets")

            # market_codes = [market['market'] for market in markets]
            # market_codes = [name for market in markets if (name := market['market']).startswith('KRW')]
            market_codes = [name for m in markets if (name := m['market']).startswith(('KRW', 'BTC'))]
            params = {'markets': ','.join(market_codes)}
            response = self.session_unauth.get_tickers(params)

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

        Upbit uses ``market`` (e.g. ``KRW-BTC``) for the symbol and Korean-style
        field names (``trade_price``, ``opening_price``, ``prev_closing_price``,
        ``acc_trade_volume_24h``). The shared normalize helper accepts custom
        key lists so we just map them.

        Returns:
            list[dict]: one dict per market, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for item in records:
                # Upbit's *_change_rate fields are FRACTIONS (0.0441 = 4.41%),
                # not percents — passing them as priceChangePercent corrupts
                # the value 100x. Convert to percent before normalizing.
                if isinstance(item, dict) and 'priceChangePercent' not in item:
                    rate = item.get('signed_change_rate', item.get('change_rate'))
                    if rate is not None:
                        item = dict(item)
                        item['priceChangePercent'] = float(rate) * 100
                rec = self.normalize_ticker_record(
                    item,
                    symbol_keys=('market', 'symbol'),
                    last_keys=('trade_price', 'lastPrice', 'last'),
                    open_keys=('opening_price', 'prev_closing_price', 'openPrice'),
                    high_keys=('high_price', 'highPrice'),
                    low_keys=('low_price', 'lowPrice'),
                    vol_keys=('acc_trade_volume_24h', 'volume'),
                    quote_vol_keys=('acc_trade_price_24h', 'quoteVolume'),
                    change_pct_keys=('priceChangePercent',),
                    change_keys=('change_price', 'signed_change_price', 'priceChange'),
                    ts_keys=('timestamp', 'time'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_account_wallet(self, delay=-1) -> Dict:
        """Get account wallet information"""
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
            response = self.session_auth.get_accounts()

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

    def get_balance(self, token: str, delay=-1) -> Tuple[float, float]:
        """Get balance for specific token"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            accounts = self.get_account_wallet(delay)
            if not self.is_success(accounts):
                raise Exception(accounts)

            for account in accounts:
                if account['currency'] == token:
                    balance = float(account['balance'])
                    locked = float(account['locked'])
                    available = balance - locked
                    result = (balance, available)

                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        result,
                        9999
                    )
                    return result

            return 0, 0

        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol: str, size: str, price: str, side: str,
                order_type: str = 'limit', client_oid: str = '') -> Dict:
        """Place a new order.

        Upbit's spot orders don't take a time-in-force parameter (every
        order is implicitly GTC), so we drop the unused signature arg
        and rely on Upbit's defaults.

        ``client_oid`` is sent as Upbit's ``identifier`` field, which is
        the user-assigned order ID Upbit returns alongside ``uuid``. The
        previous version silently discarded the value bots had gone to
        the trouble of generating via ``create_client_oid()``.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "market": re_symbol,
                "side": side.lower(),
                "ord_type": order_type,
            }
            if order_type == 'market':
                # Upbit market orders take volume XOR price: volume for bid
                # (buy), price for ask (sell). Sending both is rejected.
                if side.lower() == 'bid':
                    params["volume"] = common.float_to_str(size)
                else:
                    params["price"] = common.float_to_str(price)
            else:
                params["volume"] = common.float_to_str(size)
                params["price"] = common.float_to_str(price)
            if client_oid:
                params["identifier"] = client_oid

            response = self.session_auth.create_order(params)

            if self.is_success(response):
                return response

            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol: str, order_id: str, client_oid: str = None) -> Dict:
        """Cancel a single order"""
        try:
            params = {'uuid': order_id}
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response

            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol: str, order_ids: list = None, client_oids: list = None) -> Dict:
        """Cancel multiple orders"""
        try:
            if not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.strip():
                raise ValueError('symbol is required')
            # Validate both lists before sending any cancellation.
            orders, clients = [], []
            for values, targets in ((order_ids, orders), (client_oids, clients)):
                if values is None:
                    continue
                if not isinstance(values, (list, tuple)):
                    values = [values]
                for oid in values:
                    if type(oid) is int and oid > 0:
                        oid = str(oid)
                    if (not isinstance(oid, str) or not oid.strip() or oid != oid.strip()
                            or oid in ('.', '..') or any(c in oid for c in '/?#\\')):
                        raise ValueError('invalid cancellation ID')
                    targets.append(oid)
            if clients:
                return self.unsupported_method('cancel_orders(client_oids)')
            if orders:
                results = []
                for oid in orders:
                    result = self.cancel_order(symbol, oid)
                    if result in (self.error_message, self.skip_message) or not self.is_success(result):
                        return result
                    results.append(result)
                return results

            raise Exception("No order IDs provided")

        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol: str, order_id: str = None, client_oid: str = None,
                  delay=-1) -> Dict:
        """Get order information"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0 and order_id:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {"uuid": order_id}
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

    def get_open_orders(self, symbol: str = None, delay=-1) -> Dict:
        """Get list of open orders"""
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
            params = {'state': 'wait'}
            if symbol:
                params['market'] = self.reformat_symbol(symbol)

            response = self.session_auth.get_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                response,
                30
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol: str, start_time: int, end_time: int,
                           limit: int = 100) -> Dict:
        """Get historical orders"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market': re_symbol,
                'state': 'done',
                'limit': limit
            }
            response = self.session_auth.get_orders(params)

            if not self.is_success(response):
                raise Exception(response)
            return response

        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol: str, order_list: list, batch_mode: str = 'single') -> Dict:
        """Place multiple orders.

        Each order in ``order_list`` may carry its own ``client_oid`` —
        we forward it as Upbit's ``identifier`` per order.
        """
        try:
            results = []
            for order in order_list:
                order['market'] = self.reformat_symbol(symbol)
                # Forward the caller's client_oid as Upbit's identifier
                # if present.
                client_oid = order.pop('client_oid', None) or order.pop('identifier', None)
                if client_oid:
                    order['identifier'] = client_oid
                response = self.session_auth.create_order(order)
                if not self.is_success(response):
                    raise Exception(response)
                results.append(response)
            return results

        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Create client order ID"""
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]

    def open_buy(self, symbol: str, qty: float, price_precision: int,
                 bid_price: float = 0) -> Dict:
        """Place buy order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue

            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "bid", client_oid=client_oid)
            sleep(1)

        return place_order

    def open_sell(self, symbol: str, qty: float, price_precision: int,
                  ask_price: float = 0) -> Dict:
        """Place sell order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue

            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "ask", client_oid=client_oid)
            sleep(1)

        return place_order

    def open_sell_skip_existing(self, symbol: str, qty: float, price_precision: int,
                                ask_price: float = 0, client_oid=None, skip_text_id=None) -> Dict:
        """Place sell order skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if order['market'] not in [symbol, re_symbol]:
                    continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "ask", 0, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "ask", client_oid=client_oid)
            sleep(1)

        return place_order

    def open_buy_skip_existing(self, symbol: str, qty: float, price_precision: int,
                               bid_price: float = 0, client_oid=None, skip_text_id=None) -> Dict:
        """Place buy order skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if order['market'] not in [symbol, re_symbol]:
                    continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "bid", 0, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "bid", client_oid=client_oid)
            sleep(1)

        return place_order

    def cancel_side_orders(self, symbol: str, side: str = "bid", skip_price: float = 0,
                           skip_text_id=None, all_orders=None) -> None:
        """Cancel all orders for a side"""
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)

        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in all_orders:
            if order['market'] not in [symbol, re_symbol]:
                continue
            if order['side'].lower() != side.lower():
                continue
            if skip_text_id is not None:
                if skip_text_id in str(order.get('client_oid', '')):
                    continue
            if float(order.get('price', 0)) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            orders_id.append(order['uuid'])

        if not orders_id:
            # Nothing to cancel — distinguish "skipped" from "failed" so
            # bots in tight loops don't treat an empty cancel list as a
            # real error.
            return self.skip_message

        cancel_status = self.error_message
        while cancel_status == self.error_message:
            cancel_status = self.cancel_orders(symbol, orders_id[:5])
            self.sleep_custom(1)

    def total_assets(self, skip_token: list = []) -> Tuple[float, float, Dict]:
        """Get total assets value in KRW"""
        total = 0
        krw = 0
        assets = {}

        balances = self.get_account_wallet()
        if not self.is_success(balances):
            return total, krw, assets

        tickers = {}
        all_tickers = self.get_tickers()
        if self.is_success(all_tickers):
            for ticker in all_tickers:
                tickers[ticker['market']] = float(ticker['trade_price'])

        for balance in balances:
            currency = balance['currency']
            if currency in skip_token:
                continue

            if currency == 'KRW':
                balance_val = float(balance['balance']) + float(balance['locked'])
                total += balance_val
                krw = float(balance['balance'])
            else:
                symbol = f"KRW-{currency}"
                price = tickers.get(symbol, self.get_price(f"{currency}KRW"))
                if price:
                    amount = price * (float(balance['balance']) + float(balance['locked']))
                    assets[currency] = amount
                    total += amount

        return total, krw, assets


if __name__ == "__main__":

    import env
    spot = UpbitSpotSdk({})
    spot.get_tickers()
    raise
    b = spot.get_price("BTCKRW", False, 0)
    a = spot.get_price("BTCKRW", True, 0)
    print(a)
    print(b)

UpbitSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
