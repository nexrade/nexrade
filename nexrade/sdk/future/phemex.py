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
from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.phemex import PhemexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 60, '5m': 300, '15m': 900, '30m': 1800,
    '1h': 3600, '4h': 14400, '1d': 86400,
    '1w': 604800, '1M': 2592000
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
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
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
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'position is available': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class PhemexFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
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
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}

        # Phemex uses different price scales for different symbols
        # BTCUSD, ETHUSD etc use Ep (price scale 10^-4)
        # Linear contracts use Rp (price scale 10^-8)
        self.price_scale = {}
        self.qty_scale = {}

        self.session_unauth = PhemexFutureApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = PhemexFutureApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        if isinstance(json, dict):
            if 'code' in json:
                if json['code'] == 0:
                    return True
            if 'error' in json:
                if json['error'] is None:
                    return True
            if 'data' in json:
                return True
        return False

    def log(self, message=""):
        """Short function for logging or printing messages."""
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
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "insufficient" in err or "balance" in err:
#                 return self.skip_message
#             if "no position" in err or "position is available" in err:
#                 return self.skip_message
#             if "minimum" in err:
#                 return self.skip_message
#             if "leverage" in err:
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def convert_to_scaled_price(self, price, symbol):
        """Convert price to scaled integer for Phemex API"""
        if symbol not in self.price_scale:
            return str(price)
        scale = self.price_scale[symbol]
        return str(int(float(price) * (10 ** scale)))

    def convert_from_scaled_price(self, price_scaled, symbol):
        """Convert scaled price from Phemex API to float"""
        if symbol not in self.price_scale:
            return float(price_scaled)
        scale = self.price_scale[symbol]
        return float(price_scaled) / (10 ** scale)

    def convert_to_scaled_qty(self, qty, symbol):
        """Convert quantity to scaled integer for Phemex API"""
        if symbol not in self.qty_scale:
            return str(qty)
        scale = self.qty_scale[symbol]
        return str(int(float(qty) * (10 ** scale)))

    def convert_from_scaled_qty(self, qty_scaled, symbol):
        """Convert scaled quantity from Phemex API to float"""
        if symbol not in self.qty_scale:
            return float(qty_scaled)
        scale = self.qty_scale[symbol]
        return float(qty_scaled) / (10 ** scale)

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'currency': 'USDT'}
            response = self.session_auth.get_positions(params)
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
                raw, candidate_paths=[('data', 'positions'), ('data',)],
            )
            out = []
            for r in records:
                try:
                    # Phemex: size is unsigned; side is explicit Buy/Sell.
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('size', 'sizeRq'),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'bought': 'long', 'sold': 'short', 'buy': 'long', 'sell': 'short'},
                        entry_keys=('avgEntryPrice', 'avgEntryPriceRp', 'openPrice'),
                        mark_keys=('markPrice', 'markPriceRp'),
                        leverage_keys=('leverage', 'leverageRr'),
                        pnl_keys=('unRealisedPnlRv', 'unrealisedPnl'),
                        notional_keys=('value', 'valueRv'),
                        margin_mode_keys=('marginMode',),
                        margin_mode_map={'Cross': 'cross', 'Isolated': 'isolated'},
                        ts_keys=('updatedTime', 'uTime', 'update_time', 'updateTime', 'ctime', 'timestamp', 'mtime'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            # Extract from nested structure
            book = None
            if 'result' in response:
                if 'book' in response['result']:
                    book = response['result']['book']
                elif 'orderbook_p' in response['result']:
                    book = response['result']['orderbook_p']

            if not book:
                return self.error_message

            raw_bids = book.get('bids', [])
            raw_asks = book.get('asks', [])

            # Get price scale for this symbol. Modern USDT-margined perpetuals
            # (PerpetualV2) report priceScale=0 (plain decimal priceRp, no
            # scaling) — that's the common case here, so default to 0 rather
            # than assuming legacy Ep-scaled contracts when get_precision()
            # hasn't populated self.price_scale yet.
            scale = self.price_scale.get(symbol, 0)
            price_div = 10 ** scale

            # Convert scaled prices to float
            bids = sorted([[float(e[0]) / price_div, float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]) / price_div, float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {"symbol": symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Use the linear ticker; its timestamp is a quote time, not settlement."""
        try:
            raw = self.session_unauth.get_ticker_24hr({'symbol': symbol})
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('result')
            if not isinstance(data, dict) or 'fundingRateRr' not in data:
                return self.error_message
            return {
                'funding_rate': float(data['fundingRateRr']),
                'next_funding_time': 0,
                'mark_price': float(data.get('markRp') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"symbol": symbol}
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Phemex Futures' public endpoint returns
        `{'error': null, 'result': {'trades_p': [[ts_ns, side, priceEp, sizeRq], ...]}}`.
        Each trade is a positional 4-tuple: [timestamp_ns, side, price_scaled, size_scaled].
        Price and size are scaled by 1e8; taker side in [Buy, Sell] (case-sensitive).

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Public Phemex envelope: result.trades_p is the list of positional tuples.
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('result', 'trades_p'), ('result', 'trades')]
            )
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Positional array: [timestamp_ns, side, price_scaled, size_scaled]
                    if isinstance(trade, (list, tuple)) and len(trade) >= 4:
                        ts_ns = int(trade[0])
                        side = trade[1]
                        # On the public `/md/v2/trade` endpoint, price and size
                        # are passed as plain decimal numbers (no 1e8 scaling).
                        # Use the dict fallback path to handle both shapes.
                        try:
                            price = float(trade[2])
                            quantity = float(trade[3])
                        except (TypeError, ValueError):
                            price = float(trade[2]) / 1e8
                            quantity = float(trade[3]) / 1e8
                        timestamp = ts_ns // 1_000_000 if ts_ns > 10**12 else ts_ns
                    else:
                        # Fallback to dict form (older or alternate endpoint)
                        ts_ns = int(trade.get('transTime', trade.get('time',
                                      trade.get('timestamp', 0))))
                        price = float(trade.get('price', 0)) / 1e8
                        quantity = float(trade.get('size', trade.get('qty', 0))) / 1e8
                        side = trade.get('side', 'Buy')
                        timestamp = ts_ns // 1_000_000 if ts_ns > 10**12 else ts_ns

                    is_buyer_maker = (str(side).lower() == 'sell')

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
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                book = None
                if 'result' in response:
                    if 'orderbook_p' in response['result']:
                        book = response['result']['orderbook_p']
                    elif 'book' in response['result']:
                        book = response['result']['book']
                if book:
                    if not book.get('asks') or not book.get('bids'):
                        return 0
                    bid = float(book['bids'][0][0])
                    ask = float(book['asks'][0][0])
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
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                book = None
                if 'result' in response:
                    if 'orderbook_p' in response['result']:
                        book = response['result']['orderbook_p']
                    elif 'book' in response['result']:
                        book = response['result']['book']
                if book:
                    if not book.get('asks') or not book.get('bids'):
                        return 0, 0
                    bid = float(book['bids'][0][0])
                    ask = float(book['asks'][0][0])
                    if bid >= ask:
                        return 0, 0
                    self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                    return bid, ask
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='crossed', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            time_in_force_map = {
                'post_only': 'PostOnly',
                'gtc': 'GoodTillCancel',
                'ioc': 'ImmediateOrCancel',
                'fok': 'FillOrKill'
            }
            time_in_force = time_in_force_map.get(force, 'GoodTillCancel')
            ord_type = 'Market' if orderType == 'market' else 'Limit'
            prefix = 'MARKET' if orderType == 'market' else 'LIMIT'
            if clientOid is None:
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            params = {
                "symbol": symbol,
                "side": side.capitalize(),
                "orderQtyRq": str(size),
                "ordType": ord_type,
                "reduceOnly": reduce,
                "timeInForce": time_in_force,
                "clOrdID": clientOid,
            }
            if ord_type == 'Limit':
                params['priceRp'] = str(price)
            if hedged:
                if reduce:
                    pos_side = 'Short' if side.lower() == 'buy' else 'Long'
                else:
                    pos_side = 'Long' if side.lower() == 'buy' else 'Short'
                params['posSide'] = pos_side
            else:
                params['posSide'] = 'Merged'
            response = self.session_auth.place_order(params)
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
            params = {"symbol": symbol}
            if orderId is not None:
                params['orderID'] = str(orderId)
            elif clientOid is not None:
                params['clOrdID'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"symbol": symbol}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            if len(orderId) > 0:
                order_ids = ','.join(str(oid) for oid in orderId)
                params = {'symbol': symbol, 'orderID': order_ids, 'posSide': 'Merged'}
                result = self.session_auth.bulk_cancel_orders(params)
                if self.is_success(result):
                    return result
            elif len(clientOid) > 0:
                cl_order_ids = ','.join(str(coid) for coid in clientOid)
                params = {'symbol': symbol, 'clOrdID': cl_order_ids, 'posSide': 'Merged'}
                result = self.session_auth.bulk_cancel_orders(params)
                if self.is_success(result):
                    return result
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {"symbol": symbol, "leverageRr": str(leverage)}
            response = self.session_auth.change_position_leverage(params)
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
            response = self.session_auth.get_products()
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
            response = self.session_unauth.get_ticker_24hr_all()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Phemex "/md/v3/ticker/24hr/all" returns {"error": null, "id": 0,
        "result": [...]} - the array sits at result, not under data.
        Legacy /public/products wraps the list under data.perpProductsV2
        (or data.products).

        Note: Phemex scales prices and quantities by per-symbol priceScale /
        qtyScale. We keep the raw scaled values in the output. Callers can
        scale them by 10 ** (-price_scale[symbol]) when they need
        human-readable numbers.

        Two live-verified traps in the v3 24hr feed (2026-11-02):

        * The Rv/Rq suffixes LIE here. Despite the "Rv = volume /
          Rq = quote-volume" convention, ``volumeRq`` is the BASE coin
          amount and ``turnoverRv`` is the QUOTE (USDT) turnover —
          ``volumeRq * last == turnoverRv`` holds across symbols
          (BTC: 606.6 BTC vs 47.4M USDT). Mapping them the way the
          suffixes suggest swaps the two.
        * ``timestamp`` is NANOSECONDS (1.79e18); normalized to ms here
          like kucoin's ts guard.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            def _funding():
                # One ticker call leaves room for at most two funding pages.
                quotes = {}
                for page in (1, 2):
                    try:
                        response = self.session_unauth.get_real_funding_rates(
                            {'symbol': 'ALL', 'pageNum': page, 'pageSize': 1000})
                        if not isinstance(response, dict) or response.get('code') != 0:
                            break
                        data = response.get('data') or {}
                        rows = data.get('rows')
                        if not isinstance(rows, list) or not rows:
                            break
                        for row in rows:
                            if (isinstance(row, dict) and isinstance(row.get('symbol'), str)
                                    and row['symbol']):
                                quotes[row['symbol']] = row
                        if len(rows) >= int(data.get('total') or 0):
                            break
                    except Exception:
                        # A failed page must not discard the book or earlier quotes.
                        break
                return quotes

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[("result",), ("data",)]
            )
            if not records and isinstance(raw, dict) and isinstance(raw.get("data"), dict):
                records = (
                    raw["data"].get("perpProductsV2")
                    or raw["data"].get("products")
                    or []
                )
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                record = dict(r)
                # Preserve integer precision even when the feed serializes ns as text.
                ts = record.get('timestamp')
                if isinstance(ts, str) and ts.strip().isascii() and ts.strip().isdigit():
                    ts = int(ts.strip())
                if isinstance(ts, (int, float)) and ts > 10 ** 17:
                    record['timestamp'] = int(ts) // 10 ** 6   # ns -> ms
                rec = self.normalize_ticker_record(
                    record,
                    last_keys=("lastPrice", "lastRp", "last", "price"),
                    bid_keys=("bidPrice", "bidRp", "bestBidPrice", "bid"),
                    ask_keys=("askPrice", "askRp", "bestAskPrice", "ask"),
                    open_keys=("openPrice", "openRp", "open"),
                    high_keys=("highPrice", "highRp", "high"),
                    low_keys=("lowPrice", "lowRp", "low"),
                    vol_keys=("volume", "volumeRq", "v"),
                    quote_vol_keys=("quoteVolume", "turnoverRv", "amount", "qv"),
                    ts_keys=("timestamp", "ts", "t"),
                )
                if rec:
                    quote = funding.get(r.get('symbol'))
                    if quote:
                        # nextfundingTime (lowercase f) is absolute, not the countdown.
                        self._attach_ticker_funding(
                            rec, quote.get('fundingRate'), quote.get('nextfundingTime'),
                            r.get('markRp'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            timeframe_map = {
                '1m': 60, '5m': 300, '15m': 900, '30m': 1800,
                '1h': 3600, '4h': 14400, '1d': 86400,
                '1w': 604800, '1M': 2592000
            }
            resolution = timeframe_map.get(timeframe, 60)
            params = {"symbol": symbol, "resolution": resolution, "limit": limit}
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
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
            data = response.get('data', {}) or {}
            rows = data.get('rows', []) if isinstance(data, dict) else []
            # See get_orderbook_normalize: PerpetualV2 (USDT-margined) contracts
            # report priceScale=0 (plain decimal), so default to 0 rather than 8.
            scale = self.price_scale.get(symbol, 0) if hasattr(self, 'price_scale') else 0
            try:
                price_div = 10 ** int(scale)
            except Exception:
                price_div = 1
            normalized = []
            for c in rows:
                if not c or len(c) < 7:
                    continue
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[3]) / price_div if price_div else float(c[3]),
                    float(c[4]) / price_div if price_div else float(c[4]),
                    float(c[5]) / price_div if price_div else float(c[5]),
                    float(c[6]) / price_div if price_div else float(c[6]),
                    float(c[7]) if len(c) > 7 else 0.0,
                    float(c[8]) if len(c) > 8 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Perpetual products keyed by the unified symbol (Phemex's native
        product symbols, e.g. BTCUSDT, already are that).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.

        Also refreshes the ``self.price_scale`` / ``self.qty_scale`` lookup
        tables the order helpers divide raw integer sizes by.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            symbol = info['symbol']
            # V2 contracts omit the scale fields — their steps/tickers are
            # already plain decimals, so scale 0 keeps the division a no-op.
            scale_default = 0 if info.get('type') == 'PerpetualV2' else 8
            self.price_scale[symbol] = info.get('priceScale', scale_default)
            self.qty_scale[symbol] = info.get('qtyScale', scale_default)
            return {
                'mintradeUSDT': float(info.get('minOrderValue') or info.get('minOrderValueRv') or 0),
                'minLever': float(info.get('minLeverage', 1)) if 'minLeverage' in info else 1,
                'maxLever': float(info.get('maxLeverage', 100)) if 'maxLeverage' in info else 100,
                'maxtradingQty': None,
                'minStepQty': float(info.get('qtyStepSize', 1)) / (10 ** self.qty_scale[symbol]) if 'qtyStepSize' in info else 1,
                'minStepPrice': float(info.get('tickSize', 1)) / (10 ** self.price_scale[symbol]) if 'tickSize' in info else 0.5,
                'qtyPrecision': int(info.get('qtyPrecision', 0)) if 'qtyPrecision' in info else 0,
                'pricePrecision': int(info.get('pricePrecision', 2)) if 'pricePrecision' in info else 2,
                'priceScale': self.price_scale[symbol],
                'qtyScale': self.qty_scale[symbol]
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('type') not in ('Perpetual', 'PerpetualV2'):
                    continue
                native = info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), dict):
            return config
        products = list(symbol_details['data'].get('products', []))
        # Linear USDT/USDC perps live in perpProductsV2 (type 'PerpetualV2');
        # the v1 'products' list now only carries inverse/legacy contracts.
        products += symbol_details['data'].get('perpProductsV2', [])
        items = products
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
            params = {'currency': 'USDT'}
            response = self.session_auth.get_account(params)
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
                if 'data' in order and 'ordStatus' in order['data']:
                    if order['data']['ordStatus'] in ['Canceled', 'Rejected', 'Filled']:
                        break
            cancel_status = self.cancel_orders(symbol, [orderid])
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self):
        try:
            params = {}
            result_cancel = self.session_auth.cancel_all_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def get_close_order_side(self, is_long):
        """Order ``side`` a reduce-only order for an ``is_long`` position carries.

        Pass the position's OWN side (``is_long=True`` for a long) — the same
        convention ``close_position_limit`` uses. ``cancel_side_orders``
        calls this itself when ``reduce=True``, so callers just pass the leg.

        Phemex's ``close_position_limit`` / ``close_position_market`` pass the
        leg identity straight through to ``place_order``, so the reduce order
        is stored with ``'BUY'`` for a long. This mirrors that so
        ``cancel_side_orders`` matches the orders those methods actually
        create.
        """
        return 'BUY' if is_long else 'SELL'

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        if reduce == True:
            # This exchange doesn't follow the plain flip convention, so
            # `side` here is the POSITION's own leg ('BUY'=long,
            # 'SELL'=short) and gets translated to the side the exchange
            # actually stores the reduce-only order with.
            #
            # Only bitget/mexc/phemex do this -- the other futures SDKs match
            # `side` literally, so a caller closing a long passes 'SELL'
            # there and 'BUY' here.
            side = self.get_close_order_side(str(side).upper() == 'BUY')
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            orders = []
            if 'data' in all_order:
                if 'rows' in all_order['data']:
                    orders = all_order['data']['rows']
                elif isinstance(all_order['data'], list):
                    orders = all_order['data']
            for single_order in orders:
                if single_order['symbol'] != symbol:
                    continue
                if single_order['side'].upper() != side.upper():
                    continue
                order_reduce = single_order.get('reduceOnly', False)
                if order_reduce != reduce:
                    continue
                order_price = float(single_order.get('priceRp', 0))
                if order_price == skip_price:
                    continue
                orders_id.append(single_order.get('orderID'))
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
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('orderID'))
            if self.is_success(orderStatus):
                status = orderStatus.get('data', {}).get('ordStatus', '')
                if status in ['New', 'PartiallyFilled', 'Filled']:
                    break
                elif status in ['Canceled', 'Rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('orderID'))
            if self.is_success(orderStatus):
                status = orderStatus.get('data', {}).get('ordStatus', '')
                if status in ['New', 'PartiallyFilled', 'Filled']:
                    break
                elif status in ['Canceled', 'Rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            params = {
                'symbol': symbol,
                'priceRp': str(newPrice),
                'orderQtyRq': str(newSize)
            }
            if orderId:
                params['orderID'] = str(orderId)
            elif clientOid:
                params['clOrdID'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            return self.error_message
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
            time_in_force = "gtc"
            orderType = 'market'
        if not reduce:
            time_in_force = 'gtc'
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
        """Normalize Phemex order response to unified dict.

        Input:  nested dict {code, data: {orderID, priceRp, ordStatus}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   Phemex uses PascalCase status ('Filled') and scaled price (priceRp).
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "orderID" not in data:
            return None
        return {
            "orderId": data.get("orderID"),
            "avgPrice": data.get("priceRp"),
            "status": data.get("ordStatus"),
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
            order_id = placeOrder.get('data', {}).get('orderID')
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('data', {}).get('ordStatus', '')
                if status == 'Filled':
                    return orderStatus
                elif status in ['Canceled', 'Rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('data', {}).get('priceRp', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            order_id = placeOrder.get('data', {}).get('orderID')
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                tempStatus = orderStatus.get('data', {}).get('ordStatus', '')
                if tempStatus == 'Filled':
                    break
                elif tempStatus in ['Canceled', 'Rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus.get('data', {}).get('priceRp', 0)):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, order_id, None, str(common.random_digits(5)))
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
            params = {"limit": limit}
            if startTime and endTime:
                params['start'] = int(startTime / 1000)
                params['end'] = int(endTime / 1000)
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.get_user_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np

    phemex_future = PhemexFutureSdk(
        {
            'api_key': os.environ.get('API_KEY_FUTURE_PHEMEX_MAIN'),
            'secret': os.environ.get('API_SECRET_FUTURE_PHEMEX_MAIN'),
            'debug': True,
        }
    )

    print(phemex_future.get_tickers(0))

PhemexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
