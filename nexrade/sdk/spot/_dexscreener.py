EXCHANGE = "dexscreener"

import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from typing import Any, Dict, List
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.dexscreener.v1.market import DexScreenerApi, CHAINS
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

PROVIDER = os.path.splitext(os.path.basename(__file__))[0].lstrip('_')

# /tokens/v1 accepts at most 30 addresses per call — larger batches are chunked.
MAX_ADDRESSES_PER_CALL = 30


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

class DexscreenerSDK(Base):
    """
    DexScreener data provider SDK — on-chain / DEX market data.

    Same core interface as CoingeckoSDK / CoinmarketCapSDK (get_price,
    get_prices, get_market_data, get_markets, get_trending, search) plus
    DEX-native lookups (get_pair, get_pairs, get_token_pairs, get_tokens,
    get_price_by_address, get_boosts, get_profiles, get_categories, get_cto,
    chains).

    Differences from the CEX-oriented providers — by design, not oversight:

    * Pairs are keyed by ``chain`` + ``address``, not ticker. ``symbol``
      lookups go through /latest/dex/search and resolve to the largest pool
      whose base token matches AND actually traded in the last 24h (see
      _resolve_pair) — pass ``chain`` to pin the network, ``min_liquidity`` /
      ``min_volume`` (USD, both default 10_000) to drop thin or quiet pools.
    * ``get_markets()`` is SYNTHESIZED: DexScreener has no market-cap-ranked
      coin list and no chain-wide pair listing. It returns the top boosted
      pairs by 24h volume — DEX-pair scoped, NOT market-cap ranked.
    * There is no ``get_global_market()`` (no such endpoint) and no OHLCV /
      kline method (DexScreener's public API serves none). ``get_categories()``
      is the nearest analogue: per-meta aggregate market cap / liquidity / volume.
    * ``rank`` is always 0 in normalized rows — kept for schema parity.
    * No authentication. All routes are public and rate-limited server-side
      (60 req/min on most, 300 req/min on /tokens/v1), so every method caches.

    Normalized output format (search / get_markets / get_pair / get_tokens / …):
        {
            'symbol':        'PEPE',          # base token symbol, uppercased
            'name':          'Pepe',
            'price':         0.001314,        # USD (wire value is a string)
            'market_cap':    1313390,
            'volume_24h':    2324638.26,
            'change_24h':    21.47,           # percent
            'rank':          0,               # always 0 — no market-cap rank on DEX
            'id':            '<pairAddress>',
            # DEX-native
            'chain':         'solana',
            'dex':           'raydium',
            'pair_address':  'FCEn…',
            'token_address': 'B5WT…',         # base token contract
            'base_token':    'PEPE',
            'quote_token':   'SOL',
            'base_address':  'B5WT…',
            'quote_address': 'So11…',
            'liquidity_usd': 362464.98,
            'fdv':           1313390,
            'price_native':  0.00001166,      # price in the quote token
            'txns_24h':      {'buys': 18206, 'sells': 18819},
            'url':           'https://dexscreener.com/solana/…',
            'created_at':    1716658709000,   # ms epoch, or None
            'boost_amount':  0.0,             # >0 only on get_markets/get_trending rows
        }
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key', None)      # public API; accepted for parity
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
        # Symbol resolution prefers pools at least this big (USD). Defaults are
        # what separates a canonical pool from a dead fork sitting on fake size
        # (see _resolve_pair); set either to 0 to disable the floor.
        self.min_liquidity = float(config.get('min_liquidity', 10_000) or 0)
        self.min_volume = float(config.get('min_volume', 10_000) or 0)
        self.default_chain = config.get('chain', None)
        self._delays = {
            '_universe':        60,
            'get_markets':      60,
            'get_trending':     60,
            'search':           30,
            'get_pair':         15,
            'get_pairs':        15,
            'get_token_pairs':  30,
            'get_tokens':       30,
            'get_boosts':       300,
            'get_profiles':     300,
            'get_categories':   300,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'DATA'
        self.exchange = PROVIDER
        self.session = DexScreenerApi(
            api_key=self.api_key,
            timeout=self.timeout,
            scraping=self.scraping,
            proxies=self.proxies
        )
        # No network calls above this line: every Spot() init builds all providers.

    # ── Core ──────────────────────────────────────────────────────────────────
    def is_success(self, response) -> bool:
        """Pair routes return {'pairs': [...]}; token/boost/profile routes a bare list."""
        if isinstance(response, list) and len(response) > 0:
            return True
        if isinstance(response, dict) and response.get('pairs'):
            return True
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
    # Rate limits here are the tightest of any provider (60 rpm), so every public
    # method funnels through these two instead of repeating the coingecko-style
    # inline blocks. `delay` keeps the repo-wide tri-state meaning:
    #   -1 → TTL from self.delays, 0 → always live, >0 → use cache if that fresh.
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

    # ── Normalization ─────────────────────────────────────────────────────────
    def _normalize_pair(self, pair: dict) -> dict:
        """Wire pair object → unified row. Every numeric field is coerced
        defensively: priceUsd arrives as a string, marketCap/liquidity/fdv are
        absent on brand-new pools."""
        pair = pair or {}
        base = pair.get('baseToken') or {}
        quote = pair.get('quoteToken') or {}
        liquidity = pair.get('liquidity') or {}
        volume = pair.get('volume') or {}
        change = pair.get('priceChange') or {}
        txns = (pair.get('txns') or {}).get('h24') or {}
        return {
            'symbol':        (base.get('symbol') or '').upper(),
            'name':          base.get('name') or '',
            'price':         float(pair.get('priceUsd') or 0),
            'market_cap':    float(pair.get('marketCap') or pair.get('fdv') or 0),
            'volume_24h':    float(volume.get('h24') or 0),
            'change_24h':    float(change.get('h24') or 0),
            'rank':          0,
            'id':            pair.get('pairAddress') or '',
            'chain':         pair.get('chainId') or '',
            'dex':           pair.get('dexId') or '',
            'pair_address':  pair.get('pairAddress') or '',
            'token_address': base.get('address') or '',
            'base_token':    (base.get('symbol') or '').upper(),
            'quote_token':   (quote.get('symbol') or '').upper(),
            'base_address':  base.get('address') or '',
            'quote_address': quote.get('address') or '',
            'liquidity_usd': float(liquidity.get('usd') or 0),
            'fdv':           float(pair.get('fdv') or 0),
            'price_native':  float(pair.get('priceNative') or 0),
            'txns_24h':      {'buys': int(txns.get('buys') or 0),
                              'sells': int(txns.get('sells') or 0)},
            'url':           pair.get('url') or '',
            'created_at':    pair.get('pairCreatedAt'),
            'boost_amount':  0.0,
        }

    def _normalize_boost(self, item: dict) -> dict:
        item = item or {}
        return {
            'chain':         item.get('chainId') or '',
            'token_address': item.get('tokenAddress') or '',
            'url':           item.get('url') or '',
            'description':   item.get('description') or '',
            'total_amount':  float(item.get('totalAmount') or 0),
            'icon':          item.get('icon') or '',
            'links':         item.get('links') or [],
        }

    def _normalize_profile(self, item: dict) -> dict:
        item = item or {}
        return {
            'chain':         item.get('chainId') or '',
            'token_address': item.get('tokenAddress') or '',
            'url':           item.get('url') or '',
            'description':   item.get('description') or '',
            'icon':          item.get('icon') or '',
            'header':        item.get('header') or '',
            'links':         item.get('links') or [],
            'cto':           bool(item.get('cto')),
        }

    @staticmethod
    def _normalize_category(item: dict) -> dict:
        item = item or {}
        change = item.get('marketCapChange') or {}
        return {
            'name':            item.get('name') or '',
            'slug':            item.get('slug') or '',
            'description':     item.get('description') or '',
            'market_cap':      float(item.get('marketCap') or 0),
            'liquidity_usd':   float(item.get('liquidity') or 0),
            'volume_24h':      float(item.get('volume') or 0),
            'token_count':     int(item.get('tokenCount') or 0),
            'change_24h':      float(change.get('h24') or 0),
            'change_1h':       float(change.get('h1') or 0),
        }

    @staticmethod
    def _as_addresses(addresses) -> List[str]:
        """str | list | tuple → list of stripped, non-empty addresses."""
        if addresses is None:
            return []
        if isinstance(addresses, str):
            addresses = addresses.split(',')
        return [str(a).strip() for a in addresses if str(a).strip()]

    @staticmethod
    def _chunks(items: list, size: int):
        for i in range(0, len(items), size):
            yield items[i:i + size]

    # ── Internal: boosted-token universe ──────────────────────────────────────
    def _universe(self, delay=-1) -> list:
        """
        Cached pool of normalized pairs synthesized from DexScreener's boosted
        tokens — the cheapest available stand-in for a market-wide listing,
        since the API has no chain-wide pair endpoint:

          1. /token-boosts/top/v1              (1 call, ~20-50 tokens)
          2. /tokens/v1/{chain}/{a1,a2,…}      (1 call per chain, ≤30 addrs each)

        Boosted tokens cluster on 2-4 chains, so a refresh costs ~3-5 requests.
        Shared by get_markets() and get_trending() so both are free after the
        first call inside the TTL.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "universe"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            # Boosts keep their own (longer) TTL unless this fetch was forced live.
            boosts = self.get_boosts(top=True, delay=0 if delay == 0 else -1)
            if not isinstance(boosts, list) or not boosts:
                return []
            # token_address → boost metadata, grouped per chain (order preserved)
            by_chain: Dict[str, Dict[str, dict]] = {}
            for boost in boosts:
                chain, address = boost.get('chain'), boost.get('token_address')
                if not chain or not address:
                    continue
                by_chain.setdefault(chain, {})[address] = boost

            rows, seen = [], set()
            for chain, addresses in by_chain.items():
                for chunk in self._chunks(list(addresses), MAX_ADDRESSES_PER_CALL):
                    response = self.session.get_tokens(chain, chunk)
                    if not self.is_success(response):
                        continue
                    for pair in response:
                        pair_address = pair.get('pairAddress') or ''
                        if not pair_address or pair_address in seen:
                            continue
                        seen.add(pair_address)
                        row = self._normalize_pair(pair)
                        row['boost_amount'] = float(
                            addresses.get(row['token_address'], {}).get('total_amount') or 0
                        )
                        rows.append(row)
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 60
            )
        except Exception as e:
            return self.log_error(e)

    def _resolve_pair(self, symbol: str, delay=-1, chain: str = None) -> dict:
        """
        Symbol → one normalized pair, via /latest/dex/search.

        A hot symbol has dozens of forks (live: "PEPE" returns 30 pools spread
        over base/ethereum/solana) and search results are not sorted by
        anything usable, so resolution is a three-step filter:

        1. Pools that never traded in 24h are always dropped — their priceUsd
           is the last trade, however old, so they cannot answer "what is X
           worth now".
        2. Prefer pools clearing ``min_liquidity`` / ``min_volume``. Dead forks
           sit on fabricated size (live examples: a PEPE fork with $60M
           liquidity and $0 volume, a WIF fork with $794M liquidity and $0.4 of
           volume, a LINK fork claiming $1.5B liquidity) — the floors are what
           separate those from the canonical pool. If nothing clears them the
           floors are relaxed rather than returning 0, so genuine small-cap
           memecoins still resolve.
        3. Rank survivors by market cap, then liquidity, then volume.

        This stays a heuristic: when the real pool falls outside the 30 rows
        search returns (live example: "WIF"), the price is wrong. Pass ``chain``
        to pin the network, or use ``get_price_by_address()`` / ``get_pair()``
        when the contract matters.

        Returns {} when nothing matches at all.
        """
        sym = (symbol or '').upper().strip()
        if not sym:
            return {}
        chain = chain or self.default_chain
        rows = self.search(sym, chain=chain, delay=delay)
        if not isinstance(rows, list):
            return {}
        exact = [r for r in rows if r['symbol'] == sym]
        # Search also matches token names and quote-side tokens — fall back to
        # whatever came back rather than returning nothing.
        pool = exact if exact else rows

        def candidates(min_liquidity, min_volume):
            return [r for r in pool
                    if r['volume_24h'] > 0
                    and r['liquidity_usd'] >= min_liquidity
                    and r['volume_24h'] >= min_volume]

        survivors = candidates(self.min_liquidity, self.min_volume) \
            or candidates(0, 0)
        if not survivors:
            return {}
        return max(survivors, key=lambda r: (
            r['market_cap'], r['liquidity_usd'], r['volume_24h']
        ))

    # ── Provider-parity methods ───────────────────────────────────────────────
    # Signature order keeps the CoinGecko/CoinMarketCap positional slots intact
    # (symbol/limit/page, then delay) so `spot.coingecko` → `spot.dexscreener`
    # swaps without breaking positional calls; `chain` is appended last.
    def get_price(self, symbol: str, delay=-1, chain: str = None) -> float:
        """USD price of a token, resolved to its largest live DEX pool (see _resolve_pair)."""
        try:
            return float(self._resolve_pair(symbol, delay, chain).get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_prices(self, symbols: list, delay=-1, chain: str = None) -> dict:
        """{SYMBOL: usd_price}. One search per symbol (each cached)."""
        try:
            return {
                (s or '').upper(): float(
                    self._resolve_pair(s, delay, chain).get('price') or 0
                )
                for s in (symbols or [])
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_data(self, symbol: str, delay=-1, chain: str = None) -> dict:
        """Full normalized row for one token's best pool; {} when unknown."""
        try:
            return self._resolve_pair(symbol, delay, chain)
        except Exception as e:
            return self.log_error(e)

    def get_markets(self, limit: int = 50, page: int = 1, delay=-1,
                    chain: str = None) -> list:
        """
        Top DEX pairs by 24h volume — SYNTHESIZED from the boosted-token
        universe (see _universe). DEX-pair scoped and NOT market-cap ranked;
        DexScreener exposes no chain-wide listing to rank.
        """
        try:
            rows = self._universe(delay=delay)
            if not isinstance(rows, list):
                return []
            if chain:
                rows = [r for r in rows if r['chain'] == chain]
            rows = sorted(rows, key=lambda r: r['volume_24h'], reverse=True)
            start = max(0, (page - 1) * limit)
            return rows[start:start + limit]
        except Exception as e:
            return self.log_error(e)

    def get_trending(self, limit: int = 20, delay=-1, chain: str = None) -> list:
        """Hottest boosted tokens, ordered by boost amount (same cached fetch
        as get_markets, so no extra rate-limit cost)."""
        try:
            rows = self._universe(delay=delay)
            if not isinstance(rows, list):
                return []
            if chain:
                rows = [r for r in rows if r['chain'] == chain]
            rows = sorted(rows, key=lambda r: (r['boost_amount'], r['volume_24h']),
                          reverse=True)
            return rows[:limit]
        except Exception as e:
            return self.log_error(e)

    def get_price_by_address(self, chain: str, token_address: str, delay=-1) -> float:
        """USD price for a known contract address — no symbol resolution needed."""
        try:
            rows = self.get_tokens(chain, token_address, delay=delay)
            if not isinstance(rows, list) or not rows:
                return 0
            return float(rows[0].get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    # ── Search ────────────────────────────────────────────────────────────────
    def search(self, query: str, chain: str = None, delay=-1) -> list:
        """
        Search pairs by token symbol, name, pair address or token address.
        Up to 30 normalized rows. `chain` filters after the fetch, so the raw
        result is cached per query and reused for any chain.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        query = (query or '').strip()
        if not query:
            return []
        cache_key = f"search:{query.lower()}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        rows = cached
        if rows is None:
            try:
                response = self.session.search_pairs(query)
                if not self.is_success(response):
                    raise Exception(response)
                rows = self._cache_write(
                    self.redis_cache.STATE_CURRENCIES, cache_key,
                    [self._normalize_pair(p) for p in response.get('pairs') or []],
                    delay, 30
                )
            except Exception as e:
                return self.log_error(e)
        if chain:
            rows = [r for r in rows if r['chain'] == chain]
        return rows

    # ── DEX-native: pairs ─────────────────────────────────────────────────────
    def get_pair(self, chain: str, pair_address: str, delay=-1) -> dict:
        """One pool by chain + pair (pool) address; {} when unknown."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = f"pair:{chain}:{(pair_address or '').lower()}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_pairs(chain, pair_address)
            if not self.is_success(response):
                raise Exception(response)
            pairs = response.get('pairs') or []
            if not pairs:
                return {}
            return self._cache_write(
                self.redis_cache.TICKER, cache_key,
                self._normalize_pair(pairs[0]), delay, 15
            )
        except Exception as e:
            return self.log_error(e)

    def get_pairs(self, chain: str, pair_addresses, delay=-1) -> list:
        """Up to 30 pools in one call (comma-joined on the wire)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        addresses = self._as_addresses(pair_addresses)
        if not addresses:
            return []
        cache_key = f"pairs:{chain}:{','.join(sorted(a.lower() for a in addresses))}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            rows = []
            for chunk in self._chunks(addresses, MAX_ADDRESSES_PER_CALL):
                response = self.session.get_pairs(chain, chunk)
                if not self.is_success(response):
                    continue
                rows += [self._normalize_pair(p) for p in response.get('pairs') or []]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 15)
        except Exception as e:
            return self.log_error(e)

    def get_token_pairs(self, chain: str, token_address: str, limit: int = None,
                        delay=-1) -> list:
        """Every pool a token trades in on one chain, normalized."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = f"tokenpairs:{chain}:{(token_address or '').lower()}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_token_pairs(chain, token_address, limit=limit)
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_pair(p) for p in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 30)
        except Exception as e:
            return self.log_error(e)

    def get_tokens(self, chain: str, token_addresses, delay=-1) -> list:
        """Latest pool per token address (≤30 per wire call; chunked above that)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        addresses = self._as_addresses(token_addresses)
        if not addresses:
            return []
        cache_key = f"tokens:{chain}:{','.join(sorted(a.lower() for a in addresses))}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            rows = []
            for chunk in self._chunks(addresses, MAX_ADDRESSES_PER_CALL):
                response = self.session.get_tokens(chain, chunk)
                if not self.is_success(response):
                    continue
                rows += [self._normalize_pair(p) for p in response]
            return self._cache_write(self.redis_cache.TICKER, cache_key, rows, delay, 30)
        except Exception as e:
            return self.log_error(e)

    # ── DEX-native: discovery ─────────────────────────────────────────────────
    def get_boosts(self, top: bool = True, delay=-1) -> list:
        """
        Boosted tokens (paid promotion). top=True → most-boosted,
        top=False → most recently boosted.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = f"boosts:{'top' if top else 'latest'}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_token_boosts('top' if top else 'latest')
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_boost(i) for i in response]
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    def get_profiles(self, recent: bool = False, delay=-1) -> list:
        """Tokens with a claimed/paid DexScreener profile (socials, website, CTO flag)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = f"profiles:{'recent' if recent else 'latest'}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_token_profiles(
                'recent-updates' if recent else 'latest'
            )
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_profile(i) for i in response]
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    def get_categories(self, delay=-1) -> list:
        """
        Trending meta categories with aggregate market cap / liquidity / volume.
        The closest thing DexScreener offers to global market stats — there is
        no get_global_market() because the API has no such endpoint.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "metas:trending"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_metas_trending()
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_category(i) for i in response]
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    def get_cto(self, delay=-1) -> list:
        """Community takeovers — tokens whose original deployer walked away."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "cto"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_cto()
            if not self.is_success(response):
                raise Exception(response)
            rows = [self._normalize_profile(i) for i in response]
            return self._cache_write(
                self.redis_cache.STATE_CURRENCIES, cache_key, rows, delay, 300
            )
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def chains() -> List[str]:
        """Known chainIds served by DexScreener (static — no list endpoint exists)."""
        return list(CHAINS)


if __name__ == "__main__":
    sdk = DexscreenerSDK({'enable_cache': False, 'is_show_error': True})
    print(sdk.get_price('PEPE'))
    print(sdk.get_prices(['PEPE', 'WIF', 'WETH']))
    print(sdk.get_market_data('WETH'))
    print(len(sdk.search('pepe')), sdk.search('pepe')[:1])
    print(len(sdk.get_markets(limit=10)))
    print(len(sdk.get_trending(limit=5)))
    print(len(sdk.get_boosts()), len(sdk.get_profiles()))
    print(sdk.get_categories()[:2])
    # DEX-native lookups on a known Solana pool / token
    print(sdk.get_pair('solana', 'FCEnSxyJfRSKsz6tASUENCsfGwKgkH6YuRn1AMmyHhZn'))
    print(sdk.get_price_by_address('solana', 'B5WTLaRwaUQpKk7ir1wniNB6m5o8GgMrimhKMYan2R6B'))

DexscreenerSDK.EXCHANGE_INFO = EXCHANGE_INFO
