# Technical Indicators Module

Simple and efficient technical indicators for nexrade kline data.

## Installation

The indicators module is included with nexrade. No additional installation required.

## Available Indicators

### Trend Indicators
- **EMA** (Exponential Moving Average)
- **SMA** (Simple Moving Average)
- **HullMovingAverage** (Hull MA — WMA(2·WMA(n/2) − WMA(n), √n), low lag)
- **WMA** (Weighted Moving Average — linear weights, newest = highest)
- **DEMA** (Double EMA — `2·EMA − EMA(EMA)`, low-lag trend filter)
- **TEMA** (Triple EMA — `3·EMA − 3·EMA(EMA) + EMA(EMA(EMA))`, even lower lag)
- **MACD** (Moving Average Convergence Divergence)
- **ADX** (Average Directional Index) - measures trend strength
- **Aroon** (Periods since N-bar high/low — early reversal detection)
- **TRIX** (Triple-smoothed EMA rate-of-change — divergences)
- **Supertrend** (ATR-based trend indicator)
- **KAMA** (Kaufman's Adaptive Moving Average)
- **IchimokuCloud** (Comprehensive 5-component trend system)
- **ParabolicSAR** (Stop and Reverse indicator)
- **VortexIndicator** (Trend strength and direction)
- **ElderRay** (Bull/Bear Power — `High − EMA` and `Low − EMA`)

### Momentum Indicators
- **RSI** (Relative Strength Index)
- **Stochastic** (Stochastic Oscillator)
- **StochasticRSI** (Stochastic applied to RSI - highly sensitive overbought/oversold)
- **CCI** (Commodity Channel Index)
- **WilliamsR** (Williams %R)
- **MFI** (Money Flow Index) - volume-weighted momentum
- **TSI** (True Strength Index)
- **CMO** (Chande Momentum Oscillator)
- **KST** (Know Sure Thing)
- **ZScore** (Rolling z-score of close — canonical mean-reversion primitive: `(C − SMA)/σ`)
- **ConnorsRSI** (Composite mean-reversion score: `(RSI(3) + StreakRSI(2) + PercentRank(ROC,100)) / 3`)

### Volatility Indicators
- **BollingerBands** (Bollinger Bands)
- **BollingerBandsDerived** (Derived signals from Bollinger Bands: `%B` and bandwidth with cross/expansion flags)
- **ATR** (Average True Range)
- **KeltnerChannels** (ATR envelope around EMA - pairs with BB for squeeze detection)
- **DonchianChannels** (N-bar high/low envelope - classic Turtle breakout)
- **Squeeze** (Detects when BB collapses inside Keltner Channels; volatility breakout signal)
- **ChoppinessIndex** (0–100 regime classifier — trending vs choppy)
- **GarmanKlassVolatility** (OHLC-based realized variance estimator)
- **ParkinsonVolatility** (HL-based realized variance estimator)

### Volume Indicators
- **OBV** (On-Balance Volume)
- **MFI** (Money Flow Index) - also a momentum indicator
- **VWAP** (Volume-Weighted Average Price) - institutional reference price with optional ±k·σ bands
- **ChaikinMoneyFlow** (CMF) - price-location × volume pressure in [-1, +1]
- **AccumulationDistribution** (A/D Line — cumulative MFM × Volume)
- **ForceIndex** (Price change × Volume, EMA-smoothed)

### Orderbook Indicators
- **OrderFlowImbalance** (Measures buy vs sell pressure in orderbook)
- **BidAskSpread** (Spread analysis and liquidity metrics)
- **VolumeProfile** (Volume distribution at price levels)
- **Microprice** (Size-weighted fair-value price with imbalance ratio)
- **LiquidityRatio** (Bid/ask size ratio at top N levels and within ±X% band)
- **DepthWalls** (Large passive orders / liquidity clusters — bid/ask walls with `wall_imbalance` and pressure label)
- **OrderBookRefreshRate** (Add/cancel velocity per second + `spoof_score` from a stream of snapshots)

### Market Trades Indicators
- **BuySellPressure** (Analyzes executed trades for sentiment + whale/block-trade alerts)
- **TradeIntensity** (Trade frequency per second + aggression ratios)
- **CVD** (Cumulative Volume Delta — running `Σ(buy_vol − sell_vol)`)
- **FootprintChart** (Per-candle buy vs sell volume at each price level — imbalance cells reveal conviction zones)

### Cross-Asset
- **Beta** (Rolling CAPM beta of one asset's returns against a reference series)

### Support/Resistance
- **PivotPoints** (Standard, Fibonacci, Woodie, Camarilla, DeMark)
- **FibonacciRetracement** (Retracement & Extension levels)

## Quick Start

```python
import nexrade
from nexrade.indicators import (
    EMA, SMA, MACD, BollingerBands, BollingerBandsDerived, RSI,
    ATR, Stochastic, ADX,
    PivotPoints, FibonacciRetracement,
    CCI, WilliamsR, MFI, OBV,
    IchimokuCloud, ParabolicSAR, VortexIndicator, Supertrend,
    KAMA, TSI, CMO, KST,
    VWAP, ChaikinMoneyFlow,
    KeltnerChannels, Squeeze, StochasticRSI, ZScore, ConnorsRSI,
    DonchianChannels, HullMovingAverage, WMA, Aroon, TRIX,
    Microprice, LiquidityRatio, DepthWalls, OrderBookRefreshRate,
    TradeIntensity, BuySellPressure, CVD, FootprintChart,
)

# Initialize exchange
binance = nexrade.Binance({'api_key': '...', 'api_secret': '...'})

# Fetch kline data
klines = binance.get_kline_normalize('BTCUSDT', '1h', limit=100)

# Trend indicators
ema = EMA(period=20).calculate_single(klines)
sma = SMA(period=50).calculate_single(klines)
hma = HullMovingAverage(period=20).calculate_single(klines)  # {'hma': ..., 'raw_hma': ..., 'wma_half': ..., 'wma_full': ...}
macd = MACD().calculate_single(klines)  # {'macd': ..., 'signal': ..., 'histogram': ...}
adx = ADX(period=14).calculate_single(klines)  # {'adx': ..., 'plus_di': ..., 'minus_di': ...}
aroon = Aroon(period=25).calculate_single(klines)  # {'aroon_up': ..., 'aroon_down': ..., 'oscillator': ..., 'signal': ...}
trix = TRIX(period=15).calculate_single(klines)  # {'trix': ..., 'signal': ..., 'histogram': ..., 'cross': ...}
supertrend = Supertrend(period=10, multiplier=3).calculate_single(klines)  # {'supertrend': ..., 'is_uptrend': ...}
kama = KAMA(period=10).calculate_single(klines)
ichimoku = IchimokuCloud().calculate_single(klines)  # {'tenkan_sen': ..., 'kijun_sen': ..., ...}
psar = ParabolicSAR().calculate_single(klines)  # {'sar': ..., 'is_uptrend': ...}
vortex = VortexIndicator(period=14).calculate_single(klines)  # {'vi_plus': ..., 'vi_minus': ...}

# Momentum indicators
rsi = RSI(period=14).calculate_single(klines)
stoch = Stochastic().calculate_single(klines)  # {'k': ..., 'd': ...}
srsi = StochasticRSI().calculate_single(klines)  # {'k': ..., 'd': ..., 'rsi': ..., 'cross': ...}
cci = CCI(period=20).calculate_single(klines)
williams_r = WilliamsR(period=14).calculate_single(klines)
mfi = MFI(period=14).calculate_single(klines)
tsi = TSI().calculate_single(klines)  # {'tsi': ..., 'signal': ...}
cmo = CMO(period=14).calculate_single(klines)
kst = KST().calculate_single(klines)  # {'kst': ..., 'signal': ...}
zs = ZScore(period=20, ddof=1).calculate_single(klines)  # {'zscore': ..., 'mean': ..., 'stdev': ..., 'signal': ..., 'cross': ...}
crsi = ConnorsRSI().calculate_single(klines)  # {'connors_rsi': ..., 'rsi3': ..., 'streak_rsi': ..., 'pct_rank': ..., 'streak': ..., 'roc': ..., 'signal': ..., 'cross': ...}

# Volatility indicators
bb = BollingerBands().calculate_single(klines)  # {'upper': ..., 'middle': ..., 'lower': ...}
bbd = BollingerBandsDerived().calculate_single(klines)  # {'pct_b': ..., 'bandwidth': ..., 'squeeze_on': ..., 'signal': ..., 'cross': ...}
atr = ATR(period=14).calculate_single(klines)
kc = KeltnerChannels().calculate_single(klines)  # {'upper': ..., 'middle': ..., 'lower': ..., 'atr': ...}
dc = DonchianChannels().calculate_single(klines)  # {'upper': ..., 'middle': ..., 'lower': ..., 'width_pct': ..., 'is_breakout_up': ..., ...}
sq = Squeeze().calculate_single(klines)  # {'squeeze_on': ..., 'just_fired': ..., 'just_released': ..., ...}

# Volume indicators
obv = OBV().calculate_single(klines)
vwap = VWAP(anchor='D', bands=True).calculate_single(klines)  # {'vwap': ..., 'upper': ..., 'lower': ..., ...}
cmf = ChaikinMoneyFlow(period=20).calculate_single(klines)  # {'cmf': ..., 'signal': ...}

# Orderbook fair value
orderbook = binance.get_orderbook_normalize('BTCUSDT', limit=20)
mp = Microprice().calculate(orderbook)  # {'microprice': ..., 'mid': ..., 'displacement_bps': ..., ...}
lr = LiquidityRatio(depth=20, band_pct=0.5).calculate(orderbook)  # {'top_ratio': ..., 'band_ratio': ..., ...}

# Orderbook pressure
ofi = OrderFlowImbalance(depth=10).calculate(orderbook)  # {'imbalance': ..., 'bid_volume': ..., ...}
spread = BidAskSpread().calculate(orderbook)  # {'spread_percentage': ..., 'mid_price': ..., ...}
vp = VolumeProfile(levels=20).calculate(orderbook)  # {'poc': ..., 'value_area_high': ..., ...}

# Market trades pressure (use get_market_trades_normalize!)
trades = binance.get_market_trades_normalize('BTCUSDT', limit=500)
bsp = BuySellPressure().calculate(trades)  # {'pressure': ..., 'buy_volume': ..., ...}
ti = TradeIntensity().calculate(trades)  # {'trades_per_minute': ..., 'total_volume': ..., ...}

# Support/Resistance
klines_daily = binance.get_kline_normalize('BTCUSDT', '1D', limit=10)
pivot = PivotPoints(method='standard').calculate(klines_daily)  # {'pivot': ..., 'r1': ..., 's1': ...}
fib = FibonacciRetracement().calculate(klines, lookback=50)  # {'levels': {...}, 'trend': ...}
```

## Kline Data Format

All kline-based indicators accept kline data from `get_kline_normalize()`:

```python
[
    [timestamp, open, high, low, close, volume, quote_volume, trades_count],
    [timestamp, open, high, low, close, volume, quote_volume, trades_count],
    ...
]
```

## Orderbook Data Format

Orderbook indicators accept orderbook data from `get_orderbook_normalize()`:

```python
{
    'bids': [[price, quantity], [price, quantity], ...],  # sorted highest to lowest
    'asks': [[price, quantity], [price, quantity], ...]   # sorted lowest to highest
}
```

**Important:** Always use `get_orderbook_normalize()` instead of `get_orderbook()` 
for indicators. The normalize method ensures consistent data structure across all exchanges.

## Market Trades Data Format

Market trades indicators accept trades data from `get_market_trades_normalize()`:

```python
[
    {
        'price': float,
        'quantity': float,
        'timestamp': int (milliseconds),
        'is_buyer_maker': bool  # True = sell taker, False = buy taker
    },
    ...
]
```

**Important:** Always use `get_market_trades_normalize()` instead of `get_market_trades()` 
for indicators. The normalize method ensures consistent data structure across all exchanges.

### Example Usage

```python
import nexrade
from nexrade.indicators import BuySellPressure, TradeIntensity

# Initialize exchange
spot = nexrade.Spot({'exchanges': ['binance']})

# Get normalized trades data
trades = spot.binance.get_market_trades_normalize('BTCUSDT', limit=500)

# Use with indicators
bsp = BuySellPressure()
pressure = bsp.calculate(trades)
print(f"Buy/Sell Pressure: {pressure['pressure']:.2f}")

ti = TradeIntensity()
intensity = ti.calculate(trades)
print(f"Trades per minute: {intensity['trades_per_minute']:.1f}")
```

## Indicators Reference

### EMA (Exponential Moving Average)

```python
ema = EMA(period=20)

# Get full history: [[timestamp, ema_value], ...]
history = ema.calculate(klines)

# Get only latest value: float
latest = ema.calculate_single(klines)
```

**Parameters:**
- `period` (int): Number of periods for EMA calculation (default: 20)

**Returns:**
- `calculate()`: List of `[timestamp, ema_value]`
- `calculate_single()`: Float (latest EMA value) or 0 if insufficient data

---

### SMA (Simple Moving Average)

```python
sma = SMA(period=50)
latest = sma.calculate_single(klines)
```

**Parameters:**
- `period` (int): Number of periods for SMA calculation (default: 20)

**Returns:**
- `calculate()`: List of `[timestamp, sma_value]`
- `calculate_single()`: Float (latest SMA value) or 0 if insufficient data

---

### MACD (Moving Average Convergence Divergence)

```python
macd = MACD(fast=12, slow=26, signal=9)

# Get full history: [[timestamp, macd, signal, histogram], ...]
history = macd.calculate(klines)

# Get only latest values: dict
latest = macd.calculate_single(klines)
# {'macd': 123.45, 'signal': 120.30, 'histogram': 3.15}
```

**Parameters:**
- `fast` (int): Fast EMA period (default: 12)
- `slow` (int): Slow EMA period (default: 26)
- `signal` (int): Signal line EMA period (default: 9)

**Returns:**
- `calculate()`: List of `[timestamp, macd_line, signal_line, histogram]`
- `calculate_single()`: Dict with keys: `macd`, `signal`, `histogram` (or all 0 if insufficient data)

---

### RSI (Relative Strength Index)

```python
rsi = RSI(period=14)

# Get full history: [[timestamp, rsi_value], ...]
history = rsi.calculate(klines)

# Get only latest value: float
latest = rsi.calculate_single(klines)
```

**Parameters:**
- `period` (int): Number of periods for RSI calculation (default: 14)

**Returns:**
- `calculate()`: List of `[timestamp, rsi_value]`
- `calculate_single()`: Float (latest RSI value) or 0 if insufficient data

---

### Bollinger Bands

```python
bb = BollingerBands(period=20, std_dev=2)

# Get full history: [[timestamp, upper, middle, lower], ...]
history = bb.calculate(klines)

# Get only latest values: dict
latest = bb.calculate_single(klines)
# {'upper': 45000, 'middle': 44000, 'lower': 43000}
```

**Parameters:**
- `period` (int): Number of periods for moving average (default: 20)
- `std_dev` (float): Number of standard deviations (default: 2)

**Returns:**
- `calculate()`: List of `[timestamp, upper_band, middle_band, lower_band]`
- `calculate_single()`: Dict with keys: `upper`, `middle`, `lower` (or all 0 if insufficient data)

---

### BollingerBandsDerived (%B and bandwidth)

```python
bbd = BollingerBandsDerived(period=20, std_dev=2,
                            overbought=1.0, oversold=0.0,
                            bandwidth_squeeze_pct=2.0)

# Latest values
v = bbd.calculate_single(klines)
# {
#   'pct_b':     0.62,        # close position within band; ~0=lower, ~0.5=middle, ~1=upper
#   'bandwidth': 3.41,        # (upper - lower) / middle × 100
#   'squeeze_on': False,      # True when bandwidth < bandwidth_squeeze_pct
#   'signal':    'neutral',   # 'overbought' | 'oversold' | 'neutral'
#   'cross':     'none',
#                  # 'bullish_cross' | 'bearish_cross'
#                  # | 'extreme_overbought_cross' | 'extreme_oversold_cross' | 'none'
# }

if v['pct_b'] < 0:
    print("Close below lower band — oversold mean-reversion zone")
elif v['pct_b'] > 1:
    print("Close above upper band — overbought mean-reversion zone")
elif abs(v['pct_b'] - 0.5) < 0.1:
    print("Close near the midline — neutral")

if v['squeeze_on']:
    print("Bandwidth squeeze — expansion likely")
```

**Parameters:**
- `period` (int): Lookback in bars for the rolling mean and std-dev (default `20`).
- `std_dev` (float): Number of standard deviations for the band width (default `2`).
- `overbought` (float): `%B` threshold above which `signal` is `'overbought'` and a downward cross is `extreme_overbought_cross` (default `1.0` — above upper band).
- `oversold` (float): `%B` threshold below which `signal` is `'oversold'` and an upward cross is `extreme_oversold_cross` (default `0.0` — below lower band).
- `bandwidth_squeeze_pct` (float): Bandwidth % below which `squeeze_on` is `True` (default `2.0`). Set to `0` to disable the squeeze flag.

**Returns:**
- `calculate()`: List of `[timestamp, pct_b, bandwidth, squeeze_on]` aligned with `klines[i]` for `i >= period-1`. Empty when `len(klines) < period`.
- `calculate_single()`: Dict with `pct_b`, `bandwidth`, `squeeze_on`, `signal`, `cross` (safe defaults `0`, `0`, `False`, `'neutral'`, `'none'` on insufficient data).

**Formulas:**
```
mean     = SMA(close, period)
std      = sqrt(max(0, sumsq(close)/period − mean²))    # population std-dev
upper    = mean + std_dev × std
lower    = mean − std_dev × std
span     = upper − lower

pct_b    = (close − lower) / span                        if span > 0 else 0.5
bandwidth= span / mean × 100                             if mean > 0 else 0
squeeze  = (bandwidth_squeeze_pct > 0 and bandwidth < bandwidth_squeeze_pct)
```

**Interpretation:**
- `pct_b ≈ 0.5` → close on the midline (the rolling mean).
- `pct_b > 1` → close above the upper band — mean-reversion sell zone.
- `pct_b < 0` → close below the lower band — mean-reversion buy zone.
- `pct_b` can briefly go negative or above 1; treat as an "outside the band" regime, not a hard ceiling.
- `bandwidth` rises when the band widens (trending / high-vol regime) and falls when it narrows (consolidation / squeeze).
- `squeeze_on = True` flags a narrow-band regime — pair with momentum indicators for a breakout entry.
- `extreme_overbought_cross` fires on the bar the close first reaches/pierces the upper band from inside; `extreme_oversold_cross` mirrors below the lower band.
- `bullish_cross` / `bearish_cross` mark re-entries through the 0.5 midline (the mean-reversion re-entry trigger).
- Extreme crosses take precedence over midline crosses when both fire on the same bar.

**Notes:**
- Pure Python; no numpy/pandas dependency.
- The rolling `sum` / `sum_of_squares` recurrence is identical to `BollingerBands`, so the band math matches to floating-point precision — this is a single-pass derivation.
- A constant-price window returns `pct_b = 0.5` (midline) and `bandwidth = 0` rather than NaN/Inf.
- `bandwidth_squeeze_pct = 0` disables the squeeze flag (all bars report `squeeze_on = False`).

---

### ATR (Average True Range)

```python
atr = ATR(period=14)
atr_value = atr.calculate_single(klines)

# Use for stop loss placement
stop_loss = current_price - (atr_value * 2)
```

**Parameters:**
- `period` (int): Number of periods for ATR calculation (default: 14)

**Returns:**
- `calculate()`: List of `[timestamp, atr_value]`
- `calculate_single()`: Float (latest ATR value) or 0 if insufficient data

**Use Cases:**
- Position sizing
- Stop loss placement (typically 1.5-2x ATR)
- Volatility measurement

---

### Stochastic (Stochastic Oscillator)

```python
stoch = Stochastic(k_period=14, d_period=3, smooth_k=3)
values = stoch.calculate_single(klines)
# {'k': 75.5, 'd': 72.3}

if values['k'] > 80:
    print("Overbought")
elif values['k'] < 20:
    print("Oversold")
```

**Parameters:**
- `k_period` (int): Number of periods for %K calculation (default: 14)
- `d_period` (int): Number of periods for %D signal line (default: 3)
- `smooth_k` (int): Smoothing period for %K (default: 3, set to 1 for fast stochastic)

**Returns:**
- `calculate()`: List of `[timestamp, k_value, d_value]`
- `calculate_single()`: Dict with keys: `k`, `d` (or both 0 if insufficient data)

**Signals:**
- %K > 80: Overbought
- %K < 20: Oversold
- %K crosses above %D: Buy signal
- %K crosses below %D: Sell signal

---

### ADX (Average Directional Index)

```python
adx = ADX(period=14)
values = adx.calculate_single(klines)
# {'adx': 35.5, 'plus_di': 25.3, 'minus_di': 15.8}

if values['adx'] > 25:
    if values['plus_di'] > values['minus_di']:
        print("Strong uptrend")
```

**Parameters:**
- `period` (int): Number of periods for ADX calculation (default: 14)

**Returns:**
- `calculate()`: List of `[timestamp, adx, plus_di, minus_di]`
- `calculate_single()`: Dict with keys: `adx`, `plus_di`, `minus_di` (or all 0 if insufficient data)

**Interpretation:**
- ADX < 20: Weak/no trend (avoid trend-following strategies)
- ADX 20-25: Developing trend
- ADX 25-50: Strong trend (trend-following recommended)
- ADX > 50: Very strong trend
- +DI > -DI: Uptrend
- -DI > +DI: Downtrend

---

### PivotPoints

```python
# Daily pivots
klines_daily = exchange.get_kline_normalize('BTCUSDT', '1D', limit=10)

# Standard pivots
pivot = PivotPoints(method='standard')
levels = pivot.calculate(klines_daily)
# {'pivot': 45000, 'r1': 46000, 'r2': 47000, 'r3': 48000,
#  's1': 44000, 's2': 43000, 's3': 42000}

# Find nearest levels
current_price = 45500
nearest = pivot.get_nearest_levels(klines_daily, current_price)
# {'nearest_support': 45000, 'nearest_resistance': 46000}
```

**Parameters:**
- `method` (str): Calculation method
  - `'standard'`: Classic pivot points
  - `'fibonacci'`: Fibonacci-based pivots
  - `'woodie'`: Woodie's method
  - `'camarilla'`: Camarilla pivots (4 levels each side)
  - `'demark'`: Tom DeMark's pivots

**Returns:**
- `calculate()`: Dict with pivot point and support/resistance levels
- `get_nearest_levels()`: Dict with nearest support and resistance to current price

**Use Cases:**
- Intraday support/resistance
- Entry/exit targets
- Stop loss placement

---

### FibonacciRetracement

```python
fib = FibonacciRetracement()

# Calculate retracement levels
levels = fib.calculate(klines, lookback=50)
# {
#   'trend': 'uptrend',
#   'swing_high': 50000,
#   'swing_low': 45000,
#   'levels': {
#     '0.0': 50000,
#     '0.236': 48820,
#     '0.382': 48090,
#     '0.5': 47500,
#     '0.618': 46910,
#     '0.786': 46070,
#     '1.0': 45000
#   }
# }

# Get nearest fib level to current price
nearest = fib.get_nearest_level(klines, current_price=47800, lookback=50)

# Calculate extensions (profit targets)
extensions = fib.calculate_extension(klines, lookback=50)
# {'extensions': {'1.272': 51360, '1.618': 53090, '2.0': 55000, ...}}
```

**Parameters:**
- `levels` (dict): Custom Fibonacci ratios (optional)
- `lookback` (int): Number of candles to analyze (default: all)

**Returns:**
- `calculate()`: Dict with trend, swing points, and retracement levels
- `calculate_extension()`: Dict with extension levels (profit targets)
- `get_nearest_level()`: Dict with nearest support/resistance levels

**Use Cases:**
- Identify potential reversal zones
- Set profit targets (extensions)
- Entry points during pullbacks

---

## Usage Examples

### Simple Trend Detection

```python
ema_20 = EMA(period=20)
ema_50 = EMA(period=50)

ema20_value = ema_20.calculate_single(klines)
ema50_value = ema_50.calculate_single(klines)

if ema20_value > ema50_value:
    print("Bullish trend (EMA 20 > EMA 50)")
else:
    print("Bearish trend (EMA 20 < EMA 50)")
```

### MACD Signal Detection

```python
macd = MACD()
values = macd.calculate_single(klines)

if values['histogram'] > 0 and values['macd'] > values['signal']:
    print("Buy signal")
elif values['histogram'] < 0 and values['macd'] < values['signal']:
    print("Sell signal")
```

### ATR-Based Stop Loss

```python
atr = ATR(period=14)
atr_value = atr.calculate_single(klines)
current_price = float(klines[-1][4])

# Long position stop loss (2x ATR below)
stop_loss_long = current_price - (atr_value * 2)

# Short position stop loss (2x ATR above)
stop_loss_short = current_price + (atr_value * 2)

print(f"Long SL: ${stop_loss_long:.2f}")
print(f"Short SL: ${stop_loss_short:.2f}")
```

### Stochastic Overbought/Oversold

```python
stoch = Stochastic(k_period=14, d_period=3)
values = stoch.calculate_single(klines)

if values['k'] > 80 and values['d'] > 80:
    print("Overbought - potential sell")
elif values['k'] < 20 and values['d'] < 20:
    print("Oversold - potential buy")

# Check for crossover
if values['k'] > values['d']:
    print("Bullish crossover")
else:
    print("Bearish crossover")
```

### ADX Trend Strength Filter

```python
adx = ADX(period=14)
ema_20 = EMA(period=20)
ema_50 = EMA(period=50)

adx_values = adx.calculate_single(klines)
ema20 = ema_20.calculate_single(klines)
ema50 = ema_50.calculate_single(klines)

# Only trade if trend is strong
if adx_values['adx'] > 25:
    if ema20 > ema50 and adx_values['plus_di'] > adx_values['minus_di']:
        print("Strong uptrend - BUY")
    elif ema20 < ema50 and adx_values['minus_di'] > adx_values['plus_di']:
        print("Strong downtrend - SELL")
else:
    print("Weak trend - AVOID")
```

### Supertrend Strategy

```python
supertrend = Supertrend(period=10, multiplier=3)
rsi = RSI(period=14)

st_values = supertrend.calculate_single(klines)
rsi_value = rsi.calculate_single(klines)

if st_values['is_uptrend'] and rsi_value > 40 and rsi_value < 70:
    print("BUY signal - Uptrend with healthy RSI")
elif not st_values['is_uptrend'] and rsi_value < 60 and rsi_value > 30:
    print("SELL signal - Downtrend with healthy RSI")
```

### Multi-Indicator Confluence

```python
from nexrade.indicators import RSI, MACD, Supertrend, MFI, VortexIndicator

rsi = RSI(period=14).calculate_single(klines)
macd = MACD().calculate_single(klines)
supertrend = Supertrend(period=10, multiplier=3).calculate_single(klines)
mfi = MFI(period=14).calculate_single(klines)
vortex = VortexIndicator(period=14).calculate_single(klines)

bullish_signals = 0

# Check multiple indicators
if rsi > 30 and rsi < 70:
    bullish_signals += 1
if macd['histogram'] > 0:
    bullish_signals += 1
if supertrend['is_uptrend']:
    bullish_signals += 1
if mfi > 40:
    bullish_signals += 1
if vortex['vi_plus'] > vortex['vi_minus']:
    bullish_signals += 1

# Need at least 4/5 signals
if bullish_signals >= 4:
    print("STRONG BUY - High confluence")
elif bullish_signals >= 3:
    print("BUY - Moderate confluence")
```

### Pivot Points for Day Trading

```python
# Get yesterday's daily candle
klines_daily = exchange.get_kline_normalize('BTCUSDT', '1D', limit=2)
current_price = exchange.get_price('BTCUSDT')

pivot = PivotPoints(method='standard')
levels = pivot.calculate(klines_daily)

print(f"Today's Pivot Levels:")
print(f"R3: ${levels['r3']:,.2f}")
print(f"R2: ${levels['r2']:,.2f}")
print(f"R1: ${levels['r1']:,.2f}")
print(f"PP: ${levels['pivot']:,.2f}")
print(f"S1: ${levels['s1']:,.2f}")
print(f"S2: ${levels['s2']:,.2f}")
print(f"S3: ${levels['s3']:,.2f}")

# Get nearest levels
nearest = pivot.get_nearest_levels(klines_daily, current_price)
print(f"\nNearest Support: ${nearest['nearest_support']:,.2f}")
print(f"Nearest Resistance: ${nearest['nearest_resistance']:,.2f}")
```

### Fibonacci Retracement Entry

```python
fib = FibonacciRetracement()
current_price = float(klines[-1][4])

# Calculate fib levels from last 50 candles
levels = fib.calculate(klines, lookback=50)

print(f"Trend: {levels['trend']}")
print(f"Swing High: ${levels['swing_high']:,.2f}")
print(f"Swing Low: ${levels['swing_low']:,.2f}")

# Find nearest fib level
nearest = fib.get_nearest_level(klines, current_price, lookback=50)

if levels['trend'] == 'uptrend':
    # Look for entries at fib retracement levels
    if nearest['nearest_support']:
        print(f"Potential buy zone: {nearest['nearest_support']['level']} @ ${nearest['nearest_support']['price']:,.2f}")

# Get profit targets (extensions)
extensions = fib.calculate_extension(klines, lookback=50)
print("\nProfit Targets:")
for level, price in sorted(extensions['extensions'].items()):
    print(f"  {level}: ${price:,.2f}")
```

### Combined Strategy

```python
from nexrade.indicators import EMA, MACD, RSI, ADX, ATR

def analyze_signal(klines):
    # Trend
    ema_20 = EMA(20).calculate_single(klines)
    ema_50 = EMA(50).calculate_single(klines)
    
    # Momentum
    macd = MACD().calculate_single(klines)
    rsi = RSI(14).calculate_single(klines)
    
    # Trend strength
    adx = ADX(14).calculate_single(klines)
    
    # Volatility (for stop loss)
    atr = ATR(14).calculate_single(klines)
    current_price = float(klines[-1][4])
    
    bullish = 0
    bearish = 0
    
    # EMA crossover
    if ema_20 > ema_50:
        bullish += 1
    else:
        bearish += 1
    
    # MACD
    if macd['histogram'] > 0:
        bullish += 1
    else:
        bearish += 1
    
    # RSI
    if rsi < 30:
        bullish += 1
    elif rsi > 70:
        bearish += 1
    
    # ADX trend filter
    if adx['adx'] < 20:
        return "HOLD (weak trend)"
    
    # Determine signal
    if bullish > bearish + 1:
        stop_loss = current_price - (atr * 2)
        return f"BUY (stop: ${stop_loss:.2f})"
    elif bearish > bullish + 1:
        stop_loss = current_price + (atr * 2)
        return f"SELL (stop: ${stop_loss:.2f})"
    else:
        return "HOLD"

# Use it
klines = binance.get_kline_normalize('BTCUSDT', '1h', limit=100)
signal = analyze_signal(klines)
print(f"Signal: {signal}")
```

### Multi-Exchange Comparison

```python
from nexrade.indicators import RSI

spot = nexrade.Spot({'exchanges': ['binance', 'bybit', 'gate']})
rsi = RSI(period=14)

for exchange_name in ['binance', 'bybit', 'gate']:
    exchange = spot[exchange_name]
    klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
    rsi_value = rsi.calculate_single(klines)
    
    if rsi_value > 70:
        status = "Overbought"
    elif rsi_value < 30:
        status = "Oversold"
    else:
        status = "Neutral"
    
    print(f"{exchange_name}: RSI={rsi_value:.2f} ({status})")
```

## New Indicators (Extended Set)

### CCI (Commodity Channel Index)

```python
cci = CCI(period=20, constant=0.015)
cci_value = cci.calculate_single(klines)

if cci_value > 100:
    print("Overbought")
elif cci_value < -100:
    print("Oversold")
```

### Williams %R

```python
wr = WilliamsR(period=14)
wr_value = wr.calculate_single(klines)

if wr_value > -20:
    print("Overbought")
elif wr_value < -80:
    print("Oversold")
```

### MFI (Money Flow Index)

```python
mfi = MFI(period=14)
mfi_value = mfi.calculate_single(klines)

if mfi_value > 80:
    print("Overbought - High buying pressure")
elif mfi_value < 20:
    print("Oversold - High selling pressure")
```

### OBV (On-Balance Volume)

```python
obv = OBV()
obv_history = obv.calculate(klines)

# Look for divergences
# If price making higher highs but OBV making lower highs = bearish divergence
```

### Ichimoku Cloud

```python
ichimoku = IchimokuCloud(tenkan=9, kijun=26, senkou_b=52)
values = ichimoku.calculate_single(klines)
current_price = float(klines[-1][4])

if current_price > values['senkou_span_a'] and current_price > values['senkou_span_b']:
    print("Price above cloud - Bullish")
elif current_price < values['senkou_span_a'] and current_price < values['senkou_span_b']:
    print("Price below cloud - Bearish")
```

### Parabolic SAR

```python
psar = ParabolicSAR(start=0.02, increment=0.02, maximum=0.2)
values = psar.calculate_single(klines)
current_price = float(klines[-1][4])

if values['is_uptrend']:
    stop_loss = values['sar']
    print(f"Uptrend - Stop loss at ${stop_loss:.2f}")
else:
    stop_loss = values['sar']
    print(f"Downtrend - Stop loss at ${stop_loss:.2f}")
```

### Vortex Indicator

```python
vi = VortexIndicator(period=14)
values = vi.calculate_single(klines)

if values['vi_plus'] > values['vi_minus']:
    print("Bullish trend (VI+ > VI-)")
else:
    print("Bearish trend (VI- > VI+)")
```

### Supertrend

```python
st = Supertrend(period=10, multiplier=3)
values = st.calculate_single(klines)

if values['is_uptrend']:
    print(f"Uptrend - Support at ${values['supertrend']:.2f}")
else:
    print(f"Downtrend - Resistance at ${values['supertrend']:.2f}")
```

### KAMA (Kaufman's Adaptive Moving Average)

```python
kama = KAMA(period=10, fast=2, slow=30)
kama_value = kama.calculate_single(klines)
current_price = float(klines[-1][4])

if current_price > kama_value:
    print("Price above KAMA - Bullish")
else:
    print("Price below KAMA - Bearish")
```

### TSI (True Strength Index)

```python
tsi = TSI(long_period=25, short_period=13, signal_period=13)
values = tsi.calculate_single(klines)

if values['tsi'] > values['signal'] and values['tsi'] > 0:
    print("Buy signal")
elif values['tsi'] < values['signal'] and values['tsi'] < 0:
    print("Sell signal")
```

### CMO (Chande Momentum Oscillator)

```python
cmo = CMO(period=14)
cmo_value = cmo.calculate_single(klines)

if cmo_value > 50:
    print("Overbought")
elif cmo_value < -50:
    print("Oversold")
```

### KST (Know Sure Thing)

```python
kst = KST()
values = kst.calculate_single(klines)

if values['kst'] > values['signal']:
    print("Bullish - KST above signal")
else:
    print("Bearish - KST below signal")
```

### ZScore (Z-Score of close vs rolling mean)

```python
zs = ZScore(period=20, ddof=1)

# Latest values
v = zs.calculate_single(klines)
# {
#   'zscore':  1.84,         # (close - mean) / std
#   'mean':    67890.12,     # SMA(close, period)
#   'stdev':   42.55,        # rolling std-dev (sample if ddof=1, population if ddof=0)
#   'signal':  'overbought', # 'overbought' | 'oversold' | 'neutral' vs ±overbought/oversold
#   'cross':   'extreme_overbought_cross',
#              # 'bullish_cross' | 'bearish_cross'
#              # | 'extreme_overbought_cross' | 'extreme_oversold_cross' | 'none'
# }

if v['signal'] == 'overbought':
    print("Price stretched above its mean — fade or wait for reversion")
elif v['signal'] == 'oversold':
    print("Price stretched below its mean — buy the dip")

if v['cross'] in ('extreme_overbought_cross', 'extreme_oversold_cross'):
    print("Extreme reversion trigger fired")
elif v['cross'] in ('bullish_cross', 'bearish_cross'):
    print("Zero-cross — re-entry into the mean")
```

**Parameters:**
- `period` (int): Lookback in bars for the rolling mean and std-dev (default `20`).
- `ddof` (int): `1` = sample std-dev (textbook z-score, default); `0` = population std-dev (matches `BollingerBands`).
- `overbought` (float): Z threshold above which `signal` is `'overbought'` and a downward cross is `extreme_overbought_cross` (default `+2.0`).
- `oversold` (float): Z threshold below which `signal` is `'oversold'` and an upward cross is `extreme_oversold_cross` (default `-2.0`).

**Returns:**
- `calculate()`: List of `[timestamp, zscore, mean, stdev]` aligned with `klines[i]` for `i >= period-1`. Empty when `len(klines) < period`.
- `calculate_single()`: Dict with `zscore`, `mean`, `stdev`, `signal`, `cross` (safe defaults `0`, `'neutral'`, `'none'` on insufficient data).

**Formula:**
```
mean  = SMA(close, period)
var   = sum((x - mean)**2 for x in window) / (period - ddof)
std   = sqrt(max(0, var))
z     = (close - mean) / std   (0 if std == 0)
```

**Interpretation:**
- `z = 0` → price is exactly on its rolling mean.
- `|z| > 2` → outside ~95% of the historical distribution; mean-reversion bias.
- `z > +2` → `signal='overbought'`; a subsequent drop below the threshold fires `extreme_overbought_cross` (sell trigger).
- `z < -2` → `signal='oversold'`; a subsequent rise above the threshold fires `extreme_oversold_cross` (buy trigger).
- `bullish_cross` / `bearish_cross` mark re-entries through the mean (z crossing zero).
- Extreme crosses take precedence over zero crosses when both fire on the same bar — the extreme label is the actionable mean-reversion trigger.
- Feeds `Bollinger %B` (`pct_b = 0.5 + z * 0.5 * ddof_correction`), ConnorsRSI, OU/Kalman filters, pairs-trading spreads, and regime classifiers.
- `ddof=0` makes `ZScore` numerically consistent with `BollingerBands` (same population-variance formula); `ddof=1` is the statistical textbook default.

**Notes:**
- Pure Python implementation; no numpy/pandas dependency.
- O(n) per bar via a rolling `sum` / `sum_of_squares` recurrence (same trick as `BollingerBands`).
- Requires `period >= 2`; for `ddof=1`, the variance denominator `period - ddof` must be `>= 1`, so `period >= 2` is the minimum.
- A constant-price window returns `z = 0` rather than NaN/Inf.

---

### ConnorsRSI (Composite mean-reversion score)

```python
crsi = ConnorsRSI(rsi_period=3, streak_period=2, roc_period=1,
                  pct_rank_period=100, overbought=90, oversold=10)

# Latest values
v = crsi.calculate_single(klines)
# {
#   'connors_rsi': 78.3,    # (rsi3 + streak_rsi + pct_rank) / 3, in [0, 100]
#   'rsi3':        82.1,    # price RSI(3) — short-term momentum
#   'streak_rsi':  85.0,    # RSI(2) of consecutive-up/down streak
#   'pct_rank':    67.8,    # PercentRank of current 1-bar ROC, last 100 values
#   'streak':      4,       # current streak count (negative for down streak)
#   'roc':         0.42,    # current 1-bar ROC in percent
#   'signal':      'neutral',      # 'overbought' | 'oversold' | 'neutral'
#   'cross':       'extreme_overbought_cross',
#                  # 'bullish_cross' | 'bearish_cross'
#                  # | 'extreme_overbought_cross' | 'extreme_oversold_cross'
#                  # | 'none'
# }

if v['signal'] == 'oversold':
    print("Deep oversold (ConnorsRSI < 10) — mean-reversion buy zone")
elif v['signal'] == 'overbought':
    print("Deep overbought (ConnorsRSI > 90) — mean-reversion sell zone")
```

**Parameters:**
- `rsi_period` (int): Period for the price RSI component (default `3`, textbook).
- `streak_period` (int): Period for the RSI applied to the streak series (default `2`, textbook).
- `roc_period` (int): Rate-of-change lookback in bars (default `1`, textbook).
- `pct_rank_period` (int): Rolling window for `PercentRank(ROC, N)` (default `100`, textbook).
- `overbought` (float): Composite threshold above which `signal` is `'overbought'` (default `90`).
- `oversold` (float): Composite threshold below which `signal` is `'oversold'` (default `10`).

**Returns:**
- `calculate()`: List of `[timestamp, connors_rsi, rsi3, streak_rsi, pct_rank, streak, roc]` aligned with `klines[i]` for `i >= rsi_period + pct_rank_period - 1` (with defaults: `>= 100`, so requires at least 101 klines).
- `calculate_single()`: Dict with all sub-components plus `signal` and `cross` (safe defaults `0`, `'neutral'`, `'none'` on insufficient data).

**Formula:**
```
close_series  = [close_0, close_1, …]
streak[i]     = 0                          if i == 0
              = streak[i-1] + 1            if close[i]  > close[i-1]
              = streak[i-1] - 1            if close[i]  < close[i-1]
              = 0                          if close[i] == close[i-1]   # doji reset
roc[i]        = (close[i] − close[i−roc_period]) / close[i−roc_period] × 100
rsi3          = Wilder_RSI(close_series, rsi_period)
streak_rsi    = Wilder_RSI(streak, streak_period)
pct_rank[i]   = count(roc[j] < roc[i] for j in [i−pct_rank_period+1, i]) / pct_rank_period × 100
connors_rsi   = (rsi3 + streak_rsi + pct_rank) / 3
```

**Interpretation:**
- `ConnorsRSI < 10` → deep oversold; historically a high-probability mean-reversion long entry when paired with a downtrend filter (e.g., price below 200-day MA).
- `ConnorsRSI > 90` → deep overbought; mean-reversion short setup.
- The three components are deliberately uncorrelated: `rsi3` reacts to recent price magnitude, `streak_rsi` reacts to directional persistence, `pct_rank` reacts to the relative size of the current bar.
- `signal` reclassifies the latest composite against the `overbought`/`oversold` thresholds.
- `cross` uses the same precedence as `ZScore`: extreme-cross-on-entry takes priority over the centerline cross when both fire on the same bar.
- `streak` exposes the running count (negative for consecutive down closes).

**Notes:**
- Pure Python; no numpy/pandas dependency.
- Required klines: `roc_period + pct_rank_period` minimum (defaults: `101` bars). The slowest sub-indicator is `pct_rank`, which needs `pct_rank_period` ROC samples.
- Streak resets to `0` on a doji (close == prev close) — matches Connors' textbook definition.
- `PercentRank` uses strict `<` comparison (matching Excel `PERCENTRANK.INC`), so ties count as "not less" and produce a lower percentile.

---

### VWAP (Volume-Weighted Average Price)

```python
# Daily session VWAP with ±2σ bands
vwap = VWAP(anchor='D', bands=True, num_std=2.0)

# Full history: [[timestamp, vwap, upper, lower, tp, volume], ...]
history = vwap.calculate(klines)

# Latest values only
v = vwap.calculate_single(klines)
# {
#   'vwap': 67890.12,     # session VWAP
#   'upper': 68100.50,    # VWAP + 2σ (when bands=True)
#   'lower': 67679.74,    # VWAP - 2σ
#   'tp': 67850.00,       # latest typical price (HLC/3)
#   'volume': 123.45,
#   'is_above': True,     # close >= vwap
#   'distance_pct': -0.06 # (close - vwap) / vwap * 100
# }

if v['is_above'] and abs(v['distance_pct']) < 0.1:
    print("Price hugging VWAP - indecision")
elif not v['is_above']:
    print("Price below VWAP - bearish bias")
```

**Parameters:**
- `anchor` (str): Session reset period.
  - `'D'` = daily (default) — resets at UTC midnight
  - `'W'` = weekly — resets at the ISO-week boundary
  - `'M'` = monthly — resets on the 1st of each month
  - `'all'` = single running cumulative (anchored to first candle)
- `bands` (bool): If `True`, compute ±`num_std`·σ bands around VWAP (default `False`).
- `num_std` (float): Number of standard deviations for the bands (default `2.0`).

**Returns:**
- `calculate()`: List of `[timestamp, vwap, upper, lower, tp, volume]` (upper/lower = 0 if bands disabled).
- `calculate_single()`: Dict with `vwap`, `upper`, `lower`, `tp`, `volume`, `is_above`, `distance_pct`.
- `get_session_vwap()`: Convenience helper that returns the VWAP for the session containing a given timestamp.

**Interpretation:**
- Price above VWAP → buyers in control (bullish intraday bias)
- Price below VWAP → sellers in control (bearish intraday bias)
- VWAP bands act as institutional support/resistance zones
- Cross back through VWAP = potential regime flip

**Notes:**
- All times are UTC. Most crypto exchange klines are aligned to UTC boundaries.

---

### ChaikinMoneyFlow (CMF)

```python
cmf = ChaikinMoneyFlow(period=20)

# Latest values
v = cmf.calculate_single(klines)
# {
#   'cmf': 0.12,         # in [-1, +1]; 0 if insufficient data
#   'mfm': 0.08,         # latest money-flow multiplier in [-1, +1]
#   'mfv': 9.6,          # latest money-flow volume (mfm * volume)
#   'volume': 120.0,
#   'signal': 'buying'   # 'strong_buying' | 'buying' | 'neutral'
#                        # | 'selling' | 'strong_selling'
# }

if v['signal'] == 'strong_buying':
    print("Strong accumulation - bullish")
elif v['signal'] == 'strong_selling':
    print("Strong distribution - bearish")

# Detect divergence vs price
div = cmf.detect_divergence(klines, lookback=20)
# {'divergence': 'bullish' | 'bearish' | 'none',
#  'price_trend': 'up' | 'down' | 'none',
#  'cmf_trend':   'up' | 'down' | 'none'}
```

**Parameters:**
- `period` (int): Rolling window length for CMF (default `20`).

**Returns:**
- `calculate()`: List of `[timestamp, cmf, mfm, mfv, volume]`.
- `calculate_single()`: Dict with `cmf`, `mfm`, `mfv`, `volume`, `signal`.
- `detect_divergence()`: Dict describing price-vs-CMF divergence over the last `lookback` bars.

**Interpretation:**
- `CMF > 0.20` → strong accumulation (bullish)
- `CMF > 0.05` → buying pressure (bullish)
- `CMF ≈ 0` → neutral / balanced flow
- `CMF < -0.05` → selling pressure (bearish)
- `CMF < -0.20` → strong distribution (bearish)
- CMF diverging from price is one of the most reliable reversal warnings

**Formula:**
```
MFM  = ((Close - Low) - (High - Close)) / (High - Low)   # in [-1, +1]
MFV  = MFM * Volume
CMF  = Σ MFV (over `period` bars) / Σ Volume (over `period` bars)
```

---

### Keltner Channels

```python
kc = KeltnerChannels(period=20, atr_period=10, multiplier=2.0)

# Latest values
v = kc.calculate_single(klines)
# {'upper': 45100, 'middle': 44900, 'lower': 44700, 'atr': 100}

# Breakout detection (requires klines_prev to confirm the move just happened)
b = kc.is_breakout(klines, klines_prev=klines[:-1])
# {'breakout': 'up' | 'down' | 'none', 'close': ..., 'upper': ..., 'lower': ...}
```

**Parameters:**
- `period` (int): EMA period for the middle line (default `20`).
- `atr_period` (int): Period for the ATR used in band width (default `10`).
- `multiplier` (float): ATR multiplier for band width (default `2.0`).

**Returns:**
- `calculate()`: List of `[timestamp, upper, middle, lower, atr]`.
- `calculate_single()`: Dict with `upper`, `middle`, `lower`, `atr` (all `0` if insufficient data).
- `is_breakout()`: Dict with `breakout`, `close`, `upper`, `lower`.

**Interpretation:**
- Keltner Channels are smoother than Bollinger Bands and resist wicks/outliers
- Best paired with Bollinger Bands — when BB is inside KC, volatility is compressed
- Breakouts above/below KC bands suggest a directional move is underway

---

### Squeeze (TTM-style volatility squeeze)

```python
sq = Squeeze(bb_period=20, bb_std=2.0, kc_period=20, kc_atr_period=10, kc_multiplier=2.0)

# Latest state
v = sq.calculate_single(klines)
# {
#   'squeeze_on': False,         # BB currently inside KC
#   'just_fired': False,         # squeeze just turned ON this bar
#   'just_released': True,       # squeeze just turned OFF this bar (vol expanding)
#   'momentum': 12.5,            # close - close_n (TTM histogram proxy)
#   'direction': 'bullish',      # 'bullish' | 'bearish' | 'neutral'
#   'bb': {'upper': ..., 'middle': ..., 'lower': ...},
#   'kc': {'upper': ..., 'middle': ..., 'lower': ...}
# }

# How many bars the squeeze has been running
bars = sq.squeeze_bars_count(klines)  # 0 if latest bar is not in squeeze

if v['just_fired']:
    print("Squeeze starting — prepare for breakout")
elif v['just_released'] and v['direction'] == 'bullish':
    print("Squeeze released to the upside — momentum breakout")
```

**Parameters:**
- `bb_period` (int): Bollinger Bands SMA period (default `20`).
- `bb_std` (float): Bollinger Bands standard-deviation multiplier (default `2.0`).
- `kc_period` (int): Keltner EMA period (default `20`).
- `kc_atr_period` (int): Keltner ATR period (default `10`).
- `kc_multiplier` (float): Keltner ATR multiplier (default `2.0`).
- `momentum_period` (int): Lookback for the momentum oscillator (default `20`).

**Returns:**
- `calculate()`: List of `[timestamp, squeeze_on, momentum, direction, bb_upper, bb_middle, bb_lower, kc_upper, kc_middle, kc_lower]`.
- `calculate_single()`: Dict with `squeeze_on`, `just_fired`, `just_released`, `momentum`, `direction`, `bb`, `kc`.
- `squeeze_bars_count()`: Int — number of consecutive bars the squeeze has been ON at the end.

**Interpretation:**
- `squeeze_on` (BB inside KC) → low volatility, building energy, expect a breakout
- `just_fired` → squeeze just started, watch for direction confirmation
- `just_released` + `direction` → volatility expansion has begun; trade in that direction
- Long-running squeezes (many bars) tend to produce larger breakouts

---

### StochasticRSI

```python
srsi = StochasticRSI(rsi_period=14, stoch_period=14, smooth_k=3, d_period=3)

# Latest values
v = srsi.calculate_single(klines)
# {
#   'k': 92.5,           # %K in [0, 100]
#   'd': 85.3,           # %D signal line
#   'rsi': 71.2,         # underlying RSI at the same bar
#   'signal': 'overbought',    # 'overbought' | 'oversold' | 'neutral'
#   'cross': 'bearish_cross'   # 'bullish_cross' | 'bearish_cross' | 'none'
# }

# Divergence detection
div = srsi.detect_divergence(klines, lookback=20)
# {'divergence': 'bullish' | 'bearish' | 'none',
#  'price_trend': 'up' | 'down' | 'none',
#  'k_trend': 'up' | 'down' | 'none'}
```

**Parameters:**
- `rsi_period` (int): RSI lookback (default `14`).
- `stoch_period` (int): Stochastic lookback over the RSI series (default `14`).
- `smooth_k` (int): SMA smoothing applied to raw %K (default `3`).
- `d_period` (int): SMA period for %D (default `3`).

**Returns:**
- `calculate()`: List of `[timestamp, k, d, rsi]`.
- `calculate_single()`: Dict with `k`, `d`, `rsi`, `signal`, `cross`.
- `detect_divergence()`: Dict describing price-vs-StochRSI divergence.

**Interpretation:**
- `%K > 80` → overbought
- `%K < 20` → oversold
- `%K crosses above %D` → bullish trigger
- `%K crosses below %D` → bearish trigger
- StochRSI oscillates 0–100 much faster than RSI; use it for timing, not regime
- Combine with RSI/trend filter to avoid taking every extreme reading

---

### Microprice

```python
mp = Microprice(depth_levels=5)

# IMPORTANT: use get_orderbook_normalize() — not raw get_orderbook()
orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=20)
v = mp.calculate(orderbook)
# {
#   'microprice':       67891.24,   # size-weighted fair value
#   'mid':              67891.00,   # simple mid
#   'displacement_bps': 0.04,       # microprice vs mid (basis points)
#   'imbalance_ratio': -0.18,       # (bid_size - ask_size) / total, in [-1, +1]
#   'best_bid':         67890.50,
#   'best_ask':         67891.50,
#   'bid_size':         5.0,
#   'ask_size':         7.2,
#   'depth_microprice': 67891.31,   # N-level weighted variant
#   'spread':           1.0,
#   'spread_bps':       0.15
# }

# Translate displacement into a directional signal
s = mp.fair_value_signal(orderbook, displacement_threshold_bps=1.0)
# {'signal': 'buy' | 'sell' | 'neutral',
#  'displacement_bps': ..., 'imbalance_ratio': ...}
```

**Parameters:**
- `depth_levels` (int): Number of orderbook levels used for the depth-weighted microprice (default `5`). The single-level microprice always uses top of book.

**Returns:**
- `calculate()`: Dict with `microprice`, `mid`, `displacement_bps`, `imbalance_ratio`, `best_bid`, `best_ask`, `bid_size`, `ask_size`, `depth_microprice`, `spread`, `spread_bps`.
- `calculate_single()`: Alias for `calculate()`.
- `fair_value_signal()`: Dict with `signal`, `displacement_bps`, `imbalance_ratio`.

**Interpretation:**
- Microprice is pulled toward the side with **less opposing liquidity**:
  - Thick bids, thin asks → microprice moves up toward ask (`microprice > mid`)
  - Thick asks, thin bids → microprice moves down toward bid (`microprice < mid`)
- `displacement_bps` quantifies the imbalance in basis points
- `imbalance_ratio` in `[-1, +1]` shows top-of-book pressure at a glance
- `depth_microprice` is more robust on noisy books but slower to react

**Formula (single-level):**
```
Microprice = (best_bid * ask_size + best_ask * bid_size) / (bid_size + ask_size)
```

---

### Donchian Channels

```python
dc = DonchianChannels(period=20)

# Latest values + position info
v = dc.calculate_single(klines)
# {
#   'upper': 45500, 'middle': 44800, 'lower': 44100,
#   'width_pct': 3.11,                          # (upper - lower) / middle * 100
#   'is_breakout_up':   True,                   # current state: close > upper
#   'is_breakout_down': False,                  # current state: close < lower
#   'position_pct':     78.6                    # 0=lower, 100=upper, 50=middle
# }

# State-change breakout detection (returns 'up' if close just crossed ABOVE
# the previous bar's upper band; 'down' for the opposite cross)
b = dc.is_breakout(klines)
# {'breakout': 'up' | 'down' | 'none', 'close': ..., 'upper': ..., 'lower': ...}
# Note: is_breakout requires at least period + 1 bars and compares the
# CURRENT close to the PRIOR bar's upper/lower band (not the current one,
# which always contains the current bar's high/low).

if v['is_breakout_up']:
    print("Currently above upper band — bullish regime")
elif b['breakout'] == 'up':
    print("Just broke out upward — Turtle long entry")
elif v['width_pct'] < 1.0:
    print("Channel compressing — breakout imminent")
```

**Parameters:**
- `period` (int): Lookback in bars (default `20`).

**Returns:**
- `calculate()`: List of `[timestamp, upper, middle, lower]`.
- `calculate_single()`: Dict with `upper`, `middle`, `lower`, `width_pct`, `is_breakout_up`, `is_breakout_down`, `position_pct`.
- `is_breakout()`: Dict with `breakout`, `close`, `upper`, `lower`. Requires at least `period + 1` bars.

**Interpretation:**
- `is_breakout_up` (current state) / `is_breakout_down` — is the close currently above/below the channel?
- `is_breakout()` (state change) — did the close just cross above/below the PREVIOUS bar's band?
- `width_pct` < ~1% = compressed channel, breakout likely
- `position_pct` lets you dial position sizing by channel location

---

### Hull Moving Average

```python
hma = HullMovingAverage(period=20)

v = hma.calculate_single(klines)
# {
#   'hma':      67920.5,   # the Hull value (low-lag MA)
#   'raw_hma':  67980.1,   # 2*WMA(n/2) - WMA(n) before final smoothing
#   'wma_half': 67880.2,   # latest WMA(n/2)
#   'wma_full': 67840.1    # latest WMA(n)
# }

if hma.is_above(klines):
    print("Price above HMA — trend up")
```

**Parameters:**
- `period` (int): Lookback for the full WMA (default `20`). Should be even; the implementation adapts for odd n. **Must be ≥ 4** — the canonical Hull formula requires `sqrt(period) ≥ 2` to retain its smoothing; smaller periods raise `ValueError`.

**Returns:**
- `calculate()`: List of `[timestamp, hma, raw_hma, wma_half, wma_full]`.
- `calculate_single()`: Dict with `hma`, `raw_hma`, `wma_half`, `wma_full`.
- `is_above()`: bool — convenience: `close > hma` on the latest bar.

**Formula:**
```
HMA(n) = WMA( 2 * WMA(n/2) − WMA(n),  sqrt(n) )
```

**Interpretation:**
- HMA turns before EMA on the same period — significantly less lag
- Good as a fast trend filter; combine with slower MA for confirmation
- A standalone `WMA(period)` class is also exported for callers who need it

---

### Aroon

```python
aroon = Aroon(period=25)

v = aroon.calculate_single(klines)
# {
#   'aroon_up': 96.0, 'aroon_down': 12.0, 'oscillator': 84.0,
#   'bars_since_high': 1, 'bars_since_low': 22,
#   'signal': 'strong_uptrend'
# }

# Most recent Up/Down crossover
xc = aroon.crossover_signal(klines)
# {'signal': 'bullish_cross' | 'bearish_cross' | 'none', 'bars_ago': N}
```

**Parameters:**
- `period` (int): Lookback in bars (default `25`).

**Returns:**
- `calculate()`: List of `[timestamp, aroon_up, aroon_down, oscillator, bars_since_high, bars_since_low]`.
- `calculate_single()`: Dict with all of the above plus `signal`.
- `crossover_signal()`: Dict with `signal` and `bars_ago`.

**Interpretation:**
- `Aroon Up` near 100 → fresh new highs → strong uptrend
- `Aroon Down` near 100 → fresh new lows → strong downtrend
- Both near 0 → no new extremes → consolidation
- `oscillator > 0` → up bias; `< 0` → down bias
- Up/Down crossover is the canonical entry trigger

---

### TRIX

```python
trix = TRIX(period=15, signal_period=9)

v = trix.calculate_single(klines)
# {
#   'trix': 12.5,             # basis-point-style ROC of triple-smoothed close
#   'signal': 8.3,            # EMA of TRIX
#   'histogram': 4.2,         # trix - signal
#   'ema3': 67891.0,          # the underlying triple-smoothed price level
#   'cross': 'bullish_cross'  # 'bullish_cross' | 'bearish_cross' | 'none'
# }

# Divergence vs price
div = trix.detect_divergence(klines, lookback=30)
# {'divergence': 'bullish' | 'bearish' | 'none',
#  'price_trend': 'up' | 'down' | 'none',
#  'trix_trend':  'up' | 'down' | 'none'}
```

**Parameters:**
- `period` (int): EMA period for the triple smoothing (default `15`).
- `signal_period` (int): EMA period for the signal line (default `9`).

**Returns:**
- `calculate()`: List of `[timestamp, trix, signal, histogram, ema3]`.
- `calculate_single()`: Dict with `trix`, `signal`, `histogram`, `ema3`, `cross`.
- `detect_divergence()`: Dict describing price-vs-TRIX divergence.

**Formula:**
```
EMA1 = EMA(close, n)
EMA2 = EMA(EMA1, n)
EMA3 = EMA(EMA2, n)
TRIX = (EMA3_t − EMA3_{t−1}) / EMA3_{t−1} × 10000   # basis-point style
```

**Interpretation:**
- TRIX crosses zero = trend change
- TRIX vs signal crossover = entry/exit trigger
- TRIX divergences with price are among the most reliable reversal warnings
- Output is in basis-point units; ~25 = the smoothed series is rising at 0.25%/bar

---

### LiquidityRatio

```python
orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
lr = LiquidityRatio(depth=20, band_pct=0.5)

v = lr.calculate(orderbook)
# {
#   'top_ratio':       1.35,    # bid_size / ask_size at top N levels (>1 = bid-heavy)
#   'band_ratio':      2.10,    # bid_size / ask_size within ±0.5% of mid
#   'bid_volume':      1234.5,
#   'ask_volume':      914.2,
#   'bid_volume_band': 5678.9,
#   'ask_volume_band': 2704.7,
#   'band_pct':        0.5,
#   'depth':           20,
#   'mid':             100.05
# }

# Classify book pressure
p = lr.pressure_label(orderbook, threshold=1.5)
# {'pressure': 'bid_heavy' | 'ask_heavy' | 'neutral',
#  'top_ratio': ..., 'band_ratio': ...}
```

**Parameters:**
- `depth` (int): Top-N levels for `top_ratio` (default `20`).
- `band_pct` (float): ±% band around mid for `band_ratio` (default `0.5`).

**Returns:**
- `calculate()`: Dict with `top_ratio`, `band_ratio`, `bid_volume`, `ask_volume`, `bid_volume_band`, `ask_volume_band`, `band_pct`, `depth`, `mid`.
- `calculate_single()`: Alias for `calculate()`.
- `pressure_label()`: Dict with `pressure`, `top_ratio`, `band_ratio`.

**Interpretation:**
- `top_ratio > 1` (above threshold) = bid-heavy book = buy pressure
- `top_ratio < 1/threshold` = ask-heavy book = sell pressure
- `band_ratio` is more robust on thin books where top levels can be misleading
- Watch for sudden `band_ratio` divergence from `top_ratio` — quotes parked deep but nothing at touch

**Edge cases:**
- When one side of the book is empty (e.g., bids present, asks at zero quantity), `top_ratio` and `band_ratio` return a large finite sentinel (1e9) instead of `inf`. This keeps the result JSON-serialisable for Redis caching and downstream consumers. Compare with `math.isfinite()` if you need to detect this case.

---

### DepthWalls (large passive orders / liquidity clusters)

```python
orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
dw = DepthWalls(wall_multiplier=5.0, depth=50)

v = dw.calculate(orderbook)
# {
#   'mid':              67891.00,
#   'wall_multiplier':  5.0,
#   'bid_walls':        [{price, size, distance_from_mid_pct, multiple_of_median}, ...],
#   'ask_walls':        [...],                       # sorted largest-first
#   'largest_bid_wall': {...} or None,
#   'largest_ask_wall': {...} or None,
#   'total_bid_wall_size': 1234.5,
#   'total_ask_wall_size': 876.2,
#   'wall_imbalance':    0.17,                       # (bid - ask) / total in [-1, +1]
#   'pressure':         'support_heavy'|'resistance_heavy'|'balanced',
# }
```

**Parameters:**
- `wall_multiplier` (float): a level is a wall when its size is at least this multiple of the side's median size (default `5.0`). Higher = stricter, fewer walls.
- `depth` (int): top-N levels per side to scan (default `50`).
- `min_levels` (int): minimum well-formed levels required before wall detection runs (default `3`); avoids single-outlier false positives on thin books.

**Returns:**
- `calculate()` / `calculate_single()`: dict with `mid`, `wall_multiplier`, `bid_walls`, `ask_walls`, `largest_bid_wall`, `largest_ask_wall`, `total_bid_wall_size`, `total_ask_wall_size`, `wall_imbalance`, `pressure`.

**Interpretation:**
- Bid walls (large bids below mid) = support. Ask walls (large asks above mid) = resistance.
- `distance_from_mid_pct` is signed — negative for bids below mid, positive for asks above mid.
- `wall_imbalance > 0.1` ⇒ `support_heavy`; `< -0.1` ⇒ `resistance_heavy`; otherwise `balanced`.
- Price tends to gravitate toward large passive liquidity pools — expect a bounce off walls, especially into reversals.

**Formula:**
A level qualifies as a wall when `size >= wall_multiplier × median(side_sizes)`. The median auto-adapts per asset so no magic absolute threshold is required.

---

### OrderBookRefreshRate (cancellation velocity / spoofing detection)

```python
# Stream of orderbook snapshots: each is {'timestamp': ms, 'orderbook': {...}}
snapshots = [
    {'timestamp': 1719000000000, 'orderbook': exchange.get_orderbook_normalize('BTCUSDT', limit=20)},
    {'timestamp': 1719000001000, 'orderbook': exchange.get_orderbook_normalize('BTCUSDT', limit=20)},
    # ... at least 2 snapshots required to compute velocity
]

obr = OrderBookRefreshRate(depth=10, flash_window_ms=2000)
r = obr.calculate(snapshots)
# {
#   'window_ms':          5000,                # last_ts - first_ts
#   'snapshot_count':     6,
#   'bid_add_rate':       1234.5,              # base size added per second
#   'bid_cancel_rate':    1180.2,              # base size cancelled per second
#   'ask_add_rate':       980.1,
#   'ask_cancel_rate':    1015.7,
#   'net_change_rate':    (bid_add + ask_add - bid_cancel - ask_cancel) / window_s,
#   'churn_ratio':        0.49,                # cancels / (adds + cancels) in [0, 1]
#   'spoof_score':        0.62,                # 0..1, weighted(0.5) churn + 0.5 worst-flash
#   'flash_levels': [
#     {'side': 'bid', 'price': 67890.5, 'appearances': 3, 'flashes': 2,
#      'avg_lifetime_ms': 850, 'flash_ratio': 0.67},
#     ...
#   ],
# }
```

**Parameters:**
- `depth` (int): top-N levels per side to track (default `10`).
- `flash_window_ms` (int): an order counts as "flashing" if its non-zero lifetime (or its spike-to-dump window) is ≤ this many ms (default `2000`).

**Returns:**
- `calculate(snapshots)`: dict with rates, churn ratio, spoof score, and a per-level `flash_levels` list sorted by `flash_ratio` (most suspicious first).

**Interpretation:**
- `churn_ratio` near 1 = most deltas are cancellations → unstable book.
- `spoof_score` near 1 = both heavy churn AND a level that flashed recently — classic spoof signature.
- `flash_levels[i]['flash_ratio']` close to 1 = that price repeatedly appeared/disappeared or spiked/dumped inside `flash_window_ms`.
- A persistent order (steady size across snapshots) is real liquidity; treat flash levels as **untrustworthy** support/resistance.

**Spoof patterns detected:**
1. **Appear/disappear** — order at price 0 → large → 0 within the window.
2. **Spike/dump** — order at price small → large → small within the window (the most common real-world spoof: never zero, just grows huge then collapses).

---

### FootprintChart (volume-at-price per candle)

```python
klines = exchange.get_kline_normalize('BTCUSDT', '5m', limit=100)
trades = exchange.get_market_trades_normalize('BTCUSDT', limit=5000)

fp = FootprintChart(levels=10)
candles = fp.calculate(klines, trades)
# Each candle:
# {
#   'timestamp': 1719000000000,
#   'open': ..., 'high': ..., 'low': ..., 'close': ...,
#   'levels': [
#     [price, buy_vol, sell_vol, delta, total, imbalance],   # per bucket
#     ...
#   ],                                                       # len = `levels`
#   'total_buy': 12.5,
#   'total_sell': 7.3,
#   'total_delta': 5.2,                                      # buy - sell
#   'max_imbalance_level': [price, imbalance, 'buy'|'sell', delta, total] or None,
# }
```

**Parameters:**
- `levels` (int): number of price buckets per candle (default `10`). Higher = finer granularity but sparser buckets.

**Returns:**
- `calculate(klines, trades)`: list of dicts (one per candle, in input order). Empty candles still appear with all-zero levels.
- `calculate_for_candle(candle, trades, open_ts, close_ts)`: convenience helper for one candle with an explicit time window (e.g. for a live bar where the close isn't known).

**Interpretation:**
- `delta = buy_vol - sell_vol` per level; `imbalance` is `delta / total` in `[-1, +1]`.
- `max_imbalance_level` flags the bucket with the strongest buy or sell imbalance — typically the entry/exit level for scalpers.
- Heavy buy delta at support = institutional accumulation (long zone).
- Heavy sell delta at resistance = institutional distribution (short zone).
- For an exact footprint on a *live* (still-forming) candle, use `calculate_for_candle` with your known `[open_ts, close_ts)` window instead of `calculate`.

---

## Full Examples

- [indicators_example.py](../../examples/basic/indicators_example.py) - Basic indicators (EMA, MACD, BB, RSI)
- [advanced_indicators_example.py](../../examples/basic/advanced_indicators_example.py) - Advanced indicators (SMA, ATR, Stochastic, ADX, Pivot Points, Fibonacci)
- See the **Multi-Indicator Confluence** recipe above for a 5-indicator confluence strategy (RSI + MACD + Supertrend + MFI + VortexIndicator).

## Recent Changes (Behavior Notes)

These notes describe behavior changes made after a code-review pass. They
matter for callers who were relying on the prior (buggy) behavior.

### DonchianChannels — `is_breakout` now actually fires (FIXED)

**Before:** `is_breakout` compared the current close to the **current** bar's
upper/lower band. Since the channel window always includes the current bar,
`close ≤ upper` and `close ≥ lower` were always true — the function was
unreachable for `'up'` and `'down'` and always returned `'none'`.

**After:** `is_breakout` compares the current close to the **previous bar's**
upper/lower band, and requires the previous close to have been on the correct
side of that prior band. This is the state-change semantic users expect
("just broke out"). Requires at least `period + 1` bars of kline data.

If you maintain a rolling window externally, pass it via `klines_prev=...` to
avoid recomputing the channel — the implementation reuses it when provided.

```python
# Old: never fired (always 'none')
bo = DonchianChannels(period=20).is_breakout(klines)

# Now: fires on real breakouts
bo = DonchianChannels(period=20).is_breakout(klines)
assert bo['breakout'] in {'up', 'down', 'none'}  # actually varies
```

If you only need the current state (above/below channel — not the just-crossed
event), use `DonchianChannels(...).calculate_single(klines)['is_breakout_up']`.

### HullMovingAverage — raises on `period < 4`

The canonical Hull formula needs `sqrt(period) ≥ 2` to retain its smoothing.
Previously, periods 2 and 3 silently degenerated to no smoothing (the final
WMA step was `WMA(1) = latest raw value`). The constructor now raises
`ValueError` for `period < 4`.

```python
HullMovingAverage(period=2)   # ValueError: HullMovingAverage period must be >= 4
HullMovingAverage(period=20)  # OK
```

### LiquidityRatio — finite sentinel instead of `inf`

Previously, `_safe_ratio` returned `float('inf')` when one side of the book
was empty. That breaks JSON serialisation (Redis caching, log shipping, etc.)
and complicates downstream comparisons. The ratio now returns a large finite
sentinel (`1e9`). Use `math.isfinite(ratio)` to detect the sentinel case.

```python
import math
one_sided_book = {'bids': [[100.0, 5.0]], 'asks': [[100.1, 0.0]]}
v = LiquidityRatio().calculate(one_sided_book)
assert math.isfinite(v['top_ratio'])        # True
assert v['top_ratio'] > 1e6                  # sentinel
import json; json.dumps(v)                   # works
```

### TRIX — canonical EMA-of-EMA-of-EMA seed chain (FIXED)

TRIX chains three EMAs: `ema2 = EMA(ema1, n)`, `ema3 = EMA(ema2, n)`. The
prior implementation passed `ema1` (with Nones for the warmup region) into
the second EMA, replacing Nones with `0.0`. That contaminated the SMA seed:
for `n = 15`, `ema2`'s seed became `ema1[14]/15` instead of the correct
`SMA(ema1[14..28])`. The result was a 15× underestimate of the seed that
propagated into every subsequent TRIX value.

The fix: `_ema_from_valid` strips the warmup Nones from the input series,
computes the EMA on the clean tail, then maps the result back to the
full-length index space. ema2/ema3 seeds now match the canonical definition
to 1e-6 on hand-computed test data.

If you were validating TRIX values against an external reference, the
corrected values will differ from the prior (buggy) ones by a small,
smoothly decaying amount. Re-run any backtest validation.

### StochasticRSI cross detection

`cross` is `'bullish_cross'` when %K crosses above %D from below on the
latest bar, `'bearish_cross'` for the opposite, `'none'` otherwise. Crossover
is detected against the immediately previous bar — back-to-back bars are
required for a cross to be reported.

---

## Notes

- All indicators return safe default values (0 or empty list/dict) if insufficient data
- Indicators are stateless — create once and reuse with different kline data
- No external dependencies required (numpy, pandas, ta-lib) — pure Python implementation
- Optimized for nexrade's kline format but can work with any similar data structure
- Timestamps are preserved from input klines for easy alignment across indicators
- For production use, always verify indicator values before making trading decisions

## Testing

A comprehensive smoke test covers all 57 indicators in `nexrade.indicators`:

```bash
python c:/tmp/smoke_test_all_indicators.py
```

Expected output: `RESULTS: 57/57 passed, 0 failed`.

The script verifies:
- Each indicator imports cleanly from the package `__init__`
- Basic invocation returns the documented output shape
- Hand-computed value matches for SMA, WMA, BB, Microprice, Donchian, LiquidityRatio
- Empty-input safe defaults (0 / False / 'none' / `{}` / `[]` as appropriate)
- Post-fix invariants:
  - `DonchianChannels.is_breakout` fires on synthetic breakout
  - `LiquidityRatio` returns finite sentinel (not `inf`) on one-sided books
  - `HullMovingAverage` raises on `period < 4`
  - `TRIX` matches canonical (uncontaminated) hand-computed values
