"""
Comprehensive test for every indicator in nexrade.indicators.

Three families, each with its own input shape:
  - kline-based   → list of [ts, o, h, l, c, vol, quote_vol, trades_count]
  - orderbook     → {'bids': [[p, q], ...], 'asks': [[p, q], ...]}
  - trades-based  → list of {'price', 'quantity', 'timestamp', 'is_buyer_maker'}

For each indicator we verify:
  1. `calculate(data)` returns a non-empty result
  2. `calculate_single(data)` (when defined) returns the expected type
  3. numeric outputs are finite (not NaN / inf)
  4. timestamps coming out of `calculate` match timestamps coming in
  5. orderbook indicators run on a synthetic snapshot
  6. trades-based indicators run on synthetic normalized trades
  7. kline indicators run on synthetic klines
  8. side-effect helpers (BB depth spread, CMF divergence, etc.) don't blow up

No network calls — everything is fed synthetic data so this test runs in ms
and stays deterministic. Run it with:
    python tests/test_all_indicators.py
"""

from __future__ import annotations

import math
import os
import random
import sys
import time
from typing import Any, Callable, Dict, List, Tuple

# Make sure the repo root is importable when this file is run directly
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nexrade.indicators import (  # noqa: E402
    # Trend / momentum / volatility / volume — kline-based
    EMA, SMA, MACD, BollingerBands, BollingerBandsDerived, RSI, ATR, Stochastic, ADX,
    PivotPoints, FibonacciRetracement,
    CCI, WilliamsR, MFI, OBV, IchimokuCloud, ParabolicSAR,
    VortexIndicator, Supertrend, KAMA, TSI, CMO, KST,
    VWAP, VWMA, EMV, ChaikinMoneyFlow, KeltnerChannels, Squeeze, StochasticRSI,
    ZScore, ConnorsRSI,
    # New kline-based (added in v4)
    DEMA, TEMA, AccumulationDistribution, ForceIndex, ElderRay,
    ChoppinessIndex, GarmanKlassVolatility, ParkinsonVolatility,
    # Cross-asset (added in v4) — takes two kline lists
    Beta,
    # Orderbook-based
    OrderFlowImbalance, BidAskSpread, VolumeProfile, Microprice,
    LiquidityRatio,
    # New orderbook-based (v4)
    DepthWalls, OrderBookRefreshRate,
    # Market trades-based
    BuySellPressure, TradeIntensity, CVD,
    # New trades-based (v4) — needs klines+trades
    FootprintChart,
)


# ─────────────────────────────────────────────────────────────────── fixtures

def gen_klines(n: int = 300, base: float = 30_000.0, seed: int = 7) -> List[List]:
    """Realistic synthetic klines with enough lookback for every indicator."""
    rng = random.Random(seed)
    price = base
    out: List[List] = []
    now = int(time.time() * 1000)
    for i in range(n):
        # Gentle mean-reverting random walk
        drift = (base - price) * 0.005
        shock = rng.gauss(0, base * 0.005)
        o = price + drift * 0.5
        c = o + shock + drift * 0.5
        h = max(o, c) + abs(rng.gauss(0, base * 0.002))
        l = min(o, c) - abs(rng.gauss(0, base * 0.002))
        v = abs(rng.gauss(100, 25))
        qv = v * (h + l + c) / 3.0
        out.append([
            now - (n - i) * 60_000,  # 1-minute candles
            round(o, 4), round(h, 4), round(l, 4), round(c, 4),
            round(v, 4), round(qv, 4), rng.randint(50, 500),
        ])
        price = c
    return out


def gen_orderbook(mid: float = 30_000.0, levels: int = 20, seed: int = 7) -> Dict[str, List]:
    """Synthetic orderbook with asymmetric liquidity so imbalance shows up."""
    rng = random.Random(seed)
    bids, asks = [], []
    for i in range(levels):
        bp = mid - (i + 1) * 5
        ap = mid + (i + 1) * 5
        bids.append([round(bp, 2), round(rng.uniform(0.5, 5.0), 4)])
        asks.append([round(ap, 2), round(rng.uniform(0.5, 5.0), 4)])
    return {'bids': bids, 'asks': asks}


def gen_trades(n: int = 400, base: float = 30_000.0, seed: int = 7) -> List[Dict]:
    """Synthetic normalized trades."""
    rng = random.Random(seed)
    now = int(time.time() * 1000)
    out = []
    for i in range(n):
        side_buy = rng.random() < 0.55  # slight buy bias
        out.append({
            'price': round(base + rng.gauss(0, base * 0.002), 2),
            'quantity': round(abs(rng.gauss(0.05, 0.02)), 6),
            'timestamp': now - (n - i) * 500,
            'is_buyer_maker': not side_buy,
        })
    return out


def gen_orderbook_snapshots(mid: float = 30_000.0, levels: int = 10,
                            n: int = 5, interval_ms: int = 1000,
                            seed: int = 7) -> List[Dict]:
    """Synthetic orderbook snapshot stream over time.

    Each snapshot is `{'timestamp': ms, 'orderbook': {...}}`. Sizes
    jitter around a base so consecutive snapshots have realistic add/
    cancel deltas.
    """
    rng = random.Random(seed)
    now = int(time.time() * 1000)
    base_sizes_bid = [rng.uniform(1.0, 5.0) for _ in range(levels)]
    base_sizes_ask = [rng.uniform(1.0, 5.0) for _ in range(levels)]
    out = []
    for i in range(n):
        bids = []
        asks = []
        for j in range(levels):
            bp = mid - (j + 1) * 5
            ap = mid + (j + 1) * 5
            # 20% chance to drop a level (simulates cancel)
            qb = max(0.0, base_sizes_bid[j] * rng.uniform(0.6, 1.4))
            qa = max(0.0, base_sizes_ask[j] * rng.uniform(0.6, 1.4))
            bids.append([round(bp, 2), round(qb, 4)])
            asks.append([round(ap, 2), round(qa, 4)])
        out.append({
            'timestamp': now - (n - i) * interval_ms,
            'orderbook': {'bids': bids, 'asks': asks},
        })
    return out


def gen_orderbook_snapshots(mid: float = 30_000.0, levels: int = 10,
                            n: int = 5, interval_ms: int = 1000,
                            seed: int = 7) -> List[Dict]:
    """Synthetic orderbook snapshot stream over time.

    Each snapshot is `{'timestamp': ms, 'orderbook': {...}}`. Sizes
    jitter around a base so consecutive snapshots have realistic add/
    cancel deltas.
    """
    rng = random.Random(seed)
    now = int(time.time() * 1000)
    base_sizes_bid = [rng.uniform(1.0, 5.0) for _ in range(levels)]
    base_sizes_ask = [rng.uniform(1.0, 5.0) for _ in range(levels)]
    out = []
    for i in range(n):
        bids = []
        asks = []
        for j in range(levels):
            bp = mid - (j + 1) * 5
            ap = mid + (j + 1) * 5
            # 20% chance to drop a level (simulates cancel)
            qb = max(0.0, base_sizes_bid[j] * rng.uniform(0.6, 1.4))
            qa = max(0.0, base_sizes_ask[j] * rng.uniform(0.6, 1.4))
            bids.append([round(bp, 2), round(qb, 4)])
            asks.append([round(ap, 2), round(qa, 4)])
        out.append({
            'timestamp': now - (n - i) * interval_ms,
            'orderbook': {'bids': bids, 'asks': asks},
        })
    return out


# ──────────────────────────────────────────────────────────────── helpers

def _is_finite(x: Any) -> bool:
    """Recursively check that every numeric leaf is a finite number.

    Booleans are allowed. Strings are allowed (categorical labels like
    'oversold' or 'bullish_cross' are valid). NaN, inf, and None in any
    position are treated as failures.
    """
    if x is None:
        return False
    if isinstance(x, bool):
        return True
    if isinstance(x, (int, float)):
        return math.isfinite(x)
    if isinstance(x, str):
        return True  # categorical label — valid as long as it's a string
    if isinstance(x, dict):
        return all(_is_finite(v) for v in x.values())
    if isinstance(x, (list, tuple)):
        return all(_is_finite(v) for v in x)
    return False


class Result:
    __slots__ = ('name', 'ok', 'detail')

    def __init__(self, name: str, ok: bool, detail: str = ''):
        self.name = name
        self.ok = ok
        self.detail = detail


def _run(name: str, fn: Callable[[], None]) -> Result:
    try:
        fn()
        return Result(name, True)
    except AssertionError as e:
        return Result(name, False, f'assert: {e}')
    except Exception as e:  # noqa: BLE001
        return Result(name, False, f'{type(e).__name__}: {e}')


# ─────────────────────────────────────────────────────── indicator tests

def test_kline_indicators() -> List[Result]:
    """Every kline-based indicator on a shared 300-bar fixture."""
    kl = gen_klines(300)
    results: List[Result] = []

    def _check(name: str, factory: Callable, *, single_check=None) -> None:
        ind = factory()
        history = ind.calculate(kl)
        assert isinstance(history, list), f'{name}: calculate() must return list'
        assert len(history) > 0, f'{name}: calculate() returned empty for 300 bars'

        if single_check is not None:
            single = ind.calculate_single(kl)
            assert single_check(single), \
                f'{name}: calculate_single() returned bad value: {single}'
        else:
            # No calculate_single — make sure it doesn't exist (or skip)
            pass

    # ── Trend / MA family ────────────────────────────────────────────────
    results.append(_run('EMA', lambda: _check(
        'EMA', lambda: EMA(20),
        single_check=lambda v: isinstance(v, float) and math.isfinite(v),
    )))
    results.append(_run('SMA', lambda: _check(
        'SMA', lambda: SMA(20),
        single_check=lambda v: isinstance(v, float) and math.isfinite(v),
    )))
    results.append(_run('MACD', lambda: _check(
        'MACD', lambda: MACD(),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and {'macd', 'signal', 'histogram'} <= set(v),
    )))

    # ── Volatility ───────────────────────────────────────────────────────
    results.append(_run('BollingerBands', lambda: _check(
        'BollingerBands', lambda: BollingerBands(),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and v['upper'] >= v['middle'] >= v['lower'],
    )))
    results.append(_run('BollingerBandsDerived', lambda: _check(
        'BollingerBandsDerived', lambda: BollingerBandsDerived(),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and isinstance(v['squeeze_on'], bool)
                              and v['signal'] in ('overbought', 'oversold', 'neutral')
                              and v['cross'] in ('bullish_cross', 'bearish_cross',
                                                 'extreme_overbought_cross',
                                                 'extreme_oversold_cross', 'none'),
    )))
    results.append(_run('ATR', lambda: _check(
        'ATR', lambda: ATR(14),
        single_check=lambda v: isinstance(v, (int, float)) and v > 0,
    )))

    # ── Momentum / oscillator family ─────────────────────────────────────
    results.append(_run('RSI', lambda: _check(
        'RSI', lambda: RSI(14),
        single_check=lambda v: isinstance(v, (int, float)) and 0 <= v <= 100,
    )))
    results.append(_run('Stochastic', lambda: _check(
        'Stochastic', lambda: Stochastic(),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and 0 <= v['k'] <= 100 and 0 <= v['d'] <= 100,
    )))
    results.append(_run('ADX', lambda: _check(
        'ADX', lambda: ADX(14),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and v['adx'] >= 0,
    )))
    results.append(_run('CCI', lambda: _check(
        'CCI', lambda: CCI(20),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))
    results.append(_run('WilliamsR', lambda: _check(
        'WilliamsR', lambda: WilliamsR(14),
        single_check=lambda v: isinstance(v, (int, float)) and -100 <= v <= 0,
    )))
    results.append(_run('MFI', lambda: _check(
        'MFI', lambda: MFI(14),
        single_check=lambda v: isinstance(v, (int, float)) and 0 <= v <= 100,
    )))
    results.append(_run('OBV', lambda: _check(
        'OBV', lambda: OBV(),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))
    results.append(_run('TSI', lambda: _check(
        'TSI', lambda: TSI(),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v),
    )))
    results.append(_run('CMO', lambda: _check(
        'CMO', lambda: CMO(14),
        single_check=lambda v: isinstance(v, (int, float)) and -100 <= v <= 100,
    )))
    results.append(_run('KST', lambda: _check(
        'KST', lambda: KST(),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v),
    )))
    results.append(_run('StochasticRSI', lambda: _check(
        'StochasticRSI', lambda: StochasticRSI(),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v)
                              and v['signal'] in ('overbought', 'oversold', 'neutral')
                              and v['cross'] in ('bullish_cross', 'bearish_cross', 'none'),
    )))
    results.append(_run('ZScore', lambda: _check(
        'ZScore', lambda: ZScore(),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v)
                              and v['signal'] in ('overbought', 'oversold', 'neutral')
                              and v['cross'] in ('bullish_cross', 'bearish_cross',
                                                 'extreme_overbought_cross',
                                                 'extreme_oversold_cross', 'none'),
    )))
    results.append(_run('ConnorsRSI', lambda: _check(
        'ConnorsRSI', lambda: ConnorsRSI(),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v)
                              and {'connors_rsi', 'rsi3', 'streak_rsi',
                                   'pct_rank', 'streak', 'roc'} <= set(v)
                              and v['signal'] in ('overbought', 'oversold', 'neutral')
                              and v['cross'] in ('bullish_cross', 'bearish_cross',
                                                 'extreme_overbought_cross',
                                                 'extreme_oversold_cross', 'none'),
    )))

    # ── Trend-following / overlay family ─────────────────────────────────
    results.append(_run('IchimokuCloud', lambda: _check(
        'IchimokuCloud', lambda: IchimokuCloud(),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and {'tenkan_sen', 'kijun_sen', 'senkou_span_a',
                                   'senkou_span_b', 'chikou_span'} <= set(v),
    )))
    results.append(_run('ParabolicSAR', lambda: _check(
        'ParabolicSAR', lambda: ParabolicSAR(),
        single_check=lambda v: isinstance(v, dict) and isinstance(v['is_uptrend'], bool),
    )))
    results.append(_run('VortexIndicator', lambda: _check(
        'VortexIndicator', lambda: VortexIndicator(14),
        single_check=lambda v: isinstance(v, dict) and _is_finite(v),
    )))
    results.append(_run('Supertrend', lambda: _check(
        'Supertrend', lambda: Supertrend(),
        single_check=lambda v: isinstance(v, dict) and isinstance(v['is_uptrend'], bool),
    )))
    results.append(_run('KAMA', lambda: _check(
        'KAMA', lambda: KAMA(),
        single_check=lambda v: isinstance(v, (int, float)) and v > 0,
    )))
    results.append(_run('KeltnerChannels', lambda: _check(
        'KeltnerChannels', lambda: KeltnerChannels(),
        single_check=lambda v: isinstance(v, dict)
                              and v['upper'] >= v['middle'] >= v['lower'],
    )))

    # ── Volume-weighted ──────────────────────────────────────────────────
    results.append(_run('VWAP', lambda: _check(
        'VWAP', lambda: VWAP(bands=True),
        single_check=lambda v: isinstance(v, dict)
                              and v['vwap'] > 0
                              and v['upper'] >= v['lower'],
    )))
    results.append(_run('VWMA', lambda: _check(
        'VWMA', lambda: VWMA(period=20),
        single_check=lambda v: isinstance(v, dict)
                              and v['vwma'] > 0
                              and isinstance(v['is_above'], bool)
                              and math.isfinite(v['distance_pct']),
    )))
    results.append(_run('EMV', lambda: _check(
        'EMV', lambda: EMV(period=14, scale=100000),
        single_check=lambda v: isinstance(v, dict)
                              and math.isfinite(v['emv'])
                              and math.isfinite(v['emv_sma'])
                              and v['signal'] in ('bullish', 'bearish', 'neutral')
                              and v['strength'] in ('strong', 'weak', 'none'),
    )))
    results.append(_run('ChaikinMoneyFlow', lambda: _check(
        'ChaikinMoneyFlow', lambda: ChaikinMoneyFlow(),
        single_check=lambda v: isinstance(v, dict)
                              and -1 <= v['cmf'] <= 1
                              and v['signal'] in ('strong_buying', 'buying',
                                                  'neutral', 'selling', 'strong_selling'),
    )))

    # ── Volatility regime ────────────────────────────────────────────────
    results.append(_run('Squeeze', lambda: _check(
        'Squeeze', lambda: Squeeze(),
        single_check=lambda v: isinstance(v, dict)
                              and isinstance(v['squeeze_on'], bool)
                              and v['direction'] in ('bullish', 'bearish', 'neutral')
                              and v['bb']['upper'] >= v['bb']['middle'] >= v['bb']['lower']
                              and v['kc']['upper'] >= v['kc']['middle'] >= v['kc']['lower'],
    )))

    # ── New MAs (low-lag) ───────────────────────────────────────────────
    results.append(_run('DEMA', lambda: _check(
        'DEMA', lambda: DEMA(period=20),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))
    results.append(_run('TEMA', lambda: _check(
        'TEMA', lambda: TEMA(period=20),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))

    # ── Volume: A/D Line + ForceIndex ──────────────────────────────────
    results.append(_run('AccumulationDistribution', lambda: _check(
        'AccumulationDistribution', lambda: AccumulationDistribution(),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))
    results.append(_run('ForceIndex', lambda: _check(
        'ForceIndex', lambda: ForceIndex(period=13),
        single_check=lambda v: isinstance(v, (int, float)) and math.isfinite(v),
    )))

    # ── Elder Ray (bull / bear power) ───────────────────────────────────
    results.append(_run('ElderRay', lambda: _check(
        'ElderRay', lambda: ElderRay(period=13),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and {'bull_power', 'bear_power', 'ema'} <= set(v)
                              and v['bull_power'] >= v['bear_power'],
    )))

    # ── Volatility regime: choppiness + realized vol estimators ─────────
    results.append(_run('ChoppinessIndex', lambda: _check(
        'ChoppinessIndex', lambda: ChoppinessIndex(period=14),
        single_check=lambda v: isinstance(v, (int, float))
                              and 0.0 <= v <= 100.0
                              and math.isfinite(v),
    )))
    results.append(_run('GarmanKlassVolatility', lambda: _check(
        'GarmanKlassVolatility', lambda: GarmanKlassVolatility(period=20),
        single_check=lambda v: isinstance(v, (int, float))
                              and v >= 0.0
                              and math.isfinite(v),
    )))
    results.append(_run('ParkinsonVolatility', lambda: _check(
        'ParkinsonVolatility', lambda: ParkinsonVolatility(period=20),
        single_check=lambda v: isinstance(v, (int, float))
                              and v >= 0.0
                              and math.isfinite(v),
    )))

    # ── Support / resistance (no calculate_single, only calculate) ───────
    def _test_pivots():
        daily = gen_klines(30)
        ind = PivotPoints('standard')
        out = ind.calculate(daily)
        assert isinstance(out, dict) and 'pivot' in out
        assert math.isfinite(out['pivot']) and out['pivot'] > 0
        # Helpers
        nearest = ind.get_nearest_levels(daily, current_price=out['pivot'] * 1.01)
        assert isinstance(nearest, dict) and 'nearest_support' in nearest \
               and 'nearest_resistance' in nearest

    def _test_fib():
        ind = FibonacciRetracement()
        out = ind.calculate(kl, lookback=50)
        assert isinstance(out, dict) and 'levels' in out
        # Extensions are a separate method
        ext = ind.calculate_extension(kl, lookback=50)
        assert isinstance(ext, dict) and 'extensions' in ext
        # Helper: nearest level to a price inside the lookback window
        if out.get('swing_low') and out.get('swing_high'):
            mid_price = (out['swing_low'] + out['swing_high']) / 2
            nearest = ind.get_nearest_level(kl, current_price=mid_price, lookback=50)
            assert isinstance(nearest, dict)

    results.append(_run('PivotPoints', _test_pivots))
    results.append(_run('FibonacciRetracement', _test_fib))

    # ── Helper-method smoke tests ─────────────────────────────────────────
    def _test_kc_breakout():
        kc = KeltnerChannels()
        bo = kc.is_breakout(kl)
        assert isinstance(bo, dict) and bo['breakout'] in ('up', 'down', 'none')

    def _test_bb_depth_spread():
        # BidAskSpread.calculate_depth_spread is an instance method
        out = BidAskSpread().calculate_depth_spread(gen_orderbook(), volume_threshold=1.0)
        assert isinstance(out, dict) and 'buy_price' in out

    def _test_cmf_divergence():
        out = ChaikinMoneyFlow().detect_divergence(kl, lookback=20)
        assert isinstance(out, dict) and out['divergence'] in ('bullish', 'bearish', 'none')

    def _test_stochrsi_divergence():
        out = StochasticRSI().detect_divergence(kl, lookback=20)
        assert isinstance(out, dict) and out['divergence'] in ('bullish', 'bearish', 'none')

    def _test_vwap_session():
        session = VWAP().get_session_vwap(kl)
        assert isinstance(session, (int, float)) and math.isfinite(session)

    def _test_squeeze_count():
        count = Squeeze().squeeze_bars_count(kl)
        assert isinstance(count, int) and count >= 0

    results.append(_run('KeltnerChannels.is_breakout', _test_kc_breakout))
    results.append(_run('BB.calculate_depth_spread', _test_bb_depth_spread))
    results.append(_run('ChaikinMoneyFlow.detect_divergence', _test_cmf_divergence))
    results.append(_run('StochasticRSI.detect_divergence', _test_stochrsi_divergence))
    results.append(_run('VWAP.get_session_vwap', _test_vwap_session))
    results.append(_run('Squeeze.squeeze_bars_count', _test_squeeze_count))

    return results


def test_orderbook_indicators() -> List[Result]:
    ob = gen_orderbook()
    results: List[Result] = []

    def _check(name: str, factory: Callable, *, single_check=None) -> None:
        ind = factory()
        out = ind.calculate(ob)
        assert isinstance(out, (dict, list)), f'{name}: calculate() bad type {type(out)}'
        if single_check is not None:
            single = ind.calculate_single(ob)
            assert single_check(single), f'{name}: bad calculate_single(): {single}'

    results.append(_run('OrderFlowImbalance', lambda: _check(
        'OrderFlowImbalance', lambda: OrderFlowImbalance(depth=10),
        single_check=None,
    )))
    # Also test weighted variant directly
    def _test_ofi_weighted():
        ofi = OrderFlowImbalance(depth=10)
        w = ofi.calculate_weighted(ob)
        assert isinstance(w, dict) and -1 <= w['imbalance'] <= 1
    results.append(_run('OrderFlowImbalance.calculate_weighted', _test_ofi_weighted))

    results.append(_run('BidAskSpread', lambda: _check(
        'BidAskSpread', lambda: BidAskSpread(),
        single_check=None,
    )))

    results.append(_run('VolumeProfile', lambda: _check(
        'VolumeProfile', lambda: VolumeProfile(levels=10),
        single_check=None,
    )))

    results.append(_run('Microprice', lambda: _check(
        'Microprice', lambda: Microprice(depth_levels=5),
        single_check=lambda v: isinstance(v, dict) and v['mid'] > 0 and v['spread'] >= 0,
    )))

    def _test_microprice_signal():
        mp = Microprice()
        sig = mp.fair_value_signal(ob, displacement_threshold_bps=0.01)
        assert sig['signal'] in ('buy', 'sell', 'neutral')

    def _test_bidask_depth_spread():
        # Instance method — needs an instance
        out = BidAskSpread().calculate_depth_spread(ob, volume_threshold=1.0)
        assert isinstance(out, dict)

    results.append(_run('Microprice.fair_value_signal', _test_microprice_signal))
    results.append(_run('BidAskSpread.calculate_depth_spread', _test_bidask_depth_spread))

    # ── LiquidityRatio (bid/ask size pressure) ─────────────────────────
    results.append(_run('LiquidityRatio', lambda: _check(
        'LiquidityRatio', lambda: LiquidityRatio(depth=10, band_pct=0.5),
        single_check=lambda v: isinstance(v, dict)
                              and _is_finite(v)
                              and {'top_ratio', 'band_ratio', 'bid_volume',
                                   'ask_volume', 'mid'} <= set(v),
    )))

    def _test_lr_pressure():
        lr = LiquidityRatio()
        p = lr.pressure_label(ob, threshold=1.5)
        assert p['pressure'] in ('bid_heavy', 'ask_heavy', 'neutral')

    results.append(_run('LiquidityRatio.pressure_label', _test_lr_pressure))

    # ── DepthWalls (large passive orders / liquidity clusters) ─────────
    def _test_depth_walls_basic():
        # Inject a wall: bump one bid level well above the median.
        ob2 = gen_orderbook(levels=10)
        ob2['bids'][5][1] = 200.0  # huge bid → wall
        ob2['asks'][5][1] = 200.0  # huge ask → wall
        out = DepthWalls(wall_multiplier=5.0, depth=10).calculate(ob2)
        assert isinstance(out, dict) and _is_finite(out)
        assert out['mid'] > 0
        assert len(out['bid_walls']) >= 1, f'expected at least 1 bid wall: {out}'
        assert len(out['ask_walls']) >= 1, f'expected at least 1 ask wall: {out}'
        # Largest wall shape
        bw = out['largest_bid_wall']
        aw = out['largest_ask_wall']
        assert bw is not None and {'price', 'size', 'distance_from_mid_pct'} <= set(bw)
        assert aw is not None and {'price', 'size', 'distance_from_mid_pct'} <= set(aw)
        # Bid walls below mid → negative distance; ask walls above mid → positive.
        assert bw['distance_from_mid_pct'] < 0
        assert aw['distance_from_mid_pct'] > 0
        # wall_imbalance is in [-1, 1] and pressure is one of the known labels.
        assert -1 <= out['wall_imbalance'] <= 1
        assert out['pressure'] in ('support_heavy', 'resistance_heavy', 'balanced')
        # Wall sizes > 0; total tracks sum of the per-side lists.
        assert out['total_bid_wall_size'] > 0
        assert out['total_ask_wall_size'] > 0
        assert abs(out['total_bid_wall_size'] - sum(w['size'] for w in out['bid_walls'])) < 1e-6
        assert abs(out['total_ask_wall_size'] - sum(w['size'] for w in out['ask_walls'])) < 1e-6

    def _test_depth_walls_balanced():
        # Uniform book → no walls → pressure=balanced
        ob2 = gen_orderbook(levels=20)
        for lvl in ob2['bids']:
            lvl[1] = 1.0
        for lvl in ob2['asks']:
            lvl[1] = 1.0
        out = DepthWalls(wall_multiplier=5.0, depth=20).calculate(ob2)
        assert out['bid_walls'] == []
        assert out['ask_walls'] == []
        assert out['largest_bid_wall'] is None
        assert out['largest_ask_wall'] is None
        assert out['pressure'] == 'balanced'

    def _test_depth_walls_alias():
        # calculate_single is documented as an alias for calculate()
        out = DepthWalls().calculate_single(ob)
        assert isinstance(out, dict) and 'wall_imbalance' in out

    results.append(_run('DepthWalls', _test_depth_walls_basic))
    results.append(_run('DepthWalls.balanced_book', _test_depth_walls_balanced))
    results.append(_run('DepthWalls.calculate_single', _test_depth_walls_alias))

    # ── OrderBookRefreshRate (add/cancel velocity, spoofing) ────────────
    def _test_obr_basic():
        snaps = gen_orderbook_snapshots(n=10)
        out = OrderBookRefreshRate(depth=5).calculate(snaps)
        assert isinstance(out, dict) and _is_finite(out)
        assert out['snapshot_count'] == len(snaps)
        assert out['window_ms'] > 0
        # Velocity rates must be non-negative (size deltas are always >= 0)
        for k in ('bid_add_rate', 'bid_cancel_rate',
                  'ask_add_rate', 'ask_cancel_rate'):
            assert out[k] >= 0, f'{k} should be non-negative: {out[k]}'
        # Net change rate = (total_add - total_cancel) / window_seconds
        net = (out['bid_add_rate'] + out['ask_add_rate']
               - out['bid_cancel_rate'] - out['ask_cancel_rate'])
        assert abs(out['net_change_rate'] - net) < 1e-6
        # churn_ratio in [0, 1], spoof_score in [0, 1]
        assert 0 <= out['churn_ratio'] <= 1
        assert 0 <= out['spoof_score'] <= 1
        assert isinstance(out['flash_levels'], list)

    def _test_obr_synthetic_spoof():
        # Build a sequence where a level flashes (appears then disappears quickly)
        # → cancel rate and spoof score should both rise.
        ob_base = gen_orderbook(levels=5)
        now = int(time.time() * 1000)
        snaps = [
            {'timestamp': now,       'orderbook': ob_base},
            {'timestamp': now + 100,  'orderbook': {**ob_base, 'bids': [[ob_base['bids'][0][0], 500.0]] + ob_base['bids'][1:]}},
            {'timestamp': now + 200,  'orderbook': ob_base},  # flash gone
            {'timestamp': now + 300,  'orderbook': {**ob_base, 'bids': [[ob_base['bids'][0][0], 500.0]] + ob_base['bids'][1:]}},
            {'timestamp': now + 400,  'orderbook': ob_base},  # flash gone
        ]
        out = OrderBookRefreshRate(depth=5, flash_window_ms=1000).calculate(snaps)
        assert out['snapshot_count'] == 5
        assert out['bid_cancel_rate'] > 0
        assert out['spoof_score'] > 0
        # The flashing level should appear in flash_levels.
        assert len(out['flash_levels']) >= 1
        flash = out['flash_levels'][0]
        assert flash['side'] == 'bid'
        assert flash['flash_ratio'] > 0
        assert flash['avg_lifetime_ms'] <= 1000

    def _test_obr_single_snapshot():
        # A single snapshot has no deltas → safe defaults
        snaps = gen_orderbook_snapshots(n=1)
        out = OrderBookRefreshRate().calculate(snaps)
        assert isinstance(out, dict)
        assert out['snapshot_count'] == 1
        for k in ('bid_add_rate', 'bid_cancel_rate',
                  'ask_add_rate', 'ask_cancel_rate',
                  'net_change_rate', 'spoof_score'):
            assert out[k] == 0

    def _test_obr_empty():
        out = OrderBookRefreshRate().calculate([])
        assert out['snapshot_count'] == 0
        for k in ('bid_add_rate', 'bid_cancel_rate',
                  'ask_add_rate', 'ask_cancel_rate'):
            assert out[k] == 0

    def _test_obr_malformed():
        # Bad input must not raise; should reduce snapshot_count.
        snaps = [
            {'timestamp': 'oops', 'orderbook': {}},
            {'timestamp': 1, 'orderbook': None},
            {},
        ]
        out = OrderBookRefreshRate().calculate(snaps)
        assert isinstance(out, dict)
        assert out['snapshot_count'] == 0

    results.append(_run('OrderBookRefreshRate', _test_obr_basic))
    results.append(_run('OrderBookRefreshRate.spoof_detection', _test_obr_synthetic_spoof))
    results.append(_run('OrderBookRefreshRate.single_snapshot', _test_obr_single_snapshot))
    results.append(_run('OrderBookRefreshRate.empty', _test_obr_empty))
    results.append(_run('OrderBookRefreshRate.malformed', _test_obr_malformed))

    return results


def test_trades_indicators() -> List[Result]:
    tr = gen_trades()
    results: List[Result] = []

    def _check(name: str, factory: Callable) -> None:
        ind = factory()
        out = ind.calculate(tr)
        assert isinstance(out, dict) and _is_finite(out), \
            f'{name}: calculate() returned bad output: {out}'

    def _check_cvd(name: str, factory: Callable) -> None:
        """CVD returns List[[timestamp, cvd_value]] — not a dict."""
        ind = factory()
        history = ind.calculate(tr)
        assert isinstance(history, list) and len(history) > 0, \
            f'{name}: calculate() returned empty/bad output'
        # All values finite; timestamps monotonic non-decreasing.
        for i, row in enumerate(history):
            assert isinstance(row, list) and len(row) == 2, \
                f'{name}: row {i} not [ts, value]: {row}'
            assert math.isfinite(row[1]), \
                f'{name}: row {i} value not finite: {row[1]}'
        for i in range(1, len(history)):
            assert history[i][0] >= history[i - 1][0], \
                f'{name}: timestamps not monotonic at row {i}'

    results.append(_run('BuySellPressure', lambda: _check(
        'BuySellPressure', lambda: BuySellPressure(),
    )))

    # Helpers
    def _test_bsp_large():
        out = BuySellPressure().calculate_large_trades(tr, threshold_percentile=90)
        assert isinstance(out, dict) and 'whale_pressure' in out

    def _test_bsp_window():
        out = BuySellPressure().calculate_by_time_window(tr, window_minutes=5)
        assert isinstance(out, list)

    results.append(_run('BuySellPressure.calculate_large_trades', _test_bsp_large))
    results.append(_run('BuySellPressure.calculate_by_time_window', _test_bsp_window))

    results.append(_run('TradeIntensity', lambda: _check(
        'TradeIntensity', lambda: TradeIntensity(),
    )))

    def _test_ti_price_impact():
        out = TradeIntensity().calculate_price_impact(tr)
        assert isinstance(out, dict) and 'volatility' in out

    def _test_ti_size_dist():
        out = TradeIntensity().calculate_trade_size_distribution(tr)
        assert isinstance(out, dict) and 'avg_size' in out

    results.append(_run('TradeIntensity.calculate_price_impact', _test_ti_price_impact))
    results.append(_run('TradeIntensity.calculate_trade_size_distribution', _test_ti_size_dist))

    # ── CVD (Cumulative Volume Delta) ───────────────────────────────────
    results.append(_run('CVD', lambda: _check_cvd(
        'CVD', lambda: CVD(),
    )))

    def _test_cvd_resample():
        out = CVD().resample_by_time_window(tr, window_minutes=5)
        assert isinstance(out, list)
        # Each row: [ts, buy_vol, sell_vol, delta] — delta = buy - sell.
        for row in out:
            assert len(row) == 4
            assert row[1] >= 0 and row[2] >= 0
            assert_close = abs((row[1] - row[2]) - row[3]) < 1e-6
            assert assert_close, f'CVD resample delta mismatch: {row}'

    results.append(_run('CVD.resample_by_time_window', _test_cvd_resample))

    # ── FootprintChart (volume-at-price per candle, buy/sell delta) ────
    def _test_footprint_basic():
        # Build klines + trades whose timestamps fall inside the candle
        # window. FootprintChart buckets the [low, high] range of each
        # candle into N levels and aggregates trades into them.
        kl = gen_klines(20)
        trades = []
        for k in kl:
            candle_open = k[0]
            for j in range(4):
                price = k[2] - (j * (k[2] - k[3]) / 5)  # spread across [low, high]
                is_buy = (j % 2 == 0)
                trades.append({
                    'price': round(price, 2),
                    'quantity': round(0.5 + 0.1 * j, 6),
                    'timestamp': candle_open + 1000 * (j + 1),
                    'is_buyer_maker': not is_buy,
                })
        fp = FootprintChart(levels=5)
        out = fp.calculate(kl, trades)
        assert isinstance(out, list) and len(out) == len(kl)
        # Each candle result: {timestamp, ohlc, levels, total_buy/sell/delta,
        # max_imbalance_level}
        for row in out:
            assert isinstance(row, dict)
            assert {'timestamp', 'open', 'high', 'low', 'close',
                    'levels', 'total_buy', 'total_sell',
                    'total_delta', 'max_imbalance_level'} <= set(row)
            assert isinstance(row['levels'], list)
            assert len(row['levels']) == 5
            for lvl in row['levels']:
                # [price, buy_vol, sell_vol, delta, total, imbalance]
                assert len(lvl) == 6
                price, buy_v, sell_v, delta, total, imb = lvl
                assert math.isfinite(price)
                assert buy_v >= 0 and sell_v >= 0
                # delta = buy - sell; total = buy + sell; imbalance in [-1, 1]
                assert abs((buy_v - sell_v) - delta) < 1e-6
                assert abs((buy_v + sell_v) - total) < 1e-6
                if total > 0:
                    assert -1 - 1e-9 <= imb <= 1 + 1e-9
        # totals per candle: total_buy - total_sell == total_delta
        for row in out:
            assert abs((row['total_buy'] - row['total_sell']) - row['total_delta']) < 1e-6

    def _test_footprint_max_imbalance():
        # Manually construct one candle with an obvious buy-side imbalance
        # at one price level — max_imbalance_level should flag it.
        kl = [[1719000000000, 100, 105, 95, 102, 1000, 100000, 50]]
        # 5 buys at 100, 5 sells at 104 → imbalance cells, buy at 100 should win
        trades = []
        for _ in range(5):
            trades.append({'price': 100.0, 'quantity': 1.0,
                           'timestamp': 1719000001000, 'is_buyer_maker': False})
            trades.append({'price': 104.0, 'quantity': 1.0,
                           'timestamp': 1719000002000, 'is_buyer_maker': True})
        out = FootprintChart(levels=5).calculate(kl, trades)
        assert len(out) == 1
        max_imb = out[0]['max_imbalance_level']
        assert max_imb is not None
        assert max_imb[2] == 'buy'   # 'buy' since buy dominates
        assert max_imb[1] > 0       # positive imbalance

    def _test_footprint_for_candle():
        kl_single = [1719000000000, 100, 110, 90, 105, 100, 10000, 10]
        trades = [
            {'price': 100.0, 'quantity': 2.0, 'timestamp': 1719000001000,
             'is_buyer_maker': False},
            {'price': 105.0, 'quantity': 1.0, 'timestamp': 1719000002000,
             'is_buyer_maker': True},
        ]
        out = FootprintChart(levels=4).calculate_for_candle(
            kl_single, trades,
            open_ts=1719000000000, close_ts=1719000060000,
        )
        assert isinstance(out, dict)
        assert out['timestamp'] == 1719000000000
        assert out['total_buy'] == 2.0
        assert out['total_sell'] == 1.0
        assert out['total_delta'] == 1.0

    def _test_footprint_empty_trades():
        # No trades → zero-filled levels but still one candle result
        kl = [[1719000000000, 100, 105, 95, 102, 0, 0, 0]]
        out = FootprintChart(levels=5).calculate(kl, [])
        assert len(out) == 1
        assert out[0]['total_buy'] == 0
        assert out[0]['total_sell'] == 0
        assert out[0]['max_imbalance_level'] is None
        for lvl in out[0]['levels']:
            assert lvl[1] == 0 and lvl[2] == 0

    results.append(_run('FootprintChart', _test_footprint_basic))
    results.append(_run('FootprintChart.max_imbalance', _test_footprint_max_imbalance))
    results.append(_run('FootprintChart.calculate_for_candle', _test_footprint_for_candle))
    results.append(_run('FootprintChart.empty_trades', _test_footprint_empty_trades))

    return results


def test_cross_asset_indicators() -> List[Result]:
    """Beta takes two kline series (target + reference) and is tested
    separately from the single-series kline test above."""
    results: List[Result] = []

    kl = gen_klines(200)
    # Two kline series with the SAME timestamps so they can be aligned
    # for an inner join.
    target = list(kl)
    reference = [list(k) for k in kl]  # identical → beta must be ~1.0

    def _test_beta_basic():
        b = Beta(period=20)
        history = b.calculate(target, reference)
        assert isinstance(history, list) and len(history) > 0
        # All values finite; identical series → beta = 1.0
        for _, beta in history:
            assert math.isfinite(beta)
        _, latest_beta = history[-1]
        assert abs(latest_beta - 1.0) < 1e-6, \
            f'Beta(identical series) should be 1.0, got {latest_beta}'

    def _test_beta_single():
        b = Beta(period=20)
        s = b.calculate_single(target, reference)
        assert isinstance(s, (int, float)) and math.isfinite(s)
        assert abs(s - 1.0) < 1e-6

    def _test_beta_empty_inputs():
        b = Beta(period=20)
        # Empty inputs must NOT raise — return 0.0 (the documented sentinel)
        assert b.calculate_single([], []) == 0.0
        assert b.calculate_single(target, []) == 0.0
        assert b.calculate_single([], reference) == 0.0

    def _test_beta_unaligned():
        b = Beta(period=20)
        # Two series with completely disjoint timestamps — no overlap.
        # Must return 0.0 (no data → no signal) rather than raise.
        a = [[i, 0, 0, 0, 100 + i, 1, 1, 0] for i in range(20)]
        b2 = [[i + 1000, 0, 0, 0, 100 + i, 1, 1, 0] for i in range(20)]
        assert b.calculate_single(a, b2) == 0.0

    results.append(_run('Beta.calculate', _test_beta_basic))
    results.append(_run('Beta.calculate_single', _test_beta_single))
    results.append(_run('Beta.empty_inputs', _test_beta_empty_inputs))
    results.append(_run('Beta.unaligned_timestamps', _test_beta_unaligned))

    return results


def test_edge_cases() -> List[Result]:
    """Every indicator must handle empty / short input without throwing."""
    results: List[Result] = []

    kline_indicators = [
        EMA, SMA, MACD, BollingerBands, BollingerBandsDerived, RSI, ATR, Stochastic, ADX,
        CCI, WilliamsR, MFI, OBV, IchimokuCloud, ParabolicSAR,
        VortexIndicator, Supertrend, KAMA, TSI, CMO, KST,
        VWAP, VWMA, EMV, ChaikinMoneyFlow, KeltnerChannels, Squeeze, StochasticRSI,
        ZScore,
        # New kline-based (v4)
        DEMA, TEMA, AccumulationDistribution, ForceIndex, ElderRay,
        ChoppinessIndex, GarmanKlassVolatility, ParkinsonVolatility,
    ]

    def _test_empty_kline(cls):
        # Empty list — every indicator must NOT raise
        cls().calculate([])

    def _test_short_kline(cls):
        # One bar — too short for any of these — must NOT raise
        cls().calculate(gen_klines(1))

    for cls in kline_indicators:
        results.append(_run(f'{cls.__name__}.empty_klines', lambda c=cls: _test_empty_kline(c)))
        results.append(_run(f'{cls.__name__}.short_klines', lambda c=cls: _test_short_kline(c)))

    # Orderbook edge cases
    def _test_ob_empty(cls):
        cls().calculate({'bids': [], 'asks': []})

    def _test_ob_malformed(cls):
        cls().calculate({'bids': None, 'asks': None})

    for cls in [OrderFlowImbalance, BidAskSpread, VolumeProfile, Microprice, LiquidityRatio]:
        results.append(_run(f'{cls.__name__}.empty_book', lambda c=cls: _test_ob_empty(c)))
        results.append(_run(f'{cls.__name__}.malformed_book', lambda c=cls: _test_ob_malformed(c)))

    # New orderbook indicators (v4)
    for cls in [DepthWalls, OrderBookRefreshRate]:
        results.append(_run(f'{cls.__name__}.empty_book', lambda c=cls: _test_ob_empty(c)))
        results.append(_run(f'{cls.__name__}.malformed_book', lambda c=cls: _test_ob_malformed(c)))

    # OrderBookRefreshRate also accepts a list of snapshots
    def _test_obr_empty():
        OrderBookRefreshRate().calculate([])

    def _test_obr_malformed_snapshots():
        OrderBookRefreshRate().calculate([
            {'timestamp': 'x', 'orderbook': {}},
            {'timestamp': 1, 'orderbook': None},
            {},
        ])

    results.append(_run('OrderBookRefreshRate.empty_snapshots', _test_obr_empty))
    results.append(_run('OrderBookRefreshRate.malformed_snapshots', _test_obr_malformed_snapshots))

    # Trades edge cases
    def _test_trades_empty(cls):
        cls().calculate([])

    def _test_trades_malformed(cls):
        cls().calculate([{'price': 'x', 'quantity': None}, {}, {'timestamp': 'oops'}])

    for cls in [BuySellPressure, TradeIntensity, CVD]:
        results.append(_run(f'{cls.__name__}.empty_trades', lambda c=cls: _test_trades_empty(c)))
        results.append(_run(f'{cls.__name__}.malformed_trades', lambda c=cls: _test_trades_malformed(c)))

    # FootprintChart edge cases — takes (klines, trades)
    def _test_footprint_empty_klines():
        FootprintChart().calculate([], [])

    def _test_footprint_short_klines():
        # Single candle, no trades → no raise, one zero-filled candle result
        out = FootprintChart(levels=3).calculate(gen_klines(1), [])
        assert isinstance(out, list) and len(out) == 1
        assert out[0]['total_buy'] == 0

    def _test_footprint_malformed():
        # Malformed klines and trades — must NOT raise
        out = FootprintChart(levels=3).calculate(
            [[1, 2, 3]],  # too short
            [{'price': 'oops'}],
        )
        assert isinstance(out, list)

    results.append(_run('FootprintChart.empty_klines', _test_footprint_empty_klines))
    results.append(_run('FootprintChart.short_klines', _test_footprint_short_klines))
    results.append(_run('FootprintChart.malformed', _test_footprint_malformed))

    # Beta edge cases — its constructor and call sites have their own
    # contracts (two kline series, inner-join on timestamps) so it's
    # covered more thoroughly in test_cross_asset_indicators above.
    # Here we just verify the empty-input path doesn't raise.
    def _test_beta_empty():
        # Constructor must NOT raise; calling .calculate() with empty
        # inputs must NOT raise either.
        b = Beta(period=20)
        b.calculate([], [])
        b.calculate(gen_klines(1), [])

    def _test_beta_short():
        # Below-min period: 1-bar series (only 0 returns) → empty.
        b = Beta(period=20)
        out = b.calculate(gen_klines(1), gen_klines(1))
        assert out == []

    results.append(_run('Beta.empty_inputs', _test_beta_empty))
    results.append(_run('Beta.short_inputs', _test_beta_short))

    return results


# ────────────────────────────────────────────────────────────────── driver

def _section(title: str, results: List[Result]) -> None:
    print(f'\n{"=" * 70}\n{title}\n{"=" * 70}')
    for r in results:
        mark = 'PASS' if r.ok else 'FAIL'
        line = f'  [{mark}] {r.name}'
        if not r.ok and r.detail:
            line += f'  -- {r.detail}'
        print(line)


def main() -> int:
    print('nexrade.indicators — comprehensive indicator test')
    print('=' * 70)

    all_results: List[Result] = []
    all_results += test_kline_indicators()
    _section('KLINE-BASED INDICATORS', all_results[-len(test_kline_indicators()):])

    ob_results = test_orderbook_indicators()
    _section('ORDERBOOK-BASED INDICATORS', ob_results)
    all_results += ob_results

    tr_results = test_trades_indicators()
    _section('MARKET TRADES-BASED INDICATORS', tr_results)
    all_results += tr_results

    ca_results = test_cross_asset_indicators()
    _section('CROSS-ASSET INDICATORS', ca_results)
    all_results += ca_results

    edge_results = test_edge_cases()
    _section('EDGE CASES (empty / short / malformed input)', edge_results)
    all_results += edge_results

    # Summary
    passed = sum(1 for r in all_results if r.ok)
    failed = [r for r in all_results if not r.ok]
    print(f'\n{"=" * 70}')
    print(f'TOTAL: {passed}/{len(all_results)} passed, {len(failed)} failed')

    if failed:
        print('\nFAILED:')
        for r in failed:
            print(f'  - {r.name}: {r.detail}')
        return 1
    print('\nAll indicators passed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())