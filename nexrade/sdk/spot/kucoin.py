
import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
import time
from typing import Any, Dict
from datetime import datetime, timedelta
import re
import random
from nexrade.api.kucoin import KuCoinApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1min', '3m': '3min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '1hour', '2h': '2hour', '4h': '4hour', '6h': '6hour', '8h': '8hour', '12h': '12hour',
    '1d': '1day', '1w': '1week', '1M': '1month',
}

_TIMEFRAME_SECONDS = {
    '1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800,
    '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '8h': 28800, '12h': 43200,
    '1d': 86400, '1w': 604800, '1M': 2592000,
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
        'Failed to cancel': (OPERATION_FAILED, CANCEL_ERROR),
        'INSUFFICIENT_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INVALID_PARAM_VALUE': (OPERATION_FAILED, TRADE_ERROR),
        'Order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Order size below the minimum requirement': (INVALID_COST, TRADE_ERROR),
        'order_not_exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Unsupported trading pair.': (BAD_SYMBOL, GENERAL_ERROR),
            # derived labels (skip on match):
        '100001': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '100004': (INVALID_ORDER, TRADE_ERROR),
        '101030': (PERMISSION_DENIED, GENERAL_ERROR),
        '103000': (INVALID_ORDER, TRADE_ERROR),
        '112010': (PERMISSION_DENIED, GENERAL_ERROR),
        '126001': (NOT_SUPPORTED, GENERAL_ERROR),
        '126003': (INVALID_ORDER, TRADE_ERROR),
        '126005': (PERMISSION_DENIED, GENERAL_ERROR),
        '126013': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '126021': (NOT_SUPPORTED, GENERAL_ERROR),
        '126022': (INVALID_ORDER, TRADE_ERROR),
        '126027': (INVALID_ORDER, TRADE_ERROR),
        '126028': (INVALID_ORDER, TRADE_ERROR),
        '126029': (INVALID_ORDER, TRADE_ERROR),
        '126030': (INVALID_ORDER, TRADE_ERROR),
        '126033': (INVALID_ORDER, TRADE_ERROR),
        '126034': (INVALID_ORDER, TRADE_ERROR),
        '126036': (INVALID_ORDER, TRADE_ERROR),
        '126043': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '126044': (INVALID_ORDER, TRADE_ERROR),
        '126045': (NOT_SUPPORTED, GENERAL_ERROR),
        '126046': (NOT_SUPPORTED, GENERAL_ERROR),
        '126047': (PERMISSION_DENIED, GENERAL_ERROR),
        '126048': (PERMISSION_DENIED, GENERAL_ERROR),
        '130101': (INVALID_ORDER, TRADE_ERROR),
        '130103': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '130105': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '130106': (NOT_SUPPORTED, GENERAL_ERROR),
        '130108': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '130201': (PERMISSION_DENIED, GENERAL_ERROR),
        '130203': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '130204': (INVALID_ORDER, TRADE_ERROR),
        '130301': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '130302': (PERMISSION_DENIED, GENERAL_ERROR),
        '130303': (NOT_SUPPORTED, GENERAL_ERROR),
        '130304': (NOT_SUPPORTED, GENERAL_ERROR),
        '130305': (NOT_SUPPORTED, GENERAL_ERROR),
        '130306': (NOT_SUPPORTED, GENERAL_ERROR),
        '130307': (NOT_SUPPORTED, GENERAL_ERROR),
        '130308': (INVALID_ORDER, TRADE_ERROR),
        '130309': (INVALID_ORDER, TRADE_ERROR),
        '130311': (INVALID_ORDER, TRADE_ERROR),
        '130312': (INVALID_ORDER, TRADE_ERROR),
        '130313': (INVALID_ORDER, TRADE_ERROR),
        '130314': (INVALID_ORDER, TRADE_ERROR),
        '130315': (NOT_SUPPORTED, GENERAL_ERROR),
        '200004': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '210014': (INVALID_ORDER, TRADE_ERROR),
        '210021': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '230003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '260100': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '300000': (INVALID_ORDER, TRADE_ERROR),
        '300003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '300009': (INVALID_ORDER, TRADE_ERROR),
        '300011': (INVALID_ORDER, TRADE_ERROR),
        '300012': (INVALID_ORDER, TRADE_ERROR),
        '330005': (INVALID_ORDER, TRADE_ERROR),
        '330008': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '330012': (INVALID_ORDER, TRADE_ERROR),
        '400': (INVALID_ORDER, TRADE_ERROR),
        '400000': (BAD_SYMBOL, GENERAL_ERROR),
        '400001': (AUTHENTICATION, GENERAL_ERROR),
        '400003': (AUTHENTICATION, GENERAL_ERROR),
        '400004': (AUTHENTICATION, GENERAL_ERROR),
        '400005': (AUTHENTICATION, GENERAL_ERROR),
        '400006': (AUTHENTICATION, GENERAL_ERROR),
        '400007': (AUTHENTICATION, GENERAL_ERROR),
        '400008': (NOT_SUPPORTED, GENERAL_ERROR),
        '400100': (INVALID_ORDER, TRADE_ERROR),
        '400200': (INVALID_ORDER, TRADE_ERROR),
        '400303': (PERMISSION_DENIED, GENERAL_ERROR),
        '400330': (INVALID_ORDER, TRADE_ERROR),
        '400350': (INVALID_ORDER, TRADE_ERROR),
        '400370': (INVALID_ORDER, TRADE_ERROR),
        '400400': (INVALID_ORDER, TRADE_ERROR),
        '400401': (AUTHENTICATION, GENERAL_ERROR),
        '400600': (BAD_SYMBOL, GENERAL_ERROR),
        '400760': (INVALID_ORDER, TRADE_ERROR),
        '401': (AUTHENTICATION, GENERAL_ERROR),
        '401000': (INVALID_ORDER, TRADE_ERROR),
        '403': (NOT_SUPPORTED, GENERAL_ERROR),
        '404': (NOT_SUPPORTED, GENERAL_ERROR),
        '404000': (NOT_SUPPORTED, GENERAL_ERROR),
        '405': (NOT_SUPPORTED, GENERAL_ERROR),
        '408000': (INVALID_ORDER, TRADE_ERROR),
        '411100': (AUTHENTICATION, GENERAL_ERROR),
        '415': (NOT_SUPPORTED, GENERAL_ERROR),
        '415000': (INVALID_ORDER, TRADE_ERROR),
        '600100': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '600101': (INVALID_ORDER, TRADE_ERROR),
        '900014': (INVALID_ORDER, TRADE_ERROR),
        'not in the given range!': (INVALID_ORDER, TRADE_ERROR),
        'order not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Order not exist or not allow to be cancelled': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order not exist.': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Order size below the minimum requirement.': (INVALID_ORDER, TRADE_ERROR),
        'Order size increment invalid.': (INVALID_ORDER, TRADE_ERROR),
        'order_not_exist_or_not_allow_to_cancel': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'pageSize should not greater than 500': (INVALID_ORDER, TRADE_ERROR),
        'Position does not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'recAccountType not in the given range': (INVALID_ORDER, TRADE_ERROR),
        'require more permission': (PERMISSION_DENIED, GENERAL_ERROR),
        'The amount increment is invalid.': (INVALID_ORDER, TRADE_ERROR),
        'The order does not exist.': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'The quantity is below the minimum requirement.': (INVALID_ORDER, TRADE_ERROR),
        'Unsuccessful! Exceeded the max. funds out-transfer limit': (INSUFFICIENT_FUNDS, TRADE_ERROR),
},
}

class KuCoinSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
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
        self._delays={
            'get_bid_ask' : 10,
            'get_orderbook' : 1,
            'get_price': 1,
            'get_market_trades' : 10,
            'get_my_trades' : 10,
            'get_symbol_details' : 10,
            'get_tickers' : 10,
            'get_precision' : 10000,
            'get_account_wallet' : 100,
            'get_balance': 100,
            'get_all_orders': 100,
            'get_open_orders': 10,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = KuCoinApi("", "", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = KuCoinApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, response):
        """Check if the response indicates success"""
        if not response:
            return False
        if isinstance(response, dict) and response.get('code') == '200000':
            return True
        if isinstance(response, list) and len(response) > 0:
            return True
        return False

    def log(self, message=""):
        """Log messages using configured logger or print"""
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
#         elif func == 'place_order' or  func == 'batch_place_orders':
#             if "INSUFFICIENT_BALANCE" in str(error):
#                 return self.skip_message
#             if "INVALID_PARAM_VALUE" in str(error):
#                 return self.skip_message
#
#             if "Balance insufficient" in str(error):
#                 return self.skip_message
#             if "Order size below the minimum requirement" in str(error):
#                 return self.skip_message
#         elif func == 'get_my_trades':
#             None
#         elif func == 'get_market_trades':
#             None
#         elif func == 'get_klines':
#             if  "Unsupported trading pair."   in str(error):
#                 return self.skip_message
#             None
#         elif func == 'get_symbol_details':
#             None
#         elif func == 'get_tickers':
#             None
#         elif func == 'get_account_wallet':
#             None
#         elif func == 'get_balance':
#             return 0,0
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             if 'Failed to cancel' in str(error):
#                 return self.skip_message
#             if "Order not found" in str(error):
#                 return self.skip_message
#             if "order_not_exist" in str(error):
#                 return self.skip_message
#
#
#         elif func == 'get_order':
#             None
#         elif func == 'get_open_orders':
#             None
#         elif func == 'get_history_orders':
#             None
#
#         elif func == 'open_buy_skip_existing':
#             None
#         elif func == 'open_sell_skip_existing':
#             None
#
#         # Sleep for network errors
#         if self.debug==False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Convert symbol format to KuCoin standard (with hyphen)"""
        if not symbol:
            return symbol
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"-\1", symbol)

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
                return cache_dict['value']['bid'], cache_dict['value']['ask']

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            data = response['data']
            if not data['bids'] or not data['asks']:
                return 0, 0
                
            bid = float(data['bids'][0][0])
            ask = float(data['asks'][0][0])
            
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
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            data = response['data']
            if not data['bids'] or not data['asks']:
                return 0
                
            bid = float(data['bids'][0][0])
            ask = float(data['asks'][0][0])
            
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

    def get_my_trades(self, symbol,start_time,end_time,page =1 , limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
       

        try:
            params = {
                'pageSize': limit,
                'tradeType': 'TRADE',
                'currentPage': page,
                
            }
            if symbol:
                params['symbol']=self.reformat_symbol(symbol)
            if start_time and end_time:
                params['startAt']=start_time
                params['endAt']=end_time
            response = self.session_auth.get_fills(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
          
            return response
            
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
            # Unwrap KuCoin's `{'code': '200000', 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # KuCoin returns nanos in `time` field — convert to ms.
                    raw_ts = trade.get('time', trade.get('timestamp', trade.get('ts', 0)))
                    timestamp = int(raw_ts)
                    if timestamp > 10**15:        # nanoseconds
                        timestamp //= 1_000_000
                    elif timestamp > 10**12:      # already milliseconds
                        pass
                    else:                          # seconds
                        timestamp *= 1000

                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')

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

    def batch_place_orders(self, symbol, order_list):
        try:
            # KuCoin doesn't support true batch orders, so we process them sequentially
            params = {
                'symbol': self.reformat_symbol(symbol),
                'orderList':order_list
            }
            response = self.session_auth.batch_create_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None,skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_all_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            re_symbol  =  self.reformat_symbol(symbol)
            for order in all_orders['data']['items']:
                if order['symbol'] not in [re_symbol,symbol] :
                    continue
                if float(order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None,skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_all_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            re_symbol  =  self.reformat_symbol(symbol)
            for order in all_orders['data']['items']:
                if order['symbol'] not in [re_symbol,symbol] :
                    continue
                if float(order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol,"BUY",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def get_orderbook(self, symbol, limit=100 , delay=-1):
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
                'depth': limit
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
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                'symbol': re_symbol,
                'depth': 20 if limit <= 20 else 100
            }
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['data']['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['data']['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='GTC', client_oid=None):
        current_function = inspect.currentframe().f_code.co_name

        try:
            re_symbol=self.reformat_symbol(symbol)
            params = {
                "side": side.lower(),
                "symbol": re_symbol,
                "type": order_type,
                "size": common.float_to_str(size),
                "price": common.float_to_str(price),
            }
            if client_oid:
                params["clientOid"] = client_oid
            
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "type": timeframe,
                "startAt": int(start_time),
                "endAt": int(end_time)
            }

            response = self.session_unauth.get_klines(params)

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
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            if not end_ms:
                end_ms = int(time.time() * 1000)
            if not start_ms:
                start_ms = end_ms - _TIMEFRAME_SECONDS[timeframe] * 1000 * limit

            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                "symbol": re_symbol,
                "type": native_tf,
                "startAt": start_ms // 1000,
                "endAt": end_ms // 1000,
            }

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[3]),
                    float(c[4]),
                    float(c[2]),
                    float(c[5]),
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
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
            params={}
            response = self.session_auth.get_account_info(params)
            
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
            response = self.get_account_wallet(delay)
            if not self.is_success(response):
                raise Exception(response)
                
            for account in response['data']:
                if account['currency'] == token  and account['type'] != "main":
                    result = (
                        float(account['balance']),
                        float(account['available'])
                    )
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        {
                            'balance': account['balance'],
                            'available': account['available']
                        },
                        9999
                    )
                    return result
            return 0, 0
            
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

    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(info):
            return {
                    'mintradeAmount': float((info.get('minFunds',1) or 1)),
                    'mintradingQty': float(info['baseMinSize']),
                    'minStepQty': float(info['baseIncrement']),
                    'minStepPrice': float(info['priceIncrement']),
                    'qtyPrecision': common.get_precision_float(float(info['baseIncrement'])),
                    'pricePrecision': common.get_precision_float(float(info['priceIncrement']))
            }
      
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    config[info['symbol'].replace("-","")] = _process_symbol_info(info) 
            else:
                for info in symbol_details['data']:
                    clear_symbol=info['symbol'].replace("-","")
                    if clear_symbol == symbol:
                        config[symbol] =_process_symbol_info(info)
                        return config
            # for info in symbol_details:
            #     config[info['symbol']] = {
            #         'minTradeAmount': float(info['baseMinSize']),
            #         'maxTradingQty': float(info['baseMaxSize']),
            #         'minStepQty': float(info['baseIncrement']),
            #         'minStepPrice': float(info['priceIncrement']),
            #         'qtyPrecision': len(str(float(info['baseIncrement'])).split('.')[-1]),
            #         'pricePrecision': len(str(float(info['priceIncrement'])).split('.')[-1])
            #     }
        return config

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            if client_oid:
                self.log("clientOid not supported for cancel")
                
            response = self.session_auth.cancel_order(order_id)
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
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
            if any(not re.fullmatch(r'[A-Za-z0-9_-]+', oid) for oid in orders):
                raise ValueError('invalid order ID in URL path')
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

            re_symbol=  self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_auth.cancel_all_orders(params)
            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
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
            if not order_id and not client_oid:
                raise Exception("Neither order_id nor client_oid provided")
                
            response = self.session_auth.get_order(order_id)
            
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

    def get_open_orders(self, symbol=None,limit=500, delay=-1):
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
                'status': 'active',
                'pageSize': limit
            }
            if symbol:
                re_symbol= self.reformat_symbol(symbol)
                params['symbol'] = re_symbol
                
            response = self.session_auth.get_orders(params)
            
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

    def get_all_orders(self, symbol=None,limit=500, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            params = {
                'status': 'active',
                'pageSize': limit
            }
            if symbol:
                re_symbol= self.reformat_symbol(symbol)
                params['symbol'] = re_symbol
                
            response = self.session_auth.get_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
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
                'startAt': start_time,
                'endAt': end_time,
                'status': 'done',
                'limit': limit
            }
            
            response = self.session_auth.get_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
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

    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        if all_orders=={}:
            all_orders = self.get_all_orders()
            
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        orders_id = []
        count_same_price = 0
        re_symbol=self.reformat_symbol(symbol)
        for order in all_orders['data']['items']:
            if order['symbol'] not in [symbol,re_symbol]:
                continue
                
            if order['side'].lower() !=side.lower():
                continue

            if  skip_text_id !=  None:
                if  skip_text_id in str(order['clientOid']):
                    continue
        
            if float(order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
                
            orders_id.append(order['id'])
                    
        if orders_id:
            for id in orders_id:
                self.cancel_order(symbol,id)
                sleep(0.5)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        prices = {}
        

        if not self.is_success(ticker) or not self.is_success(balances) :
            return total, usdt, assets
        
        for item in ticker['data']['ticker']:
            symbol = item['symbol'].replace("-","")
            prices[symbol] = float(0 if item['last'] == None else item['last'])
                
        for item in balances['data']:
            currency = item['currency']
            if currency in skip_token:
                continue
                
            locked=float(item['holds'])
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
    

    def transfer_currency(self,currency,fromType,toType,amount,clientOid=None,type="INTERNAL"):
        try:
            if clientOid == None:
                clientOid=self.create_client_oid("SPOT")
            params={
                'currency': currency,
                'fromAccountType': fromType,
                'toAccountType': toType,
                'amount': common.float_to_str(amount),
                'type':type,
                'clientOid':clientOid
            }
            response=self.session_auth.spot_transfer(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
    import env
    import time
    import pandas as pd
    import numpy as np
    
    import json
    import orjson
    env_account='KUCOIN_MAIN'
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])[env_account]
    spot_client =KuCoinSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'passphrase': account_api['PASSPHRASE'],
    })

    # g=spot_client.create_client_oid("HOLDUSDT",True)

    # orderbook=spot_client.get_currencies()
    print (spot_client.total_assets())
    # print (orderbook)
    # print (spot_client.get_orderbook('HOLDUSDT'))
    # print (spot_client.get_precision('HOLDUSDT'))

KuCoinSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
