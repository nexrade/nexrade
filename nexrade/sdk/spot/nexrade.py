import atexit
import json
import orjson
import os
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from importlib import import_module
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Optional
from nexrade.sdk.base import Base

# ── Registry ───────────────────────────────────────────────────────────────────
_REGISTRY = {
    'binance':      ('nexrade.sdk.spot.binance',    'BinanceSpotSdk'),
    'bybit':        ('nexrade.sdk.spot.bybit',      'BybitSpotSdk'),
    'mexc':         ('nexrade.sdk.spot.mexc',       'MexcSpotSdk'),
    'aster':        ('nexrade.sdk.spot.aster',      'AsterSpotSdk'),
    'gate':         ('nexrade.sdk.spot.gate',       'GateSpotSdk'),
    'kucoin':       ('nexrade.sdk.spot.kucoin',     'KuCoinSpotSdk'),
    'okx':          ('nexrade.sdk.spot.okx',        'OkxSpotSdk'),
    'bitget':       ('nexrade.sdk.spot.bitget',     'BitgetSpotSdk'),
    'coinex':       ('nexrade.sdk.spot.coinex',     'CoinexSpotSdk'),
    'htx':          ('nexrade.sdk.spot.htx',        'HTXSpotSdk'),
    'kraken':       ('nexrade.sdk.spot.kraken',     'KrakenSpotSdk'),
    'bitmart':      ('nexrade.sdk.spot.bitmart',    'BitmartSpotSdk'),
    'bingx':        ('nexrade.sdk.spot.bingx',      'BingXSpotSdk'),
    'bitrue':       ('nexrade.sdk.spot.bitrue',     'BitrueSpotSdk'),
    'poloniex':     ('nexrade.sdk.spot.poloniex',   'PoloniexSpotSdk'),
    'coinbase':     ('nexrade.sdk.spot.coinbase',   'CoinbaseSpotSdk'),
    'cryptocom':    ('nexrade.sdk.spot.cryptocom',  'CryptocomSpotSdk'),
    'whitebit':     ('nexrade.sdk.spot.whitebit',   'WhiteBitSpotSdk'),
    'ascendex':     ('nexrade.sdk.spot.ascendex',   'AscendexSpotSdk'),
    'phemex':       ('nexrade.sdk.spot.phemex',     'PhemexSpotSdk'),
    'bithumb':      ('nexrade.sdk.spot.bithumb',    'BithumbSpotSdk'),
    'upbit':        ('nexrade.sdk.spot.upbit',      'UpbitSpotSdk'),
    'backpack':     ('nexrade.sdk.spot.backpack',   'BackpackSpotSdk'),
    'bitfinex':     ('nexrade.sdk.spot.bitfinex',   'BitfinexSpotSdk'),
    'xt':           ('nexrade.sdk.spot.xt',         'XtSpotSdk'),
    'bitunix':      ('nexrade.sdk.spot.bitunix',    'BitunixSpotSdk'),
    'lbank':        ('nexrade.sdk.spot.lbank',      'LBankSpotSdk'),
    'pionex':       ('nexrade.sdk.spot.pionex',     'PionexSpotSdk'),
    'toobit':       ('nexrade.sdk.spot.toobit',     'ToobitSpotSdk'),
    'weex':         ('nexrade.sdk.spot.weex',       'WeexSpotSdk'),
    'hotcoin':      ('nexrade.sdk.spot.hotcoin',    'HotcoinSpotSdk'),
    'blofin':       ('nexrade.sdk.spot.blofin',     'BlofinSpotSdk'),
    'orangex':      ('nexrade.sdk.spot.orangex',    'OrangexSpotSdk'),
    'coinw':        ('nexrade.sdk.spot.coinw',      'CoinwSpotSdk'),
    'probit':       ('nexrade.sdk.spot.probit',     'ProbitSpotSdk'),
    'deepcoin':     ('nexrade.sdk.spot.deepcoin',   'DeepcoinSpotSdk'),
    'btse':         ('nexrade.sdk.spot.btse',       'BtseSpotSdk'),
}

# Data providers — always loaded, not trading exchanges, excluded from list()/list_auth()
_PROVIDERS = {
    'coinmarketcap': ('nexrade.sdk.spot._coinmarketcap', 'CoinmarketCapSDK'),
    'coingecko':     ('nexrade.sdk.spot._coingecko',     'CoingeckoSDK'),
    'dexscreener':   ('nexrade.sdk.spot._dexscreener',   'DexscreenerSDK'),
    'coinpaprika':   ('nexrade.sdk.spot._coinpaprika',   'CoinpaprikaSDK'),
    'dia':           ('nexrade.sdk.spot._dia',           'DiaSDK'),
}

# Keys consumed by Spot itself — NOT forwarded to exchange configs
_MIXED_ONLY = {'exchanges', 'skip_exchanges', 'skip_exchange', 'account_map', 'env_data'}

# Exchanges skipped by default when the caller asks for exchanges='all'.
# The default set only trims the 'all' bulk request — an exchange the caller
# names explicitly is always loaded (see the resolution block in __init__).
#   ascendex — spot is shut down, so loading it only creates noisy failures.
#   coinex   — the API host answers 503 on every path, including the root.
#   probit   — the API sits behind a Cloudflare JS challenge that a plain
#              HTTP client cannot pass; every read comes back 403.
#   bitmart  — api-cloud-v2.bitmart.com does not resolve from some networks.
# Pass skip_exchanges=[] to opt back in explicitly.
_DEFAULT_SKIP_EXCHANGES = {'probit', 'ascendex', 'coinex', 'bitmart'}

# Extra fields to pull from the env account dict per exchange.
# Format: {exchange: {config_key: env_account_key}}
# Standard fields (api_key, secret, passphrase) are always extracted automatically.
_ACCOUNT_FIELD_MAP: Dict[str, Dict[str, str]] = {
    'ascendex': {'account_group': 'GROUP'},
}


class Spot(Base):
    """
    Multi-exchange aggregator. Config is flat — same structure as a single exchange SDK.

    Config keys
    -----------
    exchanges     : list of exchange names, or 'all' to load every registered exchange.
                    Default: 'all'
    skip_exchanges: list/string of exchange names to exclude after resolving exchanges.
                    Default: ['probit', 'ascendex', 'coinex', 'bitmart'] — venues whose
                    public API is currently unreachable (CoinEx answers 503 on every
                    path, Probit sits behind a Cloudflare JS challenge, BitMart's host
                    is unresolvable from some networks), plus Ascendex spot, which is
                    shut down. The default only applies when 'exchanges' is 'all':
                    an explicitly named exchange is never dropped, so
                    Spot({'exchanges': ['probit']}) loads probit. Pass
                    skip_exchanges=[] to opt every default-skipped venue back in
                    for 'all'. 'skip_exchange' is accepted as an alias, and an
                    explicitly supplied skip list always applies — including to
                    an explicitly named exchange.
    account_map   : dict controlling which env account key maps to which exchange.
                    'prefix'  — suffix appended to exchange name to find env key (default '_MAIN')
                                e.g. prefix='_MAIN' → looks for 'MEXC_MAIN', 'GATE_MAIN', ...
                    '<name>'  — explicit env key for a specific exchange
                                e.g. 'bybit': 'BYBIT_BOT2'
    env_data      : pre-parsed BOT_ACCOUNT dict. If omitted, auto-loaded from env var.
    (all other keys are forwarded as-is to every exchange SDK config)

    Examples
    --------
    mixed = Spot({
        'exchanges':     ['mexc', 'bybit', 'gate'],
        'scraping':      req.client(),
        'is_show_error': True,
        'account_map': {
            'prefix': '_MAIN',       # MEXC_MAIN, GATE_MAIN, ...
            'bybit':  'BYBIT_BOT2',  # bybit uses a specific account
        }
    })

    Access (all equivalent)
    -----------------------
    mixed.mexc
    mixed.mexc_spot
    mixed['gate']
    mixed['gate_spot']

    Auth vs public
    --------------
    Exchanges in 'exchanges' with no matching env credentials are still created
    with api_key="" — usable for public endpoints only.

    mixed.list()
    # {'mexc': 'auth', 'bybit': 'auth', 'gate': 'public'}

    mixed.list_auth()     # ['mexc', 'bybit']
    mixed.list_public()   # ['gate']
    mixed.is_auth('mexc') # True

    Data providers (always loaded, excluded from list()/list_auth())
    ----------------------------------------------------------------
    mixed.coinmarketcap        mixed.coinmarketcap_spot
    mixed.coingecko            mixed.coingecko_spot
    mixed.dexscreener          mixed.dexscreener_spot   (on-chain / DEX pairs)
    mixed.coinpaprika          mixed.coinpaprika_spot   (CEX market data, rank-ordered)
    mixed['coinmarketcap_spot']
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.logger = config.get('logger', None)
        self._clients: Dict[str, Any] = {}
        self._providers: Dict[str, Any] = {}
        self._auth: set = set()          # exchanges with non-empty api_key

        # ── Hoisted executor for cross-exchange parallel calls ───────────────
        # One executor per aggregator instance, sized via the `max_workers`
        # config knob (default: min(32, cpu_count*4)). Registered with atexit
        # so a missing explicit `close()` doesn't leak threads at interpreter
        # shutdown. Pass `max_workers=0` to fall back to inline (sequential)
        # execution — useful for tests and debugging.
        max_workers = config.get('max_workers', min(32, (os.cpu_count() or 4) * 4))
        if max_workers and max_workers > 0:
            self._executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix='nexrade-spot',
            )
            atexit.register(self._executor.shutdown, wait=False)
        else:
            self._executor = None

        # ── Resolve env_data ──────────────────────────────────────────────────
        env_data = config.get('env_data') or {}
        if not env_data:
            try:
                env_data = orjson.loads(os.environ.get('BOT_ACCOUNT', '{}'))
            except Exception:
                env_data = {}

        # ── Resolve exchange list ─────────────────────────────────────────────
        exchanges_cfg = config.get('exchanges', 'all')
        if exchanges_cfg == 'all' or exchanges_cfg == ['all']:
            exchanges = list(_REGISTRY.keys())
            # 'all' is a bulk request — the default skip set applies.
            is_explicit = False
        else:
            exchanges = [self._resolve(e) for e in self._as_list(exchanges_cfg)]
            # The caller named these exchanges, so they are asking for them
            # by name and the default skip set must not silently drop them.
            is_explicit = True

        # An explicitly supplied skip_exchanges / skip_exchange is the
        # caller's own instruction and always applies, to an explicit
        # request as well as to 'all'. Only the DEFAULT set yields to an
        # explicit request: without that, ``Spot(exchanges=['probit'])``
        # resolved to an empty aggregator and ``spot.probit`` raised
        # AttributeError, because probit is in _DEFAULT_SKIP_EXCHANGES.
        # The default set exists to keep ``exchanges='all'`` quiet, not to
        # make a named venue unreachable.
        #
        # Presence of the key is what counts, not its value: passing
        # skip_exchanges=None (or skip_exchange=None) has always meant "skip
        # nothing", and must keep meaning that.
        if 'skip_exchanges' in config:
            skip_cfg = config['skip_exchanges']
        elif 'skip_exchange' in config:
            skip_cfg = config['skip_exchange']
        else:
            skip_cfg = [] if is_explicit else _DEFAULT_SKIP_EXCHANGES
        skip_exchanges = {self._resolve(e) for e in self._as_list(skip_cfg)}
        exchanges = [e for e in exchanges if e not in skip_exchanges]

        # ── Build shared config (everything except mixed-only keys) ───────────
        shared = {k: v for k, v in config.items() if k not in _MIXED_ONLY}

        account_map = config.get('account_map', {})
        prefix = account_map.get('prefix', '_MAIN')

        # ── Init data providers (always loaded, independent of 'exchanges') ─────
        for name, (module_path, class_name) in _PROVIDERS.items():
            try:
                cls = getattr(import_module(module_path), class_name)
                self._providers[name] = cls(shared)
            except Exception as e:
                self.log(f"[Spot] Failed to init provider '{name}': {e}")

        # ── Init each exchange ────────────────────────────────────────────────
        # When ``strict_credentials=True``, an exchange explicitly named in
        # ``exchanges=`` that cannot find its BOT_ACCOUNT entry raises a
        # ``RuntimeError`` instead of silently loading as public-only.
        # Default is ``False`` to preserve the historical silent-fallback
        # behaviour; bots that want to catch misconfigured credentials early
        # should opt in. A warning is always logged so silent fallbacks are
        # still observable in the default mode.
        self.strict_credentials = bool(config.get('strict_credentials', False))

        for exchange in exchanges:
            if exchange not in _REGISTRY:
                self.log(f"[Spot] Unknown exchange '{exchange}', skipping")
                continue
            exc_cfg = self._build_config(exchange, env_data, shared, account_map, prefix)
            expected_creds = self._expected_credential_keys(account_map, exchange, prefix)
            if exc_cfg.get('api_key'):
                self._auth.add(exchange)
            elif expected_creds:
                msg = (
                    f"[Spot] No credentials for '{exchange}' — expected "
                    f"{expected_creds} in BOT_ACCOUNT. Loading as public-only. "
                    f"Set strict_credentials=True to raise on this condition."
                )
                if self.strict_credentials:
                    raise RuntimeError(msg)
                self.log(msg)
            try:
                module_path, class_name = _REGISTRY[exchange]
                cls = getattr(import_module(module_path), class_name)
                self._clients[exchange] = cls(exc_cfg)
            except Exception as e:
                self.log(f"[Spot] Failed to init {exchange}: {e}")

    @staticmethod
    def _expected_credential_keys(account_map, exchange, prefix):
        """List the BOT_ACCOUNT keys that *would* authenticate ``exchange``.

        Used by ``strict_credentials`` mode to surface a helpful error when
        the caller named an exchange in ``exchanges=`` but the env is
        missing the matching account entry. Returns ``[]`` when no env key
        is derivable (i.e. caller didn't name this exchange explicitly).
        """
        upper = exchange.upper()
        if exchange in account_map and exchange != 'prefix':
            return [account_map[exchange]]
        return [f'{upper}{prefix}', upper]

    @staticmethod
    def _as_list(value):
        """Normalize scalar/list config values into a list."""
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return list(value)

    # ── Access ─────────────────────────────────────────────────────────────────
    def _resolve(self, key: str) -> str:
        """Normalize 'gate_spot' → 'gate', 'MEXC' → 'mexc'."""
        return key.lower().removesuffix('_spot')

    def __getitem__(self, key: str):
        name = self._resolve(key)
        if name in self._clients:
            return self._clients[name]
        if name in self._providers:
            return self._providers[name]
        raise KeyError(f"'{name}' not loaded. Exchanges: {list(self._clients)} | Providers: {list(self._providers)}")

    def __getattr__(self, name: str):
        clients   = object.__getattribute__(self, '_clients')
        providers = object.__getattribute__(self, '_providers')
        key = self._resolve(name)
        if key in clients:
            return clients[key]
        if key in providers:
            return providers[key]
        raise AttributeError(f"'{name}' not configured. Exchanges: {list(clients)} | Providers: {list(providers)}")

    def get(self, exchange: str, default=None):
        key = self._resolve(exchange)
        return self._clients.get(key) or self._providers.get(key, default)

    def has(self, exchange: str) -> bool:
        key = self._resolve(exchange)
        return key in self._clients or key in self._providers

    def list(self) -> dict:
        """Returns {exchange: 'auth' | 'public'} for all loaded exchanges."""
        return {
            name: ('auth' if name in self._auth else 'public')
            for name in self._clients
        }

    def list_auth(self) -> list:
        """Returns exchange names that have valid credentials."""
        return [name for name in self._clients if name in self._auth]

    def list_public(self) -> list:
        """Returns exchange names loaded with empty credentials (public-only)."""
        return [name for name in self._clients if name not in self._auth]

    def is_auth(self, exchange: str) -> bool:
        """Returns True if the exchange was initialised with a non-empty api_key."""
        return self._resolve(exchange) in self._auth

    def list_providers(self) -> list:
        """Returns names of all loaded data providers (coingecko, coinmarketcap, defi...)."""
        return list(self._providers)

    # ── Cross-exchange helpers ─────────────────────────────────────────────────
    def _run_parallel(self, fn, names: list) -> dict:
        """
        Run fn(client, name) for each exchange in parallel using the hoisted
        thread pool. Returns {name: result}. Errors are logged and excluded
        from results.

        Uses ``self._executor`` (created once in ``__init__``) so we don't pay
        thread-spawn overhead on every call. Falls back to inline sequential
        execution when ``max_workers=0`` was passed at construction.
        """
        if not names:
            return {}
        results = {}
        if self._executor is None:
            for n in names:
                try:
                    results[n] = fn(self._clients[n], n)
                except Exception as e:
                    self.log(f"[Spot] {n} error: {e}")
            return results
        futures = {self._executor.submit(fn, self._clients[n], n): n for n in names}
        for future in as_completed(futures):
            name = futures[future]
            try:
                results[name] = future.result()
            except Exception as e:
                self.log(f"[Spot] {name} error: {e}")
        return results

    def close(self):
        """Shutdown the parallel executor. Idempotent; safe to call multiple times.

        Without this, the atexit hook registered in ``__init__`` will still
        shut down the pool when the interpreter exits, but calling close
        explicitly is the right thing to do in long-running bots and tests.
        """
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None

    def all_prices(self, symbol: str, candidates: list = None) -> dict:
        """Returns {exchange: ask_price} across all exchanges, fetched in parallel."""
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients]
        return self._run_parallel(lambda client, _: client.get_price(symbol), valid)

    def best_ask(self, symbol: str, candidates: list = None) -> tuple:
        """Returns (exchange_name, lowest_ask) across exchanges."""
        prices = self.all_prices(symbol, candidates)
        return min(
            ((n, p) for n, p in prices.items() if p and p > 0),
            key=lambda x: x[1],
            default=(None, float('inf'))
        )

    def best_bid(self, symbol: str, candidates: list = None) -> tuple:
        """Returns (exchange_name, highest_bid) across exchanges."""
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients]
        prices = self._run_parallel(lambda client, _: client.get_price(symbol, is_ask=False), valid)
        return max(
            ((n, p) for n, p in prices.items() if p and p > 0),
            key=lambda x: x[1],
            default=(None, 0.0)
        )

    def all_balances(self, token: str) -> dict:
        """Returns {exchange: {total, available}} for non-zero balances, fetched in parallel."""
        def _fetch(client, _):
            total, available = client.get_balance(token)
            return (total, available) if total > 0 else None

        raw = self._run_parallel(_fetch, list(self._clients))
        return {
            name: {'total': v[0], 'available': v[1]}
            for name, v in raw.items() if v is not None
        }

    def total_usdt(self) -> dict:
        """Returns {exchange: total_usdt_value} across all exchanges, fetched in parallel."""
        def _fetch(client, _):
            total, _, _ = client.total_assets()
            return total

        return self._run_parallel(_fetch, list(self._clients))

    def all_tickers_normalize(self, candidates: list = None) -> dict:
        """Returns ``{exchange: [normalized_ticker, ...]}`` across exchanges.

        Each ticker dict conforms to the unified nexrade schema (see
        ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``). Exchanges that
        fail (network / not loaded / no method) are silently omitted.
        """
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients and hasattr(self._clients[n], 'get_tickers_normalize')]
        return self._run_parallel(lambda client, _: client.get_tickers_normalize(), valid)

    # ── Config builder ─────────────────────────────────────────────────────────
    def _build_config(self, exchange: str, env_data: dict, shared: dict,
                      account_map: dict, prefix: str) -> dict:
        """
        Resolves credentials for an exchange from env_data.
        Priority:
          1. Explicit per-exchange key in account_map:  {'bybit': 'BYBIT_BOT2'}
          2. Prefix pattern:  'mexc' + '_MAIN'  → 'MEXC_MAIN'
          3. Bare upper name: 'MEXC'
        If nothing found → empty credentials (public-only access).
        """
        upper = exchange.upper()
        account = {}

        if exchange in account_map and exchange != 'prefix':
            # Explicit override: account_map['bybit'] = 'BYBIT_BOT2'
            account = env_data.get(account_map[exchange], {})
        else:
            # Try prefix then bare name
            for key in [f'{upper}{prefix}', upper]:
                if key in env_data:
                    account = env_data[key]
                    break

        cfg = {
            'api_key':    account.get('API_KEY', ''),
            'secret':     account.get('API_SECRET', ''),
            'passphrase': account.get('PASSPHRASE', ''),
            **shared,
        }
        # Inject any extra exchange-specific fields from the env account dict
        for config_key, env_key in _ACCOUNT_FIELD_MAP.get(exchange, {}).items():
            val = account.get(env_key)
            if val is not None:
                cfg[config_key] = val
        return cfg

        
if __name__ == "__main__":
   
    import time

    from utils import req
    env_data = orjson.loads(os.environ.get('NEXRADE_MIXED', '{}'))
    mixed = Spot({
        'env_data':     env_data,
        'exchanges':     ['all'],
        'scraping':      req.client(),
        'is_show_error': True,
        'account_map': {
            'prefix': '_MIXED',          # MEXC_MAIN, GATE_MAIN, ...
            # 'bybit':  'BYBIT_BOT2',     # bybit uses a different account
        }
    })

    print(mixed.list())                        # {'mexc': 'auth', ...}  — exchanges only
    print(mixed.list_auth())                   # ['mexc', 'bybit']
    print(mixed.list_public())                 # ['gate']
    print(mixed.list_providers())             # ['coinmarketcap', 'coingecko', 'defi']
    print(mixed.is_auth('mexc'))               # True
    print(mixed.mexc.get_price('BTCUSDT'))
    print(mixed['gate_spot'].get_price('BTCUSDT'))
    print(mixed.best_ask('BTCUSDT'))
    # Data providers
    print(mixed.coinmarketcap_spot)            # CoinmarketCapSDK instance
    print(mixed.coingecko_spot)                # CoingeckoSDK instance
    print(mixed['coinmarketcap_spot'])         # same via []
    start = time.time()
    print(mixed.all_prices('BTCUSDT'))
    print(time.time() - start)
