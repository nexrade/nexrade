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
import re
import random
from nexrade.api.htx import HTXFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# HTX linear-swap kline periods: 1min/5min/15min/30min/60min/4hour/1day/
# 1week/1mon. HTX has NO 3min/2hour/6hour/12hour periods, so they are
# intentionally absent (must match get_klines' own map or normalize would
# accept a timeframe that get_klines then sends raw and HTX rejects).
_TIMEFRAME_MAP = {
    '1m': '1min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '60min', '4h': '4hour',
    '1d': '1day', '1w': '1week', '1M': '1mon',
}


class HTXFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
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
        self.session_unauth = HTXFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = HTXFutureApi(self.api_key, self.secret, "", self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def reformat_symbol(self, symbol):
        """HTX uses BTC-USDT format. Convert from canonical BTCUSDT."""
        if not symbol:
            return symbol
        if '-' in symbol:
            return symbol
        return re.sub(r'(USDT|USDC|USD)$', r'-\1', symbol)

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if json.get('status') == 'ok':
            return True
        if json.get('code') == 200:
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        if self.is_show_error:
            mess = f"*ERROR* {func} | {error}"
            if html_error := self.extract_html_error(error):
                mess += f" | html_error={html_error}"
            if params:
                mess += f" | params={params}"
            self.log(mess)
        if func == 'get_price':
            return 0
        elif func == 'get_bid_ask':
            return 0, 0
        elif func == 'get_balance':
            return 0, 0
        elif func == 'place_order':
            err = str(error).lower()
            if 'insufficient' in err:
                return self.skip_message
            if 'no position' in err:
                return self.skip_message
            if 'position size is zero' in err:
                return self.skip_message
            if 'less than the minimum' in err:
                return self.skip_message
            if 'minimum order' in err:
                return self.skip_message
        elif func in ('cancel_order', 'cancel_orders'):
            err = str(error).lower()
            if 'not found' in err or 'order does not exist' in err:
                return self.skip_message
        if not self.debug:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    # ── Position ──────────────────────────────────────────────────────────

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''), response, 30)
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
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('data',)],
            )
            out = []
            for r in records:
                try:
                    # HTX: size is unsigned; side is explicit direction buy/sell.
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('contract_code',),
                        size_keys=('volume', 'hold_amount'),
                        side_from_sign=False,
                        side_keys=('direction',),
                        side_map={'buy': 'long', 'sell': 'short'},
                        entry_keys=('cost_open', 'open_avg_price', 'avg_price'),
                        mark_keys=('mark_price', 'last_price'),
                        leverage_keys=('lever_rate',),
                        pnl_keys=('profit_unreal',),
                        notional_keys=('position_value', 'value', 'notional'),
                        margin_mode_keys=('margin_mode', 'margin_type'),
                        ts_keys=('updated_at', 'update_time'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── Market Data ───────────────────────────────────────────────────────

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol, 'type': 'step0'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol, 'type': 'step0'}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            tick = response.get('tick', {})
            raw_bids = tick.get('bids', [])
            raw_asks = tick.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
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
            data = raw.get('data', {})
            return {
                'funding_rate': float(data.get('funding_rate', 0)),
                'next_funding_time': int(data.get('next_funding_time', 0)),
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
            params = {'contract_code': re_symbol, 'size': limit}
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        HTX Futures wraps trades in `{'ch': ..., 'data': [{'data': [...]}], 'ts': ...}`.
        Inner trade fields: {amount, direction, price, ts}.
        `direction`='sell' means taker sold, so buyer was the maker.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # HTX futures nests one level deeper than spot: `data` is a list of
            # batch objects, each with its own `data` list of trades. Flatten.
            trades = []
            batches = response.get('data', [])
            if isinstance(batches, list):
                for batch in batches:
                    if not isinstance(batch, dict):
                        continue
                    inner = batch.get('data')
                    if isinstance(inner, list):
                        trades.extend(inner)
                    else:
                        trades.append(batch)

            if not trades:
                return []

            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = None
                    direction = trade.get('direction')
                    if isinstance(direction, str):
                        is_buyer_maker = (direction.lower() == 'sell')

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('amount', trade.get('qty', 0))),
                        'timestamp': int(trade.get('ts', 0)),
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            response = self.session_unauth.get_merged(params)
            if self.is_success(response):
                tick = response.get('tick', {})
                ask_list = tick.get('ask') or []
                bid_list = tick.get('bid') or []
                if not ask_list or not bid_list:
                    return 0
                bid = float(bid_list[0])
                ask = float(ask_list[0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from merged tick. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            response = self.session_unauth.get_merged(params)
            if self.is_success(response):
                tick = response.get('tick', {})
                ask_list = tick.get('ask') or []
                bid_list = tick.get('bid') or []
                if not ask_list or not bid_list:
                    return 0, 0
                bid = float(bid_list[0])
                ask = float(ask_list[0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Trading ───────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            re_symbol = self.reformat_symbol(symbol)
            order_price_type = 'post_only' if force == 'post_only' else 'limit'
            if orderType == 'market':
                order_price_type = 'optimal_5'
            elif force == 'gtc':
                order_price_type = 'limit'
            if clientOid is None:
                prefix = 'MARKET' if orderType == 'market' else 'LIMIT'
                clientOid = prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol) + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            client_order_id = int(re.sub(r'\D', '', clientOid)[-15:] or common.random_digits(10))
            params = {
                'contract_code': re_symbol,
                'volume': float(size),
                'direction': side.lower(),
                'order_price_type': order_price_type,
                'client_order_id': client_order_id,
            }
            if orderType != 'market':
                params['price'] = float(price)
            if hedged:
                # HTX docs: offset is required in hedge mode (open/close);
                # reduce_only is invalid there.
                params['offset'] = 'close' if reduce else 'open'
            else:
                # HTX docs: in one-way mode offset must be 'both' if filled;
                # reduce_only carries the close intent instead.
                params['offset'] = 'both'
                if reduce:
                    params['reduce_only'] = 1
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            if orderId:
                params['order_id'] = str(orderId)
            elif clientOid:
                params['client_order_id'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_detail(params)
            if self.is_success(response):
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
            params = {}
            if symbol:
                params['contract_code'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            if orderId:
                params['order_id'] = ','.join(str(x) for x in orderId) if isinstance(orderId, (list, tuple)) else str(orderId)
            elif clientOid:
                params['client_order_id'] = ','.join(str(x) for x in clientOid) if isinstance(clientOid, (list, tuple)) else str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            params = {}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contract_code': re_symbol, 'lever_rate': int(leverage)}
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contract_info(None)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers(None)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        HTX linear-swap ``/market/detail/batch_merged`` wraps records in
        ``{"status": "ok", "ticks": [...], "ts": ...}``. The symbol lives at
        ``contract_code`` (e.g. ``BTC-USDT``) — the shared helper strips ``-``
        via ``clean_symbol`` so the unified symbol is ``BTCUSDT``. HTX uses
        ``close`` for last price, ``amount`` for quote volume, and ``vol``
        for base volume.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[("ticks",), ("data",), ("result",)]
            )
            normalized = [
                self.normalize_ticker_record(
                    r,
                    symbol_keys=("symbol", "contract_code"),
                    last_keys=("lastPrice", "close", "last", "price"),
                    vol_keys=("volume", "vol", "amount", "v"),
                    quote_vol_keys=("quoteVolume", "amount", "trade_turnover",
                                    "volValue", "qv"),
                    ts_keys=("timestamp", "ts", "t"),
                    count_keys=("count", "n"),
                )
                for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        # HTX timeframe values: 1min, 5min, 15min, 30min, 60min, 4hour, 1day, 1week, 1mon
        tf_map = {
            '1m': '1min', '5m': '5min', '15m': '15min', '30m': '30min',
            '1h': '60min', '60m': '60min', '4h': '4hour',
            '1d': '1day', '1w': '1week', '1M': '1mon',
        }
        granularity = tf_map.get(timeframe, timeframe)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'contract_code': re_symbol,
                'period': granularity,
                'size': int(limit),
            }
            if start_time:
                params['from'] = int(int(start_time) / 1000)
            if end_time:
                params['to'] = int(int(end_time) / 1000)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c.get('id', 0))
                if ts < 10**12:
                    ts *= 1000
                close = float(c.get('close', 0))
                base_vol = float(c.get('amount', 0))
                # HTX linear-swap: amount = base currency, trade_turnover =
                # quote volume. 'vol' is contracts — it used to land in the
                # quoteVolume slot, corrupting it.
                quote_vol = c.get('trade_turnover')
                quote_vol = float(quote_vol) if quote_vol is not None else base_vol * close
                normalized.append([
                    ts,
                    float(c.get('open', 0)),
                    float(c.get('high', 0)),
                    float(c.get('low', 0)),
                    close,
                    base_vol,
                    quote_vol,
                    int(c.get('count', 0)),
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Swap contracts from the contract-details feed, keyed by the
        unified symbol (BTCUSDT — the native BTC-USDT loses its hyphen).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('-', '').replace('_', '')

        def _process_symbol_info(info, contract_code):
            price_tick = float(info.get('price_tick', 0))
            contract_size = float(info.get('contract_size', 0))
            return {
                'pricePrecision': common.get_precision_float(price_tick) if price_tick else 0,
                'qtyPrecision': 0,
                'minStepPrice': price_tick,
                'minStepQty': 1.0,
                'sizeMultiplier': contract_size,
                'mintradeUSDT': 5.0,
                'minLever': 1,
                'maxLever': 125,
                'maxtradingQty': None,
                'contractCode': contract_code,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                contract_code = info.get('contract_code')
                if not contract_code:
                    continue
                if info.get('contract_status') != 1:
                    continue
                if info.get('business_type') and info.get('business_type') != 'swap':
                    continue
                key = _precision_key(contract_code)
                if not key:
                    continue
                try:
                    yield key, contract_code, _process_symbol_info(info, contract_code)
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


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'margin_account': 'USDT'}
            response = self.session_auth.get_account_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    # ── Order management loops ────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        # HTX order status: 4 = partial-filled (STILL OPEN), 5 = partial-filled
        # then canceled, 6 = fully filled, 7 = canceled. Only 5/6/7 are terminal;
        # status 4 still needs cancelling.
        terminal_states = {5, 6, 7}
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                data = order.get('data') or []
                if isinstance(data, list) and data:
                    state = data[0].get('status')
                    if state in terminal_states:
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
        if orders_id == [] or orders_id is None:
            orders_id = []
            data = all_order.get('data', {})
            order_list = data.get('orders') if isinstance(data, dict) else data
            order_list = order_list or []
            re_symbol = self.reformat_symbol(symbol)
            for single_order in order_list:
                if single_order.get('contract_code') != re_symbol:
                    continue
                order_side = single_order.get('direction', '').upper()
                order_offset = single_order.get('offset', '')
                # Hedge mode marks a close with offset=='close'; one-way mode
                # uses offset=='both' + reduce_only=1. Honour both so reduce
                # orders are detected regardless of position mode.
                order_reduce = (order_offset == 'close') or bool(single_order.get('reduce_only', 0))
                if order_side != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price') or 0) == skip_price:
                    continue
                orders_id.append(single_order['order_id'])
        if orders_id:
            # HTX swap_cross_cancel accepts up to 10 comma-separated order_ids per call.
            for i in range(0, len(orders_id), 10):
                self.cancel_order(symbol, orders_id[i:i + 10])
            sleep(1)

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

    def _extract_order_id(self, place_order_response):
        data = place_order_response.get('data', {}) if isinstance(place_order_response, dict) else {}
        if isinstance(data, dict):
            return data.get('order_id') or data.get('order_id_str')
        return None

    def _extract_order_status(self, order_detail):
        data = order_detail.get('data') if isinstance(order_detail, dict) else None
        if isinstance(data, list) and data:
            return data[0].get('status'), data[0].get('price')
        if isinstance(data, dict):
            return data.get('status'), data.get('price')
        return None, None

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status, _ = self._extract_order_status(orderStatus)
                if status in [2, 3, 4, 6]:
                    break
                elif status in [5, 7]:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status, _ = self._extract_order_status(orderStatus)
                if status in [2, 3, 4, 6]:
                    break
                elif status in [5, 7]:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        # HTX has no native amend on linear swap; cancel then recreate is the fallback.
        try:
            cancel_resp = self.cancel_order(symbol, orderId, clientOid)
            if not self.is_success(cancel_resp):
                return self.error_message
            return cancel_resp
        except Exception as e:
            return self.log_error(e)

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

    @staticmethod
    def order_normalize(raw):
        """Normalize HTX order response to unified dict.

        Input:  nested dict {status, data: [{order_id, price, status}]} or {data: {...}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   HTX uses numeric status codes (6=fully filled). Data can be list or dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        # Data can be a list or a dict
        if isinstance(data, list) and len(data) > 0:
            item = data[0]
        elif isinstance(data, dict):
            item = data
        else:
            return None
        if not isinstance(item, dict) or "order_id" not in item:
            return None
        # Map numeric status to string
        status = item.get("status")
        _STATUS_MAP = {2: "submitted", 3: "open", 4: "partially_filled",
                       5: "partially_canceled", 6: "filled", 7: "canceled"}
        if isinstance(status, int):
            status = _STATUS_MAP.get(status, str(status))
        return {
            "orderId": item.get("order_id"),
            "avgPrice": item.get("price"),
            "status": status,
        }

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
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status, current_order_price = self._extract_order_status(orderStatus)
                if status == 6:  # filled
                    return orderStatus
                elif status in [5, 7]:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if current_order_price is not None and float(tempPrice) != float(current_order_price):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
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
            order_id = self._extract_order_id(placeOrder)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status, current_order_price = self._extract_order_status(orderStatus)
                if status == 6:
                    break
                elif status in [5, 7]:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if current_order_price is not None and float(tempPrice) != float(current_order_price):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'page_size': int(limit)}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            if startTime:
                params['start_time'] = int(startTime)
            if endTime:
                params['end_time'] = int(endTime)
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env
