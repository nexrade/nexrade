"""Blofin perpetual-futures SDK (OKX-lineage venue).

Blofin (``https://www.blofin.com``) is an OKX-lineage derivatives venue: REST
at ``https://openapi.blofin.com/api/v1/...`` with ``ACCESS-*`` HMAC-SHA256
headers, the ``{"code":"0","msg","data":[...]}`` envelope (code is a STRING),
and OKX-shaped market data.  ``blofin`` exchange is the reference
implementation; the shapes below were cross-checked live.

Things that bite, all verified against the live API and :

* **Symbols are quote-currency perps, no ``-SWAP`` suffix**: ``BTC-USDT`` and
  ``BTC-USDC`` both exist (USDC-margined is a first-class market, not a
  synonym). Callers pass ``BTCUSDT``; :meth:`reformat_symbol` inserts the dash
  before the ``USDT``/``USDC`` tail. ``BTCUSDC`` works the same way.
* **``size`` is CONTRACTS, not coins** — one contract is ``contractValue``
  base units (``0.0001`` BTC for ``BTC-USDT``). ``lotSize`` is the qty step
  (1 for almost all contracts) and ``minSize`` the minimum order in contracts;
  there is no decimal-enable flag.
* **Market data is the OKX shape**: candles are 9-field arrays
  ``[ts_ms, o, h, l, c, vol(contracts), volCcy(base), volCcyQuote(quote),
  state]`` returned DESCENDING (must sort); books nest in ``data[0]`` as
  ``asks``/``bids`` lists of ``[price, amount, liquidated, openOrders]``;
  trades carry ``side`` (``buy``/``sell``) and millisecond ``ts``; tickers
  report ``vol24h`` in CONTRACTS and ``volCurrency24h`` in base units.
* **Order state**: ``live``/``partially_filled`` (working), ``filled``
  (done), ``canceled``/``order_failed`` (gone). OrderType is
  ``limit``/``market``/``trigger``; post-only is a ``type`` field.
* **Positions** live in ``GET /account/positions``: ``positions`` is a signed
  count when ``positionSide`` is ``net`` (positive = long), and an unsigned
  count with ``positionSide`` ``long``/``short`` under hedged mode. Leverage
  is set per ``(instId, marginMode)``.
* **No native cancel-all route**: :meth:`cancel_all_orders` and
  :meth:`cancel_orders` fetch the pending list and batch-cancel.

There is a demo-trading tenant (``demo-trading-openapi.blofin.com``) selected
by ``testnet=True``.
"""

import math
import os
import sys

import requests
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep
from typing import Any, Dict
from datetime import datetime
import re
import random

from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.blofin import BlofinFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> Blofin candle ``bar`` (OKX-style: capital H/D).
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '2h': '2H', '4h': '4H', '6h': '6H', '12h': '12H',
    '1d': '1D', '1w': '1W', '1M': '1M',
}

# OKX-lineage order states (raw).
_OPEN_STATES = ('live', 'partially_filled')
_DONE_STATES = ('filled', 'effective')
_GONE_STATES = ('canceled', 'order_failed')

# force -> Blofin ``type`` (post-only) / ``orderType`` passthrough.
_TIF_MAP = {
    'post_only': 'post_only',
    'gtc': 'gtc',
    'ioc': 'ioc',
    'fok': 'fok',
}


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
    'contract_size_field': 'contractValue',  # base-asset units per contract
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
        '401': (AUTHENTICATION, TRADE_ERROR),
        'api voilates user configuration': (OPERATION_FAILED, TRADE_ERROR),
        'bad request': (OPERATION_FAILED, TRADE_ERROR),
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient available balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid parameter': (OPERATION_FAILED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'order canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'order does not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order does not exist or has been executed': (OPERATION_FAILED, TRADE_ERROR),
        'position not exist': (POSITION_NOT_FOUND, TRADE_ERROR),
        'reduceonly': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'unauthorized': (AUTHENTICATION, TRADE_ERROR),
    },
}

class BlofinFutureSdk(Base):
    """Blofin USDT/USDC-margined perpetual futures.

    Config keys follow the repo-wide futures convention. Blofin authenticates
    with ``api_key`` + ``secret`` + ``passphrase`` (all three required for
    private endpoints), and ``testnet`` selects the demo-trading tenant.
    Hedge mode is supported via ``is_hedge_mode`` / ``positionSide``.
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
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = BlofinFutureApi(
            "", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = BlofinFutureApi(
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
        """Canonical ``BTCUSDT`` -> Blofin native ``BTC-USDT``.

        Blofin perps are quote-currency perps: ``BTC-USDT``, ``BTC-USDC`` and
        ``BTC-USD`` all exist. The dash goes before the quote tail; already
        native input is returned upper-cased.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('_', '').replace('/', '')
        if '-' in s:
            return s
        return re.sub(r'(USDT|USDC|USD)$', r'-\1', s)

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        """Blofin envelope `{"code": "0", "msg": "success", "data": [...]}`.

        ``code`` is a STRING on the wire and never a bare boolean/envelope;
        errors carry a non-zero code (e.g. 401 Unauthorized, 152002 Parameter
        error) with HTTP 200.
        """
        if isinstance(response, list):
            return len(response) > 0
        if not isinstance(response, dict):
            return False
        if str(response.get('code', '')) != '0':
            return False
        return 'data' in response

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
#         if any(k in err_str for k in (
#             'insufficient balance', 'position not exist', 'order does not exist',
#             'order does not exist or has been executed', 'order canceled',
#             'bad request', 'invalid parameter', '401', 'unauthorized',
#             'insufficient available balance', 'api voilates user configuration',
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
#             if any(k in err_str for k in (
#                 'insufficient', 'balance', 'minimum', 'reduceonly', 'position not exist',
#             )):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if 'order does not exist' in err_str or 'canceled' in err_str:
#                 return self.skip_message
#
#         if self.debug is False:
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instId': re_symbol, 'size': 5})
            if self.is_success(response):
                data = response.get('data') or []
                if not data:
                    return 0
                asks = data[0].get('asks') or []
                bids = data[0].get('bids') or []
                if not asks or not bids:
                    return 0
                # OKX-lineage books: asks DESC, bids ASC, so best ASK is the
                # LAST ask and best BID is the FIRST bid.
                ask = float(asks[-1][0])
                bid = float(bids[0][0])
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
                return val['bid'], val['ask']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instId': re_symbol, 'size': 5})
            if self.is_success(response):
                data = response.get('data') or []
                if not data:
                    return 0, 0
                asks = data[0].get('asks') or []
                bids = data[0].get('bids') or []
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[-1][0])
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

    def get_orderbook(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instId': re_symbol, 'size': min(int(limit) or 100, 100)})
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instId': re_symbol, 'size': min(int(limit) or 20, 100)})
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') or []
            if not data:
                return self.error_message
            asks = data[0].get('asks') or []
            bids = data[0].get('bids') or []
            # Sort defensively: bids DESC (best first), asks ASC.
            bids = sorted([[float(e[0]), float(e[1])] for e in bids],
                          key=lambda x: x[0], reverse=True)[:limit]
            asks = sorted([[float(e[0]), float(e[1])] for e in asks],
                          key=lambda x: x[0])[:limit]
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_trades(
                {'instId': re_symbol, 'limit': min(int(limit) or 100, 500)})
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
            trades = response.get('data') if self.is_success(response) else []
            if not isinstance(trades, list):
                return []
            normalized = []
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    side = str(t.get('side') or '').lower()
                    normalized.append({
                        'price': float(t.get('price') or 0),
                        'quantity': float(t.get('size') or 0),
                        'timestamp': int(t.get('ts') or 0),
                        # taker side: buyer was the maker when the taker SOLD
                        'is_buyer_maker': side == 'sell',
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        """Raw 9-field candles (DESCENDING — normalize sorts)."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'bar': _TIMEFRAME_MAP[timeframe]}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['after'] = int(start_ms)
            if end_ms:
                params['before'] = int(end_ms)
            if not start_ms:
                params['limit'] = min(int(limit) or 100, 300)
            response = self.session_unauth.get_candles(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field ``[ts_ms, o, h, l, c, base_vol, quote_vol, trades]`` ASC."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'bar': _TIMEFRAME_MAP[timeframe]}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['after'] = int(start_ms)
            if end_ms:
                params['before'] = int(end_ms)
            if not start_ms:
                params['limit'] = min(int(limit) or 200, 300)
            response = self.session_unauth.get_candles(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data') or []
            normalized = []
            for c in candles:
                if not isinstance(c, list) or len(c) < 7:
                    continue
                try:
                    normalized.append([
                        int(c[0]),
                        float(c[1]),
                        float(c[2]),
                        float(c[3]),
                        float(c[4]),
                        float(c[6]),   # base volume (volCcy)
                        float(c[7]) if len(c) > 7 else 0.0,  # quote volume
                        0,
                    ])
                except (ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_tickers({'instType': 'SWAP'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All SWAP tickers in the unified schema.

        ``vol24h`` is CONTRACTS; ``volCurrency24h`` is the BASE volume; the
        quote volume is derived as ``last * base_volume`` when the feed offers
        no quote figure (it does not).

        Include funding_rate and next_funding_time (epoch ms) only when the
        same native contract has a finite rate and an upcoming settlement.
        """
        try:
            def _funding():
                try:
                    response = self.session_unauth.get_funding_rate({})
                    if not self.is_success(response):
                        return {}
                    return {q['instId']: q for q in response.get('data') or []
                            if isinstance(q, dict) and isinstance(q.get('instId'), str)
                            and q['instId']}
                except Exception:
                    # Keep the book available if the supplementary feed fails.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = raw.get('data') if self.is_success(raw) else []
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('instId',),
                    last_keys=('last',),
                    bid_keys=('bidPrice',),
                    ask_keys=('askPrice',),
                    open_keys=('open24h',),
                    high_keys=('high24h',),
                    low_keys=('low24h',),
                    vol_keys=('volCurrency24h', 'vol24h'),
                    quote_vol_keys=('volCcyQuote',),
                    ts_keys=('ts',),
                )
                if rec and not rec['quoteVolume']:
                    try:
                        rec['quoteVolume'] = round(rec['lastPrice'] * rec['volume'], 8)
                    except (TypeError, ValueError):
                        pass
                if not rec:
                    continue
                normalized.append(rec)
                native = r.get('instId')
                quote = funding.get(native) if isinstance(native, str) else None
                if not quote:
                    continue
                payment = self._next_funding_ms(quote.get('fundingTime'))
                rate = quote.get('fundingRate')
                if not payment or isinstance(rate, bool):
                    continue
                try:
                    rate = float(rate)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(rate):
                    continue
                rec.update(funding_rate=rate, next_funding_time=payment)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_instruments({'instType': 'SWAP'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map, canonical struct (MEXC template).

        Keys are UNIFIED symbols (``BTCUSDT``); sizing is in CONTRACTS, with
        ``sizeMultiplier`` = base units per contract-lot
        (``contractValue * lotSize``) so callers can convert coin qty -> lots.
        Only ``state == 'live'`` contracts are emitted.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(info):
            tick_sz = str(info.get('tickSize') or '0')
            lot_sz = str(info.get('lotSize') or '0')
            min_sz = str(info.get('minSize') or '0')
            ct_val = str(info.get('contractValue') or '0')
            max_mkt_sz = str(info.get('maxMarketSize') or '0')
            try:
                price_precision = common.get_precision_float(float(tick_sz)) if float(tick_sz) > 0 else 0
            except Exception:
                price_precision = 0
            try:
                qty_precision = common.get_precision_float(float(lot_sz)) if float(lot_sz) > 0 else 0
            except Exception:
                qty_precision = 0
            return {
                'instId': info.get('instId') or '',
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': float(tick_sz) if tick_sz else 0,
                'minStepQty': float(lot_sz) if lot_sz else 0,
                'sizeMultiplier': float(ct_val) * float(lot_sz)
                if ct_val and lot_sz and float(ct_val) > 0 and float(lot_sz) > 0 else 0,
                'mintradeUSDT': float(ct_val or 0) * float(min_sz or 0),
                'minLever': 1,
                'maxLever': int(float(info.get('maxLeverage') or 1)),
                'maxtradingQty': float(max_mkt_sz) if max_mkt_sz and max_mkt_sz != '0' else None,
                'contractValue': float(ct_val) if ct_val else 0,
                'minSize': float(min_sz) if min_sz else 0,
                'lotSize': float(lot_sz) if lot_sz else 0,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('state') and info['state'] != 'live':
                    continue
                native = info.get('instId') or ''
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
        items = symbol_details.get('data') or []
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
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_funding_rate({'instId': re_symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('data') or []
            if not data:
                return self.error_message
            item = data[0]
            return {
                'funding_rate': float(item.get('fundingRate') or 0),
                'next_funding_time': self._next_funding_ms(item.get('fundingTime')),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            # /account/balance is the futures (swap) account balance.
            response = self.session_auth.get_account_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USDT', delay=-1):
        """Return (available, total) for ``coin`` from account/balance.

         swap fetch_balance parses this endpoint as a list of
        ``{currency, balance, available, frozen}``; ``balance`` is the total.
        """
        try:
            wallet = self.get_account_wallet(delay)
            if not self.is_success(wallet):
                return 0, 0
            data = wallet.get('data') or []
            for item in data:
                if item.get('currency') == coin:
                    total = float(item.get('balance') or item.get('total') or 0)
                    avail = float(item.get('available') or 0)
                    return avail, total
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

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
                    self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(),
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Positions in the unified nexrade schema.

        ``positions`` is a signed contract count under ``positionSide: net``
        (positive = long); under hedged mode ``positionSide`` is
        ``long``/``short`` and the count is unsigned.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = raw.get('data') or []
            out = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instId',),
                        size_keys=('positions',),
                        side_from_sign=False,
                        side_keys=('positionSide',),
                        side_map={'net': 'long', 'long': 'long', 'short': 'short'},
                        entry_keys=('averagePrice',),
                        mark_keys=('markPrice',),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealizedPnl',),
                        liq_keys=('liquidationPrice',),
                        margin_mode_keys=('marginMode',),
                        ts_keys=('updateTime', 'createTime'),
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
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'limit': min(int(limit) or 10, 100)}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_auth.get_positions_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'instId': re_symbol,
                'leverage': str(int(leverage)),
                'marginMode': marginMode,
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None,
                    is_hedge=None):
        """Place an order (contracts).

        ``size`` is a CONTRACT count (see ``get_precision`` / ``sizeMultiplier``
        to convert base units). Post-only is Blofin's ``type`` field; hedged
        mode needs ``positionSide``; ``reduceOnly`` is forwarded explicitly.
        """
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            re_symbol = self.reformat_symbol(symbol)
            if clientOid is None:
                prefix = 'MARKET' if str(orderType).lower() == 'market' else 'LIMIT'
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) \
                    + str(common.random_digits(10))
            ord_type = 'market' if str(orderType).lower() == 'market' else 'limit'

            params = {
                'instId': re_symbol,
                'side': str(side).lower(),
                'orderType': ord_type,
                'size': common.float_to_str(size),
                'marginMode': marginMode,
                'clientOrderId': clientOid,
                'brokerId': 'ec6dd3a7dd982d0b',
            }
            if ord_type == 'limit':
                params['price'] = common.float_to_str(price)
            if force == 'post_only':
                params['type'] = 'post_only'
            if hedged:
                params['positionSide'] = 'long' if str(side).lower() == 'buy' else 'short'
            if reduce:
                params['reduceOnly'] = 'true'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if any(k in str(e).lower() for k in (
                'insufficient balance', 'position size is zero', 'no position opened',
                'order does not exist',
            )):
                return self.skip_message
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol}
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['clientOrderId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(oid), response, 300)
                return response
            raise Exception(response)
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_auth.get_pending_orders(
                {'instId': re_symbol, 'limit': 100})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            if orderId:
                params = {'instId': re_symbol, 'orderId': str(orderId)}
            elif clientOid:
                params = {'instId': re_symbol, 'clientOrderId': str(clientOid)}
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by id, or batch-cancel the pending list of symbol."""
        try:
            if orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            re_symbol = self.reformat_symbol(symbol)
            pending = self.get_pending_orders(symbol)
            if not self.is_success(pending):
                return self.error_message
            order_ids = [o.get('orderId') for o in (pending.get('data') or [])
                         if isinstance(o, dict) and o.get('orderId')]
            if not order_ids:
                return {'code': '0', 'msg': 'success', 'data': []}
            response = self.session_auth.cancel_batch_orders(
                {'instId': re_symbol, 'orderIds': order_ids})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every open order across all SWAP instruments (batch per symbol)."""
        try:
            all_open = self.session_auth.get_pending_orders({'limit': 100})
            if not self.is_success(all_open):
                raise Exception(all_open)
            orders = all_open.get('data') or []
            by_symbol = {}
            for o in orders:
                if isinstance(o, dict):
                    by_symbol.setdefault(o.get('instId'), []).append(o.get('orderId'))
            results = []
            for inst_id, ids in by_symbol.items():
                ids = [i for i in ids if i]
                if not ids:
                    continue
                r = self.session_auth.cancel_batch_orders(
                    {'instId': inst_id, 'orderIds': ids})
                if self.is_success(r):
                    results.extend(r.get('data') or [])
            return {'code': '0', 'msg': 'success', 'data': results}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None,
                     newClientOid=None):
        """Blofin has no amend route — cancel and let the caller replace."""
        try:
            cancel_result = self.cancel_order(symbol, orderId=orderId,
                                              clientOid=clientOid)
            if not self.is_success(cancel_result):
                return self.error_message
            return {'code': '0', 'data': cancel_result.get('data'),
                    'msg': 'Order cancelled for replacement'}
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize a Blofin order response to ``{orderId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        data = raw.get('data')
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or raw
        oid = data.get('orderId')
        if not oid:
            return None
        return {
            'orderId': oid,
            'avgPrice': data.get('avgPx') or data.get('fillPrice') or data.get('price'),
            'status': data.get('state') or data.get('status'),
        }

    # ------------------------------------------------------------------
    # Position lifecycle & chasing loops
    # ------------------------------------------------------------------

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderId=orderid)
            if self.is_success(order):
                data = order.get('data')
                data = data[0] if isinstance(data, list) and data else (data or {})
                state = str(data.get('state') or '')
                if state in _DONE_STATES or state in _GONE_STATES:
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status):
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
            re_symbol = self.reformat_symbol(symbol)
            for o in (all_order.get('data') or []):
                if not isinstance(o, dict):
                    continue
                if o.get('instId') != re_symbol:
                    continue
                if str(o.get('side', '')).upper() != str(side).upper():
                    continue
                if skip_price and float(o.get('price', 0) or 0) == float(skip_price):
                    continue
                orders_id.append(o.get('orderId'))
        if orders_id:
            ids = [i for i in orders_id if i]
            if ids:
                self.cancel_order(symbol, orderId=ids[0]) if len(ids) == 1 else \
                    self.session_auth.cancel_batch_orders(
                        {'instId': self.reformat_symbol(symbol), 'orderIds': ids})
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
            current_price = common.compare_price(is_long, reduce, temp_price, current_price)
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side, reduce)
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
                state = self._order_state(order_status)
                if state in _OPEN_STATES or state in _DONE_STATES:
                    break
                elif state in _GONE_STATES:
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
                state = self._order_state(order_status)
                if state in _OPEN_STATES or state in _DONE_STATES:
                    break
                elif state in _GONE_STATES:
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
            current_price = common.update_precision(float(current_price), price_precision)
            place_order_res = self.place_order(
                symbol, qty, current_price, side, reduce, time_in_force, order_type)
            if place_order_res == self.skip_message:
                return place_order_res
            if not self.is_success(place_order_res):
                place_order_res = self.error_message
            sleep(0.09)
        return place_order_res

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if place_order_res == self.skip_message:
                return self.skip_message
            oid = self._order_id(place_order_res)
            if not oid:
                return self.error_message
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state == 'filled' or state == 'effective':
                    return order_status
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_fill(
                        symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.05)
                    continue
                cur_px = self._order_price(order_status)
                if cur_px and float(temp_price) != float(cur_px):
                    replace = self.modify_order(
                        symbol, common.float_to_str(temp_price),
                        common.float_to_str(qty), orderId=oid)
                    if replace == self.skip_message:
                        return order_status

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if place_order_res == self.skip_message:
                break
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state == 'filled' or state == 'effective':
                    break
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_fill(
                        symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.4)
                    continue
                cur_px = self._order_price(order_status)
                if cur_px and float(temp_price) != float(cur_px):
                    replace = self.modify_order(
                        symbol, common.float_to_str(temp_price),
                        common.float_to_str(qty), orderId=oid)
                    if replace == self.skip_message:
                        return order_status
        return order_status

    # ------------------------------------------------------------------
    # small helpers shared by the loops
    # ------------------------------------------------------------------

    @staticmethod
    def _order_id(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return data.get('orderId')

    @staticmethod
    def _order_state(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return str(data.get('state') or data.get('status') or '').lower()

    @staticmethod
    def _order_price(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return data.get('price') or data.get('avgPx')


if __name__ == "__main__":
    import env

BlofinFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO