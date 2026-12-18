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
from nexrade.api.backpack import BackpackSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1month',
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
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        'ACCOUNT_LIQUIDATING': (INVALID_ORDER, TRADE_ERROR),
        'BORROW_LIMIT': (INVALID_ORDER, TRADE_ERROR),
        'BORROW_REQUIRES_LEND_REDEEM': (INVALID_ORDER, TRADE_ERROR),
        'INSUFFICIENT_FUNDS': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INSUFFICIENT_MARGIN': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INSUFFICIENT_SUPPLY': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INVALID_ASSET': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_CLIENT_REQUEST': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_MARKET': (BAD_SYMBOL, GENERAL_ERROR),
        'INVALID_ORDER': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_POSITION_ID': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_PRICE': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_QUANTITY': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_RANGE': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_SIGNATURE': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_SOURCE': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_SYMBOL': (BAD_SYMBOL, GENERAL_ERROR),
        'INVALID_TWO_FACTOR_CODE': (INVALID_ORDER, TRADE_ERROR),
        'LEND_LIMIT': (INVALID_ORDER, TRADE_ERROR),
        'LEND_REQUIRES_BORROW_REPAY': (INVALID_ORDER, TRADE_ERROR),
        'MAX_LEVERAGE_REACHED': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'NOT_IMPLEMENTED': (OPERATION_FAILED, TRADE_ERROR),
        'PRECONDITION_FAILED': (OPERATION_FAILED, TRADE_ERROR),
        'UNAUTHORIZED': (AUTHENTICATION, GENERAL_ERROR),
},
}

class BackpackSpotSdk(Base):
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
        self.session_unauth = BackpackSpotApi("", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BackpackSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, j):
        if isinstance(j, list):
            return True
        if isinstance(j, dict):
            if 'error' in j:
                return False
            if 'code' in j and 'message' in j:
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
#             if 'insufficient' in err or 'not enough' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'not found' in err:
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Backpack uses underscore format: BTC_USDC"""
        if '_' in symbol:
            return symbol
        return re.sub(r"(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)
    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        bp_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return bid, ask
        try:
            response = self.session_unauth.get_ticker({'symbol': bp_symbol})
            if not self.is_success(response):
                raise Exception(response)
            bid = float(response.get('bestBidPrice', 0) or 0)
            ask = float(response.get('bestAskPrice', 0) or 0)
            self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        bp_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_orderbook({'symbol': bp_symbol})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            bp_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            response = self.session_unauth.get_orderbook({'symbol': bp_symbol})
            if not self.is_success(response):
                return self.error_message
            bids = [[float(e[0]), float(e[1])] for e in response.get('bids', [])[:limit]]
            asks = [[float(e[0]), float(e[1])] for e in response.get('asks', [])[:limit]]
            bids.sort(key=lambda x: x[0], reverse=True)
            asks.sort(key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        bp_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']['ask'] if is_ask else cache_dict['value']['bid']
        try:
            response = self.session_unauth.get_ticker({'symbol': bp_symbol})
            if not self.is_success(response):
                raise Exception(response)
            bid = float(response.get('bestBidPrice', 0) or 0)
            ask = float(response.get('bestAskPrice', 0) or 0)
            self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, orderType='limit', force='gtc', client_oid=''):
        try:
            bp_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': bp_symbol,
                'side': side.capitalize(),
                'orderType': orderType.capitalize() if orderType.lower() != 'limit' else 'Limit',
                'quantity': common.float_to_str(size),
                'price': common.float_to_str(price),
                'timeInForce': force.upper() if force else 'GTC',
            }
            if client_oid:
                params['clientId'] = str(client_oid)
            response = self.session_auth.create_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        bp_symbol = self.reformat_symbol(symbol)
        try:
            response = self.session_auth.get_fills({'symbol': bp_symbol, 'limit': limit})
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        bp_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_trades({'symbol': bp_symbol, 'limit': limit})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 30)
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
            # Backpack returns a list directly (no envelope).
            trades = self.unwrap_trades_response(response, candidate_paths=[])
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

                    # Handle side field if present
                    if not is_buyer_maker and 'side' in trade:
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

    def get_klines(self, symbol, interval, start_time=None, end_time=None, limit=500):
        try:
            bp_symbol = self.reformat_symbol(symbol)
            params = {'symbol': bp_symbol, 'interval': interval, 'limit': limit}
            if start_time:
                params['startTime'] = start_time
            if end_time:
                params['endTime'] = end_time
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

            bp_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {'symbol': bp_symbol, 'interval': native_tf}
            if start_ms:
                params['startTime'] = start_ms // 1000
            elif not start_ms:
                import time as _time
                params['startTime'] = int(_time.time()) - 3600 * limit
            if end_ms:
                params['endTime'] = end_ms // 1000

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else response.get('data', [])
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts_raw = c.get('start') or c.get('timestamp') or c.get('ts') or 0
                    if isinstance(ts_raw, str):
                        try:
                            from datetime import datetime as _dt
                            dt = _dt.strptime(ts_raw, '%Y-%m-%d %H:%M:%S')
                            ts = int(dt.timestamp() * 1000)
                        except Exception:
                            try:
                                ts = int(float(ts_raw))
                            except Exception:
                                ts = 0
                    else:
                        ts = int(ts_raw)
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('quoteVolume', 0))
                    n = int(c.get('trades', 0))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                    qv = float(c[6]) if len(c) > 6 else 0.0
                    n = int(c[7]) if len(c) > 7 else 0
                if ts and ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, n])
            if limit and len(normalized) > limit:
                normalized = normalized[-limit:]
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
            response = self.session_unauth.get_markets({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        def create_symbol_lookup(tickers):
            if isinstance(tickers, list):
                return {item.get('symbol', ''): item for item in tickers if isinstance(item, dict)}
            return {}

        def _process_symbol_info(info):
            sym = info.get('symbol', '')
            ticker = symbol_lookup.get(sym, {})
            
            filters = info.get('filters', {})
            qty_f = filters.get('quantity', {})
            price_f = filters.get('price', {})
            notional_f = filters.get('notional', {})
            
            step_qty = float(qty_f.get('stepSize', 0) or 0)
            step_price = float(price_f.get('tickSize', 0) or 0)
            qty_prec = len(str(step_qty).rstrip('0').split('.')[-1]) if step_qty and '.' in str(step_qty) else 0
            price_prec = len(str(step_price).rstrip('0').split('.')[-1]) if step_price and '.' in str(step_price) else 0
            
            min_notional = float(notional_f.get('minNotional', 0) or 0)
            min_qty = float(qty_f.get('minQuantity', 0) or 0)
            
            if min_qty == 0 and min_notional > 0:
                if ticker:
                    try:
                        bid_price = float(ticker.get('lastPrice', 0))
                        if bid_price == 0:
                            bid_price = float(ticker.get('bestBidPrice', 0))
                        if bid_price > 0:
                            min_qty = (min_notional + 0.1) / bid_price
                            min_qty = common.update_precision(min_qty, qty_prec)
                    except (KeyError, ZeroDivisionError, ValueError):
                        pass
                        
            if min_qty == 0:
                min_qty = common.format_decimal_price(qty_prec) if qty_prec > 0 else step_qty

            return {
                'mintradeAmount': min_notional,
                'mintradingQty': float(min_qty),
                'minStepQty': step_qty,
                'minStepPrice': step_price,
                'qtyPrecision': qty_prec,
                'pricePrecision': price_prec,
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
                if isinstance(info, dict) and 'symbol' in info:
                    sym_key = info['symbol'].replace('_', '')
                    config[sym_key] = _process_symbol_info(info)
        else:
            search_sym = self.reformat_symbol(symbol)
            for info in symbol_details:
                if isinstance(info, dict) and info.get('symbol', '') == search_sym:
                    sym_key = info['symbol'].replace('_', '')
                    config[sym_key] = _process_symbol_info(info)
                    # Return wrapped in dict like other exchanges
                    return {symbol: config[sym_key]}

            precisions_attr = 'PRECISIONS' if hasattr(self.redis_cache, 'PRECISIONS') else 'SYMBOL_DETAILS'
            cache_dict = self.redis_cache.get_data(
                getattr(self.redis_cache, precisions_attr),
                self._cache_key(),
                symbol
            )
            if cache_dict:
                config[symbol] = cache_dict.get('value', {})
                return config[symbol]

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
            cache_dict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(""))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_balances({})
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
            response = self.session_auth.get_balances({})
            if not self.is_success(response):
                raise Exception(response)
            info = response.get(token, {})
            free = float(info.get('available', 0) or 0)
            locked = float(info.get('locked', 0) or 0)
            total = free + locked
            self.redis_cache.save_data(self.redis_cache.BALANCE, self._cache_key(), self._user_key(token), (total, free), 9999)
            return total, free
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            bp_symbol = self.reformat_symbol(symbol)
            params = {'symbol': bp_symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['clientId'] = clientOid
            response = self.session_auth.cancel_order(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            bp_symbol = self.reformat_symbol(symbol)
            results = []
            for oid in orderId:
                r = self.cancel_order(symbol, oid)
                results.append(r)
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
                params['orderId'] = orderId
            elif clientOid:
                params['clientId'] = clientOid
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
        """Backpack doesn't have batch order endpoint, simulate with sequential orders"""
        results = []
        for order in orderList:
            r = self.place_order(
                symbol,
                order.get('size', order.get('quantity', 0)),
                order.get('price', 0),
                order.get('side', 'Buy'),
                order.get('orderType', 'limit'),
                order.get('force', 'gtc'),
                order.get('client_oid', ''),
            )
            results.append(r)
        return results

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:32]
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned}{random_suffix}"[:32]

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
                    if float(o.get('price', 0)) == float(ask_price) and o.get('side', '').lower() == 'ask':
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
                    if float(o.get('price', 0)) == float(bid_price) and o.get('side', '').lower() == 'bid':
                        count += 1
                if count == 1:
                    return self.skip_message
            self.cancel_side_orders(symbol, "Buy", 0, skip_text_id, all_orders)
            if not client_oid:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "Buy", client_oid=client_oid)
            self.sleep_custom(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        if not all_orders:
            all_orders = self.get_open_orders(symbol, 0)
        if not self.is_success(all_orders):
            return
        orders_to_cancel = []
        skipped_one = False
        for o in all_orders:
            o_side = o.get('side', '')
            if o_side.lower() != side.lower():
                continue
            if skip_text_id and skip_text_id in str(o.get('clientId', '')):
                continue
            if not skipped_one and skip_price and float(o.get('price', 0)) == float(skip_price):
                skipped_one = True
                continue
            orders_to_cancel.append(o.get('orderId'))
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
            prices[t.get('symbol', '')] = float(t.get('lastPrice', 0) or 0)
        for token, info in balances.items():
            if token in skip_token:
                continue
            free = float(info.get('available', 0) or 0)
            locked = float(info.get('locked', 0) or 0)
            balance = free + locked
            if balance == 0:
                continue
            if token == 'USDT':
                total += balance
                usdt = free
            else:
                sym = f"{token}_USDC"
                price = prices.get(sym, 0)
                amount = price * balance
                assets[token] = [amount, free, locked]
                total += amount
        return total, usdt, assets

    def get_currencies(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(self.redis_cache.STATE_CURRENCIES, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_assets({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.STATE_CURRENCIES, self._cache_key(), "", response, 99999)
            return response
        except Exception as e:
            return self.log_error(e)

BackpackSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
