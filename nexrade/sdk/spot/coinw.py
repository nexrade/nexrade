import os
import random
import re
import sys
import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from datetime import datetime, timezone
from time import sleep
from typing import Any, Dict
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.coinw import CoinWSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


# CoinW spot kline `period` is in SECONDS (docs: 60/180/300/900/1800/7200/14400).
# Live-verified: 3600, 21600, 43200, 86400 and 604800 also work, but 28800
# (8h) and 2592000 (1M) are rejected with code -3 — they are absent here and
# fall through to error_message rather than burning a request.
_TIMEFRAME_MAP = {
    '1m': '60', '3m': '180', '5m': '300', '15m': '900', '30m': '1800',
    '1h': '3600', '2h': '7200', '4h': '14400', '6h': '21600', '12h': '43200',
    '1d': '86400', '1w': '604800',
}

# Quote assets CoinW lists (live: 387 USDT, 30 USDC, 1 CNYT, 1 BTC pair).
# Longest-first so USDT/USDC win over the BTC/ETH tails.
_QUOTES = ('USDT', 'USDC', 'CNYT', 'USD', 'BTC', 'ETH')

# Order `status` (docs: 1 uncompleted, 2 partially completed,
# 3 completely completed, 4 user canceled) — arrives as a STRING.
_ORDER_OPEN, _ORDER_PARTIAL, _ORDER_FILLED, _ORDER_CANCELLED = '1', '2', '3', '4'
_ACTIVE_STATUSES = (_ORDER_OPEN, _ORDER_PARTIAL)
_TERMINAL_STATUSES = (_ORDER_FILLED, _ORDER_CANCELLED)

# The public trade `time` is a "YYYY-MM-DD HH:MM:SS" string in UTC+8
# (live-verified: the newest print runs exactly +8.00h ahead of UTC), while
# kline `date` is a plain UTC epoch-ms.
_TRADE_TZ_OFFSET_MS = 8 * 3600 * 1000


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
        'open_buy': (OPERATION_FAILED, TRADE_ERROR),
        'open_sell': (OPERATION_FAILED, TRADE_ERROR),
            # venue-doc labels:
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'param': (INVALID_ORDER, TRADE_ERROR),
        'too small': (INVALID_SIZE, TRADE_ERROR),
        'too large': (INVALID_SIZE, TRADE_ERROR),
        'below': (INVALID_PRICE, TRADE_ERROR),
        'greater than': (INVALID_SIZE, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'must be': (OPERATION_FAILED, TRADE_ERROR),
        'not support': (NOT_SUPPORTED, GENERAL_ERROR),
        'not allow': (PERMISSION_DENIED, GENERAL_ERROR),
        'frozen': (PERMISSION_DENIED, GENERAL_ERROR),
        'closed': (OPERATION_FAILED, TRADE_ERROR),
        'cancel': (OPERATION_FAILED, CANCEL_ERROR),
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'invalid': (INVALID_ORDER, TRADE_ERROR),
},
}

class CoinwSpotSdk(Base):
    """CoinW spot SDK.

    The spot API is an OLDER-STYLE command API, unrelated to the perpum
    futures one (same host, ``https://api.coinw.com``): every route is the
    same url with a ``?command=`` parameter, and signing is **MD5**
    (``sign = md5(sorted_params + "secret_key=" + secret).upper()``) with the
    API key in the query string and an empty POST body — not the futures
    HMAC-SHA256 header scheme. See ``CoinWSpotApi`` for the details.

    Response envelope is ``{"code":"200","data":...}`` — ``code`` is the
    STRING "200"; auth failures arrive on a different shape entirely
    (``{"code":6000,"message":"api error"}``, an int).

    Wire quirks this SDK absorbs:
      * symbols are ``BTC_USDT`` (underscore), callers pass ``BTCUSDT``;
      * order price is spelled **``prize``** (CoinW's typo, not ``price``),
        and an order's *base* size is ``total`` while ``startingAmount`` is
        the quote size;
      * order status is the string "1".."4", not a name;
      * public trade ``time`` is a UTC+8 wall-clock string, kline ``date``
        is UTC epoch-ms;
      * the order book only accepts depth 5 or 20;
      * no post-only / IOC time-in-force — ``force`` is accepted for
        signature parity and ignored.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required spot method is missing.
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        # Accepted for credential-shape parity; CoinW signs with api_key +
        # secret only (no passphrase param).
        self.passphrase = config.get('passphrase')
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
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        # No separate spot testnet — the flag is forwarded anyway so the
        # constructor honours the repo-wide contract (no-op there).
        self.session_unauth = CoinWSpotApi(
            "", "", "", self.timeout, scraping=self.scraping,
            save_header=self.save_header, testnet=config.get('testnet', False),
        )
        self.session_auth = CoinWSpotApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=config.get('testnet', False),
        )
        if self.create_symbol_details:
            self.load_symbols()

    # ── Infra ────────────────────────────────────────────────────────────────

    def is_success(self, json):
        """CoinW spot answers ``{"code":"200", ...}`` — a STRING.

        Auth/param failures come back as ``{"code":6000,"message":...}``
        (an int) or ``{"code":"-3","msg":...}``, so comparing loosely to
        200 keeps the string form working without admitting the int codes.
        """
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        code = json.get('code')
        if code is None:
            return False
        try:
            return int(code) == 200
        except (TypeError, ValueError):
            return False

    def reformat_symbol(self, symbol):
        """BTCUSDT -> BTC_USDT (also USDC / CNYT / BTC-quoted pairs)."""
        if not symbol:
            return symbol
        raw = str(symbol).strip()
        if '_' in raw:
            return raw.upper()
        s = re.sub(r'[^A-Za-z0-9]', '', raw).upper()
        for quote in _QUOTES:
            if s.endswith(quote) and len(s) > len(quote):
                return s[:-len(quote)] + '_' + quote
        return s

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    @staticmethod
    def _is_non_retryable(error) -> bool:
        """Rejections a retry loop can never resolve. The transport sentinel
        ``{"error": ...}`` keeps its message under the ``error`` KEY, which
        none of these patterns match, so transient failures still retry."""
        text = ''
        if isinstance(error, dict):
            text = str(error.get('msg') or error.get('message')
                       or error.get('error') or '')
        elif isinstance(error, (str, bytes)):
            text = str(error)
        text = text.lower()
        patterns = (
            'insufficient', 'not enough', 'invalid', 'exceed', 'too small',
            'too large', 'below', 'greater than', 'not exist', 'not found',
            'does not exist', 'must be', 'not support', 'not allow',
            'no need', 'param', 'frozen', 'closed', 'cancel',
        )
        return any(p in text for p in patterns)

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
#         elif func in ('place_order', 'batch_place_orders', 'open_buy', 'open_sell'):
#             if self._is_non_retryable(error):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if self._is_non_retryable(error):
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    @staticmethod
    def _status(order):
        """Normalise the order status to a string ('1'..'4')."""
        if not isinstance(order, dict):
            return None
        status = order.get('status')
        return None if status is None else str(status)

    @staticmethod
    def _order_id(response):
        """Order id out of a place/cancel ack or an order row."""
        if isinstance(response, dict):
            data = response.get('data')
            if isinstance(data, dict):
                for key in ('orderNumber', 'clientOrderId', 'orderId', 'tradeID'):
                    if data.get(key) is not None:
                        return data[key]
            if data is not None and not isinstance(data, (dict, list)):
                return data
            if response.get('orderNumber') is not None:
                return response['orderNumber']
        return None

    def order_normalize(self, raw):
        """Normalize a CoinW order payload to the unified dict.

        Input:  place ack ``{"data":{"orderNumber":...}}`` or an order row
                ``{orderNumber, type, prize, total, status, ...}``.
        Output: ``{"orderId", "avgPrice", "status"}`` or None.
        """
        order_id = self._order_id(raw)
        if order_id is None:
            return None
        if not isinstance(raw, dict):
            return None
        if isinstance(raw.get('data'), dict):
            raw = raw['data']
        # `prize` is CoinW's spelling of price.
        return {
            "orderId": order_id,
            "avgPrice": raw.get('avgPrice') or raw.get('prize'),
            "status": raw.get('status'),
        }

    # ── Market data ───────────────────────────────────────────────────────────

    def get_price(self, symbol, is_ask=True, delay=-1):
        bid, ask = self.get_bid_ask(symbol, delay)
        if not bid or not ask:
            return 0
        return ask if is_ask else bid

    def get_bid_ask(self, symbol, delay=-1):
        """(bid, ask) from the top of the book.

        The 24h ticker carries bid/ask too (highestBid/lowestAsk) but the
        endpoint always returns EVERY pair (419 live), so a per-symbol depth
        request is far cheaper for a single quote.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if not bid or not ask or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol), 'size': 5})
            if not self.is_success(response) \
                    or not isinstance(response.get('data'), dict):
                raise Exception(response)
            data = response['data']
            asks, bids = data.get('asks') or [], data.get('bids') or []
            if not asks or not bids:
                raise Exception(response)
            # Levels are [price, qty] pairs of strings.
            ask, bid = float(asks[0][0]), float(bids[0][0])
            if bid >= ask:
                # Locked/crossed book — refuse to quote a tradable price.
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            # depth is 5 or 20 only (docs) — anything else is clamped.
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol),
                 'size': 5 if limit <= 5 else 20})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol),
                 'size': 5 if limit <= 5 else 20})
            if not self.is_success(response) \
                    or not isinstance(response.get('data'), dict):
                return self.error_message
            data = response['data']
            bids = sorted([[float(e[0]), float(e[1])] for e in data.get('bids') or []],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in data.get('asks') or []],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        # The endpoint takes no limit (20 most recent) — `limit` is kept for
        # signature parity and applied by the normalize layer.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_trades(
                {'symbol': self.reformat_symbol(symbol)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize public trades to the unified schema.

        ``time`` is a "YYYY-MM-DD HH:MM:SS" string in **UTC+8** (live
        -verified: the newest print runs exactly +8.00h ahead of UTC), so it
        is parsed and shifted back to a UTC epoch-ms timestamp.
        """
        try:
            response = self.get_market_trades(symbol, limit, delay=0)
            if not self.is_success(response):
                return []
            rows = response.get('data')
            if not isinstance(rows, list):
                return []
            normalized = []
            for t in rows[:limit]:
                if not isinstance(t, dict):
                    continue
                try:
                    side = str(t.get('type', '')).strip().lower()
                    normalized.append({
                        'price': float(t.get('price', 0)),
                        'quantity': float(t.get('amount', 0)),
                        'timestamp': self._parse_trade_time(t.get('time')),
                        # 'BUY' print == taker lifted the ask == maker sold.
                        'is_buyer_maker': side in ('sell', 's', 'ask', 'a'),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    @staticmethod
    def _parse_trade_time(value):
        """UTC+8 wall-clock string -> UTC epoch ms (0 on anything unparsable)."""
        if not value:
            return 0
        text = str(value).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000) \
                    - _TRADE_TZ_OFFSET_MS
            except ValueError:
                continue
        try:
            return int(float(text))
        except (TypeError, ValueError):
            return 0

    def get_tickers(self, delay=-1):
        # A DICT keyed by pair ({"BTC_USDT": {...}}) — `symbol` is ignored
        # server-side (live-verified), so this is always the full universe.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """24h tickers in the unified schema (empty list on error).

        The feed has no open price, so it is derived from last + the 24h
        ratio in ``percentChange``. ``quoteVolume``/``count``/``timestamp``
        stay 0 — the spot ticker publishes no such fields (the perpum one
        does, which is why the futures ticker has a ``ts``). ``isFrozen``
        marks a halted pair.
        """
        try:
            raw = self.get_tickers(delay)
            if not self.is_success(raw) or not isinstance(raw.get('data'), dict):
                return []
            normalized = []
            for pair, rec in raw['data'].items():
                if not isinstance(rec, dict):
                    continue
                row = dict(rec)
                row['symbol'] = pair
                out = self.normalize_ticker_record(
                    row,
                    symbol_keys=('symbol',),
                    last_keys=('last',),
                    high_keys=('high24hr',),
                    low_keys=('low24hr',),
                    vol_keys=('baseVolume',),
                    change_pct_keys=('percentChange',),
                    bid_keys=('highestBid',),
                    ask_keys=('lowestAsk',),
                )
                if not out:
                    continue
                try:
                    last = float(out.get('lastPrice') or 0)
                    change = float(rec.get('percentChange', 0) or 0)
                    out['priceChangePercent'] = change * 100
                    if last and change > -1:
                        open_price = last / (1 + change)
                        out['openPrice'] = open_price
                        out['priceChange'] = last - open_price
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
                normalized.append(out)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_symbols({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_currencies(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_currencies({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.STATE_CURRENCIES, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map, keyed by the UNIFIED symbol (BTCUSDT).

        ``symbol=None`` returns every pair; a single symbol (BTCUSDT or
        BTC_USDT) returns just that entry, falling back to the cached
        PRECISIONS record when the pair list has no match. Unknown -> {}.
        ``delay`` is the freshness window for the pair list.

        CoinW publishes precisions and order LIMITS but no tick/step sizes:
        ``minStepPrice``/``minStepQty`` are derived from the decimal-place
        counts (``pricePrecision``/``countPrecision``), which is what the
        platform itself rounds to.
        """
        def _unified(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            price_prec = int(info.get('pricePrecision', 0) or 0)
            qty_prec = int(info.get('countPrecision', 0) or 0)
            return {
                'mintradeAmount': float(info.get('minBuyAmount', 0) or 0),
                'mintradingQty': float(info.get('minBuyCount', 0) or 0),
                'minStepQty': common.format_decimal_price(qty_prec),
                'maxStepQty': float(info.get('maxBuyCount', 0) or 0),
                'minStepPrice': common.format_decimal_price(price_prec),
                'maxStepPrice': float(info.get('maxBuyPrice', 0) or 0),
                'minPrice': float(info.get('minBuyPrice', 0) or 0),
                'qtyPrecision': qty_prec,
                'pricePrecision': price_prec,
                'maxOrderValue': float(info.get('maxBuyAmount', 0) or 0),
                # state: 1 = Normal, 2 = Disabled
                'allowTradingAPI': int(info.get('state', 1) or 1) == 1,
                'base': info.get('currencyBase'),
                'quote': info.get('currencyQuote'),
                'nativeSymbol': info.get('currencyPair'),
            }

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']

        if symbol is None:
            for info in items:
                if not isinstance(info, dict) or not info.get('currencyPair'):
                    continue
                key = _unified(info['currencyPair'])
                try:
                    config[key] = _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue
            return config

        wanted = _unified(symbol)
        for info in items:
            if not isinstance(info, dict):
                continue
            if _unified(info.get('currencyPair')) == wanted:
                try:
                    config[wanted] = _process_symbol_info(info)
                except (TypeError, ValueError):
                    return config
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_klines(self, symbol, timeframe='1m', start_time=None,
                   end_time=None, limit=200):
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe)
            if native_tf is None:
                raise Exception(
                    f"Unsupported timeframe: {timeframe} "
                    f"(CoinW spot has no 8h or monthly candles)")
            params = {'currencyPair': self.reformat_symbol(symbol),
                      'period': native_tf}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['start'] = start_ms
            if end_ms:
                params['end'] = end_ms
            response = self.session_unauth.get_klines(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """Normalized OHLCV: dict candles ``{open, high, low, close, volume,
        pair, date}`` -> ``[ts_ms, o, h, l, c, v, 0.0, 0]`` ascending.

        ``date`` is already UTC epoch-ms (verified: the 1d candle lands on
        00:00:00 UTC). The endpoint returns ~100 candles newest-first, so
        the result is sorted ascending here.
        """
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe)
            if native_tf is None:
                return self.error_message
            params = {'currencyPair': self.reformat_symbol(symbol),
                      'period': native_tf}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['start'] = start_ms
            if end_ms:
                params['end'] = end_ms
            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message
            rows = response.get('data')
            if not isinstance(rows, list):
                return self.error_message
            normalized = []
            for c in rows[:limit] if limit else rows:
                if not isinstance(c, dict):
                    continue
                try:
                    ts = int(c.get('date', 0))
                    if ts < 10 ** 12:
                        ts *= 1000
                    normalized.append([
                        ts,
                        float(c.get('open', 0)),
                        float(c.get('high', 0)),
                        float(c.get('low', 0)),
                        float(c.get('close', 0)),
                        float(c.get('volume', 0)),
                        0.0,   # quote volume not published
                        0,     # trade count not published
                    ])
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ── Account ──────────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        # {"BTC": {"available": .., "onOrders": ..}, ...}
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_complete_balances({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        """(equity, available) for one currency — equity includes the amount
        reserved on open orders (``onOrders``)."""
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet) or not isinstance(wallet.get('data'), dict):
                return 0, 0
            entry = wallet['data'].get(str(token).upper())
            if not isinstance(entry, dict):
                return 0, 0
            available = float(entry.get('available', 0) or 0)
            return available + float(entry.get('onOrders', 0) or 0), available
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        """(total_usd, usdt_free, {currency: [usd_value, free, locked]})."""
        total, usdt_free, assets = 0.0, 0.0, {}
        wallet = self.get_account_wallet()
        if not self.is_success(wallet) or not isinstance(wallet.get('data'), dict):
            return total, usdt_free, assets
        prices = {}
        tickers = self.get_tickers(9999)
        if self.is_success(tickers) and isinstance(tickers.get('data'), dict):
            for pair, rec in tickers['data'].items():
                if isinstance(rec, dict):
                    try:
                        prices[str(pair).split('_')[0].upper()] = float(
                            rec.get('last', 0) or 0)
                    except (TypeError, ValueError):
                        continue
        for currency, entry in wallet['data'].items():
            currency = str(currency).upper()
            if currency in (skip_token or []):
                continue
            if not isinstance(entry, dict):
                continue
            try:
                free = float(entry.get('available', 0) or 0)
                locked = float(entry.get('onOrders', 0) or 0)
            except (TypeError, ValueError):
                continue
            balance = free + locked
            if balance == 0:
                continue
            if currency == 'USDT':
                total += balance
                usdt_free = free
            else:
                # Value via the coin's own USDT price; 0 when unlisted.
                value = prices.get(currency, 0) * balance
                assets[currency] = [value, free, locked]
                total += value
        return total, usdt_free, assets

    # ── Orders ───────────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, order_type='limit',
                    force='gtc', client_oid='', account='spot'):
        """Place a spot order. Returns the ack ``{"data":{"orderNumber":...}}``.

        ``size`` is in BASE units. Limit orders send ``amount`` (base) +
        ``rate``; market orders send ``funds`` (quote) instead, computed from
        ``size x price`` when a price is supplied. ``force`` and ``account``
        are accepted for signature parity — CoinW spot has no time-in-force
        and a single spot account.
        """
        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'type': '0' if str(side).upper() in ('BUY', 'B', 'LONG') else '1',
            }
            if str(order_type).lower() == 'market':
                params['isMarket'] = 'true'
                # Market orders size in QUOTE currency; price is unused so
                # fall back to the best ask when the caller passed nothing.
                if not price:
                    price = self.get_price(symbol, True)
                if not price:
                    return self.skip_message
                params['funds'] = common.float_to_str(float(size) * float(price))
            else:
                params['isMarket'] = 'false'
                params['amount'] = common.float_to_str(size)
                params['rate'] = common.float_to_str(price)
            params['out_trade_no'] = client_oid or self.create_client_oid(symbol)
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orderList):
        """Place several orders. CoinW spot has no batch command, so this
        fans out over doTrade and returns the list of acks in order."""
        try:
            results = []
            for order in (orderList or []):
                if not isinstance(order, dict):
                    continue
                results.append(self.place_order(
                    symbol,
                    order.get('size', order.get('amount', 0)),
                    order.get('price', 0),
                    order.get('side', 'BUY'),
                    order_type=order.get('order_type', 'limit'),
                    client_oid=order.get('client_oid', ''),
                ))
                sleep(0.1)
            return results
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """One order.

        Prefers the open-orders feed (the only one that carries the limit
        price, spelled ``prize``) and falls back to ``returnOrderTrades`` —
        the fills view — once the order leaves the book. That detail payload
        has NO price field, so a terminal order's price reads as None.
        """
        if delay > 0 and orderId:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(orderId)))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not orderId:
                raise Exception("Null Id — CoinW spot orders are id-only")
            re_symbol = self.reformat_symbol(symbol)
            open_orders = self.get_open_orders(re_symbol, delay=0)
            if self.is_success(open_orders) and isinstance(open_orders.get('data'), list):
                for order in open_orders['data']:
                    if isinstance(order, dict) \
                            and str(order.get('orderNumber')) == str(orderId):
                        self.redis_cache.save_data(
                            self.redis_cache.ORDER_DETAIL, self._cache_key(),
                            self._user_key(str(orderId)), order, 300)
                        return order
            response = self.session_auth.get_order({'orderNumber': str(orderId)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(str(orderId)), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['currencyPair'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER, self._cache_key(),
                    cache_key, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, startTime=None, endTime=None, limit=100):
        cache_key = self._user_key(self.reformat_symbol(symbol or ''))
        try:
            params = {}
            if symbol:
                params['currencyPair'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startAt'] = start_ms
            if end_ms:
                params['endAt'] = end_ms
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ALL_ORDER, self._cache_key(),
                    cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, start_time=None, end_time=None,
                      page=1, limit=1000, delay=-1):
        """Personal fills. Wrapped in ``data.list``; each row is
        {tradeId, orderId, price, size, side, fee, orderType, time}."""
        try:
            params = {'limit': min(int(limit), 1000)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['startAt'] = start_ms
            if end_ms:
                params['endAt'] = end_ms
            response = self.session_auth.get_my_trades(params)
            if self.is_success(response):
                data = response.get('data') or {}
                rows = data.get('list') if isinstance(data, dict) else data
                response['data'] = rows if isinstance(rows, list) else []
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        if not orderId:
            return self.error_message
        try:
            response = self.session_auth.cancel_order({'orderNumber': str(orderId)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[]):
        """Cancel by id list, or (with an empty list) every open order on
        ``symbol`` via the dedicated cancelAllOrder command."""
        try:
            if orderId:
                ids = list(orderId) if isinstance(orderId, (list, tuple, set)) else [orderId]
                results = []
                for oid in ids:
                    results.append(self.session_auth.cancel_order(
                        {'orderNumber': str(oid)}))
                last = results[-1]
                return last if self.is_success(last) else self.error_message
            params = {}
            if symbol:
                params['currencyPair'] = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """``out_trade_no`` — mandatory, unique, max 50 chars, and restricted
        to latin letters, digits, hyphen and underscore."""
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:50]
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', self.reformat_symbol(symbol))
        return f"{cleaned}{random_suffix}"[:50]

    # ── Entry helpers ────────────────────────────────────────────────────────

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
            place_order = self.place_order(symbol, qty, bid_price, "BUY",
                                           client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, "SELL",
                                           client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,
                               client_oid=None, skip_text_id=None):
        return self._open_skip_existing(symbol, qty, price_precision, bid_price,
                                        False, client_oid, skip_text_id)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,
                                client_oid=None, skip_text_id=None):
        return self._open_skip_existing(symbol, qty, price_precision, ask_price,
                                        True, client_oid, skip_text_id)

    def _open_skip_existing(self, symbol, qty, price_precision, price, is_ask,
                            client_oid, skip_text_id):
        """Skip re-placing when exactly one live order already rests at the
        target price on this side; otherwise clear the side and re-place."""
        place_order = self.error_message
        side = "SELL" if is_ask else "BUY"
        while place_order == self.error_message:
            if price == 0:
                price = self.get_price(symbol, is_ask)
            if float(price) == 0:
                sleep(1)
                continue
            # precision BEFORE comparing against resting orders
            price = common.update_precision(float(price), price_precision)

            all_orders = self.get_open_orders(symbol, delay=0)
            if not self.is_success(all_orders) \
                    or not isinstance(all_orders.get('data'), list):
                sleep(0.5)
                continue

            count_same_price = 0
            for order in all_orders['data']:
                if not isinstance(order, dict):
                    continue
                if str(order.get('currencyPair', '')).upper() != \
                        self.reformat_symbol(symbol).upper():
                    continue
                if str(order.get('type', '')).upper() != side:
                    continue
                # `prize` is CoinW's spelling of price.
                if float(order.get('prize', 0) or 0) == float(price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, side, price, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, price, side,
                                           client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders={}):
        """Cancel the open orders on one side of one symbol, keeping at most
        one resting at ``skip_price``.

        Note: CoinW does not echo ``out_trade_no`` on the open-orders feed,
        so ``skip_text_id`` can only filter when a caller passes an order
        list that carries the field — it never matches the live feed.
        """
        if not isinstance(all_orders, dict) or 'code' not in all_orders:
            all_orders = self.get_open_orders(symbol, delay=0)
        if not self.is_success(all_orders) \
                or not isinstance(all_orders.get('data'), list):
            sleep(0.5)
            return self.skip_message
        re_symbol = self.reformat_symbol(symbol).upper()
        orders_id = []
        count_same_price = 0
        for order in all_orders['data']:
            if not isinstance(order, dict):
                continue
            if str(order.get('currencyPair', '')).upper() != re_symbol:
                continue
            if str(order.get('type', '')).upper() != str(side).upper():
                continue
            if skip_text_id is not None:
                if skip_text_id in str(order.get('out_trade_no', '')):
                    continue
            if float(order.get('prize', 0) or 0) == float(skip_price) \
                    and count_same_price == 0:
                count_same_price += 1
                continue
            if order.get('orderNumber') is not None:
                orders_id.append(order['orderNumber'])
        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)
        return self.skip_message


if __name__ == "__main__":
    import env

CoinwSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
