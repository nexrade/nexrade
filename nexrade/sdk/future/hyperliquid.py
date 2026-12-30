import os
import sys
import requests
import time
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.hyperliquid import HyperliquidFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Timeframe mapping for Hyperliquid.
# Live-verified against the venue (2026-11): 1m/3m/5m/15m/30m/1h/2h/4h/8h/
# 12h/1d/3d/1w/1M all return candles; `6h` is NOT a valid interval and comes
# back as HTTP 422 "Failed to deserialize the JSON body" — so it is absent.
# The same interval set is valid for every HIP-3 builder dex, including
# trade.xyz's `xyz`.
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

# Milliseconds per native interval — used to size the default kline window.
_TF_MS = {
    '1m': 60_000, '3m': 180_000, '5m': 300_000, '15m': 900_000,
    '30m': 1_800_000, '1h': 3_600_000, '2h': 7_200_000,
    '4h': 14_400_000, '8h': 28_800_000, '12h': 43_200_000,
    '1d': 86_400_000, '3d': 259_200_000, '1w': 604_800_000,
    '1M': 2_592_000_000,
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
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'position size': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class HyperliquidFutureSdk(Base):
    # ── Subclass knobs ────────────────────────────────────────────────
    # A HIP-3 builder-dex SDK (nexrade/sdk/future/tradexyz.py) subclasses
    # this and overrides the three below: the venue, the signing, the order
    # schema and the candle set are all identical — only the perp dex (and
    # therefore the asset-id offset and the native coin names) differs.
    exchange_name = EXCHANGE          # cache-key prefix / registry name
    DEX = ''                          # Hyperliquid perp dex ('' = main dex)
    api_class = HyperliquidFutureApi  # REST client class

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=self.exchange_name)

        self.api_key = config.get('api_key')  # Ethereum address
        self.secret = config.get('secret')     # Private key
        self.testnet = config.get('testnet', False)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = getattr(type(self), 'EXCHANGE_INFO', None) or EXCHANGE_INFO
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
            'get_balance': 100, 'get_all_order': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = self.exchange_name
        # Perp dex this instance reads/trades. '' = Hyperliquid's main dex.
        self.dex = config.get('dex', self.DEX) or ""
        self._dex_offset_cache = None
        self.redis_cache: RedisCache = resolve_cache({**config, "redis_index": self.redis_index})

        self.session_unauth = self.api_class("", "", "", self.timeout,
                                             scraping=self.scraping,
                                             testnet=self.testnet, dex=self.dex)
        self.session_auth = self.api_class(self.api_key, self.secret, "",
                                           self.timeout, proxies=self.proxies,
                                           testnet=self.testnet, dex=self.dex)

        # Symbol to asset ID mapping (will be populated from metadata)
        self.symbol_to_asset = {}
        self.asset_to_symbol = {}
        # Last raw meta response (universe + margin tables); used for
        # per-market lookups such as the margin mode.
        self._symbol_details = None
        if self.create_symbol_details:
            self.load_symbols()
        # Hyperliquid has no hedge mode: clearinghouseState always reports
        # positions as {"type": "oneWay"} and the order schema has no
        # position-side field. One position per asset, full stop.
        self.is_hedge_mode = False

    # ── Symbol helpers ────────────────────────────────────────────────
    #
    # nexrade call sites pass unified symbols (``NVDA`` for trade.xyz,
    # ``BTC`` for the main dex). The wire coin for a builder dex carries
    # the dex prefix (``xyz:NVDA``) because Hyperliquid names every builder
    # dex asset ``dex:NAME``.

    def reformat_symbol(self, symbol):
        """nexrade unified symbol -> the venue-native coin name.

        Identity on the main dex; ``NVDA`` -> ``xyz:NVDA`` for a builder dex.
        """
        if not self.dex:
            return symbol
        return self._native_symbol(symbol)

    def _native_symbol(self, symbol):
        """Wire coin name: ``xyz:NAME`` for a builder dex, else ``symbol``."""
        if not self.dex:
            return symbol
        text = str(symbol or '').strip()
        prefix, sep, rest = text.partition(':')
        if sep and prefix.lower() == self.dex.lower():
            return f"{self.dex.lower()}:{rest.upper()}"
        return f"{self.dex.lower()}:{text.upper()}"

    def _display_symbol(self, native):
        """Wire coin name -> the bare display name used in normalized data."""
        if self.dex:
            prefix, sep, rest = str(native or '').partition(':')
            if sep and prefix.lower() == self.dex.lower():
                return rest.upper()
        return native

    def _asset_key(self, symbol):
        """Separator-free uppercase lookup key, dex prefix removed.

        ``xyz:NVDA``, ``NVDA`` and ``nvda`` all collapse to ``NVDA``; on the
        main dex this is just the symbol uppercased with separators dropped.
        """
        text = str(symbol or '').upper()
        prefix, sep, rest = text.partition(':')
        if sep and prefix.lower() == (self.dex or '').lower() and self.dex:
            text = rest
        return (text.replace('_', '').replace('-', '')
                    .replace('/', '').replace(' ', ''))

    def _dex_offset(self):
        """Asset-id base for this perp dex.

        The main dex numbers its perps ``0..N``. Builder-deployed dexes
        start at 110000 and add 10000 per position in the live
        ``perpDexs`` listing (whose index 0 is the main dex), so the first
        builder dex is 110000, the second 120000, and so on. The official
        Hyperliquid SDK computes it the same way from ``perpDexs`` — the
        dex name alone is not enough.

        Result is cached for the process lifetime; the listing is static
        except for rare new dex deployments.
        """
        if not self.dex:
            return 0
        if self._dex_offset_cache is not None:
            return self._dex_offset_cache
        offset = None
        try:
            resp = self.session_unauth.get_perp_dexs({})
        except Exception:
            resp = None
        if isinstance(resp, list):
            for pos, item in enumerate(resp[1:], start=1):
                name = item.get('name') if isinstance(item, dict) else None
                if name and str(name).lower() == self.dex.lower():
                    offset = 110000 + (pos - 1) * 10000
                    break
        if offset is None:
            # Unknown/absent listing: assume the first builder dex rather
            # than failing the lookup. Logs nothing because the caller's
            # error path already reports the real symptom.
            offset = 110000
        self._dex_offset_cache = offset
        return offset


    def is_success(self, json):
        """Check if API response is successful"""
        if not isinstance(json, dict):
            return True if isinstance(json, list) else False
        # Hyperliquid returns {'status': 'ok'} or direct data
        if 'error' in json:
            return False
        if 'status' in json:
            return json.get('status') == 'ok'
        # If no error/status, consider it success
        return True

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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if "insufficient" in str(error).lower():
#                 return self.skip_message
#             if "position size" in str(error).lower():
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if "not found" in str(error).lower():
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def _get_asset_id(self, symbol):
        """Asset id for a symbol.

        Main dex: ``BTC`` -> 0. Builder dex: ``xyz:NVDA`` / ``NVDA`` ->
        110002 (see :meth:`_dex_offset`). Either spelling resolves.
        """
        key = self._asset_key(symbol)
        if key in self.symbol_to_asset:
            return self.symbol_to_asset[key]
        native = self._native_symbol(symbol)
        if native in self.symbol_to_asset:
            return self.symbol_to_asset[native]
        # Refresh metadata if not found
        self.get_symbol_details(999)
        return self.symbol_to_asset.get(key, self.symbol_to_asset.get(native))

    def _market_meta(self, symbol):
        """Universe entry (name/szDecimals/maxLeverage/marginMode) for a symbol."""
        details = self._symbol_details
        if not isinstance(details, dict):
            details = self.get_symbol_details(999)
        if not isinstance(details, dict):
            return None
        wanted = self._asset_key(symbol)
        for item in details.get('universe', []) or []:
            if isinstance(item, dict) and self._asset_key(item.get('name', '')) == wanted:
                return item
        return None

    def _market_margin_mode(self, symbol):
        """'cross' or 'isolated' for a market. Hyperliquid defaults to cross."""
        return 'cross'

    def get_symbol_details(self, delay=-1):
        """Get perpetual metadata including all symbols and their properties"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_meta(params)
            if self.is_success(response):
                # Build symbol to asset ID mapping. Builder dexes do not
                # number from 0 — the universe index only becomes an asset
                # id once the dex offset is added.
                if 'universe' in response:
                    offset = self._dex_offset()
                    for idx, item in enumerate(response['universe']):
                        symbol = item.get('name', '')
                        asset_id = idx + offset
                        self.symbol_to_asset[symbol] = asset_id
                        self.symbol_to_asset[self._asset_key(symbol)] = asset_id
                        self.asset_to_symbol[asset_id] = symbol
                self._symbol_details = response

                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Get precision details for all symbols.

        Hyperliquid's ``universe`` entries only expose name/szDecimals/
        maxLeverage/onlyIsolated — there is no tickSize or minSize field.
        Price precision is derived as (MAX_DECIMALS - szDecimals), where
        MAX_DECIMALS is 6 for perpetuals, and the size step is 10**-szDecimals.

        Keys are the native asset names (BTC, ETH — Hyperliquid universe
        symbols carry no quote; that is also the form every other method
        accepts here). Mirrors ``nexrade.sdk.future.mexc.get_precision``:
        ``symbol=None`` returns every contract; a single symbol returns just
        that entry, falling back to the cached PRECISIONS record when the
        list has no match. Unknown symbols return ``{}``. ``delay`` is the
        freshness window for the universe feed.
        """
        MAX_DECIMALS = 6

        def _process_symbol_info(item, sz_decimals):
            price_decimals = max(MAX_DECIMALS - sz_decimals, 0)
            step_qty = 10 ** (-sz_decimals) if sz_decimals > 0 else 1.0
            step_price = 10 ** (-price_decimals) if price_decimals > 0 else 1.0
            return {
                'pricePrecision': price_decimals,
                'qtyPrecision': sz_decimals,
                'minStepPrice': step_price,
                'minStepQty': step_qty,
                'sizeMultiplier': step_qty,
                'mintradeUSDT': 10.0,  # Default minimum
                'minLever': 1,
                'maxLever': int(item.get('maxLeverage', 50)),
                'maxtradingQty': None,
            }

        def _entries():
            for idx, info in enumerate(items):
                if not isinstance(info, dict):
                    continue
                native = info.get('name', '')
                key = self._asset_key(native)
                if not key:
                    continue
                try:
                    entry = _process_symbol_info(info, int(info.get('szDecimals', 0)))
                except (TypeError, ValueError):
                    continue
                entry['asset_id'] = idx + offset
                yield key, native, entry

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('universe', [])
        offset = self._dex_offset()
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = self._asset_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get current price (bid or ask) for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            params = {'symbol': self._native_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                # Hyperliquid levels format: [[bids], [asks]]
                levels = response.get('levels', [[], []])
                bids = levels[0] if len(levels) > 0 else []
                asks = levels[1] if len(levels) > 1 else []

                bid = float(bids[0]['px']) if bids else 0
                ask = float(asks[0]['px']) if asks else 0

                if bid == 0 or ask == 0 or bid > ask:
                    return 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {'symbol': self._native_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                # Hyperliquid levels format: [[bids], [asks]]
                levels = response.get('levels', [[], []])
                bids = levels[0] if len(levels) > 0 else []
                asks = levels[1] if len(levels) > 1 else []

                bid = float(bids[0]['px']) if bids else 0
                ask = float(asks[0]['px']) if asks else 0

                if bid == 0 or ask == 0 or bid >= ask:
                    return 0, 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        """Get full orderbook for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self._native_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Get normalized orderbook"""
        try:
            params = {'symbol': self._native_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message

            # Hyperliquid levels format: [[bids], [asks]]
            levels = response.get('levels', [[], []])
            raw_bids = levels[0] if len(levels) > 0 else []
            raw_asks = levels[1] if len(levels) > 1 else []

            bids = sorted([[float(b['px']), float(b['sz'])] for b in raw_bids],
                         key=lambda x: x[0], reverse=True)
            asks = sorted([[float(a['px']), float(a['sz'])] for a in raw_asks],
                         key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """Get all perp tickers keyed by human-readable coin name.

        Backed by ``metaAndAssetCtxs`` rather than ``allMids``. The raw
        allMids feed mixes three key types — main-dex perp names
        (``BTC``), spot market ids (``@1``), and binary-option ids
        (``#12090``) — which are unusable as symbols downstream.
        ``metaAndAssetCtxs`` returns the perpetual universe only, already
        keyed by native coin name, with a full context record per asset
        (``midPx``, ``markPx``, ``prevDayPx``, ``funding``,
        ``openInterest``, ``dayNtlVlm``, ``dayBaseVlm``, ``impactPxs``).
        On the main-dex SDK builder-deployed perps are not included; those
        live on their own dex (``nexrade/sdk/future/tradexyz.py``), where
        this same call returns that dex's universe keyed by bare name.

        Active main and xyz contexts carry a schedule-derived
        ``nextFundingTime`` (Unix ms) pinned to the fetched hour.

        Returns:
            dict ``{coin_name: ctx_dict}``, or ``self.error_message`` on
            failure. Cache sub-key is ``"ctx"`` to avoid colliding with
            legacy cached allMids payloads written before this change.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "ctx")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            # Main and xyz settle on the UTC hour. Derive the boundary once
            # at request start, never when reading a cached or slow response.
            next_hour = (int(time.time()) // 3600 + 1) * 3_600_000
            response = self.session_unauth.get_meta_and_asset_ctxs(params)
            if self.is_success(response):
                # response is [meta, ctxs] — two parallel arrays; zip the
                # universe coin names onto their context records.
                tickers = {}
                if isinstance(response, list) and len(response) >= 2:
                    meta, ctxs = response[0], response[1]
                    universe = meta.get('universe', []) if isinstance(meta, dict) else []
                    for asset, ctx in zip(universe, ctxs):
                        name = asset.get('name', '') if isinstance(asset, dict) else ''
                        if name and isinstance(ctx, dict):
                            # Key by the bare display name so a builder dex
                            # (xyz:NVDA) matches the symbol callers pass
                            # (NVDA); on the main dex this is a no-op.
                            if (self.dex.lower() in ('', 'xyz') and not asset.get('isDelisted')
                                    and ctx.get('funding') not in (None, '')):
                                ctx = {**ctx, 'nextFundingTime': next_hour}
                            tickers[self._display_symbol(name)] = ctx

                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "ctx", tickers, 9999)
                return tickers
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Get perpetual tickers as USD pairs, preserving base multipliers (kPEPE → KPEPEUSD).

        Maps the name-keyed context dicts from ``get_tickers()`` onto the
        unified 13-key ticker schema. Hyperliquid publishes no intraday
        high/low in the asset context, so ``highPrice``/``lowPrice`` stay
        0; ``bidPrice``/``askPrice`` are taken from ``impactPxs`` (the
        depth-weighted touch prices) and ``openPrice`` from ``prevDayPx``
        (the price 24h ago, which is what ``priceChange`` is relative to).
        """
        try:
            raw = self.get_tickers(delay)
            if not isinstance(raw, dict) or not self.is_success(raw):
                return []

            normalized = []
            for symbol, ctx in raw.items():
                # Legacy allMids cache rows (value = price string) are
                # tolerated so a stale cache can never poison the schema.
                if isinstance(ctx, str):
                    ctx = {'midPx': ctx}
                if not isinstance(ctx, dict):
                    continue
                try:
                    mid = float(ctx.get('midPx') or 0)
                    prev = float(ctx.get('prevDayPx') or 0)
                    change = mid - prev
                    impact = ctx.get('impactPxs') or []
                    # Display names are native bases, including multiplier prefixes.
                    pair = self.clean_symbol(self._display_symbol(symbol))
                    if pair and not pair.endswith('USD'):
                        pair += 'USD'
                    rec = {
                        'symbol': pair,
                        'lastPrice': mid,
                        'bidPrice': float(impact[0]) if impact else 0,
                        'askPrice': float(impact[1]) if len(impact) > 1 else 0,
                        'openPrice': prev,
                        'highPrice': 0,
                        'lowPrice': 0,
                        'volume': float(ctx.get('dayBaseVlm') or 0),
                        'quoteVolume': float(ctx.get('dayNtlVlm') or 0),
                        'priceChange': change,
                        'priceChangePercent': (change / prev * 100) if prev else 0,
                        'timestamp': int(time.time() * 1000), 'count': 0
                    }
                    # A delisted or unpriced market must not gain a funding quote.
                    if 0 < mid < float('inf') and self.dex.lower() in ('', 'xyz'):
                        self._attach_ticker_funding(
                            rec, ctx.get('funding'), ctx.get('nextFundingTime'), ctx.get('markPx'))
                    normalized.append(rec)
                except (AttributeError, TypeError, ValueError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=500, delay=-1):
        """Get recent market trades"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self._native_symbol(common.get_token_name(symbol) or symbol)}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Get normalized market trades"""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            
            trades = response if isinstance(response, list) else []
            normalized = []
            for trade in trades[:limit]:
                try:
                    side = trade.get('side', '')
                    is_buyer_maker = (side.lower() in ('sell', 's', 'a'))
                    normalized.append({
                        'price': float(trade.get('px', 0)),
                        'quantity': float(trade.get('sz', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Get klines/candlestick data"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message

            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time) if start_time else None
            end_ms = self._to_ms(end_time) if end_time else None

            # Hyperliquid API requires startTime/endTime as integers.
            # If neither is provided, default to a window of (limit * tf_ms)
            # ending "now" so the request doesn't 422.
            if not start_ms and not end_ms:
                end_ms = int(time.time() * 1000)
                tf_ms = _TF_MS.get(native_tf, 3_600_000)
                start_ms = end_ms - tf_ms * limit

            params = {
                'symbol': self._native_symbol(symbol),
                'interval': native_tf,
                'startTime': start_ms,
                'endTime': end_ms,
            }

            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Get normalized klines"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message

            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time) if start_time else None
            end_ms = self._to_ms(end_time) if end_time else None

            # Hyperliquid API requires integer startTime/endTime.
            # Default to a window of (limit * tf_ms) ending "now" if neither
            # value was supplied — otherwise the API rejects the request with
            # a 422 "Failed to deserialize" error.
            if not start_ms and not end_ms:
                end_ms = int(time.time() * 1000)
                tf_ms = _TF_MS.get(native_tf, 3_600_000)
                start_ms = end_ms - tf_ms * limit

            params = {
                'symbol': self._native_symbol(symbol),
                'interval': native_tf,
                'startTime': start_ms,
                'endTime': end_ms,
            }

            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message

            candles = response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                ts = int(c.get('t', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('o', 0)),
                    float(c.get('h', 0)),
                    float(c.get('l', 0)),
                    float(c.get('c', 0)),
                    float(c.get('v', 0)),
                    0.0,  # quote volume
                    int(c.get('n', 0))  # trades count
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
        """Get account wallet balance"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'user': self.api_key}
            response = self.session_auth.get_wallet_balance(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Get all open positions"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'user': self.api_key}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            # Hyperliquid's clearinghouseState wraps each position under
            # ``assetPositions[i].position``, and leverage lives under
            # ``position.leverage.{value,type}``. We flatten inline before
            # calling the shared helper so it stays flat-in/flat-out.
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('assetPositions',)],
            )
            flat = []
            for e in records:
                if not isinstance(e, dict):
                    continue
                p = e.get('position')
                if not isinstance(p, dict):
                    continue
                lev = p.get('leverage') or {}
                lev_val = lev.get('value') if isinstance(lev, dict) else None
                lev_type = lev.get('type') if isinstance(lev, dict) else ''
                flat.append({
                    **p,
                    'leverageValue': lev_val,
                    'marginModeType': lev_type,
                })
            out = []
            for r in flat:
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('coin',),
                        # Builder-dex positions report ``xyz:NVDA``; the
                        # unified schema carries the bare name.
                        symbol_prefix=(self.dex + ':') if self.dex else '',
                        size_keys=('szi',),
                        side_from_sign=True,
                        entry_keys=('entryPx',),
                        mark_keys=('markPx', 'mark_price'),
                        leverage_keys=('leverageValue',),
                        pnl_keys=('unrealizedPnl', 'unrealisedPnl'),
                        liq_keys=('liquidationPx',),
                        notional_keys=('positionValue', 'value', 'notional'),
                        margin_mode_keys=('marginModeType',),
                        margin_mode_map={'cross': 'cross', 'isolated': 'isolated'},
                        ts_keys=('updatedTime', 'updateTime', 'timestamp'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Get historical position/PnL data"""
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'user': self.api_key}
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                # ``userFills`` has no dex parameter — it returns every fill
                # for the wallet. Keep only this dex's coins when scoped to
                # a builder dex.
                if self.dex and isinstance(response, list):
                    prefix = f"{self.dex.lower()}:"
                    response = [f for f in response
                                if str(f.get('coin', '')).lower().startswith(prefix)]
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, margin_mode='cross'):
        """Set leverage for a symbol.

        ``margin_mode`` selects cross (default) or isolated. Builder-dex
        SDKs override the default to read the market's own mode, because a
        builder dex marks many markets isolated-only.
        """
        try:
            asset_id = self._get_asset_id(symbol)
            if asset_id is None:
                raise Exception(f"Unknown symbol: {symbol}")

            params = {
                'asset_id': asset_id,
                'leverage': int(leverage),
                'is_cross': str(margin_mode).lower() != 'isolated'
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None):
        """Place a new order"""
        try:
            asset_id = self._get_asset_id(symbol)
            if asset_id is None:
                raise Exception(f"Unknown symbol: {symbol}")
            
            if clientOid is None:
                # Hyperliquid requires a cloid of exactly "0x" + 32 hex
                # characters (a 128-bit value). A free-form string such as
                # "LIMITBTC10..." is rejected by the venue, so generate a
                # proper random 128-bit hex id.
                clientOid = '0x' + os.urandom(16).hex()
            
            is_buy = (side.upper() in ('BUY', 'B'))
            
            # Map force to Hyperliquid time-in-force
            tif_map = {'post_only': 'Alo', 'gtc': 'Gtc', 'ioc': 'Ioc', 'fok': 'Fok'}
            tif = tif_map.get(force.lower(), 'Gtc')
            
            params = {
                'asset_id': asset_id,
                'is_buy': is_buy,
                'size': common.float_to_str(size),
                'price': common.float_to_str(price),
                'reduce_only': reduce,
                'order_type': {'limit': {'tif': tif}},
                'cloid': clientOid
            }
            
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            # The venue's rejections (insufficient margin, position size,
            # …) are classified by EXCHANGE_INFO['exceptions'] — routing
            # them through log_error keeps one taxonomy for every venue
            # message and records the precise class for the caller.
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Get open orders for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'user': self.api_key}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                # Filter by symbol if needed
                if symbol and isinstance(response, list):
                    asset_id = self._get_asset_id(symbol)
                    wanted = self._asset_key(symbol)
                    response = [
                        o for o in response
                        if self._asset_key(o.get('coin', '')) == wanted
                        or o.get('asset') == asset_id
                    ]
                
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Get order details"""
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            all_orders = self.get_pending_orders(symbol, -1)
            if not self.is_success(all_orders):
                raise Exception(all_orders)
            
            # Find order by ID or client OID
            for order in all_orders:
                if orderId and str(order.get('oid')) == str(orderId):
                    return order
                if clientOid and order.get('cloid') == clientOid:
                    return order
            
            raise Exception("Order not found")
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order"""
        try:
            asset_id = self._get_asset_id(symbol)
            if asset_id is None:
                raise Exception(f"Unknown symbol: {symbol}")
            
            if not orderId and not clientOid:
                raise Exception("Need orderId or clientOid")
            
            # Get order ID if only clientOid provided
            if not orderId:
                order = self.get_order(symbol, None, clientOid, -1)
                if self.is_success(order):
                    orderId = order.get('oid')
            
            params = {'asset_id': asset_id, 'order_id': orderId}
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            # "not found" is classified by EXCHANGE_INFO['exceptions'];
            # everything else is transient and sleeps.
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel all orders for a symbol"""
        try:
            all_orders = self.get_pending_orders(symbol, -1)
            if not self.is_success(all_orders):
                return self.error_message
            
            for order in all_orders:
                order_id = order.get('oid')
                if order_id:
                    self.cancel_order(symbol, order_id)
                    sleep(0.1)
            
            return {'status': 'ok', 'message': f'Cancelled {len(all_orders)} orders'}
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all orders across all symbols"""
        try:
            params = {'user': self.api_key}
            all_orders = self.session_auth.get_open_orders(params)
            if not self.is_success(all_orders):
                return self.error_message
            
            cancelled = 0
            for order in all_orders:
                coin = order.get('coin', '')
                order_id = order.get('oid')
                if coin and order_id:
                    result = self.cancel_order(coin, order_id)
                    if self.is_success(result):
                        cancelled += 1
                    sleep(0.1)
            
            return {'status': 'ok', 'message': f'Cancelled {cancelled} orders'}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Modify an existing order"""
        try:
            asset_id = self._get_asset_id(symbol)
            if asset_id is None:
                raise Exception(f"Unknown symbol: {symbol}")
            
            if not orderId and not clientOid:
                raise Exception("Need orderId or clientOid")

            # Fetch the existing order so we preserve its direction and
            # reduce-only intent. Hardcoding is_buy=True / reduce_only=False
            # would flip a reduce-only SELL close into an opening BUY.
            order = self.get_order(symbol, orderId, clientOid, -1)
            if not self.is_success(order):
                raise Exception(order)
            if not orderId:
                orderId = order.get('oid')
            # Hyperliquid encodes side as "B" (bid/buy) or "A" (ask/sell).
            is_buy = str(order.get('side', 'B')).upper() in ('B', 'BUY')
            reduce_only = bool(order.get('reduceOnly', False))

            params = {
                'order_id': orderId,
                'asset_id': asset_id,
                'is_buy': is_buy,
                'size': common.float_to_str(newSize),
                'price': common.float_to_str(newPrice),
                'reduce_only': reduce_only,
                'order_type': {'limit': {'tif': 'Gtc'}}
            }
            
            response = self.session_auth.modify_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
        """Place limit order with retry loop"""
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
            sleep(1)
        return placeOrder

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        """Fill order with price chasing"""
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

    def loop_cancel(self, symbol, orderid):
        """Cancel order with retry loop"""
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = order.get('status', '')
                if status in ['filled', 'canceled', 'rejected']:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel orders on one side"""
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        
        if orders_id == [] or orders_id is None:
            orders_id = []
            for single_order in all_order:
                order_coin = single_order.get('coin', '')
                # Hyperliquid encodes side as "B" (bid/buy) or "A" (ask/sell);
                # map to canonical BUY/SELL before comparing.
                raw_side = str(single_order.get('side', '')).upper()
                order_side = {'B': 'BUY', 'A': 'SELL'}.get(raw_side, raw_side)
                order_reduce = single_order.get('reduceOnly', False)
                order_price = float(single_order.get('limitPx', 0))
                order_id = single_order.get('oid')

                if order_coin != symbol and self._asset_key(order_coin) != self._asset_key(symbol):
                    continue
                if order_side != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if order_price == skip_price:
                    continue
                orders_id.append(order_id)
        
        if orders_id != []:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Open position with limit order"""
        side = "Buy" if is_long else "Sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('response', {}).get('data', {}).get('statuses', [{}])[0].get('resting', {}).get('oid'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['filled', 'open']:
                    break
                elif status in ['canceled', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        """Close position with limit order"""
        side = "Sell" if is_long else "Buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('response', {}).get('data', {}).get('statuses', [{}])[0].get('resting', {}).get('oid'))
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['filled', 'open']:
                    break
                elif status in ['canceled', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    @staticmethod
    def order_normalize(raw):
        """Normalize Hyperliquid order response to unified dict.

        Input:  flat dict {oid, limitPx, status, ...}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        oid = raw.get("oid")
        if oid is None:
            return None
        return {
            "orderId": oid,
            "avgPrice": raw.get("limitPx"),
            "status": raw.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open position with aggressive fill"""
        side = "Buy" if is_long else "Sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            
            order_data = placeOrder.get('response', {}).get('data', {}).get('statuses', [{}])[0]
            order_id = order_data.get('resting', {}).get('oid') if order_data.get('resting') else None
            
            if not order_id:
                return orderStatus
            
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'filled':
                    return orderStatus
                elif status in ['canceled', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('limitPx', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close position with aggressive fill"""
        side = "Sell" if is_long else "Buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            
            order_data = placeOrder.get('response', {}).get('data', {}).get('statuses', [{}])[0]
            order_id = order_data.get('resting', {}).get('oid') if order_data.get('resting') else None
            
            if not order_id:
                return orderStatus
            
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'filled':
                    return orderStatus
                elif status in ['canceled', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('limitPx', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus


if __name__ == "__main__":
    import env

HyperliquidFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO