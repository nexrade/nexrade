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
from nexrade.api.pionex import PionexSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1M', '5m': '5M', '15m': '15M', '30m': '30M',
    '1h': '60M', '4h': '4H', '8h': '8H', '12h': '12H',
    '1d': '1D',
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
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'TRADE_ORDER_NOT_FOUND': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # venue-doc labels:
        'APIKEY_LOST': (AUTHENTICATION, GENERAL_ERROR),
        'SIGNATURE_LOST': (AUTHENTICATION, GENERAL_ERROR),
        'IP_NOT_WHITELISTED': (PERMISSION_DENIED, GENERAL_ERROR),
        'INVALID_APIKEY': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_SIGNATURE': (AUTHENTICATION, GENERAL_ERROR),
        'APIKEY_EXPIRED': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_TIMESTAMP': (AUTHENTICATION, GENERAL_ERROR),
        'PERMISSION_DENIED': (PERMISSION_DENIED, GENERAL_ERROR),
        'TRADE_INVAILD_SYMBOL': (BAD_SYMBOL, GENERAL_ERROR),
        'INVALID_SYMBOL': (BAD_SYMBOL, GENERAL_ERROR),
        'PARAMETER_ERROR': (INVALID_ORDER, TRADE_ERROR),
        'DUAL_PARAMETER_ERROR': (INVALID_ORDER, TRADE_ERROR),
        'TRADE_VALIDATION_LIMIT_EXCEED': (INVALID_ORDER, TRADE_ERROR),
},
}

class PionexSpotSdk(Base):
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
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE

        self.session_unauth = PionexSpotApi("", "", self.timeout,
                                            scraping=self.scraping,
                                            save_header=self.save_header, testnet=self.testnet)
        self.session_auth = PionexSpotApi(self.api_key, self.secret, self.timeout,
                                          proxies=self.proxies,
                                          save_header=self.save_header, testnet=self.testnet)

        if self.create_symbol_details:
            self.load_symbols()

    # ── Core helpers ──────────────────────────────────────────────────────────

    def is_success(self, json):
        """
        Pionex success shape: {"result": true, "data": {...}, "timestamp": ...}
        Failure shape:        {"result": false, "code": "...", "message": "..."}
        """
        if json is None:
            return False
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        return json.get('result', False) is True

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
#             err = str(error).upper()
#             for keyword in ('BALANCE_NOT_ENOUGH', 'INSUFFICIENT', 'MIN_NOTIONAL',
#                             'LOT_SIZE', 'PRICE_FILTER', 'INVALID_PARAM'):
#                 if keyword in err:
#                     return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'order not found' in err:
#                 return self.skip_message
#             if 'TRADE_ORDER_NOT_FOUND' in str(error):
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Pionex uses underscore-separated uppercase: BTC_USDT"""
        if '_' not in symbol:
            for quote in ('USDT', 'USDC', 'BTC', 'ETH', 'BNB'):
                if symbol.upper().endswith(quote):
                    base = symbol[:-len(quote)]
                    return f"{base}_{quote}"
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
            data = response['data']
            bids = data.get('bids', [])
            asks = data.get('asks', [])
            if not bids or not asks:
                return 0, 0
            bid = bids[0][0]
            ask = asks[0][0]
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

    def get_orderbook(self, symbol, limit=20, delay=-1):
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
            if not self.is_success(response):
                raise Exception(response)
            data = response['data']
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                data,
                30
            )
            return data
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol.upper()
            params = {'symbol': re_symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', response)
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
                bid = cache_dict['value']['bid']
                ask = cache_dict['value']['ask']
                if bid == '' or ask == '':
                    return 0
                if float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        bid, ask = self.get_bid_ask(symbol, delay)
        if not bid or not ask:
            return 0
        return float(ask) if is_ask else float(bid)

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
            response = self.session_unauth.get_tickers()
            if not self.is_success(response):
                raise Exception(response)
            tickers = response['data']['tickers']
            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "",
                tickers,
                9999
            )
            return tickers
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Pionex stores tickers under ``response['data']['tickers']`` which is
        what ``get_tickers()`` already returns (a flat list), so the standard
        unwrap / normalize path works without further envelope handling.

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
            data = response['data'].get('trades', [])
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                data,
                30
            )
            return data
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
                    side = str(trade.get('side', '')).lower()
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('size',
                                          trade.get('amount',
                                          trade.get('qty',
                                          trade.get('quantity', 0))))),
                        'timestamp': int(trade.get('timestamp',
                                           trade.get('time',
                                           trade.get('ts', 0)))),
                        'is_buyer_maker': side in ('sell', 'ask')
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
            return response['data'].get('klines', [])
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

            data = response.get('data', {}) if isinstance(response, dict) else {}
            klines = data.get('klines', []) if isinstance(data, dict) else []
            normalized = []
            for c in klines:
                if isinstance(c, dict):
                    ts = int(c.get('time', c.get('timestamp', 0)))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('quoteVolume', 0))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                    qv = float(c[6]) if len(c) > 6 else 0.0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        """
        Returns raw symbols list from GET /api/v1/market/symbols.
        Each item: {symbol, baseCurrency, quoteCurrency, basePrecision,
                    quotePrecision, minAmount, minOrderValue, ...}
        """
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
            symbols = response['data'].get('symbols', [])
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

    def get_precision(self, symbol=None, delay=999):
        """
        Build precision config from Pionex /api/v1/market/symbols.
        Fields:
          basePrecision   → qtyPrecision + minStepQty
          quotePrecision  → pricePrecision + minStepPrice
          minAmount       → mintradingQty (min base qty)
          minOrderValue   → mintradeAmount (min quote value)
          enable          → allowTradingAPI
        """
        def _process(info):
            qty_prec = int(info.get('basePrecision', 6))
            price_prec = int(info.get('quotePrecision', 2))
            return {
                'mintradeAmount': float(info.get('minOrderValue', 0)),
                'mintradingQty': float(info.get('minAmount', 0)),
                'minStepQty': 10 ** (-qty_prec),
                'minStepPrice': 10 ** (-price_prec),
                'qtyPrecision': qty_prec,
                'pricePrecision': price_prec,
                'allowTradingAPI': bool(info.get('enable', True)),
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}
        if not isinstance(symbol_details, list):
            return config

        if symbol is None:
            for info in symbol_details:
                sym_key = info.get('symbol', '')
                config[sym_key] = _process(info)
        else:
            re_symbol = self.reformat_symbol(symbol)
            for info in symbol_details:
                if info.get('symbol') == re_symbol:
                    config[symbol] = _process(info)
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
            response = self.session_auth.get_account_balances()
            if not self.is_success(response):
                raise Exception(response)
            balances = response['data']['balances']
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
                if item.get('coin') == token:
                    free = float(item.get('free', 0))
                    frozen = float(item.get('frozen', 0))
                    total = free + frozen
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

    # ── Order management ──────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, order_type='limit',
                    force='GTC', client_oid='', account='spot'):
        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'side': side.upper(),
                'type': order_type.upper(),
                'size': common.float_to_str(size),
            }
            if order_type.lower() != 'market':
                params['price'] = common.float_to_str(price)
            if client_oid:
                params['clientOrderId'] = client_oid
            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orderList):
        """
        Place multiple orders. orderList: [{side, type, size, price, clientOrderId}, ...]
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            for o in orderList:
                o['symbol'] = re_symbol
            params = {'orders': orderList}
            response = self.session_auth.batch_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            if not orderId:
                raise Exception("orderId required")
            params = {'symbol': self.reformat_symbol(symbol), 'orderId': orderId}
            response = self.session_auth.cancel_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[]):
        """Cancel multiple orders sequentially (Pionex has no batch cancel by IDs)."""
        results = []
        for oid in orderId:
            result = self.cancel_order(symbol, oid)
            results.append(result)
        return results if results else self.skip_message

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0 and orderId is not None:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if not orderId:
                raise Exception("orderId required")
            params = {'symbol': self.reformat_symbol(symbol), 'orderId': orderId}
            response = self.session_auth.get_order(params)
            if not self.is_success(response):
                raise Exception(response)
            data = response['data']
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId),
                data,
                9999
            )
            return data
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
            orders = response['data'].get('orders', [])
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                cache_key,
                orders,
                30
            )
            return orders
        except Exception as e:
            return self.log_error(e)

    def get_all_orders(self, page=1, limit=100, delay=-1):
        return self.get_open_orders(delay=delay)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
            if start_time:
                params['startTime'] = int(start_time)
            if end_time:
                params['endTime'] = int(end_time)
            response = self.session_auth.get_history_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response['data'].get('orders', [])
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, start_time, end_time, page=1, limit=200, delay=-1):
        try:
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
            if start_time:
                params['startTime'] = int(start_time)
            if end_time:
                params['endTime'] = int(end_time)
            response = self.session_auth.get_trade_history(params)
            if not self.is_success(response):
                raise Exception(response)
            return response['data'].get('trades', [])
        except Exception as e:
            return self.log_error(e)

    # ── Convenience helpers ───────────────────────────────────────────────────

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
            count_same_price = sum(
                1 for o in all_orders
                if o.get('symbol') == re_symbol
                and o.get('side', '').upper() == 'SELL'
                and float(o.get('price', 0)) == float(ask_price)
            )
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,
                               client_oid=None, skip_text_id=None):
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
            count_same_price = sum(
                1 for o in all_orders
                if o.get('symbol') == re_symbol
                and o.get('side', '').upper() == 'BUY'
                and float(o.get('price', 0)) == float(bid_price)
            )
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders=None):
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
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
                if skip_text_id in str(order.get('clientOrderId', '')):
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
                prices[item.get('symbol', '')] = float(item.get('close', 0) or 0)

        for item in balances:
            currency = item.get('coin', '')
            if currency in skip_token:
                continue
            free = float(item.get('free', 0) or 0)
            frozen = float(item.get('frozen', 0) or 0)
            balance = free + frozen
            if balance == 0:
                continue

            if currency == 'USDT':
                total += balance
                usdt = free
                assets['USDT'] = [balance, free, frozen]
            else:
                sym = f"{currency}_USDT"
                price = prices.get(sym, 0)
                usd_value = price * balance
                assets[currency] = [usd_value, free, frozen]
                total += usd_value

        return total, usdt, assets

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
            response = self.session_unauth.get_symbols()
            if not self.is_success(response):
                raise Exception(response)
            data = response['data'].get('symbols', [])
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "",
                data,
                99999
            )
            return data
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import json
    import orjson
    import os
    # account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['PIONEX_MAIN']
    client = PionexSpotSdk({
        # 'api_key': account_api['API_KEY'],
        # 'secret': account_api['API_SECRET'],
        'debug': True,
    })
    print(client.get_bid_ask("BTCUSDT"))
    # print(client.get_balance("USDT"))
    print(client.get_price("BTCUSDT"))
    # print(client.total_assets())

PionexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
