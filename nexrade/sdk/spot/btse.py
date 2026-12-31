"""BTSE Spot v3.3. Public prices and sizes use BTSE's trading units."""
import math
import re
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import requests

from nexrade.api.btse import BtseSpotApi
from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
from nexrade.sdk.errors import (AUTHENTICATION, BAD_SYMBOL, INSUFFICIENT_FUNDS,
                                INVALID_ORDER, INVALID_PRICE, INVALID_SIZE,
                                ORDER_NOT_FOUND, TRADE_ERROR)
from nexrade.utils import common
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = 'btse'
_TIMEFRAME_MAP = {'1m': '1', '5m': '5', '15m': '15', '30m': '30', '1h': '60',
                  '4h': '240', '6h': '360', '1d': '1440', '1w': '10080', '1M': '43200'}
EXCHANGE_INFO = {
    'exchange': EXCHANGE, 'type': 'CEX', 'market_type': 'SPOT', 'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP, 'quantity_type': 'unit', 'contract_size_field': None,
    'unsupported_methods': ('get_history_orders', 'batch_place_orders'),
    'sentinels': {'get_price': 0, 'get_bid_ask': (0, 0), 'get_balance': (0, 0)},
    'exceptions': {
        'Missing BTSE API credentials': (AUTHENTICATION,),
        'MARKET_UNAVAILABLE': (BAD_SYMBOL, TRADE_ERROR),
        'INSUFFICIENT_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'ORDER_REJECTED': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_NOTFOUND': (ORDER_NOT_FOUND, TRADE_ERROR),
        'INVALID_SIZE': (INVALID_SIZE, TRADE_ERROR),
        'INVALID_PRICE': (INVALID_PRICE, TRADE_ERROR),
    },
}
_ERRORS = {1: 'MARKET_UNAVAILABLE', 8: 'INSUFFICIENT_BALANCE', 15: 'ORDER_REJECTED',
           16: 'ORDER_NOTFOUND', 300: 'INVALID_SIZE', 301: 'INVALID_SIZE', 302: 'INVALID_PRICE'}
_QUOTES = ('FDUSD', 'USDT', 'USDC', 'USD', 'BTC', 'ETH', 'EUR', 'GBP', 'JPY', 'INR',
           'AUD', 'CAD', 'CHF', 'HKD', 'NZD')
_MULTIPLIERS = {'K': 1000, 'M': 1000000, 'B': 1000000000}


def _number(value, default=0.0):
    try:
        if not isinstance(value, bool):
            n = float(value)
            if math.isfinite(n):
                return n
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def _identifier(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _status(row):
    value = row.get('status') if isinstance(row, dict) else None
    if isinstance(value, str) and value.isdecimal() and len(value) < 6:
        return int(value)
    return value if type(value) is int else None


def _pair(bid, ask):
    bid, ask = _number(bid), _number(ask)
    return (bid, ask) if 0 < bid < ask else (0.0, 0.0)


class BtseSpotSdk(Base):
    def __init__(self, config):
        super().__init__()
        BaseSpot.check_subclass(type(self))
        self.exchange = EXCHANGE
        self.market_type = 'SPOT'
        self.EXCHANGE_INFO = dict(EXCHANGE_INFO)
        self.EXCHANGE_INFO['exceptions'] = {**EXCHANGE_INFO['exceptions'], **(config.get('exceptions') or {})}
        self.api_key = config.get('api_key') or ''
        self.secret = config.get('secret') or ''
        self.timeout = config.get('timeout', 10)
        self.testnet = config.get('testnet', False)
        self.scraping = config.get('scraping', requests)
        self.proxies = config.get('proxies') or {}
        self.save_header = config.get('save_header', False)
        self.logger = config.get('logger')
        self.debug = config.get('debug', False)
        self.is_show_error = config.get('is_show_error', True)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.handle_error = config.get('handle_error') or self._default_handle_error
        self.delays = config.get('delays') or {}
        self.redis_cache = resolve_cache(config)
        options = dict(timeout=self.timeout, proxies=self.proxies, testnet=self.testnet,
                       save_header=self.save_header)
        self.session_unauth = BtseSpotApi(scraping=self.scraping, **options)
        self.session_auth = BtseSpotApi(api_key=self.api_key, secret=self.secret, **options)
        self.create_symbol_details = config.get('create_symbol_details', False)
        self._native_pairs = {}
        if self.create_symbol_details:
            self.load_symbols()

    def _cache_key(self):
        return super()._cache_key() + ('-testnet' if self.testnet else '')

    def reformat_symbol(self, symbol):
        """Use native listings first. Do not collapse K_HTX (1000 HTX) into HTX."""
        if not isinstance(symbol, str):
            return ''
        key = symbol.strip().upper()
        if key in self._native_pairs:
            return self._native_pairs[key]
        match = re.fullmatch(r'((?:[KMB]_)?[A-Z0-9]+)[_/-]([A-Z0-9]+)', key)
        if match:
            base, quote = match.groups()
            if quote not in _QUOTES and key not in self._native_pairs.values():
                return ''
        elif re.fullmatch('[A-Z0-9]+', key):
            quote = next((q for q in _QUOTES if key.endswith(q) and len(key) > len(q)), None)
            if not quote:
                return ''
            base = key[:-len(quote)]
        else:
            return ''
        if base == 'KHTX':
            base = 'K_HTX'
        return f'{base}-{quote}' if base != quote else ''

    def unformat_symbol(self, symbol):
        return self.clean_symbol(self.reformat_symbol(symbol))

    def is_success(self, response):
        if isinstance(response, list):
            return all(self.is_success(item) if isinstance(item, dict) else
                       isinstance(item, list) and len(item) >= 6 for item in response)
        if not isinstance(response, dict) or response.get('error') or response.get('success') is False:
            return False
        if 'status' in response:
            return _status(response) in (2, 4, 5, 6, 7, 9, 10, 20, 65, 123)
        return (isinstance(response.get('buyQuote'), list) and isinstance(response.get('sellQuote'), list)
                or 'symbol' in response and any(k in response for k in ('last', 'size', 'orderID', 'tradeId', 'minSizeIncrement'))
                or all(k in response for k in ('currency', 'total', 'available')))

    def _failure(self, method, response):
        # Never pass account snapshots, signed request details or arbitrary server text to logs.
        status = _status(response)
        reason = _ERRORS.get(status, f'Invalid BTSE response (status={status})')
        if isinstance(response, dict) and response.get('error') == 'Missing BTSE API credentials':
            reason = response['error']
        return self.handle_error(method, reason, None)

    def _read(self, name, endpoint, params, valid, delay=0, bucket=None, key='', private=False):
        if delay == -1:
            delay = self.delays.get(name, 0)
        cache_key = (bucket, self._cache_key(), self._user_key(key) if private else key)
        try:
            if delay > 0 and bucket:
                hit = self.redis_cache.get_data(*cache_key)
                if self._is_cache_valid(hit, delay) and valid(hit.get('value')):
                    return hit['value']
            response = endpoint(params)
            if not valid(response):
                return self._failure(name, response)
            if bucket:
                self.redis_cache.save_data(*cache_key, response, max(30, delay))
            return response
        except Exception as exc:
            return self.handle_error(name, type(exc).__name__, None)

    def get_tickers(self, delay=-1):
        return self._read('get_tickers', self.session_unauth.get_tickers, {},
                          lambda rows: isinstance(rows, list) and (not rows or any(
                              isinstance(r, dict) and r.get('symbol') and 'error' not in r for r in rows)),
                          delay, self.redis_cache.TICKER)

    def get_symbol_details(self, delay=-1):
        return self.get_tickers(delay)

    def _markets(self, raw):
        """One native summary serves both tickers and precision. Exclude ambiguous IDs."""
        markets = {}
        for row in self.unwrap_tickers_response(raw) if isinstance(raw, list) else ():
            if (not isinstance(row, dict) or not self.is_success(row) or row.get('futures')
                    or row.get('timeBasedContract') or row.get('active', True) is not True
                    or row.get('isMarketOpenToSpot', True) is not True):
                continue
            symbol = row.get('symbol')
            if not isinstance(symbol, str) or not re.fullmatch(r'(?:[KMB]_)?[A-Z0-9]+-[A-Z0-9]+', symbol):
                continue
            base, quote = symbol.split('-')
            if (quote == 'PERP' or quote.isdigit() or quote != row.get('quote', quote)
                    or base.split('_')[-1] != row.get('base', base.split('_')[-1])):
                continue
            key = self.clean_symbol(symbol)
            if key in markets and (not markets[key] or markets[key]['symbol'] != symbol):
                markets[key] = None
            else:
                markets[key] = row
        if markets:
            self._native_pairs = {key: row['symbol'] if row else '' for key, row in markets.items()}
        return ((key, row) for key, row in markets.items() if row)

    def get_tickers_normalize(self, delay=-1):
        """One public REST request. BTSE size is base volume, volume is quote turnover."""
        result = []
        for key, row in self._markets(self.get_tickers(delay)):
            last = max(0.0, _number(row.get('last')))
            pct = _number(row.get('percentageChange'), None)
            opening = last / (1 + pct / 100) if pct is not None and pct > -100 else 0.0
            bid, ask = _pair(row.get('highestBid'), row.get('lowestAsk'))
            high, low = _number(row.get('high24Hr')), _number(row.get('low24Hr'))
            # Thin markets can report a stale or rounded range excluding the last trade.
            if not 0 < low <= last <= high:
                high = low = 0.0
            result.append(self.normalize_ticker_record({
                'symbol': key, 'lastPrice': last, 'bidPrice': bid, 'askPrice': ask,
                'openPrice': opening, 'highPrice': high, 'lowPrice': low,
                'priceChangePercent': pct or 0.0,
                'volume': max(0.0, _number(row.get('size'))),
                'quoteVolume': max(0.0, _number(row.get('volume'))),
            }))
        return result

    def get_precision(self, symbol=None, delay=999):
        raw = self.get_symbol_details(delay)
        markets = self._markets(raw)
        wanted = self.unformat_symbol(symbol) if symbol is not None else None
        if wanted == '':
            return {}
        result = {}
        for key, row in markets:
            if wanted and wanted != key:
                continue
            step = _number(row.get('minSizeIncrement'))
            tick = _number(row.get('minPriceIncrement'))
            minimum = _number(row.get('minOrderSize'))
            if min(tick, step, minimum) <= 0:
                continue
            result[key] = {
                'mintradeAmount': 0.0, 'mintradingQty': minimum,
                'minStepPrice': tick, 'minStepQty': step,
                'pricePrecision': common.decimals_from_step(tick),
                'qtyPrecision': common.decimals_from_step(step),
                'maxQty': _number(row.get('maxOrderSize')),
                'minPrice': _number(row.get('minValidPrice')),
            }
        if wanted and not isinstance(raw, list) and delay > 0:
            hit = self.redis_cache.get_data(self.redis_cache.PRECISIONS, self._cache_key(), wanted)
            if self._is_cache_valid(hit, delay) and isinstance(hit.get('value'), dict):
                return {wanted: hit['value']}
        return result

    def get_orderbook(self, symbol, limit=20, delay=-1):
        native = self.reformat_symbol(symbol)
        if not native or limit <= 0:
            return self.error_message
        return self._read('get_orderbook', self.session_unauth.get_orderbook,
                          {'symbol': native, 'depth': limit},
                          lambda r: isinstance(r, dict) and r.get('symbol', native) == native
                          and isinstance(r.get('buyQuote'), list) and isinstance(r.get('sellQuote'), list),
                          delay, self.redis_cache.ORDERBOOK, f'{native}:{limit}')

    @staticmethod
    def _levels(rows, descending):
        levels = []
        for row in rows:
            if isinstance(row, dict):
                price, size = _number(row.get('price')), _number(row.get('size'))
                if price > 0 and size > 0:
                    levels.append([price, size])
        return sorted(levels, reverse=descending)

    def get_orderbook_normalize(self, symbol, limit=20, delay=-1):
        raw = self.get_orderbook(symbol, limit, delay)
        if not isinstance(raw, dict) or 'buyQuote' not in raw or 'sellQuote' not in raw:
            return self.error_message
        return {'bids': self._levels(raw['buyQuote'], True)[:limit],
                'asks': self._levels(raw['sellQuote'], False)[:limit]}

    def get_bid_ask(self, symbol, delay=-1):
        book = self.get_orderbook_normalize(symbol, 1, delay)
        if not book.get('bids') or not book.get('asks'):
            return 0.0, 0.0
        return _pair(book['bids'][0][0], book['asks'][0][0])

    def get_price(self, symbol, is_ask=True, delay=-1):
        bid, ask = self.get_bid_ask(symbol, delay)
        return ask if is_ask else bid

    def get_market_trades(self, symbol, limit=500, delay=-1):
        native = self.reformat_symbol(symbol)
        if not native or limit <= 0:
            return self.error_message
        return self._read('get_market_trades', self.session_unauth.get_trades,
                          {'symbol': native, 'count': limit}, lambda r: isinstance(r, list),
                          delay, self.redis_cache.MARKET_TRADES, f'{native}:{limit}')

    def get_market_trades_normalize(self, symbol, limit=500):
        rows = self.get_market_trades(symbol, limit)
        native = self.reformat_symbol(symbol)
        trades = []
        for row in self.unwrap_trades_response(rows) if isinstance(rows, list) else ():
            if not isinstance(row, dict) or row.get('symbol', native) != native:
                continue
            price, qty = _number(row.get('price')), _number(row.get('size'))
            timestamp = int(_number(row.get('timestamp')))
            maker = self.parse_buyer_maker(row)
            if min(price, qty, timestamp) > 0 and maker is not None:
                trades.append({'price': price, 'quantity': qty, 'timestamp': self._to_ms(timestamp),
                               'is_buyer_maker': maker})
        return trades[:limit]

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        native = self.reformat_symbol(symbol)
        if not native or timeframe not in _TIMEFRAME_MAP or limit <= 0:
            return self.error_message
        params = {'symbol': native, 'resolution': _TIMEFRAME_MAP[timeframe]}
        for key, value in (('start', start_time), ('end', end_time)):
            if value is not None:
                params[key] = self._to_ms(value)
        rows = self._read('get_klines', self.session_unauth.get_candlesticks, params,
                          lambda r: isinstance(r, list))
        return rows[:limit] if isinstance(rows, list) else self.error_message

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        raw = self.get_klines(symbol, timeframe, start_time, end_time, limit)
        if not isinstance(raw, list):
            return self.error_message
        candles = []
        for row in raw:
            if not isinstance(row, list) or len(row) < 6:
                continue
            timestamp, o, h, low, c, turnover = map(_number, row[:6])
            if min(timestamp, o, h, low, c) > 0:
                candles.append([self._to_ms(timestamp), o, h, low, c, 0.0, turnover, 0])
        return sorted(candles, key=lambda bar: bar[0])

    # The wallet API uses unscaled currency names, not trading symbols.
    def get_account_wallet(self, delay=-1):
        return self._read('get_account_wallet', self.session_auth.get_account_info, {},
                          lambda rows: isinstance(rows, list) and all(
                              isinstance(r, dict) and _identifier(r.get('currency')) and
                              0 <= _number(r.get('available'), -1) <= _number(r.get('total'), -1)
                              for r in rows), delay, self.redis_cache.WALLET, private=True)

    def get_balance(self, token, delay=-1):
        rows = self.get_account_wallet(delay)
        for row in rows if isinstance(rows, list) else ():
            if row['currency'].upper() == str(token).upper():
                return float(row['total']), float(row['available'])
        return 0.0, 0.0

    def total_assets(self, skip_token=None):
        """Value balances at direct USD/USDT bids; retain unpriced balances with zero value."""
        wallet = self.get_account_wallet()
        if not isinstance(wallet, list) or not wallet:
            return 0.0, 0.0, {}
        skip = {s.upper() for s in (skip_token or [])}
        rates = {}
        for _, row in self._markets(self.get_tickers()):
            base, quote = row['symbol'].split('-')
            if quote not in ('USD', 'USDT'):
                continue
            scale = 1
            if '_' in base:
                prefix, base = base.split('_')
                scale = _MULTIPLIERS[prefix]
            bid, _ = _pair(row.get('highestBid'), row.get('lowestAsk'))
            if bid and (base not in rates or quote == 'USD'):
                rates[base] = bid / scale
        rates.update(USD=1.0, USDT=1.0)
        assets = {}
        for row in wallet:
            token = row['currency'].upper()
            total, free = float(row['total']), float(row['available'])
            if token not in skip and total > 0:
                assets[token] = [total * rates.get(token, 0.0), free, total - free]
        return sum(r[0] for r in assets.values()), assets.get('USDT', [0, 0])[1], assets

    def get_my_trades(self, symbol, start_time=None, end_time=None, page=1, limit=100, delay=-1):
        native = self.reformat_symbol(symbol)
        if not native or page != 1 or limit <= 0:
            return self.skip_message
        params = {'symbol': native, 'isMatchSymbol': 'true', 'count': limit}
        for field, value in (('startTime', start_time), ('endTime', end_time)):
            if value is not None:
                params[field] = self._to_ms(value)
        if 'startTime' in params and 'endTime' in params:
            if not 0 <= params['endTime'] - params['startTime'] <= 7 * 86400000:
                return self.skip_message
        return self._read('get_my_trades', self.session_auth.get_trade_history, params,
                          lambda rows: isinstance(rows, list) and all(
                              isinstance(r, dict) and r.get('symbol') == native and r.get('tradeId')
                              for r in rows), delay, self.redis_cache.MY_TRADES,
                          f"{native}:{params.get('startTime')}:{params.get('endTime')}:{limit}", True)

    def get_history_orders(self, symbol, startTime=None, endTime=None, limit=100):
        # Trade fills are not a complete record of canceled or unfilled orders.
        return self.unsupported_method('get_history_orders')

    def batch_place_orders(self, symbol, orderList):
        return self.unsupported_method('batch_place_orders')

    def create_client_oid(self, symbol, is_custom=False, name_strategy='LOCKTR'):
        prefix = re.sub('[^A-Za-z0-9_-]', '', name_strategy if is_custom else symbol)
        return prefix[:12] + uuid4().hex[:20]

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        native = self.reformat_symbol(symbol)
        field, value = ('orderID', orderId) if orderId is not None else ('clOrderID', clientOid)
        if not native or not _identifier(value):
            return self.skip_message
        return self._read('get_order', self.session_auth.get_order, {field: value},
                          lambda r: isinstance(r, dict) and r.get('symbol') == native
                          and r.get(field) == value and _identifier(r.get('orderID'))
                          and not r.get('error') and _status(r) in (2, 4, 5, 6, 7, 9, 10, 15, 65, 85, 88, 123),
                          delay, self.redis_cache.ORDER_DETAIL, f'{native}:{field}:{value}', True)

    def get_open_orders(self, symbol=None, delay=-1):
        native = self.reformat_symbol(symbol) if symbol is not None else ''
        if symbol is not None and not native:
            return self.skip_message
        return self._read('get_open_orders', self.session_auth.get_open_orders,
                          {'symbol': native} if native else {},
                          lambda rows: isinstance(rows, list) and all(
                              self._open_order(r) and (not native or r['symbol'] == native) for r in rows),
                          delay, self.redis_cache.OPEN_ORDER, native, True)

    @staticmethod
    def _open_order(row):
        return (isinstance(row, dict) and not row.get('error') and _identifier(row.get('orderID'))
                and _identifier(row.get('symbol')) and row.get('side') in ('BUY', 'SELL')
                and row.get('orderState') in ('STATUS_ACTIVE', 'STATUS_INACTIVE')
                and ('status' not in row or _status(row) in (2, 5, 65, 85, 88)))

    def _action(self, method, params, accepted):
        # Do not replay an order after a timeout or an ambiguous acknowledgement.
        try:
            result = getattr(self.session_auth, method)(params)
        except Exception as exc:
            return self.handle_error(method, type(exc).__name__, None)
        if not isinstance(result, list) or len(result) != 1:
            return self._failure(method, result)
        row = result[0]
        if (_status(row) not in accepted or row.get('error') or not _identifier(row.get('orderID'))
                or row.get('symbol') != params['symbol']
                or any(row.get(k) != params[k] for k in ('orderID', 'side') if k in params)
                or ('clOrderID' in params and row.get('clOrderID') != params['clOrderID'])):
            return self._failure(method, row)
        return result

    def _valid_order(self, native, qty, price=None):
        if qty <= 0 or (price is not None and price <= 0):
            return False
        # Use available metadata without a network round-trip inside a write.
        details = getattr(self, 'symbol_details', None)
        if not details:
            return True
        entry = details.get(self.clean_symbol(native))
        if not entry or qty < entry['mintradingQty'] or (entry.get('maxQty') and qty > entry['maxQty']):
            return False
        try:
            if Decimal(str(qty)) % Decimal(str(entry['minStepQty'])):
                return False
            return price is None or (price >= entry.get('minPrice', 0) and
                                     Decimal(str(price)) % Decimal(str(entry['minStepPrice'])) == 0)
        except InvalidOperation:
            return False

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc',
                    client_oid=None, account='spot'):
        """LIMIT buys/sells and MARKET sells use trading units, never a quote budget."""
        native = self.reformat_symbol(symbol)
        side, kind, tif = str(side).upper(), str(order_type).upper(), str(force).upper()
        qty = _number(size)
        px = _number(price) if kind == 'LIMIT' else None
        if (self.is_stop or not native or account != 'spot' or side not in ('BUY', 'SELL')
                or kind not in ('LIMIT', 'MARKET') or tif not in ('POST_ONLY', 'GTC', 'IOC', 'FOK')
                or (client_oid is not None and not _identifier(client_oid))
                or not self._valid_order(native, qty, px)):
            return self.skip_message
        # v3.3 describes both quote-spend and base-size buys. Do not guess
        # which currency the caller meant or discard a supplied price cap.
        if kind == 'MARKET' and (side == 'BUY' or price not in (None, 0) or tif == 'POST_ONLY'):
            return self.skip_message
        params = {'symbol': native, 'side': side, 'type': kind, 'size': qty,
                  'clOrderID': client_oid if client_oid is not None else self.create_client_oid(native)}
        if kind == 'LIMIT':
            params.update(price=px, time_in_force='GTC' if tif == 'POST_ONLY' else tif,
                          postOnly=tif == 'POST_ONLY')
        elif tif in ('IOC', 'FOK'):
            params['time_in_force'] = tif
        return self._action('create_order', params, (2, 4, 5))

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        native = self.reformat_symbol(symbol)
        if not native:
            return self.skip_message
        if orderId is None and _identifier(clientOid):
            # DELETE by client ID cancels every matching order, not a single ID.
            rows = self.get_open_orders(native, delay=0)
            if not isinstance(rows, list):
                return rows
            matches = [r['orderID'] for r in rows if r.get('clOrderID') == clientOid]
            if len(matches) != 1:
                return self.skip_message
            orderId = matches[0]
        if not _identifier(orderId):
            return self.skip_message
        return self._action('cancel_order', {'symbol': native, 'orderID': orderId}, (6,))

    def cancel_orders(self, symbol, orderId=None):
        native = self.reformat_symbol(symbol)
        targets = [orderId] if isinstance(orderId, str) else orderId
        if (not native or not isinstance(targets, (list, tuple)) or not targets
                or not all(_identifier(oid) for oid in targets)):
            return self.skip_message
        results = []
        for oid in dict.fromkeys(targets):
            reply = self.cancel_order(native, orderId=oid)
            if not isinstance(reply, list):
                return reply
            results.extend(reply)
        return results

    def cancel_side_orders(self, symbol, side='BUY', skip_price=0, skip_text_id=None, all_orders=None):
        native, side = self.reformat_symbol(symbol), str(side).upper()
        keep = _number(skip_price, None)
        if not native or side not in ('BUY', 'SELL') or keep is None or keep < 0:
            return self.skip_message
        rows = self.get_open_orders(native, delay=0) if all_orders is None else all_orders
        if not isinstance(rows, list) or not all(self._open_order(r) for r in rows):
            return self.error_message
        if len({r['orderID'] for r in rows}) != len(rows):
            return self.error_message
        targets = []
        for row in rows:
            if row['symbol'] != native or row['side'] != side:
                continue
            if skip_text_id is not None and str(skip_text_id) in str(row.get('clOrderID') or ''):
                continue
            if keep and _number(row.get('price')) <= 0:
                return self.error_message
            if keep and _number(row.get('price')) == keep:
                keep = 0
                continue
            targets.append(row['orderID'])
        return self.cancel_orders(native, targets) if targets else []

    def _open(self, symbol, qty, precision, price, side, skip_existing=False,
              client_oid=None, skip_text_id=None):
        native = self.reformat_symbol(symbol)
        if (self.is_stop or not native or _number(qty) <= 0 or type(precision) is not int or not 0 <= precision <= 28
                or (client_oid is not None and not _identifier(client_oid))):
            return self.skip_message
        if isinstance(price, bool):
            return self.skip_message
        if price == 0:
            price = self.get_price(native, is_ask=side == 'SELL', delay=0)
        if _number(price) <= 0:
            return self.error_message
        try:
            target = float(round(Decimal(str(price)), precision))
        except (InvalidOperation, ValueError, OverflowError):
            return self.skip_message
        if not self._valid_order(native, _number(qty), target):
            return self.skip_message
        if skip_existing:
            rows = self.get_open_orders(native, delay=0)
            if not isinstance(rows, list):
                return self.error_message
            if self.is_stop or any(r['side'] == side and (r.get('triggerOrder')
                                   or _number(r.get('totalFilledBaseSize')) > 0
                                   or _number(r.get('price')) in (0, target)) for r in rows):
                return self.skip_message
            canceled = self.cancel_side_orders(native, side, 0, skip_text_id, rows)
            if not isinstance(canceled, list):
                return canceled
            if any(_number(r.get('totalFilledBaseSize')) > 0 for r in canceled):
                return self.skip_message
        return self.place_order(native, qty, target, side, client_oid=client_oid)

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        return self._open(symbol, qty, price_precision, bid_price, 'BUY')

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        return self._open(symbol, qty, price_precision, ask_price, 'SELL')

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        return self._open(symbol, qty, price_precision, bid_price, 'BUY', True, client_oid, skip_text_id)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        return self._open(symbol, qty, price_precision, ask_price, 'SELL', True, client_oid, skip_text_id)
