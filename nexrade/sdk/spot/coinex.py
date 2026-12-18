import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.utils import common
from nexrade.api.coinex import CoinexSpotApi
from nexrade.utils.redis_cache import RedisCache
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1min', '3m': '3min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '1hour', '2h': '2hour', '4h': '4hour', '6h': '6hour', '12h': '12hour',
    '1d': '1day', '3d': '3day', '1w': '1week',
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
        'amount too small': (INVALID_COST, TRADE_ERROR),
        'Balance Insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Less than minimum requirement': (INVALID_COST, TRADE_ERROR),
        'Order is already canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'Order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'you can adjust your delegated price appropriately and try again': (INVALID_PRICE, TRADE_ERROR),
        'You can appropriately adjust your delegated price and try again': (INVALID_PRICE, TRADE_ERROR),
            # derived labels:
        '23': (PERMISSION_DENIED, GENERAL_ERROR),
        '24': (AUTHENTICATION, GENERAL_ERROR),
        '25': (AUTHENTICATION, GENERAL_ERROR),
        '34': (AUTHENTICATION, GENERAL_ERROR),
        '107': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '158': (PERMISSION_DENIED, GENERAL_ERROR),
        '600': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '601': (INVALID_ORDER, TRADE_ERROR),
        '602': (INVALID_ORDER, TRADE_ERROR),
        '606': (INVALID_ORDER, TRADE_ERROR),
        '3109': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '3127': (INVALID_ORDER, TRADE_ERROR),
        '3600': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '3606': (INVALID_ORDER, TRADE_ERROR),
        '3612': (INVALID_ORDER, TRADE_ERROR),
        '3613': (INVALID_ORDER, TRADE_ERROR),
        '3614': (INVALID_ORDER, TRADE_ERROR),
        '3615': (INVALID_ORDER, TRADE_ERROR),
        '3616': (INVALID_ORDER, TRADE_ERROR),
        '3617': (INVALID_ORDER, TRADE_ERROR),
        '3618': (INVALID_ORDER, TRADE_ERROR),
        '3619': (INVALID_ORDER, TRADE_ERROR),
        '3620': (INVALID_ORDER, TRADE_ERROR),
        '3621': (INVALID_ORDER, TRADE_ERROR),
        '3622': (INVALID_ORDER, TRADE_ERROR),
        '3627': (INVALID_ORDER, TRADE_ERROR),
        '3628': (INVALID_ORDER, TRADE_ERROR),
        '3629': (INVALID_ORDER, TRADE_ERROR),
        '3632': (INVALID_ORDER, TRADE_ERROR),
        '3633': (INVALID_ORDER, TRADE_ERROR),
        '3634': (INVALID_ORDER, TRADE_ERROR),
        '3635': (INVALID_ORDER, TRADE_ERROR),
        '4004': (INVALID_ORDER, TRADE_ERROR),
        '4005': (AUTHENTICATION, GENERAL_ERROR),
        '4006': (AUTHENTICATION, GENERAL_ERROR),
        '4007': (PERMISSION_DENIED, GENERAL_ERROR),
        '4008': (AUTHENTICATION, GENERAL_ERROR),
        '4011': (PERMISSION_DENIED, GENERAL_ERROR),
        '4115': (AUTHENTICATION, GENERAL_ERROR),
        '4117': (BAD_SYMBOL, GENERAL_ERROR),
        '4512': (PERMISSION_DENIED, GENERAL_ERROR),
        'ip not allow visit': (PERMISSION_DENIED, GENERAL_ERROR),
        'Service is not available during funding fee settlement': (OPERATION_FAILED, TRADE_ERROR),
},
}

class CoinexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.redis_cache = resolve_cache(config)
        
        self.error_waiting = config.get('error_waiting',self.error_waiting)
        self.scraping = config.get('scraping', requests)
        self.create_symbol_details = config.get('create_symbol_details', False)
        self.testnet = config.get('testnet', False) 
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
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
            'get_all_orders': 10,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = CoinexSpotApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = CoinexSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if 'code' in json and json['code'] == 0:
            return True
        if 'bids' in json and 'asks' in json:
            if len(json['bids']) > 0:
                return True
        if type(json) == list and len(json) > 0 and 'id' in json[0]:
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
#             if "amount too small" in str(error):
#                 return self.skip_message
#             if "balance not enough" in str(error):
#                 return self.skip_message
#             if "you can adjust your delegated price appropriately and try again" in str(error):
#                 return self.skip_message
#             if "Balance Insufficient" in str(error):
#                 return self.skip_message
#             if "Less than minimum requirement" in str(error):
#                 return self.skip_message
#             if "You can appropriately adjust your delegated price and try again" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             if "Order not found" in str(error):
#                 return  self.skip_message
#             if "Order is already canceled" in str(error):
#                 return  self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def get_orderbook(self, symbol, limit=50,interval=0, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        valid_limits = [5, 10, 20, 50]
        if limit not in valid_limits:
            limit =50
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
                'market': symbol,
                'limit': limit,
                'interval':str(interval)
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
            valid_limits = [5, 10, 20, 50]
            if limit not in valid_limits:
                limit = 20
            params = {
                'market': symbol,
                'limit': limit,
                'interval': '0'
            }
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', response)
            depth = data.get('depth', data)
            bids = sorted([[float(p), float(q)] for p, q in depth['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in depth['asks']], key=lambda x: x[0])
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
                if cache_dict['value']['bid'] == '' or cache_dict['value']['ask'] == '':
                    return 0
                if float(cache_dict['value']['bid']) >= float(cache_dict['value']['ask']):
                    return 0
                return float(cache_dict['value']['ask']) if is_ask else float(cache_dict['value']['bid'])
                    
        try:
            params = {'market': symbol,'interval':0,'limit':5}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            #  get_price {'asks': [], 'bids': [], 'lastUpdateId': 0, 'timestamp': 1753959136920} {} ('HOLDUSDT',) 1
            if not response['data']['depth']['asks'] or not response['data']['depth']['bids']:
                raise Exception(response)
            bid = float(response['data']['depth']['bids'][0][0])
            ask = float(response['data']['depth']['asks'][0][0])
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

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid=''):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
           
            params = {
                "market": symbol,
                "market_type": "SPOT",
                "amount": common.float_to_str(size),
                "price": common.float_to_str(price),
                "side": side.lower(),
                "type": order_type,
                "client_id": client_oid
            }
            
            response = self.session_auth.create_order(params)
            
            if self.is_success(response):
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
                'market': symbol,
                'limit': limit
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

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Unwrap Coinex's `{'code': 0, 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('amount', trade.get('qty',
                                       trade.get('quantity',
                                       trade.get('size', trade.get('sz', 0))))))
                    timestamp = int(trade.get('created_at', trade.get('time',
                                       trade.get('timestamp', trade.get('ts', 0)))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's' or side == 'ask')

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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=100):
        current_function = inspect.currentframe().f_code.co_name
        
        
        try:
            valid_timeframes = ["1min", "3min", "5min", "15min", "30min", "1hour", "2hour", "4hour", "6hour", "12hour", "1day", "3day", "1week"]
            if timeframe not in valid_timeframes:
                self.log("Not valid timeframe")
                # valid_timeframes ="1hour"
            params = {
                "market": symbol,
                "period": timeframe,
                "limit": str(limit)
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

            params = {
                "market": symbol,
                "period": native_tf,
                "limit": str(limit),
            }

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('created_at', c.get('time', 0)))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('value', 0))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    cl = float(c[2])
                    h = float(c[3])
                    l = float(c[4])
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
            response = self.session_auth.get_market_info()
            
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
            params = {'market': symbol,'interval':0,'limit':5}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # if not response['data']['depth']['asks'] or not response['data']['depth']['bids']:
            #     return 0, 0
                
            bid = float(response['data']['depth']['bids'][0][0])
            ask = float(response['data']['depth']['asks'][0][0])
            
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

    def get_my_trades(self, symbol, page = 1, limit=1000):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
            params = {
                'limit': limit,
                'page': page,
                'market_type': 'SPOT'
            }
            if symbol :
                params['market'] =symbol
            response = self.session_auth.get_finish_order(params)
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_id=[]):
        try:
            # if len(order_id) > 0:
            #     order_list = [{"id": str(id), "market": symbol} for id in order_id]
            # elif len(client_oid) > 0:
            #     order_list = [{"client_id": str(id), "market": symbol} for id in client_oid]
            # else:
            #     raise Exception("Null Id and Oid")
            params={
                'market':symbol,
                'order_ids':order_id,
            }

            response = self.session_auth.batch_cancel_orders(params)
            if not self.is_success(response):
                raise Exception(response)
                    
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self,symbol, order_list):
        try:
            params={
                "orders" : order_list
            }
            response = self.session_auth.batch_place_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
        
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders['data']:
                if single_order['market'] != symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
        
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders['data']:
                if single_order['market'] != symbol:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "BUY", 0 ,skip_text_id, all_orders)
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
            
        orders_ids = []
        count_same_price = 0
        for single_order in all_orders['data']:
            if single_order['market'] != symbol:
                continue
            if single_order['side'].lower() != side.lower():
                continue

            if  skip_text_id !=  None:
                if  skip_text_id in str(single_order['client_id']):
                    continue
            # else:
            #     if symbol.replace("$","") not in str(single_order['client_id']):
            #         continue
               
            if float(single_order['price']) == skip_price:
                if count_same_price == 0:
                    count_same_price += 1
                    continue
           
            orders_ids.append(single_order['order_id'])

        if orders_ids:
            if len(orders_ids)>1:
                cancelStatus= self.error_message
                while cancelStatus == self.error_message:
                    cancelStatus=self.cancel_orders(symbol,orders_ids[:5])
                    sleep(0.5)
            else:
                self.cancel_order(symbol,orders_ids[0])


    def get_precision(self, symbol=None, delay=999):
        def create_symbol_lookup(tickers):
            return {item['market']: item for item in tickers}
        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            ticker = symbol_lookup.get(info['market'], {})
            min_amount = 0
          
            if ticker:
                try:
                    # Calculate min_qty using bid price and precision
                    bid_price = float(ticker.get('last', 0))
                    min_amount = float(info['min_amount'])
                    min_amount = (min_amount ) * bid_price
                    min_amount = common.update_precision(
                        min_amount, 
                        int(info['base_ccy_precision'])
                    )
                except (KeyError, ZeroDivisionError, ValueError):
                    min_amount = 0
            
            if min_amount == 0:
                # Fallback to base asset precision
                min_amount =1
            return {
                'mintradeAmount': float(min_amount),
                'mintradingQty': float(info.get('min_amount', 1)),
                'minStepQty': common.format_decimal_price(float(info['base_ccy_precision'])),
                'minStepPrice': common.format_decimal_price(float(info['quote_ccy_precision'])),
                'qtyPrecision': int(info['base_ccy_precision']),
                'pricePrecision': int(info['quote_ccy_precision'])
            }
       
        symbol_details = self.get_symbol_details(delay)
        tickers=self.get_tickers(9999)
        symbol_lookup = {}
        if self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers['data'])

        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    config[info['market']] = _process_symbol_info(info)
            else:
                for info in symbol_details['data']:
                    if info['market'] == symbol:
                        config[info['market']] =_process_symbol_info(info)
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
                for item in response['data']:
                    if item['ccy'] == token:
                        total = float(item['available'])+float(item['frozen'])
                        available= float(item['available'])
                        result = (total, available)
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                             {'balance': total, 'available': available},
                            9999
                        )
                        return total,available

                return 0,0
            raise Exception(response)   
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id):
        try:
            params = {
                "market": symbol,
                "market_type": "SPOT",
                "order_id": order_id
            }
      
            response = self.session_auth.cancel_order(params)
            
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
            if order_id is not None or client_oid is not None:
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(order_id or client_oid)
                )
                if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
                        
        try:
            params = {
                "market": symbol,
                "id": order_id
            }
            if client_oid is not None:
                params['client_id'] = client_oid
                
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
            params = {
                'market_type': 'SPOT'
            }
            if symbol:
                params['market'] = symbol
                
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
                "market": symbol,
                "start_time": start_time,
                "end_time": end_time,
                "limit": limit
            }
            
            response = self.session_auth.get_order_history(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"  
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"
    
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

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        prices = {}
        
        if not self.is_success(ticker) or not self.is_success(balances):
            return total, usdt, assets

        for item in ticker['data']:
            prices[item['market']] = float(item['last'])
            
       
        for item in balances['data']:
            currency = item['ccy']
            if currency in skip_token:
                continue
            locked=float(item['frozen'])
            free=float(item['available'])
            balance=locked+free
            if balance ==0:
                continue
            if currency == 'USDT':
                total+=balance
                usdt=float(item['available'])
            else:
                symbol = f"{currency}USDT"
                price=prices.get(symbol,0)
                amount = price * balance
                assets[currency] = [amount,free,locked]
                total += amount
                    
        return total, usdt, assets
    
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
    import env
    import time
    import pandas as pd
    import numpy as np
    from utils import req
    from private import builder
    import json
    import orjson
    env_account='COINEX_MAIN'
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])[env_account]
    spot_client =CoinexSpotSdk(
         {
            'api_key':  account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'create_symbol_details': False,
            'scraping' : builder.create_scraping(False)
        }
    )
    print (spot_client.total_assets())
    # spot_client.get_history_orders("MERLUSDT",)
    # g=spot_client.get_order('MERLUSDT','157564914840')
    # print (spot_client.get_currencies())
    # print (spot_client.get_open_orders("LOCKINUSDT"))


    raise
    while True:
        start= time.time()
        a=spot_client.get_price("ETHUSDT",delay=0)
        b=spot_client.get_price("BTCUSDT",delay=0)
        if a==0 or b ==0:
            raise Exception("IT ERROR")
        # sleep(1)
        # print (spot_client.get_price("ETHUSDT"))
        # print (time.time()-start)
        print (a,b)
        sleep(0.5)
        # raise
    g = spot_client.get_precision('ETHUSDT')
    # g= spot_client.get_balance('DEFI')
    print (g)
    # raise
    g= spot_client.get_open_orders('ACAUSDT')
    # print (g)
    # raise
    for item in g['data']:
        print (f"{item['client_id']} - {item['price']} - {item['side']}" )
    # g=spot_client.get_balance("ETN")

    # a=spot_client.get_open_orders("EVMOSUSDT")
    # g=spot_client.cancel_order('EVMOSUSDT',123141421)
    # print (g)
    # orderbook=spot_client.get_orderbook("BTCUSDT",5)
    # tickers= (spot_client.get_tickers())
    # for item in tickers['data']:
    #     print (item['market'])
    # # print (orderbook)

CoinexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
