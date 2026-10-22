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
from nexrade.api.toobit import ToobitSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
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
        'Balance insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INVALID_PARAM_VALUE': (OPERATION_FAILED, TRADE_ERROR),
        'LOT_SIZE': (INVALID_SIZE, TRADE_ERROR),
        'MIN_NOTIONAL': (OPERATION_FAILED, TRADE_ERROR),
        'Order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'PRICE_FILTER': (INVALID_PRICE, TRADE_ERROR),
            # derived labels (skip on match):
        '-1000': (OPERATION_FAILED, TRADE_ERROR),
        '-1001': (OPERATION_FAILED, TRADE_ERROR),
        '-1002': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1004': (INVALID_ORDER, TRADE_ERROR),
        '-1005': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1006': (OPERATION_FAILED, TRADE_ERROR),
        '-1007': (OPERATION_FAILED, TRADE_ERROR),
        '-1014': (OPERATION_FAILED, TRADE_ERROR),
        '-1023': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1100': (INVALID_ORDER, TRADE_ERROR),
        '-1101': (INVALID_ORDER, TRADE_ERROR),
        '-1102': (INVALID_ORDER, TRADE_ERROR),
        '-1103': (INVALID_ORDER, TRADE_ERROR),
        '-1104': (INVALID_ORDER, TRADE_ERROR),
        '-1105': (INVALID_ORDER, TRADE_ERROR),
        '-1106': (INVALID_ORDER, TRADE_ERROR),
        '-1107': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1111': (INVALID_ORDER, TRADE_ERROR),
        '-1114': (INVALID_ORDER, TRADE_ERROR),
        '-1115': (INVALID_ORDER, TRADE_ERROR),
        '-1116': (INVALID_ORDER, TRADE_ERROR),
        '-1117': (INVALID_ORDER, TRADE_ERROR),
        '-1118': (INVALID_ORDER, TRADE_ERROR),
        '-1119': (INVALID_ORDER, TRADE_ERROR),
        '-1120': (INVALID_ORDER, TRADE_ERROR),
        '-1121': (BAD_SYMBOL, GENERAL_ERROR),
        '-1128': (INVALID_ORDER, TRADE_ERROR),
        '-1129': (INVALID_ORDER, TRADE_ERROR),
        '-1130': (INVALID_ORDER, TRADE_ERROR),
        '-1131': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-1141': (INVALID_ORDER, TRADE_ERROR),
        '-1142': (INVALID_ORDER, TRADE_ERROR),
        '-1143': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-1146': (OPERATION_FAILED, TRADE_ERROR),
        '-1147': (OPERATION_FAILED, TRADE_ERROR),
        '-1148': (INVALID_ORDER, TRADE_ERROR),
        '-1149': (OPERATION_FAILED, TRADE_ERROR),
        '-1150': (OPERATION_FAILED, TRADE_ERROR),
        '-1153': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1156': (INVALID_ORDER, TRADE_ERROR),
        '-1158': (INVALID_ORDER, TRADE_ERROR),
        '-1165': (INVALID_ORDER, TRADE_ERROR),
        '-1166': (INVALID_ORDER, TRADE_ERROR),
        '-1172': (OPERATION_FAILED, TRADE_ERROR),
        '-1181': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1182': (PERMISSION_DENIED, GENERAL_ERROR),
        '-120041': (PERMISSION_DENIED, GENERAL_ERROR),
        '-120072': (INVALID_ORDER, TRADE_ERROR),
        '-120078': (INVALID_ORDER, TRADE_ERROR),
        '-1204': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1205': (INVALID_ORDER, TRADE_ERROR),
        '-120510': (INVALID_ORDER, TRADE_ERROR),
        '-120511': (INVALID_ORDER, TRADE_ERROR),
        '-120512': (INVALID_ORDER, TRADE_ERROR),
        '-1207': (INVALID_ORDER, TRADE_ERROR),
        '-1208': (INVALID_ORDER, TRADE_ERROR),
        '-1209': (INVALID_ORDER, TRADE_ERROR),
        '-1210': (INVALID_ORDER, TRADE_ERROR),
        '-1211': (INVALID_ORDER, TRADE_ERROR),
        '-1212': (INVALID_ORDER, TRADE_ERROR),
        '-1213': (BAD_SYMBOL, GENERAL_ERROR),
        '-1214': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1215': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1217': (INVALID_ORDER, TRADE_ERROR),
        '-1300': (INVALID_ORDER, TRADE_ERROR),
        '-1400': (INVALID_ORDER, TRADE_ERROR),
        '-1401': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1402': (OPERATION_FAILED, TRADE_ERROR),
        '-1403': (OPERATION_FAILED, TRADE_ERROR),
        '-1408': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-1410': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-1413': (INVALID_ORDER, TRADE_ERROR),
        '-1414': (INVALID_ORDER, TRADE_ERROR),
        '-1415': (INVALID_ORDER, TRADE_ERROR),
        '-1416': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-2010': (OPERATION_FAILED, TRADE_ERROR),
        '-2011': (OPERATION_FAILED, TRADE_ERROR),
        '-2013': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2014': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2015': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2016': (INVALID_ORDER, TRADE_ERROR),
        '-2017': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2018': (PERMISSION_DENIED, GENERAL_ERROR),
        '-3000': (INVALID_ORDER, TRADE_ERROR),
        '-3002': (INVALID_ORDER, TRADE_ERROR),
        '-3052': (INVALID_ORDER, TRADE_ERROR),
        '-3103': (INVALID_ORDER, TRADE_ERROR),
        '-3110': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-3127': (OPERATION_FAILED, TRADE_ERROR),
        '-3129': (INVALID_ORDER, TRADE_ERROR),
        '-3131': (NOT_SUPPORTED, GENERAL_ERROR),
        '-3132': (INVALID_ORDER, TRADE_ERROR),
        '-3133': (INVALID_ORDER, TRADE_ERROR),
        '-3141': (INVALID_ORDER, TRADE_ERROR),
        '-3142': (INVALID_ORDER, TRADE_ERROR),
        '-3143': (INVALID_ORDER, TRADE_ERROR),
        '-3144': (INVALID_ORDER, TRADE_ERROR),
        '-3145': (INVALID_ORDER, TRADE_ERROR),
        '-3148': (INVALID_ORDER, TRADE_ERROR),
        '-3149': (INVALID_ORDER, TRADE_ERROR),
        '-3150': (NOT_SUPPORTED, GENERAL_ERROR),
        '-3151': (NOT_SUPPORTED, GENERAL_ERROR),
        '-3152': (INVALID_ORDER, TRADE_ERROR),
        '-3153': (INVALID_ORDER, TRADE_ERROR),
        'Account has insufficient balance for requested action': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Duplicate order sent': (INVALID_ORDER, TRADE_ERROR),
        'QTY is zero or less': (INVALID_ORDER, TRADE_ERROR),
        'This action disabled is on this account': (PERMISSION_DENIED, GENERAL_ERROR),
        'Unknown order sent': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Unsupported order combination': (INVALID_ORDER, TRADE_ERROR),
},
}

class ToobitSpotSdk(Base):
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

        self.session_unauth = ToobitSpotApi("", "", self.timeout,
                                            scraping=self.scraping,
                                            save_header=self.save_header, testnet=self.testnet)
        self.session_auth = ToobitSpotApi(self.api_key, self.secret, self.timeout,
                                          proxies=self.proxies,
                                          save_header=self.save_header, testnet=self.testnet)

        if self.create_symbol_details:
            self.load_symbols()

    # ── Core helpers ──────────────────────────────────────────────────────────

    def is_success(self, json):
        """
        Toobit success detection:
        - List response   → always success
        - Order response  → contains 'orderId'
        - Account info    → contains 'balances'
        - Open orders     → contains 'list' key (array) or is a plain list
        - Book ticker     → contains 'b' and 'a'
        - Errors          → contain 'code' (non-zero) and 'msg'
        - Empty dict {}   → treat as success (e.g. cancel_all, order test)
        """
        if json is None:
            return False
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # Explicit error: {"code": 1234, "msg": "..."}
        if 'code' in json and json.get('code') != 0:
            return False
        # Known success shapes
        if 'orderId' in json:
            return True
        if 'balances' in json:
            return True
        if 'b' in json and 'a' in json:
            return True
        if 'success' in json and json['success'] is True:
            return True
        if 'symbols' in json:
            return True
        # Empty dict (e.g. cancel all orders returns {})
        if json == {}:
            return True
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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             err = str(error).lower()
#             if "Balance insufficient" in str(error):
#                 return self.skip_message
#             if "balance insufficient" in err:
#                 return self.skip_message
#             if "MIN_NOTIONAL" in str(error):
#                 return self.skip_message
#             if "LOT_SIZE" in str(error):
#                 return self.skip_message
#             if "PRICE_FILTER" in str(error):
#                 return self.skip_message
#             if "INVALID_PARAM_VALUE" in str(error):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Toobit uses Binance-style uppercase symbols: BTCUSDT"""
        return symbol.upper()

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
                bid = cache_dict['value']['bid']
                ask = cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return bid, ask
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_book_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            # Response: {'t': ms, 's': symbol, 'b': bid, 'bq': bidQty, 'a': ask, 'aq': askQty}
            # When requesting all symbols, it may return a list
            if isinstance(response, list):
                # find our symbol
                for item in response:
                    if item.get('s') == self.reformat_symbol(symbol):
                        response = item
                        break
                else:
                    return 0, 0

            bid = response.get('b', 0)
            ask = response.get('a', 0)
            if not bid or not ask or float(bid) >= float(ask):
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

    def get_orderbook(self, symbol, limit=100, delay=-1):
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            # Response: {'t': ms, 'b': [[price, qty], ...], 'a': [[price, qty], ...]}
            if 'b' not in response or 'a' not in response:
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = [[float(e[0]), float(e[1])] for e in response.get('b', [])[:limit]]
            asks = [[float(e[0]), float(e[1])] for e in response.get('a', [])[:limit]]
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
                bid = cache_dict['value']['bid']
                ask = cache_dict['value']['ask']
                if bid == '' or ask == '':
                    return 0
                if float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_book_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            if isinstance(response, list):
                for item in response:
                    if item.get('s') == self.reformat_symbol(symbol):
                        response = item
                        break
                else:
                    return 0

            bid = response.get('b', 0)
            ask = response.get('a', 0)
            if not bid or not ask or float(bid) >= float(ask):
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

    def place_order(self, symbol, size, price, side, order_type='limit',
                    force='GTC', client_oid='', account='spot'):
        try:
            order_type_map = {
                'limit': 'LIMIT',
                'market': 'MARKET',
                'limit_maker': 'LIMIT_MAKER',
            }
            tif_map = {
                'gtc': 'GTC',
                'ioc': 'IOC',
                'fok': 'FOK',
            }
            params = {
                'symbol': self.reformat_symbol(symbol),
                'side': side.upper(),
                'type': order_type_map.get(order_type.lower(), order_type.upper()),
                'quantity': common.float_to_str(size),
                'timeInForce': tif_map.get(force.lower(), force.upper()),
            }
            if order_type.lower() != 'market':
                params['price'] = common.float_to_str(price)
            if client_oid:
                params['newClientOrderId'] = client_oid

            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, start_time, end_time, page=1, limit=500, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'limit': limit,
            }
            if start_time:
                params['startTime'] = start_time
            if end_time:
                params['endTime'] = end_time
            response = self.session_auth.get_trade_history(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=60, delay=-1):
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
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
        try:
            trades = self.get_market_trades(symbol, limit)
            if not self.is_success(trades) or not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    # Toobit returns short keys: t/p/q/ibm
                    price = float(trade.get('p', trade.get('price', 0)))
                    quantity = float(trade.get('q', trade.get('qty',
                                       trade.get('size',
                                       trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('t', trade.get('time', trade.get('ts', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'ibm' in trade:
                        is_buyer_maker = bool(trade['ibm'])
                    elif is_buyer_maker is None and 'side' in trade:
                        side = str(trade['side']).lower()
                        is_buyer_maker = side in ('sell', 's')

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
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': timeframe,
                'limit': limit,
            }
            if start_time:
                params['startTime'] = int(start_time)
            if end_time:
                params['endTime'] = int(end_time)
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

            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else response.get('data', [])
            normalized = []
            for c in candles:
                if isinstance(c, list) and len(c) >= 6:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5])
                    qv = float(c[7]) if len(c) > 7 else 0.0
                    n = int(c[8]) if len(c) > 8 else 0
                    if ts < 10**12:
                        ts *= 1000
                    normalized.append([ts, o, h, l, cl, v, qv, n])
                elif isinstance(c, dict):
                    ts = int(c.get('t', c.get('time', 0)))
                    o = float(c.get('o', c.get('open', 0)))
                    h = float(c.get('h', c.get('high', 0)))
                    l = float(c.get('l', c.get('low', 0)))
                    cl = float(c.get('c', c.get('close', 0)))
                    v = float(c.get('v', c.get('volume', 0)))
                    qv = float(c.get('qv', c.get('quoteVolume', 0)))
                    if ts < 10**12:
                        ts *= 1000
                    normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        """Returns raw exchangeInfo['symbols'] list."""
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
            response = self.session_unauth.get_exchange_info()
            if not self.is_success(response):
                raise Exception(response)
            symbols = response.get('symbols', [])
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                symbols,
                9999
            )
            return symbols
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
            response = self.session_unauth.get_ticker_24hr()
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
        """
        Build precision/filter config from exchangeInfo symbols.

        Each symbol has filters:
          PRICE_FILTER  → tickSize (price step)
          LOT_SIZE      → minQty, stepSize
          MIN_NOTIONAL  → minNotional (min order in quote currency)
          TRADE_AMOUNT  → minAmount (also min quote value, cross-check with MIN_NOTIONAL)

        Returns {symbol: {mintradeAmount, mintradingQty, minStepQty, minStepPrice,
                          qtyPrecision, pricePrecision, allowTradingAPI}}
        """
        def _decimal_places(value_str):
            """Count decimal places from a string like '0.0001' → 4"""
            try:
                s = str(value_str).rstrip('0')
                if '.' in s:
                    return len(s.split('.')[1])
                return 0
            except Exception:
                return 0

        def _process_symbol_info(info):
            try:
                filters = {f['filterType']: f for f in info.get('filters', [])}

                price_filter = filters.get('PRICE_FILTER', {})
                lot_size = filters.get('LOT_SIZE', {})
                min_notional = filters.get('MIN_NOTIONAL', {})

                tick_size = price_filter.get('tickSize', '0.01')
                step_size = lot_size.get('stepSize', '0.00000001')
                min_qty = lot_size.get('minQty', '0')
                min_notional_val = float(min_notional.get('minNotional', '5'))

                price_prec = _decimal_places(tick_size)
                qty_prec = _decimal_places(step_size)

                return {
                    'mintradeAmount': min_notional_val,
                    'mintradingQty': float(min_qty),
                    'minStepQty': float(step_size),
                    'minStepPrice': float(tick_size),
                    'qtyPrecision': qty_prec,
                    'pricePrecision': price_prec,
                    'allowTradingAPI': info.get('status', '') == 'TRADING',
                }
            except Exception as e:
                self.log(f"Error processing symbol info: {e}")
                return None

        symbol_details = self.get_symbol_details(delay)
        config = {}
        if not isinstance(symbol_details, list):
            return config

        if symbol is None:
            for info in symbol_details:
                sym_key = info.get('symbol', '')
                processed = _process_symbol_info(info)
                if processed:
                    config[sym_key] = processed
        else:
            for info in symbol_details:
                sym_key = info.get('symbol', '')
                if sym_key == self.reformat_symbol(symbol):
                    processed = _process_symbol_info(info)
                    if processed:
                        config[symbol] = processed
                    return config
            # Fallback to Redis cache
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PRECISIONS,
                self._cache_key(),
                symbol
            )
            if cache_dict:
                config[symbol] = cache_dict['value']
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
            response = self.session_auth.get_account_info()
            if not self.is_success(response):
                raise Exception(response)
            # Return the balances list directly for uniform processing
            balances = response.get('balances', response)
            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
self._user_key(''),
                balances,
                9999
            )
            return balances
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
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                raise Exception(wallet)
            for item in wallet:
                if item.get('asset') == token:
                    total = float(item.get('total', 0))
                    free = float(item.get('free', 0))
                    result = {'balance': total, 'available': free}
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        result,
                        9999
                    )
                    return total, free
            return 0, 0
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            params = {}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['clientOrderId'] = clientOid
            else:
                raise Exception("orderId or clientOid required")
            response = self.session_auth.cancel_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[]):
        """Cancel multiple orders by ID list (batches of 100)."""
        try:
            if not orderId:
                raise Exception("Empty orderId list")
            # Toobit accepts comma-separated IDs
            ids_str = ','.join(str(i) for i in orderId[:100])
            params = {'ids': ids_str}
            response = self.session_auth.cancel_orders_by_ids(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0 and orderId is not None:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId or clientOid)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("orderId or clientOid required")
            response = self.session_auth.get_order(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId or clientOid),
                response,
                9999
            )
            return response
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        cache_key = self._user_key(symbol or 'all')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                cache_key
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
                cache_key,
                response,
                30
            )
            return response
        except Exception as e:
            return self.log_error(e)

    def get_all_orders(self, page=1, limit=100, delay=-1):
        """Alias for get_open_orders for compatibility."""
        return self.get_open_orders(delay=delay)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {'limit': limit}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            if start_time:
                params['startTime'] = start_time
            if end_time:
                params['endTime'] = end_time
            response = self.session_auth.get_history_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orderList):
        """
        Place multiple orders at once (max 20, same symbol).
        orderList: list of dicts with {side, type, quantity, price, newClientOrderId}
        """
        try:
            params = {'list': orderList}
            response = self.session_auth.batch_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:32]
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned}{random_suffix}"[:32]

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

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,
                                client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_order = self.get_open_orders(symbol)
            if not self.is_success(all_order):
                sleep(0.5)
                continue
            count_same_price = sum(
                1 for o in all_order
                if o.get('symbol') == self.reformat_symbol(symbol)
                and o.get('side', '').upper() == 'SELL'
                and float(o.get('price', 0)) == float(ask_price)
            )
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_order)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,
                               client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_order = self.get_open_orders(symbol)
            if not self.is_success(all_order):
                sleep(0.5)
                continue
            count_same_price = sum(
                1 for o in all_order
                if o.get('symbol') == self.reformat_symbol(symbol)
                and o.get('side', '').upper() == 'BUY'
                and float(o.get('price', 0)) == float(bid_price)
            )
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_order)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders={}):
        if all_orders == {} or all_orders is None:
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                return self.skip_message
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in all_orders:
            if order.get('symbol') != re_symbol:
                continue
            if order.get('side', '').upper() != side.upper():
                continue
            if skip_text_id is not None:
                client_oid = order.get('clientOrderId', '')
                if skip_text_id in str(client_oid):
                    continue
            if float(order.get('price', 0)) == float(skip_price) and count_same_price == 0:
                count_same_price += 1
                continue
            orders_id.append(order.get('orderId'))

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        balances = self.get_account_wallet()
        tickers = self.get_tickers(9999)
        prices = {}

        if not self.is_success(balances):
            return total, usdt, assets

        if self.is_success(tickers):
            for item in tickers:
                sym = item.get('s', '')
                prices[sym] = float(item.get('c', 0) or 0)

        for item in balances:
            currency = item.get('asset', '')
            if currency in skip_token:
                continue
            free = float(item.get('free', 0) or 0)
            locked = float(item.get('locked', 0) or 0)
            balance = free + locked
            if balance == 0:
                continue

            if currency == 'USDT':
                total += balance
                usdt = free
                assets['USDT'] = [balance, free, locked]
            else:
                sym = f"{currency}USDT"
                price = prices.get(sym, 0)
                usd_value = price * balance
                assets[currency] = [usd_value, free, locked]
                total += usd_value

        return total, usdt, assets

    def get_currencies(self, delay=-1):
        """Get all coins/currencies info (from exchangeInfo coins array)."""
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
            response = self.session_unauth.get_exchange_info()
            if not self.is_success(response):
                raise Exception(response)
            coins = response.get('coins', [])
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "",
                coins,
                99999
            )
            return coins
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import json
    import orjson
    import os
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['TOOBIT_MAIN']
    client = ToobitSpotSdk({
        'api_key': account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'debug': True,
    })
    print(client.get_bid_ask("BTCUSDT"))
    print(client.get_balance("USDT"))
    print(client.total_assets())

ToobitSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
