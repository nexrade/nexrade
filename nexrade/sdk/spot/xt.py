import inspect
import os
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
from time import sleep
from typing import Any, Dict
from nexrade.utils import common
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.xt import XtSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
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
        'balance_not_enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'invalid_params': (OPERATION_FAILED, TRADE_ERROR),
        'invalid_price': (INVALID_PRICE, TRADE_ERROR),
        'invalid_quantity': (INVALID_SIZE, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'on_board_30_minutes': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'ORDER_002': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'ORDER_F0201': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0301': (INVALID_ORDER, TRADE_ERROR),
        'quantity error': (INVALID_SIZE, TRADE_ERROR),
        'SYMBOL_002': (BAD_SYMBOL, GENERAL_ERROR),
        'SYMBOL_005': (BAD_SYMBOL, GENERAL_ERROR),
        'symbol_is_not_trading': (OPERATION_FAILED, TRADE_ERROR),
        'user_can_not_trade': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        'AUTH_001': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_002': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_003': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_004': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_005': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_006': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_007': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_101': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_102': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_103': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_104': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_105': (AUTHENTICATION, GENERAL_ERROR),
        'AUTH_106': (PERMISSION_DENIED, GENERAL_ERROR),
        'COMMON_003': (INVALID_ORDER, TRADE_ERROR),
        'CURRENCY_001': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_001': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_002': (PERMISSION_DENIED, GENERAL_ERROR),
        'DEPOSIT_003': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_004': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_005': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_006': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_007': (INVALID_ORDER, TRADE_ERROR),
        'DEPOSIT_008': (INVALID_ORDER, TRADE_ERROR),
        'Exceeds the minimum notional value of a single order': (INVALID_ORDER, TRADE_ERROR),
        'FUND_001': (INVALID_ORDER, TRADE_ERROR),
        'FUND_002': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'FUND_003': (INVALID_ORDER, TRADE_ERROR),
        'FUND_005': (PERMISSION_DENIED, GENERAL_ERROR),
        'FUND_014': (INVALID_ORDER, TRADE_ERROR),
        'FUND_015': (INVALID_ORDER, TRADE_ERROR),
        'FUND_016': (INVALID_ORDER, TRADE_ERROR),
        'FUND_017': (INVALID_ORDER, TRADE_ERROR),
        'FUND_018': (INVALID_ORDER, TRADE_ERROR),
        'FUND_019': (INVALID_ORDER, TRADE_ERROR),
        'FUND_020': (INVALID_ORDER, TRADE_ERROR),
        'FUND_021': (INVALID_ORDER, TRADE_ERROR),
        'FUND_022': (INVALID_ORDER, TRADE_ERROR),
        'FUND_044': (INVALID_ORDER, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient_balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'open_order_min_nominal_value_limit': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_001': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_003': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_004': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_005': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_006': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_007': (PERMISSION_DENIED, GENERAL_ERROR),
        'ORDER_F0101': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0102': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0103': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0202': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0203': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0401': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0501': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0502': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_F0601': (INVALID_ORDER, TRADE_ERROR),
        'SYMBOL_001': (BAD_SYMBOL, GENERAL_ERROR),
        'SYMBOL_003': (BAD_SYMBOL, GENERAL_ERROR),
        'SYMBOL_004': (BAD_SYMBOL, GENERAL_ERROR),
        'symbol_not_support_trading_via_api': (BAD_SYMBOL, GENERAL_ERROR),
        'The symbol does not support trading via API': (BAD_SYMBOL, GENERAL_ERROR),
        'TRANSFER_001': (INVALID_ORDER, TRADE_ERROR),
        'TRANSFER_002': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'TRANSFER_003': (INVALID_ORDER, TRADE_ERROR),
        'TRANSFER_004': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRANSFER_005': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRANSFER_006': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRANSFER_008': (INVALID_ORDER, TRADE_ERROR),
        'TRANSFER_009': (INVALID_ORDER, TRADE_ERROR),
        'TRANSFER_010': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRANSFER_011': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRANSFER_012': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_001': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_002': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_003': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_004': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_005': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_006': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_008': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_009': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_010': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_011': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'WITHDRAW_012': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_013': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_014': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_015': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_016': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_017': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_018': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_019': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_020': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_021': (PERMISSION_DENIED, GENERAL_ERROR),
        'WITHDRAW_022': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_023': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_024': (INVALID_ORDER, TRADE_ERROR),
        'WITHDRAW_025': (INVALID_ORDER, TRADE_ERROR),
},
}

class XtSpotSdk(Base):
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
            'get_bid_ask': 10,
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

        self.session_unauth = XtSpotApi("", "", self.timeout,
            scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = XtSpotApi(self.api_key, self.secret, self.timeout,
            proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)

        if self.create_symbol_details:
            self.load_symbols()

    # ── Response validation ───────────────────────────────────────────────────

    def is_success(self, json):
        """XT API returns rc=0 on success. Also handle list and orderbook shapes."""
        if json is None:
            return False
        if isinstance(json, list):
            return True
        if isinstance(json, dict):
            # Standard XT envelope: {"rc": 0, "mc": "SUCCESS", "result": ...}
            rc = json.get('rc', None)
            if rc is not None:
                return rc == 0
            # Orderbook shape
            if 'bids' in json and 'asks' in json:
                return True
            # Direct balance/wallet shape
            if 'result' in json:
                return True
        return False

    # ── Logging ───────────────────────────────────────────────────────────────

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ── Error handling ────────────────────────────────────────────────────────

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             err = str(error).lower()
#             if 'balance_not_enough' in err or 'insufficient' in err:
#                 return self.skip_message
#             if 'invalid_quantity' in err or 'invalid_price' in err:
#                 return self.skip_message
#             if 'invalid_params' in err or 'invalid' in err:
#                 return self.skip_message
#             if 'symbol_is_not_trading' in err or 'user_can_not_trade' in err:
#                 return self.skip_message
#             if 'on_board_30_minutes' in err:
#                 return self.skip_message
#             if "ORDER_F0201" in str(error):
#                 return self.skip_message
#             if "quantity error" in err:
#                 return self.skip_message
#             if "ORDER_002" in str(error):
#                 return self.skip_message
#             if "ORDER_F0301" in str(error):
#                 return self.skip_message
#             if "SYMBOL_005" in str(error):
#                 return self.skip_message
#             if "SYMBOL_002" in str(error):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'order not found' in err or 'not exist' in err:
#                 return self.skip_message
#         elif func in ('get_my_trades', 'get_market_trades', 'get_klines',
#                       'get_symbol_details', 'get_tickers', 'get_account_wallet',
#                       'get_order', 'get_open_orders', 'get_history_orders'):
#             return None
#
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── Symbol formatting ─────────────────────────────────────────────────────

    def reformat_symbol(self, symbol):
        """XT uses lowercase with underscore: BTCUSDT → btc_usdt"""
        if '_' in symbol:
            return symbol.lower()
        # Insert underscore before known quote currencies
        result = re.sub(r'(USDT|USDC|BTC|ETH|TRY|USD)$', r'_\1', symbol.upper())
        return result.lower()

    # ── Market data ───────────────────────────────────────────────────────────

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
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_ticker_book(params)

            if not self.is_success(response):
                raise Exception(response)

            items = response.get('result', response)
            if isinstance(items, list) and len(items) > 0:
                item = items[0]
            elif isinstance(items, dict):
                item = items
            else:
                return 0, 0

            bid = float(item.get('bp', 0) or 0)
            ask = float(item.get('ap', 0) or 0)

            if bid <= 0 or ask <= 0 or bid >= ask:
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
            params = {'symbol': re_symbol, 'limit': min(limit, 200)}
            response = self.session_unauth.get_depth(params)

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
            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol.lower()
            params = {'symbol': re_symbol, 'limit': limit}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('result', response)
            bids = [[float(e[0]), float(e[1])] for e in data.get('bids', [])[:limit]]
            asks = [[float(e[0]), float(e[1])] for e in data.get('asks', [])[:limit]]
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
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
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_ticker_book(params)

            if not self.is_success(response):
                raise Exception(response)

            items = response.get('result', response)
            if isinstance(items, list) and len(items) > 0:
                item = items[0]
            elif isinstance(items, dict):
                item = items
            else:
                return 0

            bid = float(item.get('bp', 0) or 0)
            ask = float(item.get('ap', 0) or 0)

            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0

            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return float(ask) if is_ask else float(bid)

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
            params = {'symbol': re_symbol, 'limit': min(limit, 200)}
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
            # Unwrap XT's `{'rc': 0, 'result': [...]}` envelope.
            # XT uses short keys: p/q/t/b (b = buyer is maker).
            trades = self.unwrap_trades_response(response, candidate_paths=[('result',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('p', trade.get('price', 0)))
                    quantity = float(trade.get('q', trade.get('qty',
                                       trade.get('quantity',
                                       trade.get('size',
                                       trade.get('amount', trade.get('sz', 0)))))))
                    timestamp = int(trade.get('t', trade.get('time',
                                       trade.get('timestamp', trade.get('ts', 0)))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'b' in trade:
                        is_buyer_maker = bool(trade['b'])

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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'interval': timeframe,
                'startTime': int(start_time),
                'endTime': int(end_time),
                'limit': limit
            }
            response = self.session_unauth.get_klines(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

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
            params = {'symbol': re_symbol, 'interval': native_tf, 'limit': limit}
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            data = response.get('result', []) if isinstance(response, dict) else []
            normalized = []
            for c in data:
                if isinstance(c, dict):
                    ts = int(c.get('t', 0))
                    o = float(c.get('o', 0))
                    h = float(c.get('h', 0))
                    l = float(c.get('l', 0))
                    cl = float(c.get('c', 0))
                    v = float(c.get('q', 0))
                    qv = float(c.get('v', 0))
                    if ts < 10**12:
                        ts *= 1000
                    normalized.append([ts, o, h, l, cl, v, qv, 0])
                elif isinstance(c, list) and len(c) >= 6:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5])
                    qv = float(c[6]) if len(c) > 6 else 0.0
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
            response = self.session_unauth.get_ticker()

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

        XT uses short field names (``s``, ``c``, ``b``, ``a``, ``v``, …)
        which the shared helper already maps to the unified schema.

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
        """
        Returns a dict of {SYMBOL: precision_info} for all symbols, or just one.

        XT /v4/public/symbol response shape:
          {"rc":0, "result": {"time":..., "version":..., "symbols": [
            {
              "symbol": "btc_usdt",
              "tradingEnabled": true,
              "openapiEnabled": true,
              "pricePrecision": 1,
              "quantityPrecision": 5,
              "filters": [
                {"filter": "QUOTE_QTY", "min": "5", ...},   ← min quote amount
                ...
              ]
            }, ...
          ]}}

        Tickers result is a list of {"s": "btc_usdt", "bp": "...", "ap": "...", "c": "...", ...}
        """
        def create_ticker_lookup(tickers):
            # tickers['result'] is a flat list with field 's' = symbol
            lookup = {}
            items = tickers.get('result', []) if isinstance(tickers, dict) else tickers
            if isinstance(items, list):
                for item in items:
                    s = item.get('s', '')
                    lookup[s] = item
            return lookup

        def _get_min_amt(filters):
            """Extract minAmt from filters array (QUOTE_QTY.min)."""
            for f in filters:
                if f.get('filter') == 'QUOTE_QTY':
                    return float(f.get('min', 1) or 1)
            return 1.0

        def _get_filter_value(filters, filter_name, field_name):
            for f in filters:
                if f.get('filter') == filter_name:
                    value = f.get(field_name)
                    if value not in (None, '', 0, '0'):
                        return value
            return None

        def _process_symbol_info(info, ticker_lookup):
            raw_symbol = info.get('symbol', '')          # e.g. "btc_usdt"
            filters = info.get('filters', [])

            qty_tick_size = _get_filter_value(filters, 'QUANTITY', 'tickSize')
            price_tick_size = _get_filter_value(filters, 'PRICE', 'tickSize')

            if qty_tick_size is not None:
                min_step_qty = float(qty_tick_size)
                qty_precision = common.decimals_from_step(qty_tick_size)
            else:
                qty_precision = int(info.get('quantityPrecision', 8))
                min_step_qty = common.format_decimal_price(qty_precision)

            if price_tick_size is not None:
                min_step_price = float(price_tick_size)
                price_precision = common.decimals_from_step(price_tick_size)
            else:
                price_precision = int(info.get('pricePrecision', 8))
                min_step_price = common.format_decimal_price(price_precision)

            min_amt = _get_min_amt(filters)

            # Derive mintradingQty from bid price when not directly available
            ticker = ticker_lookup.get(raw_symbol, {})
            bid_price = float(ticker.get('bp', 0) or 0)
            if bid_price > 0:
                min_qty = common.update_precision(
                    (min_amt + 0.1) / bid_price, qty_precision
                )
            else:
                min_qty = float(min_step_qty)

            return {
                'mintradeAmount': min_amt,
                'mintradingQty': float(min_qty),
                'minStepQty': float(min_step_qty),
                'minStepPrice': float(min_step_price),
                'qtyPrecision': qty_precision,
                'pricePrecision': price_precision,
                'qtyTickSize': float(min_step_qty),
                'priceTickSize': float(min_step_price),
                'allowTradingAPI': bool(
                    info.get('tradingEnabled', True) and info.get('openapiEnabled', True)
                )
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}

        # Unwrap: result is {"time": ..., "version": ..., "symbols": [...]}
        items = []
        if isinstance(symbol_details, dict):
            inner = symbol_details.get('result', {})
            if isinstance(inner, dict):
                items = inner.get('symbols', [])
            elif isinstance(inner, list):
                items = inner
        elif isinstance(symbol_details, list):
            items = symbol_details

        if not items:
            return config

        tickers = self.get_tickers(9999)
        ticker_lookup = {}
        if self.is_success(tickers):
            ticker_lookup = create_ticker_lookup(tickers)

        for info in items:
            raw_sym = info.get('symbol', '')
            sym_key = raw_sym.replace('_', '').upper()   # "btc_usdt" → "BTCUSDT"

            if symbol is not None:
                if sym_key == symbol.upper():
                    config[sym_key] = _process_symbol_info(info, ticker_lookup)
                    return config
            else:
                # if info.get('tradingEnabled', True) and info.get('openapiEnabled', True):
                config[sym_key] = _process_symbol_info(info, ticker_lookup)

        if symbol is not None and symbol.upper() not in config:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PRECISIONS,
                self._cache_key(),
                symbol.upper()
            )
            if cache_dict:
                config[symbol.upper()] = cache_dict['value']

        return config

    # ── Account ───────────────────────────────────────────────────────────────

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
            response = self.session_auth.get_account_info()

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
        """
        Returns (total, available) for a given token.
        XT /v4/balance response: {"rc":0,"result":{"currency":"usdt","availableAmount":"...","frozenAmount":"..."}}
        XT /v4/balances response: {"rc":0,"result":[{"currency":"...","availableAmount":"...","frozenAmount":"..."},...]}
        """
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
            params = {'currency': token.lower()}
            response = self.session_auth.get_balance(params)

            if not self.is_success(response):
                raise Exception(response)

            result = response.get('result', {})
            available = float(result.get('availableAmount', 0) or 0)
            frozen = float(result.get('frozenAmount', 0) or 0)
            total = available + frozen

            self.redis_cache.save_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token),
                {'balance': total, 'available': available},
                9999
            )
            return total, available

        except Exception as e:
            return self.log_error(e)

    # ── Trading ───────────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, order_type='limit', force='GTC', client_oid='', account='spot'):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'side': side.upper(),
                'type': order_type.upper(),
                'timeInForce': force.upper(),
                'bizType': 'SPOT',
                'quantity': common.float_to_str(size),
            }
            if order_type.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            if client_oid:
                params['clientOrderId'] = client_oid

            response = self.session_auth.create_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        try:
            params = {}
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['clientOrderId'] = client_oid
            else:
                raise Exception("Either order_id or client_oid must be provided")

            response = self.session_auth.cancel_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        try:
            results = []
            # Cancel in batches of 5
            all_ids = list(order_ids)
            while all_ids:
                batch = all_ids[:5]
                all_ids = all_ids[5:]
                for oid in batch:
                    result = self.cancel_order(symbol, order_id=oid)
                    results.append(result)
                    sleep(0.1)
            for coid in client_oids:
                result = self.cancel_order(symbol, client_oid=coid)
                results.append(result)
                sleep(0.1)
            return results

        except Exception as e:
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
            params = {}
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['clientOrderId'] = client_oid
            else:
                raise Exception("Either order_id or client_oid must be provided")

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
            params = {'bizType': 'SPOT'}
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
            params = {
                'symbol': self.reformat_symbol(symbol),
                'startTime': int(start_time),
                'endTime': int(end_time),
                'limit': limit,
                'bizType': 'SPOT'
            }
            response = self.session_auth.get_order_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, start_time=None, end_time=None, limit=500):
        try:
            params = {'limit': limit}
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['symbol'] = re_symbol
            if start_time:
                params['startTime'] = int(start_time)
            if end_time:
                params['endTime'] = int(end_time)

            response = self.session_auth.get_trade_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        """
        order_list: list of dicts with keys: side, qty (or quantity), price, clientOrderId (optional)
        """
        try:
            
            params = {'items': order_list}
            if 'clientBatchId' not in params:
                params['clientBatchId']=common.random_int(5)
            response = self.session_auth.batch_order(params)
            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    # ── Utility ───────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:32]
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned}{random_suffix}"[:32]

    # ── Advanced order helpers ────────────────────────────────────────────────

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
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue

            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol, delay=0)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            orders_list = all_orders.get('result', [])
            if isinstance(orders_list, dict):
                orders_list = orders_list.get('items', [])

            count_same_price = sum(
                1 for o in orders_list
                if float(o.get('price', 0)) == float(bid_price)
                and o.get('side', '').upper() == 'BUY'
            )
            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)

        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue

            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol, delay=0)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            orders_list = all_orders.get('result', [])
            if isinstance(orders_list, dict):
                orders_list = orders_list.get('items', [])

            count_same_price = sum(
                1 for o in orders_list
                if float(o.get('price', 0)) == float(ask_price)
                and o.get('side', '').upper() == 'SELL'
            )
            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)

        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        if not all_orders:
            all_orders = self.get_open_orders(symbol, delay=0)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        result = all_orders.get('result', [])
        if isinstance(result, dict):
            orders_list = result.get('items', [])
        else:
            orders_list = result if isinstance(result, list) else []

        re_symbol = self.reformat_symbol(symbol)
        orders_to_cancel = []
        count_same_price = 0

        for order in orders_list:
            if order.get('symbol', '') != re_symbol:
                continue
            if order.get('side', '').upper() != side.upper():
                continue
            if skip_text_id is not None:
                if skip_text_id in str(order.get('clientOrderId', '')):
                    continue
            if float(order.get('price', 0)) == float(skip_price) and count_same_price == 0:
                count_same_price += 1
                continue
            orders_to_cancel.append(order.get('orderId') or order.get('id'))

        if orders_to_cancel:
            if len(orders_to_cancel) == 1:
                self.cancel_order(symbol, order_id=orders_to_cancel[0])
            else:
                cancel_status = self.error_message
                while cancel_status == self.error_message:
                    cancel_status = self.cancel_orders(symbol, order_ids=orders_to_cancel[:5])
                    sleep(1)

    def total_assets(self, skip_token=[]):
        """Returns (total_usd, usdt_free, assets_dict)"""
        total_usd = 0
        usdt_free = 0
        assets = {}

        wallet = self.get_account_wallet()
        tickers = self.get_tickers()

        if not self.is_success(wallet) or not self.is_success(tickers):
            return total_usd, usdt_free, assets

        # Build price lookup: symbol → close price (field 'c')
        prices = {}
        ticker_items = tickers.get('result', tickers)
        if isinstance(ticker_items, list):
            for item in ticker_items:
                s = item.get('s', '').replace('_', '').upper()
                prices[s] = float(item.get('c', 0) or 0)

        # Wallet: result is list of {currency, availableAmount, frozenAmount}
        wallet_items = wallet.get('result', [])
        if isinstance(wallet_items, dict):
            wallet_items = wallet_items.get('assets', []) or []

        for item in wallet_items:
            currency = item.get('currency', '').upper()
            if currency in skip_token:
                continue
            available = float(item.get('availableAmount', 0) or 0)
            frozen = float(item.get('frozenAmount', 0) or 0)
            balance = available + frozen

            if balance <= 0:
                continue

            if currency == 'USDT':
                total_usd += balance
                usdt_free = available
            else:
                sym_key = f"{currency}USDT"
                price = prices.get(sym_key, 0)
                usd_value = price * balance
                assets[currency] = [usd_value, available, frozen]
                total_usd += usd_value

        return total_usd, usdt_free, assets

    def get_currencies(self, delay=-1):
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
            response = self.session_unauth.get_currencies()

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


if __name__ == "__main__":
    import json
    import orjson
    import env
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['XT_MAIN']
    client = XtSpotSdk({
        'api_key': account_api['API_KEY'],  
        'secret':account_api['API_SECRET'],
        'debug': True,
    })
    # print(client.get_bid_ask("BTCUSDT"))
    # print(client.get_balance("USDT"))
    print(client.total_assets())

XtSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
