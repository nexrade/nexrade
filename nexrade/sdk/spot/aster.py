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
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.aster import AsterSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Binance interval set — Aster's spot K-line enum is identical (m/h/d/w/M).
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# Order-state sets, matching nexrade/sdk/future/binance.py. The spot enum has
# no EXPIRED_IN_MATCH (that is a futures-only status).
_ACTIVE_STATUSES = ('NEW', 'PARTIALLY_FILLED', 'FILLED')
_TERMINAL_STATUSES = ('REJECTED', 'CANCELED', 'EXPIRED')

# Error codes that are permanent — retrying cannot help, so route them to
# skip_message. Matched on the code (stable) rather than the message text
# (reworded between API versions).
_SKIP_ERROR_CODES = (
    '-1013',  # filter failure: PRICE_FILTER / LOT_SIZE / MIN_NOTIONAL
    '-1102',  # mandatory parameter missing / malformed
    '-1111',  # precision over the maximum for this asset
    '-1115',  # INVALID_TIF — spot rejects FOK on order placement
    '-1121',  # invalid symbol
    '-2010',  # new order rejected
    '-2011',  # unknown order sent
    '-2013',  # order does not exist
    '-2018',  # balance insufficient
    '-4164',  # order's notional below the minimum
    # DEPOSIT_REQUIRED -- returned by the wallet-transfer endpoint
    # (/api/v3/asset/wallet/transfer, FUTURE_SPOT / SPOT_FUTURE) when the
    # account has no deposit history. Permanent until a human funds the
    # account, so retrying the same transfer cannot succeed.
    '-5050',
)
# Wording fallbacks for messages that carry no stable code.
_SKIP_ERROR_TEXT = (
    'insufficient', 'order not found', 'unknown order', 'does not exist',
    'invalid symbol', 'precision is over', 'less than the minimum',
    'filter failure', 'invalid tif',
)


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
        'open_buy_skip_existing': (OPERATION_FAILED, TRADE_ERROR),
        'open_sell': (OPERATION_FAILED, TRADE_ERROR),
        'open_sell_skip_existing': (OPERATION_FAILED, TRADE_ERROR),
            # derived labels (skip on match):
        '-1002': (AUTHENTICATION, GENERAL_ERROR),
        '-1005': (INVALID_ORDER, TRADE_ERROR),
        '-1011': (PERMISSION_DENIED, GENERAL_ERROR),
        '-1013': (INVALID_ORDER, TRADE_ERROR),
        '-1020': (NOT_SUPPORTED, GENERAL_ERROR),
        '-1022': (AUTHENTICATION, GENERAL_ERROR),
        '-1023': (INVALID_ORDER, TRADE_ERROR),
        '-1100': (INVALID_ORDER, TRADE_ERROR),
        '-1101': (INVALID_ORDER, TRADE_ERROR),
        '-1102': (INVALID_ORDER, TRADE_ERROR),
        '-1103': (INVALID_ORDER, TRADE_ERROR),
        '-1104': (INVALID_ORDER, TRADE_ERROR),
        '-1105': (INVALID_ORDER, TRADE_ERROR),
        '-1106': (INVALID_ORDER, TRADE_ERROR),
        '-1108': (INVALID_ORDER, TRADE_ERROR),
        '-1109': (INVALID_ORDER, TRADE_ERROR),
        '-1110': (BAD_SYMBOL, GENERAL_ERROR),
        '-1111': (INVALID_ORDER, TRADE_ERROR),
        '-1112': (INVALID_ORDER, TRADE_ERROR),
        '-1113': (INVALID_ORDER, TRADE_ERROR),
        '-1114': (INVALID_ORDER, TRADE_ERROR),
        '-1115': (INVALID_ORDER, TRADE_ERROR),
        '-1116': (INVALID_ORDER, TRADE_ERROR),
        '-1117': (INVALID_ORDER, TRADE_ERROR),
        '-1118': (INVALID_ORDER, TRADE_ERROR),
        '-1119': (INVALID_ORDER, TRADE_ERROR),
        '-1120': (INVALID_ORDER, TRADE_ERROR),
        '-1121': (BAD_SYMBOL, GENERAL_ERROR),
        '-1125': (AUTHENTICATION, GENERAL_ERROR),
        '-1127': (INVALID_ORDER, TRADE_ERROR),
        '-1128': (INVALID_ORDER, TRADE_ERROR),
        '-1130': (INVALID_ORDER, TRADE_ERROR),
        '-1136': (INVALID_ORDER, TRADE_ERROR),
        '-2010': (INVALID_ORDER, TRADE_ERROR),
        '-2011': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2013': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '-2014': (AUTHENTICATION, GENERAL_ERROR),
        '-2015': (AUTHENTICATION, GENERAL_ERROR),
        '-2018': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-2019': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-2023': (AUTHENTICATION, GENERAL_ERROR),
        '-2024': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-2026': (NOT_SUPPORTED, GENERAL_ERROR),
        '-2027': (INVALID_ORDER, TRADE_ERROR),
        '-2028': (INVALID_ORDER, TRADE_ERROR),
        '-4000': (INVALID_ORDER, TRADE_ERROR),
        '-4001': (INVALID_ORDER, TRADE_ERROR),
        '-4002': (INVALID_ORDER, TRADE_ERROR),
        '-4003': (INVALID_ORDER, TRADE_ERROR),
        '-4004': (INVALID_ORDER, TRADE_ERROR),
        '-4005': (INVALID_ORDER, TRADE_ERROR),
        '-4006': (INVALID_ORDER, TRADE_ERROR),
        '-4007': (INVALID_ORDER, TRADE_ERROR),
        '-4008': (INVALID_ORDER, TRADE_ERROR),
        '-4009': (INVALID_ORDER, TRADE_ERROR),
        '-4010': (INVALID_ORDER, TRADE_ERROR),
        '-4011': (INVALID_ORDER, TRADE_ERROR),
        '-4013': (INVALID_ORDER, TRADE_ERROR),
        '-4014': (INVALID_ORDER, TRADE_ERROR),
        '-4015': (INVALID_ORDER, TRADE_ERROR),
        '-4016': (INVALID_ORDER, TRADE_ERROR),
        '-4017': (INVALID_ORDER, TRADE_ERROR),
        '-4018': (INVALID_ORDER, TRADE_ERROR),
        '-4019': (INVALID_ORDER, TRADE_ERROR),
        '-4020': (INVALID_ORDER, TRADE_ERROR),
        '-4021': (INVALID_ORDER, TRADE_ERROR),
        '-4023': (INVALID_ORDER, TRADE_ERROR),
        '-4024': (INVALID_ORDER, TRADE_ERROR),
        '-4025': (INVALID_ORDER, TRADE_ERROR),
        '-4026': (INVALID_ORDER, TRADE_ERROR),
        '-4027': (INVALID_ORDER, TRADE_ERROR),
        '-4028': (INVALID_ORDER, TRADE_ERROR),
        '-4029': (INVALID_ORDER, TRADE_ERROR),
        '-4030': (INVALID_ORDER, TRADE_ERROR),
        '-4031': (INVALID_ORDER, TRADE_ERROR),
        '-4033': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4044': (INVALID_ORDER, TRADE_ERROR),
        '-4050': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-4051': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-4055': (INVALID_ORDER, TRADE_ERROR),
        '-4056': (AUTHENTICATION, GENERAL_ERROR),
        '-4057': (AUTHENTICATION, GENERAL_ERROR),
        '-4058': (INVALID_ORDER, TRADE_ERROR),
        '-4060': (INVALID_ORDER, TRADE_ERROR),
        '-4061': (INVALID_ORDER, TRADE_ERROR),
        '-4063': (INVALID_ORDER, TRADE_ERROR),
        '-4064': (INVALID_ORDER, TRADE_ERROR),
        '-4065': (INVALID_ORDER, TRADE_ERROR),
        '-4066': (INVALID_ORDER, TRADE_ERROR),
        '-4069': (INVALID_ORDER, TRADE_ERROR),
        '-4070': (INVALID_ORDER, TRADE_ERROR),
        '-4071': (INVALID_ORDER, TRADE_ERROR),
        '-4073': (INVALID_ORDER, TRADE_ERROR),
        '-4074': (INVALID_ORDER, TRADE_ERROR),
        '-4078': (INVALID_ORDER, TRADE_ERROR),
        '-4079': (INVALID_ORDER, TRADE_ERROR),
        '-4080': (INVALID_ORDER, TRADE_ERROR),
        '-4081': (INVALID_ORDER, TRADE_ERROR),
        '-4083': (OPERATION_FAILED, TRADE_ERROR),
        '-4084': (NOT_SUPPORTED, GENERAL_ERROR),
        '-4085': (INVALID_ORDER, TRADE_ERROR),
        '-4086': (INVALID_ORDER, TRADE_ERROR),
        '-4087': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4088': (PERMISSION_DENIED, GENERAL_ERROR),
        '-4104': (BAD_SYMBOL, GENERAL_ERROR),
        '-4114': (INVALID_ORDER, TRADE_ERROR),
        '-4118': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '-4131': (INVALID_ORDER, TRADE_ERROR),
        '-4135': (INVALID_ORDER, TRADE_ERROR),
        '-4137': (INVALID_ORDER, TRADE_ERROR),
        '-4139': (INVALID_ORDER, TRADE_ERROR),
        '-4142': (INVALID_ORDER, TRADE_ERROR),
        '-4144': (BAD_SYMBOL, GENERAL_ERROR),
        '-4164': (INVALID_ORDER, TRADE_ERROR),
        '-4165': (INVALID_ORDER, TRADE_ERROR),
        '-4183': (INVALID_ORDER, TRADE_ERROR),
        '-4184': (INVALID_ORDER, TRADE_ERROR),
        # DEPOSIT_REQUIRED — the wallet-transfer endpoint answers this when the
        # account has no deposit history. Permanent until a human funds the
        # account, so retrying the same transfer cannot succeed.
        '-5050': (OPERATION_FAILED, GENERAL_ERROR),
        # Wording fallbacks for messages that carry no stable code
        # (_SKIP_ERROR_TEXT). Broad text keys stay LAST so the numeric keys
        # above are matched first.
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'unknown order': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'invalid symbol': (BAD_SYMBOL, GENERAL_ERROR),
        'precision is over': (INVALID_SIZE, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'filter failure': (INVALID_ORDER, TRADE_ERROR),
        'invalid tif': (INVALID_ORDER_TYPE, TRADE_ERROR),
},
}

class AsterSpotSdk(Base):
    """Aster spot SDK — https://sapi.asterdex.com

    Aster's spot venue is a Binance-spot clone on a different host from its
    futures venue (``sapi.asterdex.com`` vs ``fapi.asterdex.com``) but shares
    the identical EIP-712 signing scheme and the same three-part credential:

        api_key    = user (login) wallet address
        secret     = signer wallet address
        passphrase = signer's private key

    So the same ``api_key`` / ``secret`` / ``PASSPHRASE`` env-account fields
    drive both the spot and futures SDKs.

    Live-probed notes (2026-09):
      * Only 71 spot pairs are listed, versus 762 futures markets — a
        deliberately small, curated book.
      * ``/api/v3/ticker/24hr`` carries bidPrice/askPrice, so no
        bookTicker round-trip is needed to build the unified ticker schema.
      * ``timeInForce=FOK`` is enumerated but NOT implemented for spot order
        placement: it returns ``-1115 INVALID_TIF`` for every order type.
        ``place_order`` therefore maps a requested FOK to GTC rather than
        letting the exchange reject the order.
      * Public reads need no credentials; the EIP-712 wallet is only built
        when a private key is present, so market-data-only usage imports and
        runs without eth_account.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')        # user (login) wallet address
        self.secret = config.get('secret')          # signer wallet address
        self.passphrase = config.get('passphrase')  # signer private key
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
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
            'get_market_trades': 10, 'get_my_trades': 10, 'get_symbol_details': 10,
            'get_tickers': 10, 'get_precision': 10000, 'get_account_wallet': 100,
            'get_balance': 100, 'get_all_orders': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}

        self.session_unauth = AsterSpotApi("", "", "", self.timeout,
                                          scraping=self.scraping, proxies=self.proxies,
                                          save_header=self.save_header, testnet=self.testnet)
        self.session_auth = AsterSpotApi(self.api_key, self.secret, self.passphrase,
                                         self.timeout, proxies=self.proxies,
                                         save_header=self.save_header, testnet=self.testnet,
                                         send_user=config.get('send_user', None))

        if self.create_symbol_details:
            self.load_symbols()

    # ── Response handling ────────────────────────────────────────────────────

    def is_success(self, json):
        """Aster spot returns {"code": -NNNN, "msg": "..."} for errors.

        Success payloads are: a bare list (klines, trades, tickers, balances,
        open orders, user trades) or a dict with no negative ``code``.
        ``DELETE /api/v3/allOpenOrders`` answers ``{"code": 200, "msg": ...}``
        so only NEGATIVE codes are treated as failure.
        """
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # error_message / skip_message are dicts, so a bare shape test would
        # wave a failed call through as a success.
        if json is self.error_message or json is self.skip_message:
            return False
        if 'error' in json:
            return False
        if 'code' in json:
            try:
                return int(json['code']) >= 0
            except (TypeError, ValueError):
                return False
        return True

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{self.title}:{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#
#         err = str(error).lower()
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders', 'open_buy', 'open_sell',
#                       'open_buy_skip_existing', 'open_sell_skip_existing'):
#             for code in _SKIP_ERROR_CODES:
#                 if code in err:
#                     return self.skip_message
#             for text in _SKIP_ERROR_TEXT:
#                 if text in err:
#                     return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             for code in ('-2011', '-2013'):
#                 if code in err:
#                     return self.skip_message
#             for text in ('order not found', 'unknown order', 'does not exist'):
#                 if text in err:
#                     return self.skip_message
#
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Aster spot uses the unified form natively (BTCUSDT)."""
        return str(symbol or '').upper()

    # ── Market data ──────────────────────────────────────────────────────────

    def get_symbol_details(self, delay=-1):
        """Trading specification information (all symbols)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_exchange_info({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map for spot pairs, keyed by the unified symbol (BTCUSDT).

        ``symbol=None`` returns every listed pair; a single symbol (either
        form) returns just that entry, falling back to the cached PRECISIONS
        record when exchangeInfo has no match. Unknown symbols return ``{}``.

        ``mintradeAmount`` is the quote-currency floor (the MIN_NOTIONAL /
        NOTIONAL filter, which on Aster spot is a flat USDT notional) and
        ``mintradingQty`` the base-currency floor (LOT_SIZE minQty).
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(item):
            price_precision = int(item.get('pricePrecision', 8) or 8)
            qty_precision = int(item.get('quantityPrecision', 8) or 8)

            tick_size = 0.01
            step_size = 0.001
            min_qty = 0.001
            max_qty = 0.0
            min_notional = 0.0

            for f in item.get('filters', []):
                ftype = f.get('filterType')
                if ftype == 'PRICE_FILTER':
                    tick_size = float(f.get('tickSize', 0.01) or 0.01)
                elif ftype == 'LOT_SIZE':
                    # stepSize is the increment an order must land on; minQty
                    # is the floor below which it is rejected. Different
                    # numbers — conflating them rounds orders off-grid.
                    step_size = float(f.get('stepSize', 0.001) or 0.001)
                    min_qty = float(f.get('minQty', 0.001) or 0.001)
                    max_qty = float(f.get('maxQty', 0) or 0)
                elif ftype in ('MIN_NOTIONAL', 'NOTIONAL'):
                    # Binance spot names it `notional`; some deployments use
                    # `minNotional`. Read both.
                    val = f.get('notional', f.get('minNotional', 0))
                    try:
                        notional = float(val)
                    except (TypeError, ValueError):
                        notional = 0.0
                    if ftype == 'NOTIONAL' and f.get('applyMinToMarket', True):
                        min_notional = max(min_notional, notional)
                    elif ftype == 'MIN_NOTIONAL':
                        min_notional = notional

            return {
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': tick_size,
                'minStepQty': step_size,
                'sizeMultiplier': step_size,
                'minQty': min_qty,
                'mintradingQty': min_qty,
                'mintradeAmount': min_notional,
                'mintradeUSDT': min_notional,
                'maxtradingQty': max_qty if max_qty > 0 else None,
                'allowTradingAPI': item.get('status') == 'TRADING',
            }

        def _entries():
            for info in items:
                # Aster's spot enum is SPOT; only trade a listed pair.
                if info.get('status', 'TRADING') != 'TRADING':
                    continue
                native = info.get('symbol', '')
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = [s for s in symbol_details.get('symbols', []) if isinstance(s, dict)]
        if symbol is None:
            for key, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, entry in _entries():
            if key == wanted:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_tickers(self, delay=-1):
        """24h change for all pairs, or one when `symbol` is given."""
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
        """Return all 24h tickers in the unified nexrade schema.

        Rows are filtered to the pairs exchangeInfo actually lists for spot.
        Live, the unfiltered ``/api/v3/ticker/24hr`` answers 240 rows on a
        71-pair spot book — the extras are prediction-market contracts
        (``BTC_UP_DOWN_5M_<ts>_NUSDT`` and friends) that are not tradable
        here. Handing those to a scanner or to ``all_tickers_normalize()``
        would surface symbols no spot order can ever touch.
        """
        try:
            raw = self.get_tickers(delay)
            if not self.is_success(raw):
                return []

            allowed = None
            details = self.get_symbol_details(delay if delay > 0 else 10)
            if isinstance(details, dict) and self.is_success(details):
                listed = {s.get('symbol') for s in details.get('symbols', [])
                          if isinstance(s, dict) and s.get('symbol')}
                if listed:
                    allowed = listed

            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if allowed is not None and isinstance(r, dict) and r.get('symbol') not in allowed:
                    continue
                normalized.append(self.normalize_ticker_record(r))
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol), 'limit': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Return {"bids": [[price, qty], ...], "asks": [[price, qty], ...]}.

        Bids descend, asks ascend. Aster returns them already in book order,
        but they are re-sorted so the guarantee holds regardless.
        """
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol), 'limit': limit})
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

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol), 'limit': 5})
            if self.is_success(response) and response.get('bids') and response.get('asks'):
                bid = float(response['bids'][0][0])
                ask = float(response['asks'][0][0])
                if bid <= 0 or ask <= 0 or bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) from one orderbook call."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            response = self.session_unauth.get_orderbook(
                {'symbol': self.reformat_symbol(symbol), 'limit': 5})
            if self.is_success(response) and response.get('bids') and response.get('asks'):
                bid = float(response['bids'][0][0])
                ask = float(response['asks'][0][0])
                if bid <= 0 or ask <= 0 or bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=500, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_trades(
                {'symbol': self.reformat_symbol(symbol), 'limit': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """[{'price','quantity','timestamp','is_buyer_maker'}, ...], empty on error."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response)
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', trade.get('quantity', 0))),
                        'timestamp': int(trade.get('time', trade.get('timestamp', 0))),
                        'is_buyer_maker': bool(self.parse_buyer_maker(trade)),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Raw kline response (list of 12-field arrays, oldest-first, ms)."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': _TIMEFRAME_MAP[timeframe],
                'limit': min(int(limit), 1000),
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """[ts_ms, open, high, low, close, volume, quote_volume, trades] ascending."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            # Bypasses get_klines: the raw call is what get_precision and the
            # grid both trust, and this keeps the interval map in one place.
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': _TIMEFRAME_MAP[timeframe],
                'limit': min(int(limit), 1000),
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                if not isinstance(c, (list, tuple)) or len(c) < 6:
                    continue
                ts = int(c[0])
                if ts < 10**12:      # seconds -> ms
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),  # open
                    float(c[2]),  # high
                    float(c[3]),  # low
                    float(c[4]),  # close
                    float(c[5]),  # volume
                    float(c[7]) if len(c) > 7 else 0.0,  # quote volume
                    int(c[8]) if len(c) > 8 else 0,      # trades
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ── Orders ───────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Client order id, capped at 32 chars (Aster/Binance limit)."""
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:32]
        cleaned = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned}{random_suffix}"[:32]

    def place_order(self, symbol, size, price, side, orderType='limit',
                    force='post_only', client_oid=None, **kwargs):
        """Place a spot order.

        NOTE: ``timeInForce=FOK`` is enumerated by Aster but rejected with
        ``-1115 INVALID_TIF`` for every spot order type, so a requested FOK is
        downgraded to GTC here rather than being sent and rejected.
        """
        try:
            side = side.upper()
            ord_type = orderType.upper()
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)

            tif = {'post_only': 'GTX', 'gtc': 'GTC', 'ioc': 'IOC',
                   'fok': 'GTC', 'gtx': 'GTX'}.get(str(force).lower(), 'GTC')
            if tif == 'GTX' and ord_type != 'LIMIT':
                # Post-only is meaningless on a market order; GTX is a LIMIT-only TIF.
                tif = 'GTC'

            params = {
                'symbol': self.reformat_symbol(symbol),
                'side': side,
                'type': ord_type,
                'quantity': common.float_to_str(size),
                'newClientOrderId': client_oid,
            }
            if ord_type == 'LIMIT':
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = tif
            elif ord_type == 'MARKET' and kwargs.get('quote_order_qty'):
                # MARKET BUY is sized in quote currency on Binance-style venues.
                params.pop('quantity')
                params['quoteOrderQty'] = common.float_to_str(kwargs['quote_order_qty'])
            if kwargs.get('stop_price'):
                params['stopPrice'] = common.float_to_str(kwargs['stop_price'])

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, orders, client_oids=None):
        """Place several orders at once via POST /api/v3/batchOrders.

        NOTE: that route is announced in the Aster docs but NOT documented —
        the body shape is inferred. Unverified against live; treat a failure
        here as "route unsupported" rather than a credential problem.
        """
        try:
            batch = []
            for i, o in enumerate(orders or []):
                if not isinstance(o, dict):
                    continue
                side = str(o.get('side', 'BUY')).upper()
                ord_type = str(o.get('type', o.get('orderType', 'LIMIT'))).upper()
                tif = {'post_only': 'GTX', 'gtc': 'GTC', 'ioc': 'IOC',
                       'fok': 'GTC', 'gtx': 'GTX'}.get(
                           str(o.get('force', 'gtc')).lower(), 'GTC')
                entry = {
                    'symbol': self.reformat_symbol(o.get('symbol')),
                    'side': side,
                    'type': ord_type,
                    'quantity': common.float_to_str(o.get('size', o.get('quantity'))),
                }
                if ord_type == 'LIMIT':
                    entry['price'] = common.float_to_str(o.get('price'))
                    entry['timeInForce'] = tif
                if client_oids and i < len(client_oids):
                    entry['newClientOrderId'] = client_oids[i]
                else:
                    entry['newClientOrderId'] = self.create_client_oid(o.get('symbol'))
                batch.append(entry)

            if not batch:
                return []
            response = self.session_auth.batch_orders({'batchOrders': batch})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Query an order by orderId or clientOrderId."""
        if delay > 0 and (orderId or clientOid):
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(orderId or clientOid))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")

            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order. Needs orderId or clientOid."""
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")

            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderIds=None, clientOids=None):
        """Cancel several orders on a symbol.

        DELETE /api/v3/allOpenOrders takes `symbol` plus optional
        `orderIdList` / `origClientOrderIdList` (array strings). With no ids
        it cancels every open order on that symbol. It answers
        {"code": 200, "msg": "..."} on success, so it is NOT an order payload
        — it is not fed to order_normalize.
        """
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderIds:
                params['orderIdList'] = self._as_id_list(orderIds)
            if clientOids:
                params['origClientOrderIdList'] = self._as_id_list(clientOids)

            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _as_id_list(ids):
        """Array-of-strings encoding the docs use for the *List cancel params."""
        if isinstance(ids, str):
            return ids
        return ','.join(str(i) for i in ids)

    def get_open_orders(self, symbol=None, delay=-1):
        """Open orders, all symbols when `symbol` is omitted."""
        cache_id = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER, self._cache_key(), cache_id, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, orderId=None, startTime=None, endTime=None,
                           limit=100, delay=-1):
        """All orders for a symbol (GET /api/v3/allOrders)."""
        cache_id = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol), 'limit': min(int(limit), 1000)}
            if orderId:
                params['orderId'] = orderId
            if startTime:
                params['startTime'] = self._to_ms(startTime)
            if endTime:
                params['endTime'] = self._to_ms(endTime)

            response = self.session_auth.get_all_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ALL_ORDER, self._cache_key(), cache_id, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, limit=500, delay=-1):
        """Personal trade history (GET /api/v3/userTrades).

        Aster caps the window at 7 days and rejects `fromId` combined with
        startTime/endTime, so neither is sent here.
        """
        cache_id = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(), cache_id)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': min(int(limit), 1000)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_user_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER, self._cache_key(), cache_id, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize an Aster spot order to {orderId, avgPrice, status}."""
        if not isinstance(raw, dict):
            return None
        if "orderId" not in raw:
            return None
        return {
            "orderId": raw.get("orderId"),
            "avgPrice": raw.get("avgPrice"),
            "status": raw.get("status"),
        }

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None,
                           all_orders=None):
        """Cancel open orders on one side, keeping the first at `skip_price`.

        Spot has no reduce-only concept, so this matches on side alone.
        """
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in (all_orders if isinstance(all_orders, list) else []):
            if not isinstance(order, dict):
                continue
            if order.get('symbol') != re_symbol:
                continue
            if str(order.get('side', '')).upper() != side.upper():
                continue
            if skip_text_id is not None:
                if skip_text_id in str(order.get('clientOrderId', '')):
                    continue
            try:
                price = float(order.get('price', 0))
            except (TypeError, ValueError):
                price = 0.0
            if price == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            oid = order.get('orderId')
            if oid is not None:
                orders_id.append(oid)

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)
        return self.skip_message if not orders_id else None

    # ── Entry helpers ────────────────────────────────────────────────────────

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        """Post a bid, re-pricing until the order is accepted."""
        place_order = self.error_message
        while place_order == self.error_message:
            if not bid_price:
                bid_price = self.get_price(symbol, False)
            if not bid_price:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            place_order = self.place_order(
                symbol, qty, bid_price, "BUY",
                client_oid=self.create_client_oid(symbol))
            if place_order == self.skip_message:
                return place_order
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        """Post an ask, re-pricing until the order is accepted."""
        place_order = self.error_message
        while place_order == self.error_message:
            if not ask_price:
                ask_price = self.get_price(symbol, True)
            if not ask_price:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            place_order = self.place_order(
                symbol, qty, ask_price, "SELL",
                client_oid=self.create_client_oid(symbol))
            if place_order == self.skip_message:
                return place_order
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,
                               client_oid=None, skip_text_id=None):
        """Place a bid unless one already rests at that price."""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if not bid_price:
                bid_price = self.get_price(symbol, False)
            if not bid_price:
                sleep(1)
                continue
            # Precision BEFORE the existing-order comparison, or the price
            # never matches what the book already holds.
            bid_price = common.update_precision(float(bid_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for order in (all_orders if isinstance(all_orders, list) else []):
                if not isinstance(order, dict) or order.get('symbol') != re_symbol:
                    continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "BUY", bid_price, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(
                symbol, qty, bid_price, "BUY", client_oid=client_oid)
            if place_order == self.skip_message:
                return place_order
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,
                                client_oid=None, skip_text_id=None):
        """Place an ask unless one already rests at that price."""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if not ask_price:
                ask_price = self.get_price(symbol, True)
            if not ask_price:
                sleep(1)
                continue
            # Precision BEFORE the existing-order comparison, or the price
            # never matches what the book already holds.
            ask_price = common.update_precision(float(ask_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue

            count_same_price = 0
            for order in (all_orders if isinstance(all_orders, list) else []):
                if not isinstance(order, dict) or order.get('symbol') != re_symbol:
                    continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "SELL", ask_price, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(
                symbol, qty, ask_price, "SELL", client_oid=client_oid)
            if place_order == self.skip_message:
                return place_order
            sleep(1)
        return place_order

    # ── Account & portfolio ──────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        """Full account snapshot: balances, trading flags, fee tier."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account_info({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token='', delay=-1):
        """Free balance of one token, or a {token: free} dict when omitted."""
        if delay > 0 and token:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BALANCE, self._cache_key(), self._user_key(token))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            account = self.get_account_wallet(-1)
            if not isinstance(account, dict) or not self.is_success(account):
                return 0
            balances = account.get('balances', []) or []
            wanted = str(token).upper() if token else None
            out = {}
            for b in balances:
                if not isinstance(b, dict):
                    continue
                asset = str(b.get('asset', '')).upper()
                if not asset:
                    continue
                if wanted:
                    if asset == wanted:
                        return float(b.get('free', 0) or 0)
                else:
                    out[asset] = float(b.get('free', 0) or 0)
            if wanted:
                return 0
            if delay > 0:
                for asset, free in out.items():
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE, self._cache_key(),
                        self._user_key(asset), free, 100)
            return out
        except Exception as e:
            return self.log_error(e)

    def get_currencies(self, delay=-1):
        """Listed assets from exchangeInfo."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            details = self.get_symbol_details(delay)
            if not isinstance(details, dict) or not self.is_success(details):
                return []
            currencies = details.get('assets', []) or []
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES, self._cache_key(), "", currencies, 9999)
            return currencies
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        """Return (total_usd, usdt_free, {asset: usd_value}).

        Non-USDT balances are valued off the 24h ticker's lastPrice against
        the ASSETUSDT pair. Spot lists 71 pairs, so a lookup miss is common
        for long-tail assets — those are skipped rather than valued at zero,
        matching nexrade/sdk/spot/binance.py.
        """
        total = 0.0
        usdt = 0.0
        assets = {}

        account = self.get_account_wallet(-1)
        tickers = self.get_tickers(9999)
        prices = {}
        if self.is_success(tickers):
            for ticker in (tickers if isinstance(tickers, list) else []):
                if isinstance(ticker, dict) and ticker.get('symbol'):
                    try:
                        prices[ticker['symbol']] = float(ticker['lastPrice'])
                    except (KeyError, TypeError, ValueError):
                        continue

        if not isinstance(account, dict) or not self.is_success(account):
            return total, usdt, assets

        for balance in account.get('balances', []) or []:
            if not isinstance(balance, dict):
                continue
            asset = str(balance.get('asset', '')).upper()
            if not asset or asset in skip_token:
                continue
            try:
                total_balance = float(balance.get('free', 0) or 0) + float(balance.get('locked', 0) or 0)
            except (TypeError, ValueError):
                continue
            if total_balance <= 0:
                continue
            if asset == 'USDT':
                total += total_balance
                usdt = float(balance.get('free', 0) or 0)
            else:
                symbol = f"{asset}USDT"
                if symbol in prices:
                    value = prices[symbol] * total_balance
                    assets[asset] = value
                    total += value

        return total, usdt, assets

    # ── Perp <-> spot ────────────────────────────────────────────────────────

    def transfer(self, amount, asset='USDT', kind_type='FUTURE_SPOT', client_tran_id=None):
        """Move assets between the perp and spot wallets.

        POST /api/v3/asset/wallet/transfer with
        ``kindType`` = FUTURE_SPOT (perp -> spot) or SPOT_FUTURE
        (spot -> perp). Returns {'tranId': int, 'status': 'SUCCESS'}.
        """
        try:
            if client_tran_id is None:
                client_tran_id = self.create_client_oid(f"{kind_type}{asset}")
            params = {
                'amount': common.float_to_str(amount),
                'asset': str(asset).upper(),
                'clientTranId': client_tran_id,
                'kindType': kind_type,
            }
            response = self.session_auth.transfer(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def transfer_to_spot(self, amount, asset='USDT', client_tran_id=None):
        """Convenience wrapper: perp -> spot."""
        return self.transfer(amount, asset, 'FUTURE_SPOT', client_tran_id)

    def transfer_to_perp(self, amount, asset='USDT', client_tran_id=None):
        """Convenience wrapper: spot -> perp."""
        return self.transfer(amount, asset, 'SPOT_FUTURE', client_tran_id)


if __name__ == "__main__":
    import env

AsterSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
