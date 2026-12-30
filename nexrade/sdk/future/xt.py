import os
import sys

import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
import time
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.xt import XtFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# XT futures klines. The public docs list only 1m;5m;15m;30m;1h;4h;1d;1w and
# other sources annotate 2h/6h/8h/3d/1M as "spot only" — but all of them were
# verified live on futures returning correctly-spaced candles, so they are
# exposed here.
_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# Minutes per canonical timeframe — used to synthesize a start time when the
# caller supplies only `limit`.
_TIMEFRAME_MINUTES = {
    '1m': 1, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '8h': 480,
    '1d': 1440, '3d': 4320, '1w': 10080, '1M': 43200,
}

# Order states (XT futures): NEW, PARTIALLY_FILLED, FILLED, CANCELED,
# PARTIALLY_CANCELED, REJECTED, EXPIRED.
#
# The revocation/HISTORY states are emitted by the API but omitted from the
# public docs' status table. Leaving a real state out of BOTH tuples is the
# dangerous case: `open_position_limit` neither breaks nor re-places on an
# unknown state, so it would poll a settled order forever.
_OPEN_STATES = ('NEW', 'PARTIALLY_FILLED', 'UNFINISHED',
                'NOT_TRIGGERED', 'TRIGGERING')
_DEAD_STATES = ('CANCELED', 'CANCELLED', 'PARTIALLY_CANCELED', 'REJECTED',
                'EXPIRED', 'USER_REVOCATION', 'PLATFORM_REVOCATION', 'HISTORY')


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
    'contract_size_field': 'sizeMultiplier',  # base-asset units per contract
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
        'balance_not_enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'contract_not_open': (OPERATION_FAILED, TRADE_ERROR),
        'exceed_max_leverage': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid_order': (INVALID_ORDER, TRADE_ERROR),
        'invalid_params': (INVALID_ORDER, TRADE_ERROR),
        'invalid_price': (INVALID_PRICE, TRADE_ERROR),
        'invalid_quantity': (INVALID_SIZE, TRADE_ERROR),
        'invalid_quantity_scale': (INVALID_SIZE, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'min_notional': (INVALID_COST, TRADE_ERROR),
        'no_position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'not_enough_balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order not exist': (OPERATION_FAILED, CANCEL_ERROR),
        'order_not_exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position_not_exist': (POSITION_NOT_FOUND, TRADE_ERROR),
        'symbol_is_not_open_position': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class XtFutureSdk(Base):
    """XT.com USDT-margined futures SDK.

    Two XT-specific traits shape most of this class:

    * **Hedge mode / positionSide.** Every order carries a ``positionSide``
      (``LONG``/``SHORT``) *and* an ``orderSide`` (``BUY``/``SELL``). Opening a
      long is ``BUY``+``LONG``; closing it is ``SELL``+``LONG``. The position
      leg therefore stays fixed while ``orderSide`` flips for reduce-only
      orders — there is no separate ``reduceOnly`` flag.

      XT exposes **no position-mode switch**: ``positionSide`` is mandatory on
      every order, its only values are ``LONG``/``SHORT`` (no ``BOTH``), and
      no endpoint sets a one-way/hedge mode. An XT account is therefore always
      two-way, so ``place_order`` accepts ``is_hedge`` for interface parity but
      ignores it — unlike kucoin/bitget, where the flag changes the payload.
    * **Quantities are integer contract counts,** not coin amounts.
      ``origQty`` must be a whole number of contracts, where one contract is
      ``contractSize`` of the base coin (``0.0001`` BTC for ``btc_usdt``).
      ``get_precision`` reports ``qtyPrecision: 0`` and exposes
      ``sizeMultiplier``/``contractSize`` so callers can convert.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any of BaseFuture.REQUIRED_METHODS is missing.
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
            'get_all_order': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}
        # Lazily-filled {native_symbol: contractSize} — XT reports volumes and
        # order quantities in contracts, so most normalizers need this.
        self._contract_sizes = {}
        self.session_unauth = XtFutureApi("", "", "", self.timeout, scraping=self.scraping,
                                          testnet=self.testnet)
        self.session_auth = XtFutureApi(self.api_key, self.secret, None, self.timeout,
                                        proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        # XT is always two-way: positionSide is mandatory on every order, its
        # only values are LONG/SHORT, and no endpoint switches position mode.
        # Hardcoded like grvt/kraken/bitmart rather than read from config,
        # because a caller passing False could not make XT behave one-way.
        self.is_hedge_mode = True

    # ── Core infra ────────────────────────────────────────────────────────

    def is_success(self, json):
        """XT futures wraps everything in ``{"returnCode": 0, "result": ...}``.

        ``returnCode == 0`` is the only success signal; a non-zero code always
        carries an ``error.code``. ``result`` may legitimately be ``None``
        (e.g. cancel-all) or ``{}``, so its presence is not checked.
        """
        if not isinstance(json, dict):
            return False
        code = json.get('returnCode', None)
        if code is not None:
            try:
                return int(code) == 0
            except (TypeError, ValueError):
                return False
        # `mc`/`rc` envelope is used by a few shared XT gateways.
        if 'rc' in json:
            try:
                return int(json['rc']) == 0
            except (TypeError, ValueError):
                return False
        return False

    def reformat_symbol(self, symbol):
        """``BTCUSDT`` → ``btc_usdt`` (XT futures uses lowercase + underscore)."""
        if not symbol:
            return symbol
        if '_' in symbol:
            return symbol.lower()
        result = re.sub(r'(USDT|USDC|BTC|ETH|USD|TRY)$', r'_\1', symbol.upper())
        return result.lower()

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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             err = str(error).lower()
#             # Non-retryable order rejections (XT error codes + messages).
#             for token in (
#                 'insufficient',
#                 'balance_not_enough',
#                 'not_enough_balance',
#                 'invalid_quantity_scale',   # origQty must be an integer
#                 'invalid_quantity',
#                 'invalid_price',
#                 'exceed_max_leverage',
#                 'symbol_is_not_open_position',
#                 'contract_not_open',
#                 'position_not_exist',
#                 'no_position',
#                 'min_notional',
#                 'less than the minimum',
#             ):
#                 if token in err:
#                     return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             # Already gone / never existed — nothing to retry.
#             for token in ('invalid_params', 'invalid_order', 'order not exist',
#                           'order_not_exist', 'not found'):
#                 if token in err:
#                     return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── Position side helpers ─────────────────────────────────────────────

    def _position_side(self, side, reduce):
        """Resolve XT's ``positionSide`` from an ``orderSide`` + reduce flag.

        Opening: BUY→LONG, SELL→SHORT. Closing (reduce-only) inverts, because a
        long is closed with a SELL that still belongs to the LONG leg.

        There is no hedge/one-way branch here: XT has no position-mode switch,
        so ``positionSide`` is mandatory and only ever ``LONG``/``SHORT``.
        """
        is_buy = str(side).upper() in ('BUY', 'B', 'LONG')
        if reduce:
            return 'SHORT' if is_buy else 'LONG'
        return 'LONG' if is_buy else 'SHORT'

    # ── Market data ───────────────────────────────────────────────────────

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema.

        XT reports ``positionSize`` unsigned with the leg in ``positionSide``
        (``LONG``/``SHORT``) and ``positionType`` as ``CROSSED``/``ISOLATED``.

        ``markPrice`` is present on live ``position/list`` records even though
        XT's own docs sample omits it, so it is read here.
        ``breakPrice``/``calMarkPrice`` are accepted as fallbacks: they belong
        to the separate ``position/break-list`` endpoint, so they are absent
        here, but reading them costs nothing and keeps the mapping correct if
        a caller merges the two payloads. There is no notional field on
        either.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(raw, candidate_paths=[('result',)])
            out = []
            for r in records:
                try:
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('positionSize', 'availableCloseSize'),
                        side_from_sign=False,
                        side_keys=('positionSide',),
                        side_map={'LONG': 'long', 'SHORT': 'short',
                                  'long': 'long', 'short': 'short'},
                        entry_keys=('entryPrice',),
                        mark_keys=('markPrice', 'calMarkPrice'),
                        liq_keys=('breakPrice',),
                        notional_keys=(),  # XT carries no notional on positions
                        margin_mode_keys=('positionType',),
                        margin_mode_map={'CROSSED': 'cross', 'ISOLATED': 'isolated',
                                         'crossed': 'cross', 'isolated': 'isolated'},
                        ts_keys=('updatedTime', 'createdTime'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # XT caps `level` at 50 and rejects anything larger.
            params = {'symbol': re_symbol, 'level': min(int(limit), 50)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Normalized book. XT nests levels in ``result.b`` (bids) / ``result.a``
        (asks) as ``[price, qty]`` string pairs.

        Note: XT's published docs label ``a`` as "Buy" and ``b`` as "Sell", but
        live data shows the opposite — ``b`` is strictly below ``a`` — so ``b``
        is treated as bids.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'level': min(max(int(limit), 1), 50)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message

            data = response.get('result') or {}
            raw_bids = data.get('b') or []
            raw_asks = data.get('a') or []

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_funding_rate({'symbol': re_symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('result')
            if isinstance(data, list):
                native = self.reformat_symbol(symbol)
                data = next((row for row in data if isinstance(row, dict)
                             and row.get('symbol', native) == native), None)
            if not isinstance(data, dict) or data.get('fundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(data['fundingRate']),
                'next_funding_time': self._next_funding_ms(
                    data.get('nextCollectionTime') or data.get('nextFundingTime')),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'num': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize public trades to ``[{'price','quantity','timestamp','is_buyer_maker'}]``.

        XT uses short keys ``p`` (price), ``a`` (qty), ``t`` (ms), ``m`` (side).
        ``a`` is a **contract count**, so it is scaled by ``contractSize`` to
        report a base-coin quantity like the other SDKs.
        ``m`` is ``'BID'``/``'ASK'`` naming the side the *taker* hit: ``'BID'``
        means the taker bought, so the buyer was the taker → ``is_buyer_maker``
        is False. The shared ``parse_buyer_maker`` helper doesn't recognise
        BID/ASK, so it's mapped explicitly here.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('result',)])
            if not isinstance(trades, list):
                return []

            contract_size = self._contract_size(self.reformat_symbol(symbol))
            normalized = []
            for trade in trades:
                try:
                    side = trade.get('m')
                    if isinstance(side, str) and side.strip().upper() in ('BID', 'ASK'):
                        is_buyer_maker = side.strip().upper() == 'ASK'
                    else:
                        is_buyer_maker = self.parse_buyer_maker(trade)
                        if is_buyer_maker is None:
                            is_buyer_maker = False

                    qty = trade.get('a', trade.get('q', trade.get('quantity', trade.get('size', 0))))
                    normalized.append({
                        'price': float(trade.get('p', trade.get('price', 0))),
                        'quantity': float(qty) * contract_size,
                        'timestamp': int(trade.get('t', trade.get('time',
                                          trade.get('timestamp', 0)))),
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) > float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_ticker_book({'symbol': re_symbol})
            if self.is_success(response):
                data = response.get('result') or {}
                if data.get('bp') in (None, '') or data.get('ap') in (None, ''):
                    return 0
                bid = float(data['bp'])
                ask = float(data['ap'])
                if bid <= 0 or ask <= 0 or bid > ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                           {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from ticker. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_ticker_book({'symbol': re_symbol})
            if self.is_success(response):
                data = response.get('result') or {}
                if data.get('bp') in (None, '') or data.get('ap') in (None, ''):
                    return 0, 0
                bid = float(data['bp'])
                ask = float(data['ap'])
                if bid <= 0 or ask <= 0 or bid > ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                           {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def _contract_size(self, native_symbol):
        """Base coin per contract for ``native_symbol`` (e.g. ``btc_usdt``).

        XT reports volumes in *contracts*, so converting to a base-coin amount
        needs this multiplier. Falls back to ``1.0`` when the symbol map isn't
        loaded, which leaves the raw contract count rather than inventing a
        scale factor.
        """
        if not native_symbol:
            return 1.0
        return self._load_contract_sizes().get(str(native_symbol).lower(), 1.0)

    def _load_contract_sizes(self):
        """Read the multiplier map once; a failed load stays retryable next call."""
        if self._contract_sizes:
            return self._contract_sizes
        details = self.get_symbol_details(9999)
        if not isinstance(details, dict) or not self.is_success(details):
            return {}
        result = details.get('result')
        symbols = result.get('symbols') if isinstance(result, dict) else result
        return self._remember_contract_sizes(symbols if isinstance(symbols, list) else [])

    def _remember_contract_sizes(self, symbols):
        sizes = {}
        for info in symbols:
            if not isinstance(info, dict) or not info.get('symbol'):
                continue
            try:
                size = float(info['contractSize'])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if 0 < size < float('inf'):
                sizes[str(info['symbol']).lower()] = size
        if sizes:
            # Retain known multipliers when the latest board is incomplete.
            self._contract_sizes = {**self._contract_sizes, **sizes}
        return self._contract_sizes

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'interval': timeframe, 'limit': limit}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Unified OHLCV: ``[ts_ms, o, h, l, c, base_vol, quote_vol, trades]`` ascending.

        XT returns dicts of short keys, newest-first, so records are re-sorted.

        ``a`` is the traded **contract count**, not a base-coin amount — the
        identity ``v == a * contractSize * price`` holds across every symbol, so
        ``a`` is scaled by ``contractSize`` to make ``base_vol`` comparable with
        the other exchanges (raw ``a`` would overstate BTC volume 10,000x).
        ``v`` is already the quote turnover.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            # XT rejects limit outside 1..1500.
            params = {'symbol': re_symbol, 'interval': native_tf,
                      'limit': min(max(int(limit), 1), 1500)}
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)

            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            contract_size = self._contract_size(re_symbol)
            candles = response.get('result') or []
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                ts = int(c.get('t', 0))
                if ts < 10 ** 12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('o', 0)),
                    float(c.get('h', 0)),
                    float(c.get('l', 0)),
                    float(c.get('c', 0)),
                    float(c.get('a', 0)) * contract_size,  # contracts → base coin
                    float(c.get('v', 0)),                  # quote turnover
                    0,                                     # XT gives no trade count
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_instruments_info({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade ticker schema.

        XT wraps records in ``{"result": [...]}`` with short keys:
        ``s`` symbol, ``c`` last, ``o`` open, ``h``/``l`` high/low,
        ``a`` base volume, ``v`` quote turnover, ``r`` 24h change, ``t`` ms.

        The 24h feed carries no top-of-book, so the board is merged with the
        bulk ``/future/market/v1/public/q/ticker/books`` feed (one extra
        request; the singular ``ticker/book`` requires a symbol). A failed
        book leg must not blank the board — bid/ask just fall back to 0.

        Three XT-specific traps:

        * ``a`` (volume) collides with the shared helper's default
          ``ask_keys``, so bid/ask are pinned to the book merge's
          ``bp``/``ap`` — the 24h feed would otherwise report the 24h
          volume as ``askPrice``.
        * ``r`` is a *fraction* (``0.0092`` = +0.92%), while the unified
          ``priceChangePercent`` is in percent units. It is scaled by 100 here
          so both the percent field and the absolute ``priceChange`` the helper
          derives from it come out in the right units.
        * ``a`` is a **contract count**, not a base-coin amount
          (``v == a * contractSize * last`` holds across all symbols), so it is
          scaled by ``contractSize`` to stay comparable with other exchanges.

        The bulk book also still lists delisted contracts whose books stopped
        moving months ago, so only books seen in the last 10 minutes are
        merged — dead symbols keep bid/ask 0 instead of a phantom spread.
        """
        try:
            def _book():
                try:
                    resp = self.session_unauth.get_ticker_books({})
                    if isinstance(resp, dict):
                        return resp.get('result') or []
                    return resp if isinstance(resp, list) else []
                except Exception:
                    return []

            def _contracts():
                # This replaces the metadata request, never a fourth call.
                # Only sizes are reusable; funding must be from this snapshot.
                try:
                    rows = self.session_unauth.get_contracts_gecko({})
                    if not isinstance(rows, list):
                        return {}
                    return {row['symbol'].lower(): row for row in rows
                            if isinstance(row, dict) and isinstance(row.get('symbol'), str)
                            and row['symbol']}
                except Exception:
                    return {}

            raw, book_resp, contracts = run_parallel(
                lambda: self.get_tickers(delay), _book, _contracts)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('result',)])
            sizes = self._remember_contract_sizes(contracts.values())
            now_ms = time.time() * 1000
            book = {
                b.get('s'): b
                for b in (book_resp if isinstance(book_resp, list) else [])
                if isinstance(b, dict) and b.get('s')
                and isinstance(b.get('t'), (int, float))
                and now_ms - b['t'] <= 10 * 60 * 1000   # skip delisted phantoms
            }
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                record = dict(r)
                native = str(record.get('s') or '').lower()
                b = book.get(record.get('s'))
                if b:
                    record['bp'] = b.get('bp')
                    record['ap'] = b.get('ap')
                if record.get('r') is not None:
                    try:
                        record['r'] = float(record['r']) * 100.0
                    except (TypeError, ValueError):
                        record.pop('r', None)
                if record.get('a') is not None:
                    try:
                        record['a'] = float(record['a']) * sizes.get(native, 1.0)
                    except (TypeError, ValueError):
                        record.pop('a', None)
                rec = self.normalize_ticker_record(
                    record,
                    last_keys=('c',),
                    bid_keys=('bp',),   # only ever present via the book merge
                    ask_keys=('ap',),
                    open_keys=('o',),
                    high_keys=('h',),
                    low_keys=('l',),
                    vol_keys=('a',),
                    quote_vol_keys=('v',),
                    change_keys=(),
                    change_pct_keys=('r',),
                    ts_keys=('t',),
                )
                if rec:
                    quote = contracts.get(native)
                    if quote and quote.get('product_type') == 'PERPETUAL':
                        self._attach_ticker_funding(
                            rec, quote.get('next_funding_rate'),
                            quote.get('next_funding_rate_timestamp'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """``dict[symbol -> precision_dict]`` keyed by unified symbol (``BTCUSDT``).

        XT reports ``pricePrecision`` and ``minStepPrice`` directly, but
        ``quantityPrecision`` is deprecated and always 0 — quantities are
        integer *contract counts*. ``contractSize`` (base coin per contract)
        is surfaced as ``sizeMultiplier`` so callers can convert a coin
        amount to contracts. Max leverage comes from ``curMaxLeverage`` when
        present, else ``initLeverage``.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.clean_symbol(native) if native else ''

        def _process_symbol_info(info, raw_symbol):
            contract_size = float(info.get('contractSize') or 1)
            min_step_price = float(info.get('minStepPrice') or 0)
            max_lever = info.get('curMaxLeverage') or info.get('initLeverage') or 100
            return {
                'mintradeUSDT': float(info.get('minNotional') or 0),
                'minLever': 1,
                'maxLever': float(max_lever),
                'maxtradingQty': float(info['maxLimitOrderQty']) if info.get('maxLimitOrderQty') else None,
                'minStepQty': float(info.get('minQty') or 1),
                'minStepPrice': min_step_price,
                'qtyPrecision': int(info.get('quantityPrecision') or 0),
                'pricePrecision': int(info.get('pricePrecision') or 0),
                'sizeMultiplier': contract_size,
                'contractSize': contract_size,
                'minQty': float(info.get('minQty') or 1),
                'nativeSymbol': raw_symbol,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                try:
                    if not info.get('tradeSwitch') or not info.get('isOpenApi'):
                        continue
                    if str(info.get('contractType', '')).upper() != 'PERPETUAL':
                        continue
                    raw_symbol = info.get('symbol')
                except AttributeError:
                    continue
                if not raw_symbol:
                    continue
                key = _precision_key(raw_symbol)
                if not key:
                    continue
                try:
                    yield key, raw_symbol, _process_symbol_info(info, raw_symbol)
                except (KeyError, ValueError, TypeError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        result = symbol_details.get('result') or {}
        symbols = result.get('symbols') if isinstance(result, dict) else result
        items = symbols or []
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


    # ── Account ───────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_wallet_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Orders ────────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place an order.

        ``size`` is a whole number of contracts (XT rejects fractional
        ``origQty`` with ``invalid_quantity_scale``). ``force`` maps
        ``post_only``→``GTX``; market orders drop ``price`` entirely.

        ``is_hedge`` is accepted for interface parity with the other futures
        SDKs but has no effect: XT has no one-way mode, so ``positionSide`` is
        always required and always ``LONG``/``SHORT``. Compare kucoin/bitget,
        where the flag genuinely switches the payload shape.
        """
        try:
            if clientOid is None:
                prefix = 'MARKET' if str(orderType).lower() == 'market' else 'LIMIT'
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            re_symbol = self.reformat_symbol(symbol)
            force_map = {
                'post_only': 'GTX', 'gtx': 'GTX',
                'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK',
            }
            time_in_force = force_map.get(str(force).lower(), 'GTC')
            is_market = str(orderType).lower() == 'market'
            params = {
                'symbol': re_symbol,
                'orderSide': str(side).upper(),
                'orderType': 'MARKET' if is_market else 'LIMIT',
                # origQty must be an integer contract count.
                'origQty': str(int(float(size))),
                'positionSide': self._position_side(side, reduce),
                'clientOrderId': str(clientOid),
            }
            if is_market:
                # A market order with GTX/post-only would be rejected outright.
                params['timeInForce'] = 'IOC' if time_in_force == 'GTX' else time_in_force
            else:
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = time_in_force
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Fetch one order.

        XT has no lookup-by-clientOrderId endpoint on futures, so a
        ``clientOid`` is resolved by scanning the recent order list.
        """
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(),
                                                      self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            if orderId is not None:
                response = self.session_auth.get_order_detail({'orderId': str(orderId)})
            elif clientOid is not None:
                response = self._find_order_by_client_id(symbol, clientOid)
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(),
                                           self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def _find_order_by_client_id(self, symbol, clientOid):
        """Scan the paged order list for a ``clientOrderId`` match.

        Returns the same ``{'returnCode': 0, 'result': {...}}`` envelope
        ``get_order_detail`` would, so callers can treat both paths alike.
        """
        params = {'size': 100}
        if symbol:
            params['symbol'] = self.reformat_symbol(symbol)
        listing = self.session_auth.get_orders(params)
        if not self.is_success(listing):
            return listing
        result = listing.get('result') or {}
        items = result.get('items') if isinstance(result, dict) else result
        for item in items or []:
            if str(item.get('clientOrderId')) == str(clientOid):
                return {'returnCode': 0, 'msgInfo': 'success', 'error': None, 'result': item}
        raise Exception(f"Order not found for clientOrderId={clientOid}")

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(),
                                                  self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(),
                                           self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order by id (XT cancels by ``orderId`` only)."""
        try:
            if orderId is None and clientOid is not None:
                found = self._find_order_by_client_id(symbol, clientOid)
                if not self.is_success(found):
                    raise Exception(found)
                orderId = (found.get('result') or {}).get('orderId')
            if orderId is None:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order({'orderId': str(orderId)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        """Cancel a batch of orders, or every order on ``symbol`` when no ids given."""
        try:
            ids = [str(i) for i in (orderId or [])]
            if not ids and clientOid:
                for oid in clientOid:
                    found = self._find_order_by_client_id(symbol, oid)
                    if self.is_success(found):
                        resolved = (found.get('result') or {}).get('orderId')
                        if resolved is not None:
                            ids.append(str(resolved))
            if not ids:
                # No ids supplied — fall back to cancel-all for this symbol.
                params = {'symbol': self.reformat_symbol(symbol) if symbol else ''}
                response = self.session_auth.cancel_all_orders(params)
            else:
                response = self.session_auth.batch_cancel_orders({'orderIds': ','.join(ids)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every open order across all symbols (XT: empty ``symbol``)."""
        try:
            result_cancel = self.session_auth.cancel_all_orders({'symbol': ''})
            if self.is_success(result_cancel):
                return result_cancel
            raise Exception(result_cancel)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Amend price/quantity of a live order. XT requires all three fields."""
        try:
            if orderId is None and clientOid is not None:
                found = self._find_order_by_client_id(symbol, clientOid)
                if not self.is_success(found):
                    raise Exception(found)
                orderId = (found.get('result') or {}).get('orderId')
            if orderId is None:
                raise Exception("Null Id and Oid")
            params = {
                'orderId': str(orderId),
                'price': common.float_to_str(newPrice),
                'origQty': str(int(float(newSize))),
            }
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Set leverage. XT is per-side, so both legs are adjusted."""
        try:
            re_symbol = self.reformat_symbol(symbol)
            last = None
            for position_side in ('LONG', 'SHORT'):
                last = self.session_auth.set_leverage({
                    'symbol': re_symbol,
                    'positionSide': position_side,
                    'leverage': int(leverage),
                })
                if not self.is_success(last):
                    raise Exception(last)
            return last
        except Exception as e:
            return self.log_error(e)

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_auth.get_position_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                                           cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Order-state helpers ───────────────────────────────────────────────

    def _order_field(self, order, field):
        """Pull ``field`` out of an order response (``result`` may be a dict)."""
        if not isinstance(order, dict):
            return None
        result = order.get('result')
        if isinstance(result, dict) and field in result:
            return result[field]
        if isinstance(result, str) and field == 'orderId':
            # cancel/create sometimes return the bare id string in `result`.
            return result
        return order.get(field)

    def _order_id(self, order):
        return self._order_field(order, 'orderId')

    def _order_state(self, order):
        state = self._order_field(order, 'state')
        return str(state).upper() if state is not None else None

    # ── Position lifecycle ────────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if self._order_state(order) in _DEAD_STATES + ('FILLED',):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status) or cancel_status == self.skip_message:
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if orders_id == [] or orders_id is None:
            orders_id = []
            result = all_order.get('result') or []
            items = result.get('items') if isinstance(result, dict) else result
            for single_order in items or []:
                # XT carries no reduceOnly flag: an order reduces when its
                # orderSide opposes its positionSide.
                order_side = str(single_order.get('orderSide', '')).upper()
                position_side = str(single_order.get('positionSide', '')).upper()
                order_reduce = (
                    (position_side == 'LONG' and order_side == 'SELL') or
                    (position_side == 'SHORT' and order_side == 'BUY')
                )
                if str(single_order.get('symbol', '')).lower() != re_symbol:
                    continue
                if order_side != str(side).upper():
                    continue
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price') or 0) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))
        if orders_id != []:
            self.cancel_orders(symbol, orders_id)
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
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
            if placeOrder == self.skip_message:
                return placeOrder
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status in _OPEN_STATES + ('FILLED',):
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status in _OPEN_STATES + ('FILLED',):
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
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

    @staticmethod
    def order_normalize(raw):
        """Normalize XT order response to unified dict.

        Input:  nested dict {returnCode, result: {orderId, avgPrice, state, ...}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        result = raw.get("result")
        if not isinstance(result, dict) or "orderId" not in result:
            return None
        return {
            "orderId": result.get("orderId"),
            "avgPrice": result.get("avgPrice") or result.get("price"),
            "status": result.get("state"),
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
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status == 'FILLED':
                    return orderStatus
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(self._order_field(orderStatus, 'price') or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice),
                                                     common.float_to_str(qty),
                                                     self._order_id(placeOrder), None)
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
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status == 'FILLED':
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(self._order_field(orderStatus, 'price') or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice),
                                                     common.float_to_str(qty),
                                                     self._order_id(placeOrder), None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus


if __name__ == "__main__":
    import env

XtFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO