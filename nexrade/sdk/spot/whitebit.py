import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import re
import random
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.whitebit import WhiteBitSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '8h': '8h',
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
        'does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'frozen': (OPERATION_FAILED, TRADE_ERROR),
        'Insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'Too many requests': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),
            # derived labels (skip on match):
        '422': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Amount must be greater than 0': (INVALID_ORDER, TRADE_ERROR),
        'Enable your key in API settings': (PERMISSION_DENIED, GENERAL_ERROR),
        'fee must be no less than': (INVALID_ORDER, TRADE_ERROR),
        'Given amount is less than min amount': (INVALID_ORDER, TRADE_ERROR),
        'Invalid payload.': (INVALID_ORDER, TRADE_ERROR),
        'limit must be less than or equal to': (INVALID_ORDER, TRADE_ERROR),
        'Market is not available': (BAD_SYMBOL, GENERAL_ERROR),
        'Min amount step': (INVALID_ORDER, TRADE_ERROR),
        'Not enough balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Not enough balance.': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        't have such amount for transfer': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'The market format is invalid.': (BAD_SYMBOL, GENERAL_ERROR),
        'The order id field is required.': (INVALID_ORDER, TRADE_ERROR),
        'The Price should be greater than or equal to': (INVALID_ORDER, TRADE_ERROR),
        'The Price should be less than or equal to': (INVALID_ORDER, TRADE_ERROR),
        'The selected from is invalid.': (INVALID_ORDER, TRADE_ERROR),
        'This action is unauthorized': (PERMISSION_DENIED, GENERAL_ERROR),
        'This action is unauthorized.': (PERMISSION_DENIED, GENERAL_ERROR),
        'This API Key is not authorized to perform this action.': (PERMISSION_DENIED, GENERAL_ERROR),
        'Total is less than': (INVALID_ORDER, TRADE_ERROR),
        'Unauthorized request.': (AUTHENTICATION, GENERAL_ERROR),
        'Unexecuted order was not found.': (ORDER_NOT_FOUND, CANCEL_ERROR),
},
}

class WhiteBitSpotSdk(Base):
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
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = WhiteBitSpotApi("", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = WhiteBitSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if json is None:
            return False
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # Public error: {"success": false, "message": "..."}
        if json.get('success') is False:
            return False
        # Private error: {"code": <non-zero>, "message": "..."}
        if 'code' in json and json['code'] != 0:
            return False
        # Orderbook response
        if 'bids' in json and 'asks' in json:
            return True
        # Any other dict (order, balance, markets, etc.) is a success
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
#         elif func == 'place_order' or func == 'batch_place_orders':
#             err = str(error).lower()
#             if 'Insufficient' in str(error) or 'Not enough' in str(error):
#                 return self.skip_message
#             if 'Too many requests' in str(error):
#                 return self.skip_message
#             if 'frozen' in err:
#                 return self.skip_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if 'not found' in err or 'does not exist' in err:
#                 return self.skip_message
#         elif func == 'get_open_orders':
#             return []
#         elif func == 'get_order':
#             return {}
#         sleep(random.randint(self.error_waiting, (self.error_waiting + 5) * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        if '_' in symbol:
            return symbol
        if symbol.endswith('USDT'):
            return f"{symbol[:-4]}_USDT"
        elif symbol.endswith('USD'):
            return f"{symbol[:-3]}_USD"
        elif symbol.endswith('BTC'):
            return f"{symbol[:-3]}_BTC"
        elif symbol.endswith('ETH'):
            return f"{symbol[:-3]}_ETH"
        return symbol

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)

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
            params = {'market': symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            bids = response.get('bids', [])
            asks = response.get('asks', [])

            bid = float(bids[0][0]) if bids else 0
            ask = float(asks[0][0]) if asks else 0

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

    def get_orderbook(self, symbol, limit=150, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {'market': symbol, 'limit': min(limit, 100)}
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
            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {'market': re_symbol, 'limit': min(limit, 100)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])[:limit]
            raw_asks = response.get('asks', [])[:limit]

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids, "asks": asks}

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)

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
            params = {'market': symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            bids = response.get('bids', [])
            asks = response.get('asks', [])

            bid = float(bids[0][0]) if bids else 0
            ask = float(asks[0][0]) if asks else 0

            if bid >= ask:
                return 0

            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return ask if is_ask else bid

        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {'market': symbol}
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
        Whitebit uses: price, base_volume (quantity), trade_timestamp, type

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
                    # Whitebit uses base_volume for the quantity
                    quantity = float(trade.get('base_volume', 0))
                    timestamp = int(trade.get('trade_timestamp', 0))

                    # Convert seconds to milliseconds if needed
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp = timestamp * 1000

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': trade.get('type', '').lower() == 'sell'
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, start_time=None, end_time=None, limit=500, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            params = {'market': symbol, 'limit': limit, 'offset': 0}
            response = self.session_auth.get_trade_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=1440):
        current_function = inspect.currentframe().f_code.co_name
        re_symbol = self.reformat_symbol(symbol)
        try:
            params = {
                'market': re_symbol,
                'interval': timeframe,
                'limit': limit
            }
            if start_time:
                params['start'] = int(start_time )
            if end_time:
                params['end'] = int(end_time )

            response = self.session_unauth.get_klines(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=1440):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market': re_symbol,
                'interval': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['start'] = start_ms // 1000
            if end_ms:
                params['end'] = end_ms // 1000

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else response.get('result', [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('time', 0))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('amount', 0))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    cl = float(c[2])
                    h = float(c[3])
                    l = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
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
        def _process_symbol_info(info):
            try:
                stock_prec = int(info.get('stockPrec', 8))
                money_prec = int(info.get('moneyPrec', 8))
                return {
                    # minAmount = min BASE qty, minTotal = min QUOTE order value
                    'mintradeAmount': float(info.get('minTotal', '0')),
                    'mintradingQty':  float(info.get('minAmount', '0')),
                    'minStepPrice':   float(10 ** -money_prec),
                    'minStepQty':     float(10 ** -stock_prec),
                    'qtyPrecision':   stock_prec,
                    'pricePrecision': money_prec,
                    'allowTradingAPI': True,
                }
            except Exception as e:
                # Skip symbols with invalid data instead of logging
                return None

        # markets response from WhiteBit API is wrapped: {"success": true, "result": [...]}
        markets = self.get_symbol_details(delay)
        config = {}

        # Unwrap the response if it's wrapped in {"success": ..., "result": ...}
        if isinstance(markets, dict) and 'result' in markets:
            markets = markets['result']

        # Handle both list and dict responses
        if isinstance(markets, list):
            market_items = [(m.get('name', ''), m) for m in markets if isinstance(m, dict)]
        elif isinstance(markets, dict):
            market_items = list(markets.items())
        else:
            return config

        if symbol is None:
            for market_name, info in market_items:
                if not market_name or not isinstance(info, dict):
                    continue
                key = market_name.replace('_', '')
                processed = _process_symbol_info(info)
                if processed:
                    config[key] = processed
        else:
            for market_name, info in market_items:
                if not market_name or not isinstance(info, dict):
                    continue
                key = market_name.replace('_', '')
                if key == symbol:
                    processed = _process_symbol_info(info)
                    if processed:
                        config[symbol] = processed
                    return config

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
            response = self.session_auth.get_balance()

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
            balances = self.get_account_wallet(delay)
            token_upper = token.upper()
            if isinstance(balances, dict) and token_upper in balances:
                balance_info = balances[token_upper]
                available = float(balance_info.get('available', 0))
                freeze = float(balance_info.get('freeze', 0))
                total = available + freeze
                result = {'balance': total, 'available': available}
                self.redis_cache.save_data(
                    self.redis_cache.BALANCE,
                    self._cache_key(),
                    self._user_key(token),
                    result,
                    9999
                )
                return total, available
            return 0, 0

        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='GTC', client_oid=''):
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            params = {
                'market': symbol,
                'side': side.lower(),
                'amount': common.float_to_str(size),
            }

            if client_oid:
                params['clientOrderId'] = client_oid

            if order_type.lower() == 'limit':
                params['price'] = common.float_to_str(price)
                if force.upper() == 'IOC':
                    params['ioc'] = True
                elif force.upper() in ('PO', 'POST_ONLY'):
                    params['postOnly'] = True
                response = self.session_auth.place_order(params)
            else:
                response = self.session_auth.place_market_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)

        if delay > 0:
            cache_key = self._user_key(order_id or client_oid)
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {'market': symbol}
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

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            params = {'market': symbol}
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
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            results = []
            for order_id in order_ids:
                result = self.cancel_order(symbol, order_id=order_id)
                results.append(result)
                sleep(0.1)
            for oid in client_oids:
                result = self.cancel_order(symbol, client_oid=oid)
                results.append(result)
                sleep(0.1)
            return results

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
                params['market'] = self.reformat_symbol(symbol)

            response = self.session_auth.get_open_orders(params)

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

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            params = {
                'market': symbol,
                'limit': limit,
                'offset': 0
            }
            response = self.session_auth.get_order_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        current_function = inspect.currentframe().f_code.co_name
        symbol = self.reformat_symbol(symbol)
        try:
            normalized_orders = []
            for order in order_list:
                normalized = {
                    'side': order.get('side', '').lower(),
                    'amount': str(order.get('orderQty') or order.get('amount')),
                    'price': str(order.get('orderPrice') or order.get('price'))
                }
                if 'id' in order:
                    normalized['clientOrderId'] = order['id']
                elif 'clientOrderId' in order:
                    normalized['clientOrderId'] = order['clientOrderId']
                normalized_orders.append(normalized)

            params = {
                'market': symbol,
                'orders': normalized_orders
            }

            response = self.session_auth.batch_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, side="buy", skip_price=0, skip_text_id=None, all_orders={}):
        symbol = self.reformat_symbol(symbol)
        try:
            if not all_orders:
                all_orders = self.get_open_orders(symbol, delay=0)

            orders_list = []
            if isinstance(all_orders, dict):
                if 'records' in all_orders:
                    orders_list = all_orders['records']
                elif 'data' in all_orders:
                    orders_list = all_orders['data']
                else:
                    orders_list = list(all_orders.values()) if all_orders else []
            elif isinstance(all_orders, list):
                orders_list = all_orders

            count_same_price = 0
            for order in orders_list:
                order_side = order.get('side', '').lower()
                order_price = float(order.get('price', 0))
                order_id = order.get('orderId') or order.get('id')
                client_order_id = order.get('clientOrderId', '')

                if order_side != side.lower():
                    continue

                if skip_price > 0 and abs(order_price - skip_price) < (skip_price * 0.0001):
                    count_same_price += 1
                    if count_same_price >= 2:
                        self.cancel_order(symbol, order_id=order_id)
                        sleep(0.5)
                    continue

                if skip_text_id and skip_text_id in client_order_id:
                    continue

                self.cancel_order(symbol, order_id=order_id)
                sleep(0.5)

        except Exception as e:
            self.log(f"Error in cancel_side_orders: {e}")

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price, _ = self.get_bid_ask(symbol, delay=0)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, 'buy', client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                _, ask_price = self.get_bid_ask(symbol, delay=0)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, 'sell', client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            if bid_price == 0:
                bid_price, _ = self.get_bid_ask(symbol, delay=0)
                if bid_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))
                    continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(min(0.3 * retry_count, 1.0))
                continue
            orders_list = all_orders if isinstance(all_orders, list) else all_orders.get('records', [])
            count_same_price = sum(1 for o in orders_list if float(o.get('price', 0)) == float(bid_price))
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, 'buy', 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, 'buy', client_oid=client_oid)
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            if ask_price == 0:
                _, ask_price = self.get_bid_ask(symbol, delay=0)
                if ask_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))
                    continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(min(0.3 * retry_count, 1.0))
                continue
            orders_list = all_orders if isinstance(all_orders, list) else all_orders.get('records', [])
            count_same_price = sum(1 for o in orders_list if float(o.get('price', 0)) == float(ask_price))
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, 'sell', 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, 'sell', client_oid=client_oid)
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))
        return place_order

    def total_assets(self, skip_token=[]):
        total_usdt = 0
        usdt_balance = 0
        assets = {}
        try:
            balances = self.get_account_wallet(delay=0)
            if not isinstance(balances, dict):
                return total_usdt, usdt_balance, assets

            for token, balance_info in balances.items():
                if token in skip_token:
                    continue
                available = float(balance_info.get('available', 0))
                freeze = float(balance_info.get('freeze', 0))
                total = available + freeze
                if total <= 0:
                    continue
                if token == 'USDT':
                    usdt_balance = available
                    total_usdt += total
                    assets['USDT'] = [total, available, freeze]
                else:
                    try:
                        sym = self.reformat_symbol(f"{token}USDT")
                        price = self.get_price(sym, is_ask=False, delay=1)
                        usd_value = total * price if price > 0 else 0
                        if usd_value > 0:
                            total_usdt += usd_value
                        assets[token] = [usd_value, available, freeze]
                    except Exception:
                        assets[token] = [0, available, freeze]

        except Exception as e:
            self.log(f"Error in total_assets: {e}")

        return total_usdt, usdt_balance, assets

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]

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
            response = self.session_unauth.get_assets()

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


if __name__ == '__main__':
    import json
    import orjson
    import time

    env_account = 'WHITEBIT_MAIN'
    # account_api = orjson.loads(os.environ['BOT_ACCOUNT'])[env_account]
    spot_client = WhiteBitSpotSdk({
        'create_symbol_details': True,
        # 'api_key': account_api['API_KEY'],
        # 'secret': account_api['API_SECRET'],
    })

    print(spot_client.get_price("BTCUSDT"))

WhiteBitSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
