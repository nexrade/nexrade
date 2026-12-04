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
from time import sleep
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.coinw import CoinWFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


# CoinW perpetual kline granularities (official enum values). No 2h/6h/8h/12h.
_TIMEFRAME_MAP = {
    '1m': '0', '3m': '7', '5m': '1', '15m': '2', '30m': '8',
    '1h': '3', '4h': '4', '1d': '5', '1w': '6', '1M': '9',
}

# Order `orderStatus` strings: unFinish unfilled, part partially filled,
# Finish filled, Cancel cancelled (also the loose "Cancel"/"cancelAll"
# spellings seen on socket feeds).
_ORDER_OPEN = 'unFinish'
_ORDER_PARTIAL = 'part'
_ORDER_FILLED = 'Finish'
_ORDER_CANCELLED = 'Cancel'
_ACTIVE_STATUSES = (_ORDER_OPEN, _ORDER_PARTIAL)
_TERMINAL_STATUSES = (_ORDER_FILLED, _ORDER_CANCELLED)

# Native position-direction field on orders/positions (PositionSide enum).
_DIRECTIONS = ('long', 'short')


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
    'contract_size_field': 'oneLotSize',  # base-asset units per contract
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
        # Vocabulary from _is_non_retryable(): rejections a retry loop can
        # never resolve (param validation 904, missing order/position
        # 9012/9020, margin-mode conflicts, balance/size/risk limits).
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'param': (INVALID_ORDER, TRADE_ERROR),
        'invalid': (INVALID_ORDER, TRADE_ERROR),
        'exceed': (INVALID_SIZE, TRADE_ERROR),
        'risk': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'maximum': (INVALID_SIZE, TRADE_ERROR),
        'does not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'cannot be empty': (INVALID_ORDER, TRADE_ERROR),
        'must be': (INVALID_ORDER, TRADE_ERROR),
        'not supported': (NOT_SUPPORTED, TRADE_ERROR),
        'not allowed': (OPERATION_FAILED, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'precision': (INVALID_SIZE, TRADE_ERROR),
        # 9050 "The margin mode cannot be changed for existing orders" and
        # 9081 "New opening cannot adjust leverage multiples" — both also
        # CANCEL the order, so they must never be retried.
        'cannot be changed': (ORDER_CLOSED, CANCEL_ERROR),
        'cannot adjust': (ORDER_CLOSED, CANCEL_ERROR),
    },
}

class CoinwFutureSdk(Base):
    """CoinW USDT/USDC perpetual futures SDK.

    The wire format is CoinW-specific (``/v1/perpum...`` on the shared
    ``api.coinw.com`` host) and — unlike most exchanges — **closing a
    position is NOT a reduce-flagged order**. The docs are explicit: placing
    an opposite-direction order on CoinW OPENS a new position instead of
    closing the old one, so every close goes through the dedicated
    ``DELETE /v1/perpum/positions`` endpoint keyed by the position id
    (``place_order(reduce=True)`` resolves that id internally).

    Sizing unit: ``quantity``/``closeNum`` are INTEGER CONTRACTS
    (``quantityUnit=1``). One contract is ``oneLotSize`` base units — bots
    sized in base units must divide by ``get_precision()[...]['oneLotSize']``
    first (see ``contractMultiplier`` in the precision map).

    Symbol format: callers pass the unified ``BTCUSDT``; the wire wants the
    base coin for USDT contracts (``BTC``) and the full pair for USDC
    contracts (``BTC_USDC``) — ``reformat_symbol`` bridges the two. Leverage
    is a per-ORDER parameter on this platform (no set-leverage endpoint);
    ``set_leverage`` stores the SDK-side value used by subsequent orders.

    Auth: HMAC-SHA256 with the ``sign``/``api_key``/``timestamp`` header
    scheme from the docs' *RESTful Private Interface* snippet. Response
    envelope is ``{"code":0,"data":...,"msg":""}`` — HTTP status is always
    200, so every caller branches on ``code``.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        # Accepted for credential-shape parity; CoinW signs with api_key +
        # secret only (no passphrase header).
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
        # Leverage is a per-order parameter on CoinW (no set-leverage
        # endpoint). Bots can fix a value via config['leverage'] or through
        # set_leverage() at runtime; place_order falls back to this.
        self.leverage = config.get('leverage')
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
        # No separate contract testnet host — the flag is forwarded anyway so
        # the constructor honours the repo-wide contract (no-op there).
        self.session_unauth = CoinWFutureApi(
            "", "", "", self.timeout, scraping=self.scraping,
            save_header=self.save_header, testnet=self.testnet,
        )
        self.session_auth = CoinWFutureApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet,
        )
        if self.create_symbol_details:
            self.load_symbols()
        # Long and short legs coexist per symbol (docs: hedging supported) —
        # positions are keyed by direction, never netted.
        self.is_hedge_mode = True

    # ── Infra ────────────────────────────────────────────────────────────────

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        return json.get('code') == 0

    def reformat_symbol(self, symbol):
        """BTCUSDT -> BTC, BTCUSDC -> BTC_USDC (docs: USDT contracts pass the
        base coin only; USDC contracts pass the full trading pair). Parameter
        is case-insensitive; anything already native passes through."""
        if not symbol:
            return symbol
        s = re.sub(r'[^A-Za-z0-9]', '', str(symbol)).upper()
        if s.endswith('USDT'):
            return s[:-4]
        if s.endswith('USDC'):
            return s[:-4] + '_USDC'
        return s

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    @staticmethod
    def _is_non_retryable(error) -> bool:
        """Best-effort classification of CoinW rejections that a retry loop
        can never resolve. The network sentinel ``{"error": ...}`` carries the
        message under the ``error`` KEY, which none of these patterns match,
        so transient transport failures keep retrying."""
        text = ''
        if isinstance(error, dict):
            text = str(error.get('msg') or error.get('message')
                       or error.get('error') or '')
        elif isinstance(error, (str, bytes)):
            text = str(error)
        text = text.lower()
        patterns = (
            'insufficient', 'not enough', 'param', 'invalid', 'exceed',
            'risk', 'minimum', 'maximum', 'not exist', 'not found',
            'does not exist', 'cannot be empty', 'must be', 'not supported',
            'not allowed', 'no position', 'precision',
            # 9050 "The margin mode cannot be changed for existing orders"
            # 9081 "New opening cannot adjust leverage multiples" — both also
            # CANCEL the order, so they must never be retried.
            'cannot be changed', 'cannot adjust',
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
#         elif func in ('place_order', 'cancel_order', 'cancel_orders',
#                       'modify_order', 'set_leverage'):
#             # Param validation (904), missing order/position (9012/9020),
#             # margin-mode conflict (9050), balance/size/risk rejections —
#             # retrying these in a tight loop just spins the same rejection.
#             if self._is_non_retryable(error):
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    @staticmethod
    def _order_status(order):
        if not isinstance(order, dict):
            return None
        return order.get('orderStatus')

    @staticmethod
    def _order_id(response):
        """Order id out of a place/close/modify response or an order row.

        place/close:   data.value
        modify (PUT):  data.editId   (the NEW id — amend mints a fresh order)
        order row:     id
        """
        if isinstance(response, dict):
            data = response.get('data')
            if isinstance(data, dict):
                return data.get('value') or data.get('editId')
            if data is not None:
                return data
            if response.get('id') is not None:
                return response.get('id')
        return None

    def order_normalize(self, raw):
        """Normalize a CoinW order response to the unified dict.

        Input:  place/close ack {code, data:{value, ts}} or an order row
                {id, orderStatus, avgPrice, ...}.
        Output: {orderId, avgPrice, status} or None if not an order payload.
        """
        if not isinstance(raw, dict):
            return None
        order_id = self._order_id(raw)
        if order_id is None:
            return None
        avg_price = raw.get('avgPrice')
        if avg_price is None and isinstance(raw.get('data'), dict):
            avg_price = raw['data'].get('avgPrice')
        return {
            "orderId": order_id,
            "avgPrice": avg_price,
            "status": raw.get('orderStatus') or raw.get('status'),
        }

    # ── Market data ───────────────────────────────────────────────────────────

    def get_price(self, symbol, is_ask=True, delay=-1):
        bid, ask = self.get_bid_ask(symbol, delay)
        if not bid or not ask:
            return 0
        return ask if is_ask else bid

    def get_bid_ask(self, symbol, delay=-1):
        """(bid, ask) from the top of the contract order book.

        There is no book-ticker feed and the 24h ticker carries no bid/ask, so
        the depth endpoint is the cheapest source of the best quote. The
        endpoint takes no limit (fixed 20 levels per side); level ``m`` is the
        base-currency quantity per the docs.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if not bid or not ask or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            response = self.session_unauth.get_depth(
                {'base': self.reformat_symbol(symbol)})
            if not self.is_success(response) \
                    or not isinstance(response.get('data'), dict):
                raise Exception(response)
            data = response['data']
            asks, bids = data.get('asks') or [], data.get('bids') or []
            if not asks or not bids:
                raise Exception(response)
            ask = float(asks[0]['p'])
            bid = float(bids[0]['p'])
            if bid >= ask:
                # Locked/crossed book — refuse to quote a tradable price.
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol, {"bid": bid, "ask": ask}, 30,
            )
            return bid, ask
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
            # The depth endpoint takes no limit — the docs promise a fixed 20
            # levels per side, so `limit` is applied by the normalize layer.
            response = self.session_unauth.get_depth(
                {'base': self.reformat_symbol(symbol)})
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
        # Depth rows are dicts {p: price, m: qty} under data.asks / data.bids
        # — no extra envelope. `m` is the base-currency quantity (docs) and
        # the book is a fixed 20 levels per side, so limit is applied here.
        try:
            response = self.session_unauth.get_depth(
                {'base': self.reformat_symbol(symbol)})
            if not self.is_success(response) \
                    or not isinstance(response.get('data'), dict):
                return self.error_message
            data = response['data']
            raw_bids = data.get('bids') or []
            raw_asks = data.get('asks') or []
            bids = sorted([[float(e['p']), float(e['m'])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e['p']), float(e['m'])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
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
            response = self.session_unauth.get_trades(
                {'base': self.reformat_symbol(symbol)})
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
        """Normalize public trade dicts {createdDate, direction, id, piece,
        price, quantity} to the unified schema.

        ``direction`` ('long'/'short') is the **MAKER** side, not the taker's
        (live-verified: over 393 ETH prints the direction-vs-next-move
        association is NEGATIVE, chi2=13.12 / p~0.0003 — up-moves follow
        ``short`` prints and down-moves follow ``long`` prints, which is the
        maker-fill signature; a taker-side field would show the opposite).
        So ``long`` = the resting maker was the buyer -> ``is_buyer_maker``
        True, ``short`` = the maker sold -> False.

        The docs label this field only "Trade direction: long, short" and
        give no taker/maker hint — do not "fix" this to the taker reading
        without re-running the momentum test.
        """
        try:
            trades = self.get_market_trades(symbol, limit)
            rows = trades.get('data') if isinstance(trades, dict) else trades
            if not isinstance(rows, list):
                return []
            normalized = []
            for t in rows[:limit]:
                if not isinstance(t, dict):
                    continue
                try:
                    side = str(t.get('direction', '')).lower()
                    normalized.append({
                        'price': float(t.get('price', 0)),
                        'quantity': float(t.get('quantity', 0)),
                        'timestamp': int(t.get('createdDate', 0)),
                        'is_buyer_maker': side == 'long',
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Raw kline rows ``[ts_ms, open, high, low, close, volume]``.

        NOTE: the official docs' response table (futures-trading / Market
        Information / Get K-Line of an Instrument) labels index 1 "Highest
        price" and index 2 "Opening price" — that table is WRONG and the C#
        reference client copies it. Live wire data is open-then-high, proved
        two ways: (1) under the doc order every sampled candle violates OHLC
        bounds (close > high, open > high) — 6/6 monthly, 6/6 weekly, 6/6
        daily — while this order violates 0/6; (2) candle close matches the
        last print on the public trade tape. Do not "correct" this back to
        the documented order.
        """
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe)
            if native_tf is None:
                raise Exception(f"Unsupported timeframe: {timeframe}")
            params = {
                'currencyCode': self.reformat_symbol(symbol),
                'granularity': native_tf,
                'limit': min(int(limit), 1500),
                'klineType': '1',
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['sinceStr'] = start_ms
            if end_ms:
                params['sinceEndStr'] = end_ms
            response = self.session_unauth.get_klines(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """Normalized OHLCV: raw candles ``[ts_ms, open, high, low, close,
        volume]`` remapped to ``[ts_ms, o, h, l, c, v, 0, 0]`` ascending.
        The platform provides no quote volume or trade count (both 0)."""
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe)
            if native_tf is None:
                return self.error_message
            params = {
                'currencyCode': self.reformat_symbol(symbol),
                'granularity': native_tf,
                'limit': min(int(limit), 1500),
                'klineType': '1',
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['sinceStr'] = start_ms
            if end_ms:
                params['sinceEndStr'] = end_ms
            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message
            normalized = []
            for candle in response.get('data') or []:
                try:
                    normalized.append([
                        int(candle[0]),
                        float(candle[1]),  # open
                        float(candle[2]),  # high
                        float(candle[3]),  # low
                        float(candle[4]),  # close
                        float(candle[5]),  # volume
                        0.0,               # quote volume not provided
                        0,                 # trade count not provided
                    ])
                except (IndexError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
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
                    "", response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """24h tickers in the unified schema.

        The CoinW ticker feed has no bid/ask, no open price, and its
        ``total_volume`` is the LAST TRADE's quantity (live-verified: 0.004
        for BTC while the 1d candle closes at ~25k-47k), so the 24h move is
        derived from last + ``rise_fall_rate`` (a RATIO, -0.0169 for -1.69%)
        and volume/bid/ask stay 0 (strategy code treats 0 as "not available").
        """
        try:
            raw = self.get_tickers(delay)
            if not self.is_success(raw):
                return []
            records = raw.get('data') or []
            if not isinstance(records, list):
                return []
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('name',),
                    last_keys=('last_price',),
                    high_keys=('high',),
                    low_keys=('low',),
                    change_pct_keys=('rise_fall_rate',),
                    ts_keys=('ts',),
                )
                if not rec:
                    continue
                try:
                    last = float(rec.get('lastPrice') or 0)
                    rate = float(r.get('rise_fall_rate', 0) or 0)
                    rec['priceChangePercent'] = rate * 100
                    if last and rate != -1:
                        open_price = last / (1 + rate)
                        rec['openPrice'] = open_price
                        rec['priceChange'] = last - open_price
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
                normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        # /v1/perpum/instruments — full contract metadata AND live stats.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_symbols({})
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
        """Contract precision map. Keys are the UNIFIED symbol form (BTCUSDT).

        ``symbol=None`` returns every contract; a single symbol (BTCUSDT,
        btc_usdt or the native form) returns just that entry, falling back to
        the cached PRECISIONS record when the contract list has no match.
        Unknown -> {}. ``delay`` is the freshness window for the contract list.

        ``qtyPrecision`` is always 0 — sizes are integer CONTRACTS
        (``quantityUnit=1``); ``oneLotSize`` (``contractMultiplier``) is the
        base-units-per-contract conversion for base-unit callers. The API
        exposes no minimum-notional field, so ``mintradeUSDT`` is derived:
        minSize(contracts) x oneLotSize x last price.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _unified(s):
            return str(s or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info, ticker):
            price_prec = int(info.get('pricePrecision', 0) or 0)
            one_lot = float(info.get('oneLotSize', 0) or 0)
            min_size_c = float(info.get('minSize', 1) or 1)
            max_c = float(info.get('maxPosition', 0) or 0)
            price = 0.0
            if isinstance(ticker, dict):
                try:
                    price = float(ticker.get('last_price', 0) or 0)
                except (TypeError, ValueError):
                    price = 0.0
            return {
                'pricePrecision': price_prec,
                'qtyPrecision': 0,  # quantity is integer contracts
                'minStepPrice': common.format_decimal_price(price_prec),
                'minStepQty': 1,
                'sizeMultiplier': 1,
                'minQty': min_size_c,
                'maxtradingQty': max_c if max_c else None,
                'mintradeUSDT': round(min_size_c * one_lot * price, 8) if price else 0.0,
                'minLever': int(info.get('minLeverage', 1) or 1),
                'maxLever': int(info.get('maxLeverage', 1) or 1),
                'leverage': info.get('leverage') or [],
                'defaultLeverage': int(info.get('defaultLeverage', 0) or 0),
                # Base units per contract — bots sized in base units must
                # divide: contracts = base_size / oneLotSize.
                'contractMultiplier': one_lot,
                'oneLotSize': one_lot,
                'makerFee': info.get('makerFee'),
                'takerFee': info.get('takerFee'),
                'quote': info.get('quote', 'USDT'),
                'name': info.get('name'),
                'status': info.get('status'),
                'allowTradingAPI': info.get('status') == 'online',
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                base, quote = info.get('base'), info.get('quote')
                if not base:
                    continue
                key = _unified(f"{base}{quote}")
                if not key:
                    continue
                try:
                    yield key, info.get('name'), _process_symbol_info(
                        info, symbol_lookup.get(key, {}))
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']

        # Tickers only price the notionals — long TTL (9999) is fine.
        symbol_lookup = {}
        tickers = self.get_tickers(9999)
        if isinstance(tickers, dict) and self.is_success(tickers) \
                and isinstance(tickers.get('data'), list):
            symbol_lookup = {
                _unified(t.get('name')): t for t in tickers['data']
                if isinstance(t, dict) and t.get('name')
            }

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

    def get_funding_rate(self, symbol):
        """Current funding rate for one instrument (public endpoint). Returns
        the rate as a float; ``self.error_message`` on failure."""
        try:
            response = self.session_unauth.get_funding_rate(
                {'instrument': self.reformat_symbol(symbol)})
            if self.is_success(response) and isinstance(response.get('data'), dict):
                return float(response['data'].get('value', 0) or 0)
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Account & positions ───────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        # Single USDT settlement wallet: {availableUsdt, availableMargin,
        # alFreeze, alMargin, crossUnPnl, time, userId}.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(), self._user_key(),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_balances({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET,
                    self._cache_key(),
                    self._user_key(), response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        """(equity, available) from the futures settlement wallet.

        CoinW keeps a per-settlement-currency pool selected by the
        ``quote`` param (``usdt`` default, ``usdc`` optional) rather than one
        row per currency; ``availableUsdt`` carries the requested pool's
        balance whichever pool it is. USDT reads the cached wallet; USDC
        fetches uncached so the two pools never share a cache entry. Any
        other token reads as (0, 0).
        """
        try:
            quote = str(token).upper()
            if quote not in ('USDT', 'USDC'):
                return 0, 0
            if quote == 'USDC':
                # Separate pool — never served from the USDT wallet cache.
                response = self.session_auth.get_balances({'quote': 'usdc'})
            else:
                response = self.get_account_wallet(delay)
            if not isinstance(response, dict) or not self.is_success(response) \
                    or not isinstance(response.get('data'), dict):
                return 0, 0
            data = response['data']
            available = float(data.get('availableUsdt', 0) or 0)
            equity = (available
                      + float(data.get('alMargin', 0) or 0)
                      + float(data.get('alFreeze', 0) or 0))
            return equity, available
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        # GET /v1/perpum/positions — bare list of position rows across all
        # contracts: {id, instrument, direction, currentPiece, openPrice,
        # indexPrice, profitUnreal, leverage, positionModel, ...}.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION,
                self._cache_key(), self._user_key(),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = None
            for call in (
                    lambda: self.session_auth.get_positions({}),
                    lambda: self.session_auth.get_positions_all({})):
                response = call()
                if self.is_success(response) \
                        and isinstance(response.get('data'), list):
                    break
            if not (isinstance(response, dict)
                    and self.is_success(response)
                    and isinstance(response.get('data'), list)):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MY_POSITION,
                self._cache_key(),
                self._user_key(), response, 30,
            )
            return response
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema.

        ``size`` is integer CONTRACTS (``currentPiece``). Position rows carry
        NO ``quote`` field — the settlement currency is only implied by
        ``instrument`` (bare base coin ``BTC`` for USDT contracts,
        ``BTC_USDC`` for USDC) — so the unified symbol is rebuilt from
        ``base`` + the quote parsed off ``instrument``; using ``base`` alone
        would emit a bare ``BTC`` key. Margin mode is the int
        ``positionModel`` (0 isolated / 1 cross).
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = raw.get('data') if isinstance(raw, dict) else raw
            if not isinstance(records, list):
                return []
            out = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                r = dict(r)
                instrument = str(r.get('instrument') or '')
                base = str(r.get('base') or '')
                if '_' in instrument:
                    quote = instrument.rsplit('_', 1)[1]
                elif instrument:
                    quote = 'USDT'
                else:
                    quote = ''
                r['_symbol'] = (base or instrument.split('_')[0]).upper() + quote
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('_symbol', 'name', 'instrument'),
                        size_keys=('currentPiece', 'totalPiece'),
                        side_keys=('direction',),
                        side_map={'long': 'long', 'short': 'short'},
                        side_from_sign=False,
                        entry_keys=('openPrice',),
                        mark_keys=('indexPrice',),
                        pnl_keys=('profitUnreal',),
                        liq_keys=('liquidationPrice',),
                        margin_mode_keys=('positionModel',),
                        margin_mode_map={0: 'isolated', 1: 'cross',
                                         '0': 'isolated', '1': 'cross'},
                        leverage_keys=('leverage',),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── Orders ────────────────────────────────────────────────────────────────

    def _find_position(self, re_symbol, direction):
        """Best-effort position id for (instrument, direction). Returns None
        when no matching open position exists — the caller skips instead of
        raising (an already-closed position is nothing to close)."""
        for resp in (
                self.session_auth.get_positions({'instrument': re_symbol}),
                self.session_auth.get_positions_all({})):
            rows = resp.get('data') if isinstance(resp, dict) else None
            if isinstance(rows, list):
                for p in rows:
                    if isinstance(p, dict) \
                            and str(p.get('direction', '')).lower() == direction \
                            and p.get('id') is not None:
                        return p.get('id')
                # A valid list with no match means the second call can't
                # improve the answer — stop here instead of double-fetching.
                return None
        return None

    def place_order(self, symbol, size, price, side, reduce,
                    force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None):
        """Place (or close) a contract order. Returns the ack envelope
        ``{"code":0,"data":{"value":<orderId>,"ts":...},"msg":""}``.

        ``size`` is INTEGER CONTRACTS (base-units callers must divide by
        ``get_precision()[symbol]['oneLotSize']`` first). ``side`` is the
        buy/sell sense of the order — CoinW positions are hedge-mode, so a
        ``reduce=True`` call resolves the open position of the matching
        direction and closes it through the dedicated positions endpoint
        (opposite-direction orders OPEN a new position on this platform).
        ``force='post_only'`` → ``PostOnly``, ``'ioc'`` → ``IOC``, else GTC
        ``plan``; market orders use ``execute``.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            if clientOid is None:
                # thirdOrderId: Latin letters/digits/hyphen/underscore only,
                # max 50 chars.
                prefix = 'MARKET' if str(orderType).lower() == 'market' else 'LIMIT'
                clientOid = (prefix + re_symbol[:14]
                             + "{:0>2d}".format(datetime.now().hour)
                             + str(common.random_digits(10)))
            is_buy = str(side).lower() in ('buy', 'b', 'long')
            market = str(orderType).lower() == 'market'
            if reduce:
                direction = 'long' if not is_buy else 'short'
                position_id = self._find_position(re_symbol, direction)
                if position_id is None:
                    # No open position to reduce — nothing a retry can fix.
                    return self.skip_message
                body = {
                    'id': position_id,
                    'positionType': 'execute' if market else 'plan',
                    'closeNum': int(float(size)),
                }
                if not market:
                    body['orderPrice'] = common.float_to_str(price)
                response = self.session_auth.close_position(body)
                if self.is_success(response):
                    return response
                raise Exception(response)

            position_type = 'execute' if market else 'plan'
            # TIF overrides only make sense for limit orders — a market order
            # must go out as ``execute`` no matter what ``force`` says.
            if not market:
                f = str(force or '').lower()
                if f == 'post_only':
                    position_type = 'PostOnly'
                elif f == 'ioc':
                    position_type = 'IOC'
            body = {
                'instrument': re_symbol,
                'direction': 'long' if is_buy else 'short',
                'positionType': position_type,
                'quantity': common.float_to_str(float(size)),
                'leverage': int(self.leverage or 1),
                'quantityUnit': 1,  # contracts
                'positionModel': (1 if str(marginMode).lower()
                                  in ('cross', 'crossed') else 0),
                'thirdOrderId': clientOid,
            }
            if position_type in ('plan', 'PostOnly', 'IOC'):
                body['openPrice'] = common.float_to_str(price)
            response = self.session_auth.place_order(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Bare order row {id, orderStatus(unFinish/part/Finish/Cancel),
        direction, instrument, orderPrice, totalPiece, tradePiece, avgPrice,
        openId, ...}. Cancelled-without-fill orders are not returned by the
        open query, so a miss falls back to the 7-day history."""
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(str(orderId or clientOid)),
                )
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            if not orderId:
                # CoinW queries orders by exchange id only (no client-oid lookup).
                raise Exception("Null Id — CoinW futures orders are id-only")
            re_symbol = self.reformat_symbol(symbol)
            params = {'instrument': re_symbol, 'positionType': 'execute',
                      'sourceIds': str(orderId)}
            response = self.session_auth.get_order(params)
            if self.is_success(response) and isinstance(response.get('data'), list) \
                    and response['data']:
                order = response['data'][0]
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(str(orderId)), order, 300,
                )
                return order
            # Not on the open book — look through the 7-day history.
            history = self.session_auth.get_order_history(
                {'instrument': re_symbol, 'page': 1, 'pageSize': 100})
            if self.is_success(history):
                rows = (history.get('data') or {}).get('rows') or []
                for row in rows:
                    if isinstance(row, dict) \
                            and str(row.get('id')) == str(orderId):
                        self.redis_cache.save_data(
                            self.redis_cache.ORDER_DETAIL,
                            self._cache_key(),
                            self._user_key(str(orderId)), row, 300,
                        )
                        return row
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        # GET /v1/perpum/orders/open — envelope {code, data:{rows:[...]}}.
        # positionType 'plan' is requested; the platform's filter is loose and
        # may return more, never fewer (execute/market orders fill or cancel
        # almost instantly anyway).
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS,
                self._cache_key(), self._user_key(symbol),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instrument': self.reformat_symbol(symbol),
                      'positionType': 'plan', 'page': 1, 'pageSize': 500}
            response = self.session_auth.get_open_orders(params)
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
        if not orderId:
            return self.error_message
        try:
            response = self.session_auth.cancel_order({'id': str(orderId)})
            if self.is_success(response):
                return response
            # Already-filled / unknown order — routed to skip_message by
            # _default_handle_error (code 9012 "Position not found.").
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel open orders for one symbol.

        With ``orderId`` (or a list), cancels just those ids via the batch
        endpoint. Without one, fetches the open book (both plan and execute,
        since the positionType filter is loose) and batch-cancels them all.
        """
        try:
            if orderId:
                ids = (list(orderId) if isinstance(orderId, (list, tuple, set))
                       else [orderId])
            elif clientOid:
                # No client-oid cancel path on the wire.
                raise Exception(
                    "clientOid unsupported — CoinW cancels by order id")
            else:
                re_symbol = self.reformat_symbol(symbol)
                ids = []
                for pt in ('plan', 'execute'):
                    resp = self.session_auth.get_open_orders(
                        {'instrument': re_symbol, 'positionType': pt,
                         'page': 1, 'pageSize': 500})
                    if self.is_success(resp):
                        rows = (resp.get('data') or {}).get('rows') or []
                        ids.extend(str(r['id']) for r in rows
                                   if isinstance(r, dict) and r.get('id') is not None)
                ids = list(dict.fromkeys(ids))
            if not ids:
                return {'code': 0, 'data': None, 'msg': 'no open orders'}
            results = []
            # docs: "The list cannot contain more than 20 order IDs."
            for i in range(0, len(ids), 20):
                results.append(self.session_auth.cancel_orders(
                    {'sourceIds': ids[i:i + 20]}))
            last = results[-1]
            if self.is_success(last):
                return last
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbols=None):
        """Account-wide cancel — BEST EFFORT.

        CoinW has neither a global cancel-all nor an all-symbol open-orders
        endpoint (GET /v1/perpum/orders/open requires an instrument). Without
        an explicit ``symbols`` list, candidate instruments are derived from
        open positions plus the recent deals record; resting orders on an
        instrument in neither set would be missed.
        """
        try:
            if symbols is None:
                candidates = set()
                for resp in (self.session_auth.get_positions({}),
                             self.session_auth.get_positions_all({})):
                    rows = resp.get('data') if isinstance(resp, dict) else None
                    if isinstance(rows, list):
                        for p in rows:
                            if isinstance(p, dict) and p.get('instrument'):
                                candidates.add(str(p['instrument']))
                deals = self.session_auth.get_transactions(
                    {'page': 1, 'pageSize': 50})
                if self.is_success(deals):
                    rows = (deals.get('data') or {}).get('rows') or []
                    for d in rows:
                        if isinstance(d, dict) and d.get('instrument'):
                            candidates.add(str(d['instrument']))
            else:
                candidates = {self.reformat_symbol(s) for s in symbols}
            results = []
            for inst in sorted(candidates):
                results.append(self.cancel_orders(inst))
            return results
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """CoinW has no leverage-setting endpoint — leverage is a per-ORDER
        parameter (placing an order with a different leverage for an
        instrument that already has orders is rejected, code 9050). Storing it
        SDK-side makes subsequent ``place_order`` calls carry the configured
        value; the return is a synthetic success so strategy code that calls
        ``set_leverage`` before trading keeps working."""
        try:
            self.leverage = int(leverage)
            return {'code': 0, 'msg': f'leverage applied per order: {self.leverage}',
                    'data': None}
        except (TypeError, ValueError):
            return self.error_message

    def modify_order(self, symbol, newPrice, newSize,
                     orderId=None, clientOid=None, newClientOid=None):
        """Native amend — PUT /v1/perpum/order with the full order body.

        The docs mark ``id`` (order id) as MANDATORY alongside instrument /
        direction / quantityUnit / quantity / positionModel / positionType —
        the C# reference client omits it, which is why this SDK sends it
        explicitly. Those extra fields (direction, leverage, quantityUnit,
        positionModel) are not in the amend signature, so the original order
        is fetched to recover them.

        DANGEROUS side effect (documented): if the amend fails on insufficient
        contract size, a leverage change (9081) or a margin-mode change
        (9050), CoinW **CANCELS the order** rather than leaving it resting.
        The fill loops treat that cancel by re-placing, so a persistently
        invalid amend would place a new order each pass.

        Returns the amend envelope whose ``data.editId`` is the NEW order id —
        the fill loops below swap it over so polling keeps tracking the live
        order. ``self.skip_message`` if the original is already gone.
        """
        try:
            if orderId is None:
                raise Exception("Null Id — CoinW amends by order id")
            original = self.get_order(symbol, orderId, delay=0)
            if not isinstance(original, dict):
                raise Exception(f"order {orderId} not found: {original}")
            quantity = newSize if newSize else (
                original.get('totalPiece') or original.get('quantity'))
            price = newPrice if newPrice is not None else original.get('orderPrice')
            position_type = original.get('posType') or original.get('originalType') or 'plan'
            if isinstance(position_type, int):
                position_type = 'execute' if position_type == 2 else 'plan'
            try:
                amend_id = int(orderId)
            except (TypeError, ValueError):
                amend_id = orderId
            body = {
                'id': amend_id,
                'instrument': original.get('instrument') or self.reformat_symbol(symbol),
                'direction': original.get('direction'),
                'positionType': ('execute' if str(position_type).lower() == 'execute'
                                 else 'plan'),
                'quantity': common.float_to_str(float(quantity)),
                'leverage': int(original.get('leverage') or self.leverage or 1),
                'quantityUnit': int(original.get('quantityUnit')
                                    if original.get('quantityUnit') is not None else 1),
                'positionModel': int(original.get('positionModel')
                                     if original.get('positionModel') is not None else 1),
            }
            if price not in (None, 0):
                body['openPrice'] = common.float_to_str(price)
            if newClientOid:
                body['thirdOrderId'] = newClientOid
            response = self.session_auth.amend_order(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid, delay=0)
            status = self._order_status(order)
            if status in _TERMINAL_STATUSES:
                break
            cancel_status = self.cancel_order(symbol, orderid)
            if cancel_status == self.skip_message:
                break  # already filled/cancelled — nothing to do
            if cancel_status != self.error_message:
                # The cancel ack is not terminal by itself — keep polling
                # until the order leaves the book.
                cancel_status = self.error_message
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY',
                           orders_id=[], skip_price=0, all_order={}):
        """Cancel open orders on one side of one symbol.

        ``side`` is the ORDER side ('BUY'/'SELL'). CoinW open orders carry no
        literal side — it is derived from the pair of fields (direction,
        status): an order that opens a long or closes a short is a BUY, the
        mirror is a SELL; the reduce flag maps to ``status == 'close'``.
        Matching ids go out through the batch-cancel endpoint in chunks of 50.
        """
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            rows = ((all_order.get('data') or {}).get('rows')
                    if isinstance(all_order, dict) else [])
            want_buy = str(side).upper() == 'BUY'
            for order in rows:
                if not isinstance(order, dict):
                    continue
                direction = str(order.get('direction', '')).lower()
                status = str(order.get('status', '')).lower()  # 'open'|'close'
                order_is_buy = ((direction == 'long' and status == 'open')
                                or (direction == 'short' and status == 'close'))
                order_reduce = status == 'close'
                if order_is_buy != want_buy:
                    continue
                if order_reduce != reduce:
                    continue
                if float(order.get('orderPrice', 0) or 0) == skip_price:
                    continue
                oid = order.get('id')
                if oid is not None:
                    orders_id.append(oid)
        if orders_id != []:
            # docs: "The list cannot contain more than 20 order IDs."
            for i in range(0, len(orders_id), 20):
                self.session_auth.cancel_orders(
                    {'sourceIds': orders_id[i:i + 20]})
            sleep(1)
        return skipNewOrder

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
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            status = self._order_status(orderStatus)
            if status in _ACTIVE_STATUSES:
                break
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        # reduce=True routes place_order through the positions close endpoint,
        # which returns a new order id that the loop below polls.
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, self._order_id(placeOrder))
            status = self._order_status(orderStatus)
            if status in _ACTIVE_STATUSES:
                break
            elif status == _CANCELLED_STATUS:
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
            orderStatus = self.get_order(symbol, self._order_id(placeOrder), delay=0)
            status = self._order_status(orderStatus)
            if status == _ORDER_FILLED:
                return orderStatus
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                continue
            elif status is None:
                continue
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.05)
                continue
            if float(tempPrice) != float(orderStatus.get('orderPrice', 0) or 0):
                replaceOrder = self.modify_order(
                    symbol,
                    common.float_to_str(tempPrice),
                    common.float_to_str(qty),
                    self._order_id(placeOrder),
                    None,
                )
                if replaceOrder == self.skip_message:
                    return orderStatus
                # Native amend mints a NEW order id — track it.
                new_id = self._order_id(replaceOrder)
                if new_id is not None:
                    placeOrder = replaceOrder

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
            orderStatus = self.get_order(symbol, self._order_id(placeOrder), delay=0)
            status = self._order_status(orderStatus)
            if status == _ORDER_FILLED:
                break
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                continue
            elif status is None:
                continue
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.4)
                continue
            if float(tempPrice) != float(orderStatus.get('orderPrice', 0) or 0):
                replaceOrder = self.modify_order(
                    symbol,
                    common.float_to_str(tempPrice),
                    common.float_to_str(qty),
                    self._order_id(placeOrder),
                    None,
                )
                if replaceOrder == self.skip_message:
                    return orderStatus
                new_id = self._order_id(replaceOrder)
                if new_id is not None:
                    placeOrder = replaceOrder
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Recent user trades (3-day window) — per-fill records with realized
        PnL (``netProfit``).

        Envelope ``data``: {rows: [{instrument, direction, openPrice,
        closePrice, netProfit, fee, feeRate, fundingFee, orderId, openId,
        createdDate, ...}], total, ...}. ``instrument`` is MANDATORY on this
        endpoint, so a ``symbol=None`` call has nothing valid to send and
        returns the error sentinel; ``startTime``/``endTime`` are accepted
        for signature parity and ignored server-side (the endpoint is a
        3-day window with paging only).
        """
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION,
                self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'page': 1, 'pageSize': min(int(limit), 100)}
            if symbol:
                params['instrument'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_transactions(params)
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

CoinwFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
