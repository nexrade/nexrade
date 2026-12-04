"""OrangeX perpetual-futures SDK (``https://api.orangex.com/api/v1``).

OrangeX is a **JSON-RPC 2.0** venue: every call goes through a single POST
endpoint with ``{"jsonrpc":"2.0","id":N,"method":"...","params":{...}}`` bodies.
Authentication is **OAuth bearer-token** (not per-request HMAC): tokens are
obtained via ``/public/auth`` using the ``client_signature`` grant type
(HMAC-SHA256 of ``clientId\\ntimestamp_ms\\nnonce\\n`` keyed by the secret),
then sent as ``Authorization: bearer <token>`` on every private call.

Things that bite, all verified against the live API:

* **Symbols are ``BTC-USDT-PERPETUAL``**, not ``BTCUSDT``. Each instrument
  also carries a ``show_name`` field (``BTCUSDT``) which is what callers use.
  :meth:`reformat_symbol` maps canonical ``BTCUSDT`` → ``BTC-USDT-PERPETUAL``.
* **No bulk ticker endpoint works unauthenticated.** ``/public/tickers`` returns
  empty results without params. Use ``/public/ticker?instrument_name=...`` for
  single symbols; ``get_tickers`` fans out across instruments from
  ``get_symbol_details``.
* **Klines require authentication** (``/private/get_tradingview_chart_data``).
  Public-only instances cannot fetch candles. Resolution values are minute
  strings (``"1"``, ``"5"``, ``"60"``) or ``"D"``; timestamps are in **seconds**.
* **Orders use separate ``/private/buy`` and ``/private/sell`` methods** rather
  than a unified place-order. The SDK's :meth:`place_order` dispatches based on
  ``side``. Order types are ``limit``/``market``; TIF is
  ``good_til_cancelled``/``fill_or_kill``/``immediate_or_cancel``; post-only is
  a boolean ``post_only`` flag.
* **Trade ``tick_direction``** is ``"buy"``/``"sell"`` — this is the taker side,
  so ``is_buyer_maker = (tick_direction == "sell")``.
* **Position side** accepts ``BOTH``, ``LONG``, ``SHORT``.
* **No native amend/modify** — :meth:`modify_order` cancels + recreates.
* **No native cancel-all-by-account** — :meth:`cancel_all_orders` iterates
  instruments or calls ``/private/cancel_all_by_currency``.
"""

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
import re
import random

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.orangex import OrangexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '8h': '480',
    '12h': '720', '1d': 'D', '1w': 'D', '1M': 'D',
}

_OPEN_STATES = ('open', 'untriggered')
_DONE_STATES = ('filled', 'closed')
_GONE_STATES = ('cancelled', 'rejected', 'expired')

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
    # OrangeX exposes no bulk ticker endpoint — /public/tickers returns []
    # and per-instrument ticker fans out ~578 signed requests. Both bulk
    # entry points return the skip sentinel; get_tickers_normalize is listed
    # under the aggregator fan-out name so is_unsupported() pre-filters it.
    'unsupported_methods': ('get_tickers', 'get_tickers_normalize'),
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'authentication failure': (AUTHENTICATION, TRADE_ERROR),
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'cancelled': (ORDER_CLOSED, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no service found': (OPERATION_FAILED, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position not found': (POSITION_NOT_FOUND, TRADE_ERROR),
        'reduce': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
    },
}

class OrangexFutureSdk(Base):
    """OrangeX USDT-margined perpetual futures SDK."""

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
        self.session_unauth = OrangexFutureApi(
            "", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = OrangexFutureApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet)
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Canonical ``BTCUSDT`` -> OrangeX ``BTC-USDT-PERPETUAL``."""
        if not symbol:
            return symbol
        s = str(symbol).upper().strip()
        if s.endswith('-PERPETUAL'):
            return s
        s = s.replace('_', '').replace('-', '').replace('/', '')
        for quote in ('USDT', 'USDC', 'USD'):
            if s.endswith(quote):
                base = s[:-len(quote)]
                return f"{base}-{quote}-PERPETUAL"
        return s

    def unformat_symbol(self, instrument_name):
        """OrangeX ``BTC-USDT-PERPETUAL`` -> canonical ``BTCUSDT``."""
        if not instrument_name:
            return instrument_name
        return str(instrument_name).upper().replace('-PERPETUAL', '').replace('-', '').replace('_', '')

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        """OrangeX JSON-RPC: success has ``result`` key, errors have ``error``."""
        if not isinstance(response, dict):
            return False
        if 'error' in response:
            return False
        return 'result' in response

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
#         err_str = str(error).lower()
#         if any(k in err_str for k in (
#             'insufficient', 'balance', 'not enough', 'position not found',
#             'order not found', 'authentication failure', 'no service found',
#         )):
#             return self.skip_message
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if any(k in err_str for k in ('insufficient', 'balance', 'minimum', 'reduce')):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if 'not found' in err_str or 'cancelled' in err_str:
#                 return self.skip_message
#         if not self.debug:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': inst, 'depth': 5})
            if self.is_success(response):
                data = response.get('result', {})
                bids = data.get('bids', [])
                asks = data.get('asks', [])
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                bid, ask = val.get('bid', 0), val.get('ask', 0)
                if not bid or not ask or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': inst, 'depth': 5})
            if self.is_success(response):
                data = response.get('result', {})
                bids = data.get('bids', [])
                asks = data.get('asks', [])
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': inst, 'depth': limit})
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
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': inst, 'depth': limit})
            if not self.is_success(response):
                return self.error_message
            data = response.get('result', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_last_trades(
                {'instrument_name': inst, 'count': min(limit, 100)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            data = response.get('result', {})
            trades = data.get('trades', []) if isinstance(data, dict) else []
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                if not isinstance(trade, dict):
                    continue
                try:
                    price = float(trade.get('price', 0))
                    qty = float(trade.get('amount', 0))
                    ts = int(trade.get('timestamp', 0))
                    direction = str(trade.get('tick_direction', '')).lower()
                    is_buyer_maker = (direction == 'sell')
                    normalized.append({
                        'price': price,
                        'quantity': qty,
                        'timestamp': ts,
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    # ------------------------------------------------------------------
    # Klines
    # ------------------------------------------------------------------

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            inst = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP.get(timeframe, '1')
            start_s = int(self._to_ms(start_time) / 1000) if start_time else None
            end_s = int(self._to_ms(end_time) / 1000) if end_time else None
            if not end_s:
                end_s = int(datetime.now().timestamp())
            if not start_s:
                mins = int(native_tf) if native_tf != 'D' else 1440
                start_s = end_s - mins * 60 * limit
            params = {
                'instrument_name': inst,
                'resolution': native_tf,
                'start_timestamp': str(start_s),
                'end_timestamp': str(end_s),
            }
            response = self.session_auth.get_klines(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            inst = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            end_s = int(end_ms / 1000) if end_ms else int(datetime.now().timestamp())
            if start_ms:
                start_s = int(start_ms / 1000)
            else:
                mins = int(native_tf) if native_tf != 'D' else 1440
                start_s = end_s - mins * 60 * limit
            params = {
                'instrument_name': inst,
                'resolution': native_tf,
                'start_timestamp': str(start_s),
                'end_timestamp': str(end_s),
            }
            response = self.session_auth.get_klines(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('result', {})
            if not isinstance(data, dict):
                return self.error_message
            ts_list = data.get('t', [])
            o_list = data.get('o', [])
            h_list = data.get('h', [])
            l_list = data.get('l', [])
            c_list = data.get('c', [])
            v_list = data.get('v', [])
            normalized = []
            for i in range(len(ts_list)):
                try:
                    ts = int(ts_list[i]) * 1000 if int(ts_list[i]) < 10**12 else int(ts_list[i])
                    normalized.append([
                        ts,
                        float(o_list[i]),
                        float(h_list[i]),
                        float(l_list[i]),
                        float(c_list[i]),
                        float(v_list[i]) if i < len(v_list) else 0.0,
                        0.0,
                        0,
                    ])
                except (ValueError, TypeError, IndexError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Tickers
    # ------------------------------------------------------------------

    def get_tickers(self, delay=-1):
        # NOTE: OrangeX exposes no bulk ticker endpoint — /public/tickers
        # returns [] for every param combo tried (see api/orangex/v1/future.py).
        # The per-instrument /public/ticker fans out one RPC per symbol and
        # needs ~578 sequential signed requests to enumerate the book, so the
        # method is declared unsupported rather than hot-blocking for minutes
        # and returning a stale mix. get_tickers_normalize reuses the same path
        # and therefore inherits the same limitation — use get_price /
        # get_tickers_normalize on other venues, or a single-symbol cache
        # population, instead.
        return self.unsupported_method('get_tickers')

    def get_tickers_normalize(self, delay=-1):
        return self.unsupported_method('get_tickers')

    # ------------------------------------------------------------------
    # Instruments & Precision
    # ------------------------------------------------------------------

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_instruments({'kind': 'perpetual'})
            if self.is_success(response):
                items = response.get('result', [])
                active = [i for i in items if isinstance(i, dict) and i.get('is_active')]
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    active, 9999)
                return active
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        def _precision_key(native):
            s = str(native or '').upper()
            s = s.replace('-PERPETUAL', '').replace('-', '').replace('_', '')
            return s

        def _process_symbol_info(info):
            tick = float(info.get('tick_size', '0.01'))
            qty_prec = int(info.get('quantityPrec', 0))
            min_qty = float(info.get('min_trade_amount', info.get('min_qty', 0)))
            min_notional = float(info.get('min_notional', 0))
            lever = int(info.get('leverage', 100))
            return {
                'pricePrecision': len(common.float_to_str(tick).split('.')[-1]) if '.' in common.float_to_str(tick) else 0,
                'qtyPrecision': qty_prec,
                'minStepPrice': tick,
                'minStepQty': min_qty,
                'sizeMultiplier': min_qty if min_qty > 0 else 10**(-qty_prec),
                'mintradeUSDT': min_notional,
                'minLever': 1,
                'maxLever': lever,
                'maxtradingQty': float(info.get('close_only_limit_qty', 0) or 0),
                'nativeSymbol': info.get('instrument_name', ''),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if not info.get('is_active'):
                    continue
                native = info.get('instrument_name', '')
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, list):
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
        return config

    def get_funding_rate_normalize(self, symbol, delay=-1):
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_unauth.get_ticker({'instrument_name': inst})
            if self.is_success(response):
                data = response.get('result', {})
                fr = float(data.get('funding_rate', 0) or 0)
                mark = float(data.get('mark_price', 0) or 0)
                return {'funding_rate': fr, 'mark_price': mark, 'next_funding_time': 0}
            return {}
        except Exception as e:
            return self.log_error(e) or {}

    # ------------------------------------------------------------------
    # Account & Positions
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_assets_info(
                {'asset_type': ['PERPETUAL']})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(),
                    self._user_key(), response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.

        OrangeX's API is Deribit-lineage JSON-RPC (``result`` envelope,
        ``instrument_name``, ``private/get_positions``), so the position object
        is keyed the Deribit way with generic fallbacks for the camelCase
        variants other Deribit clones emit. OrangeX publishes no position
        sample publicly, so the key lists stay deliberately wide rather than
        pinning one unverified spelling. ``instrument_name`` is native
        ``BTC-USDT-PERPETUAL``; ``unformat_symbol`` maps it to canonical
        ``BTCUSDT``.
        """
        try:
            raw = self.my_position(delay)
            # ``my_position`` returns None (not a raise) on failure.
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(
                raw,
                candidate_paths=[('result',), ('result', 'positions'),
                                 ('result', 'data'), ('data',)],
            )
            out = []
            for r in records:
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instrument_name', 'instrument',
                                     'symbol', 'instrumentName'),
                        symbol_fn=self.unformat_symbol,
                        size_keys=('size', 'position_qty', 'amount', 'qty',
                                   'quantity'),
                        side_keys=('direction', 'position_side', 'side',
                                   'positionSide'),
                        # Deribit ``direction`` is buy/sell; the shared map
                        # already covers it. ``position_side`` is
                        # LONG/SHORT/BOTH. Keep ``direction`` out of
                        # ``positionSide`` so that field stays the canonical
                        # long/short leg name rather than ``buy``.
                        position_side_keys=('position_side', 'positionSide',
                                            'posSide'),
                        side_from_sign=False,
                        entry_keys=('average_price', 'avg_price', 'entry_price',
                                    'avgPx', 'entryPrice'),
                        mark_keys=('mark_price', 'markPrice', 'markPx'),
                        leverage_keys=('leverage', 'lever', 'leverageValue'),
                        pnl_keys=('floating_profit_loss', 'total_profit_loss',
                                  'unrealized_pnl', 'upl', 'unrealizedPnl'),
                        liq_keys=('estimated_liquidation_price',
                                  'liquidation_price', 'liqPx'),
                        notional_keys=('notional', 'positionValue', 'value',
                                       'markValue'),
                        margin_mode_keys=('margin_model', 'margin_mode',
                                          'mgnMode'),
                        margin_mode_map={
                            'cross_pm': 'cross', 'full': 'cross',
                            'isolated_pm': 'isolated',
                            'segregated_pm': 'isolated', 'fixed': 'isolated',
                            'portfolio': 'cross',
                        },
                        ts_keys=('timestamp', 'updated_timestamp',
                                 'creation_timestamp', 'uTime', 'cTime'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            if symbol:
                params['instrument_name'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_order_history_by_currency(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        try:
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
                clientOid = (prefix + cleaned +
                             "{:0>2d}".format(datetime.now().hour) +
                             str(common.random_digits(10)))
                clientOid = clientOid[:36]
            inst = self.reformat_symbol(symbol)
            tif_map = {
                'post_only': 'good_til_cancelled',
                'gtc': 'good_til_cancelled',
                'ioc': 'immediate_or_cancel',
                'fok': 'fill_or_kill',
            }
            tif = tif_map.get(force.lower(), 'good_til_cancelled')
            is_post_only = (force.lower() == 'post_only')
            params = {
                'instrument_name': inst,
                'amount': common.float_to_str(size),
                'type': orderType.lower(),
                'time_in_force': tif,
                'post_only': is_post_only,
                'reduce_only': bool(reduce),
                'custom_order_id': clientOid,
            }
            if orderType.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            if self.is_hedge_mode or is_hedge:
                hedged = self.is_hedge_mode if is_hedge is None else is_hedge
                if hedged:
                    is_long_leg = (side.lower() == 'buy') != reduce
                    params['position_side'] = 'LONG' if is_long_leg else 'SHORT'
            method = '/private/buy' if side.lower() == 'buy' else '/private/sell'
            response = self.session_auth.sign_request(method, params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['custom_order_id'] = str(clientOid)
            response = self.session_auth.cancel(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            results = []
            for oid in (orderId or []):
                r = self.cancel_order(symbol, orderId=oid)
                results.append(r)
            for cid in (clientOid or []):
                r = self.cancel_order(symbol, clientOid=cid)
                results.append(r)
            return results if results else self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            response = self.session_auth.cancel_all_by_currency(
                {'currency': 'USDT', 'kind': 'perpetual'})
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize an OrangeX order response to a unified dict.

        Input:  the Deribit-lineage ``{result: {...}}`` envelope returned by
                ``get_order`` / ``open_position_fill`` / ``close_position_fill``,
                or the place-order ack ``{result: {order: {...}}}``.
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        result = raw.get('result')
        if not isinstance(result, dict):
            return None
        order = result.get('order')
        item = order if isinstance(order, dict) else result
        order_id = item.get('order_id') or item.get('orderId')
        if not order_id:
            return None
        return {
            'orderId': order_id,
            'avgPrice': (item.get('average_price') or item.get('avg_price')
                         or item.get('price')),
            'status': (item.get('order_state') or item.get('state')
                       or item.get('status')),
        }

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId or clientOid:
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(orderId or clientOid))
                if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        try:
            params = {}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['custom_order_id'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_state(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(orderId or clientOid), response, 300)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders_by_instrument(
                {'instrument_name': inst})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None):
        try:
            cancel_result = self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(cancel_result):
                return self.error_message
            return {'msg': 'cancelled_recreate_needed'}
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            inst = self.reformat_symbol(symbol)
            response = self.session_auth.adjust_leverage({
                'instrument_name': inst,
                'leverage': str(leverage),
            })
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                data = order.get('result', {})
                state = str(data.get('order_state', '')).lower()
                if state in _GONE_STATES or state in _DONE_STATES:
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY',
                           orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            data = all_order.get('result', []) if isinstance(all_order, dict) else []
            for single_order in (data if isinstance(data, list) else []):
                if not isinstance(single_order, dict):
                    continue
                order_side = str(single_order.get('direction', '')).upper()
                if order_side == 'BUY' and single_order.get('position_side') == 'SHORT':
                    order_is_reduce = True
                elif order_side == 'SELL' and single_order.get('position_side') == 'LONG':
                    order_is_reduce = True
                else:
                    order_is_reduce = single_order.get('reduce_only', False)
                inst = single_order.get('instrument_name', '')
                if self.unformat_symbol(inst) != symbol.upper().replace('_', '').replace('-', ''):
                    continue
                if order_side != side.upper():
                    continue
                if order_is_reduce != reduce:
                    continue
                if float(single_order.get('price', 0) or 0) == skip_price:
                    continue
                oid = single_order.get('order_id')
                if oid:
                    orders_id.append(oid)
        if orders_id:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId=orderId)
            sleep(1)

    def loop_order_limit(self, symbol, qty, side, reduce, price_precision,
                         is_long, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not is_long)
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
            result = placeOrder.get('result', {}) if isinstance(placeOrder, dict) else {}
            oid = result.get('order', {}).get('order_id') if isinstance(result, dict) else None
            if not oid:
                break
            orderStatus = self.get_order(symbol, orderId=oid)
            if self.is_success(orderStatus):
                data = orderStatus.get('result', {})
                status = str(data.get('order_state', '')).lower()
                if status in _DONE_STATES or status in _OPEN_STATES:
                    break
                elif status in _GONE_STATES:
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
            result = placeOrder.get('result', {}) if isinstance(placeOrder, dict) else {}
            oid = result.get('order', {}).get('order_id') if isinstance(result, dict) else None
            if not oid:
                break
            orderStatus = self.get_order(symbol, orderId=oid)
            if self.is_success(orderStatus):
                data = orderStatus.get('result', {})
                status = str(data.get('order_state', '')).lower()
                if status in _DONE_STATES or status in _OPEN_STATES:
                    break
                elif status in _GONE_STATES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def loop_order_fill(self, symbol, qty, side, reduce, price_precision,
                        is_long, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'ioc'
            orderType = 'market'
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce,
                                          time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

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
            result = placeOrder.get('result', {}) if isinstance(placeOrder, dict) else {}
            oid = result.get('order', {}).get('order_id') if isinstance(result, dict) else None
            if not oid:
                break
            orderStatus = self.get_order(symbol, orderId=oid)
            if self.is_success(orderStatus):
                data = orderStatus.get('result', {})
                status = str(data.get('order_state', '')).lower()
                if status == 'filled':
                    return orderStatus
                elif status in _GONE_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(data.get('price', 0) or 0):
                    replaceOrder = self.modify_order(
                        symbol, common.float_to_str(tempPrice),
                        common.float_to_str(qty), orderId=oid)
                    if replaceOrder == self.skip_message:
                        return orderStatus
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
            result = placeOrder.get('result', {}) if isinstance(placeOrder, dict) else {}
            oid = result.get('order', {}).get('order_id') if isinstance(result, dict) else None
            if not oid:
                break
            orderStatus = self.get_order(symbol, orderId=oid)
            if self.is_success(orderStatus):
                data = orderStatus.get('result', {})
                status = str(data.get('order_state', '')).lower()
                if status == 'filled':
                    break
                elif status in _GONE_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(data.get('price', 0) or 0):
                    replaceOrder = self.modify_order(
                        symbol, common.float_to_str(tempPrice),
                        common.float_to_str(qty), orderId=oid)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

if __name__ == "__main__":
    import env

OrangexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO