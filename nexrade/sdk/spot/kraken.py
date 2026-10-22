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
import re
import random
from nexrade.api.kraken.v0.spot import KrakenSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.utils import common

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 1, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '4h': 240,
    '1d': 1440, '1w': 10080, '15d': 21600,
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
        'Insufficient funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Invalid arguments': (OPERATION_FAILED, TRADE_ERROR),
        'invalid asset pair': (OPERATION_FAILED, TRADE_ERROR),
        'Unknown order': (ORDER_NOT_FOUND, TRADE_ERROR),
            # derived labels (skip on match):
        'EAPI:Invalid key': (AUTHENTICATION, GENERAL_ERROR),
        'EFunding:Invalid amount': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'EFunding:No funding method': (INVALID_ORDER, TRADE_ERROR),
        'EFunding:Unknown asset': (BAD_SYMBOL, GENERAL_ERROR),
        'EGeneral:Invalid arguments': (INVALID_ORDER, TRADE_ERROR),
        'EGeneral:Invalid arguments:price': (INVALID_ORDER, TRADE_ERROR),
        'EGeneral:Permission denied': (PERMISSION_DENIED, GENERAL_ERROR),
        'EOrder:Insufficient funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'EOrder:Invalid price:Invalid price argument': (INVALID_ORDER, TRADE_ERROR),
        'EOrder:Order minimum not met': (INVALID_ORDER, TRADE_ERROR),
        'EOrder:Unknown order': (INVALID_ORDER, TRADE_ERROR),
        'EQuery:Invalid asset pair': (BAD_SYMBOL, GENERAL_ERROR),
        'EQuery:Unknown asset': (BAD_SYMBOL, GENERAL_ERROR),
        'ESession:Invalid session': (AUTHENTICATION, GENERAL_ERROR),
        'ETrade:User Locked': (AUTHENTICATION, GENERAL_ERROR),
},
}

class KrakenSpotSdk(Base):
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
        self.enable_time_sync = config.get('enable_time_sync', False)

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
            'get_open_orders': 30,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.session_unauth = KrakenSpotApi(
            "", "", 
            self.timeout, 
            scraping=self.scraping,
            proxies=self.proxies,
            save_header=self.save_header,
            testnet=self.testnet,
            enable_time_sync=self.enable_time_sync
        )
        self.session_auth = KrakenSpotApi(
            self.api_key, 
            self.secret, 
            self.timeout, 
            proxies=self.proxies,
            save_header=self.save_header,
            testnet=self.testnet,
            enable_time_sync=self.enable_time_sync
        )
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if isinstance(json, dict):
            return 'error' in json and len(json['error']) == 0 and 'result' in json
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
#         elif func == 'get_balance':
#             return 0,0
#         elif func == 'get_klines':
#             err = str(error).lower()
#             if "invalid asset pair" in err:
#                 return self.skip_message
#         elif func == 'place_order':
#             if "Insufficient funds" in str(error):
#                 return self.skip_message
#             if "Invalid arguments" in str(error):
#                 return self.skip_message
#             if "Invalid nonce" in str(error):
#                 # Nonce collision is transient — sleep briefly then return
#                 # error_message so retry loops (open_buy/open_sell) re-fire
#                 # with a fresh monotonic nonce instead of silently skipping.
#                 sleep(0.25)
#                 return self.error_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             if "Invalid nonce" in str(error):
#                 sleep(0.25)
#                 return self.error_message
#             if "Unknown order" in str(error):
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message
    def reformat_symbol(self, symbol):

        if symbol==None:
            return ''
        # Anchor to end-of-string: plain str.replace corrupted ETHUSDT into
        # the invalid XETHZUSDT (substring match on ETHUSD).
        symbol = re.sub(r'BTCUSD$', 'XBTUSD', symbol)
        symbol = re.sub(r'ETHUSD$', 'XETHZUSD', symbol)
        return symbol
    
    # Kraken need two format
    def symbol_to_pair(self,symbol):
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"/\1", symbol)

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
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
            params = {'pair': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            first_key=list(response['result'].keys())[0]
            bid = float(response['result'][first_key].get('bids',[[0,0]])[0][0] if len(response['result'][first_key]['bids'])>0 else 0)
            ask = float(response['result'][first_key].get('asks',[[0,0]])[0][0] if len(response['result'][first_key]['asks'])>0 else 0)
            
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
        delay = delay if delay != -1 else self.delays[current_function]
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                
                # Validate cached values
                if bid == '' or ask == '':
                    return 0
                if float(bid) >= float(ask):
                    return 0
                    
                return float(ask) if is_ask else float(bid)
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'pair': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            first_key=list(response['result'].keys())[0]
            bid = float(response['result'][first_key].get('bids',[[0,0]])[0][0] if len(response['result'][first_key]['bids'])>0 else 0)
            ask = float(response['result'][first_key].get('asks',[[0,0]])[0][0] if len(response['result'][first_key]['asks'])>0 else 0)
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

    def get_orderbook(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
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
                'pair': re_symbol,
                'count': limit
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
                'pair': re_symbol,
                'count': limit
            }
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            pair_key = [k for k in response['result'] if k != 'error'][0]
            data = response['result'][pair_key]
            bids = sorted([[float(e[0]), float(e[1])] for e in data['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in data['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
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
                'pair': re_symbol,
                'count': limit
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
            # Kraken response shape:
            #   {'error': [...], 'result': {'XBTUSDT': [
            #       [price, volume, time, side, orderType, misc], ...
            #   ], 'last': '...'}}
            # Kraken uses `XBT` (not `BTC`) for Bitcoin in many endpoints.
            # Try the unified symbol first, then `XBTUSDT`, then the first
            # list-valued key as a fallback.
            raw_list = []
            result_node = response.get('result') if isinstance(response, dict) else None
            if isinstance(result_node, dict):
                for candidate in (symbol, 'XBTUSDT'):
                    v = result_node.get(candidate)
                    if isinstance(v, list):
                        raw_list = v
                        break
                if not raw_list:
                    for k, v in result_node.items():
                        if isinstance(v, list):
                            raw_list = v
                            break

            normalized = []
            for entry in raw_list:
                try:
                    if not isinstance(entry, (list, tuple)) or len(entry) < 4:
                        continue
                    # [price_str, volume_str, time_float, side_str, ...]
                    price_str, vol_str, time_val, side_str = entry[:4]
                    is_buyer_maker = str(side_str).lower() in ('s', 'sell')

                    # Kraken's `time` field is a float in seconds (Unix epoch).
                    ts_int = int(float(time_val))
                    if ts_int < 10**12:        # seconds
                        ts_int *= 1000

                    normalized.append({
                        'price': float(price_str),
                        'quantity': float(vol_str),
                        'timestamp': ts_int,
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid=None):
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'pair': re_symbol,
                'type': side.lower(),
                'ordertype': order_type,
                'volume': common.float_to_str(size),
                'timeinforce': force
            }
        
            if order_type == 'limit':
                params['price'] = common.float_to_str(price)
            
            if client_oid:
                params['cl_ord_id'] = client_oid
            # print (params)
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol,start_time,end_time,limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
      
        
        try:
            params = {'type': 'all', 'trades': True,'start':start_time,'end':end_time}
            response = self.session_auth.get_trade_history(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'pair': re_symbol,
                'interval': timeframe,
                'since': int(start_time)
            }

            response = self.session_unauth.get_ohlc(params)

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

            re_symbol = self.reformat_symbol(symbol)
            params = {
                'pair': re_symbol,
                'interval': native_tf,
            }
            if start_ms:
                params['since'] = start_ms // 1000

            response = self.session_unauth.get_ohlc(params)
            if not self.is_success(response):
                return self.error_message

            result = response.get('result', {})
            candles = []
            for k, v in result.items():
                if k == 'last':
                    continue
                if isinstance(v, list):
                    candles = v
                    break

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
                    # Unified kline: [ts, o, h, l, c, volume, quoteVolume, count].
                    # Kraken OHLC: [time, o, h, l, c, vwap, volume, count] —
                    # no native quote volume; approximate as vwap × volume.
                    float(c[6]) if len(c) > 6 else 0.0,
                    float(c[5]) * float(c[6]) if len(c) > 6 else 0.0,
                    int(c[7]) if len(c) > 7 else 0,
                ])
            normalized = sorted(normalized, key=lambda x: x[0])
            if limit and len(normalized) > limit:
                normalized = normalized[-limit:]
            return normalized
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            response = self.session_unauth.get_asset_pairs()
            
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
        delay = delay if delay != -1 else self.delays[current_function]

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

        Kraken returns ``{"error": [], "result": {<PAIR>: {a, b, c, v, p, t,
        l, h, o}, ...}}`` where each ticker is a dict of [today, 24h] arrays.
        We pull ``result`` out, then flatten each pair's arrays to the [24h]
        element and re-key it to the unified schema.

        Returns:
            list[dict]: one dict per pair, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            result = raw.get('result', {}) if isinstance(raw, dict) else {}
            normalized = []
            for pair, ticker in result.items():
                if not isinstance(ticker, dict):
                    continue
                payload = {
                    'symbol': pair,
                    # Arrays are [today, 24h]; pick the 24h element where relevant.
                    'lastPrice': (ticker.get('c') or [0])[0],
                    'bidPrice': (ticker.get('b') or [0, 0])[0],
                    'askPrice': (ticker.get('a') or [0, 0])[0],
                    'volume': (ticker.get('v') or [0, 0])[1],
                    'quoteVolume': (ticker.get('p') or [0, 0])[1],  # VWAP used as fallback
                    'lowPrice': (ticker.get('l') or [0, 0])[1],
                    'highPrice': (ticker.get('h') or [0, 0])[1],
                    'openPrice': (ticker.get('o') or [0, 0])[1],
                    'count': (ticker.get('t') or [0, 0])[1],
                }
                rec = self.normalize_ticker_record(payload)
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999): 
        def _process_symbol_info(info):
            price_precision=int(info.get('pair_decimals', 8))
            return  {
                    'mintradeAmount': float(info.get('costmin', 0)),
                    'mintradingQty': float(info.get('ordermin', 0)),
                    'minStepQty':  (float(info['tick_size'])) ,
                    'minStepPrice': (float("{:0.0{}f}".format(.1**price_precision, price_precision))),
                    'qtyPrecision': int(info.get('lot_decimals', 8)),
                    'pricePrecision': price_precision,
                    'allowTradingAPI': info['status'] == 'online'
                }
        symbol_details = self.get_symbol_details(delay)
        config = {}
        # if self.is_success(symbol_details):
        #     symbol_data = symbol_details['result']
        #     for pair_id, info in symbol_data.items():
        #         original_symbol = self.reformat_symbol(pair_id)
        #         price_precision=int(info.get('pair_decimals', 8))
        #         config[original_symbol] = {
        #             'mintradeAmount': float(info.get('costmin', 0)),
        #             'mintradingQty': float(info.get('ordermin', 0)),
        #             'minStepQty':  common.format_decimal_price(float(info['tick_size'])) ,
        #             'minStepPrice': common.format_decimal_price(float("{:0.0{}f}".format(.1**price_precision, price_precision))),
        #             'qtyPrecision': int(info.get('lot_decimals', 8)),
        #             'pricePrecision': price_precision,
        #             'allowTradingAPI': info['status'] == 'online'
        #         }
        if symbol is None:
            # print (symbol_details)
            for info in symbol_details['result']:
                symbol_details['result'][info]['symbol']=info
                config[info] = _process_symbol_info(symbol_details['result'][info])
        else:
            for info in symbol_details['result']:
                if info == symbol:
                    symbol_details['result'][info]['symbol']=info
                    config[info] =_process_symbol_info(symbol_details['result'][info])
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
        delay = delay if delay != -1 else self.delays[current_function]
        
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

    def get_balance(self, token, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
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
                
            result = response['result'].get(f'{token}',{'balance':0,'hold_trade':0})
            balance=float(result['balance'])
            available=float(result['balance'])-float(result['hold_trade'])
            balance_data = {'balance': balance, 'available': available}
            
            self.redis_cache.save_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token),
                balance_data,
                9999
            )
            return balance, available
            
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            params = {'txid': order_id}
            if client_oid:
                params['cl_ord_id'] = client_oid
                
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        try:
            if len(order_ids) > 0:
                response = self.session_auth.cancel_orders({'orders': order_ids})
            elif len(client_oids) > 0:
                response = self.session_auth.cancel_orders({'cl_ord_id': client_oids})
            else:
                raise Exception("Null Id and Oid")
                
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays[current_function]
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {}
            if order_id:
                params['txid'] = order_id
            if client_oid:
                params['cl_ord_id'] = client_oid
                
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
        delay = delay if delay != -1 else self.delays[current_function]
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                f"{symbol or 'all'}"
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            params = {}
            if symbol:
                params['pair'] = self.reformat_symbol(symbol)
                
            response = self.session_auth.get_open_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                f"{symbol or 'all'}",
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {
                'pair': self.reformat_symbol(symbol),
                'start': start_time,
                'end': end_time,
                'limit': limit
            }
            
            response = self.session_auth.get_closed_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        try:
          
            symbol = self.reformat_symbol(symbol)
            # if not isinstance(order_list, str):
            #     order_list = orjson.dumps(order_list)
            response = self.session_auth.batch_order({'orders': order_list,'pair':symbol})
            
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
            return f"{name_strategy}{random_suffix}"[:15]  
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"[:15]  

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
            re_all_order = [
                    {**order_data, 'txid': order_id}
                    for order_id, order_data in all_orders['result'].get('open', {}).items()
            ]     
            for singleOrder in re_all_order:
                if singleOrder['descr']['pair'] not in [symbol,re_symbol]:
                    continue
                if float(singleOrder['descr']['price'] )  == float(ask_price):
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
            all_order = self.get_open_orders()
            if not self.is_success(all_order):
                sleep(0.5)
                continue
            count_same_price = 0
            re_all_order = [
                    {**order_data, 'txid': order_id}
                    for order_id, order_data in all_order['result'].get('open', {}).items()
            ]       
            for singleOrder in re_all_order:
                if singleOrder['descr']['pair'] not in [symbol,re_symbol]:
                    continue
                if float(singleOrder['descr']['price'] ) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_order)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
       
        if all_orders == {}:
            all_orders = self.get_open_orders()
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
            
        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0
        re_all_orders = [
                {**order_data, 'txid': order_id}
                for order_id, order_data in all_orders['result'].get('open', {}).items()
        ]     
        for singleOrder in re_all_orders:
        
            if singleOrder['descr']['pair'] not in [symbol, re_symbol]:
                continue
            if singleOrder['descr']['type'].lower() != side.lower():
                continue
          
            if  skip_text_id !=  None:
                if  skip_text_id in str(singleOrder['cl_ord_id']):
                    continue

            if float(singleOrder['descr']['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
           
            orders_id.append(singleOrder['txid'])
                    
        if orders_id:
            if len(orders_id)==1:
                self.cancel_order(symbol,orders_id[0])
            else:
                cancel_status = self.error_message
                while cancel_status == self.error_message:
                    cancel_status = self.cancel_orders(symbol, orders_id[:20])
                    sleep(1)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        balances = self.get_account_wallet()
        ticker = self.get_tickers()

        if not self.is_success(balances) or not self.is_success(ticker):
            return total, usdt, assets

        price = {}
        ticker_data = ticker.get('result', {})
        balance_data = balances.get('result', {})

        # Build price dictionary for all USD pairs
        for pair_id, item in ticker_data.items():
            std_pair = pair_id.replace('X', '').replace('Z', '')
            if 'USD' in std_pair:
                token = std_pair.replace('USD', '')
                price[token] = float(item['c'][0])  # 'c' contains last trade price

        # Calculate total assets
        for currency, amount in balance_data.items():
            std_currency = currency.replace('X', '').replace('Z', '')
            if std_currency in skip_token:
                continue

            if std_currency == 'USD':
                balance = float(amount['balance'])
                total += balance
                usdt = balance
            else:
                token_price = price.get(std_currency, 0)
                if token_price == 0:
                    price_response = self.get_price(f"{std_currency}USD")
                    if self.is_success(price_response):
                        price_data = price_response.get('result', {})
                        for _, p in price_data.items():
                            token_price = float(p['c'][0])
                            break

                if token_price:
                    balance = float(amount['balance'])
                    amount_usd = token_price * balance
                    assets[std_currency] = amount_usd
                    total += amount_usd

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
            response = self.session_auth.get_assets({})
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
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['KRAKEN_MAIN']
   
    spot_client =KrakenSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'debug':True,
        'save_header':True,
        
    })
    # print (spot_client.get_tickers()['result']['SOLUSD'])
    # print (spot_client.get_price('SOLUSD',delay=0))
    # print (spot_client.get_price('SOLUSD',False,delay=0))
    print (spot_client.total_assets())
    print (spot_client.session_auth.header)
    raise
    orderbook=spot_client.get_orderbook("BTCUSDT",5)
    print (spot_client.get_account_wallet())
    print (orderbook)
    print (spot_client.session_auth.get_withdrawal_methods({}))

KrakenSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
