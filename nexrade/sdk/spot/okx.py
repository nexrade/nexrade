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
from nexrade.api.okx import OkxSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '2h': '2H', '4h': '4H', '6h': '6Hutc', '12h': '12Hutc',
    '1d': '1Dutc', '3d': '3Dutc', '1w': '1Wutc', '1M': '1Mutc',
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
        '51008': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51020': (INVALID_ORDER, TRADE_ERROR),
        'cancellation failed as the order is already been cancelled': (ORDER_CLOSED, CANCEL_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order cancellation failed as the order has been filled, canceled or does not exist': (ORDER_CLOSED, CANCEL_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # derived labels (skip on match):
        '1009': (INVALID_ORDER, TRADE_ERROR),
        '4001': (AUTHENTICATION, GENERAL_ERROR),
        '4002': (INVALID_ORDER, TRADE_ERROR),
        '4006': (INVALID_ORDER, TRADE_ERROR),
        '4007': (AUTHENTICATION, GENERAL_ERROR),
        '50000': (INVALID_ORDER, TRADE_ERROR),
        '50002': (INVALID_ORDER, TRADE_ERROR),
        '50006': (INVALID_ORDER, TRADE_ERROR),
        '50007': (AUTHENTICATION, GENERAL_ERROR),
        '50008': (AUTHENTICATION, GENERAL_ERROR),
        '50009': (AUTHENTICATION, GENERAL_ERROR),
        '50014': (INVALID_ORDER, TRADE_ERROR),
        '50024': (INVALID_ORDER, TRADE_ERROR),
        '50027': (PERMISSION_DENIED, GENERAL_ERROR),
        '50044': (INVALID_ORDER, TRADE_ERROR),
        '50101': (AUTHENTICATION, GENERAL_ERROR),
        '50103': (AUTHENTICATION, GENERAL_ERROR),
        '50104': (AUTHENTICATION, GENERAL_ERROR),
        '50105': (AUTHENTICATION, GENERAL_ERROR),
        '50106': (AUTHENTICATION, GENERAL_ERROR),
        '50107': (AUTHENTICATION, GENERAL_ERROR),
        '50110': (PERMISSION_DENIED, GENERAL_ERROR),
        '50111': (AUTHENTICATION, GENERAL_ERROR),
        '50112': (AUTHENTICATION, GENERAL_ERROR),
        '50113': (AUTHENTICATION, GENERAL_ERROR),
        '50114': (AUTHENTICATION, GENERAL_ERROR),
        '50115': (INVALID_ORDER, TRADE_ERROR),
        '51000': (INVALID_ORDER, TRADE_ERROR),
        '51001': (BAD_SYMBOL, GENERAL_ERROR),
        '51002': (BAD_SYMBOL, GENERAL_ERROR),
        '51003': (INVALID_ORDER, TRADE_ERROR),
        '51004': (INVALID_ORDER, TRADE_ERROR),
        '51005': (INVALID_ORDER, TRADE_ERROR),
        '51006': (INVALID_ORDER, TRADE_ERROR),
        '51007': (INVALID_ORDER, TRADE_ERROR),
        '51009': (AUTHENTICATION, GENERAL_ERROR),
        '51010': (PERMISSION_DENIED, GENERAL_ERROR),
        '51011': (INVALID_ORDER, TRADE_ERROR),
        '51012': (BAD_SYMBOL, GENERAL_ERROR),
        '51014': (BAD_SYMBOL, GENERAL_ERROR),
        '51015': (BAD_SYMBOL, GENERAL_ERROR),
        '51016': (INVALID_ORDER, TRADE_ERROR),
        '51024': (AUTHENTICATION, GENERAL_ERROR),
        '51026': (BAD_SYMBOL, GENERAL_ERROR),
        '51031': (INVALID_ORDER, TRADE_ERROR),
        '51046': (INVALID_ORDER, TRADE_ERROR),
        '51047': (INVALID_ORDER, TRADE_ERROR),
        '51051': (INVALID_ORDER, TRADE_ERROR),
        '51072': (INVALID_ORDER, TRADE_ERROR),
        '51073': (INVALID_ORDER, TRADE_ERROR),
        '51074': (INVALID_ORDER, TRADE_ERROR),
        '51090': (INVALID_ORDER, TRADE_ERROR),
        '51091': (INVALID_ORDER, TRADE_ERROR),
        '51092': (INVALID_ORDER, TRADE_ERROR),
        '51093': (INVALID_ORDER, TRADE_ERROR),
        '51094': (INVALID_ORDER, TRADE_ERROR),
        '51095': (INVALID_ORDER, TRADE_ERROR),
        '51096': (INVALID_ORDER, TRADE_ERROR),
        '51098': (INVALID_ORDER, TRADE_ERROR),
        '51099': (INVALID_ORDER, TRADE_ERROR),
        '51100': (INVALID_ORDER, TRADE_ERROR),
        '51101': (INVALID_ORDER, TRADE_ERROR),
        '51102': (INVALID_ORDER, TRADE_ERROR),
        '51103': (INVALID_ORDER, TRADE_ERROR),
        '51104': (INVALID_ORDER, TRADE_ERROR),
        '51105': (INVALID_ORDER, TRADE_ERROR),
        '51106': (INVALID_ORDER, TRADE_ERROR),
        '51107': (INVALID_ORDER, TRADE_ERROR),
        '51108': (INVALID_ORDER, TRADE_ERROR),
        '51109': (INVALID_ORDER, TRADE_ERROR),
        '51110': (INVALID_ORDER, TRADE_ERROR),
        '51111': (INVALID_ORDER, TRADE_ERROR),
        '51112': (INVALID_ORDER, TRADE_ERROR),
        '51115': (INVALID_ORDER, TRADE_ERROR),
        '51116': (INVALID_ORDER, TRADE_ERROR),
        '51117': (INVALID_ORDER, TRADE_ERROR),
        '51118': (INVALID_ORDER, TRADE_ERROR),
        '51119': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51120': (INVALID_ORDER, TRADE_ERROR),
        '51121': (INVALID_ORDER, TRADE_ERROR),
        '51122': (INVALID_ORDER, TRADE_ERROR),
        '51124': (INVALID_ORDER, TRADE_ERROR),
        '51125': (INVALID_ORDER, TRADE_ERROR),
        '51126': (INVALID_ORDER, TRADE_ERROR),
        '51127': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51128': (INVALID_ORDER, TRADE_ERROR),
        '51129': (INVALID_ORDER, TRADE_ERROR),
        '51130': (BAD_SYMBOL, GENERAL_ERROR),
        '51131': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51132': (INVALID_ORDER, TRADE_ERROR),
        '51133': (INVALID_ORDER, TRADE_ERROR),
        '51134': (INVALID_ORDER, TRADE_ERROR),
        '51135': (INVALID_ORDER, TRADE_ERROR),
        '51136': (INVALID_ORDER, TRADE_ERROR),
        '51137': (INVALID_ORDER, TRADE_ERROR),
        '51138': (INVALID_ORDER, TRADE_ERROR),
        '51139': (INVALID_ORDER, TRADE_ERROR),
        '51156': (INVALID_ORDER, TRADE_ERROR),
        '51159': (INVALID_ORDER, TRADE_ERROR),
        '51162': (INVALID_ORDER, TRADE_ERROR),
        '51163': (INVALID_ORDER, TRADE_ERROR),
        '51166': (INVALID_ORDER, TRADE_ERROR),
        '51174': (INVALID_ORDER, TRADE_ERROR),
        '51185': (INVALID_ORDER, TRADE_ERROR),
        '51201': (INVALID_ORDER, TRADE_ERROR),
        '51202': (INVALID_ORDER, TRADE_ERROR),
        '51203': (INVALID_ORDER, TRADE_ERROR),
        '51204': (INVALID_ORDER, TRADE_ERROR),
        '51205': (INVALID_ORDER, TRADE_ERROR),
        '51250': (INVALID_ORDER, TRADE_ERROR),
        '51251': (INVALID_ORDER, TRADE_ERROR),
        '51252': (INVALID_ORDER, TRADE_ERROR),
        '51253': (INVALID_ORDER, TRADE_ERROR),
        '51254': (INVALID_ORDER, TRADE_ERROR),
        '51255': (INVALID_ORDER, TRADE_ERROR),
        '51256': (INVALID_ORDER, TRADE_ERROR),
        '51257': (INVALID_ORDER, TRADE_ERROR),
        '51258': (INVALID_ORDER, TRADE_ERROR),
        '51259': (INVALID_ORDER, TRADE_ERROR),
        '51260': (INVALID_ORDER, TRADE_ERROR),
        '51261': (INVALID_ORDER, TRADE_ERROR),
        '51262': (INVALID_ORDER, TRADE_ERROR),
        '51263': (INVALID_ORDER, TRADE_ERROR),
        '51264': (INVALID_ORDER, TRADE_ERROR),
        '51265': (INVALID_ORDER, TRADE_ERROR),
        '51267': (INVALID_ORDER, TRADE_ERROR),
        '51268': (INVALID_ORDER, TRADE_ERROR),
        '51269': (INVALID_ORDER, TRADE_ERROR),
        '51270': (INVALID_ORDER, TRADE_ERROR),
        '51271': (INVALID_ORDER, TRADE_ERROR),
        '51272': (INVALID_ORDER, TRADE_ERROR),
        '51273': (INVALID_ORDER, TRADE_ERROR),
        '51274': (INVALID_ORDER, TRADE_ERROR),
        '51275': (INVALID_ORDER, TRADE_ERROR),
        '51276': (INVALID_ORDER, TRADE_ERROR),
        '51277': (INVALID_ORDER, TRADE_ERROR),
        '51278': (INVALID_ORDER, TRADE_ERROR),
        '51279': (INVALID_ORDER, TRADE_ERROR),
        '51280': (INVALID_ORDER, TRADE_ERROR),
        '51321': (INVALID_ORDER, TRADE_ERROR),
        '51322': (INVALID_ORDER, TRADE_ERROR),
        '51323': (INVALID_ORDER, TRADE_ERROR),
        '51324': (INVALID_ORDER, TRADE_ERROR),
        '51325': (INVALID_ORDER, TRADE_ERROR),
        '51327': (INVALID_ORDER, TRADE_ERROR),
        '51328': (INVALID_ORDER, TRADE_ERROR),
        '51329': (INVALID_ORDER, TRADE_ERROR),
        '51330': (INVALID_ORDER, TRADE_ERROR),
        '51400': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51401': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51402': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51403': (INVALID_ORDER, TRADE_ERROR),
        '51404': (INVALID_ORDER, TRADE_ERROR),
        '51407': (INVALID_ORDER, TRADE_ERROR),
        '51502': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51503': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51509': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51603': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '51732': (AUTHENTICATION, GENERAL_ERROR),
        '51733': (AUTHENTICATION, GENERAL_ERROR),
        '51734': (AUTHENTICATION, GENERAL_ERROR),
        '51736': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51763': (PERMISSION_DENIED, GENERAL_ERROR),
        '51764': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51765': (INVALID_ORDER, TRADE_ERROR),
        '51768': (INVALID_ORDER, TRADE_ERROR),
        '51770': (INVALID_ORDER, TRADE_ERROR),
        '51772': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51773': (PERMISSION_DENIED, GENERAL_ERROR),
        '54008': (INVALID_ORDER, TRADE_ERROR),
        '54009': (INVALID_ORDER, TRADE_ERROR),
        '54011': (INVALID_ORDER, TRADE_ERROR),
        '54051': (INVALID_ORDER, TRADE_ERROR),
        '54073': (INVALID_ORDER, TRADE_ERROR),
        '54094': (INVALID_ORDER, TRADE_ERROR),
        '55100': (INVALID_ORDER, TRADE_ERROR),
        '55101': (INVALID_ORDER, TRADE_ERROR),
        '55102': (INVALID_ORDER, TRADE_ERROR),
        '55103': (INVALID_ORDER, TRADE_ERROR),
        '55104': (INVALID_ORDER, TRADE_ERROR),
        '55111': (INVALID_ORDER, TRADE_ERROR),
        '55112': (INVALID_ORDER, TRADE_ERROR),
        '55113': (INVALID_ORDER, TRADE_ERROR),
        '58001': (AUTHENTICATION, GENERAL_ERROR),
        '58002': (PERMISSION_DENIED, GENERAL_ERROR),
        '58004': (AUTHENTICATION, GENERAL_ERROR),
        '58101': (AUTHENTICATION, GENERAL_ERROR),
        '58125': (INVALID_ORDER, TRADE_ERROR),
        '58126': (INVALID_ORDER, TRADE_ERROR),
        '58127': (INVALID_ORDER, TRADE_ERROR),
        '58128': (INVALID_ORDER, TRADE_ERROR),
        '58204': (AUTHENTICATION, GENERAL_ERROR),
        '58213': (AUTHENTICATION, GENERAL_ERROR),
        '58221': (INVALID_ORDER, TRADE_ERROR),
        '58222': (INVALID_ORDER, TRADE_ERROR),
        '58224': (INVALID_ORDER, TRADE_ERROR),
        '58227': (INVALID_ORDER, TRADE_ERROR),
        '58228': (INVALID_ORDER, TRADE_ERROR),
        '58229': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '58350': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59103': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59108': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59113': (AUTHENTICATION, GENERAL_ERROR),
        '59128': (INVALID_ORDER, TRADE_ERROR),
        '59200': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59201': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59216': (INVALID_ORDER, TRADE_ERROR),
        '59260': (PERMISSION_DENIED, GENERAL_ERROR),
        '59262': (PERMISSION_DENIED, GENERAL_ERROR),
        '59411': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '59414': (INVALID_ORDER, TRADE_ERROR),
        '59508': (AUTHENTICATION, GENERAL_ERROR),
        '59642': (INVALID_ORDER, TRADE_ERROR),
        '59684': (INVALID_ORDER, TRADE_ERROR),
        '59686': (INVALID_ORDER, TRADE_ERROR),
        '60001': (AUTHENTICATION, GENERAL_ERROR),
        '60002': (AUTHENTICATION, GENERAL_ERROR),
        '60003': (AUTHENTICATION, GENERAL_ERROR),
        '60004': (AUTHENTICATION, GENERAL_ERROR),
        '60005': (AUTHENTICATION, GENERAL_ERROR),
        '60007': (AUTHENTICATION, GENERAL_ERROR),
        '60008': (AUTHENTICATION, GENERAL_ERROR),
        '60009': (AUTHENTICATION, GENERAL_ERROR),
        '60010': (AUTHENTICATION, GENERAL_ERROR),
        '60011': (AUTHENTICATION, GENERAL_ERROR),
        '60012': (INVALID_ORDER, TRADE_ERROR),
        '60013': (INVALID_ORDER, TRADE_ERROR),
        '60017': (INVALID_ORDER, TRADE_ERROR),
        '60018': (INVALID_ORDER, TRADE_ERROR),
        '60019': (INVALID_ORDER, TRADE_ERROR),
        '60021': (PERMISSION_DENIED, GENERAL_ERROR),
        '60022': (AUTHENTICATION, GENERAL_ERROR),
        '60024': (AUTHENTICATION, GENERAL_ERROR),
        '60026': (AUTHENTICATION, GENERAL_ERROR),
        '60027': (INVALID_ORDER, TRADE_ERROR),
        '60028': (NOT_SUPPORTED, GENERAL_ERROR),
        '60029': (PERMISSION_DENIED, GENERAL_ERROR),
        '60030': (PERMISSION_DENIED, GENERAL_ERROR),
        '60031': (AUTHENTICATION, GENERAL_ERROR),
        '60032': (AUTHENTICATION, GENERAL_ERROR),
        '64000': (INVALID_ORDER, TRADE_ERROR),
        '64001': (INVALID_ORDER, TRADE_ERROR),
        '64002': (INVALID_ORDER, TRADE_ERROR),
        '64003': (PERMISSION_DENIED, GENERAL_ERROR),
        '64004': (INVALID_ORDER, TRADE_ERROR),
        '70010': (INVALID_ORDER, TRADE_ERROR),
        '70013': (INVALID_ORDER, TRADE_ERROR),
        '70016': (INVALID_ORDER, TRADE_ERROR),
        '70060': (INVALID_ORDER, TRADE_ERROR),
        '70061': (INVALID_ORDER, TRADE_ERROR),
        '70062': (INVALID_ORDER, TRADE_ERROR),
        '70064': (INVALID_ORDER, TRADE_ERROR),
        '70065': (INVALID_ORDER, TRADE_ERROR),
        '70066': (INVALID_ORDER, TRADE_ERROR),
        '70067': (INVALID_ORDER, TRADE_ERROR),
},
}

class OkxSpotSdk(Base):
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
        self.session_unauth = OkxSpotApi("", "", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = OkxSpotApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
    def is_success(self, json):
        if isinstance(json, dict):
            if json.get('code') == '0' or json.get('code') == 0:
                return True
            if 'bids' in json and 'asks' in json:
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
#             err = str(error).lower()
#             if "insufficient balance" in err:
#                 return self.skip_message
#             if "51008" in  str(error):
#                 return self.skip_message
#
#             if "51020" in  str(error):
#                 return self.skip_message
#
#         elif func in ['get_my_trades', 'get_market_trades', 'get_klines', 
#                      'get_symbol_details', 'get_tickers', 'get_account_wallet',
#                        'get_order', 'get_open_orders', 'get_history_orders']:
#             pass
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#             if 'order cancellation failed as the order has been filled, canceled or does not exist' in str(error):
#                 return self.skip_message
#             if 'cancellation failed as the order is already been cancelled' in str(error):
#                 return self.skip_message
#
#         if self.debug==False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        regex = r"(USDT|USDC|BTC|ETH|USD|TRY)$"
        subst = "-\\g<1>"
        return re.sub(regex, subst, symbol, 0, re.MULTILINE)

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
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            asks = response.get('data', [{}])[0].get('asks', [])
            bids = response.get('data', [{}])[0].get('bids', [])
            
            if not asks or not bids:
                return 0, 0
                
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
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
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'instId': re_symbol,
                'sz': limit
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
            params = {'instId': re_symbol, 'sz': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(e[0]), float(e[1])] for e in response['data'][0]['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in response['data'][0]['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='normal', client_oid='', account='cash'):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "tdMode": account,
                "side": side.lower(),
                "ordType": order_type,
                "sz": common.float_to_str(size),
                "clOrdId": client_oid
            }
            
            if order_type == 'limit':
                params["px"] = common.float_to_str(price)
            response = self.session_auth.create_order(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
                'instId': re_symbol,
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
            # Unwrap OKX's `{'code': '0', 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Handle common field variations
                    price = float(trade.get('price', trade.get('p', trade.get('px', 0))))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp', trade.get('ts', trade.get('T', 0)))))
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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": timeframe,
                "before": str(start_time),
                "after": str(end_time),
                "limit": str(limit)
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
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                "instId": re_symbol,
                "bar": native_tf,
                "limit": str(limit),
            }
            if start_ms:
                params["before"] = str(start_ms)
            if end_ms:
                params["after"] = str(end_ms)

            response = self.session_unauth.get_candlesticks(params)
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
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[5]),
                    float(c[7]) if len(c) > 7 else 0.0,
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
            params = {"instType": "SPOT"}
            response = self.session_unauth.get_instruments(params)
            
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
            params = {"instType": "SPOT"}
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

        OKX returns ``{"data": [...]}`` with ``instId`` like ``BTC-USDT``;
        the dash is stripped during normalization so the unified symbol is
        ``BTCUSDT``.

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
                'mintradeAmount': 1.1,
                'mintradingQty': float(info['minSz']),
                'minStepQty': float(info['lotSz']),
                'minStepPrice': float(info['tickSz']),
                'qtyPrecision': common.get_precision_float(float(info['lotSz'])),
                'pricePrecision': common.get_precision_float(float(info['tickSz'])),
        }
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    if not info['tickSz']:
                        continue
                    config[info['instId'].replace("-","")] = _process_symbol_info(info) 
            else:
                for info in symbol_details['data']:
                    clear_symbol=info['instId'].replace("-","")
                    if clear_symbol == symbol:
                        config[symbol] =_process_symbol_info(info)
                        return config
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
            response = self.session_auth.get_account_balance()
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
            if not self.is_success(response):
                raise Exception(response)
            balance=0
            available=0
            for item in response['data'][0]['details']:
                if item['ccy'] == token:
                    balance = float(item['cashBal'])
                    available = float(item['availBal'])
                    break
            self.redis_cache.save_data(
                    self.redis_cache.BALANCE,
                    self._cache_key(),
                    self._user_key(token),
                    {'balance': balance, 'available': available},
                    9999
                )
            return balance,available
           
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "ordId": orderId
            }
            if clientOid:
                params["clOrdId"] = clientOid
                
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            if orderId:
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(orderId or clientOid)
                )
                if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "ordId": orderId
            }
            if clientOid:
                params["clOrdId"] = clientOid
                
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
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {"instType": "SPOT"}
            if symbol:
                params["instId"] = self.reformat_symbol(symbol)
                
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

    def get_history_orders(self, symbol, startTime, endTime, limit=100):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "instType": "SPOT",
                "begin": str(startTime),
                "end": str(endTime),
                "limit": str(limit)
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
        ticker = self.get_tickers()
        prices = {}
        
        if not self.is_success(ticker) or not self.is_success(balances) :
            return total, usdt, assets
        
        for item in ticker['data']:
            prices[item['instId'].replace('-', '')] = float(item['last'] if item['last']!='' else 0 )
        
       
        for item in balances['data'][0]['details']:
            currency = item['ccy']
            if currency in skip_token:
                continue
            locked=float(item['frozenBal'])
            free=float(item['availBal'])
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
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", client_oid=clientOid)
            sleep(1)
        return placeOrder
        
    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", client_oid=clientOid)
            sleep(1)
        return placeOrder

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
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
            for singleOrder in all_orders['data']:
                if singleOrder['instId'] not in [symbol, re_symbol]:
                    continue
                if float(singleOrder['px']) == float(ask_price):
                    count_same_price = count_same_price + 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL",0,skip_text_id,all_orders)
            
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return placeOrder

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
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
            countSamePrice = 0
            for singleOrder in all_orders['data']:
                if singleOrder['instId'] not in [symbol, re_symbol]:
                    continue
                if float(singleOrder['px']) == float(bid_price):
                    countSamePrice = countSamePrice + 1
            if countSamePrice == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return placeOrder

    def cancel_side_orders(self, symbol, side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        if all_orders=={}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_ids = []

        count_same_price = 0
        for singleOrder in all_orders['data']:
            if singleOrder['instId'] not in [symbol, re_symbol]:
                continue
            if singleOrder['side'].lower() != side.lower():
                continue
  
            if  skip_text_id !=  None:
                if  skip_text_id in str(singleOrder['clOrdId']):
                    continue
            if float(singleOrder['px']) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue
        
            orders_ids.append(singleOrder['ordId'])

        if orders_ids:
            if len(orders_ids)>1:
                cancelStatus= self.error_message
                while cancelStatus == self.error_message:
                    cancelStatus=self.cancel_orders(symbol,orders_ids[:5])
                    sleep(0.5)
            else:
                cancelStatus = self.cancel_order(symbol, orders_ids[0])
                sleep(1)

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
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            asks = response.get('data', [{}])[0].get('asks', [])
            bids = response.get('data', [{}])[0].get('bids', [])
            
            if not asks or not bids:
                return 0
                
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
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

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                # OKX requires sending each cancellation as a separate object in a list
                params = [{
                    "instId": self.reformat_symbol(symbol),
                    "ordId": str(oid)
                } for oid in orderId]
            elif len(clientOid) > 0:
                params = [{
                    "instId": self.reformat_symbol(symbol),
                    "clOrdId": str(coid)
                } for coid in clientOid]
            else:
                raise Exception("Null Id and Oid")

            # OKX has a batch cancel endpoint that accepts multiple orders
            # params = {
            #     "ordersData": orders_list
            # }
            response = self.session_auth.batch_cancel_order(params)
            
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)


    def batch_place_orders(self, symbol, orderList):
        try:
            # Transform order list to OKX format
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "ordersData": orderList
            }
            response = self.session_auth.batch_place_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_my_trades(self, symbol,start_time, end_time ,before =None, limit=1000, delay=-1):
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
            
            params = {
                'instType': 'SPOT',
                'limit': str(limit),
                'state': 'filled',
            }
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['instId'] =re_symbol
            if start_time and end_time:
                params['begin'] =start_time
                params['end'] =end_time
                #  'instId': re_symbol,
            if before:
                params['before'] =before
            response = self.session_auth.get_order_history(params)
            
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
    account_api=orjson.loads(os.environ['BOT_ACCOUNT'])['OKX_MAIN']
    spot_client =OkxSpotSdk( {
        'api_key': account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'passphrase': account_api['PASSPHRASE']
        }
        )
    a=spot_client.total_assets()
    # print (a)
    # print (spot_client.get_market_trades("BTCUSDT"))
    # orderbook=spot_client.get_orderbook("BTCUSDT")
    
    # print (orderbook)

OkxSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
