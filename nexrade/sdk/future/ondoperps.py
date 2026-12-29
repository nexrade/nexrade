"""
Ondo Perps — futures SDK wrapper.

Ondo Perps is a centralized, USD-settled perpetuals venue (crypto plus
tokenized equities/ETFs). The API lives at ``https://api.ondoperps.xyz`` with a
separate ``api.ondoperps-sandbox.xyz`` host. Private routes use API-key HMAC
headers (``ONDO-KEY-ID`` / ``ONDO-TIMESTAMP`` / ``ONDO-SIGN``).

Venue facts that shape this wrapper:

* **Native symbols are ``<BASE>-USD.P``** (``BTC-USD.P``, ``AAPL-USD.P``).
  ``reformat_symbol`` maps the repo's ``BTCUSDT`` / ``BTCUSD`` / bare ``BTC``
  onto that form; normalized rows come back as ``<BASE>USDT`` so cross-venue
  symbol fans keep working. There is no hedge mode: one signed net quantity
  per (account, market), reported with a ``direction`` of long/short.
* **The ticker board is the contracts feed.** ``GET /v1/perps/contracts`` is
  one call for every market with last/bid/ask/quote volume/price change — no
  per-instrument fan-out.
* **Candles require authentication** (live 401 without it) and return ISO-8601
  ``startTime`` strings with nanosecond fractions; ``from``/``to`` are seconds.
* **Every numeric field is a decimal string**, and ``/v1/markets`` carries the
  increments and margin brackets used to build the precision map.
* **No leverage-setting route, no position-history route and no native order
  amend.** ``set_leverage`` and ``get_historical_position`` are declared
  unsupported; ``modify_order`` is emulated as get → cancel → place.
* **Error codes are semantic strings** (``post_only_has_match``,
  ``order_already_canceled``, ...), mapped onto the shared taxonomy in
  ``EXCHANGE_INFO['exceptions']``.
"""

import os
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

import inspect
import re
import time
from datetime import datetime
from time import sleep
from typing import Any, Dict  # noqa: F401

import requests

from nexrade.api.ondoperps import OndoperpsFutureApi
from nexrade.sdk.base import Base
from nexrade.sdk.base_future import BaseFuture
from nexrade.sdk.errors import (
    AUTHENTICATION,
    BAD_SYMBOL,
    INSUFFICIENT_FUNDS,
    INSUFFICIENT_MARGIN,
    INVALID_ORDER,
    INVALID_PRICE,
    INVALID_SIZE,
    ORDER_CLOSED,
    ORDER_NOT_FOUND,
    PERMISSION_DENIED,
    POST_ONLY_REJECTED,
    REDUCE_ONLY_REJECTED,
    TRADE_ERROR,
    CANCEL_ERROR,
    GENERAL_ERROR,
)
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record, unwrap_tickers_response
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager  # noqa: F401
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

#: Canonical timeframe -> venue resolution. A bare number is minutes; D/W/M
#: suffixes are daily/weekly/monthly (documented at /v1/perps/candles).
_TIMEFRAME_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '8h': '480',
    '12h': '720', '1d': '1D', '1w': '1W', '1M': '1M',
}
_TF_SECONDS = {
    '1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800,
    '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '8h': 28800,
    '12h': 43200, '1d': 86400, '1w': 604800, '1M': 2592000,
}

_OPEN_STATUSES = {'open', 'partiallyfilled', 'partial', 'new'}
_FILLED_STATUSES = {'fullyfilled', 'filled', 'done'}
_TERMINAL_STATUSES = _FILLED_STATUSES | {
    'canceled', 'cancelled', 'expired', 'rejected'}

EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    # One signed net quantity per market, no long/short position legs.
    'supports_hedge': 'false',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Matched -> skip_message; unmatched (rate limits, 5xx, transport) -> sleep
    # and retry. Specific codes precede broad substrings.
    'exceptions': {
        'insufficient_balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient_margin': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'account_in_liquidation': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'post_only_has_match': (POST_ONLY_REJECTED, TRADE_ERROR),
        'reduce_only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'order_already_canceled': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_already_cancelled': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_already_filled': (ORDER_CLOSED, CANCEL_ERROR),
        'order_not_in_cancellable_state': (ORDER_CLOSED, CANCEL_ERROR),
        'order_not_found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'invalid_order_size': (INVALID_SIZE, TRADE_ERROR),
        'invalid_size': (INVALID_SIZE, TRADE_ERROR),
        'invalid_price': (INVALID_PRICE, TRADE_ERROR),
        'price_must': (INVALID_PRICE, TRADE_ERROR),
        'bad_query_param': (INVALID_ORDER, TRADE_ERROR),
        'invalid_market': (BAD_SYMBOL, TRADE_ERROR),
        'market_not_found': (BAD_SYMBOL, TRADE_ERROR),
        'auth_missing': (AUTHENTICATION, GENERAL_ERROR),
        'account_not_allowed': (PERMISSION_DENIED, GENERAL_ERROR),
    },
    # No route to set leverage, and no settled-position-history route. Orders
    # have no native amend endpoint (modify_order emulates cancel + place).
    'unsupported_methods': ('set_leverage', 'get_historical_position'),
}


def _iso_to_ms(value):
    """Convert an ISO-8601 timestamp (incl. ns fractions) to epoch ms."""
    if value is None or value == '':
        return 0
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number >= 10 ** 12 else number * 1000
    text = str(value).strip()
    if text.isdigit():
        number = int(text)
        return number if number >= 10 ** 12 else number * 1000
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    # datetime.fromisoformat accepts at most 6 fractional digits, while the
    # venue emits nanoseconds ("...08:09:50.115965234Z").
    text = re.sub(r'(\.\d{6})\d+', r'\1', text)
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except (TypeError, ValueError):
        return 0


class OndoperpsFutureSdk(Base):
    """Ondo Perps (USD-settled perps, API-key HMAC signed)."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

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
        self.testnet = config.get('testnet', False)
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
            'get_market_trades': 10, 'get_my_trades': 10,
            'get_symbol_details': 10, 'get_tickers': 10,
            'get_precision': 10000, 'get_account_wallet': 100,
            'get_balance': 100, 'get_all_order': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache({**config, "redis_index": self.redis_index})
        self.qtyPrecisions = {}

        self.session_unauth = OndoperpsFutureApi(
            "", "", "", self.timeout, scraping=self.scraping,
            save_header=self.save_header, testnet=self.testnet)
        self.session_auth = OndoperpsFutureApi(
            self.api_key, self.secret, self.passphrase or "", self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet)

        # One signed position per market.
        self.is_hedge_mode = False

        if self.create_symbol_details:
            self.load_symbols()

    # ── infra ─────────────────────────────────────────────────────────────

    def is_success(self, json):
        """Envelope check: ``success: true`` (or TradingView's ``s: ok``)."""
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if json.get('success') is True:
            return True
        return json.get('s') == 'ok' and 'symbol' in json

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ── symbols ───────────────────────────────────────────────────────────

    @staticmethod
    def _base_of(symbol):
        """``BTCUSDT`` / ``BTC-USD.P`` / ``BTCUSD.P`` -> ``BTC``."""
        text = str(symbol or '').strip().upper()
        for sep in ('_', '/', ' ', '.'):
            text = text.replace(sep, '')
        text = re.sub(r'(USDP|USDT|USD)$', '', text)
        return text.rstrip('-')

    def reformat_symbol(self, symbol):
        """Unified symbol -> venue market id (``BTC-USD.P``). Idempotent."""
        if not symbol:
            return symbol
        text = str(symbol).strip().upper()
        if re.fullmatch(r'[A-Z0-9]+-USD\.P', text):
            return text
        base = self._base_of(text)
        return f"{base}-USD.P" if base else text

    @staticmethod
    def _unified_symbol(native):
        """Venue market id or base currency -> repo-standard ``<BASE>USDT``."""
        base = OndoperpsFutureSdk._base_of(native)
        return base + 'USDT' if base else ''

    # ── market data ───────────────────────────────────────────────────────

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask/bid price from the depth snapshot (0 on unusable book)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                value = cacheDict['value']
                return value['ask'] if is_ask else value['bid']
        try:
            params = {'market': self.reformat_symbol(symbol), 'depth': 1}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                raise Exception(response)
            result = response.get('result') or {}
            bids = result.get('bids') or []
            asks = result.get('asks') or []
            if not bids or not asks:
                return 0
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            if bid <= 0 or ask <= 0 or bid > ask:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """``(bid, ask)`` — the repo-wide tuple order."""
        bid = self.get_price(symbol, is_ask=False, delay=delay)
        ask = self.get_price(symbol, is_ask=True, delay=delay)
        return bid, ask

    def get_orderbook(self, symbol, limit=20, delay=-1):
        """Raw depth snapshot, cached per symbol for 30s."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'market': self.reformat_symbol(symbol),
                      'depth': max(1, min(int(limit), 100))}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """``{'bids': [[price, qty], ...], 'asks': [...]}``, best first."""
        try:
            params = {'market': self.reformat_symbol(symbol),
                      'depth': max(1, min(int(limit), 100))}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                return self.error_message
            result = response.get('result') or {}
            bids = sorted(
                [[float(e[0]), float(e[1])] for e in (result.get('bids') or [])],
                key=lambda x: x[0], reverse=True)
            asks = sorted(
                [[float(e[0]), float(e[1])] for e in (result.get('asks') or [])],
                key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Recent public trades, cached per symbol for 60s."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'market': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                response, 60)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """``[{'price','quantity','timestamp','is_buyer_maker'}, ...]``."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('result',), ('data',)])
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None:
                        aggressor = str(trade.get('aggressor_side', '')).lower()
                        is_buyer_maker = (aggressor == 'sell')
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('size', trade.get('quantity', 0))),
                        'timestamp': _iso_to_ms(trade.get('time', trade.get('timestamp'))),
                        'is_buyer_maker': bool(is_buyer_maker),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Raw OHLCV response (auth route; seconds in, ISO strings out)."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            end_ms = self._to_ms(end_time) or int(time.time() * 1000)
            start_ms = self._to_ms(start_time)
            if not start_ms:
                start_ms = end_ms - _TF_SECONDS[timeframe] * 1000 * limit
            params = {
                'market': self.reformat_symbol(symbol),
                'resolution': _TIMEFRAME_MAP[timeframe],
                'from': int(start_ms // 1000),
                'to': int(end_ms // 1000),
            }
            return self.session_auth.get_candles(params)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field OHLCV arrays ``[ts_ms, o, h, l, c, v, qv, trades]``, asc."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            end_ms = self._to_ms(end_time) or int(time.time() * 1000)
            start_ms = self._to_ms(start_time)
            if not start_ms:
                start_ms = end_ms - _TF_SECONDS[timeframe] * 1000 * limit
            params = {
                'market': self.reformat_symbol(symbol),
                'resolution': _TIMEFRAME_MAP[timeframe],
                'from': int(start_ms // 1000),
                'to': int(end_ms // 1000),
            }
            response = self.session_auth.get_candles(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('result') or []
            if not isinstance(candles, list):
                return self.error_message
            normalized = []
            for candle in candles:
                if not isinstance(candle, dict):
                    continue
                ts = _iso_to_ms(candle.get('startTime'))
                if not ts:
                    continue
                normalized.append([
                    ts,
                    float(candle.get('open', 0)),
                    float(candle.get('high', 0)),
                    float(candle.get('low', 0)),
                    float(candle.get('close', 0)),
                    float(candle.get('volume', 0)),
                    0.0,  # venue does not report quote volume on candles
                    0,    # nor a trade count
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """Bulk contract board (one public request, no symbol fan-out)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All contracts in the unified nexrade ticker schema."""
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[('result',), ('data',)])
            if not isinstance(records, list):
                return []
            normalized = []
            for record in records:
                if not isinstance(record, dict):
                    continue
                # `disabled` is the venue's availability flag. `isClosed` is
                # undocumented and is TRUE for most equity perps while their
                # book is live — never use it to drop a quoted market.
                if record.get('disabled'):
                    continue
                row = dict(record)
                row['symbol'] = self._unified_symbol(
                    record.get('market') or record.get('baseCurrency'))
                item = self.normalize_ticker_record(
                    row,
                    bid_keys=('bid', 'bidPrice'),
                    ask_keys=('ask', 'askPrice'),
                    vol_keys=('baseVolume', 'volume'),
                    quote_vol_keys=('quoteVolume', 'usdVolume'),
                    change_pct_keys=('priceChangePercent',),
                )
                if item:
                    self._attach_ticker_funding(
                        item, record.get('nextFundingRate'),
                        record.get('nextFundingRateTimestamp'), record.get('markPrice'))
                    normalized.append(item)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """``/v1/markets``: increments, margin brackets, trading state."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_markets({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by unified symbols (``BTCUSDT``).

        ``symbol=None`` returns every contract; a single symbol (``BTCUSDT``,
        ``btc_usdt``, ``BTCUSD`` or the native ``BTC-USD.P``) returns just that
        entry. Unknown symbols fall back to the PRECISIONS cache then ``{}``.
        """
        def _precision_key(native):
            return self._unified_symbol(native)

        def _process(info):
            base_step = str(info.get('baseIncrement') or '0')
            quote_step = str(info.get('quoteIncrement') or '0')
            margin = (info.get('marginInfo') or [{}])[0] or {}
            return {
                'pricePrecision': common.decimals_from_step(quote_step),
                'qtyPrecision': common.decimals_from_step(base_step),
                'minStepPrice': float(quote_step or 0),
                'minStepQty': float(base_step or 0),
                'sizeMultiplier': float(base_step or 0),
                'mintradeUSDT': 0.0,  # no venue minimum-notional field
                'minLever': 1,
                'maxLever': float(margin.get('maxLeverage') or 0),
                'maxtradingQty': float(info.get('maxPositionBaseSize') or 0),
                'nativeSymbol': info.get('market'),
                'contractMultiplier': 1.0,
            }

        def _entries():
            details = self.get_symbol_details(delay)
            if not isinstance(details, dict) or not self.is_success(details):
                return
            result = details.get('result')
            if not isinstance(result, dict):
                return
            perps = result.get('perps')
            if not isinstance(perps, dict):
                return
            pairs = perps.get('tradingPairs')
            if not isinstance(pairs, list):
                return
            for info in pairs:
                if not isinstance(info, dict):
                    continue
                if info.get('disabled') or str(info.get('tradingState', '')).upper() != 'TRADING':
                    continue
                native = info.get('market')
                key = _precision_key(native)
                if not key or key == 'USDT':
                    continue
                try:
                    yield key, native, _process(info)
                except (TypeError, ValueError, IndexError):
                    continue

        config = {}
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted:
                config[wanted] = entry
                return config
        cacheDict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cacheDict:
            config[wanted] = cacheDict['value']
        return config

    def get_funding_rate(self, symbol, delay=-1):
        """Current estimated funding rate (public funding_rates route)."""
        try:
            params = {'market': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_funding_rate(params)
            if not self.is_success(response):
                raise Exception(response)
            result = response.get('result') or {}
            return float(result.get('rate', 0))
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol, delay=-1):
        """Read the upcoming rate and its ISO settlement from the contract board."""
        try:
            native = self.reformat_symbol(symbol)
            raw = self.get_tickers(delay=delay)
            if not isinstance(raw, dict) or not self.is_success(raw):
                return self.error_message
            for item in raw.get('result') or []:
                if not isinstance(item, dict) or item.get('market') != native:
                    continue
                rate = item.get('nextFundingRate')
                settlement = item.get('nextFundingRateTimestamp')
                if rate in (None, ''):
                    # fundingRate can be the previous settlement, not the estimate.
                    rate = item.get('fundingRate')
                    settlement = None
                if rate in (None, ''):
                    return self.error_message
                return {
                    'funding_rate': float(rate),
                    'next_funding_time': self._next_funding_ms(settlement),
                    'mark_price': self._as_float(item.get('markPrice')),
                }
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    # ── account / positions ───────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        """Margin-account balance snapshot, cached per account."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_balance({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USD', delay=-1):
        """``(wallet_balance, available_margin)`` — the venue's one collateral.

        ``coin`` is accepted for signature parity and ignored: the margin
        account is USD-settled.
        """
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                return 0, 0
            result = wallet.get('result') if isinstance(wallet, dict) else None
            if not isinstance(result, dict):
                return 0, 0
            return (float(result.get('walletBalance') or 0),
                    float(result.get('availableMargin') or 0))
        except Exception as e:
            return self.log_error(e)

    def get_leverage(self, symbol, delay=-1):
        """Account leverage reported by the margin account (0 when absent)."""
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                return 0
            result = wallet.get('result') if isinstance(wallet, dict) else None
            return float((result or {}).get('leverage') or 0)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """All open positions, cached per account for 30s."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(),
                response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified position schema."""
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            rows = raw.get('result') if isinstance(raw, dict) else None
            if not isinstance(rows, list):
                return []
            out = []
            for p in rows:
                if not isinstance(p, dict):
                    continue
                try:
                    size = float(p.get('netQuantity') or 0)
                    if str(p.get('direction') or '').lower() == 'short':
                        size = -abs(size)
                    rec = self.normalize_position_record(
                        {**p, 'netQuantity': size},
                        symbol_keys=('market',),
                        size_keys=('netQuantity',),
                        side_from_sign=True,
                        entry_keys=('averageEntryPrice',),
                        mark_keys=(),
                        leverage_keys=(),
                        pnl_keys=('unrealizedPnl',),
                        liq_keys=(),
                        notional_keys=(),
                        margin_mode_keys=(),
                        ts_keys=(),
                    )
                    if rec:
                        rec['symbol'] = self._unified_symbol(rec.get('symbol'))
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None,
                                endTime=None, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        # The venue exposes open positions and order history, but no settled
        # position-history route.
        return self.unsupported_method(current_function)

    # ── orders ────────────────────────────────────────────────────────────

    @staticmethod
    def _order_id(order):
        result = order.get('result') if isinstance(order, dict) else None
        if isinstance(result, dict):
            return result.get('orderId') or result.get('clientOrderId')
        return None

    @staticmethod
    def order_normalize(raw):
        """Normalize an Ondo order to ``{orderId, externalId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        data = raw.get('result') if isinstance(raw.get('result'), dict) else raw
        oid = data.get('orderId') or data.get('orderID')
        if oid is None:
            return None
        return {
            'orderId': oid,
            'externalId': data.get('clientOrderId'),
            'avgPrice': data.get('avgPrice', data.get('price')),
            'status': data.get('status'),
        }

    @staticmethod
    def _order_status(order):
        result = order.get('result') if isinstance(order, dict) else None
        return str(result.get('status', '')).lower() if isinstance(result, dict) else ''

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        """Place a limit/market order. ``reduce`` -> ``reduceOnly``."""
        try:
            is_market = str(orderType).lower() == 'market'
            if clientOid is None:
                prefix = 'MARKET' if is_market else 'LIMIT'
                base = re.sub(r'[^A-Z0-9]', '', str(symbol).upper())[:12]
                clientOid = (prefix + base + "{:0>2d}".format(datetime.now().hour)
                             + str(common.random_digits(10)))
            params = {
                'market': self.reformat_symbol(symbol),
                'side': 'buy' if str(side).lower().startswith('b') else 'sell',
                'size': common.float_to_str(size),
                'clientOrderId': str(clientOid)[:64],
            }
            if is_market:
                params['type'] = 'market'
                # timeInForce and postOnly are rejected on market orders.
            else:
                params['type'] = 'limit'
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = 'IOC' if str(force).lower() in (
                    'ioc', 'fok') else 'GTC'
                if str(force).lower() in ('post_only', 'postonly', 'post-only'):
                    params['postOnly'] = True
            if reduce:
                params['reduceOnly'] = True
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0 and (orderId or clientOid):
            key = orderId or clientOid
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(key)))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if orderId:
                order_key = str(orderId)
            elif clientOid:
                order_key = 'client:' + str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order({'orderID': order_key})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Open orders for one market, cached per account/symbol."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'market': self.reformat_symbol(symbol),
                      'status': 'open', 'limit': 1000}
            response = self.session_auth.get_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol), response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId:
                order_key = str(orderId)
            elif clientOid:
                order_key = 'client:' + str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order({'orderID': order_key})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel every open order on one market."""
        try:
            params = {'market': self.reformat_symbol(symbol)}
            response = self.session_auth.cancel_orders(params)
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
        current_function = inspect.currentframe().f_code.co_name
        # Leverage is set per market bracket in /v1/markets; there is no route
        # to change it via the API.
        return self.unsupported_method(current_function)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None):
        """Emulate amend: read the order, cancel it, re-place with new terms."""
        try:
            old = self.get_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(old):
                return old
            result = old.get('result') or {}
            cancel = self.cancel_order(symbol, orderId=orderId,
                                       clientOid=clientOid)
            if not self.is_success(cancel):
                return cancel
            return self.place_order(
                symbol, newSize, newPrice, result.get('side', 'buy'),
                bool(result.get('reduceOnly')),
                orderType=result.get('type', 'limit'),
                clientOid=newClientOid)
        except Exception as e:
            return self.log_error(e)

    # ── order/position loops ──────────────────────────────────────────────

    def loop_order_limit(self, symbol, qty, side, reduce, price_precision,
                         is_long, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not reduce)
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(
                is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice),
                                                   price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status in _FILLED_STATUSES:
                    break
                if status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(
                        symbol, qty, side, reduce, price_precision, is_long, None)
            else:
                break
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_status(orderStatus)
                if status in _FILLED_STATUSES:
                    break
                if status in _TERMINAL_STATUSES:
                    placeOrder = self.loop_order_limit(
                        symbol, qty, side, reduce, price_precision, is_long, None)
            else:
                break
        return orderStatus

    def loop_order_fill(self, symbol, qty, side, reduce, price_precision,
                        is_long, is_market=True):
        placeOrder = self.error_message
        time_in_force = 'post_only'
        orderType = 'limit'
        is_ask = reduce if is_long else not reduce
        if is_market:
            is_ask = not is_ask
            time_in_force = 'ioc'
            orderType = 'market'
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice),
                                                   price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side,
                                          reduce, time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    def open_position_fill(self, symbol, qty, price_precision, is_long,
                           is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        if is_market:
            is_ask = not is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if not self.is_success(orderStatus):
                continue
            status = self._order_status(orderStatus)
            if status in _FILLED_STATUSES:
                return orderStatus
            if status in _TERMINAL_STATUSES:
                placeOrder = self.loop_order_fill(
                    symbol, qty, side, reduce, price_precision, is_long,
                    is_market)
                continue
            result = orderStatus.get('result') or {}
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.05)
                continue
            if float(tempPrice) != float(result.get('price') or 0):
                replaceOrder = self.modify_order(
                    symbol, common.float_to_str(tempPrice),
                    common.float_to_str(qty), self._order_id(placeOrder), None)
                if replaceOrder == self.skip_message:
                    return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long,
                            is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        if is_market:
            is_ask = not is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if not self.is_success(orderStatus):
                continue
            status = self._order_status(orderStatus)
            if status in _FILLED_STATUSES:
                break
            if status in _TERMINAL_STATUSES:
                placeOrder = self.loop_order_fill(
                    symbol, qty, side, reduce, price_precision, is_long,
                    is_market)
                continue
            result = orderStatus.get('result') or {}
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.05)
                continue
            if float(tempPrice) != float(result.get('price') or 0):
                replaceOrder = self.modify_order(
                    symbol, common.float_to_str(tempPrice),
                    common.float_to_str(qty), self._order_id(placeOrder), None)
                if replaceOrder == self.skip_message:
                    break
        return orderStatus

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order) and self._order_status(order) in _TERMINAL_STATUSES:
                break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)
        return cancel_status

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[],
                           skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if not orders_id:
            orders_id = []
            result = all_order.get('result') or []
            if not isinstance(result, list):
                return skipNewOrder
            native = self.reformat_symbol(symbol)
            for single_order in result:
                if not isinstance(single_order, dict):
                    continue
                if single_order.get('market') != native:
                    continue
                if str(single_order.get('side', '')).upper() != str(side).upper():
                    continue
                if bool(single_order.get('reduceOnly')) != reduce:
                    continue
                if skip_price and float(single_order.get('price') or 0) == float(skip_price):
                    continue
                order_key = single_order.get('orderId') or single_order.get('clientOrderId')
                if order_key:
                    orders_id.append(order_key)
        if orders_id:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)
        return skipNewOrder


if __name__ == "__main__":
    import env
