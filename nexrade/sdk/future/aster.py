import os
import sys
import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import random
import re
from nexrade.api.aster import AsterFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# Order-state sets, matching nexrade/sdk/future/binance.py (Aster is a
# Binance-Futures-API clone, so the enum is identical). Kept as module
# constants rather than inline literals so every call site sees the same
# list — an inline list that omits a status turns the polling loops into
# infinite spin loops.
_ACTIVE_STATUSES = ('NEW', 'PARTIALLY_FILLED', 'FILLED')
_TERMINAL_STATUSES = ('REJECTED', 'CANCELED', 'EXPIRED', 'EXPIRED_IN_MATCH')


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    'supports_hedge': 'true',
    'supports_testnet': 'false',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'min_notional': (OPERATION_FAILED, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'position is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'position size': (POSITION_NOT_FOUND, TRADE_ERROR),
        'precision is over': (OPERATION_FAILED, TRADE_ERROR),
        'reduce only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'reduceonly': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'unknown order': (ORDER_NOT_FOUND, TRADE_ERROR),
        '-1013': (OPERATION_FAILED, TRADE_ERROR),
        '-1106': (OPERATION_FAILED, TRADE_ERROR),
        '-1111': (OPERATION_FAILED, TRADE_ERROR),
        '-2011': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2013': (OPERATION_FAILED, TRADE_ERROR),
        '-2018': (OPERATION_FAILED, TRADE_ERROR),
        '-2019': (OPERATION_FAILED, TRADE_ERROR),
        '-2022': (OPERATION_FAILED, TRADE_ERROR),
        '-2029': (OPERATION_FAILED, TRADE_ERROR),
        '-4001': (AUTHENTICATION, TRADE_ERROR),
        '-4013': (AUTHENTICATION, TRADE_ERROR),
        '-4014': (AUTHENTICATION, TRADE_ERROR),
        '-4015': (AUTHENTICATION, TRADE_ERROR),
        '-4061': (OPERATION_FAILED, TRADE_ERROR),
        '-4062': (OPERATION_FAILED, TRADE_ERROR),
        '-4131': (OPERATION_FAILED, TRADE_ERROR),
        '-4164': (OPERATION_FAILED, TRADE_ERROR),
        '-5018': (OPERATION_FAILED, TRADE_ERROR),
        '-5050': (OPERATION_FAILED, TRADE_ERROR),
        
    },
}

class AsterFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')      # User wallet address
        self.secret = config.get('secret')        # Signer wallet address
        self.passphrase = config.get('passphrase')  # Private key
        self.testnet = config.get('testnet', False)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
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

        self._delays = {
            'get_bid_ask': 1, 'get_orderbook': 1, 'get_price': 1,
            'get_market_trades': 10, 'get_my_trades': 10, 'get_symbol_details': 10,
            'get_tickers': 10, 'get_precision': 10000, 'get_account_wallet': 100,
            'get_balance': 100, 'get_all_order': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)

        self.session_unauth = AsterFutureApi("", "", "", self.timeout,
                                             scraping=self.scraping, testnet=self.testnet)
        self.session_auth = AsterFutureApi(self.api_key, self.secret, self.passphrase,
                                           self.timeout, proxies=self.proxies, testnet=self.testnet,
                                           send_user=config.get('send_user', None))

        if self.create_symbol_details:
            self.load_symbols()
        # Aster is a Binance-Futures-API clone with real account-level hedge
        # mode (POST /fapi/v3/positionSide/dual). Default to one-way, same
        # as nexrade's binance.py, unless the caller opts in.
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        """Check if API response is successful.

        ``error_message`` / ``skip_message`` are dicts, so a bare
        ``'error' in json / 'code' in json`` test waves a failed call
        through as a success. Callers rely on ``is_success`` before
        re-placing an order (``modify_order``) and before chasing a price
        (the fill loops), so a sentinel slipping through there duplicates
        live orders.
        """
        if not isinstance(json, dict):
            return True if isinstance(json, list) else False
        if json is self.error_message or json is self.skip_message:
            return False
        # Aster returns {"code": 200} for success
        if 'error' in json:
            return False
        if 'code' in json:
            return json.get('code') == 200 or json.get('code') == '200'
        # If no error/code, consider it success (for list responses)
        return True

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
#         err = str(error).lower()
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             # Match on the numeric error CODE, not the message text: Aster
#             # rewords messages across API versions the same way Binance does,
#             # and a permanent rejection misclassified as retryable makes
#             # `loop_order_limit` / `loop_order_fill` spin forever.
#             #   -1013 filter failure (PRICE_FILTER / MIN_NOTIONAL / LOT_SIZE)
#             #   -1106 unexpected parameter (timeInForce on a MARKET order)
#             #   -1111 precision over the maximum for this asset
#             #   -2018 balance insufficient      -2019 margin insufficient
#             #   -2022 ReduceOnly order rejected
#             #   -4061 position side doesn't match user's setting
#             #   -4062 invalid or improper reduceOnly value
#             #   -4131 counterparty best price does not meet PERCENT_PRICE
#             #   -4164 order's notional below the minimum
#             #   -4013 order price exceeds the PRICE_FILTER ceiling
#             #   -4014 PRICE_NOT_INCREASED_BY_TICK_SIZE -- the price is not an
#             #     exact multiple of PRICE_FILTER.tickSize. Retrying the SAME
#             #     price cannot help; it is wrong by construction because the
#             #     caller rounded to `pricePrecision` (which disagrees with
#             #     tickSize on ~92% of Aster contracts) instead of the tick.
#             #   -4015 client order id too long
#             #   -5050 DEPOSIT_REQUIRED -- the account has never deposited; no
#             #     amount of retrying fixes it, it needs a human to fund the
#             #     account. Left out, a bot looped every 180s would sleep and
#             #     re-place the same doomed request indefinitely.
#             #   -2029 is NOT in Aster's published V3 error table (the table
#             #     jumps -2028 MIN_LEVERAGE_RATIO -> -2031
#             #     INVALID_BUILDER_PARAMETER); it was added as a defensive
#             #     entry for a rejection the venue has been seen to emit that
#             #     is not yet documented.
#             #     Keeping an undocumented code here is safe: the check below
#             #     is a substring match on the error text, and "-2029" does
#             #     not appear as a substring of any documented code ("-2028"
#             #     and "-2031" both differ from it) nor of a price/quantity.
#             for code in ('-1013', '-1106', '-1111', '-2013', '-2018', '-2019',
#                          '-2022', '-4013', '-4014', '-4015', '-4061', '-4062',
#                          '-4131', '-4164', '-5050', '-5018', '-2029'):
#                 if code in err:
#                     return self.skip_message
#             # Message fallbacks for wording that has no stable code.
#             if 'insufficient' in err:
#                 return self.skip_message
#             if 'position size' in err:
#                 return self.skip_message
#             if 'reduceonly' in err or 'reduce only' in err:
#                 return self.skip_message
#             if 'position is zero' in err or 'no position' in err:
#                 return self.skip_message
#             if 'less than the minimum' in err or 'min_notional' in err:
#                 return self.skip_message
#             if 'precision is over' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders', 'cancel_all_orders'):
#             #   -2011 unknown order sent    -2013 order does not exist
#             for code in ('-2011', '-2013'):
#                 if code in err:
#                     return self.skip_message
#             if 'not found' in err or 'unknown order' in err or 'does not exist' in err:
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def get_symbol_details(self, delay=-1):
        """Get exchange information (all symbols)"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_instruments_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Get precision details for all symbols.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(item):
            # Get price precision
            price_precision = int(item.get('pricePrecision', 8))
            qty_precision = int(item.get('quantityPrecision', 8))

            # Filters: LOT_SIZE carries BOTH minQty and stepSize. They are
            # different numbers — stepSize is the increment an order's
            # quantity must land on, minQty is the floor below which the
            # order is rejected. Reading minQty for both made every
            # sizeMultiplier/step wrong, so quantities rounded off-grid.
            tick_size = 0.01
            step_size = 0.001
            min_qty = 0.001
            max_qty = 0.0
            min_notional = 10.0

            filters = item.get('filters', [])
            for f in filters:
                if f.get('filterType') == 'PRICE_FILTER':
                    tick_size = float(f.get('tickSize', 0.01))
                elif f.get('filterType') == 'LOT_SIZE':
                    step_size = float(f.get('stepSize', 0.001) or 0.001)
                    min_qty = float(f.get('minQty', 0.001) or 0.001)
                    max_qty = float(f.get('maxQty', 0) or 0)
                elif f.get('filterType') in ('MIN_NOTIONAL', 'NOTIONAL'):
                    # Binance-futures (and Aster, its clone) name the field
                    # `notional`; spot uses `minNotional`. Read both.
                    min_notional = float(f.get('notional', f.get('minNotional', 10.0)))

            return {
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': tick_size,
                'minStepQty': step_size,
                'sizeMultiplier': step_size,
                'minQty': min_qty,
                'mintradingQty': min_qty,
                'mintradeUSDT': min_notional,
                'minLever': 1,
                'maxLever': 100,
                'maxtradingQty': max_qty if max_qty > 0 else None,
            }

        def _entries():
            for info in items:
                # Aster is a Binance clone, so exchangeInfo carries the same
                # discriminators. Only filter when the field is actually
                # present, so a trimmed payload still yields every contract.
                if info.get('contractType', 'PERPETUAL') != 'PERPETUAL':
                    continue
                if info.get('status', 'TRADING') != 'TRADING':
                    continue
                native = info.get('symbol', '')
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = [s for s in symbol_details.get('symbols', []) if isinstance(s, dict)]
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


    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get current price (bid or ask) for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get('bids', [])
                asks = response.get('asks', [])

                bid = float(bids[0][0]) if bids else 0
                ask = float(asks[0][0]) if asks else 0

                if bid == 0 or ask == 0 or bid >= ask:
                    return 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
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
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get('bids', [])
                asks = response.get('asks', [])

                bid = float(bids[0][0]) if bids else 0
                ask = float(asks[0][0]) if asks else 0

                if bid == 0 or ask == 0 or bid >= ask:
                    return 0, 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        """Get full orderbook for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Get normalized orderbook"""
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])

            bids = sorted([[float(b[0]), float(b[1])] for b in raw_bids],
                         key=lambda x: x[0], reverse=True)
            asks = sorted([[float(a[0]), float(a[1])] for a in raw_asks],
                         key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """Get all tickers"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Get normalized tickers for all symbols

        The 24hr feed carries NO top-of-book. The board is merged with the
        bulk ``/fapi/v3/ticker/bookTicker`` feed (one extra symbol-less
        request, failure-tolerant) which is Aster's only source of bid/ask
        for the whole board.
        """
        try:
            def _book():
                # Auxiliary leg: failure-tolerant on purpose — a dead
                # bookTicker must not blank the board (bid/ask fall back 0).
                try:
                    return self.session_unauth.get_book_ticker({})
                except Exception:
                    return []

            # The two requests are independent; fire them concurrently so
            # the board costs max(24hr, book) latency instead of the sum.
            def _funding():
                try:
                    quotes = self.session_unauth.get_premium_index({})
                    if not isinstance(quotes, list):
                        return {}
                    return {q['symbol']: q for q in quotes if isinstance(q, dict)
                            and isinstance(q.get('symbol'), str) and q['symbol']}
                except Exception:
                    # A failed supplementary feed must not hide the ticker book.
                    return {}

            raw, book_resp, funding = run_parallel(
                lambda: self.get_tickers(delay),
                _book,
                _funding,
            )
            if not self.is_success(raw):
                return []

            records = self.unwrap_tickers_response(raw)
            book = {
                b.get('symbol'): b
                for b in (book_resp if isinstance(book_resp, list) else [])
                if isinstance(b, dict) and b.get('symbol')
            }
            normalized = []
            for r in records:
                try:
                    sym = r.get('symbol')
                    merged = {**r, **book.get(sym, {})} if sym and book else r
                    rec = self.normalize_ticker_record(merged)
                    q = funding.get(r.get('symbol'))
                    if q:
                        self._attach_ticker_funding(
                            rec, q.get('lastFundingRate'), q.get('nextFundingTime'), q.get('markPrice'))
                    normalized.append(rec)
                except Exception:
                    continue
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=500, delay=-1):
        """Get recent market trades"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Get normalized market trades"""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            
            trades = response if isinstance(response, list) else []
            normalized = []
            for trade in trades[:limit]:
                try:
                    is_buyer_maker = trade.get('isBuyerMaker', False)
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Get klines/candlestick data"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message

            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time) if start_time else None
            end_ms = self._to_ms(end_time) if end_time else None

            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': min(int(limit), 1500)
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms

            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Get normalized klines"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message

            # Delegate to get_klines so the timeframe map, the limit clamp
            # and the start/end conversion have exactly one implementation.
            response = self.get_klines(symbol, timeframe, start_time, end_time, limit)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),  # open
                    float(c[2]),  # high
                    float(c[3]),  # low
                    float(c[4]),  # close
                    float(c[5]),  # volume
                    float(c[7]) if len(c) > 7 else 0.0,  # quote volume
                    int(c[8]) if len(c) > 8 else 0  # trades count
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Raw funding history. Use get_funding_rate_normalize for current funding."""
        try:
            response = self.session_unauth.get_funding_rate({'symbol': symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 43250.5}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.session_unauth.get_premium_index({'symbol': symbol})
            if not isinstance(raw, dict) or not self.is_success(raw) or 'lastFundingRate' not in raw:
                return self.error_message
            return {
                'funding_rate': float(raw['lastFundingRate']),
                'next_funding_time': self._next_funding_ms(raw.get('nextFundingTime')),
                'mark_price': float(raw.get('markPrice') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
        """Get account wallet balance"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_wallet_balance(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Get all open positions"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30)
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
                    rec = self.normalize_position_record(
                        r,
                        side_keys=('positionSide',),
                        side_map={'both': None, None: '', 'long': 'long', 'short': 'short'},
                        margin_mode_map={'crossed': 'cross'},
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Get historical position/PnL data"""
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            # incomeType is mandatory to get PnL: unfiltered, /fapi/v3/income
            # mixes funding fees, commissions and transfers into the rows.
            params = {'incomeType': 'REALIZED_PNL', 'limit': min(int(limit), 1000)}
            if symbol:
                params['symbol'] = symbol
            if startTime:
                params['startTime'] = self._to_ms(startTime)
            if endTime:
                params['endTime'] = self._to_ms(endTime)

            response = self.session_auth.get_income(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Set leverage for a symbol"""
        try:
            params = {
                'symbol': symbol,
                'leverage': int(leverage)
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Build an ASCII-safe clientOrderId.

        Aster genuinely lists contracts whose symbol contains Han characters
        (``龙虾USDT``, ``哈基米USDT``, ``币安人生USDT`` and 2 more in the live
        exchangeInfo), so the symbol cannot be trusted as the OID source
        verbatim. Pasting it straight in produced
        ``LIMIT龙虾USDT14211694599495``, whose raw UTF-8 bytes Aster echoed
        back into its error body, where ``resp.json()`` then died with
        ``Invalid \\escape: line 1 column 98`` — a JSONDecodeError surfacing
        as a *place_order* error with no order id, no code and no msg.

        Strip to ``[0-9a-zA-Z_-]`` exactly like
        ``nexrade.sdk.future.gate.create_client_oid``: that set is what the
        exchange's ``newClientOrderId`` regex accepts, and it keeps the OID
        readable for the ASCII symbols that make up the other 612 contracts.
        Prefix is kept (``LIMIT``/``MARKET``) since bots classify by it.
        Binance-lineage engines cap newClientOrderId at 36 chars and reject
        over-long ids with -4015 INVALID_CL_ORD_ID_LEN.
        """
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"t-{cleaned_strategy}{random_suffix}"[:36]
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', str(symbol or ''))
        prefix = 't-'
        return f"{prefix}{cleaned_symbol}{random_suffix}"[:36]

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place a new order"""
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            side = side.upper()
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', str(symbol or ''))
                clientOid = prefix + cleaned_symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))

            # Map force to Aster time-in-force
            tif_map = {'post_only': 'GTX', 'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK'}
            tif = tif_map.get(force.lower(), 'GTC')

            params = {
                'symbol': symbol,
                'side': side,
                'type': orderType.upper(),
                'quantity': common.float_to_str(size),
                'newClientOrderId': clientOid
            }

            if orderType.lower() == 'limit':
                params['price'] = common.float_to_str(price)
                # `timeInForce` is only valid on a LIMIT order — the
                # Binance-lineage engines reject the whole request with
                # -1106 when it rides along on a MARKET.
                params['timeInForce'] = tif

            if hedged:
                # Aster is a Binance-Futures-API clone: positionSide (LONG/SHORT)
                # is required per-order in hedge mode via /fapi/v3/positionSide/dual,
                # and reduceOnly is rejected outright when positionSide is set.
                is_long_leg = (side == 'BUY') != reduce
                params['positionSide'] = 'LONG' if is_long_leg else 'SHORT'
            elif reduce:
                params['reduceOnly'] = 'true'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            # Route through log_error so _default_handle_error can map the
            # exchange's error codes to skip_message. Handling it inline here
            # bypassed the code table, so a permanent rejection came back as
            # error_message and the loop_order_* callers retried forever.
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Get open orders for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Get order details"""
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")

            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order"""
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")
            
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if "not found" in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel all orders for a symbol"""
        try:
            params = {'symbol': symbol}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all orders across all symbols.

        Aster's DELETE /fapi/v3/allOpenOrders requires a `symbol` (omitting
        it raises ArgumentsRequired), so fan out across every symbol that
        actually has an open order. The symbol list comes from open orders,
        NOT from positions — sourcing it from positions leaves resting entry
        orders on flat symbols uncancelled, which is the common case.
        """
        try:
            open_orders = self.session_auth.get_open_orders({})
            if not self.is_success(open_orders):
                raise Exception(open_orders)
            symbols = sorted({o.get('symbol') for o in open_orders
                              if isinstance(o, dict) and o.get('symbol')})
            results = []
            for symbol in symbols:
                result = self.cancel_orders(symbol)
                results.append(result)
            return results
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Modify an existing order (cancel and recreate).

        The original order is fetched BEFORE the cancel so the recreate keeps
        the side and reduce intent the cancel is about to destroy. In hedge
        mode `reduceOnly` is absent (the leg lives in `positionSide`), so
        reading it off the response would silently turn a reduce into an
        increase.
        """
        try:
            order = self.get_order(symbol, orderId, clientOid, -1)
            if not self.is_success(order) or 'orderId' not in order:
                return order

            side = order.get('side', 'BUY')
            reduce = self._order_reduces(order)

            cancel_result = self.cancel_order(symbol, orderId, clientOid)
            # A failed cancel must NOT fall through to place_order, or the
            # original order stays live AND a second one is created.
            if not self.is_success(cancel_result):
                return cancel_result
            if cancel_result == self.skip_message:
                return cancel_result

            return self.place_order(symbol, newSize, newPrice, side, reduce, clientOid=newClientOid)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _order_reduces(order):
        """Whether a resting order reduces, in either position mode.

        Mirrors what ``place_order`` sends: one-way orders carry
        ``reduceOnly``; in hedge mode the engine rejects ``reduceOnly``
        outright, so the leg lives in ``positionSide`` and an order reduces
        when its side opposes its leg.
        """
        pos_side = str(order.get('positionSide') or 'BOTH').upper()
        if pos_side in ('LONG', 'SHORT'):
            is_buy = str(order.get('side', '')).upper() == 'BUY'
            return (pos_side == 'LONG' and not is_buy) or (pos_side == 'SHORT' and is_buy)
        return bool(order.get('reduceOnly', False))

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
        """Place limit order with retry loop"""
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

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        """Fill order with price chasing"""
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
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

    def loop_cancel(self, symbol, orderid):
        """Cancel order with retry loop"""
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if order.get('status') in _TERMINAL_STATUSES + ('FILLED',):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=None, skip_price=0, all_order=None):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): closing a long
        means passing ``'SELL'``.

        Reduce intent is read per position mode via ``_order_reduces``,
        mirroring what ``place_order`` sends — in hedge mode no resting order
        carries ``reduceOnly``, so reading that flag alone matched every
        hedge-mode reduce order as an increase and left them live.
        """
        skipNewOrder = False
        if orders_id is None:
            orders_id = []
        if not all_order:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder

        if not orders_id:
            orders_id = []
            orders_list = all_order if isinstance(all_order, list) else []
            for single_order in orders_list:
                if not isinstance(single_order, dict):
                    continue
                if single_order.get('symbol') != symbol:
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                if self._order_reduces(single_order) != reduce:
                    continue
                if float(single_order.get('price', 0) or 0) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))

        if orders_id != []:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Open position with limit order"""
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message

        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in _ACTIVE_STATUSES:
                    break
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Close position with limit order"""
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message

        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in _ACTIVE_STATUSES:
                    break
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    @staticmethod
    def order_normalize(raw):
        """Normalize Aster order response to unified dict.

        Input:  flat dict {orderId, avgPrice, status, ...}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        if "orderId" not in raw:
            return None
        return {
            "orderId": raw.get("orderId"),
            "avgPrice": raw.get("avgPrice"),
            "status": raw.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open position with aggressive fill"""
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

            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                return orderStatus

            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue

                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('price', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close position with aggressive fill"""
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask

        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message

            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                return orderStatus

            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue

                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('price', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus


if __name__ == "__main__":
    import env

AsterFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO