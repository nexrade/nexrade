import inspect
import os
import sys
import re
import random
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.probit import ProbitSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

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
    'timeframes': {},
    'sentinels': {
        'get_balance': (0, 0),
        'get_bid_ask': (0, 0),
        'get_price': 0,
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'insufficient_balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid_market': (OPERATION_FAILED, TRADE_ERROR),
        'order_not_found': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # derived labels:
        'UNAUTHORIZED': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_ARGUMENT': (INVALID_ORDER, TRADE_ERROR),
        'NOT_ENOUGH_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'NOT_ALLOWED_COMBINATION': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_ORDER': (INVALID_ORDER, TRADE_ERROR),
        'MARKET_NOT_FOUND': (BAD_SYMBOL, GENERAL_ERROR),
        'INVALID_CURRENCY': (INVALID_ORDER, TRADE_ERROR),
        'invalid_grant': (AUTHENTICATION, GENERAL_ERROR),
},
}

class ProbitSpotSdk(Base):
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
        self._delays = config.get('delays',None) or self._delays
        # Pre-existing typo was using self._delays here — most SDK methods
        # below reference self.delays. Provide the alias so they don't crash.
        self.delays = self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = ProbitSpotApi("", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = ProbitSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if 'data' in json :
            return True
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) >= 0
        if 'balances' in json:
            return True
        if 'orderId' in json or 'id' in json:
            return True
        if isinstance(json, list):
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, *args, **kwargs):
#         mess = f"*ERROR* {func} {error} {kwargs} {args}"
#         self.log(mess)
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'get_klines':
#             if 'INVALID_MARKET' in str(error) :
#                 return self.skip_message
#         elif func == 'place_order' or func == 'batch_place_orders':
#             # Handle specific Probit error codes
#             err = str(error).lower()
#             if 'insufficient_balance' in err:
#                 return self.skip_message
#             if 'invalid_market' in err:
#                 return self.skip_message
#             if 'order_not_found' in err:
#                 return self.skip_message
#         elif func == 'cancel_order':
#             err = str(error).lower()
#             if 'order_not_found' in err:
#                 return self.skip_message
#         if self.debug ==False:
#             sleep(random.randint(self.error_waiting, (self.error_waiting + 10) * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"-\1", symbol)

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
                    if cache_dict['value']['bid'] == '' or cache_dict['value']['ask'] == '':
                        return 0
                    if float(cache_dict['value']['bid']) >= float(cache_dict['value']['ask']):
                        return 0
                    return float(cache_dict['value']['ask'] if is_ask else cache_dict['value']['bid'])

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market_id': re_symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            # Probit returns data as array of orders with side, price, quantity
            response['data'].sort(key=lambda k: float(k['price']))
            buy_orders = [float(order['price']) for order in response['data'] if order['side'] == 'buy']
            sell_orders = [float(order['price']) for order in response['data'] if order['side'] == 'sell']

            if not buy_orders or not sell_orders:
                return 0

            bid = max(buy_orders) if buy_orders else 0
            ask = min(sell_orders) if sell_orders else 0

            if bid >= ask or bid == 0 or ask == 0:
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
            return self.handle_error(current_function, e, symbol)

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
            params = {'market_id': re_symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            # Probit returns data as array of orders with side, price, quantity
            response['data'].sort(key=lambda k: float(k['price']))
            buy_orders = [float(order['price']) for order in response['data'] if order['side'] == 'buy']
            sell_orders = [float(order['price']) for order in response['data'] if order['side'] == 'sell']

            if not buy_orders or not sell_orders:
                return 0, 0

            bid = max(buy_orders) if buy_orders else 0
            ask = min(sell_orders) if sell_orders else 0

            if bid >= ask or bid == 0 or ask == 0:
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
            return self.handle_error(current_function, e, symbol)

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
                'market_id': re_symbol,
                'limit': limit
            }
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            # Sort orders by price
            response['data'].sort(key=lambda k: float(k['price']))

            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response

        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid=None):
        current_function = inspect.currentframe().f_code.co_name
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market_id': re_symbol,
                'type': order_type.lower(),
                'side': side.lower(),
                'quantity': common.float_to_str(size),
                'time_in_force': force.lower()
            }

            # Only add price for limit orders
            if order_type.lower() == 'limit':
                params['limit_price'] = common.float_to_str(price)

            # Add client order ID if provided
            if client_oid:
                params['client_order_id'] = client_oid

            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            return self.handle_error(current_function, e, symbol, params)

    def get_market_trades(self, symbol,start_time=None,end_time=None, limit=1000, delay=-1):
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
            # Probit trades API uses different time format
            if start_time is None:
                start_time = int((datetime.utcnow().replace(microsecond=0) - timedelta(days=1)).timestamp() * 1000)
                start_time = datetime.fromtimestamp(start_time/1000).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            if end_time is None:
                end_time = int((datetime.utcnow().replace(microsecond=0)).timestamp() * 1000)
                end_time = datetime.fromtimestamp(end_time/1000).strftime("%Y-%m-%dT%H:%M:%S.000Z")

            params = {
                'market_id': re_symbol,
                'start_time': start_time,
                'end_time': end_time,
                'limit': limit
            }
            response = self.session_unauth.get_trades(params)

            if not self.is_success(response):
                raise Exception(response)

            # Keep original response structure
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response

        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_market_trades_normalize(self, symbol, limit=500):
        try:
            trades = self.get_market_trades(symbol, limit)
            if not self.is_success(trades) or not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    side = str(trade.get('side', '')).lower()
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('quantity', trade.get('qty', 0))),
                        'timestamp': int(trade.get('time', trade.get('ts', 0))),
                        'is_buyer_maker': side in ('sell', 'ask')
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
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
            response = self.session_unauth.get_markets()
            if not self.is_success(response):
                raise Exception(response)

            # Keep original response structure
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                response,
                9999
            )
            return response

        except Exception as e:
            return self.handle_error(current_function, e, self.exchange)

    def get_precision(self, symbol=None, delay=999):
        def create_symbol_lookup(markets):
            return {market['id'].replace('-', ''): market for market in markets}

        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            return {
                'mintradeAmount': float(info['min_cost']),
                'mintradingQty': float(info['min_quantity']),
                'minStepQty': common.format_decimal_price(float(info['quantity_precision'])),
                'minStepPrice': common.format_decimal_price(float(info['price_increment'])),
                'qtyPrecision': int(info['quantity_precision']),
                'pricePrecision': common.get_precision_float(info['price_increment']),
                'qtyTickSize': 0,
                'allowTradingAPI': not info.get('closed', False)
            }

        symbol_details_response = self.get_symbol_details(delay)
        config = {}

        if self.is_success(symbol_details_response):
            # Extract data from response structure
            symbol_details = symbol_details_response.get('data', symbol_details_response)
            if not isinstance(symbol_details, list):
                symbol_details = [symbol_details]

            # Logic to handle symbol=None vs symbol=<specific>
            if symbol is None:
                # Process all symbols (original behavior)
                for info in symbol_details:
                    config[info['id'].replace('-', '')] = _process_symbol_info(info)
            else:
                # Process only the requested symbol
                for info in symbol_details:
                    symbol_clean = info['id'].replace('-', '')
                    if symbol_clean == symbol:
                        config[symbol] = _process_symbol_info(info)
                        return config
                # If symbol not found in API, try cache
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.PRECISIONS,
                    self._cache_key(),
                    symbol
                )
                if cache_dict:
                    config[symbol] = cache_dict['value']

        return config  # Return empty dict if symbol not found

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
            response = self.session_auth.get_account_balances()
            if self.is_success(response):
                # Keep original response structure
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
            return self.handle_error(current_function, e, f"{EXCHANGE}")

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
                # Extract balances from response structure
                balances = response.get('data', response)
                if not isinstance(balances, list):
                    balances = [balances]

                for balance in balances:
                    if balance['currency_id'] == token:
                        total = float(balance['total'])
                        available = float(balance['available'])
                        result = {'balance': total, 'available': available}
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            result,
                            9999
                        )
                        return total, available
                return 0, 0
            raise Exception(response)
        except Exception as e:
            return self.handle_error(current_function, e, token)

    def cancel_order(self, symbol, order_id):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market_id': re_symbol,
                'order_id': order_id
            }


            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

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

            params = {'market_id': self.reformat_symbol(symbol)}
            response = self.session_auth.cancel_orders(params)
            if isinstance(response, list):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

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
            params = {}
            if order_id:
                order_identifier = order_id
            elif client_oid:
                order_identifier = client_oid
                params['client_order_id'] = client_oid
            else:
                raise Exception("Neither order_id nor client_oid provided")

            response = self.session_auth.get_order(order_identifier, params)
            if self.is_success(response):
                cache_key = self._user_key(order_id or client_oid)
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    cache_key,
                    response,
                    9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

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
                params['market_id'] = self.reformat_symbol(symbol)

            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                # Keep original response structure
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
            return self.handle_error(current_function, e, symbol)

    def batch_place_orders(self, symbol, order_list):
        try:
            # Convert order_list to JSON string if it's not already
            if not isinstance(order_list, str):
                order_list = orjson.dumps(order_list).decode()

            params = {
                'batch_orders': order_list
            }
            response = self.session_auth.batch_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"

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
            return self.handle_error(current_function, e, self.exchange)

    
    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}

        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        if not self.is_success(tickers) or not self.is_success(balances):
            return total, usdt, assets
   
     

        for item in tickers['data']:
            market_id = item['market_id'].replace('-', '')
            if item.get('last',0) == None:
                continue
            prices[market_id] = float(item.get('last',0))

       
        # Extract balances from response structure
        # balance_items = balances.get('data', balances)
        # if not isinstance(balance_items, list):
        #     balance_items = [balance_items] if balance_items else []

        for item in balances['data']:
            currency = item['currency_id']
            if currency in skip_token:
                continue
            balance = float(item.get('total',0))
            free = float(item.get('available',0))
            locked = balance-free

            if currency == 'USDT':
                total += balance
                usdt = free
            else:
                symbol = f"{currency}USDT"
                price = prices.get(symbol,0)
                amount = price * (free + locked)
                assets[currency] = [amount,free,locked]
                total += amount

        return total, usdt, assets

    def get_my_trades(self, symbol, start_time, end_time, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market_id': re_symbol,
                'start_time': int(start_time),
                'end_time': int(end_time),
                'limit': limit
            }
            response = self.session_auth.get_account_activity(params)

            if self.is_success(response):
                # Keep original response structure
                return response
            raise Exception(response)

        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market_ids': re_symbol,
                'start_time': (start_time),
                'end_time': (end_time),
                'interval': timeframe,
                'limit': limit,
                'sort': 'desc'
            }

            response = self.session_unauth.get_candles(params)

            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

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

            if self.is_success(response):
                # Keep original response structure
                self.redis_cache.save_data(
                    self.redis_cache.TICKER,
                    self._cache_key(),
                    "",
                    response,
                    30
                )
                return response

            raise Exception(response)

        except Exception as e:
            return self.handle_error(current_function, e, self.exchange)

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
            try:
                return self.log_error(e) or []
            except Exception:
                return []

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market_id': re_symbol,
                'start_time': int(start_time),
                'end_time': int(end_time),
                'limit': limit,
                'status': 'filled'
            }
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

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
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            sleep(1)
        return place_order
    
    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10  # Prevent infinite loops
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1

            # Get price only if not already set
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
                if ask_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep, max 2s
                    continue

            # Update precision once per iteration
            ask_price = common.update_precision(float(ask_price), price_precision)

            # Get orders with error handling
            all_orders_response = self.get_open_orders(symbol)
            if not self.is_success(all_orders_response):
                sleep(min(0.3 * retry_count, 1.0))  # Shorter sleep for API errors
                continue

            # Extract orders from response
            all_orders = all_orders_response.get('data', all_orders_response)
            if not isinstance(all_orders, list):
                all_orders = [all_orders] if all_orders else []

            # Efficient count using list comprehension + sum
            count_same_price = sum(1 for order in all_orders
                                if float(order['limit_price']) == float(ask_price))

            # Early return if order already exists
            if count_same_price == 1:
                return self.skip_message

            # Cancel orders and place new one
            self.cancel_side_orders(symbol, "sell", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)

            # Only sleep if we need to retry
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep

        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        retry_count = 0
        max_retries = 10  # Prevent infinite loops

        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1

            # Get price only if not already set
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)  # False for bid price (buy)
                if bid_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep, max 2s
                    continue

            # Update precision once per iteration
            bid_price = common.update_precision(float(bid_price), price_precision)

            # Get orders with error handling
            all_orders_response = self.get_open_orders(symbol)
            if not self.is_success(all_orders_response):
                sleep(min(0.3 * retry_count, 1.0))  # Shorter sleep for API errors
                continue

            # Extract orders from response
            all_orders = all_orders_response.get('data', all_orders_response)
            if not isinstance(all_orders, list):
                all_orders = [all_orders] if all_orders else []

            # Efficient count using list comprehension + sum
            count_same_price = sum(1 for order in all_orders
                                if float(order['limit_price']) == float(bid_price))

            # Early return if order already exists
            if count_same_price == 1:
                return self.skip_message

            # Cancel BUY orders and place new one
            self.cancel_side_orders(symbol, "buy", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)

            # Only sleep if we need to retry
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))  # Adaptive sleep

        return place_order

    def cancel_side_orders(self, symbol, side="buy", skip_price=0, skip_text_id=None, all_orders={}):
        """
        Cancel orders for a specific side of a trading pair
        """
        if all_orders == {}:
            all_orders_response = self.get_open_orders(symbol)
            if not self.is_success(all_orders_response):
                sleep(0.5)
                return self.skip_message
            # Extract orders from response
            all_orders = all_orders_response.get('data', all_orders_response)
            if not isinstance(all_orders, list):
                all_orders = [all_orders] if all_orders else []

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in all_orders:
            # Skip orders for different symbols
            if order['market_id'] not in [symbol, re_symbol]:
                continue
            # Skip orders for different sides
            if order['side'] != side:
                continue

            if skip_text_id is not None:
                if skip_text_id in str(order.get('client_order_id', '')):
                    continue

            # Skip one order at the specified price
            if float(order['limit_price']) == skip_price:
                if count_same_price == 0:
                    count_same_price += 1
                    continue
            orders_id.append(order['id'])

        if orders_id:
            for order_id in orders_id:
                self.cancel_order(symbol, order_id)
                sleep(0.5)

if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    from utils import indicator
    import json
    import orjson
    account_api = orjson.loads(os.environ['NEXRADE_ACCOUNT'])['PROBIT_MAIN']
    spot_client = ProbitSpotSdk({
        'api_key': account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
    })
    print (spot_client.get_tickers())
    raise

ProbitSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
