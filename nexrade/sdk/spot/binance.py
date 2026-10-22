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
from nexrade.utils.redis_cache import RedisCache
from nexrade.utils import common
from nexrade.api.binance import BinanceSpotApi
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
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'lot size': (INVALID_SIZE, TRADE_ERROR),
        'min notional': (OPERATION_FAILED, TRADE_ERROR),
        'order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'price out of bounds': (INVALID_PRICE, TRADE_ERROR),
        'unknown order': (ORDER_NOT_FOUND, TRADE_ERROR),
            # derived labels (skip on match):
        '-1000': (OPERATION_FAILED, TRADE_ERROR),
        '-10001': (OPERATION_FAILED, TRADE_ERROR),
        '-10002': (INVALID_ORDER, TRADE_ERROR),
        '-10007': (INVALID_ORDER, TRADE_ERROR),
        '-10008': (INVALID_ORDER, TRADE_ERROR),
        '-10009': (INVALID_ORDER, TRADE_ERROR),
        '-1001': (OPERATION_FAILED, TRADE_ERROR),
        '-10010': (INVALID_ORDER, TRADE_ERROR),
        '-10011': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-10012': (INVALID_ORDER, TRADE_ERROR),
        '-10013': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-10015': (OPERATION_FAILED, TRADE_ERROR),
        '-10016': (OPERATION_FAILED, TRADE_ERROR),
        '-10018': (INVALID_ORDER, TRADE_ERROR),
        '-10019': (INVALID_ORDER, TRADE_ERROR),
        '-1002': (AUTHENTICATION, GENERAL_ERROR),
        '-10020': (INVALID_ORDER, TRADE_ERROR),
        '-10021': (INVALID_ORDER, TRADE_ERROR),
        '-10022': (INVALID_ORDER, TRADE_ERROR),
        '-10023': (OPERATION_FAILED, TRADE_ERROR),
        '-10024': (INVALID_ORDER, TRADE_ERROR),
        '-10025': (OPERATION_FAILED, TRADE_ERROR),
        '-10026': (INVALID_ORDER, TRADE_ERROR),
        '-10028': (INVALID_ORDER, TRADE_ERROR),
        '-10032': (OPERATION_FAILED, TRADE_ERROR),
        '-1004': (INVALID_ORDER, TRADE_ERROR),
        '-10041': (OPERATION_FAILED, TRADE_ERROR),
        '-10042': (BAD_SYMBOL, GENERAL_ERROR),
        '-10047': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1005': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1006': (OPERATION_FAILED, TRADE_ERROR),
        '-1008': (OPERATION_FAILED, TRADE_ERROR),
        '-1010': (OPERATION_FAILED, TRADE_ERROR),
        '-1011': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1013': (INVALID_ORDER, TRADE_ERROR),
        '-1014': (INVALID_ORDER, TRADE_ERROR),
        '-1015': (INVALID_ORDER, TRADE_ERROR),
        '-1016': (INVALID_ORDER, TRADE_ERROR),
        '-1020': (INVALID_ORDER, TRADE_ERROR),
        '-1021': (INVALID_ORDER, TRADE_ERROR),
        '-1022': (AUTHENTICATION, GENERAL_ERROR),
        '-1023': (INVALID_ORDER, TRADE_ERROR),
        '-1099': (OPERATION_FAILED, TRADE_ERROR),
        '-1100': (INVALID_ORDER, TRADE_ERROR),
        '-1101': (INVALID_ORDER, TRADE_ERROR),
        '-1102': (INVALID_ORDER, TRADE_ERROR),
        '-1103': (INVALID_ORDER, TRADE_ERROR),
        '-1104': (INVALID_ORDER, TRADE_ERROR),
        '-1105': (INVALID_ORDER, TRADE_ERROR),
        '-1106': (INVALID_ORDER, TRADE_ERROR),
        '-1108': (BAD_SYMBOL, GENERAL_ERROR),
        '-1109': (INVALID_ORDER, TRADE_ERROR),
        '-1110': (BAD_SYMBOL, GENERAL_ERROR),
        '-1111': (INVALID_ORDER, TRADE_ERROR),
        '-1112': (OPERATION_FAILED, TRADE_ERROR),
        '-1113': (INVALID_ORDER, TRADE_ERROR),
        '-1114': (INVALID_ORDER, TRADE_ERROR),
        '-1115': (INVALID_ORDER, TRADE_ERROR),
        '-1116': (INVALID_ORDER, TRADE_ERROR),
        '-1117': (INVALID_ORDER, TRADE_ERROR),
        '-1118': (INVALID_ORDER, TRADE_ERROR),
        '-1119': (INVALID_ORDER, TRADE_ERROR),
        '-1120': (INVALID_ORDER, TRADE_ERROR),
        '-1121': (BAD_SYMBOL, GENERAL_ERROR),
        '-1122': (INVALID_ORDER, TRADE_ERROR),
        '-1125': (AUTHENTICATION, GENERAL_ERROR),
        '-1126': (BAD_SYMBOL, GENERAL_ERROR),
        '-1127': (INVALID_ORDER, TRADE_ERROR),
        '-1128': (INVALID_ORDER, TRADE_ERROR),
        '-1129': (BAD_SYMBOL, GENERAL_ERROR),
        '-1130': (INVALID_ORDER, TRADE_ERROR),
        '-1131': (INVALID_ORDER, TRADE_ERROR),
        '-1134': (INVALID_ORDER, TRADE_ERROR),
        '-1135': (INVALID_ORDER, TRADE_ERROR),
        '-1136': (INVALID_ORDER, TRADE_ERROR),
        '-1145': (INVALID_ORDER, TRADE_ERROR),
        '-1151': (INVALID_ORDER, TRADE_ERROR),
        '-13003': (PERMISSION_DENIED, GENERAL_ERROR),
        '-13007': (PERMISSION_DENIED, GENERAL_ERROR),
        '-18005': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2008': (AUTHENTICATION, GENERAL_ERROR),
        '-2010': (INVALID_ORDER, TRADE_ERROR),
        '-2011': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2012': (OPERATION_FAILED, TRADE_ERROR),
        '-20121': (BAD_SYMBOL, GENERAL_ERROR),
        '-20124': (INVALID_ORDER, TRADE_ERROR),
        '-2013': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-20130': (INVALID_ORDER, TRADE_ERROR),
        '-20132': (INVALID_ORDER, TRADE_ERROR),
        '-2014': (AUTHENTICATION, GENERAL_ERROR),
        '-2015': (AUTHENTICATION, GENERAL_ERROR),
        '-2016': (OPERATION_FAILED, TRADE_ERROR),
        '-2017': (PERMISSION_DENIED, GENERAL_ERROR),
        '-2018': (OPERATION_FAILED, TRADE_ERROR),
        '-2019': (OPERATION_FAILED, TRADE_ERROR),
        '-20194': (INVALID_ORDER, TRADE_ERROR),
        '-20195': (INVALID_ORDER, TRADE_ERROR),
        '-20196': (INVALID_ORDER, TRADE_ERROR),
        '-2020': (OPERATION_FAILED, TRADE_ERROR),
        '-20204': (INVALID_ORDER, TRADE_ERROR),
        '-2022': (INVALID_ORDER, TRADE_ERROR),
        '-2023': (OPERATION_FAILED, TRADE_ERROR),
        '-2024': (INVALID_ORDER, TRADE_ERROR),
        '-2026': (INVALID_ORDER, TRADE_ERROR),
        '-2027': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-21001': (INVALID_ORDER, TRADE_ERROR),
        '-21002': (INVALID_ORDER, TRADE_ERROR),
        '-21005': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-21006': (OPERATION_FAILED, TRADE_ERROR),
        '-21007': (OPERATION_FAILED, TRADE_ERROR),
        '-3000': (OPERATION_FAILED, TRADE_ERROR),
        '-3001': (AUTHENTICATION, GENERAL_ERROR),
        '-3002': (BAD_SYMBOL, GENERAL_ERROR),
        '-3003': (INVALID_ORDER, TRADE_ERROR),
        '-3005': (INVALID_ORDER, TRADE_ERROR),
        '-3006': (INVALID_ORDER, TRADE_ERROR),
        '-3007': (OPERATION_FAILED, TRADE_ERROR),
        '-3008': (INVALID_ORDER, TRADE_ERROR),
        '-3010': (INVALID_ORDER, TRADE_ERROR),
        '-3011': (INVALID_ORDER, TRADE_ERROR),
        '-3013': (INVALID_ORDER, TRADE_ERROR),
        '-3014': (AUTHENTICATION, GENERAL_ERROR),
        '-3015': (INVALID_ORDER, TRADE_ERROR),
        '-3016': (INVALID_ORDER, TRADE_ERROR),
        '-3018': (AUTHENTICATION, GENERAL_ERROR),
        '-3019': (AUTHENTICATION, GENERAL_ERROR),
        '-3020': (INVALID_ORDER, TRADE_ERROR),
        '-3021': (INVALID_ORDER, TRADE_ERROR),
        '-3022': (AUTHENTICATION, GENERAL_ERROR),
        '-3025': (INVALID_ORDER, TRADE_ERROR),
        '-3026': (INVALID_ORDER, TRADE_ERROR),
        '-3027': (BAD_SYMBOL, GENERAL_ERROR),
        '-3028': (BAD_SYMBOL, GENERAL_ERROR),
        '-3029': (OPERATION_FAILED, TRADE_ERROR),
        '-3036': (AUTHENTICATION, GENERAL_ERROR),
        '-3037': (OPERATION_FAILED, TRADE_ERROR),
        '-3038': (INVALID_ORDER, TRADE_ERROR),
        '-3041': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-3042': (INVALID_ORDER, TRADE_ERROR),
        '-3043': (PERMISSION_DENIED, GENERAL_ERROR),
        '-3044': (OPERATION_FAILED, TRADE_ERROR),
        '-32603': (INVALID_ORDER, TRADE_ERROR),
        '-3999': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4000': (INVALID_ORDER, TRADE_ERROR),
        '-4001': (INVALID_ORDER, TRADE_ERROR),
        '-4002': (INVALID_ORDER, TRADE_ERROR),
        '-4003': (INVALID_ORDER, TRADE_ERROR),
        '-4004': (INVALID_ORDER, TRADE_ERROR),
        '-4005': (INVALID_ORDER, TRADE_ERROR),
        '-4006': (INVALID_ORDER, TRADE_ERROR),
        '-4007': (INVALID_ORDER, TRADE_ERROR),
        '-4008': (INVALID_ORDER, TRADE_ERROR),
        '-4009': (INVALID_ORDER, TRADE_ERROR),
        '-4010': (INVALID_ORDER, TRADE_ERROR),
        '-4011': (INVALID_ORDER, TRADE_ERROR),
        '-4012': (INVALID_ORDER, TRADE_ERROR),
        '-4013': (INVALID_ORDER, TRADE_ERROR),
        '-4014': (INVALID_ORDER, TRADE_ERROR),
        '-4015': (INVALID_ORDER, TRADE_ERROR),
        '-4016': (INVALID_ORDER, TRADE_ERROR),
        '-4017': (INVALID_ORDER, TRADE_ERROR),
        '-4018': (INVALID_ORDER, TRADE_ERROR),
        '-4019': (INVALID_ORDER, TRADE_ERROR),
        '-4020': (INVALID_ORDER, TRADE_ERROR),
        '-4021': (INVALID_ORDER, TRADE_ERROR),
        '-4022': (INVALID_ORDER, TRADE_ERROR),
        '-4023': (INVALID_ORDER, TRADE_ERROR),
        '-4024': (INVALID_ORDER, TRADE_ERROR),
        '-4025': (INVALID_ORDER, TRADE_ERROR),
        '-4026': (INVALID_ORDER, TRADE_ERROR),
        '-4027': (INVALID_ORDER, TRADE_ERROR),
        '-4028': (INVALID_ORDER, TRADE_ERROR),
        '-4029': (INVALID_ORDER, TRADE_ERROR),
        '-4030': (INVALID_ORDER, TRADE_ERROR),
        '-4031': (INVALID_ORDER, TRADE_ERROR),
        '-4032': (INVALID_ORDER, TRADE_ERROR),
        '-4033': (INVALID_ORDER, TRADE_ERROR),
        '-4035': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4036': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4037': (OPERATION_FAILED, TRADE_ERROR),
        '-4038': (OPERATION_FAILED, TRADE_ERROR),
        '-4039': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4041': (OPERATION_FAILED, TRADE_ERROR),
        '-4044': (INVALID_ORDER, TRADE_ERROR),
        '-4045': (INVALID_ORDER, TRADE_ERROR),
        '-4046': (INVALID_ORDER, TRADE_ERROR),
        '-4047': (INVALID_ORDER, TRADE_ERROR),
        '-4048': (INVALID_ORDER, TRADE_ERROR),
        '-4049': (INVALID_ORDER, TRADE_ERROR),
        '-4050': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-4051': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-4052': (INVALID_ORDER, TRADE_ERROR),
        '-4053': (INVALID_ORDER, TRADE_ERROR),
        '-4054': (INVALID_ORDER, TRADE_ERROR),
        '-4055': (INVALID_ORDER, TRADE_ERROR),
        '-4056': (AUTHENTICATION, GENERAL_ERROR),
        '-4057': (AUTHENTICATION, GENERAL_ERROR),
        '-4058': (INVALID_ORDER, TRADE_ERROR),
        '-4059': (INVALID_ORDER, TRADE_ERROR),
        '-4060': (INVALID_ORDER, TRADE_ERROR),
        '-4061': (INVALID_ORDER, TRADE_ERROR),
        '-4062': (INVALID_ORDER, TRADE_ERROR),
        '-4063': (INVALID_ORDER, TRADE_ERROR),
        '-4064': (INVALID_ORDER, TRADE_ERROR),
        '-4065': (INVALID_ORDER, TRADE_ERROR),
        '-4066': (INVALID_ORDER, TRADE_ERROR),
        '-4067': (INVALID_ORDER, TRADE_ERROR),
        '-4068': (INVALID_ORDER, TRADE_ERROR),
        '-4069': (INVALID_ORDER, TRADE_ERROR),
        '-4070': (INVALID_ORDER, TRADE_ERROR),
        '-4071': (INVALID_ORDER, TRADE_ERROR),
        '-4073': (INVALID_ORDER, TRADE_ERROR),
        '-4074': (INVALID_ORDER, TRADE_ERROR),
        '-4075': (INVALID_ORDER, TRADE_ERROR),
        '-4078': (OPERATION_FAILED, TRADE_ERROR),
        '-4079': (INVALID_ORDER, TRADE_ERROR),
        '-4080': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4081': (INVALID_ORDER, TRADE_ERROR),
        '-4082': (INVALID_ORDER, TRADE_ERROR),
        '-4083': (INVALID_ORDER, TRADE_ERROR),
        '-4084': (INVALID_ORDER, TRADE_ERROR),
        '-4085': (INVALID_ORDER, TRADE_ERROR),
        '-4086': (INVALID_ORDER, TRADE_ERROR),
        '-4087': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4088': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4089': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4090': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4104': (INVALID_ORDER, TRADE_ERROR),
        '-4110': (INVALID_ORDER, TRADE_ERROR),
        '-4111': (INVALID_ORDER, TRADE_ERROR),
        '-4114': (INVALID_ORDER, TRADE_ERROR),
        '-4115': (INVALID_ORDER, TRADE_ERROR),
        '-4116': (INVALID_ORDER, TRADE_ERROR),
        '-4120': (INVALID_ORDER, TRADE_ERROR),
        '-4135': (INVALID_ORDER, TRADE_ERROR),
        '-4136': (INVALID_ORDER, TRADE_ERROR),
        '-4137': (INVALID_ORDER, TRADE_ERROR),
        '-4138': (INVALID_ORDER, TRADE_ERROR),
        '-4139': (INVALID_ORDER, TRADE_ERROR),
        '-4140': (INVALID_ORDER, TRADE_ERROR),
        '-4141': (INVALID_ORDER, TRADE_ERROR),
        '-4144': (BAD_SYMBOL, GENERAL_ERROR),
        '-4151': (INVALID_ORDER, TRADE_ERROR),
        '-4152': (INVALID_ORDER, TRADE_ERROR),
        '-4154': (INVALID_ORDER, TRADE_ERROR),
        '-4155': (INVALID_ORDER, TRADE_ERROR),
        '-4164': (INVALID_ORDER, TRADE_ERROR),
        '-4165': (INVALID_ORDER, TRADE_ERROR),
        '-4167': (INVALID_ORDER, TRADE_ERROR),
        '-4168': (INVALID_ORDER, TRADE_ERROR),
        '-4178': (INVALID_ORDER, TRADE_ERROR),
        '-4183': (INVALID_ORDER, TRADE_ERROR),
        '-4184': (INVALID_ORDER, TRADE_ERROR),
        '-4188': (INVALID_ORDER, TRADE_ERROR),
        '-4192': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4194': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4195': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4196': (INVALID_ORDER, TRADE_ERROR),
        '-4199': (INVALID_ORDER, TRADE_ERROR),
        '-4200': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4201': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4202': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4203': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4205': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4206': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4210': (INVALID_ORDER, TRADE_ERROR),
        '-4211': (INVALID_ORDER, TRADE_ERROR),
        '-4400': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4401': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4402': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4403': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4408': (INVALID_ORDER, TRADE_ERROR),
        '-5001': (INVALID_ORDER, TRADE_ERROR),
        '-5002': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-5003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-5007': (INVALID_ORDER, TRADE_ERROR),
        '-5009': (BAD_SYMBOL, GENERAL_ERROR),
        '-5010': (OPERATION_FAILED, TRADE_ERROR),
        '-5011': (INVALID_ORDER, TRADE_ERROR),
        '-5012': (OPERATION_FAILED, TRADE_ERROR),
        '-5013': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-5021': (INVALID_ORDER, TRADE_ERROR),
        '-5022': (INVALID_ORDER, TRADE_ERROR),
        '-5028': (OPERATION_FAILED, TRADE_ERROR),
        '-5037': (INVALID_ORDER, TRADE_ERROR),
        '-5038': (INVALID_ORDER, TRADE_ERROR),
        '-5039': (INVALID_ORDER, TRADE_ERROR),
        '-5040': (INVALID_ORDER, TRADE_ERROR),
        '-5041': (OPERATION_FAILED, TRADE_ERROR),
        '-5047': (INVALID_ORDER, TRADE_ERROR),
        '-6001': (BAD_SYMBOL, GENERAL_ERROR),
        '-6003': (PERMISSION_DENIED, GENERAL_ERROR),
        '-6004': (INVALID_ORDER, TRADE_ERROR),
        '-6005': (INVALID_ORDER, TRADE_ERROR),
        '-6006': (INVALID_ORDER, TRADE_ERROR),
        '-6012': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-6015': (INVALID_ORDER, TRADE_ERROR),
        '-6016': (INVALID_ORDER, TRADE_ERROR),
        '-6017': (PERMISSION_DENIED, GENERAL_ERROR),
        '-6018': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-6020': (INVALID_ORDER, TRADE_ERROR),
        '-7001': (INVALID_ORDER, TRADE_ERROR),
        '-7002': (INVALID_ORDER, TRADE_ERROR),
        '100001003': (AUTHENTICATION, GENERAL_ERROR),
        '200003903': (AUTHENTICATION, GENERAL_ERROR),
        '400002': (INVALID_ORDER, TRADE_ERROR),
        'Account has insufficient balance for requested action.': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'API key does not exist': (AUTHENTICATION, GENERAL_ERROR),
        'has no operation privilege': (PERMISSION_DENIED, GENERAL_ERROR),
        'Limit orders require GTC for this phase.': (INVALID_ORDER, TRADE_ERROR),
        'MAX_POSITION': (INVALID_ORDER, TRADE_ERROR),
        'PERCENT_PRICE_BY_SIDE': (INVALID_ORDER, TRADE_ERROR),
        'Rest API trading is not enabled.': (PERMISSION_DENIED, GENERAL_ERROR),
        'System abnormality': (OPERATION_FAILED, TRADE_ERROR),
        'This account may not place or cancel orders.': (PERMISSION_DENIED, GENERAL_ERROR),
        'This action is disabled on this account.': (AUTHENTICATION, GENERAL_ERROR),
        'This order type is not possible': (INVALID_ORDER, TRADE_ERROR),
        'This symbol is not permitted for this account.': (PERMISSION_DENIED, GENERAL_ERROR),
        'This symbol is restricted for this account.': (PERMISSION_DENIED, GENERAL_ERROR),
        'You are not authorized to execute this request.': (PERMISSION_DENIED, GENERAL_ERROR),
},
}

class BinanceSpotSdk(Base):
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
        self.session_unauth = BinanceSpotApi("", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BinanceSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
    def is_success(self, json):
        if isinstance(json, dict) and 'code' in json:
            return False
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) > 0
        if isinstance(json, list):
            if len(json) > 0:
                if 'orderId' in json[0]:  # orders
                    return True
                if len(json[0]) >= 8:  # klines
                    return True
                if 'symbol' in json[0]:  # symbol details
                    return True
                if 'price' in json[0]:  # tickers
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
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "insufficient balance" in err:
#                 return self.skip_message
#             if "min notional" in err:
#                 return self.skip_message
#             if "lot size" in err:
#                 return self.skip_message
#             if "price out of bounds" in err:
#                 return self.skip_message
#
#         elif func == 'get_my_trades':
#             None
#         elif func == 'get_market_trades':
#             None
#         elif func == 'get_klines':
#             None
#         elif func == 'get_symbol_details':
#             None
#         elif func == 'get_tickers':
#             None
#         elif func == 'get_account_wallet':
#             None
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'cancel_order':
#             err = str(error).lower()
#             if "order does not exist" in err:
#                 return self.skip_message
#             if "unknown order" in err:
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             err = str(error).lower()
#             if "order does not exist" in err:
#                 return self.skip_message
#             if "unknown order" in err:
#                 return self.skip_message
#         elif func == 'get_order':
#             None
#         elif func == 'get_open_orders':
#             None
#         elif func == 'get_history_orders':
#             None
#         elif func == 'batch_place_orders':
#             None
#         elif func == 'total_assets':
#             None
#         elif func == 'open_buy_skip_existing':
#             None
#         elif func == 'open_sell_skip_existing':
#             None
#         elif func == 'cancel_side_orders':
#             None
#
#         # Error internet should sleep 
#         if self.debug==False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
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
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
                
            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])
            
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
            params = {'symbol': symbol, 'limit': limit}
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
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['asks']], key=lambda x: x[0])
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
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])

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

    def place_order(self, symbol, size, price, side, order_type='LIMIT', time_in_force='GTC', client_oid=''):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
            params = {
                "symbol": symbol,
                "side": side.upper(),
                "type": order_type.upper(),
                "quantity": str(size),
                "newClientOrderId": client_oid
            }
            
            if order_type.upper() == 'LIMIT':
                params["timeInForce"] = time_in_force
                params["price"] = str(price)
            
            response = self.session_auth.create_order(params)
            
            if 'orderId' in response:
                return response
                
            raise Exception(response)
            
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
            response = self.session_unauth.get_exchange_info()
            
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

    # Continue implementing other methods following the same pattern...
    # Including get_tickers, get_klines, get_account_wallet, get_balance,
    # cancel_order, get_order, get_open_orders, etc.
    
    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(info):
            filters = {f['filterType']: f for f in info['filters']}
            lot_size = filters.get('LOT_SIZE', {})
            price_filter = filters.get('PRICE_FILTER', {})

            return {
                'mintradeAmount': float(lot_size.get('minQty', 0)),
                'mintradingQty': float(lot_size.get('minQty', 0)),
                'minStepQty': float(lot_size.get('stepSize', 0)),
                'minStepPrice': float(price_filter.get('tickSize', 0)),
                'qtyPrecision': info['baseAssetPrecision'],
                'pricePrecision': info['quotePrecision']
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details:
                    config[info['symbol']] = _process_symbol_info(info)
            else:
                for info in symbol_details:
                    if info['symbol'] == symbol:
                        config[info['symbol']] = _process_symbol_info(info)
                        return config
        return config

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
            response = self.session_unauth.get_ticker_24h()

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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                "symbol": symbol,
                "interval": timeframe,
                "startTime": int(start_time * 1000),
                "endTime": int(end_time * 1000),
                "limit": limit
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
                "symbol": symbol,
                "interval": native_tf,
                "limit": limit,
            }
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not isinstance(response, list):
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
                    float(c[7]) if len(c) > 7 else 0.0,
                    int(c[8]) if len(c) > 8 else 0,
                ])
            return sorted(normalized, key=lambda x: x[0])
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
            response = self.session_auth.get_account_info()
            
            if 'balances' in response:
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
            
            if 'balances' in response:
                for balance in response['balances']:
                    if balance['asset'] == token:
                        total = float(balance['free']) + float(balance['locked'])
                        available = float(balance['free'])
                        result = (total, available)
                        
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': total, 'available': available},
                            9999
                        )
                        return result
                return 0, 0
            
            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def get_currencies(self, delay=-1):
        """Get coin info (deposit/withdraw enabled per network) for all coins"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                self._user_key('')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_auth.get_currencies({})

            if isinstance(response, list) and len(response) > 0 and 'coin' in response[0]:
                self.redis_cache.save_data(
                    self.redis_cache.STATE_CURRENCIES,
                    self._cache_key(),
                    self._user_key(''),
                    response,
                    99999
                )
                return response

            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            params = {
                "symbol": symbol,
                "orderId": order_id
            }
            if client_oid:
                params['origClientOrderId'] = client_oid
                
            response = self.session_auth.cancel_order(params)
            
            if 'orderId' in response:
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_key = order_id or client_oid
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(cache_key)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {"symbol": symbol}
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            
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
            
            if self.is_success(response):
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

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {
                "symbol": symbol,
                "startTime": int(start_time * 1000),
                "endTime": int(end_time * 1000),
                "limit": limit
            }
            
            response = self.session_auth.get_all_orders(params)
            
            if self.is_success(response):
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
        
        if self.is_success(tickers):
            for ticker in tickers:
                prices[ticker['symbol']] = float(ticker['lastPrice'])
                
        if 'balances' in balances:
            for balance in balances['balances']:
                if balance['asset'] in skip_token:
                    continue
                    
                total_balance = float(balance['free']) + float(balance['locked'])
                if total_balance <= 0:
                    continue
                    
                if balance['asset'] == 'USDT':
                    total += total_balance
                    usdt = float(balance['free'])
                else:
                    symbol = f"{balance['asset']}USDT"
                    if symbol in prices:
                        asset_value = prices[symbol] * total_balance
                        assets[balance['asset']] = asset_value
                        total += asset_value
                        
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

    def get_my_trades(self, symbol, limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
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
            
            response = self.session_auth.get_trade_history(params)
            
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_TRADES,
                    self._cache_key(),
                    symbol,
                    response,
                    30
                )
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
            
            if self.is_success(response):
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

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        try:
            if len(order_ids) > 0:
                # Binance doesn't have true batch cancellation, so we cancel one by one
                responses = []
                for order_id in order_ids:
                    params = {
                        "symbol": symbol,
                        "orderId": order_id
                    }
                    response = self.session_auth.cancel_order(params)
                    responses.append(response)
                return responses
            elif len(client_oids) > 0:
                responses = []
                for client_oid in client_oids:
                    params = {
                        "symbol": symbol,
                        "origClientOrderId": client_oid
                    }
                    response = self.session_auth.cancel_order(params)
                    responses.append(response)
                return responses
            else:
                raise Exception("Null Id and Oid")
                
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list, batch_mode='single'):
        try:
            # Binance doesn't support true batch orders in spot, so we place them one by one
            responses = []
            for order in order_list:
                response = self.session_auth.create_order(order)
                responses.append(response)
            return responses
                
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, orders_id=[]):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "SELL", orders_id, ask_price)
            
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, orders_id=[]):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "BUY", orders_id, bid_price)
            
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", orders_id=[], skip_price=0, skip_text_id="LOCKTR", all_orders={}):
        if all_orders == {}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
            
        if orders_id == []:
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if single_order['side'].upper() != side.upper():
                    continue
                if 'clientOrderId' in single_order:
                    if not symbol in str(single_order['clientOrderId']):
                        continue
                    if skip_text_id in str(single_order['clientOrderId']):
                        continue
                if float(single_order['price']) == skip_price and count_same_price == 0:
                    count_same_price += 1
                    continue
             
                orders_id.append(single_order['orderId'])
                    
        if orders_id != []:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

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
if __name__ == "__main__":
    # import env
    import time
    # import pandas as pd
    import numpy as np
    
    # from private.builder import create_scraping
    spot_client =BinanceSpotSdk({

        # 'scraping':create_scraping(False),
    })
    print (spot_client.get_tickers())
    raise
    print (spot_client.get_price("XRPUSDT"))
    start_time = int(time.time()) - 14000
    end_time = int(time.time())
    eth_candles = spot_client.get_klines("ETHUSDT", "5m", start_time, end_time, 90)
    print (eth_candles)
    raise
    orderbook=spot_client.get_orderbook("BTCUSDT","100")
    
    print (orderbook)

    print (spot_client.get_price("BTCUSDT"))

BinanceSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
