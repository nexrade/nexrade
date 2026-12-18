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
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.utils import common
from nexrade.api.bitfinex import BitfinexSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '3h': '3h', '6h': '6h', '12h': '12h',
    '1d': '1D', '1w': '7D', '2w': '14D', '1M': '1M',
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
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'max available is less amount': (INVALID_SIZE, TRADE_ERROR),
        'minimum size for': (INVALID_COST, TRADE_ERROR),
        'nonce: small': (OPERATION_FAILED, TRADE_ERROR),
        'not enough exchange balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough tradable balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order is already canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'order not exist': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # derived labels (skip on match):
        '10001': (PERMISSION_DENIED, GENERAL_ERROR),
        '10020': (INVALID_ORDER, TRADE_ERROR),
        '10100': (AUTHENTICATION, GENERAL_ERROR),
        'available balance is only': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'symbol: invalid': (BAD_SYMBOL, GENERAL_ERROR),
},
}

class BitfinexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key', '')
        self.secret = config.get('secret', '')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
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
        
        self._delays = {
            'get_bid_ask': 10, 'get_orderbook': 1, 'get_price': 1,
            'get_market_trades': 10, 'get_my_trades': 10, 'get_symbol_details': 10,
            'get_tickers': 10, 'get_precision': 10000, 'get_account_wallet': 100,
            'get_balance': 100, 'get_all_orders': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        
        self.session_unauth = BitfinexSpotApi("", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BitfinexSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, j):
        if isinstance(j, list):
            # Bitfinex v2 auth errors often return an array where index 6 is the status
            if len(j) >= 7 and j[6] == "ERROR":
                return False
            # Check for generic error response `["error", 10000, "message"]`
            if len(j) > 0 and j[0] == "error":
                return False
            return True
        if isinstance(j, dict):
            if 'error' in j or ('message' in j and 'code' in j):
                return False
            return True
        return False

    def log(self, msg):
        if self.logger:
            self.logger.info(msg)
        else:
            print(msg)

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
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             err = str(error).lower()
#             if 'balance' in err or 'insufficient' in err:
#                 return self.skip_message
#             if "not enough exchange balance" in err:
#                 return self.skip_message
#             if "not enough tradable balance" in err:
#                 return self.skip_message
#             if "minimum size for" in err:
#                 return self.skip_message
#             if "max available is less amount" in err:
#                 return self.skip_message
#             if "nonce: small" in err:
#                 return self.skip_message
#
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'not found' in err or 'order not found' in err:
#                 return self.skip_message
#             if 'order not exist' in err or 'order is already canceled' in err:
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Convert standard BTCUSDT -> tBTCUST for Bitfinex API."""
        if symbol == None:
            return None
        if re.search(r'^t', symbol):
            return symbol
        # Bitfinex uses UST instead of USDT for Tether
        symbol = symbol.replace('USDT', 'UST')
        return "t" + symbol

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        formatted_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return bid, ask
        try:
            # get_ticker returns: [BID, BID_SIZE, ASK, ASK_SIZE, DAILY_CHANGE, DAILY_CHANGE_RELATIVE, LAST_PRICE, VOLUME, HIGH, LOW]
            response = self.session_unauth.get_ticker({'symbol': formatted_symbol})
            if not self.is_success(response):
                raise Exception(response)
            if isinstance(response, list) and len(response) > 3:
                bid = float(response[0])
                ask = float(response[2])
            else:
                raise Exception("Invalid ticker format")
            self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=25, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        formatted_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_orderbook({'symbol': formatted_symbol, 'len': limit})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=25):
        try:
            formatted_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'symbol': formatted_symbol, 'precision': 'P0','len':limit})
            if not self.is_success(response):
                return self.error_message
            bids = []
            asks = []
            for entry in response:
                price = float(entry[0])
                amount = float(entry[2])
                if amount > 0:
                    bids.append([price, abs(amount)])
                elif amount < 0:
                    asks.append([price, abs(amount)])
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        formatted_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            response = self.session_unauth.get_ticker({'symbol': formatted_symbol})
            if not self.is_success(response):
                raise Exception(response)
            if isinstance(response, list) and len(response) > 3:
                bid = float(response[0])
                ask = float(response[2])
                if bid >= ask:
                    return 0
            else:
                raise Exception("Invalid ticker format")
            self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, orderType='limit', force='gtc', client_oid=''):
        try:
            formatted_symbol = self.reformat_symbol(symbol)
            amt = float(size)
            if side.lower() == 'sell':
                amt = -amt
                
            bfx_order_type = 'EXCHANGE LIMIT' if orderType.lower() == 'limit' else 'EXCHANGE MARKET'
            params = {
                'type': bfx_order_type,
                'symbol': formatted_symbol,
                'amount': str(amt),
                'price': common.float_to_str(price) if orderType.lower() == 'limit' else '0',
            }
            if client_oid:
                params['cid'] = int(client_oid)
            if force.lower() == 'ioc':
                params['flags'] = 1024 
                
            response = self.session_auth.create_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, limit=100, start_time=None, end_time=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        formatted_symbol = self.reformat_symbol(symbol)
        try:
            params = {'symbol': formatted_symbol, 'limit': limit}
            if start_time:
                params['start'] = start_time
            if end_time:
                params['end'] = end_time
            response = self.session_auth.get_trade_history(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        formatted_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_trades({'symbol': formatted_symbol, 'limit': limit})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Bitfinex returns arrays: [id, timestamp, amount, price]
        Amount: positive = buy, negative = sell

        Returns:
            List of dicts with keys: price, quantity, timestamp, is_buyer_maker
        """
        try:
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Bitfinex returns: [id, timestamp, amount, price]
                    if isinstance(trade, list) and len(trade) >= 4:
                        amount = float(trade[2])
                        normalized.append({
                            'price': float(trade[3]),
                            'quantity': abs(amount),
                            'timestamp': int(trade[1]),
                            'is_buyer_maker': amount < 0  # negative amount = sell taker (buyer is maker)
                        })
                except (IndexError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, interval, start_time=None, end_time=None, limit=500):
        try:
            formatted_symbol = self.reformat_symbol(symbol)
            params = {'symbol': formatted_symbol, 'timeframe': interval, 'limit': limit}
            if start_time:
                params['start'] = start_time
            if end_time:
                params['end'] = end_time
            response = self.session_unauth.get_candlesticks(params)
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

            formatted_symbol = self.reformat_symbol(symbol)
            params = {'symbol': formatted_symbol, 'timeframe': native_tf, 'limit': limit}
            if start_ms:
                params['start'] = start_ms
            if end_ms:
                params['end'] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message
            
            candles = response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                if isinstance(c, list) and len(c) >= 6:
                    ts = int(c[0])
                    o = float(c[1])
                    cl = float(c[2])
                    h = float(c[3])
                    l = float(c[4])
                    v = float(c[5])
                    if ts < 10**12:
                        ts *= 1000
                    normalized.append([ts, o, h, l, cl, v, 0.0, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_symbols_details({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        def create_symbol_lookup(tickers):
            lookup = {}
            for t in tickers:
                if len(t) > 7 and isinstance(t[0], str):
                    sym = t[0].lstrip('t')
                    lookup[sym] = {'bidPrice': float(t[1]) if len(t) > 1 else 0}
            return lookup

        def _process_symbol_info(info):
            raw_pair = info.get('pair', '').upper()
            ticker = symbol_lookup.get(raw_pair, {})
            min_qty = float(info.get('minimum_order_size', 0) or 0)
            
            baseAssetPrecision = 8
            quotePrecision = int(info.get('price_precision', 5))
            
            if min_qty == 0:
                if ticker:
                    try:
                        bid_price = float(ticker.get('bidPrice', 0))
                        min_trade_amount = 10.0
                        min_qty = (min_trade_amount + 0.1) / bid_price
                        min_qty = common.update_precision(min_qty, baseAssetPrecision)
                    except (KeyError, ZeroDivisionError, ValueError):
                        min_qty = 0
            
            if min_qty == 0:
                min_qty = common.format_decimal_price(baseAssetPrecision)
                
            try:
                min_step_price = float('1e-{}'.format(quotePrecision))
            except Exception:
                min_step_price = 0.00001
                
            return {
                'mintradeAmount': 0.0,
                'mintradingQty': float(min_qty),
                'minStepQty': common.format_decimal_price(baseAssetPrecision),
                'minStepPrice': min_step_price,
                'qtyPrecision': baseAssetPrecision,
                'pricePrecision': quotePrecision,
                'allowTradingAPI': True
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}
        if not isinstance(symbol_details, list):
            return config  
            
        tickers = self.get_tickers(9999)
        symbol_lookup = {}
        if self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)
            
        if symbol is None:
            for info in symbol_details:
                if isinstance(info, dict) and 'pair' in info:
                    sym_key = info['pair'].upper()
                    if sym_key.endswith("UST"):
                        sym_key = sym_key[:-3] + "USDT"
                    config[sym_key] = _process_symbol_info(info)
        else:
            # Normalize the search symbol: BTCUSDT -> BTCUST (Bitfinex uses UST not USDT)
            search_sym = symbol.upper().replace('USDT', 'UST')
            for info in symbol_details:
                if isinstance(info, dict):
                    pair = info.get('pair', '').upper()
                    if pair == search_sym:
                        sym_key = pair
                        if sym_key.endswith("UST"):
                            sym_key = sym_key[:-3] + "USDT"
                        config[sym_key] = _process_symbol_info(info)
                        return config

            precisions_attr = 'PRECISIONS' if hasattr(self.redis_cache, 'PRECISIONS') else 'SYMBOL_DETAILS'
            cache_dict = self.redis_cache.get_data(
                getattr(self.redis_cache, precisions_attr),
                self._cache_key(),
                symbol
            )
            if cache_dict:
                config[symbol] = cache_dict.get('value', {})
                return config
                
        return config

    def get_tickers(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bitfinex returns tickers as positional arrays prefixed by the symbol:
        ``[SYMBOL, BID, BID_SIZE, ASK, ASK_SIZE, DAILY_CHANGE,
        DAILY_CHANGE_RELATIVE, LAST_PRICE, VOLUME, HIGH, LOW]``.
        We convert each to a dict before feeding the shared normalize helper,
        and strip the leading ``t`` from ``tBTCUST`` symbols.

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
                if isinstance(item, list) and len(item) >= 11:
                    # Bitfinex array ticker: [SYMBOL, BID, BID_SIZE, ASK, ASK_SIZE,
                    # DAILY_CHANGE, DAILY_CHANGE_RELATIVE, LAST_PRICE, VOLUME, HIGH, LOW]
                    payload = {
                        'symbol': item[0],
                        'lastPrice': item[7],
                        'bidPrice': item[1],
                        'askPrice': item[3],
                        'volume': item[8],
                        'highPrice': item[9],
                        'lowPrice': item[10],
                        'priceChange': item[4],
                        'priceChangePercent': item[5],
                    }
                else:
                    payload = item
                rec = self.normalize_ticker_record(payload, symbol_prefix='t')
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_account_wallet(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(""))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_account_info({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(""), response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.BALANCE, self._cache_key(), self._user_key(token))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_account_info({})
            if not self.is_success(response):
                raise Exception(response)
            
            total_balance, available = 0.0, 0.0
            search_token = token.upper()
            if search_token == 'USDT':
                search_token = 'UST'
            elif search_token == 'USD':
                search_token = 'USD'

            if isinstance(response, list):
                for item in response:
                    # wallet row: [type, currency, BALANCE, unsettled, AVAILABLE_BALANCE]
                    if len(item) > 4 and item[0] == 'exchange' and item[1].upper() == search_token:
                        total_balance = float(item[2])
                        available = float(item[4]) if item[4] is not None else total_balance
                        break

            self.redis_cache.save_data(self.redis_cache.BALANCE, self._cache_key(), self._user_key(token), (total_balance, available), 9999)
            return total_balance, available
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            params = {}
            if orderId:
                params['id'] = int(orderId)
            elif clientOid:
                try:
                    params['cid'] = int(clientOid)
                except (TypeError, ValueError):
                    pass
            response = self.session_auth.cancel_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if orderId:
                params = {'id': [int(o) for o in orderId]}
                response = self.session_auth.cancel_orders(params)
                if not self.is_success(response):
                    raise Exception(response)
                return response
            
            results = []
            for cid in clientOid:
                r = self.cancel_order(symbol, None, cid)
                results.append(r)
            return results
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol=None, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        try:
            params = {}
            if orderId:
                params['id'] = [int(orderId)]
            response = self.session_auth.get_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.OPEN_ORDER, self._cache_key(), self._user_key(symbol or 'all'))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.OPEN_ORDER, self._cache_key(), self._user_key(symbol or 'all'), response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, limit=100):
        try:
            params = {'limit': limit}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_order_history(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orderList):
        ops = []
        formatted_symbol = self.reformat_symbol(symbol)
        for order in orderList:
            size = float(order.get('size', order.get('quantity', 0)))
            side = order.get('side', 'Buy')
            if side.lower() == 'sell':
                size = -size
            
            orderType = order.get('orderType', 'limit')
            bfx_order_type = 'EXCHANGE LIMIT' if orderType.lower() == 'limit' else 'EXCHANGE MARKET'
            params = {
                'type': bfx_order_type,
                'symbol': formatted_symbol,
                'amount': str(size),
                'price': common.float_to_str(order.get('price', 0)) if orderType.lower() == 'limit' else '0',
            }
            client_oid = order.get('client_oid', '')
            
            if client_oid:
                params['cid'] = int(client_oid)

            if order.get('force', '').lower() == 'ioc':
                params['flags'] = 1024
            
            ops.append(["on", params])

        try:
            response = self.session_auth.batch_order({'ops': ops})
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(3))
        if is_custom:
            string_client_oid=f"{name_strategy}"
            return common.string_leter_to_number(string_client_oid)+random_suffix
        _cleaned_symbols = symbol.replace("$", "")
        string_client_oid=f"{_cleaned_symbols}"
        return common.string_leter_to_number(string_client_oid)+random_suffix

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
            place_order = self.place_order(symbol, qty, bid_price, "Buy", client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, "Sell", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                self.sleep_custom(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol, 0)
            if self.is_success(all_orders):
                count = 0
                for o in all_orders:
                    if len(o) > 16:
                        o_price = float(o[16])
                        o_amount = float(o[6])
                        if float(o_price) == float(ask_price) and o_amount < 0:
                            count += 1
                if count == 1:
                    return self.skip_message
            self.cancel_side_orders(symbol, "Sell", 0, skip_text_id, all_orders)
            if not client_oid:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "Sell", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                self.sleep_custom(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol, 0)
            if self.is_success(all_orders):
                count = 0
                for o in all_orders:
                    if len(o) > 16:
                        o_price = float(o[16])
                        o_amount = float(o[6])
                        if float(o_price) == float(bid_price) and o_amount > 0:
                            count += 1
                if count == 1:
                    return self.skip_message
            self.cancel_side_orders(symbol, "Buy", 0, skip_text_id, all_orders)
            if not client_oid:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "Buy", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders=[]):
        if not all_orders:
            all_orders = self.get_open_orders(symbol, 0)
        if not self.is_success(all_orders):
            return
        orders_to_cancel = []
        skipped_one = False
        for o in all_orders:
            if len(o) > 16:
                o_id = o[0]
                o_cid = o[2]
                o_amount = float(o[6])
                o_price = float(o[16])
                
                if side.lower() == 'buy' and o_amount <= 0:
                    continue
                if side.lower() == 'sell' and o_amount >= 0:
                    continue
                
                if skip_text_id and common.string_leter_to_number(skip_text_id) in str(o_cid):
                    continue
                if not skipped_one and skip_price and float(o_price) == float(skip_price):
                    skipped_one = True
                    continue
                orders_to_cancel.append(o_id)

        while orders_to_cancel:
            batch = orders_to_cancel[:5]
            orders_to_cancel = orders_to_cancel[5:]
            self.cancel_orders(symbol, batch)
            sleep(1)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        if not self.is_success(balances) or not self.is_success(tickers):
            return total, usdt, assets
            
        prices = {}
        for t in tickers:
            if len(t) > 7 and isinstance(t[0], str):
                sym = t[0].replace('t', '').replace('USD', 'USD')
                last_price = float(t[7]) if len(t) > 7 else 0
                prices[sym] = last_price

        for item in balances:
            if len(item) > 4 and item[0] == 'exchange':
                token = item[1].upper()
                if token == 'UST':
                    token = 'USD'
                if token in skip_token:
                    continue
                
                total_bal = float(item[2] or 0)
                free = float(item[4] or item[2] or 0)
                locked = total_bal - free
                
                if total_bal == 0:
                    continue
                if token == 'USD' or token =='USDT':
                    total += total_bal
                    usdt = free
                else:
                    sym = f"{token}USD"
                    price = prices.get(sym, 0)
                    amount = price * total_bal
                    assets[token] = [amount, free, locked]
                    total += amount
        return total, usdt, assets

    def get_currencies(self, delay=-1):
        """Get per-chain deposit/withdraw status for every currency.

        Joins /v2/conf/pub:map:tx:method with /v2/conf/pub:info:tx:status into
        {CURRENCY: [{'method': str, 'deposit_enabled': bool, 'withdraw_enabled': bool}, ...]}
        e.g. {'BTC': [{'method': 'BITCOIN', ...}], 'UST': [{'method': 'TETHERUSDTSOL', ...}, ...]}
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.STATE_CURRENCIES, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            methods = self.session_unauth.get_tx_methods({})
            status = self.session_unauth.get_tx_status({})
            if not self.is_success(methods) or not self.is_success(status):
                raise Exception({'methods': methods, 'status': status})
            rows = {r[0]: r for r in status[0] if r}
            result = {}
            for entry in methods[0]:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2 or not isinstance(entry[1], list):
                    continue
                method, symbols = entry[0], entry[1]
                row = rows.get(method)
                if row is None:
                    continue
                chain = {'method': method, 'deposit_enabled': row[1] == 1, 'withdraw_enabled': row[2] == 1}
                for sym in symbols:
                    result.setdefault(str(sym).upper(), []).append(chain)
            self.redis_cache.save_data(self.redis_cache.STATE_CURRENCIES, self._cache_key(), "", result, 99999)
            return result
        except Exception as e:
            return self.log_error(e)

if __name__ == "__main__":
    import json
    import orjson
    import os
    # import env
    account_api = orjson.loads(os.environ.get('BOT_ACCOUNT', '{}')).get('BITFINEX_MAIN', {})
    print (account_api)
    client = BitfinexSpotSdk({
        'api_key': account_api.get('API_KEY', ''),
        'secret': account_api.get('API_SECRET', ''),
        'debug': True,
    })
    a= client.get_tickers_normalize()
    print (a)
    # print (client.session_auth.get_account_info({}))
    # print (client.get_precision("TONUSD"))
    # a=(client.get_tickers())
    # print (a)
    # print(client.get_open_orders())
    # print(client.get_balance("ETH"))
    # print (client.get_orderbook("BTCUSDT"))
    # print (client.get_orderbook_normalize("BTCUSDT"))
    # print(client.total_assets())

BitfinexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
