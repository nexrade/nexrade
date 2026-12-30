"""
Polymarket Perps — futures SDK wrapper.

Polymarket's perpetuals venue is a self-custody, off-chain-matched perp
exchange quoted in **pUSD** (a USD stablecoin on Polygon). Unlike the
prediction-market CLOB it is a *separate* API: ``api.perpetuals.polymarket.com``.

Three auth layers (see ``nexrade/api/polymarket/v1/future.py``):

* public market data — no credentials;
* account reads — the ``polymarket-proxy`` / ``polymarket-secret`` headers;
* trading — those headers **plus** an EIP-712 signature by the proxy key over
  ``keccak256(msgpack(compact_op))``.

Venue facts that shape this wrapper:

* **Instruments are numeric.** Orders address ``iid`` (instrument id), never a
  symbol, so the SDK keeps an id table and resolves symbols to ids.
* **No position side.** One position per instrument, so ``supports_hedge`` is
  false and every order is simply buy/sell + reduce-only.
* **Tickers carry no bid/ask** but ``/v1/info/bbo`` returns best bid/offer for
  every instrument in one call, so the two feeds are merged (same pattern as
  the Binance/Toobit bookTicker merges).
* **Book depth is whitelisted** to ``{10, 100, 500, 1000}``.
* **Kline intervals** are ``1s/1m/5m/15m/30m/1h/4h/6h/12h/1d/1w`` — no 3m,
  2h, 8h, 3d or 1M.
* **Request signing needs MessagePack** (``pip install nexrade[perps]``).
  Public-data use is unaffected.
"""

import os
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep
import time
import inspect
import random
from typing import Any, Dict  # noqa: F401

import requests

from nexrade.api.polymarket import PolymarketFutureApi
from nexrade.sdk.base import Base
from nexrade.sdk.base_future import BaseFuture
from nexrade.sdk.errors import (
    INSUFFICIENT_MARGIN,
    INVALID_LEVERAGE,
    INVALID_ORDER,
    INVALID_PRICE,
    INVALID_SIZE,
    OPERATION_FAILED,
    ORDER_NOT_FOUND,
    POSITION_NOT_FOUND,
    POST_ONLY_REJECTED,
    REDUCE_ONLY_REJECTED,
    RISK_LIMIT_EXCEEDED,
    TRADE_ERROR,
)
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager  # noqa: F401
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Live-verified 2026-11 against /v1/info/klines: any other interval answers
# HTTP 400 "unknown variant". 3m/2h/8h/3d/1M are NOT available.
_TIMEFRAME_MAP = {
    '1s': '1s', '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '6h': '6h', '12h': '12h', '1d': '1d', '1w': '1w',
}

#: Milliseconds per native interval — sizes the default kline window.
_TF_MS = {
    '1s': 1_000, '1m': 60_000, '5m': 300_000, '15m': 900_000,
    '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000,
    '6h': 21_600_000, '12h': 43_200_000, '1d': 86_400_000,
    '1w': 604_800_000,
}

#: ``/v1/info/book`` accepts only these depths.
_BOOK_DEPTHS = (10, 100, 500, 1000)

_OPEN_STATUSES = {'open', 'new', 'live', 'accepted', 'pending', 'partially_filled',
                  'partiallyfilled', 'partial'}
_TERMINAL_STATUSES = {'filled', 'cancelled', 'canceled', 'rejected', 'expired',
                      'settled', 'closed', 'terminal'}

EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    # One position per instrument; the order schema has no position side.
    'supports_hedge': 'false',
    # No testnet host exists for the perps venue.
    'supports_testnet': 'false',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # The venue's documented error strings (docs.polymarket.com/perps/errors).
    # Matched -> skip_message; unmatched (rate limits, 5xx, transport) -> retry.
    'exceptions': {
        'insufficient_margin': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'insufficient margin': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'margin_below_required_initial': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'invalid_margin_amount': (INVALID_SIZE, TRADE_ERROR),
        'invalid_margin_mode': (INVALID_ORDER, TRADE_ERROR),
        'position_exists': (OPERATION_FAILED, TRADE_ERROR),
        'open_orders_exist': (OPERATION_FAILED, TRADE_ERROR),
        'invalid_leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'blp_leverage_locked': (OPERATION_FAILED, TRADE_ERROR),
        'price exceeds allowed decimal places': (INVALID_PRICE, TRADE_ERROR),
        'price exceeds allowed significant figures': (INVALID_PRICE, TRADE_ERROR),
        'price cannot be zero': (INVALID_PRICE, TRADE_ERROR),
        'gtc orders require a price': (INVALID_PRICE, TRADE_ERROR),
        'quantity must be positive': (INVALID_SIZE, TRADE_ERROR),
        'quantity exceeds allowed decimal places': (INVALID_SIZE, TRADE_ERROR),
        'quantity exceeds allowed significant figures': (INVALID_SIZE, TRADE_ERROR),
        'order must have minimum value': (INVALID_SIZE, TRADE_ERROR),
        'fok orders cannot be post-only': (INVALID_ORDER, TRADE_ERROR),
        'ioc orders cannot be post-only': (POST_ONLY_REJECTED, TRADE_ERROR),
        'post only order would': (POST_ONLY_REJECTED, TRADE_ERROR),
        'reduce only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'no orders provided': (INVALID_ORDER, TRADE_ERROR),
        'client order id cannot be all zeros': (INVALID_ORDER, TRADE_ERROR),
        'duplicate_order_in_batch': (INVALID_ORDER, TRADE_ERROR),
        'order_not_modifiable': (OPERATION_FAILED, TRADE_ERROR),
        'order_has_tpsl': (OPERATION_FAILED, TRADE_ERROR),
        'modify_quantity_not_above_filled': (INVALID_SIZE, TRADE_ERROR),
        'modify_would_cross': (INVALID_PRICE, TRADE_ERROR),
        'modify_no_op': (OPERATION_FAILED, TRADE_ERROR),
        'modify_already_pending': (OPERATION_FAILED, TRADE_ERROR),
        'modify_limit_reached': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'order_already_terminal': (ORDER_NOT_FOUND, TRADE_ERROR),
        'order_not_in_orderbook': (ORDER_NOT_FOUND, TRADE_ERROR),
        'order_not_pending_engine': (ORDER_NOT_FOUND, TRADE_ERROR),
        'order_unknown': (ORDER_NOT_FOUND, TRADE_ERROR),
        'order_not_found': (ORDER_NOT_FOUND, TRADE_ERROR),
        'position_not_found': (POSITION_NOT_FOUND, TRADE_ERROR),
        'instrument_not_found': (OPERATION_FAILED, TRADE_ERROR),
        'instrument_close_only': (OPERATION_FAILED, TRADE_ERROR),
        'instrument_settled': (OPERATION_FAILED, TRADE_ERROR),
        'account_liquidating': (OPERATION_FAILED, TRADE_ERROR),
        'account not found for proxy': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'withdrawal_not_allowlisted': (OPERATION_FAILED, TRADE_ERROR),
    },
}


class PolymarketFutureSdk(Base):
    """Polymarket perpetuals (pUSD-margined, EIP-712 signed)."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        # api_key = owner EVM address, secret = owner private key (registration
        # only). Trading is signed by the proxy key.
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

        # Proxy credentials: pre-registered ones win; otherwise register lazily
        # on the first authenticated call (owner key required).
        self.proxy_address = config.get('proxy_address', '') or ''
        self.proxy_secret = config.get('proxy_secret', '') or ''
        self.proxy_key = config.get('proxy_key', '') or ''
        self._proxy_attempted = False

        self.session_unauth = PolymarketFutureApi(
            "", "", "", self.timeout, scraping=self.scraping)
        self.session_auth = PolymarketFutureApi(
            self.api_key, self.secret, self.passphrase or "", self.timeout,
            proxies=self.proxies, proxy_address=self.proxy_address,
            proxy_secret=self.proxy_secret, proxy_key=self.proxy_key)

        # Instrument tables — iid is the only thing the order API understands.
        self.symbol_to_id = {}
        self.id_to_symbol = {}
        self._instruments = {}
        self._symbol_details = None

        # One position per instrument.
        self.is_hedge_mode = False

        if self.create_symbol_details:
            self.load_symbols()

    # ── infra ────────────────────────────────────────────────────────────

    def is_success(self, json):
        """A bare list is data; a dict is OK unless it says otherwise."""
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        if 'status' in json:
            return json.get('status') == 'ok'
        return True

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ── credentials / symbols ────────────────────────────────────────────

    def _ensure_credentials(self):
        """Register a proxy credential on first authenticated use.

        Needs the owner private key. Returns True when the proxy headers and
        the proxy signing key are all present.
        """
        if (self.session_auth.proxy_address and self.session_auth.proxy_secret
                and self.session_auth.proxy_key):
            return True
        if self._proxy_attempted:
            return False
        self._proxy_attempted = True
        if not (self.api_key and self.secret):
            return False
        try:
            from eth_account import Account
            proxy_key = self.proxy_key
            if not proxy_key:
                proxy_key = Account.create().key.hex()
                if not proxy_key.startswith('0x'):
                    proxy_key = '0x' + proxy_key
                self.proxy_key = proxy_key
            result = self.session_auth.register_proxy(self.api_key, proxy_key)
            if isinstance(result, dict) and result.get('secret'):
                self.proxy_address = result['proxy']
                self.proxy_secret = result['secret']
                self.session_auth.proxy_key = proxy_key
                return True
        except Exception:
            return False
        return False

    def reformat_symbol(self, symbol):
        """Unified symbol -> the venue's ``BASE-USD`` form.

        ``BTCUSDT`` / ``BTCUSD`` / ``BTC_USD`` all become ``BTC-USD``; a
        venue-native symbol passes through.
        """
        if not symbol:
            return symbol
        text = str(symbol).strip().upper().replace('_', '-')
        if '-' in text:
            return text
        if text.endswith('USDT'):
            return text[:-4] + '-USD'
        if text.endswith('USD'):
            return text[:-3] + '-USD'
        return text

    def _symbol_key(self, symbol):
        """Separator-free lookup key (BTC-USD / BTCUSDT -> BTCUSD)."""
        native = str(self.reformat_symbol(symbol) or '')
        return native.upper().replace('-', '').replace('_', '') \
            .replace('/', '').replace(' ', '')

    def _rebuild_tables(self, instruments):
        if not isinstance(instruments, list):
            return
        self._instruments = {}
        self.symbol_to_id = {}
        self.id_to_symbol = {}
        for item in instruments:
            if not isinstance(item, dict):
                continue
            iid = item.get('instrument_id')
            sym = item.get('symbol')
            if iid is None or not sym:
                continue
            self._instruments[iid] = item
            self.symbol_to_id[self._symbol_key(sym)] = iid
            self.symbol_to_id[str(sym).upper()] = iid
            self.id_to_symbol[iid] = sym

    def _instrument_id(self, symbol):
        """Resolve a symbol to its numeric instrument id (None if unknown)."""
        key = self._symbol_key(symbol)
        if key in self.symbol_to_id:
            return self.symbol_to_id[key]
        native = str(self.reformat_symbol(symbol)).upper()
        if native in self.symbol_to_id:
            return self.symbol_to_id[native]
        details = self.get_symbol_details(999)
        if isinstance(details, list):
            self._rebuild_tables(details)
        return self.symbol_to_id.get(key) or self.symbol_to_id.get(native)

    def _instrument_meta(self, symbol):
        """Raw instrument record for a symbol (or None)."""
        iid = self._instrument_id(symbol)
        if iid is not None and iid in self._instruments:
            return self._instruments[iid]
        details = self._symbol_details
        if not isinstance(details, list):
            details = self.get_symbol_details(999)
        if isinstance(details, list):
            self._rebuild_tables(details)
            return self._instruments.get(iid) if iid is not None else None
        return None

    @staticmethod
    def _snap_depth(limit):
        """Book depth is whitelisted to {10, 100, 500, 1000}."""
        try:
            want = int(limit)
        except (TypeError, ValueError):
            want = 10
        for d in _BOOK_DEPTHS:
            if want <= d:
                return d
        return _BOOK_DEPTHS[-1]

    @staticmethod
    def _new_coid():
        """Client order id must be 32 lowercase hex characters."""
        return os.urandom(16).hex()

    @staticmethod
    def _now_ms():
        return int(time.time() * 1000)

    @staticmethod
    def _num_str(value):
        """Shortest positional decimal string — no ``.0`` tail.

        The venue validates price/quantity against ``price_decimals`` /
        ``quantity_decimals``, so an integer-looking price must not ship as
        ``64000.0`` on an instrument that allows zero decimals.
        """
        from decimal import Decimal
        try:
            return format(Decimal(str(float(value))).normalize(), 'f')
        except (TypeError, ValueError, ArithmeticError):
            return '0'

    @staticmethod
    def _status_of(order):
        if not isinstance(order, dict):
            return ''
        return str(order.get('status', '')).strip().lower()

    def _ack_oid(self, ack):
        """Order id out of a placement ack (list or dict)."""
        if isinstance(ack, list):
            ack = ack[0] if ack else None
        if isinstance(ack, dict):
            return ack.get('oid')
        return None

    # ── market data ──────────────────────────────────────────────────────

    def get_symbol_details(self, delay=-1):
        """All perp instruments (numeric ids, symbols, precision, risk tiers)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_instruments({})
            if self.is_success(response):
                self._symbol_details = response
                self._rebuild_tables(response)
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask (default) or best bid from the bulk BBO feed."""
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")
            response = self.session_unauth.get_bbo({'instrument_id': iid})
            if not self.is_success(response):
                raise Exception(response)
            row = response[0] if isinstance(response, list) and response else response
            if not isinstance(row, dict):
                raise Exception(response)
            bid = float(row.get('bid_price') or 0)
            ask = float(row.get('ask_price') or 0)
            if bid == 0 and ask == 0:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), cache_id,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=100, delay=-1):
        """Raw ``/v1/info/book`` response."""
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")
            params = {'instrument_id': iid, 'depth': self._snap_depth(limit)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), cache_id,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """``{"bids": [[px, qty], ...], "asks": [[px, qty], ...]}``."""
        try:
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")
            params = {'instrument_id': iid, 'depth': self._snap_depth(limit)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            raw_bids = response.get('bids', []) or []
            raw_asks = response.get('asks', []) or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=500, delay=-1):
        """Recent public trades (raw ``{data, more}``)."""
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")
            response = self.session_unauth.get_trades({'instrument_id': iid})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), cache_id,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """``[{'price','quantity','timestamp','is_buyer_maker'}, ...]``."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            rows = response.get('data', []) if isinstance(response, dict) else response
            if not isinstance(rows, list):
                return []
            normalized = []
            for trade in rows:
                try:
                    side = str(trade.get('side', '')).strip().lower()
                    # `side` is the aggressor's side: a taker sell means the
                    # resting buyer is the maker.
                    is_buyer_maker = (side == 'sell')
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('quantity', 0)),
                        'timestamp': int(trade.get('timestamp', 0)),
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        """Raw klines; ``start_timestamp`` is mandatory on this venue."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")
            end_ms = self._to_ms(end_time)
            start_ms = self._to_ms(start_time)
            if not end_ms:
                end_ms = self._now_ms()
            if not start_ms:
                start_ms = end_ms - _TF_MS.get(native_tf, 60_000) * int(limit)
            params = {
                'instrument_id': iid,
                'interval': native_tf,
                'start_timestamp': start_ms,
            }
            if end_ms:
                params['end_timestamp'] = end_ms
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field candles ``[ts_ms, o, h, l, c, v, qv, trades]`` ascending."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            iid = self._instrument_id(symbol)
            if iid is None:
                raise Exception(f"Unknown symbol: {symbol}")

            end_ms = self._to_ms(end_time)
            start_ms = self._to_ms(start_time)
            if not end_ms:
                end_ms = self._now_ms()
            if not start_ms:
                start_ms = end_ms - _TF_MS.get(native_tf, 60_000) * int(limit)

            params = {
                'instrument_id': iid,
                'interval': native_tf,
                'start_timestamp': start_ms,
            }
            if end_ms:
                params['end_timestamp'] = end_ms
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', []) if isinstance(response, dict) else response
            if not isinstance(candles, list):
                return self.error_message

            normalized = []
            for c in candles:
                if not isinstance(c, (list, tuple)) or len(c) < 6:
                    continue
                ts = int(c[0])
                if ts < 10 ** 12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),                       # open
                    float(c[2]),                       # high
                    float(c[3]),                       # low
                    float(c[4]),                       # close
                    float(c[5]),                       # base volume
                    0.0,                               # quote volume (absent)
                    int(c[6]) if len(c) > 6 else 0,    # trade count
                ])
            normalized.sort(key=lambda x: x[0])
            try:
                keep = int(limit or 0)
            except (TypeError, ValueError):
                keep = 0
            # The venue has no limit parameter — the window can overshoot by
            # a bar either side of start_timestamp, so keep the newest rows.
            return normalized[-keep:] if keep > 0 else normalized
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """24h tickers + best bid/ask + 24h OHLCV, merged by instrument id.

        The venue splits this across three calls — ``/v1/info/tickers``
        (last/mark/funding), ``/v1/info/bbo`` (top of book) and
        ``/v1/info/statistics`` (quote volume, 24h open, hourly bars) — so
        all three are fired together and the BBO / statistics legs are
        failure-tolerant. Without the merge every ticker carries a zero bid,
        a zero ask and a zero 24h volume, which any volume-based venue
        screen reads as an untradeable venue.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            def _book():
                try:
                    return self.session_unauth.get_bbo({})
                except Exception:
                    return []

            def _stats():
                try:
                    return self.session_unauth.get_statistics({})
                except Exception:
                    return []

            raw, bbo, stats = run_parallel(
                lambda: self.session_unauth.get_tickers({}), _book, _stats)
            if not self.is_success(raw):
                raise Exception(raw)

            rows = raw if isinstance(raw, list) else (raw.get('data') or [])
            book_by_id = {}
            for row in (bbo if isinstance(bbo, list) else []):
                if isinstance(row, dict) and row.get('instrument_id') is not None:
                    book_by_id[row['instrument_id']] = row
            stats_by_id = {}
            for row in (stats if isinstance(stats, list) else []):
                if isinstance(row, dict) and row.get('instrument_id') is not None:
                    stats_by_id[row['instrument_id']] = row

            merged = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                quote = book_by_id.get(item.get('instrument_id'))
                if quote:
                    item['bid_price'] = quote.get('bid_price')
                    item['bid_quantity'] = quote.get('bid_quantity')
                    item['ask_price'] = quote.get('ask_price')
                    item['ask_quantity'] = quote.get('ask_quantity')
                stat = stats_by_id.get(item.get('instrument_id'))
                if stat:
                    self._merge_daily_stats(item, stat)
                merged.append(item)
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", merged, 30)
            return merged
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _merge_daily_stats(item, stat):
        """Fold ``/v1/info/statistics`` into a ticker row.

        That feed gives the 24h quote volume, the 24h open and the day's
        hourly bars; high/low/base-volume are derived from the bars.
        """
        try:
            open_price = float(stat.get('open_price') or 0)
            if open_price:
                item['open_price'] = open_price
        except (TypeError, ValueError):
            pass
        try:
            item['quote_volume'] = float(stat.get('volume') or 0)
        except (TypeError, ValueError):
            pass

        highs, lows, base = [], [], 0.0
        for bar in (stat.get('klines') or []):
            if not isinstance(bar, (list, tuple)) or len(bar) < 6:
                continue
            try:
                highs.append(float(bar[2]))
                lows.append(float(bar[3]))
                base += float(bar[5])
            except (TypeError, ValueError):
                continue
        if highs:
            item['high_price'] = max(highs)
        if lows:
            item['low_price'] = min(lows)
        item['volume'] = base

        last = item.get('last_price') or item.get('mark_price')
        try:
            last_f = float(last or 0)
            if last_f and open_price:
                change = last_f - open_price
                item['price_change'] = change
                item['price_change_percent'] = change / open_price * 100
        except (TypeError, ValueError, ZeroDivisionError):
            pass

    def get_tickers_normalize(self, delay=-1):
        """Unified ticker schema (``_UNIFIED_TICKER_KEYS``), empty on error."""
        try:
            raw = self.get_tickers(delay)
            if not isinstance(raw, list):
                return []
            normalized = []
            for r in raw:
                rec = normalize_ticker_record(
                    r,
                    bid_keys=('bid_price', 'bidPrice', 'bid'),
                    ask_keys=('ask_price', 'askPrice', 'ask'),
                    last_keys=('last_price', 'lastPrice', 'mark_price', 'mid_price'),
                    open_keys=('open_price', 'openPrice', 'open'),
                    high_keys=('high_price', 'highPrice', 'high'),
                    low_keys=('low_price', 'lowPrice', 'low'),
                    vol_keys=('volume',),
                    quote_vol_keys=('quote_volume', 'quoteVolume'),
                    change_keys=('price_change', 'priceChange'),
                    change_pct_keys=('price_change_percent', 'priceChangePercent'),
                    ts_keys=('timestamp', 'ts', 'time'),
                )
                if rec:
                    self._attach_ticker_funding(
                        rec, r.get('funding_rate'), r.get('next_funding'), r.get('mark_price'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Per-instrument precision/limits keyed by the UNIFIED symbol.

        ``symbol=None`` returns every instrument; a single symbol returns just
        that entry (falling back to the cached PRECISIONS record). Unknown
        symbols -> ``{}``.
        """
        config = {}
        details = self.get_symbol_details(delay)
        if not isinstance(details, list) or not details:
            return config

        def _entry(info):
            price_dec = int(info.get('price_decimals', 0) or 0)
            qty_dec = int(info.get('quantity_decimals', 0) or 0)
            tiers = info.get('risk_tiers') or []
            max_lev = info.get('max_leverage') or 0
            return {
                'pricePrecision': price_dec,
                'qtyPrecision': qty_dec,
                'minStepPrice': float(10 ** -price_dec) if price_dec else 1.0,
                'minStepQty': float(10 ** -qty_dec) if qty_dec else 1.0,
                'sizeMultiplier': float(10 ** -qty_dec) if qty_dec else 1.0,
                'mintradeUSDT': float(info.get('min_notional') or 0),
                'minLever': 1,
                'maxLever': max_lev,
                'maxtradingQty': None,
                'asset_id': info.get('instrument_id'),
                'nativeSymbol': info.get('symbol'),
                'isolatedOnly': bool(info.get('isolated_only')),
                'leverageTiers': tiers,
            }

        if symbol is None:
            for info in details:
                if not isinstance(info, dict) or not info.get('symbol'):
                    continue
                try:
                    config[self._symbol_key(info['symbol'])] = _entry(info)
                except (TypeError, ValueError):
                    continue
            return config

        wanted = self._symbol_key(symbol)
        for info in details:
            if not isinstance(info, dict) or not info.get('symbol'):
                continue
            if self._symbol_key(info['symbol']) != wanted:
                continue
            try:
                config[wanted] = _entry(info)
            except (TypeError, ValueError):
                return {}
            return config

        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_bid_ask(self, symbol, delay=-1):
        """``(bid, ask)`` from the bulk BBO feed."""
        bid = self.get_price(symbol, is_ask=False, delay=delay)
        ask = self.get_price(symbol, is_ask=True, delay=delay)
        return bid, ask

    def get_funding_rate(self, symbol, delay=-1):
        """Latest per-period funding rate for ``symbol``.

        Source is the bulk tickers feed (``funding_rate`` / ``next_funding``
        already live on every row), so this resolves to the cached row
        instead of a per-symbol round-trip.
        """
        try:
            raw = self.get_tickers(delay)
            if not isinstance(raw, list):
                return self.error_message
            iid = self._instrument_id(symbol)
            row = None
            if iid is not None:
                for r in raw:
                    if isinstance(r, dict) and r.get('instrument_id') == iid:
                        row = r
                        break
            if row is None:
                key = self._symbol_key(symbol)
                for r in raw:
                    if isinstance(r, dict) and self._symbol_key(r.get('symbol')) == key:
                        row = r
                        break
            if not isinstance(row, dict):
                return self.error_message
            return row
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol, delay=-1):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 43250.5}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol, delay=delay)
            if not isinstance(raw, dict) or raw.get('funding_rate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(raw['funding_rate']),
                'next_funding_time': self._next_funding_ms(raw.get('next_funding')),
                'mark_price': float(raw.get('mark_price', 0) or 0),
            }
        except Exception as e:
            return self.log_error(e)

    # ── account ──────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        """Raw ``/v1/account/portfolio`` — margin summary + positions."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not self._ensure_credentials():
                raise Exception("no Polymarket proxy credential available")
            response = self.session_auth.get_portfolio({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='pUSD', delay=-1):
        """``(total_account_value, available_order_margin)`` in pUSD."""
        try:
            portfolio = self.get_account_wallet(delay)
            if not self.is_success(portfolio):
                return 0, 0
            margin = portfolio.get('margin') or {}
            total = float(margin.get('total_account_value') or 0)
            available = float(margin.get('available_order_margin') or 0)
            return total, available
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Raw portfolio envelope; rows live under ``positions``."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not self._ensure_credentials():
                raise Exception("no Polymarket proxy credential available")
            response = self.session_auth.get_portfolio({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(),
                    self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified position schema."""
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            rows = raw.get('positions') if isinstance(raw, dict) else None
            if not isinstance(rows, list):
                return []
            out = []
            for p in rows:
                if not isinstance(p, dict):
                    continue
                try:
                    rec = self.normalize_position_record(
                        p,
                        symbol_keys=('symbol',),
                        size_keys=('size',),
                        side_from_sign=True,
                        entry_keys=('entry_price',),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealized_pnl',),
                        liq_keys=('liquidation_price',),
                        notional_keys=('position_value',),
                        ts_keys=(),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Fills over a window — the venue has no position-history route."""
        cache_id = self._user_key(str(symbol or ''))
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not self._ensure_credentials():
                raise Exception("no Polymarket proxy credential available")
            end_ms = self._to_ms(endTime) or self._now_ms()
            start_ms = self._to_ms(startTime) or (end_ms - 24 * 3600 * 1000)
            params = {'start_timestamp': int(start_ms),
                      'end_timestamp': int(end_ms)}
            if symbol:
                iid = self._instrument_id(symbol)
                if iid is None:
                    raise Exception(f"Unknown symbol: {symbol}")
                params['instrument_id'] = iid
            response = self.session_auth.get_fills(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_id, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        """Signed ``updateLeverage`` — per-instrument leverage + margin mode."""
        try:
            if not self._ensure_credentials():
                return self.skip_message
            iid = self._instrument_id(symbol)
            if iid is None:
                return self.skip_message
            cross = str(marginMode or 'cross').strip().lower() != 'isolated'
            op = {'type': 'updateLeverage',
                  'args': {'iid': iid, 'lev': float(leverage), 'cross': cross}}
            body = self.session_auth.sign_op(op)
            response = self.session_auth.set_leverage(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── orders ───────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        """Signed ``createOrders`` with a single leg.

        ``post_only`` maps to the venue's ``po`` flag with a GTC tif; a market
        order drops the price and uses IOC. Prices and quantities travel as
        **strings** — the engine rejects floats with too many decimals.
        """
        try:
            if not self._ensure_credentials():
                return self.skip_message
            iid = self._instrument_id(symbol)
            if iid is None:
                return self.skip_message

            is_buy = str(side).strip().upper() == 'BUY'
            is_market = str(orderType).strip().lower() == 'market'
            force_name = str(force or '').strip().lower()
            post_only = force_name in ('post_only', 'postonly', 'po')
            if post_only and is_market:
                return self.skip_message
            tif = 'ioc' if is_market or force_name == 'ioc' else 'gtc'

            try:
                qty = float(size or 0)
                px = float(price or 0)
            except (TypeError, ValueError):
                return self.skip_message
            if qty <= 0:
                return self.skip_message
            if not is_market and px <= 0:
                return self.skip_message

            coid = str(clientOid or self._new_coid()).strip().lower()
            if coid.startswith('0x'):
                coid = coid[2:]
            if len(coid) != 32:
                coid = coid.ljust(32, '0')[:32]

            leg = {'iid': iid, 'buy': is_buy, 'qty': self._num_str(qty),
                   'tif': tif, 'po': post_only, 'ro': bool(reduce), 'c': coid}
            if not is_market:
                leg['p'] = self._num_str(px)

            op = {'type': 'createOrders', 'args': [leg]}
            body = self.session_auth.sign_op(op)
            response = self.session_auth.place_order(body)
            if not self.is_success(response):
                raise Exception(response)

            ack = response[0] if isinstance(response, list) and response else response
            if not isinstance(ack, dict):
                raise Exception(response)
            if str(ack.get('status', '')).lower() == 'err':
                # Route the venue's rejection string through the taxonomy so a
                # margin/size/price reject skips instead of retrying forever.
                return self.log_error(ack.get('error') or ack)
            return {'code': 200, 'status': 'ok', 'orderId': ack.get('oid'),
                    'externalId': ack.get('coid', coid), 'data': ack}
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _order_id(response):
        """Order id out of a place_order / modify reply (dict or list)."""
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict):
            return None
        return (response.get('orderId') or response.get('order_id')
                or response.get('oid'))

    def _orders_of(self, response):
        """Order rows out of an account query (list or ``{"data": [...]}``)."""
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            for key in ('data', 'orders', 'items', 'results'):
                rows = response.get(key)
                if isinstance(rows, list):
                    return rows
        return []

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(oid)))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not self._ensure_credentials():
                raise Exception("no Polymarket proxy credential available")
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            params = {}
            if orderId:
                params['order_id'] = orderId
            else:
                params['client_order_id'] = clientOid
            iid = self._instrument_id(symbol) if symbol else None
            if iid is not None:
                params['instrument_id'] = iid
            response = self.session_auth.get_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            rows = self._orders_of(response)
            if not rows:
                raise Exception(f"order not found: {oid}")
            payload = {'code': 200, 'orders': rows}
            if delay > 0:
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(str(oid)), payload, 30)
            return payload
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(str(symbol or '')))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not self._ensure_credentials():
                raise Exception("no Polymarket proxy credential available")
            params = {}
            if symbol:
                iid = self._instrument_id(symbol)
                if iid is None:
                    return self.skip_message
                params['instrument_id'] = iid
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                payload = {'code': 200, 'orders': self._orders_of(response)}
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(str(symbol or '')), payload, 5)
                return payload
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Signed ``cancelOrders`` (by id) or ``cancelOrdersCOID``."""
        try:
            if not self._ensure_credentials():
                return self.skip_message
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            if orderId:
                op = {'type': 'cancelOrders', 'args': [orderId]}
            else:
                coid = str(clientOid).strip().lower()
                if coid.startswith('0x'):
                    coid = coid[2:]
                op = {'type': 'cancelOrdersCOID', 'args': [coid]}
            body = self.session_auth.sign_op(op)
            response = (self.session_auth.cancel_order(body) if orderId
                        else self.session_auth.cancel_orders_by_coid(body))
            if not self.is_success(response):
                raise Exception(response)

            ack = response[0] if isinstance(response, list) and response else response
            if isinstance(ack, dict) and str(ack.get('status', '')).lower() == 'err':
                return self.log_error(ack.get('error') or ack)
            return {'code': 200, 'status': 'ok', 'data': ack}
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by id, or every open order on ``symbol``."""
        try:
            if orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId,
                                         clientOid=clientOid)
            if not self._ensure_credentials():
                return self.skip_message
            iid = self._instrument_id(symbol)
            if iid is None:
                return self.skip_message
            body = self.session_auth.sign_op(
                {'type': 'cancelAll', 'args': [iid]})
            response = self.session_auth.cancel_all_orders(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every resting order on the account."""
        try:
            if not self._ensure_credentials():
                return self.skip_message
            body = self.session_auth.sign_op({'type': 'cancelAll', 'args': []})
            response = self.session_auth.cancel_all_orders(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None):
        """Signed amend — ``modifyOrders`` by id, ``modifyOrdersCOID`` by coid.

        ``newClientOid`` is accepted but unused: the venue keeps the original
        client order id across an amend.
        """
        try:
            if not self._ensure_credentials():
                return self.skip_message
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            try:
                px = float(newPrice or 0)
                qty = float(newSize or 0)
            except (TypeError, ValueError):
                return self.skip_message
            if px <= 0 or qty <= 0:
                return self.skip_message

            if orderId:
                op = {'type': 'modifyOrders',
                      'args': [{'oid': orderId,
                                'p': self._num_str(px),
                                'qty': self._num_str(qty)}]}
                body = self.session_auth.sign_op(op)
                response = self.session_auth.modify_order(body)
            else:
                coid = str(clientOid).strip().lower()
                if coid.startswith('0x'):
                    coid = coid[2:]
                op = {'type': 'modifyOrdersCOID',
                      'args': [{'c': coid,
                                'p': self._num_str(px),
                                'qty': self._num_str(qty)}]}
                body = self.session_auth.sign_op(op)
                response = self.session_auth.modify_order_by_coid(body)

            if not self.is_success(response):
                raise Exception(response)
            ack = response[0] if isinstance(response, list) and response else response
            if isinstance(ack, dict) and str(ack.get('status', '')).lower() == 'err':
                return self.log_error(ack.get('error') or ack)
            return {'code': 200, 'status': 'ok',
                    'orderId': self._order_id(ack) or orderId, 'data': ack}
        except Exception as e:
            return self.log_error(e)

    # ── position lifecycle & chasing loops ───────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderId=orderid)
            if self.is_success(order):
                rows = self._orders_of(order) if isinstance(order, dict) else []
                if not rows:
                    break
                state = self._status_of(rows[0])
                if state in _TERMINAL_STATUSES or state not in _OPEN_STATUSES:
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status) or cancel_status == self.skip_message:
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[],
                           skip_price=0, all_order={}):
        skip_new_order = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skip_new_order
        if not orders_id:
            orders_id = []
            for o in (self._orders_of(all_order) if isinstance(all_order, dict)
                      else []):
                if not isinstance(o, dict):
                    continue
                is_buy = bool(o.get('buy'))
                if is_buy != (str(side).strip().upper() == 'BUY'):
                    continue
                if bool(o.get('ro')) != bool(reduce):
                    continue
                try:
                    if skip_price and float(o.get('price') or 0) == float(skip_price):
                        continue
                except (TypeError, ValueError):
                    pass
                if o.get('order_id') is not None:
                    orders_id.append(o['order_id'])
        if orders_id:
            for order_id in orders_id:
                self.cancel_order(symbol, orderId=order_id)
            sleep(1)
        return skip_new_order

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        place_order_res = self.error_message
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, reduce if is_long else not reduce)
            if current_price == 0:
                sleep(0.5)
                continue
            current_price = common.compare_price(is_long, reduce, temp_price,
                                                 current_price)
            current_price = common.update_precision(float(current_price),
                                                    price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side,
                                               reduce)
            sleep(1)
        return place_order_res

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                rows = self._orders_of(order_status)
                state = self._status_of(rows[0]) if rows else ''
                if state in _OPEN_STATUSES or state in _TERMINAL_STATUSES:
                    break
                place_order_res = self.loop_order_limit(
                    symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                rows = self._orders_of(order_status)
                state = self._status_of(rows[0]) if rows else ''
                if state in _OPEN_STATUSES or state in _TERMINAL_STATUSES:
                    break
                place_order_res = self.loop_order_limit(
                    symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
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
            current_price = common.update_precision(float(current_price),
                                                    price_precision)
            place_order_res = self.place_order(
                symbol, qty, current_price, side, reduce, time_in_force, order_type)
            if place_order_res == self.skip_message:
                return place_order_res
            if not self.is_success(place_order_res):
                place_order_res = self.error_message
            sleep(0.3)
        return place_order_res

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        while True:
            sleep(0.5)
            if place_order_res == self.skip_message:
                return self.skip_message
            oid = self._order_id(place_order_res)
            if not oid:
                return self.error_message
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                rows = self._orders_of(order_status)
                state = self._status_of(rows[0]) if rows else ''
                if state in _TERMINAL_STATUSES:
                    return order_status
                place_order_res = self.loop_order_fill(
                    symbol, qty, side, reduce, price_precision, is_long, is_market)

    def close_position_fill(self, symbol, qty, price_precision, is_long,
                            is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        while True:
            sleep(0.5)
            if place_order_res == self.skip_message:
                break
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                rows = self._orders_of(order_status)
                state = self._status_of(rows[0]) if rows else ''
                if state in _TERMINAL_STATUSES:
                    break
                place_order_res = self.loop_order_fill(
                    symbol, qty, side, reduce, price_precision, is_long, is_market)
        return order_status


PolymarketFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO

