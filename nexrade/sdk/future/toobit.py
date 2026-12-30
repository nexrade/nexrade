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

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.toobit import ToobitFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


# Toobit kline intervals — note there is NO 3d interval (Binance has one).
_INTERVAL_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
}

# Regular order statuses + stop/plan-order statuses (ORDER_*). PENDING_CANCEL
# is treated as terminal so wait-loops don't hang on a cancelling order.
_ACTIVE_STATUSES = ('PENDING_NEW', 'NEW', 'PARTIALLY_FILLED', 'FILLED',
                    'ORDER_NEW', 'ORDER_FILLED')
_TERMINAL_STATUSES = ('REJECTED', 'CANCELED', 'EXPIRED', 'PENDING_CANCEL',
                      'ORDER_REJECTED', 'ORDER_CANCELED', 'ORDER_FAILED')


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'contractMultiplier',  # base-asset units per contract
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
        'is insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'margin': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'min_notional': (OPERATION_FAILED, TRADE_ERROR),
        'notional': (OPERATION_FAILED, TRADE_ERROR),
        'over the maximum': (INVALID_SIZE, TRADE_ERROR),
        'precision is over': (OPERATION_FAILED, TRADE_ERROR),
        'unknown order': (ORDER_NOT_FOUND, TRADE_ERROR),
        '-1007': (OPERATION_FAILED, TRADE_ERROR),
        '-1008': (OPERATION_FAILED, TRADE_ERROR),
        '-1013': (OPERATION_FAILED, TRADE_ERROR),
        '-1111': (OPERATION_FAILED, TRADE_ERROR),
        '-2011': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2013': (OPERATION_FAILED, TRADE_ERROR),
        '-2019': (OPERATION_FAILED, TRADE_ERROR),
        '-40003': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class ToobitFutureSdk(Base):
    """Toobit USDT-M futures SDK.

    The API layer is a Binance-Futures-style clone (HMAC-SHA256 over the
    encoded query string), but the order model differs: there is no
    ``reduceOnly``/``positionSide`` — open/close intent is folded into the
    ``side`` enum (BUY_OPEN / SELL_OPEN / BUY_CLOSE / SELL_CLOSE) — and
    ``quantity`` is denominated in CONTRACTS (BTC-SWAP-USDT contract = 0.001
    BTC; see ``get_precision()[...]['contractMultiplier']``). Symbols are
    exchange-native as ``BTC-SWAP-USDT``; callers pass the unified
    ``BTCUSDT`` and ``reformat_symbol`` bridges the two.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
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
        # No passphrase: Toobit signs with api_key + secret only.
        self.session_unauth = ToobitFutureApi(
            "", "", self.timeout, scraping=self.scraping, testnet=self.testnet,
        )
        self.session_auth = ToobitFutureApi(
            self.api_key, self.secret, self.timeout,
            proxies=self.proxies, testnet=self.testnet,
        )
        if self.create_symbol_details:
            self.load_symbols()
        # Toobit USDT-M has no hedge mode — open/close lives in `side`.
        self.is_hedge_mode = False

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        code = json.get('code')
        if code is not None:
            try:
                # Success codes are 0 (plain ack) or 200 (leverage/flash-close/
                # batch-cancel acks). Everything else Toobit sends — -11xx
                # param errors, -2xxx trade errors, bare 404s — is a failure.
                return int(code) in (0, 200)
            except (TypeError, ValueError):
                return False
        return True

    def reformat_symbol(self, symbol):
        """BTCUSDT -> BTC-SWAP-USDT (USDC-quoted pairs also supported).

        Passes through anything already in native form (or that Toobit
        doesn't structure this way, e.g. delivery symbols), mirroring the
        spot SDK's uppercase-and-forward behaviour.
        """
        symbol = str(symbol).upper()
        if '-SWAP-' in symbol:
            return symbol
        for quote in ('USDT', 'USDC'):
            if symbol.endswith(quote) and len(symbol) > len(quote):
                return f"{symbol[:-len(quote)]}-SWAP-{quote}"
        return symbol

    def unformat_symbol(self, native_symbol):
        """``BTC-SWAP-USDT`` -> ``BTCUSDT`` — inverse of :meth:`reformat_symbol`.

        Drops the ``-SWAP-`` infix and any remaining separators, leaving the
        canonical caller form. Idempotent on already-canonical input
        (BTCUSDT passes through).
        """
        s = str(native_symbol or '').upper().replace('-SWAP-', '-')
        return s.replace('-', '').replace('_', '')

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
#             # Permanent rejections must return skip_message so
#             # loop_order_limit/loop_order_fill stop retrying:
#             #   -1013 filter failures (LOT_SIZE / PRICE_FILTER / MIN_NOTIONAL)
#             #   -1111 precision over max for this asset
#             #   -2019 margin insufficient        -40003 insufficient balance
#             #   -1008 risk limit / reduce-only style rejections
#             for code in ('-1013', '-1111', '-1008', '-2019', '-40003'):
#                 if code in err:
#                     return self.skip_message
#             if 'insufficient' in err:
#                 return self.skip_message
#             if 'margin' in err and 'is insufficient' in err:
#                 return self.skip_message
#             if 'less than the minimum' in err or 'min_notional' in err:
#                 return self.skip_message
#             if 'precision is over' in err or 'over the maximum' in err:
#                 return self.skip_message
#             if 'notional' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             # Order already filled/canceled — treat as "nothing to do".
#             for code in ('-2011', '-2013', '-1007'):
#                 if code in err:
#                     return self.skip_message
#             if 'unknown order' in err or 'does not exist' in err:
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── Market data ───────────────────────────────────────────────────────────

    def get_price(self, symbol, is_ask=True, delay=-1):
        symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            response = self.session_unauth.get_book_tickers({'symbol': symbol})
            row = response[0] if isinstance(response, list) and response else None
            if row:
                bid = float(row['b'])
                ask = float(row['a'])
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
        """Return (bid, ask) tuple from the futures book ticker. One call."""
        symbol = self.reformat_symbol(symbol)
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
            response = self.session_unauth.get_book_tickers({'symbol': symbol})
            row = response[0] if isinstance(response, list) and response else None
            if row:
                bid = float(row['b'])
                ask = float(row['a'])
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
        symbol = self.reformat_symbol(symbol)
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
        # Toobit depth uses compact keys: {"t": ms, "b": [[p,q]], "a": [[p,q]]}
        symbol = self.reformat_symbol(symbol)
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('b', [])
            raw_asks = response.get('a', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Raw funding-rate list for a perpetual:
        [{"symbol", "rate", "period", "nextFundingTime", "interest",
          "fundingRateCap", "fundingRateFloor"}]
        """
        symbol = self.reformat_symbol(symbol)
        try:
            response = self.session_unauth.get_funding_rate({'symbol': symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 0.0}

        Toobit's fundingRate payload has no mark price — pair it with
        ``get_price`` if one is needed. ``self.error_message`` on failure.
        """
        symbol = self.reformat_symbol(symbol)
        try:
            raw = self.get_funding_rate(symbol)
            if raw == self.error_message or not isinstance(raw, list) or not raw:
                return self.error_message
            entry = raw[0]
            return {
                'funding_rate': float(entry.get('rate', 0) or 0),
                'next_funding_time': self._next_funding_ms(entry.get('nextFundingTime')),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        symbol = self.reformat_symbol(symbol)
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
        """Normalize Toobit trades ``{"p","q","t","ibm"}`` to the unified
        ``[{price, quantity, timestamp, is_buyer_maker}, ...]`` schema."""
        symbol = self.reformat_symbol(symbol)
        try:
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('p', 0)),
                        'quantity': float(trade.get('q', 0)),
                        'timestamp': int(trade.get('t', 0)),
                        'is_buyer_maker': bool(trade.get('ibm', False)),
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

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

    def get_precision(self, symbol=None, delay=999):
        """Futures metadata lives under ``contracts`` (live exchangeInfo) —
        NOT ``symbols``, which is spot-only despite what the docs show.

        Keys are unified (BTCUSDT — the native BTC-SWAP-USDT loses its
        ``-SWAP`` infix and separators), matching what ``reformat_symbol``
        accepts.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.unformat_symbol(native)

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
                    min_notional = float(f.get('minNotional', 0) or 0)
            max_lever = 1
            try:
                # Level 1 = smallest notional bracket = highest allowed leverage.
                levels = item.get('riskLimits') or []
                if levels:
                    max_lever = int(float(levels[0].get('maxLeverage', 1)))
            except (TypeError, ValueError, IndexError):
                max_lever = 1
            return {
                'pricePrecision': common.decimals_from_step(tick_size),
                'qtyPrecision': common.decimals_from_step(step_size),
                'minStepPrice': float(tick_size),
                'minStepQty': float(step_size),
                'sizeMultiplier': float(step_size),
                'mintradeUSDT': min_notional,
                'minLever': 1,
                'maxLever': max_lever,
                'maxtradingQty': max_qty if max_qty > 0 else None,
                'minQty': min_qty,
                # Contracts per unit of the underlying (BTC = 0.001). Bots
                # sized in base units must multiply: qty = size / contractMultiplier.
                'contractMultiplier': float(item.get('contractMultiplier', 1) or 1),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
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
        items = symbol_details.get('contracts', []) or []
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
        """24hr futures tickers in the unified schema.

        Toobit's compact keys mostly match the shared
        ``normalize_ticker_record`` defaults (s/o/h/l/v/qv/c/t); only the
        change fields differ (pc/pcp), and the '-SWAP' infix is stripped so
        symbols come back unified (BTCUSDT).

        The 24hr feed carries NO top-of-book. The board is merged with the
        bulk bookTicker endpoint (one extra symbol-less request) which is
        Toobit's only source of bid/ask for the whole board.
        """
        try:
            def _book():
                try:
                    return self.session_unauth.get_book_tickers({})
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
                b.get('s'): b
                for b in (book_resp if isinstance(book_resp, list) else [])
                if isinstance(b, dict) and b.get('s')
            }
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                sym = r.get('s')
                if not isinstance(sym, str) or not sym:
                    continue
                # A duplicate quote such as BCH-USDT-SWAPUSDT is not the
                # BCH-SWAP-USDT contract. Never alias it to the trading pair.
                stem, marker, quote = sym.upper().rpartition('-SWAP')
                if marker and quote in ('USDT', 'USDC', 'USD') and stem.endswith('-' + quote):
                    continue
                merged = {**r, **book.get(sym, {})} if sym and book else r
                rec = self.normalize_ticker_record(
                    merged,
                    change_keys=('pc',),
                    change_pct_keys=('pcp',),
                )
                if rec:
                    rec['symbol'] = self.unformat_symbol(sym)
                    q = funding.get(r.get('s'))
                    if q:
                        self._attach_ticker_funding(
                            rec, q.get('rate'), q.get('nextFundingTime'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=500):
        symbol = self.reformat_symbol(symbol)
        try:
            interval = _INTERVAL_MAP.get(timeframe, timeframe)
            params = {
                'symbol': symbol,
                'interval': interval,
                'limit': min(int(limit), 1000),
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
        # Toobit klines are Binance-shaped:
        # [openTime, o, h, l, c, vol, closeTime, quoteVol, n, tbBase, tbQuote]
        symbol = self.reformat_symbol(symbol)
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

    # ── Account & positions ───────────────────────────────────────────────────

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
        """Open positions in the unified nexrade position schema
        (``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``). Toobit returns
        only nonzero positions, sized in contracts; the shared normalizer's
        ``skip_zero`` guard keeps that invariant anyway.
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
                        symbol_fn=self.unformat_symbol,
                        size_keys=('position', 'positionAmt', 'size', 'amount'),
                        side_map={'long': 'long', 'short': 'short'},
                        pnl_keys=('unrealizedPnl', 'unRealizedProfit', 'unrealizedProfit', 'upl'),
                        margin_mode_map={'cross': 'cross', 'isolated': 'isolated'},
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── Orders ────────────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce,
                    force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        try:
            symbol = self.reformat_symbol(symbol)
            side = side.upper()
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                # Strip the '-SWAP-' infix — Toobit's own client-id examples
                # are alnum-only, so don't gamble on hyphen acceptance.
                clientOid = (
                    prefix + symbol.replace('-', '')
                    + "{:0>2d}".format(datetime.now().hour)
                    + str(common.random_digits(10))
                )
            ordType = orderType.upper()
            if force == 'post_only':
                tif = 'POST_ONLY'
            elif force.lower() in ('ioc', 'fok', 'gtc', 'post_only'):
                tif = 'POST_ONLY' if force.lower() == 'post_only' else force.upper()
            else:
                tif = 'GTC'
            params = {
                'symbol': symbol,
                # No reduceOnly on Toobit: direction+intent are one enum.
                'side': f"{side}_{'CLOSE' if reduce else 'OPEN'}",
                'quantity': common.float_to_str(size),
                'newClientOrderId': clientOid,
            }
            if ordType == 'MARKET':
                # Toobit has no MARKET order type — market execution is a
                # LIMIT order flagged priceType=MARKET (docs type enum is
                # LIMIT|STOP).
                # No price/timeInForce: the engine marks them itself.
                params['type'] = 'LIMIT'
                params['priceType'] = 'MARKET'
            else:
                params['type'] = ordType if ordType in ('LIMIT', 'STOP') else 'LIMIT'
                params['priceType'] = 'INPUT'
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = tif
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        symbol = self.reformat_symbol(symbol)
        if delay > 0 and (orderId or clientOid):
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(), self._user_key(orderId or clientOid),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'type': 'LIMIT'}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.query_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(orderId or clientOid), response, 300,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        symbol = self.reformat_symbol(symbol)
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
            params = {'type': 'LIMIT'}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel ALL open orders for one symbol.

        Toobit's DELETE /api/v1/futures/batchOrders wipes by symbol+side and
        requires both, so fire it for BUY and SELL and return both acks.
        """
        try:
            symbol = self.reformat_symbol(symbol)
            results = []
            for side in ('BUY', 'SELL'):
                response = self.session_auth.cancel_all_orders(
                    {'symbol': symbol, 'side': side},
                )
                if not self.is_success(response):
                    raise Exception(response)
                results.append(response)
            return results
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Account-wide cancel: list every open order, then bulk-cancel by id
        in chunks (cancelOrderByIds caps at 100 ids per request)."""
        try:
            open_orders = self.session_auth.get_open_orders({})
            if not self.is_success(open_orders):
                raise Exception(open_orders)
            ids = [str(o.get('orderId')) for o in open_orders if o.get('orderId')]
            results = []
            for i in range(0, len(ids), 100):
                response = self.session_auth.cancel_order_by_ids(
                    {'ids': ','.join(ids[i:i + 100])},
                )
                results.append(response)
            return results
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

    def cancel_side_orders(self, symbol, reduce=False, side='BUY',
                           orders_id=None, skip_price=0, all_order=None):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): closing a long
        means passing ``'SELL'``. Toobit encodes intent in the order's own
        ``side`` (``SELL_CLOSE`` reduces), so the reduce flag is read from
        the ``_OPEN``/``_CLOSE`` suffix rather than a separate ``reduceOnly``
        field.
        """
        symbol = self.reformat_symbol(symbol)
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
                ord_side = str(single_order.get('side', '')).upper()
                if not ord_side.startswith(side.upper()):
                    continue
                order_reduce = ord_side.endswith('_CLOSE')
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price', 0)) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))
        if orders_id:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)

    def set_leverage(self, symbol, leverage):
        try:
            params = {'symbol': self.reformat_symbol(symbol), 'leverage': int(leverage)}
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize,
                     orderId=None, clientOid=None, newClientOid=None,
                     side=None, origQty=None):
        # Toobit POST /api/v1/futures/order/update requires orderId, type,
        # quantity, price. Caller can pass origQty to skip a roundtrip.
        try:
            if newSize is None and origQty is None:
                original = self.get_order(symbol, orderId, clientOid)
                if not self.is_success(original):
                    raise Exception(original)
                origQty = original.get('origQty') or original.get('quantity')
                origPrice = original.get('price')
            else:
                origPrice = None
            params = {
                'type': 'LIMIT',
                'quantity': common.float_to_str(newSize) if newSize else origQty,
                'price': common.float_to_str(newPrice) if newPrice else origPrice,
            }
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            if newClientOid:
                params['newClientOrderId'] = newClientOid
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    # ── Position lifecycle helpers ────────────────────────────────────────────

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
        """Normalize Toobit order response to unified dict.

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
        """Closed-position history (realizedPnL per closed position)."""
        native_symbol = self.reformat_symbol(symbol) if symbol else None
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION,
                self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': min(int(limit), 100)}
            if native_symbol:
                params['symbol'] = native_symbol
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
            response = self.session_auth.get_close_position_history(params)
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

ToobitFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO