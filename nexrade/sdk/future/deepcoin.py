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
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.deepcoin import DeepcoinFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Deepcoin bar whitelist: 1m..30m lowercase, H/D/W/M/Y uppercase.
# No 3m / 2h / 6h / 8h — the venue rejects them (code 51 range error).
_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '4h': '4H', '12h': '12H',
    '1d': '1D', '1w': '1W', '1M': '1M', '1y': '1Y',
}

# USDT-linear product group; coin-margined swaps use 'Swap' instead.
_PRODUCT_GROUP = 'SwapU'

# Cancel-all body uses PascalCase keys (unlike the camelCase everywhere else).
_MARGIN_MODE_FLAG = {'cross': 1, 'isolated': 0}

# Order terminal states (no 'mmp_canceled' on Deepcoin).
_ORDER_CLOSED_STATES = ('canceled', 'filled')

# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. Deepcoin wraps errors in an OKX-style envelope
# {'code': '0', 'msg': '', 'data': {..., 'sCode': '24', 'sMsg': 'OrderNotFound'}}
# — per-item sCode/sMsg INSIDE data, so the full response dict is what the
# handler stringifies. sCode values are matched by exact code.
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'ctVal',  # base-asset units per contract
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
        '24': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '31': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '36': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '100010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '44': (INVALID_SIZE, TRADE_ERROR),
        '49': (INVALID_PRICE, TRADE_ERROR),
        '194': (INVALID_SIZE, TRADE_ERROR),
        '195': (INVALID_SIZE, TRADE_ERROR),
        '199': (INVALID_LEVERAGE, TRADE_ERROR),
        'unsupportedAction': (NOT_SUPPORTED, TRADE_ERROR),
        'localIDNotExist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'no available': (NOT_SUPPORTED, TRADE_ERROR),
        'field is required': (OPERATION_FAILED, TRADE_ERROR),
        'not in acceptable range': (BAD_SYMBOL, TRADE_ERROR),
        'must be equal or lesser than': (INVALID_SIZE, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
    },
    # Bulk tickers work: /deepcoin/market/tickers?instType=SWAP returns the
    # full SWAP list (~450 instruments).
    'unsupported_methods': (),
}


class DeepcoinFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        from nexrade.sdk.base_future import BaseFuture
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
        self.testnet = config.get('testnet', False)  # No-op: Deepcoin has no testnet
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
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = DeepcoinFutureApi("", "", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = DeepcoinFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', True)

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        code = json.get('code')
        if code == '0' or code == 0:
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def reformat_symbol(self, symbol):
        """Map between canonical (``BTCUSDT``) and Deepcoin native (``BTC-USDT-SWAP``).

        Recognizing the native form too — i.e. stripping the dash suffix so
        downstream normalizers land on ``BTCUSDT`` instead of the bogus
        ``BTCUSDTSWAP`` that ``clean_symbol`` would otherwise produce.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper()
        if s.endswith('-SWAP'):
            # Native -> canonical (reverse mapping).
            return self.clean_symbol(s[:-len('-SWAP')])
        if '-' in s:
            return s
        return re.sub(r"(USDT|USDC|USD)$", r"-\1-SWAP", s)

    def unformat_symbol(self, symbol):
        """Deepcoin native ``BTC-USDT-SWAP`` -> canonical ``BTCUSDT``.

        Unlike ``reformat_symbol`` this is a pure inverse: it never appends a
        contract suffix, so it is safe to feed a symbol that is already
        canonical (``BTCUSDT`` -> ``BTCUSDT``). Position normalizers use this
        as the ``symbol_fn`` hook.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper()
        if s.endswith('-SWAP'):
            s = s[:-len('-SWAP')]
        return self.clean_symbol(s)

    def _product_group(self, symbol=None):
        """'SwapU' for USDT-margined (default), 'Swap' for coin-margined."""
        s = str(symbol or '').upper()
        if s.endswith('-SWAP') and re.search(r"-USD$", s[:-len('-SWAP')]):
            return 'Swap'
        return _PRODUCT_GROUP

    # ── Market data ───────────────────────────────────────────────────────────

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # Deepcoin caps sz at 400 (code 51 beyond that) and returns only
            # the levels that exist anyway — clamp instead of failing.
            sz = max(1, min(int(limit), 400))
            params = {'instId': re_symbol, 'sz': str(sz)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=150):
        try:
            re_symbol = self.reformat_symbol(symbol)
            sz = max(1, min(int(limit), 400))
            params = {'instId': re_symbol, 'sz': str(sz)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            # Unlike OKX, Deepcoin's books `data` is a flat dict
            # {'bids': [...], 'asks': [...]} — NOT a single-element list.
            data = response.get('data') or {}
            if isinstance(data, list):
                data = data[0] if data else {}
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                if isinstance(data, list):
                    data = data[0] if data else {}
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            return 0
        except Exception as e:
            self.log_error(e)
            return 0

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
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                if isinstance(data, list):
                    data = data[0] if data else {}
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP"}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Deepcoin swap tickers use ``instId`` like ``BTC-USDT-SWAP`` and OKX
        short field names (``last``, ``bidPx``, ``askPx``, ``open24h``,
        ``high24h``, ``low24h``, ``vol24h``, ``volCcy24h``). The shared helper
        strips ``-`` from symbols via ``clean_symbol``, so the native form is
        converted to canonical first.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                native = r.get('instId') or r.get('symbol')
                if native:
                    r = {**r, 'symbol': self.reformat_symbol(native)}
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol',),
                    high_keys=('highPrice', 'high24h', 'high'),
                    low_keys=('lowPrice', 'low24h', 'low'),
                    vol_keys=('volume', 'vol24h', 'volCcy24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'volCcy24h', 'vol24h', 'qv'),
                    ts_keys=('ts', 'timestamp', 't'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # trades REQUIRE productGroup ('SwapU' linear / 'Swap' coin-margined)
            params = {'instId': re_symbol, 'productGroup': self._product_group(re_symbol), 'limit': str(min(int(limit), 500))}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Deepcoin wraps trades in `{'code': '0', 'data': [...]}` with fields
        ``px`` / ``sz`` / ``side`` / ``ts`` (OKX naming).

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('px', trade.get('price', trade.get('p', 0))))
                    quantity = float(trade.get('sz', trade.get('qty', trade.get('size', 0))))
                    timestamp = int(trade.get('ts', trade.get('time', trade.get('timestamp', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's' or side == 'ask')

                    normalized.append({
                        'price': price,
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": timeframe,
                "after": str(end_time),
                "limit": str(min(int(limit), 1000)),
            }
            if start_time:
                params["before"] = str(start_time)
            response = self.session_unauth.get_candlesticks(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": native_tf,
                "limit": str(min(int(limit), 1000)),
            }
            if start_ms:
                params["before"] = str(int(start_ms))
            if end_ms:
                params["after"] = str(int(end_ms))
            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                # Deepcoin candle fields: [ts, o, h, l, c, vol, volCcy].
                # vol (index 5) is contract count; volCcy (index 6) is the
                # base-currency amount — used as unified "volume" to match
                # the base-volume convention across this repo's SDKs.
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Fetch current funding rate for a USDT-margined swap.

        Endpoint requires ``instType`` in {'SwapU','Swap'} (product groups —
        plain 'SWAP' is rejected with code 51). Response::

            {"code": "0", "data": {"current_fund_rates": [
                {"instrumentId": "BTCUSDT", "fundingRate": 0.00017994}]}}

        or ``error_message`` on failure.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instType': self._product_group(re_symbol), 'instId': re_symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.00017994, "next_funding_time": 0,
             "mark_price": 0.0}

        or ``self.error_message`` on failure.

        The current-rate routes hang on a venue-side funding service that
        has outage windows (nginx 502s after ~10s, or code 50 with the
        upstream timeout leaked in ``msg``). ``fund-rate/history`` is served
        independently of that service, so on current-rate failure the latest
        settled row — at most one 8h period old in normal operation — is
        returned instead.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if self.is_success(raw):
                data = raw.get('data') or {}
                rates = data.get('current_fund_rates', []) if isinstance(data, dict) else []
                if rates:
                    item = rates[0]
                    return {
                        'funding_rate': float(item.get('fundingRate', 0)),
                        'next_funding_time': 0,
                        'mark_price': 0.0,
                    }
            # Fallback: last settled rate from history (latest-first rows).
            re_symbol = self.reformat_symbol(symbol)
            hist = self.session_unauth.get_funding_rate_history(
                {'instType': self._product_group(re_symbol), 'instId': re_symbol})
            if self.is_success(hist):
                rows = (hist.get('data') or {}).get('rows') or []
                if rows:
                    return {
                        'funding_rate': float(rows[0].get('rate', 0)),
                        'next_funding_time': 0,
                        'mark_price': 0.0,
                    }
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP"}
            response = self.session_unauth.get_instruments(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Live swaps keyed by the unified symbol (BTCUSDT — the native
        BTC-USDT-SWAP loses its suffix). ``instId`` inside the entry carries
        the native form to send back.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.okx.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('-SWAP', '').replace('-', '').replace('_', '')

        def _process_symbol_info(info, inst_id):
            tick_sz = info.get('tickSz') or '0'
            lot_sz = info.get('lotSz') or '0'
            min_sz = info.get('minSz') or '0'
            ct_val = info.get('ctVal') or '0'
            max_mkt_sz = info.get('maxMktSz') or '0'
            try:
                price_precision = common.get_precision_float(float(tick_sz)) if float(tick_sz) > 0 else 0
            except Exception:
                price_precision = 0
            try:
                qty_precision = common.get_precision_float(float(lot_sz)) if float(lot_sz) > 0 else 0
            except Exception:
                qty_precision = 0
            return {
                "instId": inst_id,
                "pricePrecision": price_precision,
                "qtyPrecision": qty_precision,
                "minStepPrice": float(tick_sz) if tick_sz else 0,
                "minStepQty": float(lot_sz) if lot_sz else 0,
                "sizeMultiplier": float(ct_val) * float(lot_sz) if ct_val and lot_sz and float(ct_val) > 0 and float(lot_sz) > 0 else 0,
                "mintradeUSDT": 5.0,
                "minLever": 1,
                "maxLever": int(float(info.get('lever') or 1)),
                "maxtradingQty": float(max_mkt_sz) if max_mkt_sz and max_mkt_sz != '0' else None,
                "ctVal": float(ct_val) if ct_val else 0,
                "minSz": float(min_sz) if min_sz else 0,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('state') and info['state'] != 'live':
                    continue
                if info.get('instType') and info['instType'] != 'SWAP':
                    continue
                inst_id = info.get('instId') or ''
                key = _precision_key(inst_id)
                if not key:
                    continue
                try:
                    yield key, inst_id, _process_symbol_info(info, inst_id)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']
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

    # ── Account & positions ───────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SWAP'}
            response = self.session_auth.get_balances(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SWAP'}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(''), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.

        Deepcoin ``get_positions`` rows look like::

            {"instType": "SWAP", "mgnMode": "cross",
             "instId": "DOGE-USDT-SWAP", "posId": "1001110099878275",
             "posSide": "long", "pos": "20", "avgPx": "0.18408",
             "lever": "75", "liqPx": "0.00001", "useMargin": "0.049088",
             "mrgPosition": "merge", "ccy": "USDT",
             "uTime": "1760709419000", "cTime": "1760709419000"}

        ``instId`` is the native ``DOGE-USDT-SWAP``; ``unformat_symbol``
        strips the contract suffix so the record joins the canonical
        ``DOGEUSDT`` used by every other SDK. ``useMargin`` is the posted
        collateral, not notional, so notional is left to the shared key list
        (Deepcoin publishes no notional field — it stays 0 rather than
        reporting collateral as position value).
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(raw, candidate_paths=[('data',)])
            out = []
            for r in records:
                try:
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instId', 'symbol'),
                        symbol_fn=self.unformat_symbol,
                        size_keys=('pos', 'positionAmt'),
                        side_keys=('posSide', 'side'),
                        side_from_sign=False,
                        entry_keys=('avgPx', 'avgPrice'),
                        mark_keys=('markPx', 'markPrice', 'mark_price'),
                        leverage_keys=('lever', 'leverage'),
                        pnl_keys=('upl', 'unrealizedPnl', 'unrealizedPL'),
                        liq_keys=('liqPx', 'liquidationPrice'),
                        notional_keys=(),
                        margin_mode_keys=('mgnMode', 'marginMode'),
                        ts_keys=('uTime', 'cTime', 'updateTime', 'update_time'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_my_trades(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SWAP', 'limit': str(min(int(limit), 100))}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['begin'] = str(startTime)
            if endTime:
                params['end'] = str(endTime)
            response = self.session_auth.get_fills(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), self._user_key(symbol), response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Orders ────────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', symbol)
        return f"{cleaned}{random_suffix}"

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            re_symbol = self.reformat_symbol(symbol)
            ord_type = orderType.lower()
            if ord_type == 'limit' and force in ('post_only', 'fok', 'ioc'):
                ord_type = force
            # Deepcoin ordType whitelist: limit / market / post_only / ioc / TPSL.
            if ord_type == 'fok':
                ord_type = 'ioc'

            if clientOid is None:
                clientOid = self.create_client_oid(symbol)

            params = {
                "instId": re_symbol,
                "tdMode": marginMode,
                "side": side.lower(),
                "ordType": ord_type,
                "sz": common.float_to_str(size),
                "clOrdId": clientOid,
            }
            if ord_type != 'market':
                params['px'] = common.float_to_str(price)

            if hedged:
                if reduce:
                    params['posSide'] = 'short' if side.lower() == 'buy' else 'long'
                else:
                    params['posSide'] = 'long' if side.lower() == 'buy' else 'short'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                data = response.get('data', [])
                if isinstance(data, list) and data and str(data[0].get('sCode', '0')) != '0':
                    # Per-item failure: envelope code is '0' but sCode != '0'.
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {"instId": re_symbol}
            if orderId is not None:
                params['ordId'] = str(orderId)
            elif clientOid is not None:
                params['clOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response) and response.get('data'):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            # Not in the live book — try the finished-orders endpoint.
            response = self.session_auth.get_finish_order(params)
            if self.is_success(response) and response.get('data'):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP"}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_pending_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(f"hist-{symbol}"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP", "limit": str(min(int(limit), 100))}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['begin'] = str(startTime)
            if endTime:
                params['end'] = str(endTime)
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(f"hist-{symbol}"), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {"instId": re_symbol}
            if orderId is not None:
                params['ordId'] = str(orderId)
            elif clientOid is not None:
                params['clOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                data = response.get('data')
                if isinstance(data, dict) and str(data.get('sCode', '0')) != '0':
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        try:
            # batch-cancel-order takes {'OrderSysIDs': [...]} — a flat list of
            # exchange order ids, no per-item instId.
            ids = orderId if orderId else clientOid
            if not ids:
                raise Exception("Null Id and Oid")
            params = {"OrderSysIDs": [str(oid) for oid in ids]}
            response = self.session_auth.batch_cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbol=None, marginMode='cross'):
        """Cancel all open swap orders via /trade/swap/cancel-all.

        PascalCase body: {InstrumentID, ProductGroup, IsCrossMargin (1=cross,
        0=isolated), IsMergeMode (1=merged, 0=split)}. When ``symbol`` is
        omitted, every pending order is batch-cancelled per instrument instead
        (the endpoint requires an InstrumentID).
        """
        try:
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params = {
                    "InstrumentID": re_symbol,
                    "ProductGroup": self._product_group(re_symbol),
                    "IsCrossMargin": _MARGIN_MODE_FLAG.get(marginMode, 1),
                    "IsMergeMode": 1,
                }
                response = self.session_auth.swap_cancel_all(params)
                if self.is_success(response):
                    return response
                raise Exception(response)
            pending = self.get_pending_orders()
            if not self.is_success(pending):
                raise Exception(pending)
            orders = pending.get('data', [])
            # Group pending orders by instrument, then batch-cancel each.
            by_inst = {}
            for o in orders:
                inst = o.get('instId')
                if inst and o.get('ordId'):
                    by_inst.setdefault(inst, []).append(str(o['ordId']))
            results = []
            for inst, ids in by_inst.items():
                for i in range(0, len(ids), 20):
                    chunk = ids[i:i + 20]
                    result = self.session_auth.batch_cancel_order({"OrderSysIDs": chunk})
                    if self.is_success(result):
                        results.extend(result.get('data', []))
            return {"code": "0", "data": results, "msg": ""}
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross', posSide=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "lever": str(leverage),
                "mgnMode": marginMode,
                "mrgPosition": "merge",
            }
            if posSide:
                params['posSide'] = posSide
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                data = response.get('data')
                if isinstance(data, dict) and str(data.get('sCode', '0')) != '0':
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Replace a live order via /trade/replace-order.

        Deepcoin's modify body differs from OKX amend: {OrderSysID, price,
        volume} (lowercase price/volume, PascalCase id).
        """
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {}
            if orderId is not None:
                params['OrderSysID'] = str(orderId)
            else:
                params['OrderSysID'] = str(clientOid)
            if newPrice is not None:
                params['price'] = common.float_to_str(newPrice)
            if newSize is not None:
                params['volume'] = common.float_to_str(newSize)
            response = self.session_auth.replace_order(params)
            if self.is_success(response):
                data = response.get('data')
                if isinstance(data, dict) and str(data.get('sCode', '0')) != '0':
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Position lifecycle loops ──────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                data = order.get('data')
                records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
                if records:
                    state = records[0].get('state')
                    if state in _ORDER_CLOSED_STATES:
                        break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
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
            for single_order in all_order.get('data', []):
                if single_order.get('instId') not in (symbol, re_symbol):
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                pos_side = single_order.get('posSide', '')
                if pos_side in ('long', 'short'):
                    # Hedge mode: reduce intent is encoded in the leg.
                    is_buy = single_order.get('side', '').lower() == 'buy'
                    order_reduce = (pos_side == 'short' and is_buy) or (pos_side == 'long' and not is_buy)
                else:
                    # Net mode: a SELL reduces the long on its own.
                    order_reduce = (single_order.get('side', '').upper() == 'SELL')
                if order_reduce != reduce:
                    continue
                px = single_order.get('px') or '0'
                if float(px) == skip_price:
                    continue
                orders_id.append(single_order['ordId'])
        if orders_id != []:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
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
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'gtc'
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

    def _extract_field(self, response, key, default=None):
        try:
            data = response['data']
            records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            return records[0].get(key, default)
        except Exception:
            return default

    def _await_order_place(self, symbol, qty, side, reduce, price_precision, is_long, placeOrder, reprice_fn):
        """Shared fill-wait loop for open/close position helpers."""
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                return self.skip_message
            if placeOrder == self.error_message:
                return self.error_message
            sleep(1)
            ord_id = self._extract_field(placeOrder, 'ordId')
            if ord_id is None:
                placeOrder = reprice_fn()
                continue
            orderStatus = self.get_order(symbol, ord_id)
            if self.is_success(orderStatus):
                state = self._extract_field(orderStatus, 'state')
                if state in ('live', 'partially_filled', 'filled'):
                    return orderStatus
                elif state in _ORDER_CLOSED_STATES:
                    placeOrder = reprice_fn()
                    continue
                tempPrice = self.get_price(symbol, reduce if is_long else not reduce)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur_px = self._extract_field(orderStatus, 'px') or ''
                if cur_px and float(tempPrice) != float(cur_px):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), ord_id, None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        reprice = lambda: self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)  # noqa: E731
        return self._await_order_place(symbol, qty, side, reduce, price_precision, is_long, placeOrder, reprice)

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        reprice = lambda: self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)  # noqa: E731
        return self._await_order_place(symbol, qty, side, reduce, price_precision, is_long, placeOrder, reprice)

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        reprice = lambda: self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)  # noqa: E731
        return self._await_order_place(symbol, qty, side, reduce, price_precision, is_long, placeOrder, reprice)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        reprice = lambda: self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)  # noqa: E731
        return self._await_order_place(symbol, qty, side, reduce, price_precision, is_long, placeOrder, reprice)

    @staticmethod
    def order_normalize(raw):
        """Normalize Deepcoin order response to unified dict.

        Input:  raw result from get_order / open_position_fill /
                close_position_limit, e.g. {code, msg, data: [{ordId, avgPx, state, ...}]}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        try:
            data = raw.get("data")
            records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            item = records[0] if records else {}
        except (IndexError, TypeError, AttributeError):
            return None
        if not isinstance(item, dict) or "ordId" not in item:
            return None
        return {
            "orderId": item.get("ordId"),
            "avgPrice": item.get("avgPx"),
            "status": item.get("state"),
        }

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP", "limit": str(limit)}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['begin'] = str(startTime)
            if endTime:
                params['after'] = str(endTime)
            response = self.session_auth.get_positions_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

DeepcoinFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
