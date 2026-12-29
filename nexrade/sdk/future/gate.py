import math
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
from datetime import datetime, timedelta
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.base import Base
from nexrade.sdk.errors import (
    INSUFFICIENT_FUNDS, INSUFFICIENT_MARGIN, INVALID_ORDER, INVALID_COST, INVALID_SIZE,
    INVALID_PRICE, INVALID_LEVERAGE, AUTHENTICATION, BAD_SYMBOL, ORDER_NOT_FOUND,
    ORDER_CLOSED, POSITION_NOT_FOUND, REDUCE_ONLY_REJECTED, RISK_LIMIT_EXCEEDED,
    PERMISSION_DENIED, OPERATION_FAILED,
    TRADE_ERROR, CANCEL_ERROR, GENERAL_ERROR,
)
import re
import random
from nexrade.api.gate import GateSpotApi, GateFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '8h': 480, '12h': 720,
    '1d': 1440, '1w': 10080
}

# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
EXCHANGE_INFO = {
    'exchange': 'gate',
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'sizeMultiplier',  # base-asset units per contract
    'supports_hedge': False,
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
    },
    'exceptions': {
        # Balance (specific labels before the broad funds keys)
        'futures_balance_not_enough':   (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient_available':       (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'balance_not_enough':           (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Reduce-only / position state
        'reduce_exceeded':              (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'increase_position':            (INVALID_ORDER, TRADE_ERROR),
        'position_not_enough':          (POSITION_NOT_FOUND, TRADE_ERROR),
        'position_empty':               (POSITION_NOT_FOUND, TRADE_ERROR),
        'position_in_close':            (POSITION_NOT_FOUND, TRADE_ERROR),
        'position_in_liquidation':      (OPERATION_FAILED, TRADE_ERROR),
        'liquidate_immediately':        (INSUFFICIENT_MARGIN, TRADE_ERROR),
        # Risk limits ('risk_limit' covers RISK_LIMIT_EXCEEDED / _NOT_MULTIPLE / _TOO_HIGH / _TOO_LOW)
        'risk_limit':                   (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        # Params / sizing / pricing (specific labels before broad text keys)
        'invalid_param_value':          (INVALID_ORDER, TRADE_ERROR),
        'size_too_large':               (INVALID_SIZE, TRADE_ERROR),
        'size_too_small':               (INVALID_SIZE, TRADE_ERROR),
        'quantity_not_enough':          (INVALID_SIZE, TRADE_ERROR),
        'invalid size with close-order': (INVALID_SIZE, TRADE_ERROR),
        'the minimum is 1 usdt':        (INVALID_COST, TRADE_ERROR),
        'price_too_deviated':           (INVALID_PRICE, TRADE_ERROR),
        'price_over_liquidation':       (INVALID_PRICE, TRADE_ERROR),
        'price_over_bankrupt':          (INVALID_PRICE, TRADE_ERROR),
        'price_threshold_exceeded':     (INVALID_PRICE, TRADE_ERROR),
        'too_many_orders':              (INVALID_ORDER, TRADE_ERROR),
        # Symbols / contracts
        'contract_not_found':           (BAD_SYMBOL, GENERAL_ERROR),
        'contract_in_delisting':        (BAD_SYMBOL, GENERAL_ERROR),
        # Broad text keys (last — they substring-match everything above)
        'insufficient':                 (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'balance':                      (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'minimum':                      (INVALID_COST, TRADE_ERROR),
        'leverage':                     (INVALID_LEVERAGE, TRADE_ERROR),
        # Auth / global blocks
        "'_http_status': 401":          (AUTHENTICATION, GENERAL_ERROR),
        'unauthorized':                 (AUTHENTICATION, GENERAL_ERROR),
        'authentication_failed':        (AUTHENTICATION, GENERAL_ERROR),
        'invalid_credentials':          (AUTHENTICATION, GENERAL_ERROR),
        'invalid_key':                  (AUTHENTICATION, GENERAL_ERROR),
        'invalid_signature':            (AUTHENTICATION, GENERAL_ERROR),
        'request_expired':              (AUTHENTICATION, GENERAL_ERROR),
        'ip_forbidden':                 (AUTHENTICATION, GENERAL_ERROR),
        'read_only':                    (PERMISSION_DENIED, GENERAL_ERROR),
        'forbidden':                    (PERMISSION_DENIED, GENERAL_ERROR),
        'account_locked':               (AUTHENTICATION, GENERAL_ERROR),
        'user_not_found':               (AUTHENTICATION, GENERAL_ERROR),
        # Order lifecycle
        'order_not_found':              (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order not found':              (ORDER_NOT_FOUND, CANCEL_ERROR),
        'client_id_not_found':          (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_not_owned':              (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_closed':                 (ORDER_CLOSED, CANCEL_ERROR),
        'order_cancelled':              (ORDER_CLOSED, CANCEL_ERROR),
    },
    # Deliberately omitted -> retry (re-price loops & transient states):
    # ORDER_POC_IMMEDIATE / POC_FILL_IMMEDIATELY (post-only immediate),
    # TOO_MANY_REQUESTS / TOO_FAST (rate limit), TOO_BUSY / SERVER_ERROR / INTERNAL.
}


class GateFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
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
            'get_order': 30,
            'get_history_orders': 100,
            'total_assets': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = GateFutureApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = GateFutureApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        # Gate's dual-mode (hedge) uses the same signed-size convention as
        # one-way mode (buy=+size, sell=-size; see place_order) -- there is
        # no separate positionSide/posSide field to derive, so this flag is
        # tracked only for interface consistency with the other exchange
        # SDKs. https://www.gate.com/docs/developers/apiv4/en/futures
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        if self.create_symbol_details:
            self.load_symbols()

    def reformat_symbol(self, symbol):
        """Map between canonical (``BTCUSDT``) and Gate native (``BTC_USDT``)."""
        if not symbol:
            return symbol
        s = str(symbol).upper()
        if '_' in s:
            # Already native or reverse: BTC_USDT → BTCUSDT
            return symbol
        return re.sub(r"(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", s)

    def is_success(self, json):
        if isinstance(json, dict):
            if 'label' in json and 'message' in json:
                return False
            # if 'label' in json and json['label'] in ['INVALID_REQUEST', 'INVALID_ARGUMENT', 'AUTHENTICATION_FAILED', 'INSUFFICIENT_BALANCE', 'INSUFFICIENT_AVAILABLE', 'TOO_MANY_REQUESTS', 'ORDER_POC_IMMEDIATE', 'POSITION_NOT_ENOUGH']:
            #     return False
            return True
        if isinstance(json, list):
            return True
        if 'bids' in json and 'asks' in json:
            if json['bids'] == None:
                return False
            return len(json['bids']) > 0
        if isinstance(json, list) and len(json) > 0:
            if 'create_time' in json[0]:
                return True
            if len(json[0]) == 8:
                return True
            if 'id' in json[0]:
                return True
            if 'currency_pair' in json[0]:
                return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")
    # def _default_handle_error(self, func, error, params=None, *args, **kwargs):
    #     if self.is_show_error:
    #         mess = f"*ERROR* {func} | {error}"
    #         if html_error := self.extract_html_error(error):
    #             mess += f" | html_error={html_error}"
    #         if params:
    #             mess += f" | params={params}"
    #         self.log(mess)
    #     if func == 'get_price':
    #         return 0
    #     elif func == 'get_bid_ask':
    #         return 0, 0
    #     elif func == 'place_order':
    #         err = str(error)
    #         if "ORDER_POC_IMMEDIATE" in err:
    #             return self.error_message
    #         if "BALANCE_NOT_ENOUGH" in err or "Insufficient" in err or "balance" in err.lower():
    #             return self.skip_message
    #         if "reduce_exceeded" in err.lower():
    #             return self.skip_message

    #         if "INVALID_PARAM_VALUE" in err:
    #             return self.skip_message
    #         if "The minimum is 1 USDT" in err or "minimum" in err.lower():
    #             return self.skip_message
    #         if "invalid size with close-order" in err:
    #             return self.skip_message
    #         if "No position" in err or "position is available" in err or "POSITION_NOT_ENOUGH" in err:
    #             return self.skip_message
    #         if "leverage" in err.lower():
    #             return self.skip_message
    #         if "'_http_status': 401" in err.lower():
    #             return self.skip_message
    #     elif func == 'cancel_order':
    #         if "Order not found" in str(error):
    #             return self.skip_message
    #         if "'_http_status': 401" in str(error):
    #             return self.skip_message
    #     elif func == 'cancel_orders':
    #         if "Order not found" in str(error):
    #             return self.skip_message
    #         if "'_http_status': 401" in str(error):
    #             return self.skip_message
    #     if self.debug == False:
    #         sleep(random.randint(self.error_waiting, self.error_waiting * 2))
    #     return self.error_message
    
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.list_positions()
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
            records = self.unwrap_positions_response(raw)
            out = []
            for r in records:
                try:
                    # Gate futures uses signed ``size``; sign carries the side.
                    # Gate has no explicit ``side`` field in position payloads,
                    # so side_from_sign must stay True (the default).
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('contract',),
                        notional_keys=('value', 'position_value', 'notional'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, precision='step0', delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract': re_symbol, 'limit': limit}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract': re_symbol, 'limit': limit}
            response = self.session_unauth.get_order_book(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])

            bids = sorted([[float(e['p']), float(e['s'])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e['p']), float(e['s'])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract': re_symbol, 'limit': 1}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response) and len(response) > 0:
                return response[0]
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Read the current rate and next settlement from a single contract."""
        try:
            raw = self.session_unauth.get_contract(self.reformat_symbol(symbol))
            if not isinstance(raw, dict) or not self.is_success(raw) or raw.get('funding_rate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(raw['funding_rate']),
                'next_funding_time': self._next_funding_ms(raw.get('funding_next_apply')),
                'mark_price': self._as_float(raw.get('mark_price')),
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_trades({'contract': re_symbol, 'limit': limit})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Gate.io Futures uses the same trade shape as Gate.io Spot:
        {id, create_time_ms, contract, price, size, side}.
        NOTE: `size` is a SIGNED integer on Gate futures — positive for
        buy, negative for sell — so we take its absolute value as the qty.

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
                    # Gate.io timestamp may be in seconds or milliseconds (create_time_ms is always ms).
                    timestamp = float(trade.get('create_time_ms', trade.get('create_time', 0)))
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp = timestamp * 1000

                    # Gate futures public trades carry NO `side` field; the
                    # taker side is encoded as the sign of `size` (buy=+,
                    # sell=-). A negative size == a sell-side (maker was buyer).
                    raw_size = float(trade.get('size', 0))
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        # size is signed (buy=+, sell=-); magnitude is the qty.
                        'quantity': abs(raw_size),
                        'timestamp': int(timestamp),
                        'is_buyer_maker': raw_size < 0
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
            params = {'contract': re_symbol, 'limit': 10}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                if not response.get('asks') or not response.get('bids'):
                    return 0
                if len(response['asks'][0]['p']) == 0 or len(response['bids'][0]['p']) == 0:
                    return 0
                bid = float(response['bids'][0]['p'])
                ask = float(response['asks'][0]['p'])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                if is_ask:
                    return ask
                else:
                    return bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract': re_symbol, 'limit': 10}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                if not response.get('asks') or not response.get('bids'):
                    return 0, 0
                if len(response['asks'][0]['p']) == 0 or len(response['bids'][0]['p']) == 0:
                    return 0, 0
                bid = float(response['bids'][0]['p'])
                ask = float(response['asks'][0]['p'])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"t-{cleaned_strategy}{random_suffix}"[:29]
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"t-{cleaned_symbol}{random_suffix}"[:29]

    '''Support hedge-mode'''
    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='crossed', clientOid=None):
        try:
            if int(size) == 0 and not reduce:
                return self.skip_message
            if side.lower() == 'sell':
                order_size = -abs(int(size))
            else:
                order_size = abs(int(size))
            tif_map = {
                'post_only': 'poc',
                'gtc': 'gtc',
                'ioc': 'ioc',
                'fok': 'fok'
            }
            tif = tif_map.get(force, 'gtc')
            if clientOid is None:
                clientOid = self.create_client_oid(symbol)
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'contract': re_symbol,
                'size': order_size,
                'tif': tif,
                'text': clientOid,
                'reduce_only': reduce,
                'close': False
            }
            if orderType == 'limit':
                params['price'] = str(price)
            else:
                params['price'] = '0'
            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            if orderId is not None:
                response = self.session_auth.get_order(str(orderId))
            else:
                raise Exception("Order ID required for Gate.io")
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId), response, 300)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'contract': re_symbol,
                'status': 'open',
                'limit': '100'
            }
            response = self.session_auth.list_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            results = []
            if len(orderId) > 0:
                for oid in orderId:
                    result = self.session_auth.cancel_order(str(oid))
                    results.append(result)
            else:
                raise Exception("Gate.io cancel by clientOid not supported")
            for result in results:
                if self.is_success(result):
                    return {'code': '200000', 'data': results}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, is_closs=True):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract': re_symbol}
            if is_closs:
                params['cross_leverage_limit'] = leverage
                params['leverage'] = 0
            else:
                params['leverage'] = leverage
            response = self.session_auth.update_position_leverage(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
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
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Gate futures "/api/v4/futures/{settle}/tickers" returns a plain list
        (no envelope). Symbols are like BTC_USDT; clean_symbol strips _
        so the unified symbol is BTCUSDT. change_percentage is already a
        percent (e.g. -1.44 = -1.44%); volume_24h is CONTRACT units,
        volume_24h_base is base volume and volume_24h_quote is quote volume.

        Join contracts by native name to add funding_rate (fraction) and
        next_funding_time (epoch ms) together, plus mark_price if positive.
        Unavailable contracts or invalid funding never suppress the book.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            def _contracts():
                try:
                    rows = self.session_unauth.get_contracts()
                    return {c['name']: c for c in rows if isinstance(c, dict)
                            and isinstance(c.get('name'), str) and c['name']}
                except Exception:
                    # Funding is supplementary; a failed fetch must not lose tickers.
                    return {}

            def _finite(value):
                if isinstance(value, bool):
                    return None
                try:
                    number = float(value)
                    return number if math.isfinite(number) else None
                except (TypeError, ValueError, OverflowError):
                    return None

            raw, contracts = run_parallel(lambda: self.get_tickers(delay), _contracts)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                symbol = r.get('contract')
                if symbol:
                    r = {**r, 'symbol': self.clean_symbol(symbol)}
                # Gate returns change_percentage already as a percent value
                # (e.g. "-7.45" = -7.45%), so feed it straight through without
                # rescaling. https://www.gate.com/docs/developers/apiv4/en/
                # volume_24h is CONTRACT units; volume_24h_base is base
                # volume, volume_24h_quote is quote volume.
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol', 'contract'),
                    # Gate futures names top-of-book/24h-ranges differently
                    # from every other venue: highest_bid / lowest_ask /
                    # high_24h / low_24h. Neither defaults nor 'bid'/'ask'
                    # style keys exist in this feed, so without these
                    # overrides bidPrice/askPrice come back 0 and the board
                    # is useless for cross-venue pairing.
                    bid_keys=('highest_bid', 'bidPrice', 'bid', 'b',
                              'bestBidPrice', 'best_bid', 'buy',
                              'bid1Price', 'bidPx', 'bidPr', 'bestBid'),
                    ask_keys=('lowest_ask', 'askPrice', 'ask', 'a',
                              'bestAskPrice', 'best_ask', 'sell',
                              'ask1Price', 'askPx', 'askPr', 'bestAsk'),
                    high_keys=('high_24h', 'highPrice', 'high', 'h'),
                    low_keys=('low_24h', 'lowPrice', 'low', 'l'),
                    vol_keys=('volume', 'volume_24h_base', 'volume_24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'volume_24h_quote',
                                    'amount', 'qv'),
                    change_pct_keys=('change_percentage', 'priceChangePercent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if rec:
                    contract = contracts.get(symbol)
                    if contract is not None:
                        # Use a single contract snapshot, never the indicative rate.
                        rate = _finite(contract.get('funding_rate'))
                        payment = self._next_funding_ms(contract.get('funding_next_apply'))
                        if rate is not None and payment:
                            rec.update(funding_rate=rate, next_funding_time=payment)
                            mark = _finite(contract.get('mark_price'))
                            if mark is not None and mark > 0:
                                rec['mark_price'] = mark
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            # Gate futures candlesticks expect named intervals
            # (10s,1m,5m,15m,30m,1h,4h,8h,1d,7d); minute strings like
            # "120m"/"240m" are rejected for hour+ timeframes.
            native_interval_map = {
                '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
                '1h': '1h', '4h': '4h', '8h': '8h',
                '1d': '1d', '1w': '1w'
            }
            native_interval = native_interval_map.get(timeframe, '1m')
            from_time = int(start_time / 1000)
            to_time = int(end_time / 1000)
            re_symbol = self.reformat_symbol(symbol)
            candlestick_params = {
                'contract': re_symbol,
                'interval': native_interval,
                'from_time': from_time,
                'to_time': to_time
            }
            response = self.session_unauth.get_candlesticks(candlestick_params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            end_ms = self._to_ms(end_time) or int(datetime.now().timestamp() * 1000)
            if start_time is None:
                granularity = _TIMEFRAME_MAP[timeframe]
                start_ms = end_ms - granularity * 60 * 1000 * int(limit)
            else:
                start_ms = self._to_ms(start_time)

            native_interval_map = {
                '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
                '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
                '1d': '1d', '1w': '1w'
            }
            native_interval = native_interval_map.get(timeframe, '1m')
            from_time = int(start_ms / 1000)
            to_time = int(end_ms / 1000)
            re_symbol = self.reformat_symbol(symbol)
            candlestick_params = {
                'contract': re_symbol,
                'interval': native_interval,
                'from_time': from_time,
                'to_time': to_time
            }
            response = self.session_unauth.get_candlesticks(candlestick_params)
            if not self.is_success(response) or not isinstance(response, list):
                return self.error_message
            normalized = []
            for c in response:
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
        """Precision map keyed by the unified symbol (BTCUSDT — the native
        BTC_USDT loses its underscore).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.

        NOTE: the entry field spellings (``minTradeUSDT``,
        ``maxTradingQty``, ``orderSizeMin``/``orderSizeMax``) are Gate's
        historical ones — bots read them directly, so only the map keys are
        unified here.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            return {
                'minTradeUSDT': float(info.get('quanto_multiplier', 1)) * float(info.get('index_price', 1)),
                'minLever': int(info.get('leverage_min', 1)),
                'maxLever': int(info.get('leverage_max', 100)),
                'maxTradingQty': float(info.get('order_size_max', 1000000)),
                'minStepQty': float(info.get('quanto_multiplier', 0.1)),
                'minStepPrice': float(info.get('order_price_round', 0.1)),
                'qtyPrecision': len(common.float_to_str(info.get('quanto_multiplier', '0.1')).split('.')[-1]),
                'pricePrecision': len(common.float_to_str(info.get('order_price_round', '0.1')).split('.')[-1]),
                'sizeMultiplier': float(info.get('quanto_multiplier', 1)),
                'tickSize': float(info.get('tick_size', 0.1)),
                'orderSizeMin': float(info.get('order_size_min', 1)),
                'orderSizeMax': float(info.get('order_size_max', 1000000))
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('name', info.get('symbol', ''))
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, list) or not self.is_success(symbol_details):
            return config
        items = symbol_details
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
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
            response = self.session_auth.get_account()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if order.get('status') == 'cancelled':
                    break
            cancel_status = self.cancel_orders(symbol, [orderid])
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self):
        try:
            result_cancel = self.session_auth.cancel_all_orders({})
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            orders = all_order if isinstance(all_order, list) else []
            for single_order in orders:
                order_size = single_order.get('size', 0)
                order_is_buy = order_size > 0
                order_side = 'BUY' if order_is_buy else 'SELL'
                order_reduce = single_order.get('is_close', False) or single_order.get('is_reduce_only', False)
                if single_order.get('contract').replace("_","") != symbol:
                    continue
                if order_side.upper() != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price', 0)) == skip_price:
                    continue
                orders_id.append(single_order.get('id'))
        if orders_id:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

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
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or 'id' not in placeOrder:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['open', 'finished']:
                    break
                elif status in ['cancelled']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            if self.is_success(placeOrder):
                orderStatus = self.get_order(symbol, placeOrder['id'])
                if self.is_success(orderStatus):
                    status = orderStatus.get('status', '')
                    if status in ['open', 'finished']:
                        break
                    elif status in ['cancelled']:
                        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Gate.io doesn't support order modification - need to cancel and recreate"""
        try:
            if orderId:
                cancel_result = self.session_auth.cancel_order(str(orderId))
            else:
                raise Exception("Order ID required for Gate.io")
            if not self.is_success(cancel_result):
                return self.error_message
            return {'code': '200000', 'msg': 'Order cancelled. Place new order separately.'}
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
        """Normalize Gate.io order response to unified dict.

        Input:  flat dict {id, price, status} (no wrapper)
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   Gate uses 'finished' for filled status.
        """
        if not isinstance(raw, dict):
            return None
        oid = raw.get("id")
        if oid is None:
            return None
        # Compute avg fill price: prefer fill_price, fallback to trade_value/size
        avg_px = raw.get("fill_price") or raw.get("price")
        if (not avg_px or float(avg_px) == 0):
            try:
                tv = float(raw.get("trade_value", 0))
                sz = float(raw.get("size", 0))
                if tv > 0 and sz > 0:
                    avg_px = str(tv / abs(sz))
            except (ValueError, TypeError, ZeroDivisionError):
                pass
        return {
            "orderId": oid,
            "avgPrice": avg_px,
            "status": raw.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'finished':
                    return orderStatus
                elif status in ['cancelled']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if placeOrder.get('id') and float(tempPrice) != float(orderStatus['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['id'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                tempStatus = orderStatus.get('status', '')
                if tempStatus == 'finished':
                    break
                elif tempStatus in ['cancelled']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if placeOrder.get('id') and float(tempPrice) != float(orderStatus['price']):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, placeOrder['id'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol) if symbol else self._user_key("all")
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            params['limit'] = limit
            response = self.session_auth.get_position_close(params)
            if self.is_success(response):
                cache_key = self._user_key(symbol) if symbol else self._user_key("all")
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

GateFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
