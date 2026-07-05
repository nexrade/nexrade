"""
nexrade.utils.normalize
=======================

Response-normalization helpers shared across exchange SDKs.

These are static utilities — they don't depend on SDK state. They live here
so SDKs can compose them (`from nexrade.utils.normalize import unwrap_trades_response`)
rather than inheriting them from `Base` (which is for instance-level helpers).
"""

from typing import Any, Iterable, List, Optional, Sequence, Tuple


# ── Unified ticker schema ─────────────────────────────────────────────────────
# Every spot SDK's `get_ticker_normalize()` returns a list of dicts whose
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
]