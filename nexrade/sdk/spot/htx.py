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
from datetime import datetime, timedelta
from nexrade.utils import common
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.htx import HTXSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '60min', '4h': '4hour',
    '1d': '1day', '1w': '1week', '1M': '1mon',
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
        'account balance insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'incorrect order state': (OPERATION_FAILED, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'order amount precision error': (INVALID_SIZE, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order total cannot be lower than': (OPERATION_FAILED, TRADE_ERROR),
        'order total cannot be lower than: 10 usdt': (OPERATION_FAILED, TRADE_ERROR),
        'order-limitorder-price-max-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-price-sell-max-error': (INVALID_ORDER, TRADE_ERROR),
        'the price cannot be lower than': (INVALID_PRICE, TRADE_ERROR),
        'trade account balance is not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
            # derived labels (skip on match):
        '1003': (AUTHENTICATION, GENERAL_ERROR),
        '1010': (PERMISSION_DENIED, GENERAL_ERROR),
        '1013': (BAD_SYMBOL, GENERAL_ERROR),
        '1017': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '1034': (INVALID_ORDER, TRADE_ERROR),
        '1036': (INVALID_ORDER, TRADE_ERROR),
        '1039': (INVALID_ORDER, TRADE_ERROR),
        '1041': (INVALID_ORDER, TRADE_ERROR),
        '1047': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '1048': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '1051': (INVALID_ORDER, TRADE_ERROR),
        '1061': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '1066': (BAD_SYMBOL, GENERAL_ERROR),
        '1067': (INVALID_ORDER, TRADE_ERROR),
        '1094': (INVALID_ORDER, TRADE_ERROR),
        '1220': (PERMISSION_DENIED, GENERAL_ERROR),
        '1303': (INVALID_ORDER, TRADE_ERROR),
        '1461': (INVALID_ORDER, TRADE_ERROR),
        '4007': (INVALID_ORDER, TRADE_ERROR),
        '403': (AUTHENTICATION, GENERAL_ERROR),
        'account-frozen-balance-insufficient-error': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'API key has no permission': (PERMISSION_DENIED, GENERAL_ERROR),
        'api-not-support-temp-addr': (PERMISSION_DENIED, GENERAL_ERROR),
        'api-signature-check-failed': (AUTHENTICATION, GENERAL_ERROR),
        'api-signature-not-valid': (AUTHENTICATION, GENERAL_ERROR),
        'bad-request': (INVALID_ORDER, TRADE_ERROR),
        'base-currency-chain-error': (INVALID_ORDER, TRADE_ERROR),
        'base-date-limit-error': (INVALID_ORDER, TRADE_ERROR),
        'base-record-invalid': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'base-symbol-error': (BAD_SYMBOL, GENERAL_ERROR),
        'base-symbol-trade-disabled': (BAD_SYMBOL, GENERAL_ERROR),
        'base-withdraw-fee-error': (INVALID_ORDER, TRADE_ERROR),
        'dw-insufficient-balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'dw-withdraw-min-limit': (INVALID_ORDER, TRADE_ERROR),
        'invalid symbol': (BAD_SYMBOL, GENERAL_ERROR),
        'invalid-address': (INVALID_ORDER, TRADE_ERROR),
        'invalid-amount': (INVALID_ORDER, TRADE_ERROR),
        'order-etp-nav-price-max-error': (INVALID_ORDER, TRADE_ERROR),
        'order-holding-limit-failed': (INVALID_ORDER, TRADE_ERROR),
        'order-invalid-price': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-amount-max-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-amount-min-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-price-buy-max-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-price-buy-min-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-price-min-error': (INVALID_ORDER, TRADE_ERROR),
        'order-limitorder-price-sell-min-error': (INVALID_ORDER, TRADE_ERROR),
        'order-marketorder-amount-min-error': (INVALID_ORDER, TRADE_ERROR),
        'order-orderprice-precision-error': (INVALID_ORDER, TRADE_ERROR),
        'order-orderstate-error': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order-queryorder-invalid': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order-stop-order-hit-trigger': (INVALID_ORDER, TRADE_ERROR),
        'order-value-min-error': (INVALID_ORDER, TRADE_ERROR),
        'require-symbol': (BAD_SYMBOL, GENERAL_ERROR),
        'symbol trade not open now': (BAD_SYMBOL, GENERAL_ERROR),
        'validation-constraints-required': (INVALID_ORDER, TRADE_ERROR),
        'validation-format-error': (INVALID_ORDER, TRADE_ERROR),
},
}

class HTXSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.account_id =  config.get('account_id', None)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
        self.redis_cache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting',self.error_waiting)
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
        self.session_unauth = HTXSpotApi("", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = HTXSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if isinstance(json, dict):
            if json.get('code',None) == 200:
                return True
            if json.get('status',None) == 'ok':
                return True
            if 'tick' in json and ('bids' in json['tick'] or 'asks' in json['tick']):
                return True
        elif isinstance(json, list) and len(json) > 0:
            if 'symbol' in json[0] or 'currency_pair' in json[0]:
                return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#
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
#         elif func=='get_balance':
#             return 0,0
#         elif func == 'place_order' or func =='batch_place_orders':
#             err = str(error).lower()
#             if "account balance insufficient" in err:
#                 return self.skip_message
#             if "invalid" in err:
#                 return self.skip_message
#             if "order total cannot be lower than: 10 usdt" in err:
#                 return self.skip_message
#             if "the price cannot be lower than" in err:
#                 return self.skip_message
#             if "order total cannot be lower than" in err:
#                 return self.skip_message
#             if "order amount precision error" in err:
#                 return self.skip_message
#             if "trade account balance is not enough" in err:
#                 return self.skip_message
#             if "order-limitorder-price-sell-max-error" in err:
#                 return self.skip_message
#             if "order-limitorder-price-max-error" in err:
#                 return self.skip_message
#         # elif func in ['get_my_trades', 'get_market_trades', 'get_klines',
#         #              'get_symbol_details', 'get_tickers', 'get_account_wallet',
#         #              'get_balance', 'get_order', 'get_open_orders', 'get_history_orders']:
#         #     return None
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if "order not found" in err or "incorrect order state" in err:
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        return symbol.lower()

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
            params = {'symbol': re_symbol,'type': 'step0'}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            tick = response.get('tick', {})
            if not tick.get('bids') or not tick.get('asks'):
                return 0, 0
                
            bid = float(tick['bids'][0][0])
            ask = float(tick['asks'][0][0])
            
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
            params = {
                'symbol': re_symbol,
                'size': limit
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
        HTX: nested {data: [{ts, data: [{price, amount, direction, ts}]}]}

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            if not isinstance(response, dict):
                return []

            batches = response.get('data', [])
            if not isinstance(batches, list):
                return []

            normalized = []
            for batch in batches:
                if not isinstance(batch, dict):
                    continue
                inner = batch.get('data', [])
                if not isinstance(inner, list):
                    continue
                for trade in inner:
                    try:
                        normalized.append({
                            'price': float(trade.get('price', 0)),
                            'quantity': float(trade.get('amount', 0)),
                            'timestamp': int(trade.get('ts', 0)),
                            'is_buyer_maker': str(trade.get('direction', '')).lower() == 'sell'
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
                'period': timeframe,
                'from': int(start_time),
                'to': int(end_time),
                'size': limit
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

            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'period': native_tf,
                'size': min(limit, 2000),
            }

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c.get('id', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('open', 0)),
                    float(c.get('high', 0)),
                    float(c.get('low', 0)),
                    float(c.get('close', 0)),
                    float(c.get('amount', 0)),
                    float(c.get('vol', 0)),
                    int(c.get('count', 0)),
                ])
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
            response = self.session_unauth.get_currency_pairs()
            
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

    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(info):
            # print (info)
            return {
                'mintradeAmount': float(info['min-order-value']),
                'mintradingQty': float(info.get('min-order-amt')),
                'minStepQty': float(info['limit-order-min-order-amt']),
                'minStepPrice': common.format_decimal_price(float(info['price-precision'])),
                'qtyPrecision': int(info['amount-precision']),
                'pricePrecision': int(info['price-precision'])
            }
        # if symbol_details is None:
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    config[info['symbol'].upper()] = _process_symbol_info(info) 
            else:
                for info in symbol_details['data']:
                    clear_symbol=info['symbol'].upper()
                    if clear_symbol == symbol:
                        config[symbol] =_process_symbol_info(info)
                        return config
            # for info in symbol_details['data']:
            #     symbol = info['symbol'].upper()
            #     config[symbol] = {
            #         'mintradeAmount': float(info['min-order-amt']),
            #         'mintradingQty': float(info.get('max-order-amt', 9999999)),
            #         'minStepQty': float(info['min-order-amt']),
            #         'minStepPrice': float(info['price-precision']),
            #         'qtyPrecision': int(info['amount-precision']),
            #         'pricePrecision': int(info['price-precision'])
            #     }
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
            # 
            if not self.account_id:
                self.account_id = self.get_account_id()
            response = self.session_auth.get_account_balance(self.account_id)
            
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
            wallet = self.get_account_wallet(delay)
            if self.is_success(wallet):
                balance_list = wallet.get('data', {}).get('list') or wallet.get('list', [])
                for balance in balance_list:
                    if balance['currency'].lower() == token.lower():
                        result = (
                            float(balance['balance']),
                            float(balance.get('available', 0))
                        )
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': result[0], 'available': result[1]},
                            9999
                        )
                        return result
                return 0,0
            raise Exception(wallet)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            if order_id:
                params = {'order_id': order_id}
                response = self.session_auth.cancel_order(params)
            else:
                params = {'client-order-id': client_oid}
                response = self.session_auth.cancel_order_by_client_id(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol, order_id=[], client_oid=[]):
        try:
            if len(order_id) > 0:
                params = {'order-ids': order_id}
            elif len(client_oid) > 0:
                params = {'client-order-ids': client_oid}
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_orders(params)
            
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
            params = {'order_id': order_id}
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
            # account_id = self.get_account_id()
            if not self.account_id:
                self.account_id = self.get_account_id()
            params = {
                'account-id': self.account_id,
                'symbol': self.reformat_symbol(symbol) if symbol else None
            }
            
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

    def get_all_orders(self,_from =None,limit =500, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key('all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
                    
        try:
            # account_id = self.get_account_id()
            if not self.account_id:
                self.account_id = self.get_account_id()
            params = {
                'account-id': self.account_id,
                'size': limit,
            }
            if _from:
                params['from'] = _from
            # if symbol:
            #     params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key('all'),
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
                'start-time': start_time,
                'end-time': end_time,
                'size': limit
            }
            
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        
        if not self.is_success(balances) or not self.is_success(tickers):
            return total, usdt, assets
            
        prices = {}
        for ticker in tickers['data']:
            symbol = ticker['symbol'].upper()
            prices[symbol] = float(ticker['close'])
        dict_trade={}
        dict_frozen={}
        dict_lock={}
        for item in balances['data']['list']:
            if item['type']=='trade':
                dict_trade[item['currency']] =float(item['balance'])
            elif item['type']=='frozen':
                dict_frozen[item['currency']] =float(item['balance'])
            elif item['type']=='lock':
                dict_lock[item['currency']] =float(item['balance'])
        for item in dict_trade:
            currency = item.upper()
            if currency in skip_token:
                continue
            locked=dict_frozen[item]
            free =dict_trade[item]
            balance = locked+free
            if balance ==0:
                continue
            if currency == 'USDT':
                total += balance
                usdt = balance
            else:
                symbol = f"{currency}USDT"
                price = prices.get(symbol,0)
                amount = price * balance
                assets[currency] = [amount,free,locked]
                total += amount
                    
        return total, usdt, assets

    def transfer_currency(self, currency, fromType, toType, amount, margin_account='USDT'):
        """Transfer funds between HTX account types (spot / linear-swap / otc / ...).

        Same call shape as the Bitget/Bybit ``transfer_currency``, but
        ``fromType``/``toType`` are HTX account-type NAMES ('spot',
        'linear-swap', 'otc', 'futures', 'swap') — not numeric enums — so the
        direction is explicit and the SDK does not remap them. HTX additionally
        requires ``margin-account`` (e.g. 'USDT', or a pair like 'btc-usdt' for
        isolated contract margin); it defaults to the USDT margin account,
        which is what a spot<->linear-swap USDT move needs.

        Served by the spot host (api.huobi.pro) — the futures client on
        api.hbdm.com cannot make this call.

            POST /v2/account/transfer
        """
        try:
            params = {
                'from': fromType,
                'to': toType,
                'currency': currency,
                'amount': common.float_to_str(amount),
                'margin-account': margin_account,
            }
            response = self.session_auth.transfer(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            out = self.log_error(e)
            if out == self.skip_message:
                # Transfers are harvest-loop calls: a refused move (e.g.
                # dw-insufficient-balance) is retryable because funds may
                # appear later. The old handler only skipped insufficient
                # balances for order funcs, so remap the global-dict skip
                # verdict back to the retry sentinel here; classify_error
                # still records last_error_class for the caller.
                return self.error_message
            return out

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        # if is_custom:
        #     return f"{name_strategy}{random_suffix}"  
        # _cleaned_symbols = symbol.replace("$", "")
        # return f"{_cleaned_symbols}{random_suffix}"
        if is_custom:
            # Ensure name_strategy only contains valid characters
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]  # Max 32 chars
        
        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]  # Max 32 chars
    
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
            params = {'symbol': re_symbol,'type': 'step0'}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            tick = response.get('tick', {})
            if not tick.get('bids') or not tick.get('asks'):
                return 0
                
            bid = float(tick['bids'][0][0])
            ask = float(tick['asks'][0][0])
            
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

    def get_my_trades(self, symbol,start_time=None,end_time=None,_from=None, limit=500):
        current_function = inspect.currentframe().f_code.co_name

        
        
        
        try:
            
            params = {
                'size': limit
            }
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['symbol'] =re_symbol
            if start_time and end_time:
                params['start-time'] =start_time
                params['end-time'] =end_time
            if _from:
                params['from']= _from

            
            response = self.session_auth.get_trade_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # trades = response.get('data', [])
          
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
            response = self.session_unauth.get_tickers()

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

    def batch_place_orders(self, symbol, order_list):
        try:
            re_symbol = self.reformat_symbol(symbol)
            if not self.account_id:
                self.account_id = self.get_account_id()
            # account_id = self.get_account_id()
            
            # Format orders according to HTX API requirements
            # formatted_orders = []
            # for order in order_list:
                # order_list['account-id']=self.account_id

            
            response = self.session_auth.batch_order(order_list)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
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
            for single_order in all_orders['data']:
                if single_order['symbol'] != re_symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price = count_same_price + 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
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
            for single_order in all_orders['data']:
                if single_order['symbol'] != re_symbol:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price = count_same_price + 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol,"BUY",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        if all_orders == {}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        orders_id=[]
        re_symbol = self.reformat_symbol(symbol)
   
        count_same_price = 0
        for single_order in all_orders['data']:
            if single_order['symbol'] != re_symbol:
                continue
            if  side.lower() not in single_order['type'] :
                continue
            if  skip_text_id !=  None:
                if  skip_text_id in str(single_order['client-order-id']):
                    continue
            if float(single_order['price']) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue
            orders_id.append(single_order['id'])

        if orders_id:
            if len(orders_id) ==  1:
                self.cancel_order(symbol,orders_id[0])
            else:
                cancel_status = self.error_message
                while cancel_status == self.error_message:
                    cancel_status = self.cancel_orders(symbol, orders_id[:5])
                    sleep(1) 
                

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
                'type': 'step0'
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
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'type': 'step0',
                'depth': limit
            }
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            tick = response['tick']
            bids = sorted([[float(p), float(q)] for p, q in tick['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in tick['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    # Continue with other methods following the same pattern:
    # get_price(), get_market_trades(), get_klines(), etc.
    # Following the same structure as GateSpotSdk

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            if not self.account_id:
                self.account_id = self.get_account_id()
            # account_id = self.get_account_id()
            
            params = {
                'account-id': self.account_id,
                'symbol': re_symbol,
                'type': f"{side.lower()}-{order_type}",
                'amount': common.float_to_str(size),
                'price': common.float_to_str(price) if order_type == 'limit' else None,
                'source': 'api',
                'client-order-id': client_oid if client_oid else None
            }
            
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_account_id(self):
        current_function = inspect.currentframe().f_code.co_name

        """Helper method to get account ID"""
        try:
            response = self.session_auth.get_account_info()
            if self.is_success(response):
                for account in response['data']:
                    if account['type'] == 'spot':
                        return account['id']
            raise Exception("No spot account found")
        except Exception as e:
            return self.log_error(e)
        
    def get_currencies(self,delay=-1):
        """Get ticker information for all symbols"""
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
            response = self.session_unauth.get_currencies({})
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
    # import env
    import time
    # import pandas as pd
    import numpy as np
    
    import json
    import orjson
    # account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['HTX_MAIN']
    spot_client =HTXSpotSdk({
        # 'api_key':  account_api['API_KEY'],
        # 'secret': account_api['API_SECRET'],
    })

    print (spot_client.get_market_trades_normalize("ETHUSDT"))
    raise
    # spot_client =HTXSpotSdk({'debug':True})
    # print  (spot_client.get_precision("ETHUSDT"))
    # raise
    # symbol = 'ETHUSDT'

    # client_oid = spot_client.create_client_oid(symbol)
    # result=spot_client.place_order(symbol,'0.004','1500','buy','limit',client_oid=client_oid)
    # {'status': 'ok', 'data': '1320404565239576', 'clientOrderId': 'ETHUSDT7259562202'}
    # print(result)p
    a=spot_client.get_account_wallet(0)
    print (a)
    # print (len(a['data']))
    # a=spot_client.cancel_side_orders(symbol,side='BUY')
    # print (a)
    # print (spot_client.cancel_order(symbol,'1320404565239576'))
    # print (a)
    # print(spot_client.get_market_trades('BTCUSDT')['data'][0])
    raise
    print (spot_client.get_tickers()['data'][0])
    # orderbook=spot_client.get_orderbook("BTCUSDT",5)
    # orderbook=spot_client.get_price("BTCUSDT",5)
    # print (orderbook)

HTXSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
