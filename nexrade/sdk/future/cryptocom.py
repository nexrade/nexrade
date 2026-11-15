import os
import sys

import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.cryptocom import CryptocomFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '12h': '12h',
    '1d': '1D', '1D': '1D', '7D': '7D', '14D': '14D', '1M': '1M',
    'M1': '1m', 'M5': '5m', 'M15': '15m', 'M30': '30m',
    'H1': '1h', 'H2': '2h', 'H4': '4h', 'H12': '12h', 'D1': '1D',
}


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'supports_hedge': 'true',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'amount': (INVALID_SIZE, TRADE_ERROR),
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no order': (OPERATION_FAILED, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'null id and oid': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position size is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'post_only': (POST_ONLY_REJECTED, TRADE_ERROR),
        'quantity': (INVALID_SIZE, TRADE_ERROR),
        'size': (INVALID_SIZE, TRADE_ERROR),
        'would': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class CryptocomFutureSdk(Base):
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
        self.account_id = config.get('account_id', '')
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
            'get_all_orders': 60,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = CryptocomFutureApi("", "", timeout=self.timeout, scraping=self.scraping, proxies=self.proxies, testnet=self.testnet)
        self.session_auth = CryptocomFutureApi(self.api_key, self.secret, timeout=self.timeout, scraping=self.scraping, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = False

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if 'code' in json and json['code'] == 0:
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
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "insufficient" in err and "balance" in err:
#                 return self.skip_message
#             if "no position" in err:
#                 return self.skip_message
#             if "position size is zero" in err:
#                 return self.skip_message
#             if "minimum" in err and ("amount" in err or "quantity" in err or "size" in err):
#                 return self.skip_message
#             if "exceed" in err and "leverage" in err:
#                 return self.skip_message
#             if "post_only" in err and "would" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "not found" in err or "no order" in err:
#                 return self.skip_message
#             if "null id and oid" in err:
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── Symbol formatting ────────────────────────────────────────────────────
    def reformat_symbol(self, symbol):
        """Map canonical 'BTCUSDT' → crypto.com 'BTCUSD-PERP'.

        Also accepts the bare unified form that get_tickers_normalize()
        hands back — that helper runs symbols through clean_symbol, which
        strips the '-' and leaves 'BTCUSD-PERP' as 'BTCUSDPERP'. Without
        the PERP tail branch below that fell through to the generic
        'symbol + -PERP' and produced 'BTCUSDPERP-PERP', so every symbol
        coming out of a ticker list was unusable for klines/orders.
        """
        if not symbol:
            return symbol
        upper = symbol.upper()
        if '-PERP' in upper:
            return symbol
        if '_PERP' in upper:
            return symbol.replace('_PERP', '-PERP')
        if upper.endswith('PERP') and len(upper) > 4:
            return symbol[:-4] + '-PERP'
        if symbol.endswith('USDT'):
            return symbol[:-1] + '-PERP'
        if symbol.endswith('USDC') or symbol.endswith('USD'):
            return symbol + '-PERP'
        return symbol + '-PERP'

    @staticmethod
    def _perp_symbol(instrument):
        """Native perpetual name -> unified nexrade symbol.

        ``ACHUSD-PERP`` -> ``ACHUSDT``. crypto.com quotes its linear
        perps in USD, but the unified symbol form is USDT — the same
        convention ``get_precision`` already uses for its keys, so a
        ticker's symbol and the contract's precision entry name the same
        contract.
        """
        s = str(instrument or '').upper()
        for tail in ('-PERP', '_PERP'):
            if s.endswith(tail):
                s = s[:-len(tail)]
                break
        s = s.replace('-', '').replace('_', '')
        if s.endswith('USD') and len(s) > 3:
            s = s[:-3] + 'USDT'
        return s

    # ── Market data ──────────────────────────────────────────────────────────
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('result', 'data'), ('data',)],
            )
            out = []
            for r in records:
                try:
                    # Crypto.com futures: signed ``quantity`` carries side, but
                    # ``position_side`` is also explicit. No leverage field.
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instrument_name',),
                        size_keys=('quantity',),
                        side_keys=('side', 'position_side'),
                        entry_keys=('open_price', 'cost_open', 'entry_price'),
                        mark_keys=('mark_price', 'markPrice'),
                        leverage_keys=(),  # crypto.com futures don't expose leverage in position
                        notional_keys=('notional', 'position_value'),
                        margin_mode_keys=('margin_type',),
                        margin_mode_map={'isolated': 'isolated', 'cross': 'cross'},
                        ts_keys=('update_time',),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'depth': str(limit)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'depth': str(limit)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            book = response.get('result', {}).get('data', [])
            if not book:
                return self.error_message

            raw_bids = book[0].get('bids', [])
            raw_asks = book[0].get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'count': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Crypto.com Futures wraps trades in `{'code': 0, 'result': {'data': [...]}}`.
        Uses short keys: p/q/t/s. `t` is ms; `tn` is nanos.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('result', 'data')])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('p', trade.get('price', 0)))
                    quantity = float(trade.get('q', trade.get('qty',
                                      trade.get('quantity', trade.get('size',
                                      trade.get('amount', trade.get('sz', 0)))))))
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
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'depth': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                book = response.get('result', {}).get('data', [])
                if not book:
                    return 0
                bids = book[0].get('bids', [])
                asks = book[0].get('asks', [])
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol, 'depth': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                book = response.get('result', {}).get('data', [])
                if not book:
                    return 0, 0
                bids = book[0].get('bids', [])
                asks = book[0].get('asks', [])
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Trading ──────────────────────────────────────────────────────────────
    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned}{random_suffix}"

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            order_type = orderType.upper()
            force_lc = force.lower()
            tif_map = {
                'post_only': 'GOOD_TILL_CANCEL',
                'gtc': 'GOOD_TILL_CANCEL',
                'ioc': 'IMMEDIATE_OR_CANCEL',
                'fok': 'FILL_OR_KILL',
            }
            time_in_force = tif_map.get(force_lc, 'GOOD_TILL_CANCEL')
            if order_type == 'MARKET':
                time_in_force = 'IMMEDIATE_OR_CANCEL'
            if clientOid is None:
                prefix = 'MARKET' if order_type == 'MARKET' else 'LIMIT'
                clientOid = prefix + self.create_client_oid(symbol)
            params = {
                "instrument_name": re_symbol,
                "side": side.upper(),
                "type": order_type,
                "quantity": common.float_to_str(size),
                "client_oid": str(clientOid)[:36],
                "time_in_force": time_in_force,
            }
            if order_type == 'LIMIT':
                params["price"] = common.float_to_str(price)
            # crypto.com docs: REDUCE_ONLY/POST_ONLY are values inside the
            # exec_inst array, not standalone top-level fields. There is no
            # positionSide/hedge-mode field on this endpoint.
            exec_inst = []
            if order_type == 'LIMIT' and force_lc == 'post_only':
                exec_inst.append("POST_ONLY")
            if reduce:
                exec_inst.append("REDUCE_ONLY")
            if exec_inst:
                params["exec_inst"] = exec_inst
            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0 and (orderId is not None or clientOid is not None):
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['client_oid'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['instrument_name'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['client_oid'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        if orderId or clientOid:
            return self.cancel_order(symbol, orderId, clientOid)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument_name': re_symbol}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            response = self.session_auth.cancel_all_orders({})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """crypto.com leverage is account-wide, not per-symbol.
        ``symbol`` is accepted for interface compatibility but is unused by the API."""
        try:
            account_id = self.account_id
            if not account_id:
                wallet = self.get_account_wallet(self.delays.get('get_account_wallet', 100))
                if self.is_success(wallet):
                    data = wallet.get('result', {}).get('data', [])
                    if data:
                        account_id = data[0].get('account_id', '')
                        self.account_id = account_id
            params = {'leverage': int(leverage)}
            if account_id:
                params['account_id'] = account_id
            response = self.session_auth.change_account_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_instruments()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Crypto.com "/v1/public/get-tickers" wraps records in
        {"result": {"data": []}}. That feed is SHARED: it also returns
        spot instruments (ACH_USD) and dated futures (BTCUSD-270326),
        so this normalizer keeps only the ``-PERP`` swaps this SDK trades
        (a futures ticker board carrying spot books would be wrong on its
        own terms, and the spot BTC_USDT record would collide with the
        BTCUSDT perp key). Perp symbols are canonicalized by
        ``_perp_symbol``: ``ACHUSD-PERP`` -> ``ACHUSDT`` (USD-quoted perps
        take the unified USDT form).

        Crypto.com uses single-letter field names where a means the
        latest trade price, b is best bid, k is best ask, h/l are 24h
        high/low, v is base volume, vv is quote volume (value), c is
        the 24h change as a FRACTION (0.0065 = +0.65%; scaled by 100
        here so the unified priceChangePercent is in percent units),
        t is timestamp. There is no open field in this feed (c is a
        rolling 24h move, not vs the daily open), so openPrice /
        priceChange stay 0.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[("result", "data"), ("data",), ("result",)]
            )
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                instrument = str(r.get('i') or r.get('instrument_name')
                                 or r.get('symbol') or '')
                if not instrument.upper().endswith('-PERP'):
                    continue  # spot / dated / options — not this board
                record = dict(r)
                if record.get('c') is not None:
                    try:
                        record['c'] = float(record['c']) * 100.0
                    except (TypeError, ValueError):
                        record.pop('c', None)
                rec = self.normalize_ticker_record(
                    record,
                    symbol_keys=("i", "symbol", "instrument_name"),
                    last_keys=("lastPrice", "a", "last", "price"),
                    bid_keys=("bidPrice", "b", "bid", "best_bid"),
                    ask_keys=("askPrice", "k", "ask", "best_ask"),
                    high_keys=("highPrice", "h", "high"),
                    low_keys=("lowPrice", "l", "low"),
                    vol_keys=("volume", "v", "vol"),
                    quote_vol_keys=("quoteVolume", "vv", "quote_volume",
                                    "volValue"),
                    change_pct_keys=("priceChangePercent", "c", "changePct",
                                     "change_percent", "changeRate"),
                    ts_keys=("timestamp", "t", "time"),
                )
                if rec:
                    rec['symbol'] = self._perp_symbol(instrument)
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            tf = _TIMEFRAME_MAP.get(timeframe, timeframe)
            params = {
                'instrument_name': re_symbol,
                'timeframe': tf,
                'count': int(limit),
            }
            if start_time:
                params['start_ts'] = int(start_time)
            if end_time:
                params['end_ts'] = int(end_time)
            response = self.session_unauth.get_candlesticks(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('result', {}).get('data', [])
            normalized = []
            for c in candles:
                ts = int(c.get('t', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('o', 0)),
                    float(c.get('h', 0)),
                    float(c.get('l', 0)),
                    float(c.get('c', 0)),
                    float(c.get('v', 0)),
                    0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Tradable perpetual swaps keyed by the canonical symbol.

        Keys are derived from the native ``BTCUSD-PERP`` form: strip the
        ``-PERP`` tail and separators, and a plain ``USD`` tail becomes
        ``USDT`` (crypto.com quotes its linear perps in USD; callers pass
        BTCUSDT, which ``reformat_symbol`` maps back to ``BTCUSD-PERP``).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        ``mintradeUSDT`` is priced off the ticker feed (bid x qty tick);
        the ticker call always uses the long TTL — it only prices notionals.
        """
        def _precision_key(native):
            s = str(native or '').upper()
            for suffix in ('-PERP', '_PERP'):
                if s.endswith(suffix):
                    s = s[:-len(suffix)]
                    break
            s = s.replace('-', '').replace('_', '')
            if s.endswith('USD'):
                s += 'T'
            return s

        def create_symbol_lookup(tickers):
            return {item.get('i'): item for item in
                    (tickers.get('result') or {}).get('data', [])
                    if isinstance(item, dict)}

        def _process_symbol_info(info, ticker):
            price_tick = info.get('price_tick_size', '0')
            qty_tick = info.get('qty_tick_size', '0')
            try:
                price_precision = common.decimals_from_step(str(price_tick))
            except Exception:
                price_precision = int(info.get('quote_decimals', 0) or 0)
            try:
                qty_precision = common.decimals_from_step(str(qty_tick))
            except Exception:
                qty_precision = int(info.get('quantity_decimals', 0) or 0)
            try:
                max_lever = int(float(info.get('max_leverage', 1) or 1))
            except Exception:
                max_lever = 1
            qty_tick_f = float(qty_tick) if qty_tick else 0
            # contract_size is base coin per contract; qty_tick_size is only the
            # order-size step. They coincide on every live perp (contract_size
            # is "1"), but callers divide a coin quantity by sizeMultiplier to
            # reach a contract count, so
            # reading the lot step there is right only by coincidence.
            try:
                contract_size = float(info.get('contract_size', 0) or 0)
            except (TypeError, ValueError):
                contract_size = 0
            if contract_size <= 0:
                contract_size = qty_tick_f
            try:
                bid_price = float(ticker.get('b') or 0)
            except Exception:
                bid_price = 0
            # qty_tick_size is a LOT SIZE, not a minimum order — this prices
            # one tick, not the venue's real value floor, which crypto.com
            # publishes per tier and get-instruments does not carry. Left as
            # the one-tick estimate deliberately: too low a floor is
            # permissive (the exchange rejects), while inventing a constant
            # would block orders a floor of 0 would let through.
            min_trade_usdt = bid_price * qty_tick_f
            return {
                'mintradeUSDT': min_trade_usdt if min_trade_usdt > 0 else 0,
                'minLever': 1,
                'maxLever': max_lever,
                'maxtradingQty': None,
                'minStepQty': qty_tick_f,
                'minStepPrice': float(price_tick) if price_tick else 0,
                'qtyPrecision': qty_precision,
                'pricePrecision': price_precision,
                'sizeMultiplier': contract_size,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('inst_type') != 'PERPETUAL_SWAP':
                    continue
                if not info.get('tradable', False):
                    continue
                native = info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info, symbol_lookup.get(native, {}))
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = (symbol_details.get('result') or {}).get('data', [])
        symbol_lookup = {}
        tickers = self.get_tickers(9999)
        if isinstance(tickers, dict) and self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        # The canonical caller form can differ from the derived key (e.g.
        # BTCUSDT vs the exchange-native BTCUSD-PERP) — fall back to native
        # equality via the SDK's own symbol reformatting.
        reformat = self.reformat_symbol
        wanted_native = reformat(wanted)
        for key, native, entry in _entries():
            if reformat(str(native).upper()) == wanted_native:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_user_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Loops & helpers ──────────────────────────────────────────────────────

    def _extract_order_id(self, place_order_response):
        result = place_order_response.get('result') if isinstance(place_order_response, dict) else None
        if isinstance(result, dict):
            return result.get('order_id')
        return None

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                result = order.get('result', {})
                # result is a dict on the single-order envelope; guard anyway so
                # a batched list cannot raise out of this public method.
                if isinstance(result, dict):
                    status = result.get('status', '')
                    if status in ['CANCELED', 'FILLED', 'REJECTED', 'EXPIRED']:
                        break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        re_symbol = self.reformat_symbol(symbol)
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            for single_order in all_order.get('result', {}).get('data', []) or []:
                exec_inst = single_order.get('exec_inst', []) or []
                order_reduce = single_order.get('reduce_only', False) or 'REDUCE_ONLY' in exec_inst
                if single_order.get('instrument_name') != re_symbol:
                    continue
                if str(single_order.get('side', '')).upper() != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                price = single_order.get('limit_price') or single_order.get('price') or 0
                try:
                    if float(price) == float(skip_price):
                        continue
                except Exception:
                    pass
                orders_id.append(single_order.get('order_id'))
        if orders_id != []:
            for orderId in orders_id:
                if orderId:
                    self.cancel_order(symbol, orderId)
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not reduce)
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._extract_order_id(placeOrder))
            if self.is_success(orderStatus):
                status = orderStatus.get('result', {}).get('status', '')
                if status in ['ACTIVE', 'NEW', 'PENDING', 'FILLED']:
                    break
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._extract_order_id(placeOrder))
            if self.is_success(orderStatus):
                status = orderStatus.get('result', {}).get('status', '')
                if status in ['ACTIVE', 'NEW', 'PENDING', 'FILLED']:
                    break
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            params = {
                'new_price': common.float_to_str(newPrice),
                'new_quantity': common.float_to_str(newSize),
            }
            if orderId:
                params['order_id'] = str(orderId)
            elif clientOid:
                params['orig_client_oid'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "ioc"
            orderType = 'market'
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce, time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    @staticmethod
    def order_normalize(raw):
        """Normalize Crypto.com order response to unified dict.

        Input:  nested dict {code, result: {order_id, limit_price, status}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        result = raw.get("result")
        if not isinstance(result, dict) or "order_id" not in result:
            return None
        # The field is avg_price, not average_price — the old spelling never
        # matched, so every order reported its limit price as the average.
        # crypto.com sends avg_price as the STRING "0" until the order fills,
        # which is truthy, so a plain `or` fallback would return "0" rather
        # than the limit price. Treat every zero spelling as absent.
        avg_price = result.get("avg_price")
        try:
            avg_price = float(avg_price) if avg_price is not None else 0.0
        except (TypeError, ValueError):
            avg_price = 0.0
        if avg_price <= 0:
            avg_price = result.get("limit_price")
        return {
            "orderId": result.get("order_id"),
            "avgPrice": avg_price,
            "status": result.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('result', {}).get('status', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                cur_price = orderStatus.get('result', {}).get('limit_price') or 0
                try:
                    cur_price_f = float(cur_price)
                except Exception:
                    cur_price_f = 0
                if float(tempPrice) != cur_price_f:
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('result', {}).get('status', '')
                if status == 'FILLED':
                    break
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur_price = orderStatus.get('result', {}).get('limit_price') or 0
                try:
                    cur_price_f = float(cur_price)
                except Exception:
                    cur_price_f = 0
                if float(tempPrice) != cur_price_f:
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': int(limit)}
            if symbol:
                params['instrument_name'] = self.reformat_symbol(symbol)
            if startTime:
                params['start_time'] = int(startTime)
            if endTime:
                params['end_time'] = int(endTime)
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

CryptocomFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO