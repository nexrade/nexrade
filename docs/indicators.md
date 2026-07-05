# Indicators (57 technical analysis helpers)

nexrade ships with a full TA library in `nexrade.indicators` — kline-based,
orderbook-based, and trade-based — all using plain Python lists/dicts (no
pandas DataFrame required). Indicators never raise on bad input; they return
`[]`, `{}`, or `0` instead.

This document is shared by [spot](spot.md) and [future](future.md): the
indicator classes work on the normalized market data shapes (`get_kline_normalize`,
`get_orderbook_normalize`, `get_market_trades_normalize`) that both surfaces
expose.

---

## Table of contents

- [Import pattern](#import-pattern)
- [Uniform API](#uniform-api)
- [Examples](#examples)
  - [Kline-based (RSI, MACD, BB)](#kline-based-rsi-macd-bb)
  - [Orderbook-based (OrderFlowImbalance, Microprice)](#orderbook-based-orderflowimbalance-microprice)
  - [Trade-based (CVD, TradeIntensity)](#trade-based-cvd-tradeintensity)
- [Full indicator list (57 classes)](#full-indicator-list-57-classes)
- [Run tests](#run-tests)

---

## Import pattern

Indicators live in the `nexrade.indicators` subpackage, not the top-level
`nexrade.*` namespace:

```python
from nexrade.indicators import RSI, MACD, BollingerBands, Supertrend, OBV
from nexrade.indicators import OrderFlowImbalance, CVD, FootprintChart
```

---

## Uniform API

Every indicator is a class with optional period parameters, plus two methods:

- `instance.calculate(data)` — returns the full history (a `list`)
- `instance.calculate_single(data)` — returns the latest value (scalar or `dict`)

If a result can't be computed (insufficient data, malformed input, division by
zero), the method returns a safe sentinel — `[]`, `{}`, or `0` — instead of
raising.

---

## Examples

### Kline-based (RSI, MACD, BB)

```python
from nexrade import exchange
from nexrade.indicators import RSI, MACD, BollingerBands

binance = exchange("binance", {})
# get_kline_normalize returns the 8-field shape every kline indicator expects.
klines = binance.get_kline_normalize("BTCUSDT", "1h", limit=200)

rsi = RSI(period=14)
print(rsi.calculate_single(klines))     # float 0..100 (or 0 if insufficient data)

macd = MACD(fast=12, slow=26, signal=9)
print(macd.calculate_single(klines))    # {"macd": float, "signal": float, "histogram": float}

bb = BollingerBands(period=20, std_dev=2)
print(bb.calculate(klines)[-5:])        # last 5 rows: [ts, upper, middle, lower]
```

### Orderbook-based (OrderFlowImbalance, Microprice)

```python
from nexrade.indicators import OrderFlowImbalance, Microprice

# get_orderbook_normalize returns the exact shape every orderbook indicator expects.
orderbook = binance.get_orderbook_normalize("BTCUSDT", limit=20)

ofi = OrderFlowImbalance(depth=10)
print(ofi.calculate(orderbook))
# {"imbalance": float, "bid_volume": float, "ask_volume": float, "ratio": float}

mp = Microprice(depth_levels=5)
print(mp.fair_value_signal(orderbook).signal)   # "buy" | "sell" | "neutral"
```

### Trade-based (CVD, TradeIntensity)

```python
from nexrade.indicators import CVD, TradeIntensity

# get_market_trades_normalize returns the exact shape every trade indicator expects.
trades = binance.get_market_trades_normalize("BTCUSDT", limit=500)

cvd = CVD()
history = cvd.calculate(trades)         # [[ts, cumulative_delta], ...]

ti = TradeIntensity()
print(ti.calculate(trades))
# {"trades_per_second": float, "aggressive_buy_ratio": float, "aggression_delta": float, ...}
```

---

## Full indicator list (57 classes)

### Kline-based (input: `[[ts, o, h, l, c, vol, qv, trades], ...]`)

`EMA`, `SMA`, `WMA`, `HullMovingAverage`, `DEMA`, `TEMA`, `KAMA`, `MACD`,
`BollingerBands`, `BollingerBandsDerived`, `RSI`, `Stochastic`, `StochasticRSI`, 
`ConnorsRSI`, `ADX`, `CCI`, `WilliamsR`, `MFI`, `CMO`, `TSI`, `TRIX`, `KST`, 
`Aroon`, `ATR`, `ParabolicSAR`, `VortexIndicator`, `Supertrend`, `IchimokuCloud`,
`DonchianChannels`, `KeltnerChannels`, `Squeeze`, `ChoppinessIndex`,
`GarmanKlassVolatility`, `ParkinsonVolatility`, `OBV`, `VWMA`, `EMV`,
`AccumulationDistribution`, `ChaikinMoneyFlow`, `ForceIndex`, `VWAP`,
`ElderRay`, `PivotPoints`, `FibonacciRetracement`, `Beta`, `ZScore`

### Orderbook-based (input: `{"bids": [[p,q],...], "asks": [[p,q],...]}`)

`OrderFlowImbalance`, `BidAskSpread`, `Microprice`, `VolumeProfile`,
`DepthWalls`, `LiquidityRatio`, `OrderBookRefreshRate`

### Trade-based (input: `[{"price","quantity","timestamp","is_buyer_maker"}, ...]`)

`BuySellPressure`, `TradeIntensity`, `CVD`, `FootprintChart` (combined kline +
trade input)

---

## Run tests

The full indicator library has an offline test suite (synthetic data, no
network):

```bash
python tests/test_indicators.py
```

Validates all 57 indicators against synthetic data — fully offline, no
network required.

---

See also: [Configuration](configuration.md) · [Spot](spot.md) · [Future](future.md) · [README](../README.md)