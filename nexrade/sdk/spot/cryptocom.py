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
import orjson
import random
from nexrade.api.cryptocom import CryptocomSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '12h': '12h',
    '1d': '1D', '7d': '7D', '1w': '7D', '2w': '14D', '1M': '1M',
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
        'INSUFFICIENT_AVAILABLE_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INSUFFICIENT_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Invalid instrument_name': (OPERATION_FAILED, TRADE_ERROR),
        'INVALID_PARAMETER': (OPERATION_FAILED, TRADE_ERROR),
        'Order already cancelled': (ORDER_CLOSED, CANCEL_ERROR),
        'Order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'The minimum notional': (INVALID_COST, TRADE_ERROR),
            # derived labels (skip on match):
        '10002': (PERMISSION_DENIED, GENERAL_ERROR),
        '10003': (PERMISSION_DENIED, GENERAL_ERROR),
        '10004': (INVALID_ORDER, TRADE_ERROR),
        '10005': (PERMISSION_DENIED, GENERAL_ERROR),
        '10008': (INVALID_ORDER, TRADE_ERROR),
        '10009': (INVALID_ORDER, TRADE_ERROR),
        '20001': (INVALID_ORDER, TRADE_ERROR),
        '20002': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '20005': (PERMISSION_DENIED, GENERAL_ERROR),
        '213': (INVALID_ORDER, TRADE_ERROR),
        '219': (INVALID_ORDER, TRADE_ERROR),
        '30003': (BAD_SYMBOL, GENERAL_ERROR),
        '30004': (INVALID_ORDER, TRADE_ERROR),
        '30005': (INVALID_ORDER, TRADE_ERROR),
        '30006': (INVALID_ORDER, TRADE_ERROR),
        '30007': (INVALID_ORDER, TRADE_ERROR),
        '30008': (INVALID_ORDER, TRADE_ERROR),
        '30009': (INVALID_ORDER, TRADE_ERROR),
        '30010': (INVALID_ORDER, TRADE_ERROR),
        '30013': (INVALID_ORDER, TRADE_ERROR),
        '30014': (INVALID_ORDER, TRADE_ERROR),
        '30016': (INVALID_ORDER, TRADE_ERROR),
        '30017': (INVALID_ORDER, TRADE_ERROR),
        '30023': (INVALID_ORDER, TRADE_ERROR),
        '30024': (INVALID_ORDER, TRADE_ERROR),
        '30025': (INVALID_ORDER, TRADE_ERROR),
        '306': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '314': (INVALID_ORDER, TRADE_ERROR),
        '315': (INVALID_ORDER, TRADE_ERROR),
        '325': (INVALID_ORDER, TRADE_ERROR),
        '40001': (INVALID_ORDER, TRADE_ERROR),
        '40002': (INVALID_ORDER, TRADE_ERROR),
        '40003': (INVALID_ORDER, TRADE_ERROR),
        '40004': (INVALID_ORDER, TRADE_ERROR),
        '40005': (INVALID_ORDER, TRADE_ERROR),
        '40006': (INVALID_ORDER, TRADE_ERROR),
        '40007': (INVALID_ORDER, TRADE_ERROR),
        '40101': (AUTHENTICATION, GENERAL_ERROR),
        '40103': (AUTHENTICATION, GENERAL_ERROR),
        '40104': (AUTHENTICATION, GENERAL_ERROR),
        '40107': (INVALID_ORDER, TRADE_ERROR),
        '40401': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '415': (INVALID_ORDER, TRADE_ERROR),
        '43003': (INVALID_ORDER, TRADE_ERROR),
        '43004': (INVALID_ORDER, TRADE_ERROR),
        '43005': (INVALID_ORDER, TRADE_ERROR),
        '43012': (INVALID_ORDER, TRADE_ERROR),
},
}

class CryptocomSpotSdk(Base):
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
        self.session_unauth = CryptocomSpotApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = CryptocomSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()


    def is_success(self, json):
        if isinstance(json, dict) and 'code' in json:
            return json['code'] == 0 and 'result' in json
        return False

    def reformat_symbol(self, symbol):
        """Convert symbol format to exchange specific format
        Example: BTCUSDT -> BTC_USDT
        """
        if not symbol:
            return symbol
        # Already in exchange-native form (BTC_USD) — re.sub would append a
        # second separator and produce the invalid BTC__USD.
        if '_' in symbol:
            return symbol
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
            params = {'instrument_name': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            bid = float(response['result']['data'][0]['bids'][0][0])
            ask = float(response['result']['data'][0]['asks'][0][0])
            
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
            params = {'instrument_name': re_symbol, 'depth': limit}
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
            params = {'instrument_name': re_symbol, 'depth': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            book = response['result']['data'][0]
            bids = [[float(b[0]), float(b[1])] for b in book.get('bids', [])]
            asks = [[float(a[0]), float(a[1])] for a in book.get('asks', [])]
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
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
                'instrument_name': re_symbol,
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
            # Unwrap Crypto.com's `{'code': 0, 'result': {'data': [...]}}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('result', 'data')])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Crypto.com uses short keys: p/q/t/s
                    price = float(trade.get('p', trade.get('price', 0)))
                    quantity = float(trade.get('q', trade.get('qty',
                                       trade.get('quantity',
                                       trade.get('size',
                                       trade.get('amount', trade.get('sz', 0)))))))
                    # 't' is milliseconds; 'tn' is nanos — pick ms for safety.
                    timestamp = int(trade.get('t', trade.get('time',
                                       trade.get('timestamp', trade.get('ts', 0)))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 's' in trade:
                        side = trade['s'].lower() if isinstance(trade['s'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')
                    elif is_buyer_maker is None and 'side' in trade:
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

    def get_my_trades(self, symbol ,start_time ,end_time ,limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        try:
            params = {
                'limit': limit,
                'start_time':start_time,
                'end_time':end_time
            }
            if symbol != None:
                re_symbol = self.reformat_symbol(symbol)
                params['instrument_name'] = re_symbol
            response = self.session_auth.get_account_trades(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=300):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instrument_name": re_symbol,
                "timeframe": timeframe,
                "start_ts": int(start_time),
                "end_ts": int(end_time),
                "count": str(limit)
            }
            
            response = self.session_unauth.get_candlesticks(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=300):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {
                "instrument_name": re_symbol,
                "timeframe": native_tf,
                "count": str(limit),
            }
            if start_ms:
                params["start_ts"] = start_ms
            if end_ms:
                params["end_ts"] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            result = response.get('result', {}) if isinstance(response, dict) else {}
            candles = result.get('data', []) if isinstance(result, dict) else []
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('t', 0))
                    o = float(c.get('o', 0))
                    h = float(c.get('h', 0))
                    l = float(c.get('l', 0))
                    cl = float(c.get('c', 0))
                    v = float(c.get('v', 0))
                    qv = 0.0
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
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
            response = self.session_auth.get_instruments({})
            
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
        def create_symbol_lookup(tickers):
            return  {item['i'].replace('_',''): item for item in tickers['result']['data']}
        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            return {
                'mintradeAmount': 1.0,  # Default values, adjust based on actual requirements
                'mintradingQty': float(10 ** -info['quantity_decimals']),
                'minStepQty': float(10 ** -info['quantity_decimals']),
                'minStepPrice': float(10 ** -info['quote_decimals']),
                'qtyPrecision': info['quantity_decimals'],
                'pricePrecision': info['quote_decimals'],
                'qtyTickSize': float(info['qty_tick_size']),
                'allowTradingAPI': info['tradable'],
            }
        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not self.is_success(symbol_details):
            return {}
        tickers=self.get_tickers(9999)
        # if self.is_success(tickers):
        #     symbol_lookup = create_symbol_lookup(tickers)
        if symbol is None:
            for info in symbol_details['result'].get('data', []):
                config[info['symbol'].replace("_", "")] = _process_symbol_info(info)
        else:
            # Process only the requested symbol
            for info in symbol_details['result'].get('data', []):
                if info['symbol'].replace("_", "") == symbol:
                    config[info['symbol'].replace("_", "")] =_process_symbol_info(info)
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
            response = self.session_auth.get_user_balance({})
            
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
            
            if self.is_success(response):
                for account in response['result']['data'][0]['position_balances']:
                    if account['instrument_name'] == token:
                        balance = float(account['quantity'])
                        locked=float(account['reserved_qty'])
                        free=balance-locked
                        available = free
                        result = (balance, available)
                        # result = {'balance': total, 'available': available}
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': balance, 'available': available},
                            9999
                        )
                        return result
                return 0, 0
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='LIMIT', force='GOOD_TILL_CANCEL', client_oid=None, account='SPOT'):
        try:
            # print (size)
            # print (common.float_to_str(size))
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instrument_name": re_symbol,
                "side": side.upper(),
                "type": order_type,
                "quantity":  common.float_to_str(size),
                "price": common.float_to_str(price),
                "time_in_force": force
            }
            if client_oid:
                params['client_oid'] = client_oid
            
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instrument_name": re_symbol,
            }
            if order_id:
                params['order_id'] = str(order_id)
            elif client_oid:
                params['client_oid'] = str(client_oid)
            else:
                raise Exception("Neither orderId nor clientOrderId provided")
              
          
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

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
#             if "INSUFFICIENT_BALANCE" in str(error):
#                 return self.skip_message
#             if "INVALID_PARAMETER" in str(error):
#                 return self.skip_message
#             if "INSUFFICIENT_AVAILABLE_BALANCE" in str(error):
#                 return self.skip_message
#             if "The minimum notional" in str(error):
#                 return self.skip_message
#         elif func == 'get_my_trades':
#             return None
#         elif func == 'get_market_trades':
#             return None
#         elif func == 'get_klines':
#             if "Invalid instrument_name" in str(error):
#                 return self.skip_message
#         elif func == 'get_symbol_details':
#             return None
#         elif func == 'get_tickers':
#             return None
#         elif func == 'get_account_wallet':
#             return None
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'cancel_order':
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             if "Order already cancelled" in str(error):
#                 return self.skip_message
#             if "Order does not exist" in str(error):
#                 return self.skip_message
#         elif func == 'get_order':
#             return None
#         elif func == 'get_open_orders':
#             return None
#         elif func == 'get_history_orders':
#             return None
#         elif func == 'batch_place_orders':
#             return None
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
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
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '' or float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'depth': 100}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            bid = float(response['result']['data'][0]['bids'][0][0])
            ask = float(response['result']['data'][0]['asks'][0][0])
            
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

        Crypto.com uses a single-letter key scheme where ``a`` means LAST
        trade price, ``k`` means best ask, ``b`` means best bid, and ``c``
        means change percent. The previous mapping had ``k`` as last and
        ``a`` as ask — swapped — which broke the low <= last <= high
        invariant. We pass explicit key lists so the shared helper maps
        ``a`` → ``lastPrice`` and ``c`` → ``priceChangePercent``.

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
                rec = self.normalize_ticker_record(
                    item,
                    last_keys=('lastPrice', 'a', 'last', 'price'),
                    bid_keys=('bidPrice', 'b', 'bid', 'best_bid'),
                    ask_keys=('askPrice', 'k', 'ask', 'best_ask'),
                    open_keys=('openPrice', 'o', 'open'),
                    high_keys=('highPrice', 'h', 'high'),
                    low_keys=('lowPrice', 'l', 'low'),
                    vol_keys=('volume', 'v', 'vol'),
                    quote_vol_keys=('quoteVolume', 'vv', 'quote_volume'),
                    change_pct_keys=('priceChangePercent', 'c', 'changeRate'),
                    change_keys=('priceChange', 'price_change'),
                    ts_keys=('timestamp', 't', 'time'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def cancel_orders(self, symbol, order_ids=None, client_oids=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            
            if order_ids:
                orders = [{"instrument_name": re_symbol, "order_id": str(oid)} for oid in order_ids]
            elif client_oids:
                orders = [{"instrument_name": re_symbol, "client_oid": str(coid)} for coid in client_oids]
            else:
                raise Exception("Neither order_ids nor client_oids provided")
                
        
            response = self.session_auth.batch_orders({'orders': orders})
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
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instrument_name": re_symbol,
                "order_id": str(order_id) if order_id else None,
                "client_oid": client_oid
            }
            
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
            params = {}
            if symbol:
                params['instrument_name'] = self.reformat_symbol(symbol)
            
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

    def get_all_orders(self,delay=-1):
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
            params = {}
            response = self.session_auth.get_open_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key('all'),
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)


    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instrument_name": re_symbol,
                "start_ts": int(start_time * 1000),
                "end_ts": int(end_time * 1000),
                "page_size": limit
            }
            
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list):
        try:
            re_symbol = self.reformat_symbol(symbol)
            for order in order_list:
                order['instrument_name'] = re_symbol
                
         
            response = self.session_auth.batch_orders({'order_list': order_list})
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
            for single_order in all_orders['result']['data']:
                if single_order['instrument_name'] not in [symbol, re_symbol]:
                    continue
                if float(single_order['limit_price']) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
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
            for single_order in all_orders['result']['data']:
                if single_order['instrument_name'] not in [symbol, re_symbol]:
                    continue
                if float(single_order['limit_price']) == float(bid_price):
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
            
        re_symbol = self.reformat_symbol(symbol)
        orders_id= [] 
        count_same_price = 0
 
        for single_order in all_orders['result']['data']:
            if single_order['instrument_name'] not in [symbol, re_symbol]:
                continue
            if single_order['side'].upper() != side.upper():
                continue
            order_link_id = single_order.get('client_oid', '')
            if  skip_text_id !=  None:
                if  skip_text_id in str(order_link_id):
                    continue
            if float(single_order['limit_price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            orders_id.append(single_order['order_id'])
                    
        if orders_id :
            for id in orders_id:
                self.cancel_order(symbol,id)
                sleep(0.5)
            # cancel_status = self.error_message
            # while cancel_status == self.error_message:
            #     cancel_status = self.cancel_orders(symbol, orders_id[:5])
            #     sleep(1)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        
        prices = {}
        if not self.is_success(tickers) or not self.is_success(balances):
            return total, usdt, assets

        for item in tickers['result']['data']:
            prices[item['i'].replace('_', '')] = float(item['l'])
                
        for item in balances['result']['data'][0]['position_balances']:
            
            if item['instrument_name'] in skip_token:
                continue
            balance=float(item['quantity'])
            locked=float(item['reserved_qty'])
            free=balance-locked
            
            if balance ==0:
                continue
            if item['instrument_name'] == 'USDT' or item['instrument_name'] == 'USD':
                total+=balance
                usdt = free
            else:
                symbol=item['instrument_name'].replace('_', '')+'USD'
                price=prices.get(symbol,0)
                amount = price * balance
                assets[item['instrument_name']] =  [amount,free,locked]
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
            response = self.session_auth.get_currency_networks({})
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
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['CRYPTOCOM_MAIN']
    _proxy="192.168.1.100:3128"
    spot_client =CryptocomSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'proxies':  {
            "http": "http://proxyuser:proxypassword"+_proxy,
            "https": "http://proxyuser:proxypassword"+_proxy
        }

    })
    a=spot_client.get_open_orders()
    spot_client.get_open_orders()
    raise

CryptocomSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
