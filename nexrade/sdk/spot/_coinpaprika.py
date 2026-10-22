EXCHANGE = "coinpaprika"

import inspect
import os
import sys
import requests
from datetime import datetime
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from typing import Any, Dict, List
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.coinpaprika.v1.market import CoinPaprikaApi, QUOTES, INTERVALS
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

PROVIDER = os.path.splitext(os.path.basename(__file__))[0].lstrip('_')

# /tickers caps at 2000 assets on the free plan (and takes no offset), so that
# is also the ceiling for a single get_markets() page window.
MAX_TICKERS = 2000


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'DATA',
    'supports_testnet': True,
    'timeframes': {},
    'sentinels': {
        # (none)
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        # (none extracted — fill in manually)
    },
}

class CoinpaprikaSDK(Base):
    """
    CoinPaprika data provider SDK — CEX market data for 12,000+ coins.

    Same core interface as CoingeckoSDK / CoinmarketCapSDK / DexscreenerSDK
    (get_price, get_prices, get_market_data, get_markets, get_trending,
    get_global_market, search) plus CoinPaprika-native lookups (get_coin,
    get_coin_markets, get_coin_events, get_exchanges, get_exchange,
    get_exchange_markets, get_tags, get_tag, convert_price,
    get_ticker_by_contract, get_klines, get_historical_ticks, get_key_info).

    What makes CoinPaprika different — by design, not oversight:

    * **Coins are keyed by a slug id** (``btc-bitcoin``, ``eth-ethereum``), not a
      ticker. Every symbol-taking method resolves through ``_coin_id``: the
      cached top-N ticker window first (free), then ``/search/`` with
      ``modifier=symbol_search`` picking the best rank. Pass a full id and the
      resolution is skipped.
    * **The quota is MONTHLY, not per-minute** — free is 20,000 requests/month
      with no burst limit and no rate-limit header. That inverts the usual
      tuning: TTLs here are long by design (a ``/tickers`` call is ~1.6 MB and
      one request), and ``get_markets`` pages by slicing ONE cached window
      instead of re-fetching per page. Do not set ``delay=0`` in a hot loop.
    * **``get_markets`` is genuinely rank-ordered** (unlike DexScreener/DIA):
      ``/tickers`` returns active coins by market-cap rank, so ``rank`` is real
      and ``limit``/``page`` behave like CoinGecko's. The free plan caps the
      window at 2000 assets.
    * **``get_trending`` is SYNTHESIZED** — CoinPaprika publishes no trending
      feed. It returns the biggest 24h movers from the cached window
      (``losers=True`` for the downside), documented as a proxy, not a real
      social/interest ranking.
    * **OHLCV is plan-gated and thin on the free tier**: ``/ohlcv/historical``
      serves only the last 24 hours at ``24h`` granularity, so ``get_klines``
      yields at most a couple of daily rows there. For real candle history use
      ``get_historical_ticks`` (``/tickers/{id}/historical``: price + volume +
      market cap, daily back a year on free) — it is close/volume, not OHLC.
    * **No testnet, no auth on the free host.** A key switches the base URL to
      ``api-pro.coinpaprika.com`` and is sent as the whole ``Authorization``
      header (no ``Bearer``). ``eth_dominance`` and ``markets`` are 0 in
      ``get_global_market`` — ``/global`` does not publish them.

    Normalized output format (get_markets / get_trending / get_market_data / search):
        {
            'symbol':       'BTC',
            'name':         'Bitcoin',
            'price':        81203.17,
            'market_cap':   1631091168068,
            'volume_24h':   28691834893.9,
            'change_24h':   4.2,             # percent
            'rank':         1,               # real market-cap rank
            'id':           'btc-bitcoin',   # CoinPaprika slug id
            # CoinPaprika-native
            'quote':              'USD',
            'change_1h':          -0.02,
            'change_6h':          0.28,
            'change_12h':         0.16,
            'change_7d':          3.1,
            'change_30d':         -5.4,
            'change_1y':          42.0,
            'market_cap_change_24h': 4.2,
            'volume_24h_change_24h': 29.27,
            'total_supply':   20086550,
            'max_supply':     21000000,
            'beta_value':     1.02291,
            'ath_price':      126198.0,
            'percent_from_ath': -35.6,
            'last_updated':   '2026-09-19T11:04:16Z',
        }
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key', None)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 20)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.redis_cache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.quote = (config.get('quote') or 'USD').upper()
        self.base_url = config.get('base_url', None)
        # TTLs are deliberately long: the quota is 20k requests/MONTH on the
        # free plan, so a fresh number is worth more than a fresh request.
        self._delays = {
            '_tickers':          300,
            'get_markets':       300,
            'get_trending':      300,
            'get_global_market': 300,
            'search':            300,
            '_coin_id':          86400,     # slug ids effectively never change
            'get_coin':          86400,
            'get_coin_markets':  900,
            'get_coin_events':   3600,
            'get_exchanges':     3600,
            'get_exchange':      3600,
            'get_exchange_markets': 900,
            'get_tags':          86400,
            'get_tag':           86400,
            'convert_price':     120,
            'get_ticker':        60,
            'get_klines':        600,
            'get_historical_ticks': 600,
            'get_key_info':      900,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'DATA'
        self.exchange = PROVIDER
        self.session = CoinPaprikaApi(
            api_key=self.api_key,
            timeout=self.timeout,
            scraping=self.scraping,
            proxies=self.proxies,
            base_url=self.base_url
        )
        # No network calls above this line: every Spot() init builds all providers.

    # ── Core ──────────────────────────────────────────────────────────────────
    def is_success(self, response) -> bool:
        """
        CoinPaprika answers HTTP 200 with {'error': 'id not found'} /
        {'error': 'invalid parameters'}, so the payload has to be checked, not
        the status. Anything carrying an `error` key is a failure.
        """
        if isinstance(response, dict) and 'error' in response:
            return False
        if isinstance(response, list):
            return len(response) > 0
        if isinstance(response, dict):
            return bool(response)
        return False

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
#         return self.error_message
    # ── Cache helpers ─────────────────────────────────────────────────────────
    # Same shape as DexscreenerSDK: the monthly quota makes caching the primary
    # control, so every public method funnels through these. `delay` keeps the
    # repo-wide tri-state meaning: -1 → TTL from self.delays, 0 → always live,
    # >0 → use cache if that fresh.
    def _cache_read(self, namespace, key, delay):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(namespace, self._cache_key(), key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        return None

    def _cache_write(self, namespace, key, value, delay, fallback_ttl):
        self.redis_cache.save_data(
            namespace, self._cache_key(), key, value,
            delay if delay > 0 else fallback_ttl
        )
        return value

    def _ttl(self, func_name, delay):
        return delay if delay != -1 else self.delays.get(func_name, 0)

    @staticmethod
    def _iso_to_ms(value):
        """
        CoinPaprika timestamps are ISO-8601 UTC with a literal 'Z'
        ('2026-09-18T00:00:00Z'). Python <3.11's datetime.fromisoformat rejects
        the 'Z', and the repo floor is 3.9, so parse the fixed format directly.
        Returns None when the value is missing or malformed.
        """
        if not value:
            return None
        try:
            return int(datetime.strptime(
                str(value).replace('Z', '+0000'), '%Y-%m-%dT%H:%M:%S%z'
            ).timestamp() * 1000)
        except Exception:
            return None

    # ── Normalization ─────────────────────────────────────────────────────────
    def _normalize_tick(self, tick: dict, quote: str = None) -> dict:
        """
        Wire tick object → unified row. The quote block is looked up
        case-insensitively because /tickers echoes the requested casing and
        /ohlcv wants lowercase — one normalizer has to survive both.
        """
        tick = tick or {}
        quote = (quote or self.quote or 'USD')
        quotes = tick.get('quotes') or {}
        q = quotes.get(quote) or quotes.get(quote.upper()) or {}
        if not q:
            # Single-quote responses key the block by whatever was asked for.
            for key, value in quotes.items():
                if str(key).upper() == quote.upper() and isinstance(value, dict):
                    q = value
                    break
        return {
            'symbol':       (tick.get('symbol') or '').upper(),
            'name':         tick.get('name') or '',
            'price':        float(q.get('price') or 0),
            'market_cap':   float(q.get('market_cap') or 0),
            'volume_24h':   float(q.get('volume_24h') or 0),
            'change_24h':   float(q.get('percent_change_24h') or 0),
            'rank':         int(tick.get('rank') or 0),
            'id':           tick.get('id') or '',
            # CoinPaprika-native
            'quote':                 quote.upper(),
            'change_1h':             float(q.get('percent_change_1h') or 0),
            'change_6h':             float(q.get('percent_change_6h') or 0),
            'change_12h':            float(q.get('percent_change_12h') or 0),
            'change_7d':             float(q.get('percent_change_7d') or 0),
            'change_30d':            float(q.get('percent_change_30d') or 0),
            'change_1y':             float(q.get('percent_change_1y') or 0),
            'market_cap_change_24h': float(q.get('market_cap_change_24h') or 0),
            'volume_24h_change_24h': float(q.get('volume_24h_change_24h') or 0),
            'total_supply':  float(tick.get('total_supply') or 0),
            'max_supply':    float(tick.get('max_supply') or 0),
            'beta_value':    float(tick.get('beta_value') or 0),
            'ath_price':     float(q.get('ath_price') or 0),
            'percent_from_ath': float(q.get('percent_from_price_ath') or 0),
            'last_updated':  tick.get('last_updated'),
        }

    def _normalize_coin(self, item: dict) -> dict:
        """/coins and /search currency rows — identity only, no price."""
        item = item or {}
        return {
            'symbol':    (item.get('symbol') or '').upper(),
            'name':      item.get('name') or '',
            'rank':      int(item.get('rank') or 0),
            'id':        item.get('id') or '',
            'type':      item.get('type') or '',
            'is_active': bool(item.get('is_active')),
            'is_new':    bool(item.get('is_new')),
        }

    def _normalize_ohlcv(self, row: dict, quote: str = None) -> list:
        """
        OHLCV row → the repo's kline list:
        [ts_ms, open, high, low, close, volume, quote_volume, n_trades].
        CoinPaprika publishes neither quote volume nor a trade count, so both
        are 0 — documented, not a parse failure.
        """
        row = row or {}
        return [
            self._iso_to_ms(row.get('time_open')),
            float(row.get('open') or 0),
            float(row.get('high') or 0),
            float(row.get('low') or 0),
            float(row.get('close') or 0),
            float(row.get('volume') or 0),
            0.0,
            0,
        ]

    # ── Symbol → id resolution ────────────────────────────────────────────────
    def _coin_id(self, symbol: str, delay=-1) -> str:
        """
        Resolve a ticker symbol (or pass through a CoinPaprika slug id) to an id.

        A slug id always contains '-' (``btc-bitcoin``) and a bare symbol never
        does, so the two are unambiguous. Otherwise: look the symbol up in the
        cached ticker window (no request), then fall back to /search/ with
        ``modifier=symbol_search`` and take the best rank. Mappings are cached
        for a day — ids are effectively permanent.
        """
        raw = (symbol or '').strip()
        if not raw:
            return ''
        if '-' in raw:
            return raw.lower()
        sym = raw.upper()
        delay = self._ttl('_coin_id', delay)
        cache_key = f"idmap:{sym}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            for row in self._tickers(limit=MAX_TICKERS, delay=delay):
                if row.get('symbol') == sym:
                    return self._cache_write(
                        self.redis_cache.STATE_CURRENCIES, cache_key,
                        row.get('id') or '', delay, 86400
                    )
            response = self.session.search(
                sym, limit=10, categories='currencies', modifier='symbol_search'
            )
            currencies = response.get('currencies') or [] if isinstance(response, dict) else []
            exact = [c for c in currencies if (c.get('symbol') or '').upper() == sym]
            best = exact or currencies
            if not best:
                return self._cache_write(
                    self.redis_cache.STATE_CURRENCIES, cache_key, '', delay, 3600
                )
            # Lowest rank number = most prominent asset with that symbol.
            winner = min(best, key=lambda c: c.get('rank') or 10**9)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key,
                winner.get('id') or '', delay, 86400
            )
        except Exception as e:
            self.log_error(e)
            return ''

    def _tickers(self, limit: int = None, delay=-1, quote: str = None) -> list:
        """
        Cached top-N tickers by rank (the window every symbol lookup and
        get_markets() page slices from). One request per TTL regardless of how
        many symbols are asked for. Cached PER QUOTE — a `quote` override is a
        distinct window, so EUR and USD never collide.
        """
        delay = self._ttl('_tickers', delay)
        quote = (quote or self.quote or 'USD').upper()
        limit = min(int(limit or MAX_TICKERS), MAX_TICKERS)
        cache_key = f"tickers:{quote}:{limit}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_tickers(quotes=quote, limit=limit)
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_tick(t, quote) for t in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 300)
        except Exception as e:
            return self.log_error(e)

    # ── Provider-parity methods ───────────────────────────────────────────────
    # Signature order keeps the CoinGecko/CoinMarketCap positional slots intact
    # (symbol/limit/page, then delay) so providers stay swappable; the
    # CoinPaprika-only `quote` is appended last.
    def get_price(self, symbol: str, delay=-1, quote: str = None) -> float:
        """USD (or `quote`) price for a symbol or slug id."""
        try:
            return float(self.get_market_data(symbol, delay, quote).get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_prices(self, symbols: list, delay=-1, quote: str = None) -> dict:
        """{SYMBOL: price} — served from the one cached ticker window."""
        try:
            quote = (quote or self.quote or 'USD').upper()
            lookup = {r['symbol']: r['price']
                      for r in self._tickers(limit=MAX_TICKERS, delay=delay, quote=quote)}
            prices = {}
            for symbol in (symbols or []):
                sym = (symbol or '').strip().upper()
                if not sym:
                    continue
                if sym in lookup:
                    prices[sym] = lookup[sym]
                else:
                    # Outside the top-2000 window: resolve and fetch that one.
                    prices[sym] = float(self.get_price(symbol, delay, quote) or 0)
            return prices
        except Exception as e:
            return self.log_error(e)

    def get_market_data(self, symbol: str, delay=-1, quote: str = None) -> dict:
        """Full normalized row for one coin; {} when unknown."""
        try:
            quote = (quote or self.quote or 'USD').upper()
            for row in self._tickers(limit=MAX_TICKERS, delay=delay, quote=quote):
                if row.get('symbol') == (symbol or '').strip().upper():
                    return row
            coin_id = self._coin_id(symbol, delay=delay)
            if not coin_id:
                return {}
            return self.get_ticker(coin_id, delay=delay, quote=quote)
        except Exception as e:
            return self.log_error(e)

    def get_markets(self, limit: int = 250, page: int = 1, delay=-1,
                    quote: str = None) -> list:
        """
        Top coins by market-cap rank. Genuinely rank-ordered (CoinPaprika's
        /tickers is), so this is a real market list — unlike the synthesized
        versions on the DEX/oracle providers. The free plan caps the window at
        2000 assets; paging slices one cached fetch.
        """
        try:
            quote = (quote or self.quote or 'USD').upper()
            limit = max(1, int(limit or 250))
            page = max(1, int(page or 1))
            window = min(limit * page, MAX_TICKERS)
            rows = self._tickers(limit=window, delay=delay, quote=quote)
            if not isinstance(rows, list):
                return []
            start = (page - 1) * limit
            return rows[start:start + limit]
        except Exception as e:
            return self.log_error(e)

    def get_trending(self, limit: int = 20, delay=-1, losers: bool = False,
                     quote: str = None) -> list:
        """
        SYNTHESIZED — CoinPaprika publishes no trending feed. Returns the
        biggest 24h movers from the cached ticker window (``losers=True`` for
        the downside). A price-momentum proxy, not a social/interest ranking:
        do not read it as "what people are searching for".
        """
        try:
            rows = self._tickers(limit=MAX_TICKERS, delay=delay, quote=quote)
            if not isinstance(rows, list):
                return []
            ranked = sorted(rows, key=lambda r: r['change_24h'], reverse=not losers)
            return ranked[:max(1, int(limit or 20))]
        except Exception as e:
            return self.log_error(e)

    def get_global_market(self, delay=-1) -> dict:
        """
        Global market stats from /global. Normalized to the provider-parity
        keys plus CoinPaprika's own ATH/change fields. ``eth_dominance`` and
        ``markets`` are 0 — /global publishes neither (kept for schema parity
        so cross-provider code does not KeyError).
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "global"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_global()
            if not self.is_success(response):
                raise Exception(response)
            result = {
                'total_market_cap': float(response.get('market_cap_usd') or 0),
                'total_volume_24h': float(response.get('volume_24h_usd') or 0),
                'btc_dominance':    float(response.get('bitcoin_dominance_percentage') or 0),
                'eth_dominance':    0.0,      # not published by /global
                'active_coins':     int(response.get('cryptocurrencies_number') or 0),
                'markets':          0,        # not published by /global
                'change_24h':       float(response.get('market_cap_change_24h') or 0),
                # CoinPaprika-native
                'volume_24h_change_24h':   float(response.get('volume_24h_change_24h') or 0),
                'market_cap_ath':          float(response.get('market_cap_ath_value') or 0),
                'market_cap_ath_date':     response.get('market_cap_ath_date'),
                'volume_24h_ath':          float(response.get('volume_24h_ath_value') or 0),
                'volume_24h_ath_date':     response.get('volume_24h_ath_date'),
                'volume_24h_percent_from_ath': float(response.get('volume_24h_percent_from_ath') or 0),
                'volume_24h_percent_to_ath':   float(response.get('volume_24h_percent_to_ath') or 0),
                'last_updated':            response.get('last_updated'),
            }
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, result, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    def search(self, query: str, limit: int = 6, delay=-1) -> list:
        """
        Search coins by symbol or name. Returns normalized currency rows
        ({symbol, name, rank, id, type, is_active, is_new}) — the /search/
        payload's other categories (exchanges, icos, people, tags) are dropped
        for parity with the other providers; call session.search() for the raw
        multi-category response.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        query = (query or '').strip()
        if not query:
            return []
        cache_key = f"search:{query.lower()}:{limit}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.search(query, limit=limit, categories='currencies')
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_coin(c) for c in response.get('currencies') or []]
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    # ── CoinPaprika-native: single ticker ─────────────────────────────────────
    def get_ticker(self, symbol: str, delay=-1, quote: str = None) -> dict:
        """One coin's full tick (all percent-change buckets, supply, ATH)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        quote = (quote or self.quote or 'USD').upper()
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id:
            return {}
        cache_key = f"ticker:{coin_id}:{quote}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_ticker(coin_id, quotes=quote)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.TICKER, cache_key,
                self._normalize_tick(response, quote), delay, 60
            )
        except Exception as e:
            return self.log_error(e)

    # ── CoinPaprika-native: coin metadata ─────────────────────────────────────
    def get_coin(self, symbol: str, delay=-1) -> dict:
        """
        Descriptive coin data from /coins/{id}: supply, tags, links, team,
        description, proof type, hashing algorithm. No price — use get_ticker.
        Returned raw (the payload is wide and mostly static).
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id:
            return {}
        cache_key = f"coin:{coin_id}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_coin(coin_id)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 86400
            )
        except Exception as e:
            return self.log_error(e)

    def get_coin_markets(self, symbol: str, delay=-1, quote: str = None) -> list:
        """Every market (exchange + pair) a coin trades on, with per-market quotes."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        quote = (quote or self.quote or 'USD').upper()
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id:
            return []
        cache_key = f"coinmarkets:{coin_id}:{quote}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_coin_markets(coin_id)
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_market(m, quote) for m in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 900)
        except Exception as e:
            return self.log_error(e)

    def get_coin_events(self, symbol: str, delay=-1) -> list:
        """Upcoming/past events for a coin (conferences, releases, forks). Raw payload."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id:
            return []
        cache_key = f"coinevents:{coin_id}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_coin_events(coin_id)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 3600
            )
        except Exception as e:
            return self.log_error(e)

    def _normalize_market(self, market: dict, quote: str) -> dict:
        """Exchange/coin market row → flat dict with the requested quote price."""
        market = market or {}
        quotes = market.get('quotes') or {}
        q = quotes.get(quote) or quotes.get(quote.upper()) or {}
        return {
            'exchange_id':      market.get('exchange_id') or market.get('id') or '',
            'exchange_name':    market.get('exchange_name') or '',
            'pair':             market.get('pair') or '',
            'base_currency_id': market.get('base_currency_id') or '',
            'quote_currency_id': market.get('quote_currency_id') or '',
            'category':         market.get('category') or '',
            'market_url':       market.get('market_url') or '',
            'fee_type':         market.get('fee_type') or '',
            'outlier':          bool(market.get('outlier')),
            'trust_score':      market.get('trust_score'),
            'price':            float(q.get('price') or 0),
            'volume_24h':       float(q.get('volume_24h') or 0),
            'last_updated':     market.get('last_updated'),
        }

    # ── CoinPaprika-native: exchanges ─────────────────────────────────────────
    def get_exchanges(self, delay=-1) -> list:
        """
        Every exchange CoinPaprika tracks (~1141 rows, ~840 KB, no pagination).
        Cached for an hour — this is one request, not a per-call cost.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "exchanges"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_exchanges()
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 3600
            )
        except Exception as e:
            return self.log_error(e)

    def get_exchange(self, exchange_id: str, delay=-1) -> dict:
        """One exchange by id (e.g. 'binance'). Raw payload."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        exchange_id = (exchange_id or '').strip().lower()
        if not exchange_id:
            return {}
        cache_key = f"exchange:{exchange_id}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_exchange(exchange_id)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 3600
            )
        except Exception as e:
            return self.log_error(e)

    def get_exchange_markets(self, exchange_id: str, delay=-1, quote: str = None) -> list:
        """Every market on one exchange, normalized."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        quote = (quote or self.quote or 'USD').upper()
        exchange_id = (exchange_id or '').strip().lower()
        if not exchange_id:
            return []
        cache_key = f"exchangemarkets:{exchange_id}:{quote}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_exchange_markets(exchange_id)
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_market(m, quote) for m in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 900)
        except Exception as e:
            return self.log_error(e)

    # ── CoinPaprika-native: tags ──────────────────────────────────────────────
    def get_tags(self, delay=-1) -> list:
        """All tags/categories (~240 rows): id, name, description, type, counters."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "tags"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_tags()
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 86400
            )
        except Exception as e:
            return self.log_error(e)

    def get_tag(self, tag_id: str, delay=-1) -> dict:
        """One tag by id; pass additional_fields via session.get_tag for members."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        tag_id = (tag_id or '').strip().lower()
        if not tag_id:
            return {}
        cache_key = f"tag:{tag_id}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_tag(tag_id)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 86400
            )
        except Exception as e:
            return self.log_error(e)

    # ── CoinPaprika-native: history / OHLCV ───────────────────────────────────
    def get_klines(self, symbol: str, limit: int = None, start: str = None,
                   end: str = None, interval: str = None, quote: str = None,
                   delay=-1) -> list:
        """
        OHLC candles in the repo's kline row format
        ([ts_ms, open, high, low, close, volume, 0.0, 0]).

        With NO ``start``, this returns the last full day + today via
        /ohlcv/latest + /ohlcv/today — the only OHLCV the free plan serves,
        and the sensible "give me recent candles" default (2 rows).

        With a ``start``, it queries /ohlcv/historical. Free plan gates that
        hard: only the last 24 hours at ``24h`` granularity — a wider/finer
        window returns a plan-error payload, which surfaces as the error
        sentinel. For real daily candle history use get_historical_ticks
        (price/volume/market-cap back a year) instead.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        quote = (quote or self.quote or 'USD')
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id:
            return []
        # /ohlcv/* wants a LOWERCASE quote — uppercase is rejected outright.
        quote_lc = quote.lower()
        cache_key = f"klines:{coin_id}:{quote_lc}:{start}:{end}:{interval}:{limit}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            if start:
                response = self.session.get_ohlcv_historical(
                    coin_id, start=start, end=end, limit=limit,
                    interval=interval, quote=quote_lc
                )
                if not self.is_success(response):
                    raise Exception(response)
                raw = response
            else:
                # Free-tier default: last full day + today, no date window needed.
                raw = []
                latest = self.session.get_ohlcv_latest(coin_id, quote=quote_lc)
                if self.is_success(latest):
                    raw += latest if isinstance(latest, list) else [latest]
                today = self.session.get_ohlcv_today(coin_id, quote=quote_lc)
                if self.is_success(today):
                    raw += today if isinstance(today, list) else [today]
                if not raw:
                    raise Exception(latest)
            rows = [self._normalize_ohlcv(r, quote_lc) for r in raw]
            rows = [r for r in rows if r[0] is not None]
            rows.sort(key=lambda r: r[0])
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 600)
        except Exception as e:
            return self.log_error(e)

    def get_ohlcv_latest(self, symbol: str, quote: str = None, delay=-1) -> list:
        """
        Last FULL day's OHLCV as one kline row
        ([ts_ms, open, high, low, close, volume, 0.0, 0]); {} when the symbol
        cannot be resolved.
        """
        try:
            quote = (quote or self.quote or 'USD')
            coin_id = self._coin_id(symbol, delay=delay)
            if not coin_id:
                return {}
            response = self.session.get_ohlcv_latest(coin_id, quote=quote.lower())
            if not self.is_success(response):
                raise Exception(response)
            rows = response if isinstance(response, list) else [response]
            return self._normalize_ohlcv(rows[0], quote.lower())
        except Exception as e:
            return self.log_error(e)

    def get_ohlcv_today(self, symbol: str, quote: str = None, delay=-1) -> list:
        """
        Today's OHLCV so far as one kline row; {} when the symbol cannot be
        resolved.
        """
        try:
            quote = (quote or self.quote or 'USD')
            coin_id = self._coin_id(symbol, delay=delay)
            if not coin_id:
                return {}
            response = self.session.get_ohlcv_today(coin_id, quote=quote.lower())
            if not self.is_success(response):
                raise Exception(response)
            rows = response if isinstance(response, list) else [response]
            return self._normalize_ohlcv(rows[0], quote.lower())
        except Exception as e:
            return self.log_error(e)

    def get_historical_ticks(self, symbol: str, start: str, end: str = None,
                             interval: str = '1d', limit: int = None,
                             quote: str = None, delay=-1) -> list:
        """
        Historical price/volume/market-cap points from /tickers/{id}/historical.
        Each row: {'timestamp': ISO, 'ts_ms': int, 'price': f, 'volume_24h': f,
        'market_cap': f}.

        ``start`` is REQUIRED by the route (ISO-8601, yyyy-mm-dd, or unix
        seconds). Free plan: daily back 1 year, hourly back 1 day, no sub-hour
        intervals — an out-of-window request returns an error payload naming the
        plan rather than raising.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        quote = (quote or self.quote or 'USD')
        coin_id = self._coin_id(symbol, delay=delay)
        if not coin_id or not start:
            return []
        cache_key = f"ticks:{coin_id}:{start}:{end}:{interval}:{quote}:{limit}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_ticker_historical(
                coin_id, start=start, end=end, limit=limit,
                quote=quote, interval=interval
            )
            if not self.is_success(response):
                raise Exception(response)
            rows = [{
                'timestamp':  r.get('timestamp'),
                'ts_ms':      self._iso_to_ms(r.get('timestamp')),
                'price':      float(r.get('price') or 0),
                'volume_24h': float(r.get('volume_24h') or 0),
                'market_cap': float(r.get('market_cap') or 0),
            } for r in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 600)
        except Exception as e:
            return self.log_error(e)

    # ── CoinPaprika-native: tools ─────────────────────────────────────────────
    def convert_price(self, amount: float, base: str, quote: str, delay=-1) -> dict:
        """
        Convert `amount` of one asset into another via /price-converter.
        Both sides accept a symbol or a slug id. Returns the raw payload
        ({base_currency_id, quote_currency_id, price, amount, converted, …}).
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        base_id = self._coin_id(base, delay=delay)
        quote_id = self._coin_id(quote, delay=delay)
        if not base_id or not quote_id:
            return {}
        cache_key = f"convert:{base_id}:{quote_id}:{amount}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.convert_price(base_id, quote_id, amount)
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 120
            )
        except Exception as e:
            return self.log_error(e)

    def get_ticker_by_contract(self, platform: str, contract_address: str,
                               quote: str = None, delay=-1) -> dict:
        """
        Tick object for a token by platform id + contract address
        (e.g. platform='eth-ethereum'). Normalized like get_ticker.
        """
        try:
            quote = (quote or self.quote or 'USD').upper()
            platform = (platform or '').strip().lower()
            contract_address = (contract_address or '').strip()
            if not platform or not contract_address:
                return {}
            response = self.session.get_contract_ticker(platform, contract_address)
            if not self.is_success(response):
                raise Exception(response)
            return self._normalize_tick(response, quote)
        except Exception as e:
            return self.log_error(e)

    def get_key_info(self, delay=-1) -> dict:
        """
        API-key plan / activation / monthly usage from /key/info.
        Pro host only (404s on the free host) and requires a key — returns
        {} when unauthenticated.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        if not self.api_key:
            return {}
        cache_key = "keyinfo"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_key_info()
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, response, delay, 900
            )
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def quotes() -> List[str]:
        """Quote currencies the API accepts (docs list)."""
        return list(QUOTES)

    @staticmethod
    def intervals() -> List[str]:
        """Historical-tick intervals the API accepts (plan-gated availability)."""
        return list(INTERVALS)


if __name__ == "__main__":
    sdk = CoinpaprikaSDK({'enable_cache': False, 'is_show_error': True})
    print(sdk.get_price('BTC'))
    print(sdk.get_prices(['BTC', 'ETH', 'SOL']))
    print(sdk.get_market_data('ETH'))
    print(len(sdk.get_markets(limit=5)), sdk.get_markets(limit=3))
    print(len(sdk.get_trending(limit=5)))
    print(sdk.get_global_market())
    print(len(sdk.search('eth')), sdk.search('eth')[:2])
    # CoinPaprika-native
    print(sdk.get_coin('BTC').get('name'), sdk.get_coin('BTC').get('proof_type'))
    print(len(sdk.get_coin_markets('BTC')))
    print(len(sdk.get_exchanges()), len(sdk.get_tags()))
    print(sdk.convert_price(1, 'BTC', 'ETH'))
    print(sdk.get_ohlcv_latest('BTC'))
    print(sdk.get_historical_ticks('BTC', start='2026-09-15', interval='1d', limit=3))
    print(sdk.get_key_info())

CoinpaprikaSDK.EXCHANGE_INFO = EXCHANGE_INFO
