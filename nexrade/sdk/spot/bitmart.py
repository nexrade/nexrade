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
from nexrade.api.bitmart import BitmartSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 1, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240,
    '1d': 1440, '1w': 10080, '1M': 43200,
}


def normalize_bitmart_array(item: Any) -> dict:
    """Bitmart returns each ticker as a positional 13-element array.

    Layout (from ``/spot/v1/symbols/ticker``, live-verified):
      [SYMBOL, LAST, BASE_VOL_24H, QUOTE_VOL_24H, OPEN_24H, HIGH_24H,
       LOW_24H, CHANGE_24H, BID_PRICE, BID_SIZE, ASK_PRICE, ASK_SIZE, TS]

    We rebuild a dict and let :func:`normalize_ticker_record` do the final
    mapping to the unified schema.
    """
    if not isinstance(item, list) or len(item) < 12:
        return {}
    return {
        'symbol':             item[0],
        'lastPrice':          item[1],
        'volume':             item[2] if len(item) > 2 else 0,
        'quoteVolume':        item[3] if len(item) > 3 else 0,
        'openPrice':          item[4] if len(item) > 4 else 0,
        'highPrice':          item[5] if len(item) > 5 else 0,
        'lowPrice':           item[6] if len(item) > 6 else 0,
        'priceChangePercent': item[7] if len(item) > 7 else 0,
        'bidPrice':           item[8] if len(item) > 8 else 0,
        'askPrice':           item[10] if len(item) > 10 else 0,
        'timestamp':          item[12] if len(item) > 12 else 0,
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
        ' size * price >= 5': (INVALID_PRICE, TRADE_ERROR),
        'balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'minimum amount': (INVALID_COST, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # derived labels:
        '30001': (AUTHENTICATION, GENERAL_ERROR),
        '30002': (AUTHENTICATION, GENERAL_ERROR),
        '30003': (AUTHENTICATION, GENERAL_ERROR),
        '30004': (AUTHENTICATION, GENERAL_ERROR),
        '30005': (AUTHENTICATION, GENERAL_ERROR),
        '30006': (AUTHENTICATION, GENERAL_ERROR),
        '30007': (AUTHENTICATION, GENERAL_ERROR),
        '30008': (AUTHENTICATION, GENERAL_ERROR),
        '30010': (PERMISSION_DENIED, GENERAL_ERROR),
        '30011': (AUTHENTICATION, GENERAL_ERROR),
        '30012': (AUTHENTICATION, GENERAL_ERROR),
        '30018': (INVALID_ORDER, TRADE_ERROR),
        '30019': (PERMISSION_DENIED, GENERAL_ERROR),
        '60000': (INVALID_ORDER, TRADE_ERROR),
        '60001': (INVALID_ORDER, TRADE_ERROR),
        '60002': (INVALID_ORDER, TRADE_ERROR),
        '60008': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '60020': (PERMISSION_DENIED, GENERAL_ERROR),
        '60021': (PERMISSION_DENIED, GENERAL_ERROR),
        '60022': (PERMISSION_DENIED, GENERAL_ERROR),
        '60026': (PERMISSION_DENIED, GENERAL_ERROR),
        '60027': (PERMISSION_DENIED, GENERAL_ERROR),
        '60028': (AUTHENTICATION, GENERAL_ERROR),
        '60029': (AUTHENTICATION, GENERAL_ERROR),
        '60030': (INVALID_ORDER, TRADE_ERROR),
        '60031': (INVALID_ORDER, TRADE_ERROR),
        '61001': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '61003': (INVALID_ORDER, TRADE_ERROR),
        '61004': (INVALID_ORDER, TRADE_ERROR),
        '61005': (INVALID_ORDER, TRADE_ERROR),
        '61006': (NOT_SUPPORTED, GENERAL_ERROR),
        '70001': (INVALID_ORDER, TRADE_ERROR),
        '70002': (BAD_SYMBOL, GENERAL_ERROR),
        '71001': (INVALID_ORDER, TRADE_ERROR),
        '71002': (INVALID_ORDER, TRADE_ERROR),
        '71003': (INVALID_ORDER, TRADE_ERROR),
        '71004': (INVALID_ORDER, TRADE_ERROR),
        '71005': (INVALID_ORDER, TRADE_ERROR),
        '50000': (INVALID_ORDER, TRADE_ERROR),
        '50001': (BAD_SYMBOL, GENERAL_ERROR),
        '50002': (INVALID_ORDER, TRADE_ERROR),
        '50003': (INVALID_ORDER, TRADE_ERROR),
        '50004': (INVALID_ORDER, TRADE_ERROR),
        '50005': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '50006': (INVALID_ORDER, TRADE_ERROR),
        '50007': (INVALID_ORDER, TRADE_ERROR),
        '50008': (INVALID_ORDER, TRADE_ERROR),
        '50009': (INVALID_ORDER, TRADE_ERROR),
        '50010': (INVALID_ORDER, TRADE_ERROR),
        '50011': (INVALID_ORDER, TRADE_ERROR),
        '50012': (INVALID_ORDER, TRADE_ERROR),
        '50013': (INVALID_ORDER, TRADE_ERROR),
        '50014': (INVALID_ORDER, TRADE_ERROR),
        '50015': (INVALID_ORDER, TRADE_ERROR),
        '50016': (INVALID_ORDER, TRADE_ERROR),
        '50017': (INVALID_ORDER, TRADE_ERROR),
        '50018': (INVALID_ORDER, TRADE_ERROR),
        '50020': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '50021': (INVALID_ORDER, TRADE_ERROR),
        '50023': (BAD_SYMBOL, GENERAL_ERROR),
        '50024': (INVALID_ORDER, TRADE_ERROR),
        '50025': (INVALID_ORDER, TRADE_ERROR),
        '50026': (INVALID_ORDER, TRADE_ERROR),
        '50027': (INVALID_ORDER, TRADE_ERROR),
        '50028': (INVALID_ORDER, TRADE_ERROR),
        '50029': (INVALID_ORDER, TRADE_ERROR),
        '50030': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '50031': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '50032': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '50033': (INVALID_ORDER, TRADE_ERROR),
        '50034': (INVALID_ORDER, TRADE_ERROR),
        '50035': (INVALID_ORDER, TRADE_ERROR),
        '50037': (INVALID_ORDER, TRADE_ERROR),
        '50038': (INVALID_ORDER, TRADE_ERROR),
        '50039': (INVALID_ORDER, TRADE_ERROR),
        '50040': (BAD_SYMBOL, GENERAL_ERROR),
        '50042': (INVALID_ORDER, TRADE_ERROR),
        '51000': (BAD_SYMBOL, GENERAL_ERROR),
        '51004': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '51005': (INVALID_ORDER, TRADE_ERROR),
        '51006': (INVALID_ORDER, TRADE_ERROR),
        '51007': (INVALID_ORDER, TRADE_ERROR),
        '51009': (INVALID_ORDER, TRADE_ERROR),
        '51010': (INVALID_ORDER, TRADE_ERROR),
        '51011': (INVALID_ORDER, TRADE_ERROR),
        '51012': (INVALID_ORDER, TRADE_ERROR),
        '51013': (INVALID_ORDER, TRADE_ERROR),
        '51014': (INVALID_ORDER, TRADE_ERROR),
        '51015': (INVALID_ORDER, TRADE_ERROR),
        '52000': (INVALID_ORDER, TRADE_ERROR),
        '52001': (INVALID_ORDER, TRADE_ERROR),
        '52002': (INVALID_ORDER, TRADE_ERROR),
        '52003': (INVALID_ORDER, TRADE_ERROR),
        '52004': (INVALID_ORDER, TRADE_ERROR),
        '53000': (AUTHENTICATION, GENERAL_ERROR),
        '53001': (AUTHENTICATION, GENERAL_ERROR),
        '53002': (PERMISSION_DENIED, GENERAL_ERROR),
        '53003': (PERMISSION_DENIED, GENERAL_ERROR),
        '53005': (PERMISSION_DENIED, GENERAL_ERROR),
        '53006': (PERMISSION_DENIED, GENERAL_ERROR),
        '53007': (PERMISSION_DENIED, GENERAL_ERROR),
        '53008': (PERMISSION_DENIED, GENERAL_ERROR),
        '53009': (PERMISSION_DENIED, GENERAL_ERROR),
        '53010': (PERMISSION_DENIED, GENERAL_ERROR),
        '57001': (INVALID_ORDER, TRADE_ERROR),
        '58001': (INVALID_ORDER, TRADE_ERROR),
        '59005': (PERMISSION_DENIED, GENERAL_ERROR),
        '59010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '40006': (PERMISSION_DENIED, GENERAL_ERROR),
        '40007': (INVALID_ORDER, TRADE_ERROR),
        '40009': (INVALID_ORDER, TRADE_ERROR),
        '40010': (INVALID_ORDER, TRADE_ERROR),
        '40011': (INVALID_ORDER, TRADE_ERROR),
        '40014': (BAD_SYMBOL, GENERAL_ERROR),
        '40015': (BAD_SYMBOL, GENERAL_ERROR),
        '40016': (INVALID_ORDER, TRADE_ERROR),
        '40017': (INVALID_ORDER, TRADE_ERROR),
        '40018': (INVALID_ORDER, TRADE_ERROR),
        '40020': (INVALID_ORDER, TRADE_ERROR),
        '40027': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '40028': (PERMISSION_DENIED, GENERAL_ERROR),
        '40029': (INVALID_ORDER, TRADE_ERROR),
        '40030': (INVALID_ORDER, TRADE_ERROR),
        '40031': (INVALID_ORDER, TRADE_ERROR),
        '40032': (INVALID_ORDER, TRADE_ERROR),
        '40033': (INVALID_ORDER, TRADE_ERROR),
        '40034': (BAD_SYMBOL, GENERAL_ERROR),
        '40035': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '40036': (INVALID_ORDER, TRADE_ERROR),
        '40037': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '40038': (INVALID_ORDER, TRADE_ERROR),
        '40039': (INVALID_ORDER, TRADE_ERROR),
        '40040': (INVALID_ORDER, TRADE_ERROR),
        '40041': (INVALID_ORDER, TRADE_ERROR),
        '40042': (INVALID_ORDER, TRADE_ERROR),
        '40043': (INVALID_ORDER, TRADE_ERROR),
        '40044': (INVALID_ORDER, TRADE_ERROR),
        '40045': (INVALID_ORDER, TRADE_ERROR),
        '40046': (PERMISSION_DENIED, GENERAL_ERROR),
        '40047': (PERMISSION_DENIED, GENERAL_ERROR),
        '40048': (INVALID_ORDER, TRADE_ERROR),
        '40049': (INVALID_ORDER, TRADE_ERROR),
        '40050': (INVALID_ORDER, TRADE_ERROR),
        'You contract account available balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'you contract account available balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
},
}

class BitmartSpotSdk(Base):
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
        self.session_unauth = BitmartSpotApi("", "", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BitmartSpotApi(self.api_key, self.secret ,self.passphrase, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json_response):
        if not isinstance(json_response, dict):
            return False
        if 'code' not in json_response:
            return False
        return json_response['code'] == 1000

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
#             err = str(error).lower()
#             if "insufficient balance" in err:
#                 return self.skip_message
#             if "minimum amount" in err:
#                 return self.skip_message
#             if "balance not enough" in err:
#                 return self.skip_message
#             if " size * price >= 5" in err:
#                 return self.skip_message
#         elif func == 'get_my_trades':
#             return None
#         elif func == 'get_market_trades':
#             return None
#         elif func == 'get_klines':
#             return None
#         elif func == 'get_symbol_details':
#             return None
#         elif func == 'get_tickers':
#             return None
#         elif func == 'get_account_wallet':
#             return None
#         elif func == 'cancel_order':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#         elif func == 'get_order':
#             return None
#         elif func == 'get_open_orders':
#             return None
#         elif func == 'get_history_orders':
#             return None
#         if self.debug== False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(message)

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

            data = response['data']
            # V3 format: bids=[[price,amount],...], asks=[[price,amount],...]
            if not data.get('bids') or not data.get('asks'):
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
                'limit': limit  # V3 uses 'limit' param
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

            data = response.get('data', response)
            bids = [[float(b[0]), float(b[1])] for b in data.get('bids', [])]
            asks = [[float(a[0]), float(a[1])] for a in data.get('asks', [])]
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
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '':
                        return 0
                    if float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)

        try:
            orderbook = self.get_orderbook(symbol, 5)
            if orderbook == self.error_message:
                return 0

            data = orderbook['data']
            # V3 format: bids=[[price,amount],...], asks=[[price,amount],...]
            if not data.get('asks') or not data.get('bids'):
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
            # Unwrap Bitmart's `{'data': [[symbol, ts, price, size, side], ...]}` envelope.
            # Bitmart returns trades as positional lists, not dicts — convert each.
            data = response.get('data', []) if isinstance(response, dict) else []
            normalized = []
            for entry in data:
                try:
                    if isinstance(entry, (list, tuple)) and len(entry) >= 5:
                        # [symbol, timestamp_ms, price, size, side]
                        # Bitmart's `side` is the taker side — a 'sell' trade
                        # means the taker sold, so the maker is a buyer
                        # (is_buyer_maker=True).
                        sym, ts, price, size, side = entry[:5]
                        normalized.append({
                            'price': float(price),
                            'quantity': float(size),
                            'timestamp': int(ts),
                            'is_buyer_maker': str(side).lower() in ('sell', 's'),
                        })
                    elif isinstance(entry, dict):
                        # Defensive: some endpoints may return dicts.
                        price = float(entry.get('price', entry.get('p', 0)))
                        quantity = float(entry.get('qty', entry.get('quantity', entry.get('size', entry.get('amount', 0)))))
                        timestamp = int(entry.get('time', entry.get('timestamp', entry.get('ts', 0))))
                        is_buyer_maker = self.parse_buyer_maker(entry)
                        normalized.append({
                            'price': price,
                            'quantity': quantity,
                            'timestamp': timestamp,
                            'is_buyer_maker': is_buyer_maker,
                        })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time=None, end_time=None, limit=200):
        """Get kline/candlestick data.
        V3 API - uses /spot/quotation/v3/klines (history) or /spot/quotation/v3/lite-klines (latest)
        Params:
            symbol: trading pair (e.g. 'BTCUSDT')
            timeframe: step in minutes [1,5,15,30,60,120,240,1440,10080,43200]
            start_time: timestamp in seconds (maps to 'after' param)
            end_time: timestamp in seconds (maps to 'before' param)
            limit: max 200, default 200
        Response: data=[[t,o,h,l,c,v,qv],...]
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'step': timeframe,
                'limit': limit
            }
            if start_time and end_time:
                # History klines: use 'after' and 'before' (timestamps in seconds)
                params['after'] = int(start_time)
                params['before'] = int(end_time)
                response = self.session_unauth.fetch_history_klines(params)
            else:
                # Latest klines: no time range needed
                response = self.session_unauth.fetch_ohlcv(params)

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

            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {
                'symbol': re_symbol,
                'step': native_tf,
                'limit': limit,
            }
            if start_ms and end_ms:
                params['after'] = start_ms // 1000
                params['before'] = end_ms // 1000
                response = self.session_unauth.fetch_history_klines(params)
            else:
                response = self.session_unauth.fetch_ohlcv(params)

            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('timestamp', c.get('t', 0)))
                    o = float(c.get('open', c.get('o', 0)))
                    h = float(c.get('high', c.get('h', 0)))
                    l = float(c.get('low', c.get('l', 0)))
                    cl = float(c.get('close', c.get('c', 0)))
                    v = float(c.get('volume', c.get('v', 0)))
                    qv = float(c.get('quote_volume', c.get('qv', 0)))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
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
            response = self.session_unauth.get_symbol_details()
            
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
            
    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "side": side.lower(),
                "type": order_type,
                "size": common.float_to_str(size),
                "price": common.float_to_str(price)
            }
            
            if client_oid:
                params['client_order_id'] = client_oid
                
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_my_trades(self, symbol=None,start_time=None,end_time=None, limit=200, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        try:
            params = {
                'limit': limit,
                'orderMode': 'spot'
            }
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)  
            if start_time and end_time:
                params['startTime'] = start_time
                params['endTime'] = end_time
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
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
            response = self.get_account_wallet()
            if not self.is_success(response):
                raise Exception(response)
                
            # Fixed: Check correct data structure for balance response
            wallet_data = response['data'].get('wallet', [])
            for balance in wallet_data:
                if balance['id'] == token:
                    available = float(balance['available'])
                    total = available + float(balance['frozen'])
                    
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        {'balance': total, 'available': available},
                        9999
                    )
                    return total, available
                    
            return 0, 0
            
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "order_id": str(order_id)
            }
            
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        try:
            re_symbol = self.reformat_symbol(symbol)
            if len(order_ids) > 0:
                params = {'symbol': re_symbol, 'orderIds': order_ids}
            elif len(client_oids) > 0:
                params = {'symbol': re_symbol, 'clientOrderIds': client_oids}
            else:
                raise Exception("No order IDs provided")
            response = self.session_auth.batch_cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0 and (order_id or client_oid):
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "order_id": order_id
            }
            if client_oid:
                params['client_order_id'] = client_oid
                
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
                'orderMode':'spot',
                'limit':200
            }
         
            
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['symbol'] = re_symbol
                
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
                "limit": limit,
                "orderMode": "spot"
            }
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            if start_time:
                params['startTime'] = start_time
            if end_time:
                params['endTime'] = end_time

            response = self.session_auth.fetch_order_history_v4(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        """Place batch orders using V4 native batch API (up to 10 orders per call).
        Args:
            symbol: trading pair (e.g. 'BTCUSDT')
            order_list: list of dicts with keys: size, price, side, type(optional), client_oid(optional)
            batch_mode: 'batch' to use native V4 batch, 'single' to place one by one
        """
        try:
  
            response = self.session_auth.batch_orders(order_list)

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
            all_orders = self.get_open_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            # Fixed: Access orders data correctly
            orders = all_orders.get('data', [])
            for order in orders:
                if order['symbol'] not in [symbol, re_symbol]:
                    continue
                if float(order['price']) == float(ask_price):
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
            # Fixed: Access orders data correctly
            orders = all_orders.get('data', [])
            for order in orders:
                if order['symbol'] not in [symbol, re_symbol]:
                    continue
                if float(order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, open_orders={}):
        if not open_orders:
            open_orders = self.get_open_orders()
            
        if not self.is_success(open_orders):
            sleep(0.5)
            return self.skip_message
            
        # Fixed: Access orders data correctly
        orders = open_orders.get('data', [])
        re_symbol = self.reformat_symbol(symbol)
        orders_id=[]
        count_same_price = 0
         
        for order in orders:
            if order['symbol']  not in [symbol, re_symbol]:
                continue
            if order['side'].lower() != side.lower():
                continue
            if  skip_text_id !=  None:
                if  skip_text_id in str(order['clientOrderId']):
                    continue
            if float(order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            orders_id.append(order['orderId'])
         
        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

    def total_assets(self, skip_token=[]):
        """
        Calculate total assets value in USDT across all tokens
        Args:
            skip_token (list): List of tokens to exclude from calculation
        Returns:
            tuple: (total_value, usdt_balance, assets_dict)
        """
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        
        if self.is_success(tickers):
            # tickers['data'] is a flat list of arrays:
            # [symbol, last, vol_base, vol_quote, open, high, low, change,
            #  bid_px(8), bid_qty(9), ask_px(10), ask_qty(11), timestamp]
            for row in tickers.get('data', []):
                if not row:
                    continue
                sym = row[0]
                if sym.endswith('_USDT'):
                    base_token = sym.replace('_USDT', '')
                    prices[base_token] = float(row[1])  # index 1 = last price
                    
        if self.is_success(balances):
            # Fixed: Access balance data correctly
            wallet_data = balances.get('data', {}).get('wallet', [])
            for balance in wallet_data:
                currency = balance['id']  # Fixed: Use 'id' instead of 'currency'
                if currency in skip_token:
                    continue

                free = float(balance['available'])
                locked = float(balance['frozen'])
                balance_total = free + locked

                if currency == 'USDT':
                    total += balance_total
                    usdt = free
                else:
                    if balance_total > 0:
                        price = prices.get(currency, self.get_price(f"{currency}USDT"))
                        if price:
                            asset_value = balance_total * price
                            assets[currency] = [asset_value, free, locked]
                            total += asset_value
                            
        # Fixed: Return statement moved outside the loop
        return total, usdt, assets
            
    def reformat_symbol(self, symbol):
        """
        Reformats trading pair symbol to match exchange format
        Args:
            symbol (str): Trading pair symbol (e.g. 'BTCUSDT')
        Returns:
            str: Reformatted symbol (e.g. 'BTC_USDT')
        """
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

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

        Bitmart returns each ticker as a 13-element positional array (see
        ``normalize_bitmart_array``). We convert each row to a dict before
        delegating to the shared normalize helper.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for item in records:
                if isinstance(item, list):
                    rec = self.normalize_ticker_record(normalize_bitmart_array(item))
                else:
                    rec = self.normalize_ticker_record(item)
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []


    def get_precision(self, symbol=None, delay=999):
        """
        Get precision information for symbols
        """
        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            # ticker row: [symbol, last, vol_base, vol_quote, open, high, low, change,
            #               bid_px(8), bid_qty(9), ask_px(10), ask_qty(11), timestamp]
            ticker = symbol_lookup.get(info['symbol'].replace("_", ""), [])
            min_qty = 0

            if ticker:
                try:
                    bid_price = float(ticker[8]) if len(ticker) > 8 else 0
                    min_buy = float(info.get('min_buy_amount', 5))
                    if bid_price > 0:
                        min_qty = (min_buy + 0.1) / bid_price
                        min_qty = common.update_precision(
                            min_qty,
                            common.get_precision_float(info['base_min_size'])
                        )
                except (IndexError, ZeroDivisionError, ValueError):
                    min_qty = 0

            if min_qty == 0:
                min_qty = float(info['base_min_size'])

            return {
                'mintradeAmount': float(info['min_buy_amount']),
                'mintradingQty': float(min_qty),
                'minStepQty': float(info['base_min_size']),
                'minStepPrice': float("{:0.0{}f}".format(.1**int(info['price_max_precision']), int(info['price_max_precision']))),
                'qtyPrecision': common.get_precision_float(info['base_min_size']),
                'pricePrecision': int(info['price_max_precision']),
                'allowTradingAPI': info.get('trade_status', '') == 'trading',
            }

        def create_symbol_lookup(tickers):
            """Create lookup dictionary for tickers.
            tickers['data'] is a flat list of arrays:
            [symbol, last, vol_base, vol_quote, open, high, low, change,
             bid_px, bid_qty, ask_px, ask_qty, timestamp]
            """
            return {row[0].replace('_', ''): row for row in tickers['data'] if row}
            
        # Get symbol details and tickers
        symbol_details = self.get_symbol_details(delay)
        if not self.is_success(symbol_details):
            return {}
            
        config = {}
        tickers = self.get_tickers(9999)
        symbol_lookup = {}
        
        if self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)
        
        if symbol is None:
            # Process all symbols
            for info in symbol_details['data']['symbols']:
                config[info['symbol'].replace("_", "")] = _process_symbol_info(info)
            return config
        else:
            # Process only the requested symbol
            for info in symbol_details['data']['symbols']:
                clear_symbol = info['symbol'].replace("_", "")
                if clear_symbol == symbol:
                    config[clear_symbol] = _process_symbol_info(info)
                    return config
            return {}  # Return empty dict if symbol not found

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

    def get_currencies(self, delay=-1):
        """Get currency list with deposit/withdraw status"""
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
    
    import json
    import orjson
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['BITMART_MAIN']
    spot_client =BitmartSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'passphrase': account_api['PASSPHRASE']
    })
    a= (spot_client.get_tickers())
    print (a)
    b= spot_client.get_precision("BTCUSDT")
    print (b)
    # print (spot.)
    # print (spot_client.get_currencies())
    raise
    symbol ='ETHUSDT'
    a=spot_client.get_precision(symbol)
    pricePrecision= (a[symbol]['pricePrecision'])
    g = spot_client.get_account_wallet()
    # g=spot_client.open_buy('ETHUSDT',0.0025,6,2400)
    # print (g)
    g= spot_client.get_open_orders()
    # print (g)
    c=spot_client.open_buy_skip_existing(symbol,0.005,pricePrecision,3900)
    # c=spot_client.open_sell_skip_existing(symbol,0.005,pricePrecision)
    print (c)
    raise

BitmartSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
