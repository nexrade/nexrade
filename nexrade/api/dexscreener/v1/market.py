import requests
from typing import Any, Dict, List, Optional

import pyureq

# DexScreener has no public "list chains" endpoint, so the served chainIds are
# kept as a static constant. Harvested live from /latest/dex/search across
# several queries (solana, base, bsc, ethereum, arbitrum, ...). NOT exhaustive —
# DexScreener lists new chains regularly, and `chain_id` is never validated
# against this list (an unknown chain simply returns no pairs).
CHAINS: List[str] = [
    'abstract', 'aptos', 'arbitrum', 'avalanche', 'base', 'berachain',
    'blast', 'bsc', 'celo', 'cronos', 'ethereum', 'flare', 'hyperliquid',
    'kava', 'linea', 'near', 'optimism', 'polygon', 'pulsechain', 'robinhood',
    'scroll', 'sonic', 'solana', 'starknet', 'sui', 'ton', 'tron', 'xrpl',
    'zksync',
]


class DexScreenerApi:
    """
    Thin REST client for DexScreener's public data API (https://api.dexscreener.com).

    All routes below are public and unauthenticated — DexScreener does not gate
    them behind a key. `api_key` is accepted for config parity with the other
    providers and sent as a bearer token when present, so a future paid tier
    works without touching call sites.

    Rate limits are strict (60 requests/min on most routes, 300/min on
    /tokens/v1) and enforced server-side with an HTML 429 page, not JSON.
    `public_request` therefore never raises on a non-JSON body — it returns an
    error dict that `is_success()` rejects. Caching lives in the SDK layer.

    No testnet exists; TESTNET_URL mirrors MAINNET_URL so the `testnet` flag is
    a no-op (repo convention).
    """

    MAINNET_URL = 'https://api.dexscreener.com'
    TESTNET_URL = MAINNET_URL

    def __init__(self, api_key: Optional[str] = None, timeout: int = 20,
                 scraping=requests, proxies: Optional[Dict] = None,
                 testnet: bool = False):
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

    # ── Internal ──────────────────────────────────────────────────────────────

    def public_request(self, method: str, path: str, params: dict = None) -> Any:
        """
        Make a public request through the configured scraping transport.

        Returns parsed JSON on success. Cloudflare fronts this API and answers
        unknown routes / rate-limit hits with an HTML page, so a non-JSON body
        is returned as ``{'error': <status>, 'html_error': <snippet>}`` instead
        of raising JSONDecodeError.
        """
        url = self.base_url + path
        headers = {'Accept': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        kwargs: Dict[str, Any] = {
            'headers': headers,
            'params': params,
            'timeout': self.timeout,
        }
        if self.proxies:
            kwargs['proxies'] = self.proxies
        # Authenticated reads (API key present) ride the pyureq session;
        # public reads stay on the configurable transport.
        transport = self.session if self.api_key else self.scraping
        response = transport.request(method, url, **kwargs)
        try:
            return response.json()
        except Exception:
            text = ''
            try:
                text = response.text[:200]
            except Exception:
                pass
            return {
                'error': getattr(response, 'status_code', 0),
                'html_error': text,
            }

    def is_success(self, response) -> bool:
        """
        Pair routes wrap results in {'schemaVersion': …, 'pairs': [...]};
        token/profile/boost routes return a bare array. An error dict (see
        public_request) or an empty payload is not a success.
        """
        if isinstance(response, list):
            return len(response) > 0
        if isinstance(response, dict):
            if 'error' in response or 'html_error' in response:
                return False
            if 'pairs' in response:
                return len(response.get('pairs') or []) > 0
            return bool(response)
        return False

    @staticmethod
    def _join(addresses) -> str:
        """Accept a str or list of addresses → comma-joined (whitespace stripped)."""
        if isinstance(addresses, (list, tuple, set)):
            addresses = ','.join(str(a) for a in addresses)
        return str(addresses).replace(' ', '')

    # ── Pair endpoints ────────────────────────────────────────────────────────

    def search_pairs(self, query: str, params: dict = None):
        """
        Search pairs by token symbol, name, pair address or token address.
        GET /latest/dex/search?q=  →  {'schemaVersion': …, 'pairs': [...]}  (max 30)
        """
        params = dict(params or {})
        params['q'] = query
        return self.public_request('GET', '/latest/dex/search', params)

    def get_pairs(self, chain_id: str, pair_addresses, params: dict = None):
        """
        Pair(s) by chain + pair address(es). Up to 30 comma-separated addresses
        are accepted by the route and all come back in 'pairs'.
        GET /latest/dex/pairs/{chainId}/{pairAddress[,…]}
        """
        return self.public_request(
            'GET', f'/latest/dex/pairs/{chain_id}/{self._join(pair_addresses)}', params
        )

    # ── Token endpoints ───────────────────────────────────────────────────────

    def get_tokens(self, chain_id: str, token_addresses, params: dict = None):
        """
        Latest pair per token address (≤30 per call; 300 req/min route).
        GET /tokens/v1/{chainId}/{addr1,addr2,…}  →  bare array of pair objects
        """
        return self.public_request(
            'GET', f'/tokens/v1/{chain_id}/{self._join(token_addresses)}', params
        )

    def get_token_pairs(self, chain_id: str, token_address: str, limit: int = None,
                        version: int = 1, params: dict = None):
        """
        Every pair a token is quoted in on one chain.
        GET /token-pairs/v1/{chainId}/{tokenAddress}?v=1&limit=N  →  bare array
        """
        params = dict(params or {})
        params['v'] = version
        if limit:
            params['limit'] = limit
        return self.public_request(
            'GET', f'/token-pairs/v1/{chain_id}/{token_address}', params
        )

    # ── Discovery endpoints (60 req/min) ──────────────────────────────────────

    def get_token_boosts(self, which: str = 'top', params: dict = None):
        """
        Boosted tokens. which='top' → most-boosted, 'latest' → recently boosted.
        GET /token-boosts/{top|latest}/v1  →  bare array {chainId, tokenAddress,
        totalAmount, description, icon, header, openGraph, links[], url}
        """
        route = 'latest' if str(which).lower() == 'latest' else 'top'
        return self.public_request('GET', f'/token-boosts/{route}/v1', params)

    def get_token_profiles(self, which: str = 'latest', params: dict = None):
        """
        Token profiles (tokens that paid for/claimed a profile).
        which='latest' → /token-profiles/latest/v1,
        'recent'/'recent-updates' → /token-profiles/recent-updates/v1
        →  bare array {chainId, tokenAddress, description, links[], cto, …}
        """
        route = 'recent-updates' if str(which).lower().startswith('recent') else 'latest'
        return self.public_request('GET', f'/token-profiles/{route}/v1', params)

    def get_cto(self, params: dict = None):
        """
        Community takeovers (tokens whose original dev abandoned them).
        GET /community-takeovers/latest/v1  →  bare array
        """
        return self.public_request('GET', '/community-takeovers/latest/v1', params)

    def get_ads(self, params: dict = None):
        """GET /ads/latest/v1  →  bare array"""
        return self.public_request('GET', '/ads/latest/v1', params)

    def get_metas_trending(self, params: dict = None):
        """
        Trending meta categories with aggregate stats — the closest thing this
        API has to global market data.
        GET /metas/trending/v1  →  bare array {name, slug, marketCap, liquidity,
        volume, tokenCount, marketCapChange{m5,h1,h6,h24}, marketCapDelta{…}}
        """
        return self.public_request('GET', '/metas/trending/v1', params)

    def get_meta(self, slug: str, params: dict = None):
        """
        One meta category by slug (see get_metas_trending).
        GET /metas/meta/v1/{slug}
        """
        return self.public_request('GET', f'/metas/meta/v1/{slug}', params)

    def get_orders(self, chain_id: str, token_address: str, params: dict = None):
        """
        Paid orders (boosts/ads) attached to a token.
        GET /orders/v1/{chainId}/{tokenAddress}
        """
        return self.public_request('GET', f'/orders/v1/{chain_id}/{token_address}', params)
