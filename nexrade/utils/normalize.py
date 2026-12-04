"""
nexrade.utils.normalize
=======================

Response-normalization helpers shared across exchange SDKs.

These are static utilities — they don't depend on SDK state. They live here
so SDKs can compose them (`from nexrade.utils.normalize import unwrap_trades_response`)
rather than inheriting them from `Base` (which is for instance-level helpers).
"""

from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple


# ── Unified ticker schema ─────────────────────────────────────────────────────
# Every spot SDK's `get_tickers_normalize()` returns a list of dicts whose
# keys come from `_UNIFIED_TICKER_KEYS`. The values are coerced to the
# canonical Python types (float / int / str). Missing fields become 0.
_UNIFIED_TICKER_KEYS: Tuple[str, ...] = (
    'symbol',
    'lastPrice',
    'bidPrice',
    'askPrice',
    'openPrice',
    'highPrice',
    'lowPrice',
    'volume',
    'quoteVolume',
    'priceChange',
    'priceChangePercent',
    'timestamp',
    'count',
)


def _coerce_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == '':
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None or value == '':
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _pick(raw: Any, keys: Iterable[str]) -> Any:
    """Return the first non-None value among ``keys`` found in ``raw``."""
    if not isinstance(raw, dict):
        return None
    for k in keys:
        if k in raw and raw[k] is not None:
            return raw[k]
    return None


def clean_symbol(symbol: Optional[str], strip: str = '-_/ :|,.') -> str:
    """Normalize a symbol string to uppercase with all ``strip`` chars removed
    and a leading ``$`` stripped.

    Used by exchanges that return one of many separator styles — ``BTC-USDT``,
    ``BTC_USDT``, ``BTC/USDT``, ``KRW-BTC``, ``XAUT:UST``, ``$BTCUSDT`` — we
    collapse them all to ``BTCUSDT``.

    Args:
        symbol: raw symbol string (None becomes empty string).
        strip: characters to remove (default ``'-_/ :|,.'`` — covers all
            the separator styles in use across the spot exchanges).
        Leading ``$`` is always stripped regardless of ``strip``.

    Returns:
        Upper-cased symbol with the chosen separator characters removed
        and any leading ``$`` stripped.
    """
    if not symbol:
        return ''
    s = str(symbol).upper().translate(str.maketrans('', '', strip))
    if s.startswith('$'):
        s = s[1:]
    return s


# ── Quote-currency aliases ────────────────────────────────────────────────────
# Some exchanges use a Tethered-USD variant whose symbol differs from the
# unified nexrade format by one character (e.g. Bitfinex uses ``UST`` for
# Tethered USD where every other exchange uses ``USDT``). After stripping
# the exchange-specific prefix (``t`` for Bitfinex, ``s`` for Phemex, …)
# we map the trailing quote to the canonical ``USDT`` so all SDKs emit the
# same unified symbol.
#
# Each entry is matched against the END of the cleaned symbol; the matched
# suffix is replaced with the canonical form. The mapping is intentionally
# narrow so it can't accidentally rewrite a base-currency substring.
QUOTE_ALIASES: "dict[str, str]" = {
    'UST':  'USDT',   # Bitfinex Tethered USD
}


def apply_quote_aliases(symbol: str) -> str:
    """Rewrite the trailing quote currency of ``symbol`` to its canonical form.

    E.g. ``BTCUST`` → ``BTCUSDT`` (Bitfinex), ``XRPUSDQ`` is left alone
    (USDQ isn't a known alias). Returns the input unchanged when no alias
    matches the trailing quote.
    """
    if not symbol:
        return symbol
    for old, new in QUOTE_ALIASES.items():
        if symbol.endswith(old) and len(symbol) > len(old):
            return symbol[: -len(old)] + new
    return symbol


def normalize_ticker_record(
    raw: Any,
    *,
    symbol_keys: Sequence[str] = ('symbol', 's', 'i', 'instId', 'currency_pair', 'market', 'id', 'product_id'),
    symbol_prefix: str = '',
    last_keys: Sequence[str] = ('lastPrice', 'last', 'last_price', 'price', 'k', 'c'),
    bid_keys: Sequence[str] = ('bidPrice', 'bid', 'b', 'bestBidPrice', 'best_bid', 'buy',
                                'bid1Price', 'bidPx', 'bidPr', 'bestBid'),
    ask_keys: Sequence[str] = ('askPrice', 'ask', 'a', 'bestAskPrice', 'best_ask', 'sell',
                                'ask1Price', 'askPx', 'askPr', 'bestAsk'),
    open_keys: Sequence[str] = ('openPrice', 'open', 'o'),
    high_keys: Sequence[str] = ('highPrice', 'high', 'h'),
    low_keys: Sequence[str] = ('lowPrice', 'low', 'l'),
    vol_keys: Sequence[str] = ('volume', 'v', 'baseVolume', 'base_volume', 'vol'),
    quote_vol_keys: Sequence[str] = ('quoteVolume', 'qv', 'quote_volume', 'quoteVolume24h', 'volValue', 'vv'),
    change_keys: Sequence[str] = ('priceChange', 'change', 'price_change', 'changePrice'),
    change_pct_keys: Sequence[str] = ('priceChangePercent', 'changePct', 'priceChangePercent',
                                       'price_change_percent', 'change_percent', 'changePercentage',
                                       'changeRate'),
    ts_keys: Sequence[str] = ('timestamp', 'time', 'ts', 'T', 'closeTime', 't'),
    count_keys: Sequence[str] = ('count', 'tradeCount', 'trades', 'trade_count', 'n'),
) -> dict:
    """Convert one raw ticker dict into the unified nexrade ticker schema.

    Each field accepts a list of candidate keys to try (case-sensitive). Missing
    fields default to ``0``. ``symbol`` is always upper-cased and stripped of
    ``-`` / ``_`` separators; if ``symbol_prefix`` is provided it is stripped
    first (e.g. ``'t'`` for Bitfinex ``tBTCUSD``, ``'s'`` for Phemex ``sBTCUSDT``).

    Args:
        raw: raw ticker dict from the exchange API.
        symbol_keys: candidate keys for the symbol field.
        symbol_prefix: optional prefix to strip from the symbol.
        last_keys: candidate keys for ``lastPrice``.
        bid_keys: candidate keys for ``bidPrice``.
        ask_keys: candidate keys for ``askPrice``.
        open_keys: candidate keys for ``openPrice``.
        high_keys: candidate keys for ``highPrice``.
        low_keys: candidate keys for ``lowPrice``.
        vol_keys: candidate keys for base ``volume``.
        quote_vol_keys: candidate keys for ``quoteVolume``.
        change_keys: candidate keys for absolute ``priceChange``.
        change_pct_keys: candidate keys for ``priceChangePercent``.
        ts_keys: candidate keys for ``timestamp`` (ms).
        count_keys: candidate keys for trade ``count``.

    Returns:
        Dict with exactly the keys in ``_UNIFIED_TICKER_KEYS`` (plus the
        canonical types). Empty dict if ``raw`` is not a dict.
    """
    if not isinstance(raw, dict):
        return {}

    symbol = _pick(raw, symbol_keys)
    if symbol is None:
        return {}
    symbol = str(symbol)
    if symbol_prefix and symbol.startswith(symbol_prefix):
        symbol = symbol[len(symbol_prefix):]
    symbol = clean_symbol(symbol)
    symbol = apply_quote_aliases(symbol)

    last = _coerce_float(_pick(raw, last_keys))
    open_p = _coerce_float(_pick(raw, open_keys))
    change = _coerce_float(_pick(raw, change_keys))
    change_pct = _coerce_float(_pick(raw, change_pct_keys))

    # Derive missing absolute / percent change from each other or from open.
    if change == 0 and change_pct != 0 and open_p > 0:
        change = open_p * change_pct / 100.0
    elif change_pct == 0 and change != 0 and open_p > 0:
        change_pct = change / open_p * 100.0

    timestamp = _coerce_int(_pick(raw, ts_keys))
    # Timestamps from exchanges are usually ms already; if it looks like
    # seconds (10 digits or fewer), promote to ms for consistency.
    if 0 < timestamp < 10**11:
        timestamp *= 1000

    return {
        'symbol': symbol,
        'lastPrice': last,
        'bidPrice': _coerce_float(_pick(raw, bid_keys)),
        'askPrice': _coerce_float(_pick(raw, ask_keys)),
        'openPrice': open_p,
        'highPrice': _coerce_float(_pick(raw, high_keys)),
        'lowPrice': _coerce_float(_pick(raw, low_keys)),
        'volume': _coerce_float(_pick(raw, vol_keys)),
        'quoteVolume': _coerce_float(_pick(raw, quote_vol_keys)),
        'priceChange': change,
        'priceChangePercent': change_pct,
        'timestamp': timestamp,
        'count': _coerce_int(_pick(raw, count_keys)),
    }


def unwrap_tickers_response(
    response: Any,
    candidate_paths: Optional[Sequence[Tuple[str, ...]]] = None,
) -> List[Any]:
    """Pull a ticker LIST out of a wrapped API response.

    Same idea as :func:`unwrap_trades_response` but used for ``get_tickers``.
    Tries the obvious envelope keys first (``data``, ``result.list``,
    ``result.data``, ``result.tickers``, ``data.tickers``, ``data.data``,
    ``data.ticker``), then any caller-supplied ``candidate_paths``. Falls
    back to ``response`` itself when it's already a list. Dict-shaped
    responses (e.g. ``{symbol: ticker}`` like Whitebit) are converted to a
    list of records, injecting ``symbol`` if missing.

    Returns:
        list (possibly empty). Never raises.
    """
    if response is None:
        return []
    if isinstance(response, list):
        return response
    if not isinstance(response, dict):
        return []
    if candidate_paths is None:
        candidate_paths = [
            ('data',),
            ('result',),
            ('result', 'list'),
            ('result', 'data'),
            ('result', 'tickers'),
            ('data', 'tickers'),
            ('data', 'ticker'),
            ('data', 'data'),
            ('data', 'list'),
        ]
    for path in candidate_paths:
        node = response
        for key in path:
            if not isinstance(node, dict) or key not in node:
                node = None
                break
            node = node[key]
        if isinstance(node, list):
            return node
    # Dict-shaped responses: {symbol: ticker} — flatten to list, inject symbol
    sample_val = next(iter(response.values()), None)
    if isinstance(sample_val, dict):
        return [
            {'symbol': symbol, **val} if 'symbol' not in val and 's' not in val
            and 'instId' not in val and 'i' not in val and 'market' not in val
            and 'product_id' not in val else val
            for symbol, val in response.items()
        ]
    return []


def unwrap_trades_response(
    response: Any,
    candidate_paths: Optional[Sequence[Tuple[str, ...]]] = None,
) -> List[Any]:
    """
    Pull a trades LIST out of a wrapped API response.

    Most exchanges wrap trades in a status envelope like
    ``{'code': 0, 'data': [...]}`` or ``{'result': {'list': [...]}}``.
    Binance returns the list directly. This helper tries the obvious
    envelope keys first, then a configurable list of candidate paths,
    and finally falls back to the response itself if it's already a list.

    Args:
        response: raw response from ``get_market_trades`` (dict or list).
        candidate_paths: list of tuples of keys to try in order, e.g.
            ``[('result', 'list'), ('data',)]``. The first path whose
            terminal value is a list wins.

    Returns:
        list (possibly empty). Never raises.
    """
    if response is None:
        return []
    if isinstance(response, list):
        return response
    if not isinstance(response, dict):
        return []
    if candidate_paths is None:
        candidate_paths = [
            ('data',),
            ('result',),
            ('result', 'list'),
            ('result', 'data'),
            ('result', 'trades'),
            ('data', 'trades'),
            ('data', 'data'),
        ]
    for path in candidate_paths:
        node = response
        for key in path:
            if not isinstance(node, dict) or key not in node:
                node = None
                break
            node = node[key]
        if isinstance(node, list):
            return node
    return []


def parse_buyer_maker(trade: Optional[dict]) -> Optional[bool]:
    """
    Best-effort extraction of ``is_buyer_maker`` from a trade record.

    Checks ``isBuyerMaker`` / ``is_buyer_maker`` first, then falls back to
    inferring from ``side`` / ``bm`` / ``m`` (B/s or buy/sell strings, where
    'buy' / 'b' typically means the taker bought = buyer_maker=False).
    Returns None if the signal can't be determined or if ``trade`` is None.
    """
    if not trade:
        return None
    for key in ('isBuyerMaker', 'is_buyer_maker'):
        if key in trade:
            try:
                return bool(trade[key])
            except (TypeError, ValueError):
                pass
    for key in ('m', 'bm', 'buyerMaker'):
        if key in trade:
            val = trade[key]
            if isinstance(val, str):
                lv = val.strip().lower()
                if lv in ('buy', 'b'):
                    return False
                if lv in ('sell', 's'):
                    return True
                return None
            try:
                return bool(val)
            except (TypeError, ValueError):
                pass
    side = trade.get('side')
    if isinstance(side, str):
        lv = side.strip().lower()
        if lv in ('buy', 'b'):
            return False
        if lv in ('sell', 's', 'ask', 'a'):
            return True
    return None


__all__ = [
    'unwrap_trades_response',
    'parse_buyer_maker',
    'normalize_ticker_record',
    'unwrap_tickers_response',
    'clean_symbol',
    'apply_quote_aliases',
    'QUOTE_ALIASES',
    '_UNIFIED_TICKER_KEYS',
    'normalize_position_record',
    'unwrap_positions_response',
    '_UNIFIED_POSITION_KEYS',
    '_SIDE_CANON',
    '_MARGIN_MODE_BASIC',
]


# ── Unified position schema ─────────────────────────────────────────────────
# Every future SDK's ``my_position_normalize()`` returns a list of dicts whose
# keys come from ``_UNIFIED_POSITION_KEYS``. Values are coerced to the
# canonical Python types (float / int / str). Missing fields default to 0/'';
# zero-size positions are dropped by default (``skip_zero=True``).
_UNIFIED_POSITION_KEYS: Tuple[str, ...] = (
    'symbol',
    'side',
    'positionSide',
    'contracts',
    'entryPrice',
    'markPrice',
    'leverage',
    'unrealizedPnl',
    'liquidationPrice',
    'notional',
    'marginMode',
    'timestamp',
)


# Map the messy native side encodings to nexrade's canonical ``long``/``short``.
# Some exchanges encode the same idea many ways (B/A, Buy/Sell, 1/2, buy/sell);
# normalize_position_record falls back to the sign of the size field when this
# lookup fails and the caller passed ``side_from_sign=True`` (the default).
#
# Phemex uses ``Bought`` / ``Sold`` (capitalized past-tense) for position
# sides — included so the base map handles it without requiring a
# caller-supplied side_map override.
_SIDE_CANON: "dict[str, str]" = {
    'buy': 'long', 'sell': 'short',
    'bought': 'long', 'sold': 'short',
    'long': 'long', 'short': 'short',
    'b': 'long', 's': 'short',
    '1': 'long', '2': 'short',
    'true': 'long', 'false': 'short',
}


# Base margin-mode normalization. Per-exchange ``margin_mode_map`` overrides
# merge into this; everything else (numeric 0/1, the strings cross/isolated)
# is handled here. The two ``'isolated'`` keys at the bottom are intentional
# fallbacks: ``isolated`` → ``'isolated'`` and the second key (the typo trap
# where ``'crossed'`` was clobbered) needs to map to ``'cross'`` — but Python
# dicts dedupe, so the right value here is the intended one for the common
# write-side value.
_MARGIN_MODE_BASIC: "dict[Any, str]" = {
    0: 'cross', 1: 'isolated',
    '0': 'cross', '1': 'isolated',
    'cross': 'cross', 'isolated': 'isolated',
    'crossed': 'cross',
}


def normalize_position_record(
    raw: Any,
    *,
    symbol_keys: Sequence[str] = ('symbol', 'instId', 'contract', 'market',
                                 'contract_code', 'coin', 'pair', 'instrument_name'),
    symbol_prefix: str = '',
    symbol_fn: Optional[Callable[[str], str]] = None,
    nested_key: Optional[str] = None,
    size_keys: Sequence[str] = ('positionAmt', 'size', 'pos', 'currentQty', 'amount',
                                'quantity', 'szi', 'vol', 'volume', 'holdVol',
                                'current_amount', 'total', 'close_avbl'),
    side_keys: Sequence[str] = ('side', 'posSide', 'positionSide', 'holdSide',
                                'direction', 'position_type', 'positionType'),
    side_map: Optional["dict[Any, str]"] = None,
    side_from_sign: bool = True,
    entry_keys: Sequence[str] = ('entryPrice', 'avgPrice', 'avgPx', 'openAvgPrice',
                                'avgEntryPrice', 'cost_open', 'open_avg_price',
                                'entry_price', 'avg_entry_price', 'basePrice',
                                'open_price', 'openPriceAvg', 'price'),
    mark_keys: Sequence[str] = ('markPrice', 'markPx', 'mark_price'),
    leverage_keys: Sequence[str] = ('leverage', 'lever', 'leverageValue',
                                   'realLeverage', 'lever_rate', 'maxFixedLeverage'),
    pnl_keys: Sequence[str] = ('unRealizedProfit', 'unrealizedProfit', 'unrealisedPnl',
                              'unrealized_pnl', 'unrealizedPL', 'upl',
                              'profit_unreal', 'pnl', 'unrealized_value', 'net'),
    liq_keys: Sequence[str] = ('liquidationPrice', 'liqPrice', 'liqPx',
                              'liquidation_price', 'liquidationThreshold',
                              'liquidatePrice', 'liq_price'),
    notional_keys: Sequence[str] = ('notional', 'positionValue', 'notionalUsd',
                                   'value', 'position_value', 'markValue',
                                   'settle_value', 'current_value'),
    margin_mode_keys: Sequence[str] = ('marginMode', 'marginType', 'mgnMode',
                                      'margin_mode', 'tradeMode', 'mode', 'openType'),
    margin_mode_map: Optional["dict[Any, str]"] = None,
    position_side_keys: Sequence[str] = ('positionSide', 'posSide', 'holdSide', 'direction'),
    ts_keys: Sequence[str] = ('updatedTime', 'uTime', 'update_time', 'updateTime',
                            'ctime', 'timestamp', 'mtime', 'fillTime'),
    skip_zero: bool = True,
) -> dict:
    """Convert one raw position dict into the unified nexrade position schema.

    Each field accepts a list of candidate keys to try (case-sensitive).
    Missing fields default to ``0`` / ``''``. Zero-size records are dropped
    when ``skip_zero=True`` (the default), which matches the user-facing
    intent of ``my_position_normalize`` (only return positions you currently
    hold).

    The side-fallback chain is:
    1. ``canon[_pick(raw, side_keys).lower()]`` (via ``_SIDE_CANON`` merged with
       the caller-supplied ``side_map``).
    2. If that yields ``''`` and ``side_from_sign`` is True, derive from the sign
       of the size field (positive→long, negative→short, zero→fall through).

    Side is always canonical ``long``/``short``/``''``; the unsigned magnitude
    lives in the dedicated ``contracts`` field (sign stripped). One-way and
    hedge modes are distinguished via the separate ``positionSide`` key (raw leg
    name like ``long``/``short``/``both``/``net``).

    Args:
        raw: raw position dict from the exchange API.
        symbol_keys: candidate keys for the symbol field (e.g. ``instId`` for OKX).
        symbol_prefix: optional prefix to strip from the symbol before
            ``clean_symbol``.
        symbol_fn: optional per-exchange inverse-symbol callable applied to
            the native symbol after ``symbol_prefix`` handling and BEFORE
            ``clean_symbol``. Use it where ``clean_symbol`` would destroy the
            structure the inverse needs (``BTC-SWAP-USDT``, ``XBTUSDTM``,
            ``BTC_PERP``). Errors and empty returns fall back to the raw
            symbol.
        nested_key: if provided and ``raw[nested_key]`` is a dict, merge it
            into ``raw`` first (used by Kraken where fields live under
            ``raw['position']``).
        size_keys: candidate keys for the signed-or-unsigned size field.
        side_keys: candidate keys for the side field (Buy/Sell/long/short/etc).
        side_map: per-exchange extra aliases merged onto ``_SIDE_CANON``
            (use to map a numeric side like ``'1'``:``'long'``).
        side_from_sign: when True, fall back to the sign of ``size`` if no
            side field is present or recognized. Set to False for exchanges
            that return ``size`` as unsigned (Bybit, MEXC, Bitmart).
        entry_keys / mark_keys / leverage_keys / pnl_keys / liq_keys /
        notional_keys / margin_mode_keys / position_side_keys / ts_keys:
            candidate key lists per field.
        margin_mode_map: per-exchange overrides merged onto
            ``_MARGIN_MODE_BASIC`` (e.g. ``{'1':'isolated','2':'cross'}`` for
            MEXC's ``openType``).
        skip_zero: drop records whose absolute size is 0.

    Returns:
        Dict with exactly the keys in ``_UNIFIED_POSITION_KEYS``. Empty dict
        if ``raw`` is not a dict, no symbol can be resolved, the size is 0
        with ``skip_zero=True``, or any normalize step yields unusable input.
    """
    if not isinstance(raw, dict):
        return {}

    # One-level merge if the exchange nests the position under a sub-dict.
    if nested_key and isinstance(raw.get(nested_key), dict):
        raw = {**raw, **raw[nested_key]}

    raw_sym = _pick(raw, symbol_keys)
    if raw_sym is None:
        return {}
    symbol = str(raw_sym)
    if symbol_prefix and symbol.startswith(symbol_prefix):
        symbol = symbol[len(symbol_prefix):]
    if symbol_fn is not None:
        try:
            symbol = str(symbol_fn(symbol) or symbol)
        except Exception:
            pass
    symbol = clean_symbol(symbol)
    symbol = apply_quote_aliases(symbol)

    # Read signed size once; both ``side_from_sign`` fallback and ``contracts``
    # derive from the same number.
    size_raw = _pick(raw, size_keys)
    try:
        size = float(size_raw) if size_raw is not None else 0.0
    except (TypeError, ValueError):
        size = 0.0
    contracts = abs(size)
    if skip_zero and contracts == 0.0:
        return {}

    # Side: prefer the explicit field, then derive from sign.
    canon = {**_SIDE_CANON, **(side_map or {})}
    side_raw = _pick(raw, side_keys)
    side = ''
    if side_raw is not None:
        key = str(side_raw).strip().lower()
        side = canon.get(key, '')
    if not side and side_from_sign:
        side = 'long' if size > 0 else ('short' if size < 0 else '')

    # positionSide preserves the raw hedge leg name (long/short/both/net),
    # falling back to canonical side so one-way positions still carry a
    # useful value.
    pos_side_raw = _pick(raw, position_side_keys) or side
    pos_side = str(pos_side_raw).strip().lower() if pos_side_raw else side

    # marginMode: build a per-call map by merging base + caller map. ``bool``
    # values for crossMode (KuCoin) and similar are handled before lookup.
    mode_map = {**_MARGIN_MODE_BASIC, **(margin_mode_map or {})}
    mode_raw = _pick(raw, margin_mode_keys)
    if isinstance(mode_raw, bool):
        margin_mode = 'isolated' if mode_raw else 'cross'
    elif mode_raw is None:
        margin_mode = ''
    else:
        margin_mode = mode_map.get(mode_raw)
        if margin_mode is None:
            try:
                mlow = str(mode_raw).strip().lower()
                margin_mode = next(
                    (v for k, v in mode_map.items() if str(k).lower() == mlow),
                    '',
                )
            except Exception:
                margin_mode = ''

    timestamp = _coerce_int(_pick(raw, ts_keys))
    if 0 < timestamp < 10**11:
        timestamp *= 1000  # sec → ms promotion

    return {
        'symbol': symbol or '',
        'side': side or '',
        'positionSide': pos_side or '',
        'contracts': float(contracts),
        'entryPrice': _coerce_float(_pick(raw, entry_keys)),
        'markPrice': _coerce_float(_pick(raw, mark_keys)),
        'leverage': _coerce_float(_pick(raw, leverage_keys)),
        'unrealizedPnl': _coerce_float(_pick(raw, pnl_keys)),
        'liquidationPrice': _coerce_float(_pick(raw, liq_keys)),
        'notional': _coerce_float(_pick(raw, notional_keys)),
        'marginMode': margin_mode or '',
        'timestamp': timestamp,
    }


def unwrap_positions_response(
    response: Any,
    candidate_paths: Optional[Sequence[Tuple[str, ...]]] = None,
) -> List[Any]:
    """Pull a positions LIST out of a wrapped API response.

    Mirrors :func:`unwrap_trades_response` / :func:`unwrap_tickers_response`.
    Tries the obvious envelope keys first, then any caller-supplied
    ``candidate_paths``. Falls back to ``response`` itself when it's already
    a list. Always returns a list (possibly empty). Never raises.
    """
    if response is None:
        return []
    if isinstance(response, list):
        return response
    if not isinstance(response, dict):
        return []
    if candidate_paths is None:
        candidate_paths = [
            ('data',),
            ('result',),
            ('result', 'list'),
            ('result', 'data'),
            ('data', 'positions'),
            ('positions',),
            ('data', 'list'),
            ('assetPositions',),
            ('data', 'data'),
            ('openPositions',),
        ]
    for path in candidate_paths:
        node = response
        for key in path:
            if not isinstance(node, dict) or key not in node:
                node = None
                break
            node = node[key]
        if isinstance(node, list):
            return node
    return []