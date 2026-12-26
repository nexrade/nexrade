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
import json
import orjson
from nexrade.sdk.base import Base
from nexrade.sdk.errors import (
    INSUFFICIENT_FUNDS, INVALID_ORDER, INVALID_ORDER_TYPE, INVALID_COST, INVALID_SIZE,
    BAD_SYMBOL, ORDER_NOT_FOUND, OPERATION_FAILED, RATE_LIMIT_EXCEEDED,
    RISK_LIMIT_EXCEEDED, PERMISSION_DENIED, AUTHENTICATION, NOT_SUPPORTED,
    TRADE_ERROR, CANCEL_ERROR, GENERAL_ERROR,
)
from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.mexc import MexcSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '60m', '4h': '4h', '8h': '8h',
    '1d': '1d', '1w': '1W', '1M': '1M',
}

EXCHANGE_INFO = {
    'exchange': 'mexc',
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    'exceptions': {
        # Balance / position
        'insufficient position':         (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'oversold':                     (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Numeric codes (token-anchored) -- see MEXC spot v3 error table
        '30000':                       (OPERATION_FAILED, TRADE_ERROR),  # suspended transaction for the symbol
        '30001':                       (INVALID_ORDER, TRADE_ERROR),      # transaction direction not allowed
        '30002':                       (INVALID_COST, TRADE_ERROR),       # min transaction volume
        '30003':                       (INVALID_SIZE, TRADE_ERROR),       # max transaction volume
        '30004':                       (INSUFFICIENT_FUNDS, TRADE_ERROR), # insufficient position
        '30005':                       (INSUFFICIENT_FUNDS, TRADE_ERROR), # oversold
        '30016':                       (NOT_SUPPORTED, TRADE_ERROR),      # trading disabled
        '30018':                       (NOT_SUPPORTED, TRADE_ERROR),      # market order disabled
        '30019':                       (NOT_SUPPORTED, TRADE_ERROR),      # api market order disabled
        '30020':                       (PERMISSION_DENIED, GENERAL_ERROR),# no permission for the symbol
        '30026':                       (INVALID_ORDER, CANCEL_ERROR),     # invalid order ids
        '30027':                       (OPERATION_FAILED, TRADE_ERROR),   # max position, buying suspended
        '30028':                       (OPERATION_FAILED, TRADE_ERROR),   # risk control, selling suspended
        '30029':                       (OPERATION_FAILED, TRADE_ERROR),   # max order limit
        '30032':                       (RISK_LIMIT_EXCEEDED, TRADE_ERROR),# max position
        '30041':                       (INVALID_ORDER_TYPE, TRADE_ERROR), # order type cannot place
        '3109':                        (OPERATION_FAILED, TRADE_ERROR),   # legacy code (kept from original handler)
        '404':                         (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2011':                       (ORDER_NOT_FOUND, CANCEL_ERROR),   # unknown order sent
        '401':                         (AUTHENTICATION, GENERAL_ERROR),  # no authority
        '429':                         (RATE_LIMIT_EXCEEDED, GENERAL_ERROR), # too many requests
        '602':                         (AUTHENTICATION, GENERAL_ERROR),  # signature verification failed
        '700001':                      (AUTHENTICATION, GENERAL_ERROR),  # api-key format invalid
        '700002':                      (AUTHENTICATION, GENERAL_ERROR),  # signature invalid
        '700004':                      (INVALID_ORDER, CANCEL_ERROR),    # order id required
        '700006':                      (PERMISSION_DENIED, GENERAL_ERROR),# ip not whitelisted
        '700007':                      (PERMISSION_DENIED, GENERAL_ERROR),# endpoint permission
        '70011':                       (PERMISSION_DENIED, GENERAL_ERROR),# apikey trade ban
        '60005':                       (PERMISSION_DENIED, GENERAL_ERROR),# account abnormal
        '10007':                       (BAD_SYMBOL, GENERAL_ERROR),      # bad symbol
        # Text keys
        'order not found':             (ORDER_NOT_FOUND, CANCEL_ERROR),
        'invalid symbol':              (BAD_SYMBOL, GENERAL_ERROR),
        'rate_limit_exceeded':         (RATE_LIMIT_EXCEEDED, GENERAL_ERROR),
        "'_http_status': 401":         (AUTHENTICATION, GENERAL_ERROR),
            # derived labels (skip on match):
        '-1121': (BAD_SYMBOL, GENERAL_ERROR),
        '-1128': (INVALID_ORDER, TRADE_ERROR),
        '1000': (AUTHENTICATION, GENERAL_ERROR),
        '10001': (AUTHENTICATION, GENERAL_ERROR),
        '1001': (BAD_SYMBOL, GENERAL_ERROR),
        '10015': (INVALID_ORDER, TRADE_ERROR),
        '1002': (INVALID_ORDER, TRADE_ERROR),
        '10072': (INVALID_ORDER, TRADE_ERROR),
        '10073': (INVALID_ORDER, TRADE_ERROR),
        '10095': (INVALID_ORDER, TRADE_ERROR),
        '10096': (INVALID_ORDER, TRADE_ERROR),
        '10097': (INVALID_ORDER, TRADE_ERROR),
        '10098': (INVALID_ORDER, TRADE_ERROR),
        '10099': (INVALID_ORDER, TRADE_ERROR),
        '10100': (INVALID_ORDER, TRADE_ERROR),
        '10101': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '10102': (INVALID_ORDER, TRADE_ERROR),
        '10200': (INVALID_ORDER, TRADE_ERROR),
        '10201': (INVALID_ORDER, TRADE_ERROR),
        '10202': (INVALID_ORDER, TRADE_ERROR),
        '10206': (INVALID_ORDER, TRADE_ERROR),
        '10211': (INVALID_ORDER, TRADE_ERROR),
        '10212': (INVALID_ORDER, TRADE_ERROR),
        '10222': (INVALID_ORDER, TRADE_ERROR),
        '10232': (INVALID_ORDER, TRADE_ERROR),
        '10268': (INVALID_ORDER, TRADE_ERROR),
        '140001': (INVALID_ORDER, TRADE_ERROR),
        '140002': (AUTHENTICATION, GENERAL_ERROR),
        '2003': (INVALID_ORDER, TRADE_ERROR),
        '2005': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '2009': (INVALID_ORDER, TRADE_ERROR),
        '2011': (INVALID_ORDER, TRADE_ERROR),
        '22222': (INVALID_ORDER, TRADE_ERROR),
        '30010': (INVALID_ORDER, TRADE_ERROR),
        '30014': (INVALID_ORDER, TRADE_ERROR),
        '30021': (INVALID_ORDER, TRADE_ERROR),
        '30025': (INVALID_ORDER, TRADE_ERROR),
        '30087': (INVALID_ORDER, TRADE_ERROR),
        '33333': (INVALID_ORDER, TRADE_ERROR),
        '400': (INVALID_ORDER, TRADE_ERROR),
        '402': (AUTHENTICATION, GENERAL_ERROR),
        '403': (PERMISSION_DENIED, GENERAL_ERROR),
        '406': (PERMISSION_DENIED, GENERAL_ERROR),
        '44444': (INVALID_ORDER, TRADE_ERROR),
        '511': (PERMISSION_DENIED, GENERAL_ERROR),
        '513': (INVALID_ORDER, TRADE_ERROR),
        '600': (INVALID_ORDER, TRADE_ERROR),
        '601': (INVALID_ORDER, TRADE_ERROR),
        '603': (INVALID_ORDER, TRADE_ERROR),
        '700008': (INVALID_ORDER, TRADE_ERROR),
        '700013': (AUTHENTICATION, GENERAL_ERROR),
        '701': (PERMISSION_DENIED, GENERAL_ERROR),
        '702': (PERMISSION_DENIED, GENERAL_ERROR),
        '703': (PERMISSION_DENIED, GENERAL_ERROR),
        '704': (PERMISSION_DENIED, GENERAL_ERROR),
        '730001': (INVALID_ORDER, TRADE_ERROR),
        '730002': (INVALID_ORDER, TRADE_ERROR),
        '730101': (INVALID_ORDER, TRADE_ERROR),
        '730600': (INVALID_ORDER, TRADE_ERROR),
        '730601': (INVALID_ORDER, TRADE_ERROR),
        '730602': (INVALID_ORDER, TRADE_ERROR),
        '730700': (INVALID_ORDER, TRADE_ERROR),
        '730701': (INVALID_ORDER, TRADE_ERROR),
        '730702': (INVALID_ORDER, TRADE_ERROR),
        '730703': (INVALID_ORDER, TRADE_ERROR),
        '730704': (INVALID_ORDER, TRADE_ERROR),
        '730705': (INVALID_ORDER, TRADE_ERROR),
        '730706': (INVALID_ORDER, TRADE_ERROR),
        '730707': (INVALID_ORDER, TRADE_ERROR),
        '88004': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '88013': (INVALID_ORDER, TRADE_ERROR),
        '88015': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'api market order is disabled': (INVALID_ORDER, TRADE_ERROR),
        'Bid price is great than max allow price': (INVALID_ORDER, TRADE_ERROR),
        'Combination of optional parameters invalid': (INVALID_ORDER, TRADE_ERROR),
        'Contract not allow place order!': (INVALID_ORDER, TRADE_ERROR),
        'Insufficient balance!': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Invalid symbol.': (BAD_SYMBOL, GENERAL_ERROR),
        'Order quantity error, please try to modify.': (INVALID_ORDER, TRADE_ERROR),
        'Param error!': (INVALID_ORDER, TRADE_ERROR),
},
    # Deliberately omitted -> retry (transient / clock / liquidity):
    # 30010 (no valid trade price), 30025 (no opponent order),
    # 700003 (recvWindow), 700008 (illegal chars), 'symbol not support api'.
}
# 'symbol not support api' deliberately omitted -> retry (loses the extra-long sleep).

class MexcSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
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
        self.session_unauth = MexcSpotApi("", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = MexcSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if json is None:
            return False
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) > 0
        if 'balances' in json:
            return True
        if 'orderId' in  json:
            return True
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
#         elif func=='get_balance':
#             return 0,0
#         elif func == 'place_order' or func == 'batch_place_orders':
#             if 'Insufficient position' in str(error):
#                 return self.skip_message
#             if 'Oversold' in str(error):
#                 return self.skip_message
#             if '3109' in str(error):
#                 return self.skip_message
#             if 'symbol not support api' in str(error):
#                 sleep(random.randint(self.error_waiting*2, (self.error_waiting)*4))
#             if 'RATE_LIMIT_EXCEEDED'  in str(error):
#                 return self.skip_message
#             if '30016' in str(error):
#                 return self.skip_message
#             if "30002" in str(error):
#                 return self.skip_message
#             if "30005" in str(error):
#                 return self.skip_message
#             if "10007" in str(error):
#                 return self.skip_message
#             if "30001" in str(error):
#                 return self.skip_message
#             if "30004" in str(error):
#                 return self.skip_message
#             if "30029" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_order':
#             err = str(error).lower()
#             if 'symbol not support api' in str(error):
#                 sleep(random.randint(self.error_waiting*2, (self.error_waiting)*5))
#             if "404" in str(error):
#                 return self.skip_message
#             if "-2011" in str(error):
#                 return self.skip_message
#             if "order not found" in err:
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             err = str(error).lower()
#             if 'symbol not support api' in str(error):
#                 sleep(random.randint(self.error_waiting*2, (self.error_waiting)*5))
#             if "404" in str(error):
#                 return self.skip_message
#             if "-2011" in str(error):
#                 return self.skip_message
#             if "order not found" in err:
#                 return self.skip_message
#         elif func == 'get_my_trades':
#             err = str(error).lower()
#             if "invalid symbol" in err:
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, (self.error_waiting+5)*2))
#         return self.error_message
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
                    if cache_dict['value']['bid'] == '' or cache_dict['value']['ask'] == '':
                        return 0
                    if float(cache_dict['value']['bid']) >= float(cache_dict['value']['ask']):
                        return 0
                    return float(cache_dict['value']['ask'] if is_ask else cache_dict['value']['bid'])
        
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # if not response['bids'] or not response['asks']:
            #     return 0
                
            bid = float(response.get('bids',[[0,0]])[0][0] if len(response['bids'])>0 else 0)
            ask = float(response.get('asks',[[0,0]])[0][0] if len(response['asks'])>0 else 0)
            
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

    def get_my_trades(self, symbol,start_time,end_time, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        try:
            params = {
                'symbol': symbol,
                'limit': limit,
                'startTime':start_time,
                'endTime':end_time
            }
            response = self.session_auth.get_trade_history(params)
            if isinstance(response, list):
                return response
            raise Exception(response)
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
            params = {
                'symbol': symbol,
                'limit': limit
            }
            response = self.session_unauth.get_trades(params)
            
            if isinstance(response, list):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES,
                    self._cache_key(),
                    symbol,
                    response,
                    30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        MEXC uses same format as Binance: price, qty, time, isBuyerMaker

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': bool(trade.get('isBuyerMaker', False))
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                'symbol': symbol,
                'interval': timeframe,
                'startTime': int(start_time),
                'endTime': int(end_time),
                'limit': limit
            }
            response = self.session_unauth.get_candlesticks(params)

            if self.is_success(response):
                return response
            raise Exception(response)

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

            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            normalized = []
            for c in response:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[5]),
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        try:
            # orders = []
            if not isinstance(order_list, str):
                order_list = orjson.dumps(order_list).decode()
            params={
                'batchOrders': order_list
            }
            response = self.session_auth.batch_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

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

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10  # Prevent infinite loops
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            
            # Get price only if not already set
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
                if ask_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep, max 2s
                    continue
            
            # Update precision once per iteration
            ask_price = common.update_precision(float(ask_price), price_precision)
            
            # Get orders with error handling
            all_orders = self.get_open_orders(symbol)
            if not isinstance(all_orders, list):
                sleep(min(0.3 * retry_count, 1.0))  # Shorter sleep for API errors
                continue
            
            # Efficient count using list comprehension + sum
            count_same_price = sum(1 for order in all_orders 
                                if float(order['price']) == float(ask_price))
            
            # Early return if order already exists
            if count_same_price == 1:
                return self.skip_message
            
            # Cancel orders and place new one
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            
            # Only sleep if we need to retry
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep
        
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10  # Prevent infinite loops
        
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            
            # Get price only if not already set
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)  # False for bid price (buy)
                if bid_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep, max 2s
                    continue
            
            # Update precision once per iteration
            bid_price = common.update_precision(float(bid_price), price_precision)
            
            # Get orders with error handling
            all_orders = self.get_open_orders(symbol)
            if not isinstance(all_orders, list):
                sleep(min(0.3 * retry_count, 1.0))  # Shorter sleep for API errors
                continue
            
            # Efficient count using list comprehension + sum
            count_same_price = sum(1 for order in all_orders 
                                if float(order['price']) == float(bid_price))
            
            # Early return if order already exists
            if count_same_price == 1:
                return self.skip_message
            
            # Cancel BUY orders and place new one
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            
            # Only sleep if we need to retry
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep
        
        return place_order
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
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # if not response['bids'] or not response['asks']:
            #     return 0, 0
                
            bid = float(response.get('bids',[[0,0]])[0][0] if len(response['bids'])>0 else 0)
            ask = float(response.get('asks',[[0,0]])[0][0] if len(response['asks'])>0 else 0)
            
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
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {
                'symbol': symbol,
                'limit': limit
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
            params = {
                'symbol': symbol,
                'limit': limit
            }
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='LIMIT', force='GTC', client_oid=None):
        try:
            params = {
                "symbol": symbol,
                "side": side.upper(),
                "type": order_type,
                "quantity": common.float_to_str(size),
                "price": common.float_to_str(price),
            }
            if client_oid:
                params["newClientOrderId"] = client_oid
            
            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
            response = self.session_auth.get_exchange_info()
            if 'symbols' in response:
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS,
                    self._cache_key(),
                    "",
                    response['symbols'],
                    9999
                )
                return response['symbols']
                
            raise Exception(response)
            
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

            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER,
                    self._cache_key(),
                    "",
                    response,
                    9999
                )
                return response

            raise Exception(response)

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

    def get_precision(self,symbol=None, delay=999):
        def create_symbol_lookup(tickers):
            return {item['symbol']: item for item in tickers}
        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            ticker = symbol_lookup.get(info['symbol'], {})
            min_qty = 0
            
            if ticker:
                try:
                    # Calculate min_qty using bid price and precision
                    bid_price = float(ticker.get('bidPrice', 0))
                    quote_precision = float(info['quoteAmountPrecision'])
                    min_qty = (quote_precision + 0.1) / bid_price
                    min_qty = common.update_precision(
                        min_qty, 
                        int(info['baseAssetPrecision'])
                    )
                except (KeyError, ZeroDivisionError, ValueError):
                    min_qty = 0
            
            if min_qty == 0:
                # Fallback to base asset precision
                min_qty = common.format_decimal_price(info['baseAssetPrecision'])
            
            return {
                'mintradeAmount': float(info['quoteAmountPrecision']),
                'mintradingQty': float(min_qty),
                'minStepQty': common.format_decimal_price(float(info['baseAssetPrecision'])),
                'minStepPrice': common.format_decimal_price(float(info['quotePrecision'])),
                'qtyPrecision': int(info['baseAssetPrecision']),
                'pricePrecision': int(info['quotePrecision']),
                'allowTradingAPI': info['isSpotTradingAllowed']
            }
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if not isinstance(symbol_details, list):
            return config  
        tickers=self.get_tickers(9999)
        symbol_lookup = {}
        if self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)
        if symbol is None:
            # Process all symbols (original behavior)
            for info in symbol_details:
                config[info['symbol']] = _process_symbol_info(info)
        else:
            # Process only the requested symbol
            for info in symbol_details:
                if info['symbol'] == symbol:
                    config[info['symbol']] =_process_symbol_info(info)
                    return config
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PRECISIONS,
                self._cache_key(),
                symbol
            )
            if cache_dict:
                config[symbol] = cache_dict['value']
        return config  # Return empty dict if symbol not found
    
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
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET,
                    self._cache_key(),
self._user_key(''),
                    response,
                    9999
                )
                return response
            raise Exception(response)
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
                for balance in response['balances']:
                    if balance['asset'] == token:
                        total = float(balance['free']) + float(balance['locked'])
                        available = float(balance['free'])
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
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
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
            params = {
                'symbol': symbol
            }
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            else:
                raise Exception("Neither orderId nor clientOrderId provided")
                
            response = self.session_auth.get_order(params)
            if 'orderId' in response:
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(order_id or client_oid),
                    response,
                    9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        try:
            params = {
                'symbol': symbol
            }
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            else:
                raise Exception("Neither orderId nor clientOrderId provided")
                
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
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
            if orders or clients:
                results = []
                for key, ids in (('order_id', orders), ('client_oid', clients)):
                    for oid in ids:
                        result = self.cancel_order(symbol, **{key: oid})
                        if result in (self.error_message, self.skip_message) or not self.is_success(result):
                            return result
                        results.append(result)
                return results

            params = {'symbol': symbol}
            response = self.session_auth.cancel_all_orders(params)
            if isinstance(response, list):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
                params['symbol'] = symbol
                
            response = self.session_auth.get_open_orders(params)
            if isinstance(response, list):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER,
                    self._cache_key(),
                    self._user_key(symbol or 'all'),
                    response,
                    9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        """
        Cancel orders for a specific side of a trading pair
        """
        if all_orders=={}:
            all_orders = self.get_open_orders(symbol)
            
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
            
       
        orders_id = []
        count_same_price = 0
        for order in all_orders:
            # Skip orders for different symbols
            if order['symbol'] != symbol:
                continue
            # Skip orders for different sides
            if order['side'] != side:
                continue

            if  skip_text_id !=  None:
                if  skip_text_id in str(order['clientOrderId']):
                    continue

            # Skip one order at the specified price
            if float(order['price']) == skip_price:
                if count_same_price == 0:
                    count_same_price += 1
                    continue
            orders_id.append(order['orderId'])
                
        if orders_id:
            for id in orders_id:
                self.cancel_order(symbol,id)
                sleep(0.5)
  


    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {
                'symbol': symbol,
                'startTime': start_time,
                'endTime': end_time,
                'limit': limit
            }
            response = self.session_auth.get_all_orders(params)
            if isinstance(response, list):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        
        if not isinstance(tickers, list) or not self.is_success(balances):
            return total, usdt, assets
   
        for ticker in tickers:
            prices[ticker['symbol']] = float(ticker['lastPrice'])
                
        
        for balance in balances['balances']:
            asset = balance['asset']
            if asset in skip_token:
                continue
            free = float(balance['free'])
            locked = float(balance['locked'])
            if free+locked ==0:
                continue
            
            if asset == 'USDT':
                total += free + locked
                usdt = free
            else:
                symbol = f"{asset}USDT"
                price = prices.get(symbol,0)
                amount = price * (free + locked)
                assets[asset] = [amount,free,locked]
                total += amount
                    
        return total, usdt, assets

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            # Ensure name_strategy only contains valid characters
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]  # Max 32 chars

        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]  # Max 32 chars
    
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
            response = self.session_auth.get_currencies({})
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
   
    # account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['MEXC_MAIN']


    # delays = {
    #         'get_bid_ask': 1,
    # }
    spot_client =MexcSpotSdk({
        # 'api_key':  account_api['API_KEY'],
        # 'secret': account_api['API_SECRET'],
        # 'delays': delays
        'enable_cache': False,
    })
    # spot_client.log


    

    
    def _default_handle_error( func, error, params=None, *args, **kwargs):
        mess = f"*ERROR* {func} | {error}"
        if params:
            mess += f" | params={params}"

        if spot_client.is_show_error:
            spot_client.log(mess)
        if func == 'get_price':
            return 0
        elif func == 'get_bid_ask':
            return 0, 0
        elif func=='get_balance':
            return 0,0
        elif func == 'place_order' or func == 'batch_place_orders':
            if 'Insufficient position' in str(error):
                return spot_client.skip_message
        sleep(random.randint(spot_client.error_waiting, (spot_client.error_waiting+10)*2))
        return spot_client.error_message
    spot_client.handle_error = _default_handle_error
    # g=spot_client.open_buy_skip_existing('AIXTUSDT',60,5)
    # print (g)
    print ("HERE")
    print (spot_client.get_price("BTCUSDT"))
    while True:
        # print (len(spot_client.get_open_orders("SKATEUSDT")))
        print (spot_client.get_price("BTCUSDT"))
        sleep(1)
    # print (spot_client.get_price("HYBUSDT"))
    # print (spot_client.get_currencies(0))
    raise
    a=spot_client.get_account_wallet()
    # print (a)
    # print ( spot_client.get_bid_ask('PFVSUSDT'))
    a=spot_client.place_order("PTBUSDT",0.00555,10.3,'sell',client_oid= spot_client.create_client_oid("PTBUSDT"))
    # print (a)
    # print(spot_client.get_orderbook("BTCUSDT"))
    # print (spot_client.get_account_wallet(0))
    # print (spot_client.get_balance("PRQ"))
    # print (spot_client.get_price('ZELIXUSDT'))
    print (len(spot_client.get_market_trades("BTCUSDT")))
    raise
    a= (spot_client.get_precision('XFIUSDT'))
    print (a)
    b= (spot_client.get_precision())
    print (b['XFIUSDT'])
    raise
    # print (a)
    a=spot_client.get_open_orders(None,0)
    total =[]
    same_price = {}
  
   
    for item in a:
        if item['side'] == "BUY":
            if item['symbol'] not in same_price:
                same_price[item['symbol']] = []
            if item['price'] not in same_price[item['symbol']]:
                same_price[item['symbol']].append(item['price'])
            elif item['price'] in same_price[item['symbol']]:
                print("BUG")
                print(item)
            total.append(float(item['price'])*float(item['origQty']))
            # print (f"{float(item['price'])*float(item['origQty'])} USDT {item['symbol']}" )
    total.sort()
    print (total[-5:])
    print (f'total {sum(total)}')
    # a=spot_client.get_price('DONKEYUSDT')
    # print (a)
    # print  (g['ACNUSDT'])
    # spot_client.cancel_side_orders("MXUSDT","BUY")
    # a=spot_client.cancel_order("DLCUSDT","533107407652405250020030063")
    # print (a)

    # spot_client.cancel_order("DLCUSDT",)
    # orderbook=spot_client.get_orderbook("BTCUSDT","150")
    
    # print (orderbook)
MexcSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
