"""
Kalshi Perps — futures SDK wrapper.

Kalshi is a **US-regulated centralized exchange** (a CFTC-designated contract
market) and its perps product is a margin market on the same account, not a
wallet-signed DEX. The API lives at

* REST ``https://external-api.kalshi.com/trade-api/v2`` — perps under ``/margin/*``
* demo ``https://external-api.demo.kalshi.co/trade-api/v2`` (separate keys)

Venue facts that shape this wrapper:

* **Symbols are market tickers, not pairs.** ``KXBTCPERP`` (0.0001 BTC),
  ``KXAAPLPERP`` (0.02 AAPL), ``KXBRENTFUTURE`` (Brent). The SDK maps the
  repo's unified ``BTCUSDT`` / ``BTCUSD`` / bare ``BTC`` onto the ticker via a
  table built from the live market list — the suffix is *not* derivable
  (oil is ``FUTURE``, everything else ``PERP``), so a table beats a formula.
  Normalized rows come back as ``<BASE>USDT`` so cross-venue symbol fans work.
* **Prices are dollars per contract**, already scaled by ``contract_size``.
  ``KXBTCPERP`` at ``6.4223`` is 0.0001 BTC ≈ $64,223.
* **Everything is a fixed-point string** — counts 2 decimals, dollars up to 6.
  `fractional_trading_enabled` is false across the live universe, so counts are
  whole contracts and a fractional count is a 400 ``invalid_order_size``.
* **Order books are worst-first.** Both sides of
  ``/margin/markets/{ticker}/orderbook`` are ordered *away* from the touch:
  ``bids`` ascend (best bid is the LAST element) and ``asks`` descend (best ask
  is the LAST element). ``depth=N`` trims the far end, which confirms it. Every
  read path here re-sorts, because a bot that trusts the venue's order quotes a
  phantom spread.
* **There is no leverage-setting endpoint.** Leverage comes from the market's
  margin multiplier (``/margin/risk_parameters``) and the per-position figures
  in ``/margin/risk``; ``set_leverage`` is declared unsupported.
* **Candles exist only at 1m / 1h / 1d.** The other canonical timeframes are
  resampled locally from 1m or 1h (never invented: a 4h bar is four 1h bars).
* **No position side** — one signed count per (subaccount, ticker), so
  ``supports_hedge`` is false.
* **Auth is a private-key signature** (RSA-PSS or Ed25519), not an HMAC secret;
  ``cryptography`` is imported lazily so public-data users need nothing new.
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
import uuid
from datetime import datetime, timezone
from typing import Any, Dict  # noqa: F401

import requests

from nexrade.api.kalshi import KalshiFutureApi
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
    OPERATION_FAILED,
    ORDER_NOT_FOUND,
    PERMISSION_DENIED,
    POST_ONLY_REJECTED,
    REDUCE_ONLY_REJECTED,
    RISK_LIMIT_EXCEEDED,
    TRADE_ERROR,
    CANCEL_ERROR,
    GENERAL_ERROR,
)
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager  # noqa: F401
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

#: canonical timeframe -> (native period_interval in minutes, bars per bucket).
#: Only 1 / 60 / 1440 are accepted by the venue; every other canonical
#: timeframe is aggregated locally from its base interval.
_RESAMPLE = {
    '1m': (1, 1), '3m': (1, 3), '5m': (1, 5), '15m': (1, 15), '30m': (1, 30),
    '1h': (60, 1), '2h': (60, 2), '4h': (60, 4), '6h': (60, 6),
    '8h': (60, 8), '12h': (60, 12), '1d': (1440, 1), '1w': (1440, 7),
}

#: canonical timeframe -> the venue's native period, for EXCHANGE_INFO display.
_TIMEFRAME_MAP = {tf: str(base) for tf, (base, _) in _RESAMPLE.items()}

#: Seconds covered by one canonical bar (used to size the default window).
_TF_SECONDS = {tf: base * 60 * factor for tf, (base, factor) in _RESAMPLE.items()}

#: Cap on base bars fetched for one resampled request.
_MAX_BASE_BARS = 5000

#: Market statuses projected onto the ticker board.
_ACTIVE_STATUSES = {'active', ''}

_OPEN_STATUSES = {'open', 'partially_filled', 'partial', 'new', 'live'}
_TERMINAL_STATUSES = {'filled', 'cancelled', 'canceled', 'expired', 'rejected'}

EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'contractSize',  # base-asset units per contract
    # Quotes are dollars per CONTRACT, already scaled by `contract_size`
    # (`6.4223` for a 0.0001 BTC contract), so a step's cost is `price * step`
    # and notional is `orderQty * price` -- multiplying by the face again
    # would size every order 10,000x too large.
    'price_per_contract': True,
    # One signed position count per (subaccount, ticker); no position side.
    'supports_hedge': 'false',
    # A demo host exists, but it is a separate environment with its own keys.
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Order rejections documented at docs.kalshi.com/margin#order-rejections.
    # Matched -> skip_message; unmatched (rate limits, 5xx, transport) -> retry.
    # Specific keys must precede broad ones ('invalid_order_size' before
    # 'invalid_order', 'order_not_found' before 'not found').
    'exceptions': {
        'insufficient_balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient_margin': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'margin_requirement': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'invalid_order_size': (INVALID_SIZE, TRADE_ERROR),
        'invalid_order_count': (INVALID_SIZE, TRADE_ERROR),
        'invalid_count': (INVALID_SIZE, TRADE_ERROR),
        'invalid_quantity': (INVALID_SIZE, TRADE_ERROR),
        'invalid_amend_quantity_for_order': (INVALID_SIZE, TRADE_ERROR),
        'minimum_quantity': (INVALID_SIZE, TRADE_ERROR),
        'invalid price': (INVALID_PRICE, TRADE_ERROR),
        'invalid_price': (INVALID_PRICE, TRADE_ERROR),
        'price_must_be': (INVALID_PRICE, TRADE_ERROR),
        'post_only': (POST_ONLY_REJECTED, TRADE_ERROR),
        'post only': (POST_ONLY_REJECTED, TRADE_ERROR),
        'reduce_only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'reduce only': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'time_in_force': (INVALID_ORDER, TRADE_ERROR),
        'duplicate_client_order_id': (INVALID_ORDER, TRADE_ERROR),
        'client_order_id': (INVALID_ORDER, TRADE_ERROR),
        'market_version_mismatch': (INVALID_ORDER, TRADE_ERROR),
        'invalid_order': (INVALID_ORDER, TRADE_ERROR),
        'invalid_expiration': (INVALID_ORDER, TRADE_ERROR),
        'market_not_found': (BAD_SYMBOL, TRADE_ERROR),
        'market_closed': (OPERATION_FAILED, TRADE_ERROR),
        'market_halted': (OPERATION_FAILED, TRADE_ERROR),
        'not_trading': (OPERATION_FAILED, TRADE_ERROR),
        'self_trade': (OPERATION_FAILED, TRADE_ERROR),
        'self-trade': (OPERATION_FAILED, TRADE_ERROR),
        'notional_risk_limit': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'risk_limit': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'order_not_found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_already': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'stock_perps_application_required': (PERMISSION_DENIED, GENERAL_ERROR),
        'insufficient_permissions': (PERMISSION_DENIED, GENERAL_ERROR),
        'forbidden': (PERMISSION_DENIED, GENERAL_ERROR),
        'token_authentication_failure': (AUTHENTICATION, GENERAL_ERROR),
        'authentication': (AUTHENTICATION, GENERAL_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
    },
    # The venue derives leverage from the market's margin multiplier; there is
    # no endpoint that sets it per instrument or per account.
    'unsupported_methods': ('set_leverage',),
}


class KalshiFutureSdk(Base):
    """Kalshi margin/perps (USD-settled, private-key signed)."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        # api_key = KALSHI-ACCESS-KEY id; secret = the private key (PEM).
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
        # /margin/balance only reports available_balance when this is passed,
        # at 10x the token cost (50 vs 5). Default on: a balance call that
        # silently reports 0 available is worse than the rate-limit cost.
        self.compute_available_balance = config.get(
            'compute_available_balance', True)
        # Default self-trade prevention for every new order.
        self.self_trade_prevention_type = config.get(
            'self_trade_prevention_type', 'taker_at_cross')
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

        self.session_unauth = KalshiFutureApi(
            "", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = KalshiFutureApi(
            self.api_key, self.secret, self.passphrase or "", self.timeout,
            proxies=self.proxies, testnet=self.testnet)

        # Market tables — the ticker (not a pair) is what the venue addresses.
        self._markets = {}
        self.base_to_ticker = {}
        self._market_list = []

        # One position per market.
        self.is_hedge_mode = False

        if self.create_symbol_details:
            self.load_symbols()

    # ── infra ────────────────────────────────────────────────────────────

    def is_success(self, json):
        """A bare list is data; an ``error`` envelope is not."""
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        if 'msg' in json and not any(k in json for k in (
                'markets', 'market', 'order', 'orders', 'positions', 'fills',
                'trades', 'candlesticks', 'subaccount_balances',
                'funding_rates', 'funding_rate', 'orderbook', 'orderbooks',
                'enabled', 'status')):
            return False
        return True

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ── symbols ──────────────────────────────────────────────────────────

    @staticmethod
    def _base_of(ticker):
        """``KXBRENTFUTURE`` -> ``BRENT``; ``KXBTCPERP`` -> ``BTC``."""
        text = str(ticker or '').strip().upper()
        if text.startswith('KX'):
            text = text[2:]
        for suffix in ('PERP', 'FUTURE'):
            if text.endswith(suffix) and len(text) > len(suffix):
                return text[: -len(suffix)]
        return text

    def reformat_symbol(self, symbol):
        """Unified symbol -> the venue's market ticker.

        ``BTCUSDT`` / ``BTCUSD`` / ``BTC`` -> ``KXBTCPERP``; a native ticker
        passes through. The suffix (``PERP`` vs ``FUTURE``) comes from the live
        market table, falling back to ``PERP`` before the table is loaded.
        """
        if not symbol:
            return symbol
        text = str(symbol).strip().upper()
        for sep in ('_', '-', '/', ' '):
            text = text.replace(sep, '')
        if text in self._markets:
            return text
        if text.startswith('KX') and (text.endswith('PERP')
                                      or text.endswith('FUTURE')):
            return text

        base = text
        for quote_suffix in ('USDT', 'USDC', 'USD'):
            if base.endswith(quote_suffix) and len(base) > len(quote_suffix):
                base = base[: -len(quote_suffix)]
                break
        for tail in ('PERP', 'FUTURE'):
            if base.endswith(tail) and len(base) > len(tail):
                base = base[: -len(tail)]
                break

        found = self.base_to_ticker.get(base)
        if found:
            return found
        return 'KX' + base + 'PERP'

    def _symbol_key(self, symbol):
        """Separator-free lookup key: ``BTCUSDT`` / ``KXBTCPERP`` -> ``BTCUSDT``."""
        native = str(self.reformat_symbol(symbol) or '')
        base = self._base_of(native)
        return (base + 'USDT') if base else ''

    def _display_symbol(self, ticker):
        """Native ticker -> the unified ``<BASE>USDT`` form."""
        base = self._base_of(ticker)
        return (base + 'USDT') if base else str(ticker or '').upper()

    def _rebuild_tables(self, markets):
        if not isinstance(markets, list):
            return
        self._markets = {}
        self.base_to_ticker = {}
        self._market_list = []
        for item in markets:
            if not isinstance(item, dict):
                continue
            ticker = item.get('ticker')
            if not ticker:
                continue
            key = str(ticker).upper()
            self._markets[key] = item
            self._market_list.append(item)
            base = self._base_of(key)
            if base:
                self.base_to_ticker.setdefault(base, key)

    def _market(self, symbol):
        """Cached market row for a symbol (no network)."""
        ticker = self.reformat_symbol(symbol)
        row = self._markets.get(str(ticker).upper())
        if row is None and not self._market_list:
            details = self.get_symbol_details(999)
            if isinstance(details, list):
                self._rebuild_tables(details)
                row = self._markets.get(str(ticker).upper())
        return row

    def _market_row(self, symbol):
        """Live market row for a symbol (one call when nothing is cached)."""
        row = self._market(symbol)
        if row is not None:
            return row
        ticker = self.reformat_symbol(symbol)
        response = self.session_unauth.get_market({'ticker': ticker})
        if self.is_success(response) and isinstance(response.get('market'), dict):
            return response['market']
        return None

    @staticmethod
    def _decimals(value):
        """Decimal places in a fixed-point string (``'0.0001'`` -> 4)."""
        text = str(value or '').strip()
        if '.' not in text:
            return 0
        frac = text.split('.', 1)[1].strip()
        return len(frac)

    @staticmethod
    def _iso_to_ms(value):
        """ISO-8601 timestamp -> epoch ms (0 when unparseable)."""
        text = str(value or '').strip()
        if not text:
            return 0
        try:
            if text.endswith('Z'):
                text = text[:-1] + '+00:00'
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except (ValueError, TypeError, OverflowError):
            return 0

    @staticmethod
    def _now_ms():
        return int(time.time() * 1000)

    @staticmethod
    def _count_str(value):
        """Fixed-point contract count: 2 decimals, whole numbers when fractional
        trading is off."""
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return '0.00'

    @staticmethod
    def _price_str(value, decimals):
        try:
            return f"{float(value):.{max(int(decimals), 0)}f}"
        except (TypeError, ValueError):
            return '0'

    def _snap_price(self, value, row):
        """Snap a price onto the market's tick grid (off-grid = 400)."""
        try:
            px = float(value or 0)
        except (TypeError, ValueError):
            return 0.0
        if px <= 0:
            return 0.0
        try:
            tick = float((row or {}).get('tick_size') or 0)
        except (TypeError, ValueError):
            tick = 0.0
        if not tick:
            return px
        steps = round(px / tick)
        return max(steps, 1) * tick

    def _ticker_of(self, symbol):
        """Resolve a symbol to a ticker, or None when it cannot be mapped."""
        if not symbol:
            return None
        ticker = str(self.reformat_symbol(symbol)).upper()
        if self._markets and ticker not in self._markets:
            return None
        return ticker

    def _want_whole_contracts(self, row):
        return not bool((row or {}).get('fractional_trading_enabled'))

    def _whole_count(self, size, row):
        """Whole-contract count for the venue (floor; 0 means 'skip')."""
        try:
            count = float(size or 0)
        except (TypeError, ValueError):
            return 0
        if self._want_whole_contracts(row):
            count = float(int(count))
        if count <= 0:
            return 0
        try:
            minimum = float((row or {}).get('minimum_quantity') or 0)
        except (TypeError, ValueError):
            minimum = 0
        if minimum and count < minimum:
            return 0
        return count

    # ── market data ──────────────────────────────────────────────────────

    def get_symbol_details(self, delay=-1):
        """Every margin market: ticker, precision, contract size, leverage."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_markets({})
            if self.is_success(response):
                markets = response.get('markets') if isinstance(response, dict) else None
                if not isinstance(markets, list):
                    markets = []
                self._rebuild_tables(markets)
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    markets, 9999)
                return markets
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask (default) or best bid, in dollars per contract."""
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            row = self._market_row(symbol)
            if not isinstance(row, dict):
                raise Exception(f"Unknown symbol: {symbol}")
            try:
                bid = float(row.get('bid') or 0)
                ask = float(row.get('ask') or 0)
            except (TypeError, ValueError):
                raise Exception(row)
            if bid == 0 and ask == 0:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), cache_id,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """``(bid, ask)`` — the repo-wide tuple order."""
        bid = self.get_price(symbol, is_ask=False, delay=delay)
        ask = self.get_price(symbol, is_ask=True, delay=delay)
        return bid, ask

    def get_orderbook(self, symbol, limit=100, delay=-1):
        """Order book, **best-first on both sides**.

        The venue orders both arrays away from the touch (best level last);
        this returns them sorted so ``bids[0]`` / ``asks[0]`` are the touch.
        """
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                raise Exception(f"Unknown symbol: {symbol}")
            params = {'ticker': ticker}
            if limit:
                params['depth'] = int(limit)
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
            book = self._sort_book(response.get('orderbook') or {})
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), cache_id,
                book, 30)
            return book
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _sort_book(book, limit=None):
        """Venue worst-first arrays -> ``{bids: desc, asks: asc}`` floats."""
        if not isinstance(book, dict):
            return {"bids": [], "asks": []}

        def _levels(raw):
            rows = []
            for level in (raw or []):
                try:
                    rows.append([float(level[0]), float(level[1])])
                except (TypeError, ValueError, IndexError):
                    continue
            return rows

        bids = sorted(_levels(book.get('bids') or book.get('bid')),
                      key=lambda x: x[0], reverse=True)
        asks = sorted(_levels(book.get('asks') or book.get('ask')),
                      key=lambda x: x[0])
        if limit:
            bids = bids[:limit]
            asks = asks[:limit]
        return {"bids": bids, "asks": asks}

    def get_orderbook_normalize(self, symbol, limit=20):
        """``{"bids": [[px, qty], ...], "asks": [[px, qty], ...]}`` best-first."""
        try:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                raise Exception(f"Unknown symbol: {symbol}")
            response = self.session_unauth.get_orderbook(
                {'ticker': ticker, 'depth': int(limit)})
            if not self.is_success(response):
                return self.error_message
            return self._sort_book(response.get('orderbook') or {}, int(limit))
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=500, delay=-1):
        """Recent public trades (raw ``{trades, cursor}``)."""
        cache_id = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                raise Exception(f"Unknown symbol: {symbol}")
            params = {'ticker': ticker, 'limit': min(int(limit or 100), 1000)}
            response = self.session_unauth.get_trades(params)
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
            rows = response.get('trades') if isinstance(response, dict) else response
            if not isinstance(rows, list):
                return []
            normalized = []
            for trade in rows:
                if not isinstance(trade, dict):
                    continue
                try:
                    taker_side = str(trade.get('taker_side', '')).strip().lower()
                    # A taker ask hits the resting bid, so the buyer was maker.
                    is_buyer_maker = (taker_side == 'ask')
                    normalized.append({
                        'price': float(trade.get('price') or 0),
                        'quantity': float(trade.get('count') or 0),
                        'timestamp': (
                            self._iso_to_ms(trade.get('created_time'))
                            or int(trade.get('created_time') or 0)),
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (TypeError, ValueError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def _fetch_candles(self, ticker, native_period, start_s, end_s):
        """Raw candlestick rows for one native interval."""
        response = self.session_unauth.get_candlesticks({
            'ticker': ticker,
            'period_interval': int(native_period),
            'start_ts': int(start_s),
            'end_ts': int(end_s),
        })
        if not self.is_success(response):
            return None
        candles = response.get('candlesticks') if isinstance(response, dict) else None
        return candles if isinstance(candles, list) else []

    @staticmethod
    def _candle_row(candle, native_period):
        """One venue candle -> ``[open_ts_ms, o, h, l, c, vol, qv, 0]``.

        ``end_period_ts`` is the bar's **end**, so the emitted timestamp is the
        bar's open (``end - period``) — the convention every other SDK uses.
        """
        if not isinstance(candle, dict):
            return None
        price = candle.get('price')
        if not isinstance(price, dict):
            return None
        try:
            end_s = int(candle.get('end_period_ts') or 0)
            if end_s <= 0:
                return None
            start_s = end_s - int(native_period) * 60
            return [
                start_s * 1000,
                float(price.get('open') or 0),
                float(price.get('high') or 0),
                float(price.get('low') or 0),
                float(price.get('close') or 0),
                float(candle.get('volume') or 0),
                float(candle.get('volume_notional_value_dollars') or 0),
                0,
            ]
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _resample(rows, bucket_seconds):
        """Aggregate ascending base bars into buckets of ``bucket_seconds``."""
        buckets = []
        current = None
        for row in rows:
            ts = row[0]
            bucket_end = ((ts // 1000 + bucket_seconds) // bucket_seconds) * bucket_seconds
            if current is None or current[0] != bucket_end:
                if current is not None:
                    buckets.append(current)
                current = [bucket_end, row[1], row[2], row[3], row[4],
                           row[5], row[6], row[7]]
            else:
                current[2] = max(current[2], row[2])
                current[3] = min(current[3], row[3])
                current[4] = row[4]
                current[5] += row[5]
                current[6] += row[6]
                current[7] += row[7]
        if current is not None:
            buckets.append(current)

        out = []
        for bucket_end, o, h, l, c, vol, qv, count in buckets:
            out.append([(bucket_end - bucket_seconds) * 1000, o, h, l, c,
                        vol, qv, count])
        return out

    def _kline_params(self, symbol, timeframe, start_time, end_time, limit):
        """Resolve the request window + native interval for one timeframe."""
        ticker = self._ticker_of(symbol)
        if ticker is None:
            return None
        base_minutes, factor = _RESAMPLE[timeframe]
        try:
            bars = int(limit or 200)
        except (TypeError, ValueError):
            bars = 200
        span = _TF_SECONDS[timeframe] * max(bars, 1)
        end_s = int(self._to_ms(end_time) / 1000) if end_time else int(time.time())
        start_s = int(self._to_ms(start_time) / 1000) if start_time else end_s - span
        if end_s <= start_s:
            end_s = start_s + span

        # Ask for exactly the base bars the requested window needs, bounded.
        base_span = min(max(end_s - start_s, _TF_SECONDS[timeframe]),
                        base_minutes * 60 * _MAX_BASE_BARS)
        return {
            'ticker': ticker,
            'native': base_minutes,
            'factor': factor,
            'start_s': end_s - base_span,
            'end_s': end_s,
            'limit': bars,
        }

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        """Raw candlesticks for the timeframe's **native** interval.

        ``start_ts`` and ``end_ts`` are both mandatory on this venue; a window
        is derived from ``limit × timeframe`` when the caller omits them. For a
        resampled timeframe (3m/5m/4h/1w/…) the rows returned are the base
        interval's candles — use :meth:`get_kline_normalize` for aggregated
        bars.
        """
        try:
            if timeframe not in _RESAMPLE:
                return self.error_message
            plan = self._kline_params(symbol, timeframe, start_time, end_time,
                                      limit)
            if plan is None:
                raise Exception(f"Unknown symbol: {symbol}")
            candles = self._fetch_candles(plan['ticker'], plan['native'],
                                          plan['start_s'], plan['end_s'])
            if candles is None:
                raise Exception("candlestick request failed")
            return {'ticker': plan['ticker'], 'candlesticks': candles}
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field candles ``[ts_ms, o, h, l, c, v, qv, trades]`` ascending."""
        try:
            if timeframe not in _RESAMPLE:
                return self.error_message
            plan = self._kline_params(symbol, timeframe, start_time, end_time,
                                      limit)
            if plan is None:
                raise Exception(f"Unknown symbol: {symbol}")
            candles = self._fetch_candles(plan['ticker'], plan['native'],
                                          plan['start_s'], plan['end_s'])
            if candles is None:
                return self.error_message

            rows = []
            for candle in candles:
                row = self._candle_row(candle, plan['native'])
                if row is not None:
                    rows.append(row)
            rows.sort(key=lambda x: x[0])

            if plan['factor'] > 1:
                rows = self._resample(
                    rows, int(plan['native']) * 60 * plan['factor'])

            try:
                keep = int(limit or 0)
            except (TypeError, ValueError):
                keep = 0
            return rows[-keep:] if keep > 0 else rows
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """The market board — bid/ask, 24h volume, OI, leverage, in one call.

        Unlike Polymarket there is no second feed to merge: ``/margin/markets``
        carries the touch, the 24h stats and the leverage estimate on every
        row. Inactive markets are dropped — their stats are frozen and would
        quote spreads that can never be traded.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_markets({})
            if not self.is_success(response):
                raise Exception(response)
            markets = response.get('markets') if isinstance(response, dict) else None
            if not isinstance(markets, list):
                raise Exception(response)
            self._rebuild_tables(markets)
            rows = []
            for item in markets:
                if not isinstance(item, dict):
                    continue
                if str(item.get('status') or '').strip().lower() not in _ACTIVE_STATUSES:
                    continue
                # Equity/metal/energy markets keep ``status: active`` outside
                # their session and only flag the closure on ``schedule``;
                # their bid/ask is frozen then, so it must not reach a board
                # that the other venues are compared against.
                schedule = item.get('schedule')
                if isinstance(schedule, dict) and schedule.get('is_open') is False:
                    continue
                rows.append(item)
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", rows, 10)
            return rows
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Unified ticker schema, empty on error."""
        try:
            raw = self.get_tickers(delay)
            if not isinstance(raw, list):
                return []
            normalized = []
            for row in raw:
                if not isinstance(row, dict):
                    continue
                record = dict(row)
                record['_symbol'] = self._display_symbol(row.get('ticker'))
                try:
                    # `price` is the last trade in dollars per contract, which
                    # is the same scale the venue quotes bid/ask on.
                    rec = normalize_ticker_record(
                        record,
                        symbol_keys=('_symbol',),
                        last_keys=('price', 'settlement_mark_price'),
                        bid_keys=('bid',),
                        ask_keys=('ask',),
                        open_keys=('open',),
                        high_keys=('high',),
                        low_keys=('low',),
                        vol_keys=('volume_24h', 'volume'),
                        quote_vol_keys=('volume_24h_notional_value_dollars',),
                        change_keys=('change',),
                        change_pct_keys=('change_percent',),
                        ts_keys=('timestamp',),
                    )
                except (TypeError, ValueError):
                    continue
                if rec:
                    rec['timestamp'] = rec.get('timestamp') or self._now_ms()
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Per-market precision/limits keyed by the UNIFIED symbol."""
        config = {}
        details = self.get_symbol_details(delay)
        if not isinstance(details, list) or not details:
            return config

        def _entry(info):
            tick = info.get('tick_size')
            price_dec = self._decimals(tick)
            fractional = bool(info.get('fractional_trading_enabled'))
            qty_dec = 2 if fractional else 0
            max_lev = info.get('leverage_estimate') or 1
            tiers = info.get('leverage_estimates') or {}
            try:
                min_qty = float(info.get('minimum_quantity') or 1)
            except (TypeError, ValueError):
                min_qty = 1.0
            try:
                last = float(info.get('price') or 0)
            except (TypeError, ValueError):
                last = 0.0
            return {
                'pricePrecision': price_dec,
                'qtyPrecision': qty_dec,
                'minStepPrice': float(tick or 1),
                'minStepQty': float(10 ** -qty_dec) if qty_dec else 1.0,
                'sizeMultiplier': float(10 ** -qty_dec) if qty_dec else 1.0,
                'mintradeUSDT': min_qty * last,
                'minLever': 1,
                'maxLever': int(float(max_lev)),
                'maxtradingQty': None,
                'nativeSymbol': info.get('ticker'),
                'marketId': info.get('market_id'),
                'assetClass': info.get('asset_class') or '',
                'contractSize': float(info.get('contract_size') or 0),
                'fractionalTrading': fractional,
                'marketVersion': info.get('market_version'),
                'isolatedOnly': False,
                'leverageTiers': [
                    {'notional': float(k), 'maxLever': float(v)}
                    for k, v in tiers.items()
                ],
            }

        if symbol is None:
            for info in details:
                if not isinstance(info, dict) or not info.get('ticker'):
                    continue
                try:
                    config[self._symbol_key(info['ticker'])] = _entry(info)
                except (TypeError, ValueError):
                    continue
            return config

        wanted = self._symbol_key(symbol)
        for info in details:
            if not isinstance(info, dict) or not info.get('ticker'):
                continue
            if self._symbol_key(info['ticker']) != wanted:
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

    # ── funding ──────────────────────────────────────────────────────────

    def get_funding_rate(self, symbol, delay=-1):
        """Provisional funding rate for the in-progress period (raw)."""
        try:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                raise Exception(f"Unknown symbol: {symbol}")
            response = self.session_unauth.get_funding_estimate(
                {'ticker': ticker})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol, delay=-1):
        """``{"funding_rate", "next_funding_time", "mark_price"}``.

        ``funding_rate`` is the venue's provisional rate for the current
        period (it keeps moving until ``next_funding_time``).
        """
        try:
            raw = self.get_funding_rate(symbol, delay=delay)
            if not isinstance(raw, dict) or not self.is_success(raw):
                return self.error_message
            return {
                'funding_rate': float(raw.get('funding_rate') or 0),
                'next_funding_time': self._next_funding_ms(self._iso_to_ms(raw.get('next_funding_time'))),
                'mark_price': float(raw.get('mark_price') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    # ── account ──────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        """Raw ``/margin/balance`` — per-subaccount balance breakdown."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if self.compute_available_balance:
                params['compute_available_balance'] = True
            response = self.session_auth.get_balance(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USD', delay=-1):
        """``(settled_total, available_balance)`` in USD.

        Kalshi has one collateral asset, so ``coin`` is ignored. The venue only
        reports ``available_balance`` when ``compute_available_balance`` is
        passed (config flag, default on). ``settled_funds`` is **omitted** for
        keys restricted to a single subaccount, so the subaccount's
        ``account_equity`` is preferred and the fund total is the fallback.
        """
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                return 0, 0
            rows = wallet.get('subaccount_balances') or []
            primary = {}
            for row in rows:
                if isinstance(row, dict) and row.get('subaccount') == 0:
                    primary = row
                    break
            if not primary and rows and isinstance(rows[0], dict):
                primary = rows[0]
            # Equity (includes unrealized PnL) is the meaningful total; the
            # settled-funds figure is missing on subaccount-restricted keys.
            equity = (primary or {}).get('account_equity')
            try:
                total = float(equity) if equity not in (None, '') else \
                    float(wallet.get('settled_funds') or 0)
            except (TypeError, ValueError):
                total = 0.0
            try:
                available = float(primary.get('available_balance') or 0)
            except (TypeError, ValueError):
                available = 0.0
            return total, available
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Raw ``/margin/positions`` — signed counts, one per market."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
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
                        symbol_keys=('market_ticker',),
                        size_keys=('position',),
                        side_from_sign=True,
                        entry_keys=('entry_price',),
                        mark_keys=(),
                        leverage_keys=(),
                        pnl_keys=('unrealized_pnl',),
                        liq_keys=(),
                        notional_keys=(),
                        margin_mode_keys=(),
                        ts_keys=(),
                    )
                    if rec:
                        rec['symbol'] = self._display_symbol(rec.get('symbol'))
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Fills over a window — the venue has no position-history route.

        ``/margin/fills`` takes ``min_ts``/``max_ts`` but no ticker filter, so a
        symbol is applied client-side.
        """
        cache_id = self._user_key(str(symbol or ''))
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            end_ms = self._to_ms(endTime)
            start_ms = self._to_ms(startTime)
            params = {'limit': min(int(limit or 100), 1000)}
            if start_ms:
                params['min_ts'] = int(start_ms / 1000)
            if end_ms:
                params['max_ts'] = int(end_ms / 1000)
            response = self.session_auth.get_fills(params)
            if not self.is_success(response):
                raise Exception(response)
            rows = response.get('fills') if isinstance(response, dict) else None
            if isinstance(rows, list) and symbol:
                ticker = str(self.reformat_symbol(symbol)).upper()
                rows = [r for r in rows if isinstance(r, dict)
                        and str(r.get('ticker') or '').upper() == ticker]
                response = dict(response)
                response['fills'] = rows
            self.redis_cache.save_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                cache_id, response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        """Not offered by this venue — leverage is set by the margin model.

        Declared in ``EXCHANGE_INFO['unsupported_methods']``; returns
        ``skip_message`` with ``last_error_class = 'NotSupported'``.
        """
        return self.unsupported_method('set_leverage')

    def get_leverage(self, symbol, delay=-1):
        """The market's leverage estimate at a retail-sized notional."""
        try:
            row = self._market_row(symbol)
            if not isinstance(row, dict):
                return 0
            return float(row.get('leverage_estimate') or 0)
        except Exception as e:
            return self.log_error(e)

    # ── orders ───────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None,
                    marketVersion=None, cancelOnPause=None):
        """Create one margin order.

        ``force='post_only'`` + ``orderType='limit'`` (the defaults) become a
        GTC post-only order. ``orderType='market'`` sends an
        ``immediate_or_cancel`` order at a crossing price — the venue has no
        market order type and **requires** a price.

        ``reduce=True`` sets ``reduce_only``, which the venue only accepts with
        an IOC or FOK time-in-force, so the TIF is promoted automatically.
        """
        try:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                return self.skip_message
            row = self._market_row(symbol) or {}

            is_buy = str(side).strip().upper() == 'BUY'
            is_market = str(orderType).strip().lower() == 'market'
            force_name = str(force or '').strip().lower()
            post_only = force_name in ('post_only', 'postonly', 'po')

            count = self._whole_count(size, row)
            if count <= 0:
                return self.skip_message

            if is_market or force_name == 'ioc':
                tif = 'immediate_or_cancel'
            elif force_name == 'fok':
                tif = 'fill_or_kill'
            else:
                tif = 'good_till_canceled'
            # A crossing taker order can never rest, so it can never be
            # post-only; drop the flag instead of rejecting the request.
            post_only = post_only and not is_market and tif == 'good_till_canceled'
            if reduce and tif == 'good_till_canceled':
                # reduce_only is rejected unless the order is IOC or FOK, and
                # such an order cannot be post-only either.
                tif = 'immediate_or_cancel'
                post_only = False

            decimals = self._decimals(row.get('tick_size'))
            if is_market:
                reference = row.get('ask') if is_buy else row.get('bid')
                if not reference:
                    reference = row.get('bid') if is_buy else row.get('ask')
                px = self._snap_price(reference, row)
            else:
                px = self._snap_price(price, row)
            if px <= 0:
                return self.skip_message

            coid = str(clientOid or uuid.uuid4().hex)
            body = {
                'ticker': ticker,
                'client_order_id': coid,
                'side': 'bid' if is_buy else 'ask',
                'count': self._count_str(count),
                'price': self._price_str(px, decimals),
                'time_in_force': tif,
                'post_only': bool(post_only),
                'reduce_only': bool(reduce),
                'self_trade_prevention_type': self.self_trade_prevention_type,
            }
            if marketVersion is not None:
                body['market_version'] = int(marketVersion)
            if cancelOnPause is not None:
                body['cancel_order_on_pause'] = bool(cancelOnPause)

            response = self.session_auth.create_order(body)
            if not self.is_success(response):
                raise Exception(response)
            oid = response.get('order_id') if isinstance(response, dict) else None
            if not oid:
                raise Exception(response)
            return {'code': 200, 'status': 'ok', 'orderId': oid,
                    'externalId': response.get('client_order_id') or coid,
                    'data': response}
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _order_id(response):
        """Order id out of a place/modify reply (dict or list)."""
        if isinstance(response, list):
            response = response[0] if response else None
        if not isinstance(response, dict):
            return None
        return (response.get('orderId') or response.get('order_id')
                or response.get('oid'))

    @staticmethod
    def order_normalize(raw):
        """Normalize a Kalshi margin order to the common four-field shape.

        ``MarginOrder`` has no status or average price, so state is derived
        from the fill/remaining counts by ``_status_of``.
        """
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if not isinstance(raw, dict):
            return None
        data = raw.get('order') if isinstance(raw.get('order'), dict) else raw
        oid = KalshiFutureSdk._order_id(data)
        if oid is None:
            return None
        return {
            'orderId': oid,
            'externalId': data.get('client_order_id'),
            'avgPrice': data.get('average_price') or 0.0,
            'status': KalshiFutureSdk._status_of(data),
        }

    def _orders_of(self, response):
        """Order rows out of an account query."""
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            for key in ('orders', 'data', 'items', 'results'):
                rows = response.get(key)
                if isinstance(rows, list):
                    return rows
            order = response.get('order')
            if isinstance(order, dict):
                return [order]
        return []

    @staticmethod
    def _status_of(order):
        """Derive a state from the remains — ``MarginOrder`` has no status.

        ``remaining_count`` 0 with a positive ``fill_count`` is filled; 0 with
        nothing filled is cancelled/expired.
        """
        if not isinstance(order, dict):
            return ''
        try:
            remaining = float(order.get('remaining_count') or 0)
            filled = float(order.get('fill_count') or 0)
        except (TypeError, ValueError):
            return ''
        if remaining > 0:
            return 'partially_filled' if filled > 0 else 'open'
        return 'filled' if filled > 0 else 'cancelled'

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(oid)))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            rows = []
            if orderId:
                response = self.session_auth.get_order({'order_id': orderId})
                if not self.is_success(response):
                    raise Exception(response)
                rows = self._orders_of(response)
            else:
                response = self._orders_query(symbol)
                if not self.is_success(response):
                    raise Exception(response)
                wanted = str(clientOid).strip().lower()
                rows = [r for r in self._orders_of(response)
                        if isinstance(r, dict)
                        and str(r.get('client_order_id') or '').strip().lower() == wanted]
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

    def _orders_query(self, symbol=None, status=None):
        """``GET /margin/orders`` with the optional ticker filter."""
        params = {'limit': 10000}
        if symbol:
            ticker = self._ticker_of(symbol)
            if ticker is None:
                return self.skip_message
            params['ticker'] = ticker
        if status:
            params['status'] = status
        return self.session_auth.get_orders(params)

    def get_pending_orders(self, symbol=None, delay=-1):
        """Resting orders (``remaining_count > 0``), newest page."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(str(symbol or '')))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self._orders_query(symbol)
            if response == self.skip_message:
                return self.skip_message
            if not self.is_success(response):
                raise Exception(response)
            rows = []
            for order in self._orders_of(response):
                try:
                    if float(order.get('remaining_count') or 0) > 0:
                        rows.append(order)
                except (TypeError, ValueError, AttributeError):
                    continue
            payload = {'code': 200, 'orders': rows}
            self.redis_cache.save_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(str(symbol or '')), payload, 5)
            return payload
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by id, or by client order id."""
        try:
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            if not orderId:
                order = self.get_order(symbol, clientOid=clientOid)
                if not self.is_success(order):
                    raise Exception(order)
                rows = self._orders_of(order)
                orderId = rows[0].get('order_id') if rows else None
                if not orderId:
                    raise Exception(f"order not found: {clientOid}")
            response = self.session_auth.cancel_order({'order_id': orderId})
            if not self.is_success(response):
                raise Exception(response)
            return {'code': 200, 'status': 'ok', 'orderId': orderId,
                    'data': response}
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol=None, orderId=None, clientOid=None):
        """Cancel one order, or every resting order on ``symbol``."""
        try:
            if orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId,
                                         clientOid=clientOid)
            pending = self.get_pending_orders(symbol)
            if not self.is_success(pending):
                return pending
            cancelled = []
            for order in self._orders_of(pending):
                oid = order.get('order_id') if isinstance(order, dict) else None
                if not oid:
                    continue
                result = self.cancel_order(symbol, orderId=oid)
                cancelled.append({
                    'orderId': oid,
                    'ok': self.is_success(result),
                })
            return {'code': 200, 'status': 'ok', 'cancelled': cancelled}
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel **every** resting order on the account (``DELETE /margin/orders``).

        The venue warns that orders placed in the following minute may be
        cancelled too, so do not race this call with new placements.
        """
        try:
            response = self.session_auth.cancel_all_orders({})
            if not self.is_success(response):
                raise Exception(response)
            return {'code': 200, 'status': 'ok', 'data': response}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None, side=None):
        """Amend price and/or count.

        The amend body **requires** a side, so it is fetched from the order when
        the caller does not pass one. Decreasing only the size (or only the
        expiry) keeps queue position; raising either forfeits it.
        """
        try:
            if not (orderId or clientOid):
                raise Exception("Null Id and Oid")
            row = self._market_row(symbol) or {}
            px = self._snap_price(newPrice, row)
            count = self._whole_count(newSize, row)
            if px <= 0 or count <= 0:
                return self.skip_message

            known = None
            if not orderId or side is None:
                found = self.get_order(symbol, orderId=orderId,
                                       clientOid=clientOid)
                if not self.is_success(found):
                    raise Exception(found)
                rows = self._orders_of(found)
                known = rows[0] if rows else {}
                orderId = orderId or (known or {}).get('order_id')
                side = side or (known or {}).get('side')
            if not orderId or not side:
                raise Exception("cannot resolve order side")

            body = {
                'order_id': orderId,
                'side': str(side).strip().lower(),
                'price': self._price_str(px, self._decimals(row.get('tick_size'))),
                'count': self._count_str(count),
            }
            ticker = self._ticker_of(symbol)
            if ticker:
                body['ticker'] = ticker
            if clientOid:
                body['client_order_id'] = str(clientOid)
            if newClientOid:
                body['updated_client_order_id'] = str(newClientOid)

            response = self.session_auth.amend_order(body)
            if not self.is_success(response):
                raise Exception(response)
            return {'code': 200, 'status': 'ok', 'orderId': orderId,
                    'data': response}
        except Exception as e:
            return self.log_error(e)

    def decrease_order(self, symbol, orderId, reduceBy=None, reduceTo=None):
        """Shrink a resting order without touching its price."""
        try:
            if (reduceBy is None) == (reduceTo is None):
                return self.skip_message
            body = {'order_id': orderId}
            if reduceBy is not None:
                body['reduce_by'] = self._count_str(reduceBy)
            else:
                body['reduce_to'] = self._count_str(reduceTo)
            response = self.session_auth.decrease_order(body)
            if not self.is_success(response):
                raise Exception(response)
            return {'code': 200, 'status': 'ok', 'orderId': orderId,
                    'data': response}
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
        """Cancel resting orders on one side, optionally skipping one price.

        ``MarginOrder`` exposes no reduce-only flag, so ``reduce`` cannot be
        used as a filter here; side and price are.
        """
        skip_new_order = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skip_new_order
        if not orders_id:
            orders_id = []
            for order in (self._orders_of(all_order) if isinstance(all_order, dict)
                          else []):
                if not isinstance(order, dict):
                    continue
                is_buy = str(order.get('side') or '').strip().lower() == 'bid'
                if is_buy != (str(side).strip().upper() == 'BUY'):
                    continue
                try:
                    if skip_price and float(order.get('price') or 0) == float(skip_price):
                        continue
                except (TypeError, ValueError):
                    pass
                if order.get('order_id') is not None:
                    orders_id.append(order['order_id'])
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


KalshiFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
