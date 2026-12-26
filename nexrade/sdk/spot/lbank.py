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
from nexrade.utils import common
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.lbank import LBankSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 'minute1', '5m': 'minute5', '15m': 'minute15', '30m': 'minute30',
    '1h': 'hour1', '4h': 'hour4', '8h': 'hour8', '12h': 'hour12',
    '1d': 'day1', '1w': 'week1', '1M': 'month1',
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
        'Insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum order quantity': (INVALID_COST, TRADE_ERROR),
        'Order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Order quantity exceeded lower limit': (INVALID_SIZE, TRADE_ERROR),
        'Order value exceeded lower limit': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class LBankSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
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

        self.delays = config.get('delays') or {
            'get_bid_ask': 10,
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
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE

        self.session_unauth = LBankSpotApi("", "", self.timeout,
            scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = LBankSpotApi(self.api_key, self.secret, self.timeout,
            proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)

        # Precision loading is intentionally left disabled for LBank
        # (get_precision returns hardcoded 8-decimal defaults, so eager
        # loading buys nothing). Re-enable with:
        # if self.create_symbol_details:
        #     self.load_symbols()

    def is_success(self, json):
        if json is None:
            return False
        if isinstance(json, list):
            return True
        if 'order_id' in json:
            return True
        if 'orderId' in json:
            return True
        if 'bids' in json and 'asks' in json:
            return True
        if 'balances' in json:
            return True
        if 'canTrade' in json:
            return True
        # LBank's public endpoints return `{'msg': 'Success', 'result': 'true', 'data': [...], 'error_code': 0}`
        if 'data' in json and (json.get('error_code') == 0 or str(json.get('result', '')).lower() == 'true'):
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
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             error_str = str(error)
#             if any(pattern in error_str for pattern in [
#                 "Insufficient balance",
#                 "Order value exceeded lower limit",
#                 "Order quantity exceeded lower limit",
#                 "Amount less than minAmount",
#                 "less than the minimum order quantity"
#             ]):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "order not found" in err or "Order does not exist" in str(error):
#                 return self.skip_message
#
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        symbol_lower = symbol.lower()
        if '_' in symbol_lower:
            return symbol_lower
        return re.sub(r'(usdt|usdc|btc|eth)$', r'_\1', symbol_lower)

    def _cache_key(self):
        return f"{self.exchange}-{self.market_type}"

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
            params = {'symbol': re_symbol, 'size': 1}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            if not response.get('asks') or not response.get('bids'):
                return 0, 0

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
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'size': min(limit, 200)}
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

    def get_orderbook_normalize(self, symbol, limit=150, delay=-1):
        orderbook = self.get_orderbook(symbol, limit, delay)
        if not isinstance(orderbook, dict):
            return {'bids': [], 'asks': []}

        normalized = {
            'bids': [[float(bid[0]), float(bid[1])] for bid in orderbook.get('bids', [])],
            'asks': [[float(ask[0]), float(ask[1])] for ask in orderbook.get('asks', [])]
        }
        return normalized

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
                if not bid or not ask or float(bid) <= 0 or float(ask) <= 0 or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)

            bids = response.get('bids', [])
            asks = response.get('asks', [])
            if not bids or not asks:
                return 0

            bid = float(bids[0][0])
            ask = float(asks[0][0])
            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0

            if delay > 0:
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

    def place_order(self, symbol, size, price, side, client_oid="", order_type="limit"):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'type': side.lower(),
                'price': common.float_to_str(price),
                'amount': common.float_to_str(size)
            }
            if client_oid:
                params['custom_id'] = client_oid

            response = self.session_auth.create_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.USER_TRADES,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'pageNo': '1',
                'pageSize': str(min(limit, 100))
            }
            response = self.session_auth.get_trade_history(params)

            if not self.is_success(response):
                raise Exception(response)

            trades = []
            for trade in response:
                trades.append({
                    'id': trade.get('txUuid', ''),
                    'price': float(trade.get('dealPrice', 0)),
                    'qty': float(trade.get('dealQuantity', 0)),
                    'time': trade.get('txTime', 0),
                    'side': trade.get('tradeType', '').upper()
                })

            self.redis_cache.save_data(
                self.redis_cache.USER_TRADES,
                self._cache_key(),
                self._user_key(symbol),
                trades,
                30
            )
            return trades

        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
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
                'size': str(min(limit, 600)),
                'time': ''
            }
            response = self.session_unauth.get_trades(params)

            if not self.is_success(response):
                raise Exception(response)

            # Cache and return the RAW response. ``get_market_trades_normalize``
            # handles the `{'msg': ..., 'result': 'true', 'data': [...]}` envelope.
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
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Unwrap LBank's `{'msg': 'Success', 'result': 'true', 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', trade.get('amount', 0))),
                        'timestamp': int(trade.get('time', trade.get('date_ms', 0))),
                        'is_buyer_maker': self.parse_buyer_maker(trade)
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, interval='1m', limit=100, delay=-1):
        try:
            re_symbol = self.reformat_symbol(symbol)
            timeframe = _TIMEFRAME_MAP.get(interval, 'minute1')
            params = {
                'symbol': re_symbol,
                'size': min(limit, 2000),
                'type': timeframe,
                'time': ''
            }
            response = self.session_unauth.get_candlesticks(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, interval='1m', limit=100, delay=-1):
        klines = self.get_klines(symbol, interval, limit, delay)
        if not isinstance(klines, list):
            return []

        normalized = []
        for kline in klines:
            normalized.append({
                'time': kline[0],
                'open': float(kline[1]),
                'high': float(kline[2]),
                'low': float(kline[3]),
                'close': float(kline[4]),
                'volume': float(kline[5])
            })

        return normalized

    def get_currencies(self, delay=-1):
        """Get per-chain withdrawal configs for all coins (public).

        Response: {'msg': 'Success', 'result': 'true',
                   'data': [{'assetCode', 'chain', 'canWithDraw', ...}, ...]}
        """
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

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                'all'
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            response = self.session_unauth.get_currency_pairs(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                'all',
                response,
                9999
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(sym):
            min_trade_amount = 1.0
            min_qty = 0.00000001

            return {
                'mintradeAmount': min_trade_amount,
                'mintradingQty': min_qty,
                'minStepQty': 0.00000001,
                'minStepPrice': 0.00000001,
                'qtyPrecision': 8,
                'pricePrecision': 8,
                'allowTradingAPI': True
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}

        if not isinstance(symbol_details, list):
            return config

        for sym in symbol_details:
            sym_upper = sym.replace('_', '').upper()
            config[sym_upper] = _process_symbol_info(sym_upper)

        self.redis_cache.save_data(
            self.redis_cache.PRECISIONS,
            self._cache_key(),
            'all',
            config,
            9999
        )

        if symbol:
            return config.get(symbol, {})
        return config

    def get_tickers(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                'all'
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'symbol': 'all'}
            response = self.session_unauth.get_tickers(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                'all',
                response,
                30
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

    def get_account_wallet(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key('all')
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            response = self.session_auth.get_account_info(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key('all'),
                response,
                30
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_balance(self, currency, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(currency)
            )
            if self._is_cache_valid(cache_dict, delay):
                total, available = cache_dict['value']['total'], cache_dict['value']['available']
                return total, available
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                raise Exception(wallet)

            for balance in wallet.get('balances', []):
                if balance['asset'].upper() == currency.upper():
                    free = float(balance['free'])
                    locked = float(balance['locked'])
                    total = free + locked

                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(currency),
                        {"total": total, "available": free},
                        30
                    )
                    return total, free

            return 0, 0

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id="", client_oid=""):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}

            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            else:
                raise Exception("Either order_id or client_oid must be provided")

            response = self.session_auth.cancel_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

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
            if orders or clients:
                results = []
                for key, ids in (('order_id', orders), ('client_oid', clients)):
                    for oid in ids:
                        result = self.cancel_order(symbol, **{key: oid})
                        if result in (self.error_message, self.skip_message) or not self.is_success(result):
                            return result
                        results.append(result)
                return results

            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_auth.cancel_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, order_id="", client_oid="", delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        cache_key = order_id or client_oid
        if delay > 0 and cache_key:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(cache_key)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}

            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            else:
                raise Exception("Either order_id or client_oid must be provided")

            response = self.session_auth.get_order(params)

            if not self.is_success(response):
                raise Exception(response)

            if cache_key:
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(cache_key),
                    response,
                    30
                )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'pageNo': '1',
                'pageSize': '100'
            }
            response = self.session_auth.get_open_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol),
                response,
                30
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'symbol': re_symbol,
                'status': '2',
                'pageNo': '1',
                'pageSize': str(min(limit, 100))
            }
            response = self.session_auth.get_order_history(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key(symbol),
                response,
                30
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orders):
        try:
            re_symbol = self.reformat_symbol(symbol)
            order_list = []
            for order in orders:
                order_list.append({
                    'type': order['side'].lower(),
                    'price': common.float_to_str(order['price']),
                    'amount': common.float_to_str(order['size'])
                })

            params = {
                'symbol': re_symbol,
                'orders': order_list
            }
            response = self.session_auth.batch_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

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

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        if ask_price == 0:
            ask_price = self.get_price(symbol, True)
        if ask_price == 0:
            return self.error_message

        ask_price = common.update_precision(float(ask_price), price_precision)
        all_orders = self.get_open_orders(symbol)

        if self.is_success(all_orders):
            count_same_price = 0
            for order in all_orders:
                if float(order.get('price', 0)) == ask_price and order.get('tradeType', '').upper() == 'SELL':
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

        self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
        if client_oid is None:
            client_oid = self.create_client_oid(symbol)
        return self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        if bid_price == 0:
            bid_price = self.get_price(symbol, False)
        if bid_price == 0:
            return self.error_message

        bid_price = common.update_precision(float(bid_price), price_precision)
        all_orders = self.get_open_orders(symbol)

        if self.is_success(all_orders):
            count_same_price = 0
            for order in all_orders:
                if float(order.get('price', 0)) == bid_price and order.get('tradeType', '').upper() == 'BUY':
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

        self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
        if client_oid is None:
            client_oid = self.create_client_oid(symbol)
        return self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)

    def cancel_side_orders(self, symbol, side, skip_price, skip_text_id, all_orders):
        if not self.is_success(all_orders):
            return

        re_symbol = self.reformat_symbol(symbol)
        orders_to_cancel = []
        skip_price_used = False

        for order in all_orders:
            if order.get('symbol', '') != re_symbol:
                continue
            if order.get('tradeType', '').upper() != side.upper():
                continue

            order_price = float(order.get('price', 0))
            order_id = order.get('orderId', '')
            client_oid = order.get('origClientOrderId', '')

            if order_price == skip_price and not skip_price_used:
                skip_price_used = True
                continue

            if skip_text_id and (skip_text_id in order_id or skip_text_id in client_oid):
                continue

            orders_to_cancel.append(order_id)

        for i in range(0, len(orders_to_cancel), 5):
            batch = orders_to_cancel[i:i+5]
            for order_id in batch:
                self.cancel_order(symbol, order_id=order_id)
            sleep(0.5)

    def total_assets(self, skip_token=[]):
        try:
            wallet = self.get_account_wallet(0)
            if not self.is_success(wallet):
                raise Exception(wallet)

            total_usd = 0
            usdt_free = 0
            assets_dict = {}

            for balance in wallet.get('balances', []):
                currency = balance['asset'].upper()
                free = float(balance['free'])
                locked = float(balance['locked'])

                if currency in skip_token or (free == 0 and locked == 0):
                    continue

                if currency == 'USDT':
                    usdt_free = free
                    usd_value = free + locked
                else:
                    symbol = f"{currency}USDT"
                    price = self.get_price(symbol, True)
                    if price == 0:
                        continue
                    usd_value = (free + locked) * float(price)

                total_usd += usd_value
                assets_dict[currency] = [usd_value, free, locked]

            return total_usd, usdt_free, assets_dict

        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import json
    import orjson
    import os
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['LBANK_MAIN']
    client = LBankSpotSdk({
        'api_key': account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'debug': True,
    })
    print(client.get_bid_ask("BTCUSDT"))
    print(client.get_balance("USDT"))
    print(client.total_assets())

LBankSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
