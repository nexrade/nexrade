"""
trade.xyz perpetual futures — SDK wrapper.

trade.xyz is a Hyperliquid **front end**, not an independent venue. Its
perpetuals are HIP-3 builder-deployed markets: they settle on Hyperliquid
under the perp dex named ``xyz``, with their own universe (144 markets at
the time of writing — US equities, ETFs, FX, commodities and indices),
their own collateral, their own clearinghouse and their own open-interest
caps.

Everything therefore rides Hyperliquid's public API:

* ``/info`` reads carry ``dex: "xyz"`` so the answer comes from the
  builder dex rather than the main dex, and
* write actions carry the **builder-dex asset id**
  (``110000 + <position in perpDexs> * 10000 + <index in universe>``),
  not the main dex's ``0..N`` index.

The HTTP layer lives in :mod:`nexrade.api.tradexyz.v1.future`; the
Hyperliquid SDK wrapper is reused as the base class because the order
schema, the EIP-712 signing and the candle set are identical — only the
dex (and therefore the asset ids and the coin names) differs.

Venue quirks worth knowing before trading this SDK:

* **No testnet.** Hyperliquid's testnet has no ``xyz`` dex — every read
  comes back empty there.
* **Per-market margin mode.** Each market carries ``onlyIsolated`` /
  ``marginMode: "noCross"`` in its meta entry; many xyz markets are
  isolated-only. :meth:`TradexyzFutureSdk.set_leverage` reads the market
  metadata and picks the right mode unless the caller overrides it.
* **$10 minimum order value** and a price that must sit within 80% of
  the reference price — both are hard venue limits, reported as skip
  errors rather than retried.
* **Session hours.** Energy/metals/index markets follow futures-style
  sessions (Sun 6pm ET – Fri 5pm ET, daily 5–6pm maintenance); FX runs
  Sun 5pm – Fri 5pm; most equities are 24/5.
* **Order ids.** The venue assigns numeric ``oid``s; the SDK also tracks
  a 128-bit hex ``cloid`` on every order it places.
"""

import os
import sys
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from typing import Any, Dict  # noqa: F401  (kept for SDK-template parity)

from nexrade.api.tradexyz import TradexyzFutureApi
from nexrade.sdk.errors import (
    INSUFFICIENT_FUNDS,
    INVALID_ORDER,
    INVALID_PRICE,
    INVALID_SIZE,
    OPERATION_FAILED,
    ORDER_NOT_FOUND,
    POSITION_NOT_FOUND,
    POST_ONLY_REJECTED,
    REDUCE_ONLY_REJECTED,
    RISK_LIMIT_EXCEEDED,
    TRADE_ERROR,
)
from nexrade.sdk.future.hyperliquid import (
    HyperliquidFutureSdk,
    _TIMEFRAME_MAP as _HL_TIMEFRAME_MAP,
)

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Hyperliquid serves the same candle intervals for every perp dex, the
# builder-deployed ones included (live-verified on `xyz`).
_TIMEFRAME_MAP = dict(_HL_TIMEFRAME_MAP)

# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); a matched key returns skip_message, an
# unmatched one sleeps and returns error_message (retryable).
#
# The message strings are Hyperliquid's own wording, because a builder dex
# rejects the same things the main dex does.
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    # Hyperliquid's order schema has no position-side field and
    # clearinghouseState always reports oneWay positions.
    'supports_hedge': 'false',
    # Hyperliquid's testnet hosts no builder dex.
    'supports_testnet': 'false',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    'exceptions': {
        # Specific wording first — the broad keys below would otherwise
        # swallow these.
        'insufficient margin': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'reduce only order would increase position': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'post only order would have immediately matched': (POST_ONLY_REJECTED, TRADE_ERROR),
        'price must be divisible by tick size': (INVALID_PRICE, TRADE_ERROR),
        'order price cannot be more than': (INVALID_PRICE, TRADE_ERROR),
        'order has invalid size': (INVALID_SIZE, TRADE_ERROR),
        'order has zero size': (INVALID_SIZE, TRADE_ERROR),
        'order must have minimum value': (INVALID_SIZE, TRADE_ERROR),
        'order could not immediately match': (INVALID_ORDER, TRADE_ERROR),
        'no liquidity available for market order': (INVALID_ORDER, TRADE_ERROR),
        'open interest cap': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'order was never placed': (ORDER_NOT_FOUND, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'position size': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}


class TradexyzFutureSdk(HyperliquidFutureSdk):
    """trade.xyz perpetuals — the Hyperliquid ``xyz`` builder dex.

    Symbols are the bare market names (``NVDA``, ``AAPL``, ``XYZ100``);
    the ``xyz:`` prefix is a Hyperliquid wire detail and is added and
    stripped by the SDK. Both spellings are accepted on input.
    """

    exchange_name = EXCHANGE
    #: The HIP-3 perp dex trade.xyz deploys its markets on.
    DEX = 'xyz'
    api_class = TradexyzFutureApi

    def reformat_symbol(self, symbol):
        """``NVDA`` -> ``xyz:NVDA`` (the venue-native coin name).

        Idempotent: ``xyz:NVDA`` maps to itself.
        """
        return self._native_symbol(symbol)

    def get_precision(self, symbol=None, delay=999):
        """Hyperliquid precision plus the venue's own sizing/spacing rules.

        The inherited entry exposes the two fields Hyperliquid's universe
        actually publishes — ``szDecimals`` (size step) and the derived
        price step — but every downstream consumer keys off the unified
        schema. Add the aliases here rather than in the shared
        Hyperliquid SDK, because the extra fields below are xyz limits:

        * ``qtyStep`` / ``minQty`` — ``10**-szDecimals`` base units; sizes
          are base-asset units, so no contract multiplier applies.
        * ``tickSize`` — the same price step as ``minStepPrice``.
        * ``priceSigFigs`` — 5. Hyperliquid rejects a price carrying more
          than five significant figures, so a tick-derived decimal count
          alone is not a sufficient rounding rule.
        * ``minTradeUSDT`` / ``mintradeUSDT`` — $10 minimum order value,
          a hard venue limit (rejections surface as skip errors).
        """
        config = super().get_precision(symbol, delay)
        for entry in config.values():
            if not isinstance(entry, dict):
                continue
            entry.setdefault('minQty', entry.get('minStepQty'))
            entry.setdefault('qtyStep', entry.get('minStepQty'))
            entry.setdefault('tickSize', entry.get('minStepPrice'))
            entry.setdefault('minTradeUSDT', 10.0)
            entry.setdefault('mintradeUSDT', 10.0)
            entry.setdefault('priceSigFigs', 5)
        return config

    def _market_margin_mode(self, symbol):
        """'cross' or 'isolated' for a market, from its meta entry.

        A builder dex picks the mode per market — an entry with
        ``onlyIsolated`` set (or ``marginMode: "noCross"``) only accepts
        isolated margin, so hard-coding cross would make every leverage
        update on those markets fail.
        """
        entry = self._market_meta(symbol)
        if not entry:
            return 'cross'
        if entry.get('onlyIsolated') or entry.get('marginMode') == 'noCross':
            return 'isolated'
        return 'cross'

    def set_leverage(self, symbol, leverage, margin_mode=None):
        """Set leverage for a symbol.

        ``margin_mode`` may be ``'cross'`` / ``'isolated'`` to force one;
        by default the market's own margin mode is used (many xyz markets
        are isolated-only).
        """
        if margin_mode is None:
            margin_mode = self._market_margin_mode(symbol)
        return super().set_leverage(symbol, leverage, margin_mode=margin_mode)


TradexyzFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
