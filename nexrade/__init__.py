"""
nexrade — multi-exchange crypto trading SDK
============================================

Quick start
-----------
    import nexrade

    # ── Single spot exchange ───────────────────────────────────────────────
    # Explicit (recommended)
    client = nexrade.BinanceSpot({'api_key': '...', 'secret': '...'})
    client = nexrade.binance_spot({'api_key': '...', 'secret': '...'})

    # Shorthand (also works)
    client = nexrade.Binance({'api_key': '...', 'secret': '...'})
    client = nexrade.binance({'api_key': '...', 'secret': '...'})

    # Factory function
    client = nexrade.exchange('binance', {'api_key': '...', 'secret': '...'})
    print(client.get_price('BTCUSDT'))

    # ── Single future exchange ────────────────────────────────────────────
    client = nexrade.BybitFuture({'api_key': '...', 'secret': '...'})  # lazy pascal
    client = nexrade.bybit_future({})                                   # lazy snake, public-only
    client = nexrade.future_exchange('bybit', {'api_key': '...', 'secret': '...'})  # factory
    print(client.get_price('BTCUSDT'))

    # ── Multi-exchange spot ────────────────────────────────────────────────
    spot = nexrade.Spot({
        'exchanges':   ['mexc', 'bybit', 'gate'],
        'account_map': {'prefix': '_MAIN'},
    })
    print(spot.mexc.get_price('BTCUSDT'))
    print(spot.list())              # {'mexc': 'auth', 'bybit': 'auth', 'gate': 'public'}
    print(spot.best_ask('BTCUSDT'))

    # ── Multi-exchange futures ─────────────────────────────────────────────
    futures = nexrade.Futures({
        'exchanges':   ['bybit', 'gate', 'mexc'],
        'account_map': {'prefix': '_MAIN'},
    })
    print(futures.bybit.get_price('BTCUSDT'))
    print(futures.list())           # {'bybit': 'auth', 'gate': 'auth', 'mexc': 'public'}
    print(futures.best_ask('BTCUSDT'))
    print(futures.all_positions())  # {exchange: position_data, ...}

    # ── Delivery (coin-margined / dated contracts) ─────────────────────────
    client = nexrade.GateDelivery({})                                   # lazy pascal
    client = nexrade.gate_delivery({})                                  # lazy snake, public-only
    client = nexrade.delivery_exchange('gate', {'api_key': '...', 'secret': '...'})  # factory
    print(client.get_price('BTC_USDT_20260925'))

    delivery = nexrade.Delivery({
        'exchanges':   ['gate'],
        'account_map': {'prefix': '_MAIN'},
    })
    print(delivery.gate.get_price('BTC_USDT_20260925'))
    print(delivery.list())          # {'gate': 'auth'} or {'gate': 'public'}

    # ── Standalone data providers ──────────────────────────────────────────
    cg  = nexrade.Coingecko({})
    cmc = nexrade.CoinMarketCap({'api_key': 'YOUR_KEY'})
    dex = nexrade.DexScreener({})               # on-chain / DEX pairs, no auth
    cp  = nexrade.CoinPaprika({})               # CEX market data, no auth
    dia = nexrade.DIA({})                       # oracle-grade prices, no auth
    print(cg.get_price('BTC'))
    print(cmc.get_global_market())
    print(dex.get_price('PEPE'))
    print(dex.get_pair('solana', 'FCEnSxyJfRSKsz6tASUENCsfGwKgkH6YuRn1AMmyHhZn'))
    print(cp.get_price('BTC'))
    print(cp.get_klines('BTC', interval='24h'))
    print(dia.get_price('BTC'))
    print(dia.get_market_cap('ETH'))
"""

import sys
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Import from nexrade package structure
from nexrade.sdk.spot.nexrade   import Spot,    _REGISTRY
from nexrade.sdk.future.nexrade import Futures, _REGISTRY as _FUTURE_REGISTRY
from nexrade.sdk.delivery.nexrade import Delivery, _REGISTRY as _DELIVERY_REGISTRY
from nexrade.utils.req import http, client as http_client
from nexrade_req import Client
from nexrade.sdk.spot._coingecko     import CoingeckoSDK
from nexrade.sdk.spot._coinmarketcap import CoinmarketCapSDK
from nexrade.sdk.spot._dexscreener   import DexscreenerSDK
from nexrade.sdk.spot._coinpaprika   import CoinpaprikaSDK
from nexrade.sdk.spot._dia           import DiaSDK
from nexrade.sdk.spot._geckoterminal import GeckoterminalSDK

if TYPE_CHECKING:
    # Type-checker-only imports — keep public API discoverable for IDEs
    # without forcing the SDKs to load at runtime.
    from nexrade.sdk.base import Base as _BaseSdk

# ── Clean public aliases ────────────────────────────────────────────────────
Coingecko     = CoingeckoSDK      # nexrade.Coingecko({...})
CoinMarketCap = CoinmarketCapSDK  # nexrade.CoinMarketCap({...})
DexScreener   = DexscreenerSDK    # nexrade.DexScreener({...})
CoinPaprika   = CoinpaprikaSDK    # nexrade.CoinPaprika({...})
DIA           = DiaSDK            # nexrade.DIA({...})
GeckoTerminal = GeckoterminalSDK  # nexrade.GeckoTerminal({...})

__version__ = '0.4.0'

# ── exchange() — single spot exchange factory ────────────────────────────────
def exchange(name: str, config: dict | None = None) -> '_BaseSdk':
    """
    Instantiate a single spot exchange SDK by name.

        client = nexrade.exchange('binance', {'api_key': '...', 'secret': '...'})
        client = nexrade.exchange('mexc')   # public-only

    Args:
        name:   Exchange key (case-insensitive). Must be a key in the spot
                ``_REGISTRY``; valid values include ``binance``, ``bybit``,
                ``mexc``, ``gate``, ``okx``, … (see README for full list).
        config: Optional SDK config dict. The same shape you'd pass to the
                SDK class directly (e.g. ``{'api_key': ..., 'secret': ...}``).

    Returns:
        A configured SDK instance (subclass of ``nexrade.sdk.base.Base``).

    Raises:
        ValueError: If ``name`` is not a registered spot exchange.
    """
    key = name.lower()
    if key not in _REGISTRY:
        raise ValueError(f"Unknown spot exchange '{name}'. Available: {sorted(_REGISTRY.keys())}")
    module_path, class_name = _REGISTRY[key]
    cls = getattr(import_module(module_path), class_name)
    return cls(config or {})


# ── future_exchange() — single future exchange factory ───────────────────────
def future_exchange(name: str, config: dict | None = None) -> '_BaseSdk':
    """
    Instantiate a single future exchange SDK by name.

        client = nexrade.future_exchange('bybit', {'api_key': '...', 'secret': '...'})
        client = nexrade.future_exchange('gate')   # public-only

    Args:
        name:   Exchange key (case-insensitive). Must be a key in the futures
                ``_REGISTRY`` (e.g. ``binance``, ``bybit``, ``gate``, ``mexc``,
                ``okx``, ``bitget``, ``htx``, …).
        config: Optional SDK config dict.

    Returns:
        A configured futures SDK instance.

    Raises:
        ValueError: If ``name`` is not a registered futures exchange.
    """
    key = name.lower()
    if key not in _FUTURE_REGISTRY:
        raise ValueError(f"Unknown future exchange '{name}'. Available: {sorted(_FUTURE_REGISTRY.keys())}")
    module_path, class_name = _FUTURE_REGISTRY[key]
    cls = getattr(import_module(module_path), class_name)
    return cls(config or {})


# ── delivery_exchange() — single delivery exchange factory ───────────────────
def delivery_exchange(name: str, config: dict | None = None) -> '_BaseSdk':
    """
    Instantiate a single delivery (coin-margined / dated-contract) exchange
    SDK by name.

        client = nexrade.delivery_exchange('gate', {'api_key': '...', 'secret': '...'})
        client = nexrade.delivery_exchange('gate')   # public-only

    Args:
        name:   Exchange key (case-insensitive). Must be a key in the delivery
                ``_REGISTRY`` (e.g. ``gate``; more exchanges as their delivery
                SDKs land).
        config: Optional SDK config dict.

    Returns:
        A configured delivery SDK instance.

    Raises:
        ValueError: If ``name`` is not a registered delivery exchange.
    """
    key = name.lower()
    if key not in _DELIVERY_REGISTRY:
        raise ValueError(f"Unknown delivery exchange '{name}'. Available: {sorted(_DELIVERY_REGISTRY.keys())}")
    module_path, class_name = _DELIVERY_REGISTRY[key]
    cls = getattr(import_module(module_path), class_name)
    return cls(config or {})


# ── Lazy attribute access ────────────────────────────────────────────────────
def __getattr__(name: str) -> Any:
    """
    Lazy-load a spot or future exchange class on first access.

    Spot patterns (all equivalent):
        nexrade.BinanceSpot / nexrade.binance_spot  → BinanceSpotSdk (explicit, recommended)
        nexrade.Binance / nexrade.binance           → BinanceSpotSdk (shorthand)

    Future patterns (all equivalent):
        nexrade.BinanceFuture / nexrade.binance_future → BinanceFutureSdk

    Once resolved, the class is cached in ``globals()`` so subsequent accesses
    skip the lookup. Returns the class object (callable to instantiate) or
    raises ``AttributeError`` if no registry entry matches.
    """
    # Delivery: strip 'Delivery' (pascal) or '_delivery' (snake) suffix
    if name.endswith('Delivery') or name.endswith('_delivery'):
        key = name.lower().removesuffix('delivery').removesuffix('_').rstrip('_')
        if key in _DELIVERY_REGISTRY:
            module_path, class_name = _DELIVERY_REGISTRY[key]
            cls = getattr(import_module(module_path), class_name)
            globals()[name] = cls
            return cls

    # Future: strip 'Future' (pascal) or '_future' (snake) suffix
    if name.endswith('Future') or name.endswith('_future'):
        key = name.lower().removesuffix('future').removesuffix('_').rstrip('_')
        if key in _FUTURE_REGISTRY:
            module_path, class_name = _FUTURE_REGISTRY[key]
            cls = getattr(import_module(module_path), class_name)
            globals()[name] = cls
            return cls

    # Spot (explicit): strip 'Spot' (pascal) or '_spot' (snake) suffix
    if name.endswith('Spot') or name.endswith('_spot'):
        key = name.lower().removesuffix('spot').removesuffix('_').rstrip('_')
        if key in _REGISTRY:
            module_path, class_name = _REGISTRY[key]
            cls = getattr(import_module(module_path), class_name)
            globals()[name] = cls
            return cls

    # Spot (shorthand): bare name without suffix
    key = name.lower()
    if key in _REGISTRY:
        module_path, class_name = _REGISTRY[key]
        cls = getattr(import_module(module_path), class_name)
        globals()[name] = cls
        return cls

    raise AttributeError(f"module 'nexrade' has no attribute '{name}'")


__all__ = [
    # Spot
    'Spot',
    'exchange',
    # Futures
    'Futures',
    'future_exchange',
    # Delivery
    'Delivery',
    'delivery_exchange',
    # Shared
    'http',
    'http_client',
    'Client',
    # Data providers
    'Coingecko',
    'CoinMarketCap',
    'DexScreener',
    'CoinPaprika',
    'DIA',
    'GeckoTerminal',
    'CoingeckoSDK',
    'CoinmarketCapSDK',
    'DexscreenerSDK',
    'CoinpaprikaSDK',
    'DiaSDK',
    # Meta
    '__version__',
]
