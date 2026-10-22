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
from nexrade.api.poloniex import PoloniexSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache


EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 'MINUTE_1', '5m': 'MINUTE_5', '10m': 'MINUTE_10', '15m': 'MINUTE_15', '30m': 'MINUTE_30',
    '1h': 'HOUR_1', '2h': 'HOUR_2', '4h': 'HOUR_4', '6h': 'HOUR_6', '12h': 'HOUR_12',
    '1d': 'DAY_1', '3d': 'DAY_3', '1w': 'WEEK_1', '1M': 'MONTH_1',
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
        'Amount less than minAmount': (INVALID_SIZE, TRADE_ERROR),
        'available insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Could not get the candlesticks for symbol': (OPERATION_FAILED, TRADE_ERROR),
        'Invalid symbol': (BAD_SYMBOL, TRADE_ERROR),
        'Low available balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'max available is less amount': (INVALID_SIZE, TRADE_ERROR),
        'Order is already canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'Order not exists': (OPERATION_FAILED, CANCEL_ERROR),
        'Order size exceeds the limit': (INVALID_SIZE, TRADE_ERROR),
        'Symbol cannot trading': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        '1000': (AUTHENTICATION, GENERAL_ERROR),
        '10001': (BAD_SYMBOL, GENERAL_ERROR),
        '10002': (INVALID_ORDER, TRADE_ERROR),
        '10003': (INVALID_ORDER, TRADE_ERROR),
        '10004': (INVALID_ORDER, TRADE_ERROR),
        '10008': (AUTHENTICATION, GENERAL_ERROR),
        '10010': (INVALID_ORDER, TRADE_ERROR),
        '10011': (INVALID_ORDER, TRADE_ERROR),
        '10012': (INVALID_ORDER, TRADE_ERROR),
        '10013': (INVALID_ORDER, TRADE_ERROR),
        '10014': (INVALID_ORDER, TRADE_ERROR),
        '10016': (INVALID_ORDER, TRADE_ERROR),
        '10017': (INVALID_ORDER, TRADE_ERROR),
        '10020': (BAD_SYMBOL, GENERAL_ERROR),
        '1003': (AUTHENTICATION, GENERAL_ERROR),
        '10040': (BAD_SYMBOL, GENERAL_ERROR),
        '10041': (BAD_SYMBOL, GENERAL_ERROR),
        '11003': (INVALID_ORDER, TRADE_ERROR),
        '11008': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '12004': (PERMISSION_DENIED, GENERAL_ERROR),
        '21100': (AUTHENTICATION, GENERAL_ERROR),
        '21110': (INVALID_ORDER, TRADE_ERROR),
        '21301': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '21305': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '21309': (INVALID_ORDER, TRADE_ERROR),
        '21310': (INVALID_ORDER, TRADE_ERROR),
        '21311': (INVALID_ORDER, TRADE_ERROR),
        '21312': (INVALID_ORDER, TRADE_ERROR),
        '21314': (INVALID_ORDER, TRADE_ERROR),
        '21315': (INVALID_ORDER, TRADE_ERROR),
        '21317': (INVALID_ORDER, TRADE_ERROR),
        '21319': (INVALID_ORDER, TRADE_ERROR),
        '21320': (INVALID_ORDER, TRADE_ERROR),
        '21321': (INVALID_ORDER, TRADE_ERROR),
        '21322': (INVALID_ORDER, TRADE_ERROR),
        '21324': (INVALID_ORDER, TRADE_ERROR),
        '21327': (INVALID_ORDER, TRADE_ERROR),
        '21328': (INVALID_ORDER, TRADE_ERROR),
        '21330': (INVALID_ORDER, TRADE_ERROR),
        '21335': (INVALID_ORDER, TRADE_ERROR),
        '21336': (INVALID_ORDER, TRADE_ERROR),
        '21337': (INVALID_ORDER, TRADE_ERROR),
        '21341': (INVALID_ORDER, TRADE_ERROR),
        '21342': (INVALID_ORDER, TRADE_ERROR),
        '21343': (INVALID_ORDER, TRADE_ERROR),
        '21344': (INVALID_ORDER, TRADE_ERROR),
        '21345': (INVALID_ORDER, TRADE_ERROR),
        '21346': (INVALID_ORDER, TRADE_ERROR),
        '21347': (INVALID_ORDER, TRADE_ERROR),
        '21348': (INVALID_ORDER, TRADE_ERROR),
        '21349': (INVALID_ORDER, TRADE_ERROR),
        '21350': (INVALID_ORDER, TRADE_ERROR),
        '21351': (AUTHENTICATION, GENERAL_ERROR),
        '21352': (BAD_SYMBOL, GENERAL_ERROR),
        '21353': (PERMISSION_DENIED, GENERAL_ERROR),
        '21354': (PERMISSION_DENIED, GENERAL_ERROR),
        '21356': (INVALID_ORDER, TRADE_ERROR),
        '21359': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '21360': (INVALID_ORDER, TRADE_ERROR),
        '21600': (AUTHENTICATION, GENERAL_ERROR),
        '21601': (AUTHENTICATION, GENERAL_ERROR),
        '21604': (INVALID_ORDER, TRADE_ERROR),
        '21605': (AUTHENTICATION, GENERAL_ERROR),
        '21700': (INVALID_ORDER, TRADE_ERROR),
        '21704': (AUTHENTICATION, GENERAL_ERROR),
        '21705': (INVALID_ORDER, TRADE_ERROR),
        '21708': (INVALID_ORDER, TRADE_ERROR),
        '21709': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '21721': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '24101': (BAD_SYMBOL, GENERAL_ERROR),
        '24102': (INVALID_ORDER, TRADE_ERROR),
        '24103': (INVALID_ORDER, TRADE_ERROR),
        '24104': (INVALID_ORDER, TRADE_ERROR),
        '24105': (INVALID_ORDER, TRADE_ERROR),
        '24106': (INVALID_ORDER, TRADE_ERROR),
        '25000': (INVALID_ORDER, TRADE_ERROR),
        '250001': (INVALID_ORDER, TRADE_ERROR),
        '250002': (INVALID_ORDER, TRADE_ERROR),
        '250003': (INVALID_ORDER, TRADE_ERROR),
        '250004': (INVALID_ORDER, TRADE_ERROR),
        '250005': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '250008': (INVALID_ORDER, TRADE_ERROR),
        '25001': (INVALID_ORDER, TRADE_ERROR),
        '25002': (INVALID_ORDER, TRADE_ERROR),
        '25004': (INVALID_ORDER, TRADE_ERROR),
        '25006': (INVALID_ORDER, TRADE_ERROR),
        '25007': (INVALID_ORDER, TRADE_ERROR),
        '25008': (INVALID_ORDER, TRADE_ERROR),
        '25010': (PERMISSION_DENIED, GENERAL_ERROR),
        '25011': (INVALID_ORDER, TRADE_ERROR),
        '25013': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '25014': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '25015': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '25018': (INVALID_ORDER, TRADE_ERROR),
        '25019': (BAD_SYMBOL, GENERAL_ERROR),
        '25020': (INVALID_ORDER, TRADE_ERROR),
        '400': (INVALID_ORDER, TRADE_ERROR),
        '403': (PERMISSION_DENIED, GENERAL_ERROR),
        '404': (INVALID_ORDER, TRADE_ERROR),
        '601': (INVALID_ORDER, TRADE_ERROR),
        '602': (INVALID_ORDER, TRADE_ERROR),
        '820181': (INVALID_ORDER, TRADE_ERROR),
        '820201': (INVALID_ORDER, TRADE_ERROR),
        '830111': (INVALID_ORDER, TRADE_ERROR),
},
}

class PoloniexSpotSdk(Base):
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
        self.scraping = config.get('scraping', requests)
        self.save_header = config.get('save_header',False)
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
        self._delays={
            'get_bid_ask' : 1,
            'get_orderbook' : 1,
            'get_price': 1,
            'get_market_trades' : 10,
            'get_my_trades' : 10,
            'get_symbol_details' : 10,
            'get_tickers' : 10,
            'get_precision' : 10000,
            'get_account_wallet' : 100,
            'get_balance': 100,
            'get_all_orders': 10,
            'get_open_orders': 10,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        
        self.qtyPrecisions = {}
        #Only for POLONIEX#
        self.auto_switch_all_order_single_multi=True
        self.enable_all_order_multi_symbol=True
        ###
        self.session_unauth = PoloniexSpotApi("", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = PoloniexSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if json is None:
            return False
        if 'bids' in json and 'asks' in json:
            return True
            # return bool(json['bids'] or json['asks'])
        if 'id' in json and 'clientOrderId' in json:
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
#         elif func ==  'get_klines':
#             if 'Could not get the candlesticks for symbol' in  str(error):
#                 return self.skip_message
#             if 'Invalid symbol' in str(error):
#                 return self.skip_message
#         elif func == 'place_order':
#             if "Symbol cannot trading" in str(error):
#                 return self.skip_message
#             if "Order size exceeds the limit" in str(error):
#                 return self.skip_message
#             if "available insufficient" in str(error):
#                 return self.skip_message
#             if "Low available balance" in str(error):
#                 return self.skip_message
#             if "Amount less than minAmount" in str(error):
#                 return self.skip_message
#             if "max available is less amount" in str(error):
#                 return self.skip_message
#         elif func=='cancel_order':
#             if "Order not exists" in str(error):
#                 return self.skip_message
#             if "Order is already canceled" in str(error):
#                 return self.skip_message
#         elif func=='cancel_orders':
#             if "Order not exists" in str(error):
#                 return self.skip_message
#             if "Order is already canceled" in str(error):
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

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
            response = self.session_unauth.get_orderbook(params)
          
            if not self.is_success(response):
                raise Exception(response)
            
            if 'bids' not in response or 'asks' not in response:
                return 0, 0
            
            if response.get('bids', []) == [] and response.get('asks', []) == [] :
                return 0, 0
            
            bid = float(response.get('bids', [])[0] if response.get('bids', []) else 0)
            ask = float(response.get('asks', [])[0] if response.get('asks', []) else 0)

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
        if limit not in [5,10,20,50,100,150]:
            raise Exception('Wrong limit')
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
            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {'symbol': re_symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])
            bids = [[float(raw_bids[i]), float(raw_bids[i + 1])] for i in range(0, len(raw_bids), 2) if i + 1 < len(raw_bids)]
            asks = [[float(raw_asks[i]), float(raw_asks[i + 1])] for i in range(0, len(raw_asks), 2) if i + 1 < len(raw_asks)]
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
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
                
            if 'asks' not in response or 'bids' not in response:
                return 0
                
            bid = float(response.get('bids', [])[0] if response.get('bids', []) else 0)
            ask = float(response.get('asks', [])[0] if response.get('asks', []) else 0)
            
            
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

    def place_order(self, symbol, size, price, side, order_type='limit', force='GTC', client_oid=''):
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "side": side.upper(),
                "type": order_type.upper(),
                "timeInForce": force,
                "quantity": common.float_to_str(size),
                "price": common.float_to_str(price),
                "clientOrderId": client_oid
            }
            
            response = self.session_auth.create_order(params)
            # self.log(response)
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Get candlestick/kline data"""
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": timeframe,
                "startTime": (start_time),
                "endTime": (end_time),
                "limit": limit
            }
            
            response = self.session_unauth.get_candlesticks(params)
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
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "limit": limit,
            }
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            normalized = []
            for c in response:
                if isinstance(c, dict):
                    ts = int(c.get('startTime', c.get('ts', 0)))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('quantity', 0))
                    qv = float(c.get('amount', 0))
                    trades = int(c.get('tradeCount', 0))
                else:
                    ts = int(c[12]) if len(c) > 12 else int(c[-1] if len(c) > 0 else 0)
                    l = float(c[0])
                    h = float(c[1])
                    o = float(c[2])
                    cl = float(c[3])
                    qv = float(c[4]) if len(c) > 4 else 0.0
                    v = float(c[5]) if len(c) > 5 else 0.0
                    trades = int(c[8]) if len(c) > 8 else 0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, trades])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        """Get recent trades"""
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
                "symbol": re_symbol,
                "limit": limit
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
        Poloniex uses: price, quantity, ts, takerSide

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
                    # Poloniex: takerSide = "buy" means taker bought (maker sold)
                    taker_side = trade.get('takerSide', '').lower()

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('quantity', trade.get('amount', 0))),
                        'timestamp': int(trade.get('ts', trade.get('timestamp', 0))),
                        'is_buyer_maker': taker_side == 'sell'  # taker sold = buyer is maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
        """Get account balances"""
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

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        """Cancel multiple orders"""
        try:
            if len(order_ids) > 0:
                params = {'orderIds': order_ids}
            elif len(client_oids) > 0:
                params = {'clientOrderIds': client_oids}
            else:
                raise Exception("No order IDs provided")
            response = self.session_auth.cancel_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        """Get open orders"""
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
                params['symbol'] = self.reformat_symbol(symbol)
                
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

    def get_history_orders(self, symbol, start_time, end_time,states=None , limit=100):
        """Get historical orders"""
        current_function = inspect.currentframe().f_code.co_name
        # if states not in [None,'FAILED', 'FILLED', 'CANCELED', 'PARTIALLY_CANCELED']:
        #     print ('states not exist')
        #     raise
     
        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'startTime': int(start_time ),
                'endTime': int(end_time ),
                'limit': limit,
            }
            if states:
                params['states']= states
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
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
                    return float(cache_dict['value']['balance']), float(cache_dict['value']['available'])

        try:
            response = self.get_account_wallet(delay)
            if self.is_success(response):
                for balance in response[0]['balances']:
                    if balance['currency'] == token:
                        balance_total = float(balance['available']) + float(balance.get('hold', 0))
                        balance_available = float(balance['available'])
                        result = (balance_total, balance_available)
                        
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': balance_total, 'available': balance_available},
                            9999
                        )
                        return result
                return 0, 0
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        """Calculate total assets in USDT"""
        total = 0
        usdt = 0
        assets = {}
        delist ={}
        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        
        if not self.is_success(ticker) or not self.is_success(balances) or not 'balances' in balances[0]:
            return total, usdt, assets

        prices = {}
       
        for item in ticker:
            symbol = item['symbol'].replace("_","")
            prices[symbol] = float(item['ask'])
        
        for item in balances[0]['balances']:
            currency = item['currency']
            if currency in skip_token:
                continue
                
            locked=float(item['hold'])
            free=float(item['available'])
            balance=locked+free
            if balance ==0:
                continue
            if currency == 'USDT':
                total+=balance
                usdt=free
            else:
                symbol = f"{currency}USDT"
                price=prices.get(symbol,0)
                amount = price * balance
                assets[currency] = [amount,free,locked]
                total += amount
                        
        return total, usdt, assets
    
    def get_all_orders(self,symbol=None,limit=2000,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key(symbol or "all"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                'limit':limit
            }
            if symbol:
                params['symbol']=self.reformat_symbol(symbol)
                if self.auto_switch_all_order_single_multi and self.enable_all_order_multi_symbol:
                    del params['symbol']
            response=self.session_auth.get_open_orders(params)
            if self.is_success(response):
                if self.auto_switch_all_order_single_multi and self.enable_all_order_multi_symbol:
                    self.enable_all_order_multi_symbol =True if len(response) < 2000 else False 
                self.redis_cache.save_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key(symbol or "all"),response,9999)
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_my_trades(self, symbols, start_time, end_time,_from=None, limit=1000, delay=-1):
        """Get user's trade history"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbols)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            params = {
                'startTime': int(start_time),
                'endTime': int(end_time),
                'limit': limit,
            }
            if _from:
                params['from']= _from
            if symbols:
                params['symbols'] =self.reformat_symbol(symbols)
            response = self.session_auth.get_trade_history(params)
            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbols),
                response,
                30
            )
            return response
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        """Get all symbol information"""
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
            response = self.session_unauth.get_symbols({})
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
        """Get trading precision details for all symbols
        
        Args:
            symbol_details: Optional pre-fetched symbol details
            delay: Cache duration in seconds
            
        Returns:
            dict: Dictionary of precision details for each symbol
        """
        def _process_symbol_info(info):
            if 'symbolTradeLimit' not in info:
                return {}
            trade_limit = info['symbolTradeLimit']
            
            # print (trade_limit)
            return  {
                'mintradeAmount': float(trade_limit['minAmount']),
                'mintradingQty': float(trade_limit['minQuantity']),
                'minStepQty': common.format_decimal_price(float(trade_limit['quantityScale'])),
                'minStepPrice': common.format_decimal_price(float(trade_limit['priceScale'])),
                'qtyPrecision': int(trade_limit['quantityScale']),
                'pricePrecision': int(trade_limit['priceScale'])
            }
        symbol_details = self.get_symbol_details(delay)
            
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details:
                    clear_symbol = info['symbol'].replace('_', '')
                    config[clear_symbol] = _process_symbol_info(info)
            else:
                for info in symbol_details:
                    clear_symbol = info['symbol'].replace('_', '')
                    if clear_symbol == symbol:
                        config[clear_symbol] =_process_symbol_info(info)
                        return config
        return config

    def get_tickers(self, delay=-1):
        """Get ticker information for all symbols"""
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
            response = self.session_unauth.get_tickers({})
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

    def cancel_order(self, symbol, order_id, client_oid=None):
        """Cancel a single order"""
        try:
            params = {
                'order_id': order_id,
                'symbol': self.reformat_symbol(symbol)
            }
            if client_oid:
                params['clientOrderId'] = client_oid

            response = self.session_auth.cancel_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        """Get order details"""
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
            params = {
                'order_id': order_id,
                'symbol': self.reformat_symbol(symbol)
            }
            if client_oid:
                params['clientOrderId'] = client_oid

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

    def batch_place_orders(self, symbol, order_list):
        """Place multiple orders at once"""
        try:
            for order in order_list:
                order['symbol'] = self.reformat_symbol(symbol)

            response = self.session_auth.batch_order(order_list)
            # self.log(response)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        """Place sell order while checking for existing orders"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] not in [symbol, re_symbol]:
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
        """Place buy order while checking for existing orders"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] not in [symbol, re_symbol]:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)

        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        """Cancel all orders for a given side"""
        if not all_orders:
            all_orders = self.get_open_orders()
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id=[]
        count_same_price = 0
        for single_order in all_orders:
            if single_order['symbol'] not in [symbol, re_symbol]:
                continue
            if single_order['side'].lower() != side.lower():
                continue
            if  skip_text_id !=  None:
                if  skip_text_id in str(single_order['clientOrderId']):
                    continue
            if float(single_order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            orders_id.append(single_order['id'])

        if orders_id !=[]:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:49])
                # self.log(cancel_status)
                sleep(1)
    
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
    
    spot_client =PoloniexSpotSdk({})
    # orderbook=spot_client.get_orderbook("BTCUSDT","150")
    import json
    import orjson
    account_api=orjson.loads(os.environ['BOT_ACCOUNT'])['POLONIEX_MAIN']
    
    spot=PoloniexSpotSdk(
        {
            'api_key': account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'debug': True,
        }

    )
    price=spot.get_price('NORMIEOLDUSDT')
    print (price)
    # print (spot.total_assets())
    raise
    state_currencies=spot.get_currencies()

    def check_enable_withdrawal_state(token, state_currencies):
        return any(
            token in item and item[token].get('walletWithdrawalState') == 'ENABLED'
            for item in state_currencies
        )
    g=check_enable_withdrawal_state("币安人生",state_currencies)
    print (g)
    raise
    for item in state_currencies:
        currency_code = list(item.keys())[0]


        print (item[currency_code] )
    # a=spot.get_bid_ask("CLVUSDT",0)
    # print (a)
    # raise
    # def count_symbols_dict(data):
    #     symbol_count = {}
    #     for order in data:
    #         symbol = order['symbol']
    #         symbol_count[symbol] = symbol_count.get(symbol, 0) + 1
    #     return symbol_count
    # while True:
    #     print (a)
    #     # for item in a:
    #     #     if item['symbol'] =='JTO_USDT':
    #     #         print (item)
    #     print("Method 1 - Using dictionary:")
    #     symbol_counts_dict = count_symbols_dict(a)
    #     sorted_symbols = sorted(symbol_counts_dict.items(), key=lambda x: x[1], reverse=True)
    #     for symbol, count in sorted_symbols:
    #         print(f"{symbol}: {count}")


    #     raise

    # print (spot.get_precision("TRXUSDT"))
    raise


    start_time_ts=int((datetime.now()- timedelta(days=7)-timedelta(hours=0)).timestamp()*1000)
    end_time_ts=int((datetime.now()).timestamp()*1000)
    # for item in a:
    #     amount = float(item['quantity'])*float(item['price'])
    #     if amount> 15 and item['side']=='BUY':
    #         print (f'Amount {amount}')
    #         print (item)
    # {'id': '3983190', 'symbol': 'OPAIUM_USDT', 'accountType': 'SPOT', 'orderId': '438031137697394688', 'side': 'BUY', 'type': 'LIMIT', 'matchRole': 'MAKER', 'createTime': 1745406196232, 'price': '0.0062', 'quantity': '132339.748', 'amount': '820.5064376', 'feeCurrency': 'TRX', 'feeAmount': '2.33848176935903684', 'pageId': '438052255095291904', 'clientOrderId': 'OPAIUMUSDT1913884311', 'loan': False}
    print (spot.get_my_trades('OPAIUMUSDT',start_time=start_time_ts,end_time=end_time_ts))
    # a=spot.get_precision("BTCUSDT")
    # print (spot.get_precision())
    # print (a)
    raise
    spot.auto_switch_all_order_single_multi=False
    spot.enable_all_order_multi_symbol=False
    # total=spot.total_assets()
    # print(total)
    print (spot.get_bid_ask("MARSUSDT"))
    # print (orderbook)

PoloniexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
