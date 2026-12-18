import inspect
import json
import os
import sys
import requests
import uuid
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
from nexrade.api.bybit import BybitSpotApi,BybitFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': 'D', '1w': 'W', '1M': 'M',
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
        'Buy order price cannot be higher than': (INVALID_PRICE, TRADE_ERROR),
        'Insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Low available balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'max available is less amount': (INVALID_SIZE, TRADE_ERROR),
        'Order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'Order is already canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'Order quantity exceeded lower limit': (INVALID_SIZE, TRADE_ERROR),
        'Order value exceeded lower limit': (OPERATION_FAILED, TRADE_ERROR),
        'Request parameter error': (OPERATION_FAILED, TRADE_ERROR),
        'Sell order price cannot be lower than': (INVALID_PRICE, TRADE_ERROR),
            # derived labels (skip on match):
        '-10009': (INVALID_ORDER, TRADE_ERROR),
        '-1004': (INVALID_ORDER, TRADE_ERROR),
        '-1021': (INVALID_ORDER, TRADE_ERROR),
        '-1103': (INVALID_ORDER, TRADE_ERROR),
        '-1140': (INVALID_ORDER, TRADE_ERROR),
        '-1197': (INVALID_ORDER, TRADE_ERROR),
        '-2013': (INVALID_ORDER, TRADE_ERROR),
        '-2015': (AUTHENTICATION, GENERAL_ERROR),
        '-6017': (INVALID_ORDER, TRADE_ERROR),
        '-6025': (INVALID_ORDER, TRADE_ERROR),
        '-6029': (INVALID_ORDER, TRADE_ERROR),
        '10001': (INVALID_ORDER, TRADE_ERROR),
        '100028': (PERMISSION_DENIED, GENERAL_ERROR),
        '10003': (AUTHENTICATION, GENERAL_ERROR),
        '10004': (AUTHENTICATION, GENERAL_ERROR),
        '10005': (PERMISSION_DENIED, GENERAL_ERROR),
        '10007': (AUTHENTICATION, GENERAL_ERROR),
        '10008': (AUTHENTICATION, GENERAL_ERROR),
        '10009': (AUTHENTICATION, GENERAL_ERROR),
        '10010': (PERMISSION_DENIED, GENERAL_ERROR),
        '10014': (INVALID_ORDER, TRADE_ERROR),
        '10017': (INVALID_ORDER, TRADE_ERROR),
        '10020': (PERMISSION_DENIED, GENERAL_ERROR),
        '10024': (PERMISSION_DENIED, GENERAL_ERROR),
        '10027': (PERMISSION_DENIED, GENERAL_ERROR),
        '10028': (PERMISSION_DENIED, GENERAL_ERROR),
        '10029': (PERMISSION_DENIED, GENERAL_ERROR),
        '110001': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '110003': (INVALID_ORDER, TRADE_ERROR),
        '110004': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110005': (INVALID_ORDER, TRADE_ERROR),
        '110006': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110007': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110008': (INVALID_ORDER, TRADE_ERROR),
        '110009': (INVALID_ORDER, TRADE_ERROR),
        '110010': (INVALID_ORDER, TRADE_ERROR),
        '110011': (INVALID_ORDER, TRADE_ERROR),
        '110012': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110013': (INVALID_ORDER, TRADE_ERROR),
        '110014': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110015': (INVALID_ORDER, TRADE_ERROR),
        '110016': (INVALID_ORDER, TRADE_ERROR),
        '110017': (INVALID_ORDER, TRADE_ERROR),
        '110018': (INVALID_ORDER, TRADE_ERROR),
        '110019': (INVALID_ORDER, TRADE_ERROR),
        '110020': (INVALID_ORDER, TRADE_ERROR),
        '110021': (INVALID_ORDER, TRADE_ERROR),
        '110022': (INVALID_ORDER, TRADE_ERROR),
        '110023': (INVALID_ORDER, TRADE_ERROR),
        '110024': (INVALID_ORDER, TRADE_ERROR),
        '110028': (INVALID_ORDER, TRADE_ERROR),
        '110029': (INVALID_ORDER, TRADE_ERROR),
        '110030': (INVALID_ORDER, TRADE_ERROR),
        '110031': (INVALID_ORDER, TRADE_ERROR),
        '110032': (INVALID_ORDER, TRADE_ERROR),
        '110033': (INVALID_ORDER, TRADE_ERROR),
        '110034': (INVALID_ORDER, TRADE_ERROR),
        '110035': (INVALID_ORDER, TRADE_ERROR),
        '110036': (INVALID_ORDER, TRADE_ERROR),
        '110037': (INVALID_ORDER, TRADE_ERROR),
        '110038': (INVALID_ORDER, TRADE_ERROR),
        '110039': (INVALID_ORDER, TRADE_ERROR),
        '110040': (INVALID_ORDER, TRADE_ERROR),
        '110041': (INVALID_ORDER, TRADE_ERROR),
        '110042': (INVALID_ORDER, TRADE_ERROR),
        '110043': (INVALID_ORDER, TRADE_ERROR),
        '110044': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110045': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110046': (INVALID_ORDER, TRADE_ERROR),
        '110047': (INVALID_ORDER, TRADE_ERROR),
        '110048': (INVALID_ORDER, TRADE_ERROR),
        '110049': (INVALID_ORDER, TRADE_ERROR),
        '110050': (INVALID_ORDER, TRADE_ERROR),
        '110051': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110052': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110053': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110054': (INVALID_ORDER, TRADE_ERROR),
        '110055': (INVALID_ORDER, TRADE_ERROR),
        '110056': (INVALID_ORDER, TRADE_ERROR),
        '110057': (INVALID_ORDER, TRADE_ERROR),
        '110058': (INVALID_ORDER, TRADE_ERROR),
        '110059': (INVALID_ORDER, TRADE_ERROR),
        '110060': (INVALID_ORDER, TRADE_ERROR),
        '110061': (INVALID_ORDER, TRADE_ERROR),
        '110062': (INVALID_ORDER, TRADE_ERROR),
        '110064': (INVALID_ORDER, TRADE_ERROR),
        '110065': (PERMISSION_DENIED, GENERAL_ERROR),
        '110067': (PERMISSION_DENIED, GENERAL_ERROR),
        '110068': (PERMISSION_DENIED, GENERAL_ERROR),
        '110069': (PERMISSION_DENIED, GENERAL_ERROR),
        '110070': (INVALID_ORDER, TRADE_ERROR),
        '110072': (INVALID_ORDER, TRADE_ERROR),
        '110092': (INVALID_ORDER, TRADE_ERROR),
        '110093': (INVALID_ORDER, TRADE_ERROR),
        '110094': (INVALID_ORDER, TRADE_ERROR),
        '12137': (INVALID_ORDER, TRADE_ERROR),
        '12141': (INVALID_ORDER, TRADE_ERROR),
        '12201': (INVALID_ORDER, TRADE_ERROR),
        '130006': (INVALID_ORDER, TRADE_ERROR),
        '130021': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '130074': (INVALID_ORDER, TRADE_ERROR),
        '131001': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '131002': (INVALID_ORDER, TRADE_ERROR),
        '131004': (AUTHENTICATION, GENERAL_ERROR),
        '131085': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '131086': (INVALID_ORDER, TRADE_ERROR),
        '131088': (INVALID_ORDER, TRADE_ERROR),
        '131089': (INVALID_ORDER, TRADE_ERROR),
        '131094': (INVALID_ORDER, TRADE_ERROR),
        '131095': (INVALID_ORDER, TRADE_ERROR),
        '131096': (INVALID_ORDER, TRADE_ERROR),
        '131202': (INVALID_ORDER, TRADE_ERROR),
        '131203': (INVALID_ORDER, TRADE_ERROR),
        '131204': (INVALID_ORDER, TRADE_ERROR),
        '131205': (INVALID_ORDER, TRADE_ERROR),
        '131207': (INVALID_ORDER, TRADE_ERROR),
        '131209': (INVALID_ORDER, TRADE_ERROR),
        '131210': (INVALID_ORDER, TRADE_ERROR),
        '131211': (INVALID_ORDER, TRADE_ERROR),
        '131212': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '131213': (INVALID_ORDER, TRADE_ERROR),
        '131214': (INVALID_ORDER, TRADE_ERROR),
        '131215': (INVALID_ORDER, TRADE_ERROR),
        '131231': (NOT_SUPPORTED, GENERAL_ERROR),
        '131232': (NOT_SUPPORTED, GENERAL_ERROR),
        '140001': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '140003': (INVALID_ORDER, TRADE_ERROR),
        '140004': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140005': (INVALID_ORDER, TRADE_ERROR),
        '140006': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140007': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140008': (INVALID_ORDER, TRADE_ERROR),
        '140009': (INVALID_ORDER, TRADE_ERROR),
        '140010': (INVALID_ORDER, TRADE_ERROR),
        '140011': (INVALID_ORDER, TRADE_ERROR),
        '140012': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140013': (INVALID_ORDER, TRADE_ERROR),
        '140014': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140015': (INVALID_ORDER, TRADE_ERROR),
        '140016': (INVALID_ORDER, TRADE_ERROR),
        '140017': (INVALID_ORDER, TRADE_ERROR),
        '140018': (INVALID_ORDER, TRADE_ERROR),
        '140019': (INVALID_ORDER, TRADE_ERROR),
        '140020': (INVALID_ORDER, TRADE_ERROR),
        '140021': (INVALID_ORDER, TRADE_ERROR),
        '140022': (INVALID_ORDER, TRADE_ERROR),
        '140023': (INVALID_ORDER, TRADE_ERROR),
        '140024': (INVALID_ORDER, TRADE_ERROR),
        '140025': (INVALID_ORDER, TRADE_ERROR),
        '140026': (INVALID_ORDER, TRADE_ERROR),
        '140027': (INVALID_ORDER, TRADE_ERROR),
        '140028': (INVALID_ORDER, TRADE_ERROR),
        '140029': (INVALID_ORDER, TRADE_ERROR),
        '140030': (INVALID_ORDER, TRADE_ERROR),
        '140031': (INVALID_ORDER, TRADE_ERROR),
        '140032': (INVALID_ORDER, TRADE_ERROR),
        '140033': (INVALID_ORDER, TRADE_ERROR),
        '140034': (INVALID_ORDER, TRADE_ERROR),
        '140035': (INVALID_ORDER, TRADE_ERROR),
        '140036': (INVALID_ORDER, TRADE_ERROR),
        '140037': (INVALID_ORDER, TRADE_ERROR),
        '140038': (INVALID_ORDER, TRADE_ERROR),
        '140039': (INVALID_ORDER, TRADE_ERROR),
        '140040': (INVALID_ORDER, TRADE_ERROR),
        '140041': (INVALID_ORDER, TRADE_ERROR),
        '140042': (INVALID_ORDER, TRADE_ERROR),
        '140043': (INVALID_ORDER, TRADE_ERROR),
        '140044': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140045': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140046': (INVALID_ORDER, TRADE_ERROR),
        '140047': (INVALID_ORDER, TRADE_ERROR),
        '140048': (INVALID_ORDER, TRADE_ERROR),
        '140049': (INVALID_ORDER, TRADE_ERROR),
        '140050': (INVALID_ORDER, TRADE_ERROR),
        '140051': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140052': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140053': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '140054': (INVALID_ORDER, TRADE_ERROR),
        '140055': (INVALID_ORDER, TRADE_ERROR),
        '140056': (INVALID_ORDER, TRADE_ERROR),
        '140057': (INVALID_ORDER, TRADE_ERROR),
        '140058': (INVALID_ORDER, TRADE_ERROR),
        '140059': (INVALID_ORDER, TRADE_ERROR),
        '140060': (INVALID_ORDER, TRADE_ERROR),
        '140061': (INVALID_ORDER, TRADE_ERROR),
        '140062': (INVALID_ORDER, TRADE_ERROR),
        '140064': (INVALID_ORDER, TRADE_ERROR),
        '140065': (PERMISSION_DENIED, GENERAL_ERROR),
        '140067': (PERMISSION_DENIED, GENERAL_ERROR),
        '140068': (PERMISSION_DENIED, GENERAL_ERROR),
        '140069': (PERMISSION_DENIED, GENERAL_ERROR),
        '140070': (INVALID_ORDER, TRADE_ERROR),
        '170005': (INVALID_ORDER, TRADE_ERROR),
        '170010': (INVALID_ORDER, TRADE_ERROR),
        '170011': (INVALID_ORDER, TRADE_ERROR),
        '170019': (INVALID_ORDER, TRADE_ERROR),
        '170033': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '170034': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '170035': (INVALID_ORDER, TRADE_ERROR),
        '170036': (INVALID_ORDER, TRADE_ERROR),
        '170037': (INVALID_ORDER, TRADE_ERROR),
        '170105': (INVALID_ORDER, TRADE_ERROR),
        '170115': (INVALID_ORDER, TRADE_ERROR),
        '170116': (INVALID_ORDER, TRADE_ERROR),
        '170117': (INVALID_ORDER, TRADE_ERROR),
        '170121': (INVALID_ORDER, TRADE_ERROR),
        '170124': (INVALID_ORDER, TRADE_ERROR),
        '170130': (INVALID_ORDER, TRADE_ERROR),
        '170131': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '170132': (INVALID_ORDER, TRADE_ERROR),
        '170133': (INVALID_ORDER, TRADE_ERROR),
        '170134': (INVALID_ORDER, TRADE_ERROR),
        '170135': (INVALID_ORDER, TRADE_ERROR),
        '170136': (INVALID_ORDER, TRADE_ERROR),
        '170137': (INVALID_ORDER, TRADE_ERROR),
        '170139': (INVALID_ORDER, TRADE_ERROR),
        '170140': (INVALID_ORDER, TRADE_ERROR),
        '170141': (INVALID_ORDER, TRADE_ERROR),
        '170142': (INVALID_ORDER, TRADE_ERROR),
        '170143': (INVALID_ORDER, TRADE_ERROR),
        '170144': (INVALID_ORDER, TRADE_ERROR),
        '170145': (INVALID_ORDER, TRADE_ERROR),
        '170146': (INVALID_ORDER, TRADE_ERROR),
        '170147': (INVALID_ORDER, TRADE_ERROR),
        '170148': (INVALID_ORDER, TRADE_ERROR),
        '170151': (INVALID_ORDER, TRADE_ERROR),
        '170157': (INVALID_ORDER, TRADE_ERROR),
        '170159': (INVALID_ORDER, TRADE_ERROR),
        '170190': (INVALID_ORDER, TRADE_ERROR),
        '170191': (INVALID_ORDER, TRADE_ERROR),
        '170192': (INVALID_ORDER, TRADE_ERROR),
        '170193': (INVALID_ORDER, TRADE_ERROR),
        '170194': (INVALID_ORDER, TRADE_ERROR),
        '170195': (INVALID_ORDER, TRADE_ERROR),
        '170196': (INVALID_ORDER, TRADE_ERROR),
        '170197': (INVALID_ORDER, TRADE_ERROR),
        '170198': (INVALID_ORDER, TRADE_ERROR),
        '170199': (INVALID_ORDER, TRADE_ERROR),
        '170200': (INVALID_ORDER, TRADE_ERROR),
        '170201': (PERMISSION_DENIED, GENERAL_ERROR),
        '170202': (INVALID_ORDER, TRADE_ERROR),
        '170203': (INVALID_ORDER, TRADE_ERROR),
        '170204': (INVALID_ORDER, TRADE_ERROR),
        '170206': (INVALID_ORDER, TRADE_ERROR),
        '170210': (INVALID_ORDER, TRADE_ERROR),
        '170213': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '170217': (INVALID_ORDER, TRADE_ERROR),
        '170218': (INVALID_ORDER, TRADE_ERROR),
        '170221': (INVALID_ORDER, TRADE_ERROR),
        '170223': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '170224': (PERMISSION_DENIED, GENERAL_ERROR),
        '170226': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '170228': (INVALID_ORDER, TRADE_ERROR),
        '170229': (INVALID_ORDER, TRADE_ERROR),
        '170371': (INVALID_ORDER, TRADE_ERROR),
        '170372': (INVALID_ORDER, TRADE_ERROR),
        '175000': (INVALID_ORDER, TRADE_ERROR),
        '175001': (INVALID_ORDER, TRADE_ERROR),
        '175002': (INVALID_ORDER, TRADE_ERROR),
        '175003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '175004': (INVALID_ORDER, TRADE_ERROR),
        '175005': (INVALID_ORDER, TRADE_ERROR),
        '175006': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '175007': (INVALID_ORDER, TRADE_ERROR),
        '175008': (INVALID_ORDER, TRADE_ERROR),
        '175009': (INVALID_ORDER, TRADE_ERROR),
        '175010': (PERMISSION_DENIED, GENERAL_ERROR),
        '175012': (INVALID_ORDER, TRADE_ERROR),
        '175013': (INVALID_ORDER, TRADE_ERROR),
        '175014': (INVALID_ORDER, TRADE_ERROR),
        '175015': (INVALID_ORDER, TRADE_ERROR),
        '175016': (INVALID_ORDER, TRADE_ERROR),
        '175017': (INVALID_ORDER, TRADE_ERROR),
        '176002': (INVALID_ORDER, TRADE_ERROR),
        '176003': (INVALID_ORDER, TRADE_ERROR),
        '176004': (INVALID_ORDER, TRADE_ERROR),
        '176005': (INVALID_ORDER, TRADE_ERROR),
        '176006': (INVALID_ORDER, TRADE_ERROR),
        '176007': (INVALID_ORDER, TRADE_ERROR),
        '176008': (INVALID_ORDER, TRADE_ERROR),
        '176009': (INVALID_ORDER, TRADE_ERROR),
        '176010': (INVALID_ORDER, TRADE_ERROR),
        '176011': (INVALID_ORDER, TRADE_ERROR),
        '176012': (INVALID_ORDER, TRADE_ERROR),
        '176013': (INVALID_ORDER, TRADE_ERROR),
        '176014': (INVALID_ORDER, TRADE_ERROR),
        '176015': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '176016': (INVALID_ORDER, TRADE_ERROR),
        '176017': (INVALID_ORDER, TRADE_ERROR),
        '176018': (INVALID_ORDER, TRADE_ERROR),
        '176019': (INVALID_ORDER, TRADE_ERROR),
        '176020': (INVALID_ORDER, TRADE_ERROR),
        '176021': (INVALID_ORDER, TRADE_ERROR),
        '176022': (INVALID_ORDER, TRADE_ERROR),
        '176023': (INVALID_ORDER, TRADE_ERROR),
        '176024': (INVALID_ORDER, TRADE_ERROR),
        '176025': (INVALID_ORDER, TRADE_ERROR),
        '176026': (INVALID_ORDER, TRADE_ERROR),
        '176027': (INVALID_ORDER, TRADE_ERROR),
        '176028': (INVALID_ORDER, TRADE_ERROR),
        '176029': (INVALID_ORDER, TRADE_ERROR),
        '176030': (INVALID_ORDER, TRADE_ERROR),
        '176031': (INVALID_ORDER, TRADE_ERROR),
        '176034': (INVALID_ORDER, TRADE_ERROR),
        '176035': (PERMISSION_DENIED, GENERAL_ERROR),
        '176036': (PERMISSION_DENIED, GENERAL_ERROR),
        '176037': (PERMISSION_DENIED, GENERAL_ERROR),
        '176038': (INVALID_ORDER, TRADE_ERROR),
        '176039': (INVALID_ORDER, TRADE_ERROR),
        '176040': (INVALID_ORDER, TRADE_ERROR),
        '181000': (INVALID_ORDER, TRADE_ERROR),
        '181001': (INVALID_ORDER, TRADE_ERROR),
        '181002': (INVALID_ORDER, TRADE_ERROR),
        '181003': (INVALID_ORDER, TRADE_ERROR),
        '181004': (INVALID_ORDER, TRADE_ERROR),
        '181017': (INVALID_ORDER, TRADE_ERROR),
        '182000': (INVALID_ORDER, TRADE_ERROR),
        '20001': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '20003': (INVALID_ORDER, TRADE_ERROR),
        '20004': (INVALID_ORDER, TRADE_ERROR),
        '20005': (INVALID_ORDER, TRADE_ERROR),
        '20006': (INVALID_ORDER, TRADE_ERROR),
        '20007': (INVALID_ORDER, TRADE_ERROR),
        '20008': (INVALID_ORDER, TRADE_ERROR),
        '20009': (INVALID_ORDER, TRADE_ERROR),
        '20010': (INVALID_ORDER, TRADE_ERROR),
        '20011': (INVALID_ORDER, TRADE_ERROR),
        '20012': (INVALID_ORDER, TRADE_ERROR),
        '20013': (INVALID_ORDER, TRADE_ERROR),
        '20014': (INVALID_ORDER, TRADE_ERROR),
        '20015': (INVALID_ORDER, TRADE_ERROR),
        '20016': (INVALID_ORDER, TRADE_ERROR),
        '20017': (INVALID_ORDER, TRADE_ERROR),
        '20018': (INVALID_ORDER, TRADE_ERROR),
        '20019': (INVALID_ORDER, TRADE_ERROR),
        '20020': (INVALID_ORDER, TRADE_ERROR),
        '20021': (INVALID_ORDER, TRADE_ERROR),
        '20022': (INVALID_ORDER, TRADE_ERROR),
        '20023': (INVALID_ORDER, TRADE_ERROR),
        '20031': (INVALID_ORDER, TRADE_ERROR),
        '20070': (INVALID_ORDER, TRADE_ERROR),
        '20071': (INVALID_ORDER, TRADE_ERROR),
        '20084': (INVALID_ORDER, TRADE_ERROR),
        '30001': (INVALID_ORDER, TRADE_ERROR),
        '30003': (INVALID_ORDER, TRADE_ERROR),
        '30004': (INVALID_ORDER, TRADE_ERROR),
        '30005': (INVALID_ORDER, TRADE_ERROR),
        '30007': (INVALID_ORDER, TRADE_ERROR),
        '30008': (INVALID_ORDER, TRADE_ERROR),
        '30010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '30011': (PERMISSION_DENIED, GENERAL_ERROR),
        '30012': (PERMISSION_DENIED, GENERAL_ERROR),
        '30013': (PERMISSION_DENIED, GENERAL_ERROR),
        '30014': (INVALID_ORDER, TRADE_ERROR),
        '30015': (INVALID_ORDER, TRADE_ERROR),
        '30017': (INVALID_ORDER, TRADE_ERROR),
        '30018': (INVALID_ORDER, TRADE_ERROR),
        '30019': (INVALID_ORDER, TRADE_ERROR),
        '30020': (INVALID_ORDER, TRADE_ERROR),
        '30021': (INVALID_ORDER, TRADE_ERROR),
        '30022': (INVALID_ORDER, TRADE_ERROR),
        '30023': (INVALID_ORDER, TRADE_ERROR),
        '30024': (INVALID_ORDER, TRADE_ERROR),
        '30025': (INVALID_ORDER, TRADE_ERROR),
        '30026': (INVALID_ORDER, TRADE_ERROR),
        '30027': (INVALID_ORDER, TRADE_ERROR),
        '30028': (INVALID_ORDER, TRADE_ERROR),
        '30029': (INVALID_ORDER, TRADE_ERROR),
        '30030': (INVALID_ORDER, TRADE_ERROR),
        '30031': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '30032': (INVALID_ORDER, TRADE_ERROR),
        '30034': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '30037': (INVALID_ORDER, TRADE_ERROR),
        '30042': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '30043': (INVALID_ORDER, TRADE_ERROR),
        '30044': (INVALID_ORDER, TRADE_ERROR),
        '30045': (INVALID_ORDER, TRADE_ERROR),
        '30049': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '30067': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '30074': (INVALID_ORDER, TRADE_ERROR),
        '30075': (INVALID_ORDER, TRADE_ERROR),
        '30084': (INVALID_ORDER, TRADE_ERROR),
        '3100116': (INVALID_ORDER, TRADE_ERROR),
        '3100198': (INVALID_ORDER, TRADE_ERROR),
        '3200300': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '33004': (AUTHENTICATION, GENERAL_ERROR),
        '34036': (INVALID_ORDER, TRADE_ERROR),
        '35015': (INVALID_ORDER, TRADE_ERROR),
        '7001': (INVALID_ORDER, TRADE_ERROR),
},
}

class BybitSpotSdk(Base):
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
        # Opt-in: correct signed timestamps against Bybit's server clock to
        # avoid retCode 10002 on a drifting machine. Off = original behavior.
        self.enable_time_sync = config.get('enable_time_sync', False)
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
            'get_open_orders': 11,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = BybitSpotApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        self.session_auth = BybitSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if not json or not isinstance(json, dict):
            return False
        if 'ret_code' in json and json['ret_code'] != 0:
            return False
        if 'result' not in json:
            return False
        result = json['result']
        if isinstance(result, list) and len(result) > 0:
            return True
        if isinstance(result, dict) and len(result) > 0:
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
#         elif func == 'place_order' or func =='batch_place_orders':
#             if "Order value exceeded lower limit" in str(error):
#                 return self.skip_message
#             if "Sell order price cannot be lower than" in str(error):
#                 return self.skip_message
#             if "Buy order price cannot be higher than" in str(error):
#                 return self.skip_message
#             if "Insufficient balance" in str(error):
#                 return self.skip_message
#             if "Low available balance" in str(error):
#                 return self.skip_message
#             if "Order quantity exceeded lower limit" in str(error):
#                 return self.skip_message
#             if "Amount less than minAmount" in str(error):
#                 return self.skip_message
#             if "max available is less amount" in str(error):
#                 return self.skip_message
#         elif func=='cancel_order':
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#             if "Request parameter error" in str(error):
#                 return self.skip_message
#             if "Order is already canceled" in str(error):
#                 return self.skip_message
#         elif func=='cancel_orders':
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#             if "Request parameter error" in str(error):
#                 return self.skip_message
#             if "Order is already canceled" in str(error):
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, (self.error_waiting+10)*2))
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
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            orderbook = response['result']
            if not orderbook['b'] or not orderbook['a']:
                return 0, 0
            
            bid = float(orderbook['b'][0][0])
            ask = float(orderbook['a'][0][0])
            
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
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['result']['b']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['result']['a']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                'symbol': symbol,
                'interval': timeframe,
                'from': int(start_time),
                'to': int(end_time),
                'limit': limit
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
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['from'] = start_ms // 1000
            if end_ms:
                params['to'] = end_ms // 1000

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('result', {}).get('list', [])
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
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        try:
            params = {
                'category':'spot',
                'symbol': symbol,
                'orderType': order_type.capitalize(),
                'side': side.capitalize(),
                'qty': common.float_to_str(size),
                'timeInForce': force.upper(),
                'orderLinkId': client_oid
            }
            
            if order_type.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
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
            params = {}
            if symbol:
                params['symbol'] = symbol
            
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
                'symbol': symbol,
                'startTime': start_time,
                'endTime': end_time,
                'limit': limit
            }
            
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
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
                    if bid == '' or ask == '':
                        return 0
                    if float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)
        
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            orderbook = response['result']
            if not orderbook['b'] or not orderbook['a']:
                return 0
            
            bid = float(orderbook['b'][0][0])
            ask = float(orderbook['a'][0][0])
            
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

            # Unwrap Bybit's `{'retCode': 0, 'result': {'list': [...]}}` envelope
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('result', 'list')])

            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Handle common field variations
                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp', trade.get('ts', trade.get('T', 0)))))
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

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        try:
            params = {
                'category':'spot',
                'symbol': symbol
            }
            if order_id:
                params['orderId'] = order_id
            if client_oid:
                params['orderLinkId'] = client_oid
                
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_id=[], client_oid=[]):
        try:
            if len(order_id) > 0:
                order_list = [{"symbol": symbol, "orderId": str(id)} for id in order_id]
            elif len(client_oid) > 0:
                order_list = [{"symbol": symbol, "orderLinkId": str(id)} for id in client_oid]
            else:
                raise Exception("Null Id and Oid")
            params={
                'category':'spot',
                "request": order_list
            }
            response = self.session_auth.cancel_batch_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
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
            response = self.session_unauth.get_instruments()
            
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
            lot_filter = info['lotSizeFilter']
            price_filter = info['priceFilter']
            return {
                    'mintradeAmount': float(lot_filter['minOrderAmt']),
                    'mintradingQty': float(lot_filter['minOrderQty']),
                    'minStepQty': float(lot_filter['basePrecision']),
                    'minStepPrice': float(price_filter['tickSize']),
                    'qtyPrecision': common.get_precision_float(lot_filter['basePrecision']),
                    'pricePrecision':common.get_precision_float(price_filter['tickSize'])
            }
           
            
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['result']['list']:
                    config[info['symbol']] = _process_symbol_info(info)
            else:
                for info in symbol_details['result']['list']:
                    if info['symbol'] == symbol:
                        config[info['symbol']] =_process_symbol_info(info)
                        return config
        return config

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
        tickers = self.get_tickers()
        prices = {}
        
        if not self.is_success(tickers) or not self.is_success(balances):
            return total, usdt, assets
        for item in tickers['result']['list']:
            prices[item['symbol']] = float(item['lastPrice'])
                
      
        for account in balances['result']['list']:
            for coin in account['coin']:
                if coin['coin'] in skip_token:
                    continue
                balance = float(coin['walletBalance'])
                if balance ==0:
                    continue
                
                locked = float(coin['locked'])
                
                
                free = balance-locked

                if coin['coin'] == 'USDT':
                    total += balance
                    usdt = balance
                else:
                    symbol = f"{coin['coin']}USDT"
                    price = prices.get(symbol,0)
                    amount = price * balance
                    assets[coin['coin']] = [amount,free,locked]
                    total += amount
                        
        return total, usdt, assets
        
    def get_my_trades(self, symbol,start_time,end_time,cursor=None,limit=100):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
            params = {
                'limit': limit,
                'category': 'spot',
                'startTime' : start_time,
                'endTime' : end_time,
            }

            if symbol:
                params['symbol'] = symbol
            if cursor:
                params['cursor'] = cursor
            response = self.session_auth.get_execution_trade(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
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

        Bybit wraps tickers in ``{"result": {"list": [...]}}``; the shared
        ``unwrap_tickers_response`` handles this envelope.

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
            params = {
                'accountType': 'UNIFIED',
            }
        
            response = self.session_auth.get_wallet_balance(params)
            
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
            
            for account in response['result']['list'][0]['coin']:
                
                if account['coin'] == token:
                    wallet_balance = float(account['walletBalance'])
                    available = wallet_balance- float(account['locked'])
                    result = (wallet_balance, available)
                    
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        {'balance': wallet_balance, 'available': available},
                        9999
                    )
                    return result
            
            return 0, 0
            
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
            params = {'symbol': symbol}
            
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['orderLinkId'] = client_oid
            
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
        try:
            for order in order_list:
                order['symbol'] = symbol
            params={
                'request': order_list,
                'category': 'spot'
            }
            response = self.session_auth.batch_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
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
            for single_order in all_orders['result']['list']:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price += 1
                    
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
            for single_order in all_orders['result']['list']:
                if single_order['symbol'] != symbol:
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
        if not all_orders:
            all_orders = self.get_open_orders(symbol)
            
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
            
        orders_id= [] 
        count_same_price = 0
        for single_order in all_orders['result']['list']:
            if single_order['symbol'] != symbol:
                continue
            if single_order['side'].upper() != side.upper():
                continue
            order_link_id = single_order.get('orderLinkId', '')
            if  skip_text_id !=  None:
                if  skip_text_id in str(order_link_id):
                    continue
            if float(single_order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
     
            orders_id.append(single_order['orderId'])
                    
        if orders_id:
            if len(orders_id)>1:
                cancel_status = self.error_message
                while cancel_status == self.error_message:
                    cancel_status = self.cancel_orders(symbol, orders_id[:5])
                    sleep(1)
            else:
                self.cancel_order(symbol, orders_id[0])

    def transfer_currency(self, currency, fromType, toType, amount):
        """Transfer assets between Bybit account wallets (SPOT, CONTRACT,
        UNIFIED, etc.). Uses the v5 inter-transfer endpoint with JSON-body
        signing. fromType/toType are Bybit account-type strings — callers
        may pass 'CONTRACT'/'SPOT'/'UNIFIED' directly; the SDK does not
        remap them since Bybit's accepted values differ from other exchanges.
        A unique transferId is generated per call to satisfy the idempotency
        requirement.

        Note: is_success() checks the legacy ``ret_code`` key, but v5 asset
        endpoints return ``retCode`` (camelCase). Check both so a successful
        transfer is never misidentified as a failure."""
        try:
            params = {
                'transferId': str(uuid.uuid4()),
                'coin': currency,
                'fromAccountType': fromType,
                'toAccountType': toType,
                'amount': common.float_to_str(amount),
            }
            response = self.session_auth.inter_transfer(params)
            if self.is_success(response) or response.get('retCode') == 0:
                return response
            raise Exception(response)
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

    # ── Custom handle_error override test ─────────────────────────────────────
    # Signature: (func, error, params=None, *args, **kwargs)
    def my_handle_error(func, error, params=None, *args, **kwargs):
        print(f"  [CUSTOM] func={func!r}  error={error}  params={params}")
        if func == 'get_price':
            return 0
        if func == 'get_bid_ask':
            return 0, 0
        if func == 'get_balance':
            return 1110, 110
        return "error"   # SDK error sentinel

    spot_client = BybitSpotSdk({
        'api_key':  'FAKE_KEY',
        'secret':   'FAKE_SECRET',
        'debug':    True,                    # skip random sleep on error
        # 'handle_error': my_handle_error,     # ← inject custom handler
    })

    print("=== Testing handle_error override ===\n")

    print("[get_price]      →", spot_client.get_price("BTCUSDT"))
    print("[get_bid_ask]    →", spot_client.get_bid_ask("BTCUSDT"))
    print("[get_balance]    →", spot_client.get_balance("USDT"))
    print("[place_order]    →", spot_client.place_order("BTCUSDT", 0.001, 50000, "BUY"))
    print("[get_open_orders]→", spot_client.get_open_orders("BTCUSDT"))
    print("[get_order]      →", spot_client.get_order("BTCUSDT", order_id="123"))


    print("\n=== Done ===")

BybitSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
