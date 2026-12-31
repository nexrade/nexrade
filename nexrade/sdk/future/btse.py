"""BTSE Futures REST v2.3. Order, trade and depth sizes are contract counts."""
import math
import re
from decimal import Decimal, InvalidOperation
from time import sleep
from uuid import uuid4

import requests

from nexrade.api.btse import BtseFutureApi
from nexrade.sdk.base import Base
from nexrade.sdk.base_future import BaseFuture
from nexrade.sdk.errors import (AUTHENTICATION, BAD_SYMBOL, INSUFFICIENT_FUNDS,
                                INVALID_LEVERAGE, INVALID_ORDER, INVALID_PRICE,
                                INVALID_SIZE, ORDER_NOT_FOUND, TRADE_ERROR)
from nexrade.utils import common
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = 'btse'
_TIMEFRAME_MAP = {
    '1m': '1', '5m': '5', '15m': '15', '30m': '30', '1h': '60',
    '4h': '240', '6h': '360', '1d': '1440', '1w': '10080', '1M': '43200',
}
EXCHANGE_INFO = {
    'exchange': EXCHANGE, 'type': 'CEX', 'market_type': 'FUTURE',
    'supports_hedge': 'true', 'supports_testnet': 'true', 'timeframes': _TIMEFRAME_MAP,
    'quantity_type': 'contract', 'contract_size_field': 'contractSize',
    'unsupported_methods': ('get_historical_position',),
    'sentinels': {'get_price': 0},
    'exceptions': {
        'Missing BTSE API credentials': (AUTHENTICATION,),
        'MARKET_UNAVAILABLE': (BAD_SYMBOL, TRADE_ERROR),
        'INSUFFICIENT_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'ERROR_INVALID_LEVERAGE': (INVALID_LEVERAGE, TRADE_ERROR),
        'ORDER_REJECTED': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_NOTFOUND': (ORDER_NOT_FOUND, TRADE_ERROR),
        'FUTURES_POSITION_MODE_INVALID': (INVALID_ORDER, TRADE_ERROR),
        'FUTURES_ORDER_PRICE_OUTSIDE_LIQUIDATION_PRICE': (INVALID_PRICE, TRADE_ERROR),
        'ERROR_MAX_ORDER_SIZE_EXCEEDED': (INVALID_SIZE, TRADE_ERROR),
        'ERROR_INVALID_ORDER_SIZE': (INVALID_SIZE, TRADE_ERROR),
        'ERROR_INVALID_ORDER_PRICE': (INVALID_PRICE, TRADE_ERROR),
        'ERROR_MAX_OPEN_ORDER_EXCEEDED': (INVALID_ORDER, TRADE_ERROR),
        'ERROR_ORDER_PRICE_OUT_OF_PRICE_PROTECTION_RANGE': (INVALID_PRICE, TRADE_ERROR),
    },
}

_NATIVE = re.compile(r'([A-Z0-9]+)-(PERP|[0-9]{6})')
_PAIR = re.compile(r'([A-Z0-9]+)[_/-]?USDT([0-9]{6})?')


def _number(value):
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


# Status belongs to the operation, not to the HTTP envelope. In particular,
# 17 explicitly tells the caller to check status; it is NOT a rejected order.
_ORDER_STATES = {
    2: 'open', 3: 'transacted', 4: 'filled', 5: 'partially_filled',
    6: 'canceled', 7: 'refunded', 9: 'open', 10: 'open', 15: 'rejected',
    65: 'open', 85: 'processing', 88: 'inactive', 123: 'open',
}
_TERMINAL = {'filled', 'canceled', 'refunded', 'rejected'}
_ERRORS = {
    1: 'MARKET_UNAVAILABLE', 8: 'INSUFFICIENT_BALANCE', 13: 'ERROR_INVALID_LEVERAGE',
    15: 'ORDER_REJECTED', 16: 'ORDER_NOTFOUND', 17: 'REQUEST_FAILED',
    64: 'STATUS_LIQUIDATION', 101: 'FUTURES_ORDER_PRICE_OUTSIDE_LIQUIDATION_PRICE',
    133: 'FUTURES_POSITION_MODE_INVALID', 134: 'POSITION_MODE_UNCHANGEABLE',
    300: 'ERROR_MAX_ORDER_SIZE_EXCEEDED', 301: 'ERROR_INVALID_ORDER_SIZE',
    302: 'ERROR_INVALID_ORDER_PRICE', 303: 'ERROR_RATE_LIMITS_EXCEEDED',
    304: 'ERROR_MAX_OPEN_ORDER_EXCEEDED', 305: 'ERROR_ORDER_PRICE_OUT_OF_PRICE_PROTECTION_RANGE',
}


def _status(row):
    value = row.get('status') if isinstance(row, dict) else None
    if isinstance(value, str) and value.isdecimal() and len(value) <= 5:
        return int(value)
    return value if type(value) is int else None


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _selector(order_id, client_id):
    # BTSE gives orderID priority. Never fall back from an invalid explicit ID.
    if order_id is not None:
        return {'orderID': order_id} if _identifier(order_id) else None
    return {'clOrderID': client_id} if _identifier(client_id) else None


def _contracts(value):
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 < n <= 2**63 - 1 and n == int(n):
            return int(n)
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


def _nonnegative_number(value):
    try:
        if not isinstance(value, bool):
            n = float(value)
            if math.isfinite(n) and n >= 0:
                return n
    except (ValueError, TypeError, OverflowError):
        pass
    return None


class BtseFutureSdk(Base):
    def __init__(self, config):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)
        self.exchange = EXCHANGE
        self.market_type = 'FUTURE'
        self.EXCHANGE_INFO = dict(EXCHANGE_INFO)
        self.EXCHANGE_INFO['exceptions'] = {**EXCHANGE_INFO['exceptions'], **(config.get('exceptions') or {})}
        self.api_key = config.get('api_key') or ''
        self.secret = config.get('secret') or ''
        self.timeout = config.get('timeout', 10)
        self.testnet = config.get('testnet', False)
        self.scraping = config.get('scraping', requests)
        self.proxies = config.get('proxies') or {}
        self.save_header = config.get('save_header', False)
        self.debug = config.get('debug', False)
        self.logger = config.get('logger')
        self.is_show_error = config.get('is_show_error', True)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.handle_error = config.get('handle_error') or self._default_handle_error
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        self.delays = config.get('delays') or {}
        self.redis_cache = resolve_cache(config)
        options = dict(timeout=self.timeout, testnet=self.testnet, proxies=self.proxies,
                       save_header=self.save_header)
        self.session_unauth = BtseFutureApi(scraping=self.scraping, **options)
        self.session_auth = BtseFutureApi(api_key=self.api_key, secret=self.secret, **options)
        self.create_symbol_details = config.get('create_symbol_details', False)
        if self.create_symbol_details:
            self.load_symbols()

    def _cache_key(self):
        return super()._cache_key() + ('-testnet' if self.testnet else '')

    @staticmethod
    def reformat_symbol(symbol):
        """Map BTCUSDT to BTC-PERP, keeping dated BTCUSDT270326 distinct."""
        if not isinstance(symbol, str):
            return ''
        key = symbol.strip().upper()
        if _NATIVE.fullmatch(key):
            return key
        pair = _PAIR.fullmatch(key)
        return f"{pair[1]}-{pair[2] or 'PERP'}" if pair else ''

    @staticmethod
    def unformat_symbol(symbol):
        native = BtseFutureSdk.reformat_symbol(symbol)
        if not native:
            return ''
        base, term = native.split('-')
        return base + 'USDT' + ('' if term == 'PERP' else term)

    def is_success(self, response):
        if isinstance(response, list):
            # Mixed public snapshots can include malformed rows. Order actions,
            # in contrast, are successful only when every acknowledgement is.
            if any(isinstance(row, dict) and 'status' in row for row in response):
                return all(isinstance(row, dict) and self.is_success(row) for row in response)
            return not response or any(
                isinstance(row, list) and len(row) >= 6 or
                isinstance(row, dict) and self.is_success(row) for row in response)
        if not isinstance(response, dict) or 'error' in response or response.get('errorCode'):
            return False
        if 'status' in response:
            return response['status'] in (2, 3, 4, 5, 6, 7, 9, 10, 20, 65, 123)
        return (isinstance(response.get('buyQuote'), list) and isinstance(response.get('sellQuote'), list)
                or 'orderID' in response or 'wallet' in response
                or 'symbol' in response and any(k in response for k in ('size', 'last', 'fundingRate',
                                                                           'markPrice', 'contractSize')))

    def _public(self, method, params, *, cache=None, key='', delay=-1, ttl=30):
        try:
            if cache and delay > 0:
                hit = self.redis_cache.get_data(cache, self._cache_key(), key)
                if self._is_cache_valid(hit, delay):
                    return hit['value']
            response = method(params)
            if not self.is_success(response):
                raise ValueError(response.get('error', 'Invalid BTSE response')
                                 if isinstance(response, dict) else 'Invalid BTSE response')
            if cache:
                self.redis_cache.save_data(cache, self._cache_key(), key, response, ttl)
            return response
        except Exception as exc:
            return self.log_error(exc)

    def get_tickers(self, delay=-1):
        # Full attributes include the next payment instant, not just its interval.
        return self._public(self.session_unauth.get_tickers, {'listFullAttributes': 'true'},
                            cache=self.redis_cache.TICKER, delay=delay)

    def get_symbol_details(self, delay=-1):
        return self.get_tickers(delay)

    def _mark_prices(self):
        try:
            rows = self.session_unauth.get_market_price({})
            if isinstance(rows, list):
                return {r['symbol']: r.get('markPrice') for r in rows
                        if isinstance(r, dict) and isinstance(r.get('symbol'), str)}
        except Exception:
            # This supplementary feed must never hide the summary or its funding.
            pass
        return {}

    def get_tickers_normalize(self, delay=-1):
        """Two bulk reads; funding is native to market_summary, marks come from price."""
        raw = self.get_tickers(delay)
        if not isinstance(raw, list) or not raw:
            return []
        marks = self._mark_prices()
        board = {}
        for row in self.unwrap_tickers_response(raw):
            if not isinstance(row, dict) or 'error' in row or not self.is_success(row):
                continue
            native = row.get('symbol')
            key = self.unformat_symbol(native)
            if not key or key in board or row.get('quote', 'USDT') != 'USDT':
                continue
            last = _number(row.get('last'))
            pct = _number(row.get('percentageChange'))
            opening = last / (1 + pct / 100) if pct > -100 and row.get('percentageChange') is not None else 0.0
            # BTSE volume is notional. The optional size field is base turnover;
            # dividing notional by the last price would invent a base volume.
            rec = self.normalize_ticker_record({
                'symbol': key, 'lastPrice': last, 'openPrice': opening,
                'priceChangePercent': pct, 'highPrice': _number(row.get('high24Hr')),
                'lowPrice': _number(row.get('low24Hr')), 'volume': _number(row.get('size')),
                'quoteVolume': _number(row.get('volume')),
                'bidPrice': _number(row.get('highestBid')), 'askPrice': _number(row.get('lowestAsk')),
            })
            if not 0 < rec['bidPrice'] < rec['askPrice'] < math.inf:
                rec['bidPrice'] = rec['askPrice'] = 0.0
            if (native.endswith('-PERP') and row.get('active', True)
                    and not row.get('timeBasedContract')):
                self._attach_ticker_funding(rec, row.get('fundingRate'), row.get('fundingTime'),
                                            marks.get(native))
            board[key] = rec
        return list(board.values())

    def get_funding_rate(self, symbol):
        """Current market summary for the requested perpetual, not historical payments."""
        native = self.reformat_symbol(symbol)
        if not native.endswith('-PERP'):
            return self.error_message
        raw = self._public(self.session_unauth.get_tickers, {'symbol': native, 'listFullAttributes': 'true'})
        if isinstance(raw, list):
            for row in raw:
                if (isinstance(row, dict) and row.get('symbol') == native and row.get('active', True)
                        and not row.get('timeBasedContract')):
                    return row
        return self.error_message

    def get_funding_rate_normalize(self, symbol):
        row = self.get_funding_rate(symbol)
        if not isinstance(row, dict) or 'symbol' not in row:
            return self.error_message
        rate = row.get('fundingRate')
        if isinstance(rate, bool):
            return self.error_message
        try:
            rate = float(rate)
        except (ValueError, TypeError, OverflowError):
            return self.error_message
        if not math.isfinite(rate):
            return self.error_message
        mark = _number(self._mark_prices().get(row['symbol']))
        return {'funding_rate': rate, 'next_funding_time': self._next_funding_ms(row.get('fundingTime')),
                'mark_price': max(mark, 0.0)}

    def get_funding_history(self, symbol, limit=100):
        native = self.reformat_symbol(symbol)
        if not native.endswith('-PERP'):
            return self.error_message
        raw = self.session_unauth.get_funding_history({'symbol': native, 'count': limit})
        return raw if isinstance(raw, dict) and isinstance(raw.get(native), list) else self.error_message

    def get_precision(self, symbol=None, delay=999):
        wanted = self.unformat_symbol(symbol) if symbol is not None else None
        if wanted == '':
            return {}
        raw = self.get_symbol_details(delay)
        result = {}
        for row in raw if isinstance(raw, list) else []:
            if not isinstance(row, dict) or not row.get('active', True) or row.get('quote', 'USDT') != 'USDT':
                continue
            key = self.unformat_symbol(row.get('symbol'))
            if not key or (wanted and wanted != key):
                continue
            step = _number(row.get('minSizeIncrement'))
            tick = _number(row.get('minPriceIncrement'))
            face = _number(row.get('contractSize'))
            if min(step, tick, face) <= 0:
                continue
            result[key] = {
                'pricePrecision': common.decimals_from_step(tick),
                'qtyPrecision': common.decimals_from_step(step),
                'minStepPrice': tick, 'minStepQty': step, 'qtyStep': step,
                'contractSize': face, 'sizeMultiplier': face,
                'minQty': _number(row.get('minOrderSize')) or step,
                'maxQty': _number(row.get('maxOrderSize')),
                'minPrice': _number(row.get('minValidPrice')),
                'maxPosition': _number(row.get('maxPosition')),
            }
        if wanted and not result:
            hit = self.redis_cache.get_data(self.redis_cache.PRECISIONS, self._cache_key(), wanted)
            if hit and isinstance(hit.get('value'), dict) and hit['value']:
                return {wanted: hit['value']}
        return result

    def get_orderbook(self, symbol, limit=20, delay=-1):
        native = self.reformat_symbol(symbol)
        if not native or limit <= 0:
            return self.error_message
        return self._public(self.session_unauth.get_orderbook, {'symbol': native, 'depth': limit},
                            cache=self.redis_cache.ORDERBOOK, key=f'{native}:{limit}', delay=delay)

    @staticmethod
    def _levels(rows, descending):
        levels = []
        for row in rows:
            if isinstance(row, dict):
                price, size = _number(row.get('price')), _number(row.get('size'))
                if price > 0 and size > 0:
                    levels.append([price, size])
        return sorted(levels, reverse=descending)

    def get_orderbook_normalize(self, symbol, limit=20):
        raw = self.get_orderbook(symbol, limit, delay=0)
        if not isinstance(raw, dict) or not self.is_success(raw) or 'buyQuote' not in raw:
            return self.error_message
        return {'bids': self._levels(raw['buyQuote'], True)[:limit],
                'asks': self._levels(raw['sellQuote'], False)[:limit]}

    def get_price(self, symbol, is_ask=True, delay=-1):
        raw = self.get_orderbook(symbol, limit=1, delay=delay)
        if not isinstance(raw, dict) or not self.is_success(raw):
            return 0.0
        bids = self._levels(raw.get('buyQuote', []), True)
        asks = self._levels(raw.get('sellQuote', []), False)
        if not bids or not asks or bids[0][0] >= asks[0][0]:
            return 0.0
        return asks[0][0] if is_ask else bids[0][0]

    def get_market_trades(self, symbol, limit=500, delay=-1):
        native = self.reformat_symbol(symbol)
        if not native or limit <= 0:
            return self.error_message
        return self._public(self.session_unauth.get_trades,
                            {'symbol': native, 'count': limit, 'includeOld': 'false'},
                            cache=self.redis_cache.MARKET_TRADES, key=f'{native}:{limit}', delay=delay, ttl=60)

    def get_market_trades_normalize(self, symbol, limit=500):
        raw = self.get_market_trades(symbol, limit)
        trades = []
        for row in raw if isinstance(raw, list) else []:
            if not isinstance(row, dict):
                continue
            price, size = _number(row.get('price')), _number(row.get('size'))
            timestamp = int(_number(row.get('timestamp')))
            if min(price, size, timestamp) > 0:
                trades.append({'price': price, 'quantity': size, 'timestamp': timestamp,
                               'is_buyer_maker': self.parse_buyer_maker(row)})
        return trades[:limit]

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        native = self.reformat_symbol(symbol)
        if not native or timeframe not in _TIMEFRAME_MAP or limit <= 0:
            return self.error_message
        params = {'symbol': native, 'resolution': _TIMEFRAME_MAP[timeframe]}
        for name, value in (('start', start_time), ('end', end_time)):
            if value is not None:
                params[name] = self._to_ms(value)
        # v2.3 has no limit parameter. The response is newest first.
        raw = self._public(self.session_unauth.get_kline, params)
        return raw[:limit] if isinstance(raw, list) else self.error_message

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        raw = self.get_klines(symbol, timeframe, start_time, end_time, limit)
        if not isinstance(raw, list):
            return self.error_message
        candles = []
        for row in raw:
            if not isinstance(row, list) or len(row) < 6:
                continue
            ts = int(_number(row[0]))
            o, h, low, c, turnover = map(_number, row[1:6])
            if min(ts, o, h, low, c) > 0:
                candles.append([self._to_ms(ts), o, h, low, c, 0.0, turnover, 0])
        return sorted(candles, key=lambda bar: bar[0])

    # Account, positions and trading
    def _private_failure(self, method, row):
        # Do not log account snapshots, signed URLs or transport exceptions.
        code = _status(row)
        error = _ERRORS.get(code, f'Unexpected BTSE response (status={code})')
        if isinstance(row, dict) and isinstance(row.get('error'), str):
            error = row['error']  # sanitized by BtseFutureApi
        try:
            result = self.handle_error(method, error, None)
            return self.skip_message if result == self.skip_message else self.error_message
        except Exception:
            return self.error_message

    def _private_read(self, method, endpoint, params, bucket, delay, validate, suffix=''):
        try:
            if delay == -1:
                delay = self.delays.get(method, 0)
            cache = self.redis_cache
            key = (getattr(cache, bucket), self._cache_key(), self._user_key(suffix))
            if delay > 0:
                hit = cache.get_data(*key)
                if self._is_cache_valid(hit, delay) and validate(hit.get('value')):
                    return hit['value']
            result = getattr(self.session_auth, endpoint)(params)
            if not validate(result):
                return self._private_failure(method, result)
            cache.save_data(*key, result, max(30, delay))
            return result
        except Exception as exc:
            return self._private_failure(method, {'error': type(exc).__name__})

    def get_account_wallet(self, delay=-1, wallet='CROSS@'):
        if not _identifier(wallet):
            return self.skip_message
        return self._private_read(
            'get_account_wallet', 'get_wallet_balance', {'wallet': wallet}, 'WALLET', delay,
            lambda rows: isinstance(rows, list) and all(
                isinstance(r, dict) and r.get('wallet') == wallet and not r.get('error')
                for r in rows), wallet)

    def my_position(self, delay=-1):
        return self._private_read(
            'my_position', 'get_positions', {}, 'MY_POSITION', delay,
            lambda rows: isinstance(rows, list) and (not rows or any(
                isinstance(r, dict) and r.get('symbol') and 'size' in r for r in rows)))

    def my_position_normalize(self, delay=-1):
        rows = self.my_position(delay)
        out = []
        for row in rows if isinstance(rows, list) else ():
            try:
                if not isinstance(row, dict) or not _contracts(row.get('size')):
                    continue
                symbol = self.unformat_symbol(row.get('symbol'))
                if not symbol:
                    continue
                isolated = str(row.get('marginType')) == '92'
                record = self.normalize_position_record(
                    dict(row, symbol=symbol), size_keys=('size',), side_from_sign=False,
                    side_keys=('positionDirection', 'side'), position_side_keys=('positionDirection',),
                    leverage_keys=('isolatedLeverage', 'currentLeverage') if isolated else ('currentLeverage',),
                    margin_mode_map={'91': 'cross', '92': 'isolated'},
                    pnl_keys=('unrealizedProfitLoss',), notional_keys=('orderValue',))
                if record and record['side']:
                    out.append(record)
            except (TypeError, ValueError, KeyError, OverflowError, AttributeError):
                continue
        return out

    def get_historical_position(self, symbol=None, limit=100, delay=-1):
        # Trade history contains executions, not closed position records.
        return self.unsupported_method('get_historical_position')

    def get_trade_history(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """One page of private fills; BTSE limits the time window to seven days."""
        params = {'count': _contracts(limit)}
        if not params['count']:
            return self.skip_message
        if symbol is not None:
            params['symbol'] = self.reformat_symbol(symbol)
            if not params['symbol']:
                return self.skip_message
        for field, value in (('startTime', startTime), ('endTime', endTime)):
            if value is not None:
                if type(value) is not int or value < 0:
                    return self.skip_message
                params[field] = value
        return self._private_read(
            'get_trade_history', 'get_trade_history', params, 'MY_TRADES', delay,
            lambda rows: isinstance(rows, list) and all(
                isinstance(r, dict) and r.get('tradeId') and r.get('symbol') for r in rows),
            ':'.join(map(str, (params.get('symbol'), startTime, endTime, params['count']))))

    def set_leverage(self, symbol, leverage, marginMode='cross', positionId=None):
        native = self.reformat_symbol(symbol)
        value = _nonnegative_number(leverage)
        margin = str(marginMode).upper()
        if (not native or value is None or margin not in ('CROSS', 'ISOLATED')
                or (value == 0 and margin != 'CROSS')):
            return self.skip_message
        mode = 'HEDGE' if self.is_hedge_mode else 'ONE_WAY'
        if margin == 'ISOLATED':
            if self.is_hedge_mode:
                return self.skip_message
            mode = 'ISOLATED'
        params = {'symbol': native, 'leverage': value, 'marginMode': margin, 'positionMode': mode}
        # BTSE requires an exact position ID for hedge and isolated positions.
        if mode != 'ONE_WAY':
            if not _identifier(positionId):
                return self.skip_message
            params['positionId'] = positionId
        elif positionId is not None:
            return self.skip_message
        try:
            row = self.session_auth.set_leverage(params)
            if (_status(row) == 20 and row.get('symbol') == native and not row.get('error')
                    and row.get('type', 93) == 93):
                return row
            return self._private_failure('set_leverage', row)
        except Exception as exc:
            return self._private_failure('set_leverage', {'error': type(exc).__name__})

    @staticmethod
    def order_normalize(raw):
        """Normalize a single action acknowledgement, order detail or open order."""
        if isinstance(raw, list) and len(raw) == 1:
            raw = raw[0]
        if not isinstance(raw, dict) or raw.get('error') or not _identifier(raw.get('orderID')):
            return None
        code = _status(raw)
        state = _ORDER_STATES.get(code)
        if 'status' not in raw:
            state = {'STATUS_ACTIVE': 'open', 'STATUS_INACTIVE': 'inactive'}.get(str(raw.get('orderState')))
        if not state:
            return None
        # 'Transacted' alone (3) doesn't say whether there is a remainder.
        filled = _nonnegative_number(raw.get('totalFilledSize', raw.get('filledSize')))
        if filled and state in ('open', 'transacted'):
            state = 'filled' if _nonnegative_number(raw.get('remainingSize')) == 0 else 'partially_filled'
        avg = raw.get('avgFilledPrice')
        return {'orderId': raw['orderID'], 'avgPrice': str(avg) if _nonnegative_number(avg) else None,
                'status': state}

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        native = self.reformat_symbol(symbol)
        selector = _selector(orderId, clientOid)
        if not native or not selector:
            return self.skip_message
        field, value = next(iter(selector.items()))
        # GET /order accepts no symbol, so validate it on the returned record.
        return self._private_read(
            'get_order', 'get_order', selector, 'ORDER_DETAIL', delay,
            lambda r: self.order_normalize(r) is not None and isinstance(r, dict)
            and r.get('symbol') == native and r.get(field) == value,
            f'{native}:{field}:{value}')

    def get_pending_orders(self, symbol=None, delay=-1):
        native = self.reformat_symbol(symbol) if symbol is not None else ''
        if symbol is not None and not native:
            return self.skip_message
        def valid(rows):
            # These rows can drive account-wide cancellation. Don't accept an
            # error with an orderID or coerce a malformed market into another.
            if not isinstance(rows, list):
                return False
            for row in rows:
                if not isinstance(row, dict) or not _identifier(row.get('symbol')):
                    return False
                if row['symbol'] != (native or self.reformat_symbol(row['symbol'])):
                    return False
                order = self.order_normalize(row)
                if not order or order['status'] in _TERMINAL:
                    return False
            return True

        return self._private_read(
            'get_pending_orders', 'get_open_orders', {'symbol': native} if native else {},
            'PENDING_ORDERS', delay, valid, native)

    def _order_action(self, endpoint, params, accepted, bulk=False):
        """Validate every acknowledgement. Never retry a write after an ambiguous result."""
        try:
            result = getattr(self.session_auth, endpoint)(params)
            if not isinstance(result, list) or (not bulk and len(result) != 1):
                return self._private_failure(endpoint, result)
            for row in result:
                if (_status(row) not in accepted or row.get('error')
                        or row.get('symbol') != params['symbol'] or not _identifier(row.get('orderID'))
                        or ('orderID' in params and row['orderID'] != params['orderID'])
                        or ('side' in params and str(row.get('side', params['side'])).upper() != params['side'])
                        or any(row[k] != params[k] for k in ('positionMode', 'reduceOnly')
                               if k in params and k in row)):
                    return self._private_failure(endpoint, row)
            return result
        except Exception as exc:
            return self._private_failure(endpoint, {'error': type(exc).__name__})

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        native = self.reformat_symbol(symbol)
        qty = _contracts(size)
        side, kind, tif = str(side).upper(), str(orderType).upper(), str(force).upper()
        hedge = self.is_hedge_mode if is_hedge is None else is_hedge
        margin = str(marginMode).upper()
        if (self.is_stop or not native or not qty or side not in ('BUY', 'SELL')
                or not isinstance(reduce, bool) or not isinstance(hedge, bool)
                or kind not in ('MARKET', 'LIMIT') or tif not in ('POST_ONLY', 'GTC', 'IOC', 'FOK')
                or margin not in ('CROSS', 'ISOLATED') or (hedge and margin == 'ISOLATED')
                or (clientOid is not None and not _identifier(clientOid))):
            return self.skip_message
        params = {'symbol': native, 'type': kind, 'side': side, 'size': qty,
                  'clOrderID': clientOid or uuid4().hex, 'reduceOnly': reduce,
                  'positionMode': 'HEDGE' if hedge else ('ISOLATED' if margin == 'ISOLATED' else 'ONE_WAY')}
        if kind == 'LIMIT':
            if not _nonnegative_number(price):
                return self.skip_message
            params.update(price=float(price), postOnly=tif == 'POST_ONLY',
                          time_in_force='GTC' if tif == 'POST_ONLY' else tif)
        elif tif in ('IOC', 'FOK'):
            params['time_in_force'] = tif
        return self._order_action('place_order', params, (2, 3, 4, 5))

    def modify_order(self, symbol, newPrice=None, newSize=None, orderId=None, clientOid=None,
                     newClientOid=None):
        native = self.reformat_symbol(symbol)
        selector = _selector(orderId, clientOid)
        price, qty = _nonnegative_number(newPrice), _contracts(newSize)
        if (self.is_stop or not native or not selector or newClientOid is not None
                or (newPrice is not None and not price) or (newSize is not None and not qty)
                or not (price or qty)):
            return self.skip_message
        params = {'symbol': native, **selector}
        if price and qty:
            params.update(type='ALL', orderPrice=price, orderSize=qty)
        else:
            params.update(type='PRICE' if price else 'SIZE', value=price or qty)
        return self._order_action('amend_order', params, (123, 2, 3, 4, 5))

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        native = self.reformat_symbol(symbol)
        selector = _selector(orderId, clientOid)
        if not native or not selector:
            return self.skip_message
        if 'clOrderID' in selector:
            # BTSE DELETE by clOrderID cancels *every* match. Resolve exactly
            # one exchange ID first; without an ID DELETE cancels the market.
            rows = self.get_pending_orders(native, delay=0)
            if not isinstance(rows, list):
                return rows
            matches = [r['orderID'] for r in rows if r.get('clOrderID') == clientOid]
            if len(matches) != 1:
                return self.skip_message
            orderId = matches[0]
        return self._order_action('cancel_order', {'symbol': native, 'orderID': orderId}, (6,))

    def cancel_orders(self, symbol):
        native = self.reformat_symbol(symbol)
        if not native:
            return self.skip_message
        return self._order_action('cancel_order', {'symbol': native}, (6,), bulk=True)

    def cancel_all_orders(self):
        rows = self.get_pending_orders(delay=0)
        if not isinstance(rows, list):
            return rows
        canceled = []
        failure = None
        for native in dict.fromkeys(r['symbol'] for r in rows):
            result = self.cancel_orders(native)
            if isinstance(result, list):
                canceled.extend(result)
            else:
                failure = result
        return failure if failure is not None else canceled

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=None,
                           skip_price=0, all_order=None):
        native = self.reformat_symbol(symbol)
        side = str(side).upper()
        skip = _nonnegative_number(skip_price)
        if (not native or not isinstance(reduce, bool) or side not in ('BUY', 'SELL')
                or skip is None or (orders_id is not None and not isinstance(orders_id, (list, set, tuple)))):
            return self.skip_message
        rows = self.get_pending_orders(native, delay=0) if all_order is None or all_order == {} else all_order
        if not isinstance(rows, list):
            return self.error_message
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or row.get('symbol') != native:
                continue
            oid = row.get('orderID')
            if (not _identifier(oid) or oid in seen or (orders_id and oid not in orders_id)
                    or str(row.get('side')).upper() != side or row.get('reduceOnly') is not reduce
                    or (skip and _nonnegative_number(row.get('price')) in (None, skip))):
                continue
            seen.add(oid)
            result = self.cancel_order(native, orderId=oid)
            if not isinstance(result, list):
                return result

    def loop_cancel(self, symbol, orderid):
        if self.is_stop:
            return self.skip_message
        row = self.get_order(symbol, orderId=orderid, delay=0)
        order = self.order_normalize(row)
        if not order or order['status'] in _TERMINAL or self.is_stop:
            return row
        return self.cancel_order(symbol, orderId=orderid)

    def _passive_price(self, symbol, precision, is_long, reduce, temp_price=None):
        price = _nonnegative_number(self.get_price(symbol, is_ask=reduce if is_long else not reduce, delay=0))
        if not price or (temp_price is not None and not _nonnegative_number(temp_price)):
            return None
        price = common.compare_price(is_long, reduce, temp_price, price)
        return _nonnegative_number(common.update_precision(price, precision))

    def loop_order_limit(self, symbol, qty, side, reduce, price_precision, is_long, temp_price=None):
        if (self.is_stop or not self.reformat_symbol(symbol) or not isinstance(is_long, bool)
                or str(side).upper() != ('BUY' if is_long != reduce else 'SELL')):
            return self.skip_message
        try:
            price = self._passive_price(symbol, price_precision, is_long, reduce, temp_price)
            if not price:
                return self.error_message
            return self.place_order(symbol, qty, price, side, reduce)
        except Exception as exc:
            return self._private_failure('loop_order_limit', {'error': type(exc).__name__})

    def loop_order_fill(self, symbol, qty, side, reduce, price_precision, is_long, is_market=True):
        if (not isinstance(is_market, bool) or not isinstance(is_long, bool)
                or str(side).upper() != ('BUY' if is_long != reduce else 'SELL')):
            return self.skip_message
        if not is_market:
            return self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long)
        # MARKET has no price; a book read cannot protect a market order.
        return self.place_order(symbol, qty, None, side, reduce, force='ioc', orderType='market')

    def _position_order(self, symbol, qty, precision, is_long, reduce, *, fill=False,
                        is_market=False, price=None):
        side = 'BUY' if is_long != reduce else 'SELL'
        if fill:
            result = self.loop_order_fill(symbol, qty, side, reduce, precision, is_long, is_market)
        else:
            result = self.loop_order_limit(symbol, qty, side, reduce, precision, is_long, price)
        if not isinstance(result, list):
            return result
        row = result[0]
        last_amendment = None
        # Follow one exchange ID only. Never replace a canceled/rejected order
        # (it may already have fills), or replay after a timeout or bad lookup.
        while not self.is_stop and self.order_normalize(row)['status'] not in _TERMINAL:
            row = self.get_order(symbol, orderId=row['orderID'], delay=0)
            order = self.order_normalize(row)
            if not fill or not order or order['status'] in _TERMINAL or self.is_stop:
                return row
            if not is_market and order['status'] in ('open', 'partially_filled'):
                try:
                    target = self._passive_price(symbol, precision, is_long, reduce)
                except Exception as exc:
                    return self._private_failure('loop_order_fill', {'error': type(exc).__name__})
                if target and target != last_amendment and target != _nonnegative_number(row.get('price')):
                    # PRICE only: never restore the original size after a partial fill.
                    amended = self.modify_order(symbol, newPrice=target, orderId=row['orderID'])
                    if not isinstance(amended, list):
                        return amended
                    row = amended[0]
                    last_amendment = target
            sleep(0.5)
        return row

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        return self._position_order(symbol, qty, price_precision, is_long, False, price=ask_price)

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        return self._position_order(symbol, qty, price_precision, is_long, True, price=ask_price)

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        return self._position_order(symbol, qty, price_precision, is_long, False,
                                    fill=True, is_market=is_market)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        return self._position_order(symbol, qty, price_precision, is_long, True,
                                    fill=True, is_market=is_market)
