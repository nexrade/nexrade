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
import re
import random

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.apex import ApexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> ApeX Omni ``interval`` (minutes or D/W/M string).
# Supported by ApeX Omni: 1, 5, 15, 30, 60, 120, 240, 360, 720, D, W, M.
_TIMEFRAME_MAP = {
    '1m': '1', '3m': '1', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': 'D', '1w': 'W', '1M': 'M',
}

# Time-in-force mapping for ApeX Omni
_TIF_MAP = {
    'post_only': 'POST_ONLY',
    'gtc': 'GOOD_TIL_CANCEL',
    'ioc': 'IMMEDIATE_OR_CANCEL',
    'fok': 'FILL_OR_KILL',
}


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
        'api credential is invalid': (OPERATION_FAILED, TRADE_ERROR),
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid symbol': (BAD_SYMBOL, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'not allowed to trade': (OPERATION_FAILED, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'order has been completed': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position not exist': (POSITION_NOT_FOUND, TRADE_ERROR),
        'reduceonly': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
    },
}

class ApexFutureSdk(Base):
    """ApeX Omni DEX perpetual futures SDK (https://omni.apex.exchange).

    Key architecture & exchange characteristics:
    - Base URL: https://omni.apex.exchange (testnet: https://testnet.omni.apex.exchange)
    - API Prefix: /api/v3
    - Symbols:
      * Public market data (depth, ticker, klines, trades) uses unhyphenated ``BTCUSDT``.
      * Private trading (orders, margin, positions) & funding history uses hyphenated ``BTC-USDT``.
      * ``reformat_symbol`` normalizes to canonical ``BTCUSDT``; ``to_hyphen_symbol`` formats to ``BTC-USDT``.
    - Authentication:
      * HMAC-SHA256 of (timestamp + method + path + dataString) with base64-encoded secret.
      * Headers: APEX-API-KEY, APEX-SIGNATURE, APEX-TIMESTAMP, APEX-PASSPHRASE.
      * POST requests use application/x-www-form-urlencoded body.
    - Orders:
      * Standard 31 required methods implemented plus cancel_order.
      * Native amend is not supported on ApeX REST API; modify_order cancels old order.
      * **Placing an order needs TWO signatures**: the APEX-* header signature
        (api_key/secret — done by the client) *and* an L2 zkLink body signature
        derived from your `seeds` via the ZkLink native SDK, which nexrade does
        not bundle. Supply that `signature` (and `accountId`) via config or the
        per-call `signature=` kwarg; without it place_order returns
        error_message rather than sending a request the exchange will reject.
        Market data, cancels, positions, balance and leverage need only the
        header signature and work normally.

    Audited against  4.5.65 (``.apex``), which is the reference
    working integration. Confirmed matching: the double-signature scheme
    (header HMAC-SHA256 + L2 ZK body signature), ``BTC-USDT`` (``market['id']``)
    for trading vs ``BTCUSDT`` (``market['id2']``) for market data, the
    bulk ``/v3/data/all-ticker-info`` ticker route, ``expiration`` in seconds,
    taker fee ``0.0005``, ``brokerId`` ``6956``, and the ``/v3/account``
    positions + ``/v3/account-balance`` shapes. Order placement therefore
    depends on an externally-minted L2 signature (via the ``apexomni`` /
    ZkLink SDK) that nexrade does not bundle.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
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
        self.testnet = config.get('testnet', False)
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        self.margin_coin = config.get('margin_coin', 'USDT')
        # Order placement on ApeX needs an L2 zkLink signature minted from
        # `seeds` with the ZkLink native SDK (not bundled here). Callers supply
        # the resulting `signature` (per-call) plus `accountId`; `brokerId` and
        # the taker fee default match the live-validated  values.
        self.seeds = config.get('seeds')
        self.zk_signature = config.get('signature')
        self.account_id = config.get('accountId') or config.get('account_id')
        self.broker_id = config.get('brokerId', '6956')
        self.taker_fee_rate = config.get('takerFeeRate', '0.0005')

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
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}

        self.session_unauth = ApexFutureApi(
            "", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet
        )
        self.session_auth = ApexFutureApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header, testnet=self.testnet
        )

        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbol Helpers
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Canonical unhyphenated symbol for market data (e.g. ``BTCUSDT``)."""
        if not symbol:
            return symbol
        return str(symbol).upper().replace('_', '').replace('-', '').replace('/', '')

    def to_hyphen_symbol(self, symbol):
        """Hyphenated contract symbol for trading & funding (e.g. ``BTC-USDT``)."""
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('_', '').replace('/', '')
        if '-' in s:
            return s
        return re.sub(r'(USDT|USDC)$', r'-\1', s)

    # ------------------------------------------------------------------
    # Core Infrastructure
    # ------------------------------------------------------------------

    def is_success(self, json):
        """ApeX success envelopes data in ``{"data": ...}`` and errors with non-zero ``code``."""
        if not isinstance(json, (dict, list)):
            return False
        if isinstance(json, list):
            return True
        if 'code' in json and json['code'] != 0:
            return False
        if 'error' in json or 'errors' in json:
            return False
        if 'data' in json:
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
#         err_str = str(error).lower()
#
#         if any(code in err_str for code in (
#             'insufficient balance', 'invalid symbol', 'order not found',
#             'order has been completed', 'order canceled', 'position not exist',
#             'api credential is invalid', 'not allowed to trade'
#         )):
#             return self.skip_message
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if any(s in err_str for s in (
#                 'insufficient', 'balance', 'minimum', 'reduceonly', 'not exist'
#             )):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if 'not found' in err_str or 'canceled' in err_str:
#                 return self.skip_message
#
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ------------------------------------------------------------------
    # Market Data
    # ------------------------------------------------------------------

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask (or bid) as float. Returns 0 on empty book or bid >= ask."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            clean_sym = self.reformat_symbol(symbol)
            params = {'symbol': clean_sym, 'limit': 10}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data') or {}
                asks = data.get('a') or []
                bids = data.get('b') or []
                if not asks or not bids:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30
                )
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val.get('bid', 0), val.get('ask', 0)
        try:
            clean_sym = self.reformat_symbol(symbol)
            params = {'symbol': clean_sym, 'limit': 10}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                data = response.get('data') or {}
                asks = data.get('a') or []
                bids = data.get('b') or []
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30
                )
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=100, delay=-1):
        """Raw orderbook response from ApeX Omni."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            clean_sym = self.reformat_symbol(symbol)
            params = {'symbol': clean_sym, 'limit': limit}
            response = self.session_unauth.get_depth(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Normalized orderbook: ``{"bids": [[price, qty], ...], "asks": [...]}``."""
        try:
            clean_sym = self.reformat_symbol(symbol)
            params = {'symbol': clean_sym, 'limit': limit}
            response = self.session_unauth.get_depth(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') or {}
            raw_asks = data.get('a') or []
            raw_bids = data.get('b') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)[:limit]
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])[:limit]
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Recent public trades from ApeX Omni."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            clean_sym = self.reformat_symbol(symbol)
            params = {'symbol': clean_sym, 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize trades to ``[{'price', 'quantity', 'timestamp', 'is_buyer_maker'}]``."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []
            normalized = []
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    price = float(t.get('p') or 0)
                    qty = float(t.get('v') or 0)
                    ts = int(t.get('T') or 0)
                    side = str(t.get('S') or '').lower()
                    # If taker side is Sell, buyer was maker
                    is_buyer_maker = (side == 'sell')
                    normalized.append({
                        'price': price,
                        'quantity': qty,
                        'timestamp': ts,
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    @staticmethod
    def _to_apex_seconds(t):
        """Convert datetime/int/float to *seconds* for ApeX klines start/end.

        ApeX ``/v3/klines`` expects Unix seconds (not milliseconds like most
        exchanges).  Accepts epoch-seconds, epoch-ms, or datetime objects.
        """
        if t is None:
            return None
        if hasattr(t, 'timestamp'):
            return int(t.timestamp())
        v = int(t)
        # Heuristic: values >= 10**12 are already milliseconds → divide down
        return int(v / 1000) if v >= 10**12 else v

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Raw klines from ApeX Omni."""
        try:
            clean_sym = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP.get(timeframe, '1')
            params = {
                'symbol': clean_sym,
                'interval': native_tf,
                'limit': limit,
            }
            start_s = self._to_apex_seconds(start_time)
            end_s = self._to_apex_seconds(end_time)
            if start_s:
                params['start'] = start_s
            if end_s:
                params['end'] = end_s
            response = self.session_unauth.get_klines(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """8-field array ``[ts_ms, open, high, low, close, volume, quote_volume, trades]`` sorted ASCENDING."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            clean_sym = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP[timeframe]
            params = {
                'symbol': clean_sym,
                'interval': native_tf,
                'limit': limit,
            }
            start_s = self._to_apex_seconds(start_time)
            end_s = self._to_apex_seconds(end_time)
            if start_s:
                params['start'] = start_s
            if end_s:
                params['end'] = end_s

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            data = response.get('data') or {}
            candles = data.get(clean_sym) or []
            normalized = []
            for c in candles:
                try:
                    normalized.append([
                        int(c.get('t') or 0),
                        float(c.get('o') or 0),
                        float(c.get('h') or 0),
                        float(c.get('l') or 0),
                        float(c.get('c') or 0),
                        float(c.get('v') or 0),
                        float(c.get('tr', 0) or 0),
                        0,
                    ])
                except (ValueError, TypeError, KeyError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1, symbol=None):
        """Raw ticker data.

        When ``symbol`` is given, calls the single-symbol ``/v3/ticker``.
        Otherwise uses the bulk ``/v3/data/all-ticker-info`` route (one
        request, ~360 rows), the same endpoint  uses for fetchTickers.
        The bulk feed is slower (~8s) so it caches for a full TTL.
        """
        cache_id = self.reformat_symbol(symbol) if symbol else ""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), cache_id
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if symbol:
                clean_sym = self.reformat_symbol(symbol)
                params = {'symbol': clean_sym}
                response = self.session_unauth.get_ticker(params)
                if self.is_success(response):
                    self.redis_cache.save_data(
                        self.redis_cache.TICKER, self._cache_key(), cache_id, response, 30
                    )
                    return response
                raise Exception(response)
            else:
                response = self.session_unauth.get_all_ticker_info({})
                if self.is_success(response):
                    self.redis_cache.save_data(
                        self.redis_cache.TICKER, self._cache_key(), "", response, 30
                    )
                    return response
                raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1, symbol=None):
        """Return 24h ticker(s) in the unified nexrade schema."""
        try:
            raw = self.get_tickers(delay, symbol=symbol)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('data',)])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                enriched = dict(r)
                try:
                    last_p = float(enriched.get('lastPrice') or 0)
                    pcnt = float(enriched.get('price24hPcnt') or 0)
                    enriched['priceChangePercent'] = pcnt * 100.0
                    if 1.0 + pcnt > 0:
                        open_p = last_p / (1.0 + pcnt)
                        enriched['openPrice'] = open_p
                        enriched['priceChange'] = last_p - open_p
                except (ValueError, TypeError, ZeroDivisionError):
                    pass

                rec = self.normalize_ticker_record(
                    enriched,
                    symbol_keys=('symbol',),
                    last_keys=('lastPrice',),
                    open_keys=('openPrice',),
                    high_keys=('highPrice24h',),
                    low_keys=('lowPrice24h',),
                    vol_keys=('volume24h',),
                    quote_vol_keys=('turnover24h',),
                    change_keys=('priceChange',),
                    change_pct_keys=('priceChangePercent',),
                )
                if rec:
                    self._attach_ticker_funding(
                        rec, r.get('fundingRate'),
                        r.get('nextFundingTime'), r.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """Full config data from ApeX Omni (GET /symbols)."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_symbols({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Canonical precision struct (MEXC template).

        Keys are UNIFIED symbols without separators (``BTCUSDT``).
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            tick_size_str = str(info.get('tickSize') or '0.1')
            step_size_str = str(info.get('stepSize') or '0.001')
            min_order_size = float(info.get('minOrderSize') or 0.001)
            max_order_size = float(info.get('maxOrderSize') or 0) or None

            return {
                'pricePrecision': common.decimals_from_step(tick_size_str),
                'qtyPrecision': common.decimals_from_step(step_size_str),
                'minStepPrice': float(tick_size_str),
                'minStepQty': float(step_size_str),
                'sizeMultiplier': 1.0,  # Base coin denominated
                'mintradeUSDT': min_order_size,
                'mintradingQty': min_order_size,
                'minLever': int(float(info.get('displayMinLeverage') or 1)),
                'maxLever': int(float(info.get('displayMaxLeverage') or 100)),
                'maxtradingQty': max_order_size,
                'orderSizeMin': min_order_size,
                'orderSizeMax': max_order_size,
                'tickSize': float(tick_size_str),
                'nativeSymbol': info.get('symbol') or info.get('crossSymbolName') or '',
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('enableTrade') is False:
                    continue
                native = info.get('crossSymbolName') or info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config

        data = symbol_details.get('data') or {}
        contract_config = data.get('contractConfig') or {}
        items = contract_config.get('perpetualContract') or []
        if not isinstance(items, list):
            return config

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
            self.redis_cache.PRECISIONS, self._cache_key(), wanted
        )
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_funding_rate(self, symbol):
        """Raw funding history for a symbol (settled rates only)."""
        try:
            hyphen_sym = self.to_hyphen_symbol(symbol)
            params = {'symbol': hyphen_sym}
            response = self.session_unauth.get_history_funding(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """The ticker carries the upcoming settlement; historyFunds is retrospective."""
        try:
            market = self.reformat_symbol(symbol)
            if not market:
                return self.error_message
            raw = self.get_tickers(delay=0, symbol=market)
            if not self.is_success(raw):
                return self.error_message
            rows = self.unwrap_tickers_response(raw, candidate_paths=[('data',)])
            ticker = next((row for row in rows if isinstance(row, dict)
                           and self.reformat_symbol(row.get('symbol')) == market), None)
            if not ticker or ticker.get('fundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(ticker['fundingRate']),
                'next_funding_time': self._next_funding_ms(ticker.get('nextFundingTime')),
                'mark_price': float(ticker.get('markPrice') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Account & Positions (Authenticated)
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        """Fetch account balance info."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key()
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_account_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USDT', delay=-1):
        """Return (available, total) balance tuple."""
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet) or not isinstance(wallet, dict):
                return 0, 0
            data = wallet.get('data') or {}
            avail = float(data.get('availableBalance') or 0)
            total = float(data.get('totalEquityValue') or 0)
            return avail, total
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def my_position(self, delay=-1):
        """Fetch all open positions from /account."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key()
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_account({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return positions in the unified nexrade position schema."""
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            data = raw.get('data') or {}
            positions = data.get('positions') or []
            if not isinstance(positions, list):
                return []
            out = []
            for r in positions:
                if not isinstance(r, dict):
                    continue
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('symbol',),
                        size_keys=('size',),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'long': 'long', 'short': 'short', 'buy': 'long', 'sell': 'short'},
                        entry_keys=('entryPrice',),
                        ts_keys=('updatedTime', 'createdAt'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Fetch historical orders/positions."""
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'limit': min(int(limit or 10), 100)}
            if symbol:
                params['symbol'] = self.to_hyphen_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['beginTimeInclusive'] = int(start_ms)
            if end_ms:
                params['endTimeExclusive'] = int(end_ms)
            response = self.session_auth.get_history_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Set leverage by adjusting initial margin rate (reciprocal of leverage)."""
        try:
            hyphen_sym = self.to_hyphen_symbol(symbol)
            margin_rate = str(round(1.0 / float(leverage), 5))
            params = {
                'symbol': hyphen_sym,
                'initialMarginRate': margin_rate,
            }
            response = self.session_auth.set_initial_margin_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders (Authenticated)
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None, **kwargs):
        """Place an order on ApeX Omni (POST /api/v3/order).

        Request body mirrors the live-validated  shape: hyphenated
        ``symbol`` (BTC-USDT), ``side`` BUY/SELL, ``type`` LIMIT/MARKET,
        ``size``/``price`` as strings, ``timeInForce``, ``limitFee``,
        ``expiration`` in SECONDS (30-day default), ``clientId``,
        ``accountId`` and ``brokerId``.

        IMPORTANT — order placement needs a second, ON-CHAIN signature.
        Beyond the APEX-* header signature (api_key/secret, handled by the
        client), ApeX requires an L2 zkLink signature over the order in the
        ``signature`` field, produced from your ``seeds`` with the ZkLink
        native SDK (API Management > Omni Key in the ApeX app). nexrade does
        not bundle that SDK, so this method cannot mint ``signature`` itself.
        Supply it (and ``accountId``) via config or per-call kwargs — e.g.
        generated with the official ``apexomni`` package — and the order is
        sent unchanged. Without a ``signature`` the exchange rejects the
        order, so this returns ``error_message`` with a logged explanation
        rather than firing a request that is certain to fail.
        """
        try:
            hyphen_sym = self.to_hyphen_symbol(symbol)
            side_upper = str(side).upper()
            is_market = str(orderType).lower() == 'market'
            tif = _TIF_MAP.get(str(force).lower(), 'GOOD_TIL_CANCEL')

            if clientOid is None:
                prefix = 'MARKET' if is_market else 'LIMIT'
                clean_name = self.reformat_symbol(symbol)
                clientOid = prefix + clean_name + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))

            price_str = common.float_to_str(price) if not is_market else str(price or 0)
            size_str = common.float_to_str(size)
            # Taker fee default 0.0005 (0.05%) —  value; the previous
            # 0.005 inflated limitFee 10x.
            fee_rate = kwargs.get('takerFeeRate') or self.taker_fee_rate
            limit_fee = round(float(price_str or 0) * float(size_str or 0) * float(fee_rate), 6)

            signature = kwargs.get('signature') or self.zk_signature

            params = {
                'symbol': hyphen_sym,
                'side': side_upper,
                'type': 'MARKET' if is_market else 'LIMIT',
                'size': size_str,
                'price': price_str,
                'timeInForce': tif if not is_market else 'IMMEDIATE_OR_CANCEL',
                'clientId': str(clientOid)[:36],
                'reduceOnly': bool(reduce),
                'limitFee': str(limit_fee),
                'expiration': int(datetime.now().timestamp()) + 30 * 86400,
                'brokerId': self.broker_id,
            }
            if self.account_id:
                params['accountId'] = self.account_id

            # Optional conditional-order fields
            for k in ('triggerPrice', 'trailingPercent'):
                if kwargs.get(k) is not None:
                    params[k] = kwargs[k]

            if not signature:
                self.log(
                    "*SKIP* place_order | ApeX order placement requires an L2 "
                    "zkLink `signature` from your `seeds` (see SDK docstring); "
                    "pass signature= or set config['signature']."
                )
                return self.error_message
            params['signature'] = signature

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if any(s in str(e).lower() for s in (
                'insufficient balance', 'position size is zero', 'no position opened'
            )):
                return self.skip_message
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order by orderId or clientOid."""
        try:
            if orderId:
                response = self.session_auth.cancel_order({'id': str(orderId)})
            elif clientOid:
                response = self.session_auth.cancel_order_by_client_id({'id': str(clientOid)})
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel orders on a symbol, or cancel batch by ID list."""
        try:
            if orderId and isinstance(orderId, (list, tuple)):
                response = self.session_auth.cancel_batch_orders({'ids': [str(i) for i in orderId]})
            elif orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            else:
                hyphen_sym = self.to_hyphen_symbol(symbol)
                response = self.session_auth.cancel_all_orders({'symbol': hyphen_sym})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all open orders across all symbols."""
        try:
            response = self.session_auth.cancel_all_orders({})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Fetch single order detail."""
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if orderId:
                response = self.session_auth.get_order({'id': str(orderId)})
            elif clientOid:
                response = self.session_auth.get_order_by_client_id({'id': str(clientOid)})
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid),
                    response, 300
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Fetch open orders for a symbol."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            hyphen_sym = self.to_hyphen_symbol(symbol)
            response = self.session_auth.get_open_orders({'symbol': hyphen_sym})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol),
                    response, 30
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """ApeX has no native amend endpoint — cancel old order and let caller recreate."""
        try:
            cancel_result = self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(cancel_result):
                return self.error_message
            return {'code': 0, 'data': cancel_result.get('data'), 'msg': 'Order cancelled for replacement'}
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize ApeX order response to ``{orderId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        data = raw.get('data') or raw
        if not isinstance(data, dict):
            return None
        oid = data.get('id') or data.get('orderId')
        if not oid:
            return None
        return {
            'orderId': oid,
            'avgPrice': data.get('latestMatchFillPrice') or data.get('price'),
            'status': data.get('status'),
        }

    # ------------------------------------------------------------------
    # Position Lifecycle & Chasing Loops
    # ------------------------------------------------------------------

    def loop_cancel(self, symbol, orderid):
        """Retry cancel loop until order is confirmed gone."""
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderId=orderid)
            if self.is_success(order):
                data = order.get('data') or {}
                status = str(data.get('status', '')).upper()
                if status in ('FILLED', 'CANCELED', 'EXPIRED'):
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel orders on one side of a symbol."""
        skip_new_order = False
        hyphen_sym = self.to_hyphen_symbol(symbol)
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skip_new_order
        if not orders_id:
            orders_id = []
            order_list = all_order.get('data') if isinstance(all_order, dict) else (all_order if isinstance(all_order, list) else [])
            for order in (order_list or []):
                if not isinstance(order, dict):
                    continue
                if order.get('symbol') != hyphen_sym:
                    continue
                if str(order.get('side', '')).upper() != str(side).upper():
                    continue
                if bool(order.get('reduceOnly')) != bool(reduce):
                    continue
                if skip_price and float(order.get('price', 0)) == float(skip_price):
                    continue
                orders_id.append(order.get('id') or order.get('orderId'))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, orderId=oid)
            sleep(1)
        return skip_new_order

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        """Place a limit order in a retry loop, refreshing price each attempt."""
        place_order_res = self.error_message
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, reduce if is_long else not reduce)
            if current_price == 0:
                sleep(0.5)
                continue
            current_price = common.compare_price(is_long, reduce, temp_price, current_price)
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side, reduce)
            sleep(1)
        return place_order_res

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Open a position with a limit order and wait for acceptance/fill."""
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            data = place_order_res.get('data') or {}
            oid = data.get('id') or data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status in ('NEW', 'PENDING', 'OPEN', 'FILLED'):
                    break
                elif status in ('CANCELED', 'EXPIRED', 'REJECTED'):
                    place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Close a position with a reduce-only limit order and wait."""
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            data = place_order_res.get('data') or {}
            oid = data.get('id') or data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status in ('NEW', 'PENDING', 'OPEN', 'FILLED'):
                    break
                elif status in ('CANCELED', 'EXPIRED', 'REJECTED'):
                    place_order_res = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        """Fill an order with price-chasing or immediate market execution."""
        place_order_res = self.error_message
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        order_type = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'ioc'
            order_type = 'market'
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, is_ask)
            if current_price == 0:
                sleep(0.4)
                continue
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side, reduce, time_in_force, order_type)
            if place_order_res == self.skip_message:
                return place_order_res
            if not self.is_success(place_order_res):
                place_order_res = self.error_message
            sleep(0.09)
        return place_order_res

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open a position and chase price to fill."""
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if place_order_res == self.skip_message:
                return self.skip_message
            data = place_order_res.get('data') or {}
            oid = data.get('id') or data.get('orderId')
            if not oid:
                return self.error_message
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status == 'FILLED':
                    return order_status
                elif status in ('CANCELED', 'EXPIRED', 'REJECTED'):
                    place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.05)
                    continue
                current_order_price = odata.get('price')
                if current_order_price and float(temp_price) != float(current_order_price):
                    replace_order = self.modify_order(
                        symbol, common.float_to_str(temp_price), common.float_to_str(qty), orderId=oid
                    )
                    if replace_order == self.skip_message:
                        return order_status

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close a position and chase price to fill."""
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if place_order_res == self.skip_message:
                break
            data = place_order_res.get('data') or {}
            oid = data.get('id') or data.get('orderId')
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                odata = order_status.get('data') or {}
                status = str(odata.get('status', '')).upper()
                if status == 'FILLED':
                    break
                elif status in ('CANCELED', 'EXPIRED', 'REJECTED'):
                    place_order_res = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.4)
                    continue
                current_order_price = odata.get('price')
                if current_order_price and float(temp_price) != float(current_order_price):
                    replace_order = self.modify_order(
                        symbol, common.float_to_str(temp_price), common.float_to_str(qty), orderId=oid
                    )
                    if replace_order == self.skip_message:
                        return order_status
        return order_status


if __name__ == "__main__":
    import env

ApexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO