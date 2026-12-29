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
import random
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.binance import BinanceFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


_INTERVAL_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

_ACTIVE_STATUSES = ('NEW', 'PARTIALLY_FILLED', 'FILLED')
_TERMINAL_STATUSES = ('REJECTED', 'CANCELED', 'EXPIRED', 'EXPIRED_IN_MATCH')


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
    'timeframes': _INTERVAL_MAP,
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
        'position is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'precision is over': (OPERATION_FAILED, TRADE_ERROR),
        'reduce only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'reduceonly': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'unknown order': (ORDER_NOT_FOUND, TRADE_ERROR),
        '-1013': (OPERATION_FAILED, TRADE_ERROR),
        '-1111': (OPERATION_FAILED, TRADE_ERROR),
        '-2011': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2013': (OPERATION_FAILED, TRADE_ERROR),
        '-2018': (OPERATION_FAILED, TRADE_ERROR),
        '-2019': (OPERATION_FAILED, TRADE_ERROR),
        '-2022': (OPERATION_FAILED, TRADE_ERROR),
        '-4061': (OPERATION_FAILED, TRADE_ERROR),
        '-4062': (OPERATION_FAILED, TRADE_ERROR),
        '-4131': (OPERATION_FAILED, TRADE_ERROR),
        '-4164': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class BinanceFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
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
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = BinanceFutureApi(
            "", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet
        )
        self.session_auth = BinanceFutureApi(
            self.api_key, self.secret, self.passphrase,
            self.timeout, proxies=self.proxies,
            testnet=self.testnet
        )
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)  # Binance one-way mode by default

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        code = json.get('code')
        if isinstance(code, int) and code < 0:
            return False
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
#         err = str(error).lower()
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             # Match on Binance's error CODES, not message text: the messages
#             # get reworded across API versions, and a permanent rejection
#             # misclassified as retryable makes `loop_order_limit` spin forever.
#             #   -1013 filter failure (PRICE_FILTER / MIN_NOTIONAL / LOT_SIZE)
#             #   -1111 precision over the maximum for this asset
#             #   -2018 balance insufficient      -2019 margin insufficient
#             #   -2022 ReduceOnly order rejected
#             #   -4061 position side doesn't match user's setting
#             #   -4062 invalid or improper reduceOnly value
#             #   -4131 counterparty best price does not meet PERCENT_PRICE
#             #   -4164 order's notional below the minimum
#             for code in ('-1013', '-1111', '-2018', '-2019', '-2022',
#                          '-4061', '-4062', '-4131', '-4164'):
#                 if code in err:
#                     return self.skip_message
#             # Message fallbacks for wording that has no stable code.
#             if 'insufficient' in err:
#                 return self.skip_message
#             if 'reduceonly' in err or 'reduce only' in err:
#                 return self.skip_message
#             if 'position is zero' in err or 'no position' in err:
#                 return self.skip_message
#             if 'less than the minimum' in err or 'min_notional' in err:
#                 return self.skip_message
#             if 'precision is over' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             #   -2011 unknown order sent    -2013 order does not exist
#             for code in ('-2011', '-2013'):
#                 if code in err:
#                     return self.skip_message
#             if 'unknown order' in err or 'does not exist' in err:
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION,
                self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION,
                    self._cache_key(),
self._user_key(''), response, 30,
                )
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

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response) and response.get('bids') and response.get('asks'):
                bid = float(response['bids'][0][0])
                ask = float(response['asks'][0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE,
                    self._cache_key(),
                    symbol, {"bid": bid, "ask": ask}, 30,
                )
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response) and response.get('bids') and response.get('asks'):
                bid = float(response['bids'][0][0])
                ask = float(response['asks'][0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE,
                    self._cache_key(),
                    symbol, {"bid": bid, "ask": ask}, 30,
                )
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK,
                    self._cache_key(),
                    symbol, response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            response = self.session_unauth.get_funding_rate({'symbol': symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_trades({'symbol': symbol, 'limit': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES,
                    self._cache_key(),
                    symbol, response, 60,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Binance Futures uses the same trade shape as Binance Spot:
        {price, qty, time, isBuyerMaker}.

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
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': bool(trade.get('isBuyerMaker', False))
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce,
                    force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            side = side.upper()
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = (
                    prefix + symbol + "{:0>2d}".format(datetime.now().hour)
                    + str(common.random_digits(10))
                )
            ordType = orderType.upper()
            if force == 'post_only':
                tif = 'GTX'
            elif force.lower() in ('ioc', 'fok', 'gtc', 'gtx'):
                tif = force.upper()
            else:
                tif = 'GTC'
            params = {
                'symbol': symbol,
                'side': side,
                'type': ordType,
                'quantity': common.float_to_str(size),
                'newClientOrderId': clientOid,
            }
            if ordType == 'LIMIT':
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = tif
            if hedged:
                # positionSide identifies the leg being touched, independent of open/close.
                # Binance rejects reduceOnly outright in dual/hedge mode, so it's omitted here.
                is_long_leg = (side == 'BUY') != reduce
                params['positionSide'] = 'LONG' if is_long_leg else 'SHORT'
            elif reduce:
                params['reduceOnly'] = 'true'
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0 and (orderId or clientOid):
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(), self._user_key(orderId or clientOid),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.query_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS,
                self._cache_key(), self._user_key(symbol),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_open_orders({'symbol': symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS,
                    self._cache_key(),
                    self._user_key(symbol), response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        try:
            response = self.session_auth.cancel_all_orders({'symbol': symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {'symbol': symbol, 'leverage': int(leverage)}
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_instruments_info()
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS,
                    self._cache_key(),
                    "", response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER,
                    self._cache_key(),
                    "", response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Binance Futures ``/fapi/v1/ticker/24hr`` returns a plain list (no
        envelope) but carries NO top-of-book — bid/ask are absent from that
        feed entirely. The board is therefore merged with the bulk
        ``/fapi/v1/ticker/bookTicker`` feed (one extra request, symbol-less)
        which is the only source of bid/ask for the whole board.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            def _book():
                try:
                    return self.session_unauth.get_book_ticker({})
                except Exception:
                    return []

            def _funding():
                try:
                    quotes = self.session_unauth.get_funding_rate({})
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
            records = self.unwrap_tickers_response(raw)
            book = {
                b.get('symbol'): b
                for b in (book_resp if isinstance(book_resp, list) else [])
                if isinstance(b, dict) and b.get('symbol')
            }
            normalized = []
            for r in records:
                sym = r.get('symbol')
                merged = {**r, **book.get(sym, {})} if sym and book else r
                rec = self.normalize_ticker_record(merged)
                q = funding.get(r.get('symbol'))
                if q:
                    self._attach_ticker_funding(
                        rec, q.get('lastFundingRate'), q.get('nextFundingTime'), q.get('markPrice'))
                normalized.append(rec)
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=500):
        try:
            interval = _INTERVAL_MAP.get(timeframe, timeframe)
            params = {
                'symbol': symbol,
                'interval': interval,
                'limit': min(int(limit), 1500),
            }
            if start_time:
                params['startTime'] = (
                    int(start_time.timestamp() * 1000)
                    if hasattr(start_time, 'timestamp') else int(start_time)
                )
            if end_time:
                params['endTime'] = (
                    int(end_time.timestamp() * 1000)
                    if hasattr(end_time, 'timestamp') else int(end_time)
                )
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _INTERVAL_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            normalized = []
            for candle in response:
                normalized.append([
                    int(candle[0]),
                    float(candle[1]),
                    float(candle[2]),
                    float(candle[3]),
                    float(candle[4]),
                    float(candle[5]),
                    float(candle[7]) if len(candle) > 7 else 0.0,
                    int(candle[8]) if len(candle) > 8 else 0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Fetch current funding rate / mark price info for a USDT perpetual.

        Returns raw API response::

            {"symbol": "BTCUSDT", "markPrice": "...", "indexPrice": "...",
             "lastFundingRate": "0.00010000", "nextFundingTime": ...}

        or ``error_message`` on failure.
        """
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_funding_rate(params)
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
            raw = self.get_funding_rate(symbol)
            if not isinstance(raw, dict) or raw.get('lastFundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(raw['lastFundingRate']),
                'next_funding_time': self._next_funding_ms(raw.get('nextFundingTime')),
                'mark_price': float(raw.get('markPrice', 0)),
            }
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map for trading perpetuals, keyed by the unified
        symbol (BTCUSDT — Binance's native form already is that).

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
            tick_size = '0'
            step_size = '0'
            min_qty = 0.0
            max_qty = 0.0
            min_notional = 0.0
            for f in item.get('filters', []):
                ftype = f.get('filterType')
                if ftype == 'PRICE_FILTER':
                    tick_size = f.get('tickSize', '0')
                elif ftype == 'LOT_SIZE':
                    step_size = f.get('stepSize', '0')
                    min_qty = float(f.get('minQty', 0) or 0)
                    max_qty = float(f.get('maxQty', 0) or 0)
                elif ftype == 'MIN_NOTIONAL':
                    min_notional = float(f.get('notional', 0) or 0)
            return {
                'pricePrecision': int(item.get('pricePrecision', 0)),
                'qtyPrecision': int(item.get('quantityPrecision', 0)),
                'minStepPrice': float(tick_size),
                'minStepQty': float(step_size),
                'sizeMultiplier': float(step_size),
                'mintradeUSDT': min_notional,
                'minLever': 1,
                'maxLever': 125,
                'maxtradingQty': max_qty if max_qty > 0 else None,
                'minQty': min_qty,
            }

        def _entries():
            for info in items:
                if info.get('contractType') != 'PERPETUAL':
                    continue
                if info.get('status') != 'TRADING':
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


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_wallet_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET,
                    self._cache_key(),
self._user_key(''), response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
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

    def cancel_all_orders(self):
        # Binance's DELETE /fapi/v1/allOpenOrders requires a `symbol` — there is
        # which raises ArgumentsRequired without a symbol, and by the official
        # docs listing `symbol` as mandatory). Fan out across every symbol with
        # an open order so this still cancels everything account-wide.
        try:
            open_orders = self.session_auth.get_open_orders({})
            if not self.is_success(open_orders):
                raise Exception(open_orders)
            symbols = sorted({o.get('symbol') for o in open_orders if o.get('symbol')})
            results = []
            for sym in symbols:
                result_cancel = self.session_auth.cancel_all_orders({'symbol': sym})
                results.append(result_cancel)
            return results
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY',
                           orders_id=None, skip_price=0, all_order=None):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): closing a long
        means passing ``'SELL'``.

        Reduce intent is read per position mode, mirroring what
        ``place_order`` sends:

        * one-way — the order carries ``reduceOnly``.
        * hedge — Binance rejects ``reduceOnly`` in dual mode, so the leg
          lives in ``positionSide`` instead. An order reduces when its side
          opposes its leg (SELL on LONG, BUY on SHORT).
        """
        skipNewOrder = False
        if orders_id is None:
            orders_id = []
        if all_order is None or all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if not orders_id:
            orders_id = []
            order_list = all_order if isinstance(all_order, list) else []
            for single_order in order_list:
                if single_order.get('symbol') != symbol:
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                pos_side = str(single_order.get('positionSide') or 'BOTH').upper()
                if pos_side in ('LONG', 'SHORT'):
                    # Hedge mode: the leg encodes the intent.
                    is_buy = single_order.get('side', '').upper() == 'BUY'
                    order_reduce = ((pos_side == 'LONG' and not is_buy)
                                    or (pos_side == 'SHORT' and is_buy))
                else:
                    # One-way ('BOTH'): the explicit flag is authoritative.
                    order_reduce = bool(single_order.get('reduceOnly', False))
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price', 0)) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))
        if orders_id:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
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

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status')
                if status in _ACTIVE_STATUSES:
                    break
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status')
                if status in _ACTIVE_STATUSES:
                    break
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize,
                     orderId=None, clientOid=None, newClientOid=None,
                     side=None, origQty=None):
        # Binance PUT /fapi/v1/order requires symbol, side, quantity, price.
        # Caller can pass side+origQty to skip a roundtrip; otherwise we fetch.
        try:
            if side is None or (newSize is None and origQty is None):
                original = self.get_order(symbol, orderId, clientOid)
                if not self.is_success(original):
                    raise Exception(original)
                side = side or original.get('side')
                origQty = origQty or original.get('origQty')
                origPrice = original.get('price')
            else:
                origPrice = None
            params = {
                'symbol': symbol,
                'side': side,
                'quantity': common.float_to_str(newSize) if newSize else origQty,
                'price': common.float_to_str(newPrice) if newPrice else origPrice,
            }
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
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

    @staticmethod
    def order_normalize(raw):
        """Normalize Binance order response to unified dict.

        Input:  raw result from get_order / open_position_fill / close_position_limit
                e.g. {orderId, avgPrice, status, ...} (flat dict)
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
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status')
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
                    replaceOrder = self.modify_order(
                        symbol,
                        common.float_to_str(tempPrice),
                        common.float_to_str(qty),
                        placeOrder.get('orderId'),
                        None,
                        side=side,
                        origQty=common.float_to_str(qty),
                    )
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
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status')
                if status == 'FILLED':
                    break
                elif status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus.get('price', 0)):
                    replaceOrder = self.modify_order(
                        symbol,
                        common.float_to_str(tempPrice),
                        None,
                        placeOrder.get('orderId'),
                        None,
                        side=side,
                        origQty=common.float_to_str(qty),
                    )
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION,
                self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'incomeType': 'REALIZED_PNL', 'limit': min(int(limit), 1000)}
            if symbol:
                params['symbol'] = symbol
            if startTime:
                params['startTime'] = (
                    int(startTime.timestamp() * 1000)
                    if hasattr(startTime, 'timestamp') else int(startTime)
                )
            if endTime:
                params['endTime'] = (
                    int(endTime.timestamp() * 1000)
                    if hasattr(endTime, 'timestamp') else int(endTime)
                )
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION,
                    self._cache_key(),
                    cache_key, response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

BinanceFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO