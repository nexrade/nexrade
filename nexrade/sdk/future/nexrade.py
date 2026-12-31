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
from typing import Any, Dict
from nexrade.sdk.base import Base

# ── Registry ────────────────────────────────────────────────────────────────
_REGISTRY = {
    'gate':    ('nexrade.sdk.future.gate',    'GateFutureSdk'),
    'bitget':  ('nexrade.sdk.future.bitget',  'BitgetFutureSdk'),
    'kucoin':  ('nexrade.sdk.future.kucoin',  'KuCoinFutureSdk'),
    'binance': ('nexrade.sdk.future.binance', 'BinanceFutureSdk'),
    'bingx':   ('nexrade.sdk.future.bingx',   'BingXFutureSdk'),
    'okx':     ('nexrade.sdk.future.okx',     'OkxFutureSdk'),
    'coinex':  ('nexrade.sdk.future.coinex',  'CoinexFutureSdk'),
    'kraken':  ('nexrade.sdk.future.kraken',  'KrakenFutureSdk'),
    'cryptocom': ('nexrade.sdk.future.cryptocom', 'CryptocomFutureSdk'),
    'htx':     ('nexrade.sdk.future.htx',     'HTXFutureSdk'),
    'whitebit': ('nexrade.sdk.future.whitebit', 'WhiteBitFutureSdk'),
    'btse':    ('nexrade.sdk.future.btse',    'BtseFutureSdk'),
    'bitmart': ('nexrade.sdk.future.bitmart', 'BitmartFutureSdk'),
    'bybit':  ('nexrade.sdk.future.bybit',  'BybitFutureSdk'),
    'mexc':   ('nexrade.sdk.future.mexc',   'MexcFutureSdk'),
    'phemex': ('nexrade.sdk.future.phemex', 'PhemexFutureSdk'),
    'hyperliquid': ('nexrade.sdk.future.hyperliquid', 'HyperliquidFutureSdk'),
    'aster': ('nexrade.sdk.future.aster', 'AsterFutureSdk'),
    'grvt': ('nexrade.sdk.future.grvt', 'GrvtFutureSdk'),
    'xt': ('nexrade.sdk.future.xt', 'XtFutureSdk'),
    'bitrue': ('nexrade.sdk.future.bitrue', 'BitrueFutureSdk'),
    'weex': ('nexrade.sdk.future.weex', 'WeexFutureSdk'),
    'poloniex': ('nexrade.sdk.future.poloniex', 'PoloniexFutureSdk'),
    'toobit': ('nexrade.sdk.future.toobit', 'ToobitFutureSdk'),
    'hotcoin': ('nexrade.sdk.future.hotcoin', 'HotcoinFutureSdk'),
    'aden':    ('nexrade.sdk.future.aden',    'AdenFutureSdk'),
    'bitunix': ('nexrade.sdk.future.bitunix', 'BitunixFutureSdk'),
    'apex':    ('nexrade.sdk.future.apex',    'ApexFutureSdk'),
    'gateperpdex': ('nexrade.sdk.future.gateperpdex', 'GateperpdexFutureSdk'),
    'orangex':   ('nexrade.sdk.future.orangex',   'OrangexFutureSdk'),
    'blofin':  ('nexrade.sdk.future.blofin',  'BlofinFutureSdk'),
    'coinw':   ('nexrade.sdk.future.coinw',   'CoinwFutureSdk'),
    'extended': ('nexrade.sdk.future.extended', 'ExtendedFutureSdk'),
    'deepcoin': ('nexrade.sdk.future.deepcoin', 'DeepcoinFutureSdk'),
    'lighter': ('nexrade.sdk.future.lighter', 'LighterFutureSdk'),
    # trade.xyz — Hyperliquid's `xyz` HIP-3 builder dex (equities/FX/commodities).
    'tradexyz': ('nexrade.sdk.future.tradexyz', 'TradexyzFutureSdk'),
    # Polymarket Perps — pUSD-margined perps on Polygon, EIP-712 signed.
    'polymarket': ('nexrade.sdk.future.polymarket', 'PolymarketFutureSdk'),
    # Kalshi Perps — CFTC-regulated centralized margin market, RSA-PSS/Ed25519
    # private-key signed (`api_key` is the key id, `secret` the PEM).
    'kalshi': ('nexrade.sdk.future.kalshi', 'KalshiFutureSdk'),
    # Ondo Perps — USD-settled perps (crypto + tokenized equities), API-key
    # HMAC auth; markets addressed as <BASE>-USD.P.
    'ondoperps': ('nexrade.sdk.future.ondoperps', 'OndoperpsFutureSdk'),
}

# Keys consumed by Futures itself — NOT forwarded to exchange configs
_MIXED_ONLY = {'exchanges', 'account_map', 'env_data', 'skip_exchanges', 'skip_exchange'}

# Extra fields to pull from the env account dict per exchange.
# Standard fields (api_key, secret, passphrase) are always extracted automatically.
_ACCOUNT_FIELD_MAP: Dict[str, Dict[str, str]] = {
    # Extended settles on Starknet: the "secret" is a Stark PRIVATE key (the
    # SDK maps API_SECRET -> secret), and these two extras come off the same
    # API management page. Without all three, order methods skip instead of
    # raising; reads still work with just API_KEY.
    'extended': {'stark_public_key': 'STARK_PUBLIC_KEY',
                 'vault_id': 'VAULT_ID'},
    # Lighter has no api-key string — credentials are (account_index,
    # api_key_index, api_private_key). API_KEY is a placeholder for the
    # aggregator's auth flag; the real signer inputs are these two.
    'lighter': {'account_index': 'ACCOUNT_INDEX',
                'api_key_index': 'API_KEY_INDEX'},
}

# Venues excluded from exchanges='all' in the Futures aggregator. Mirrors the
# spot aggregator's default-skip concept: these futures endpoints are broken
# at the network level right now, so loading them only produces per-cycle
# error logs and empty boards.
#   bitmart  — api-cloud-v2.bitmart.com does not resolve from some networks.
#   coinex   — futures board returns an empty list; the venue answers other
#              paths but tickers come back nothing usable.
# Pass skip_exchanges=[] to opt back in explicitly.
_DEFAULT_SKIP_EXCHANGES = {'bitmart', 'coinex'}


class Futures(Base):
    """
    Multi-exchange futures aggregator. Config is flat — same structure as a single
    exchange future SDK.

    Config keys
    -----------
    exchanges     : list of exchange names, or 'all' to load every registered exchange.
                    Default: 'all'
    skip_exchanges: list/string of exchange names to exclude after resolving exchanges.
                    Default: ['bitmart', 'coinex'] — venues whose public futures API
                    is currently unreachable (BitMart's host is unresolvable from
                    some networks; CoinEx's board returns nothing usable). The
                    default only applies when 'exchanges' is 'all': an explicitly
                    named exchange is never dropped, so
                    Futures({'exchanges': ['bitmart']}) loads bitmart. Pass
                    skip_exchanges=[] to opt every default-skipped venue back in
                    for 'all'. 'skip_exchange' is accepted as an alias, and an
                    explicitly supplied skip list always applies — including to
                    an explicitly named exchange.
    account_map   : dict controlling which env account key maps to which exchange.
                    'prefix'  — suffix appended to exchange name to build env key.
                                e.g. prefix='_MAIN' → looks for 'BYBIT_MAIN', 'GATE_MAIN', ...
                    '<name>'  — explicit env key for a specific exchange.
                                e.g. 'bybit': 'BYBIT_BOT2'
    env_data      : pre-parsed BOT_ACCOUNT dict. If omitted, auto-loaded from env var.
    (all other keys are forwarded as-is to every exchange SDK config)

    Examples
    --------
    futures = Futures({
        'exchanges':     ['bybit', 'gate', 'mexc'],
        'scraping':      req.client(),
        'is_show_error': True,
        'account_map': {
            'prefix': '_MAIN',       # BYBIT_MAIN, GATE_MAIN, ...
            'bybit':  'BYBIT_BOT2',  # bybit uses a specific account
        }
    })

    Access (all equivalent)
    -----------------------
    futures.bybit
    futures.bybit_future
    futures['gate']
    futures['gate_future']

    Auth status
    -----------
    futures.list()
    # {'bybit': 'auth', 'gate': 'auth', 'mexc': 'public'}

    futures.list_auth()     # ['bybit', 'gate']
    futures.list_public()   # ['mexc']
    futures.is_auth('gate') # True

    Cross-exchange helpers
    ----------------------
    futures.all_prices('BTCUSDT')     # {'bybit': 71100.0, ...}  — parallel
    futures.best_ask('BTCUSDT')       # ('gate', 71080.4)
    futures.best_bid('BTCUSDT')       # ('bybit', 71129.2)
    futures.all_positions()           # {'bybit': [...], 'gate': [...]}  — parallel
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.logger = config.get('logger', None)
        self._clients: Dict[str, Any] = {}
        self._auth: set = set()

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
                thread_name_prefix='nexrade-future',
            )
            atexit.register(self._executor.shutdown, wait=False)
        else:
            self._executor = None

        # ── Resolve env_data ──────────────────────────────────────────────
        env_data = config.get('env_data') or {}
        if not env_data:
            try:
                env_data = orjson.loads(os.environ.get('BOT_ACCOUNT', '{}'))
            except Exception:
                env_data = {}

        # ── Resolve exchange list ─────────────────────────────────────────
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
        # explicit request: without that, ``Futures(exchanges=['coinex'])``
        # would resolve to a missing client and ``futures['coinex']`` would
        # raise, because coinex is in _DEFAULT_SKIP_EXCHANGES.
        # The default set exists to keep ``exchanges='all'`` quiet, not to
        # make a named venue unreachable.
        #
        # Presence of the key is what counts, not its value: passing
        # skip_exchanges=None (or skip_exchange=None) means "skip nothing",
        # and must keep meaning that.
        if 'skip_exchanges' in config:
            skip_cfg = config['skip_exchanges']
        elif 'skip_exchange' in config:
            skip_cfg = config['skip_exchange']
        else:
            skip_cfg = [] if is_explicit else _DEFAULT_SKIP_EXCHANGES
        skip_exchanges = {self._resolve(e) for e in self._as_list(skip_cfg)}
        exchanges = [e for e in exchanges if e not in skip_exchanges]

        # ── Build shared config (strip aggregator-only keys) ──────────────
        shared = {k: v for k, v in config.items() if k not in _MIXED_ONLY}

        account_map = config.get('account_map', {})
        prefix = account_map.get('prefix', '_MAIN')

        # ── Init each exchange ────────────────────────────────────────────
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
                self.log(f"[Futures] Unknown exchange '{exchange}', skipping")
                continue
            exc_cfg = self._build_config(exchange, env_data, shared, account_map, prefix)
            expected_creds = self._expected_credential_keys(account_map, exchange, prefix)
            if exc_cfg.get('api_key'):
                self._auth.add(exchange)
            elif expected_creds:
                msg = (
                    f"[Futures] No credentials for '{exchange}' — expected "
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
                self.log(f"[Futures] Failed to init {exchange}: {e}")

    # ── Access ──────────────────────────────────────────────────────────────
    def _resolve(self, key: str) -> str:
        """Normalize 'gate_future' → 'gate', 'BYBIT' → 'bybit'."""
        return key.lower().removesuffix('_future')

    @staticmethod
    def _as_list(value):
        """Normalize scalar/list config values into a list."""
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return list(value)

    @staticmethod
    def _expected_credential_keys(account_map, exchange, prefix):
        """List the BOT_ACCOUNT keys that *would* authenticate ``exchange``.

        Used by ``strict_credentials`` mode to surface a helpful error when
        the caller named an exchange in ``exchanges=`` but the env is
        missing the matching account entry. Returns ``[]`` when no env key
        is derivable.
        """
        upper = exchange.upper()
        if exchange in account_map and exchange != 'prefix':
            return [account_map[exchange]]
        return [f'{upper}{prefix}', upper]

    def __getitem__(self, key: str):
        name = self._resolve(key)
        if name in self._clients:
            return self._clients[name]
        raise KeyError(f"'{name}' not loaded. Exchanges: {list(self._clients)}")

    def __getattr__(self, name: str):
        clients = object.__getattribute__(self, '_clients')
        key = self._resolve(name)
        if key in clients:
            return clients[key]
        raise AttributeError(f"'{name}' not configured. Exchanges: {list(clients)}")

    def get(self, exchange: str, default=None):
        key = self._resolve(exchange)
        return self._clients.get(key, default)

    def has(self, exchange: str) -> bool:
        return self._resolve(exchange) in self._clients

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

    # ── Cross-exchange helpers ───────────────────────────────────────────────
    def _run_parallel(self, fn, names: list) -> dict:
        """
        Run fn(client, name) for each exchange in parallel using the hoisted
        thread pool. Returns {name: result}. Errors are logged and excluded.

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
                    self.log(f"[Futures] {n} error: {e}")
            return results
        futures = {self._executor.submit(fn, self._clients[n], n): n for n in names}
        for future in as_completed(futures):
            name = futures[future]
            try:
                results[name] = future.result()
            except Exception as e:
                self.log(f"[Futures] {name} error: {e}")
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
        """Returns {exchange: ask_price} across all loaded exchanges, fetched in parallel."""
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients]
        return self._run_parallel(lambda client, _: client.get_price(symbol), valid)

    def best_ask(self, symbol: str, candidates: list = None) -> tuple:
        """Returns (exchange_name, lowest_ask) across loaded exchanges."""
        prices = self.all_prices(symbol, candidates)
        return min(
            ((n, p) for n, p in prices.items() if p and p > 0),
            key=lambda x: x[1],
            default=(None, float('inf'))
        )

    def best_bid(self, symbol: str, candidates: list = None) -> tuple:
        """Returns (exchange_name, highest_bid) across loaded exchanges."""
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients]
        prices = self._run_parallel(lambda client, _: client.get_price(symbol, is_ask=False), valid)
        return max(
            ((n, p) for n, p in prices.items() if p and p > 0),
            key=lambda x: x[1],
            default=(None, 0.0)
        )

    def all_positions(self, symbol: str = None) -> dict:
        """
        Returns {exchange: position_data} across all auth exchanges, fetched in parallel.
        Calls my_position() on each exchange. Exchanges without credentials are skipped.
        """
        auth_names = [n for n in self._clients if n in self._auth]
        return self._run_parallel(lambda client, _: client.my_position(), auth_names)

    def all_tickers_normalize(self, candidates: list = None) -> dict:
        """Returns ``{exchange: [normalized_ticker, ...]}`` across exchanges.

        Each ticker dict conforms to the unified nexrade schema (see
        ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``). Exchanges that
        fail (network / not loaded / no method) are silently omitted.
        """
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients and hasattr(self._clients[n], 'get_tickers_normalize')]
        return self._run_parallel(lambda client, _: client.get_tickers_normalize(), valid)

    def all_positions_normalize(self, candidates: list = None) -> dict:
        """Returns ``{exchange: [normalized_position, ...]}`` across auth exchanges.

        Each position dict conforms to the unified nexrade position schema (see
        ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``). Only exchanges
        with credentials AND a ``my_position_normalize`` method are queried.
        Exchanges that fail (network / no method / no creds) are silently
        omitted from the result dict.
        """
        targets = [self._resolve(e) for e in candidates] if candidates else list(self._clients)
        valid = [n for n in targets if n in self._clients and n in self._auth
                 and hasattr(self._clients[n], 'my_position_normalize')]
        return self._run_parallel(lambda client, _: client.my_position_normalize(), valid)

    # ── Config builder ──────────────────────────────────────────────────────
    def _build_config(self, exchange: str, env_data: dict, shared: dict,
                      account_map: dict, prefix: str) -> dict:
        """
        Resolves credentials for an exchange from env_data.
        Priority:
          1. Explicit per-exchange key in account_map:  {'bybit': 'BYBIT_BOT2'}
          2. Prefix pattern:  'bybit' + '_MAIN'  → 'BYBIT_MAIN'
          3. Bare upper name: 'BYBIT'
        Falls back to empty credentials (public-only access) if nothing found.
        """
        upper = exchange.upper()
        account = {}

        if exchange in account_map and exchange != 'prefix':
            account = env_data.get(account_map[exchange], {})
        else:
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
        for config_key, env_key in _ACCOUNT_FIELD_MAP.get(exchange, {}).items():
            val = account.get(env_key)
            if val is not None:
                cfg[config_key] = val
        return cfg


if __name__ == "__main__":
    import env
    from utils import req

    futures = Futures({
        'exchanges':     ['bybit', 'gate', 'mexc'],
        'scraping':      req.client(),
        'is_show_error': True,
        'account_map': {
            'prefix': '_MAIN',
        }
    })

    print(futures.list())                          # {'bybit': 'auth', 'gate': 'auth', 'mexc': 'public'}
    print(futures.list_auth())                     # ['bybit', 'gate']
    print(futures.list_public())                   # ['mexc']
    print(futures.is_auth('bybit'))                # True

    print(futures.bybit.get_price('BTCUSDT'))
    print(futures['gate_future'].get_price('BTCUSDT'))

    print(futures.best_ask('BTCUSDT'))             # ('gate', 71080.4)
    print(futures.all_prices('BTCUSDT'))           # {'bybit': ..., 'gate': ..., 'mexc': ...}
    print(futures.all_positions())                 # {'bybit': [...], 'gate': [...]}
