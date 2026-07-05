"""
Example: Using advanced technical indicators

Demonstrates SMA, ATR, Stochastic, ADX, Pivot Points, and Fibonacci Retracement
"""

import nexrade
from nexrade.indicators import (
    SMA, ATR, Stochastic, ADX,
    PivotPoints, FibonacciRetracement
)


def main():
    # Initialize exchange
    binance = nexrade.Binance({
        'api_key': 'your_api_key',
        'api_secret': 'your_api_secret'
    })

    symbol = 'BTCUSDT'

    print("=" * 70)
    print(f"📊 ADVANCED TECHNICAL ANALYSIS - {symbol}")
    print("=" * 70)

    # Fetch data
    klines_1h = binance.get_kline_normalize(symbol, '1h', limit=100)
    klines_1d = binance.get_kline_normalize(symbol, '1D', limit=30)

    if not klines_1h or not klines_1d:
        print("Failed to fetch kline data")
        return

    current_price = float(klines_1h[-1][4])
    print(f"\n💰 Current Price: ${current_price:,.2f}\n")

    # --- SMA (Simple Moving Average) ---
    print("=" * 70)
    print("📈 SMA (Simple Moving Average)")
    print("-" * 70)

    sma_20 = SMA(period=20)
    sma_50 = SMA(period=50)
    sma_200 = SMA(period=200)

    sma20_val = sma_20.calculate_single(klines_1h)
    sma50_val = sma_50.calculate_single(klines_1h)
    sma200_val = sma_200.calculate_single(klines_1h) if len(klines_1h) >= 200 else 0

    print(f"SMA 20:  ${sma20_val:,.2f}")
    print(f"SMA 50:  ${sma50_val:,.2f}")
    if sma200_val > 0:
        print(f"SMA 200: ${sma200_val:,.2f}")

    if sma20_val > sma50_val:
        print("✅ Bullish (SMA 20 > SMA 50)")
    else:
        print("❌ Bearish (SMA 20 < SMA 50)")

    # --- ATR (Average True Range) ---
    print("\n" + "=" * 70)
    print("📊 ATR (Average True Range) - Volatility Measure")
    print("-" * 70)

    atr = ATR(period=14)
    atr_value = atr.calculate_single(klines_1h)
    atr_percent = (atr_value / current_price) * 100

    print(f"ATR (14): ${atr_value:,.2f}")
    print(f"ATR %:    {atr_percent:.2f}%")

    # Suggest stop loss based on ATR
    stop_loss_buy = current_price - (atr_value * 2)
    stop_loss_sell = current_price + (atr_value * 2)

    print(f"\n💡 Suggested Stop Loss:")
    print(f"   Long position:  ${stop_loss_buy:,.2f} (2x ATR below)")
    print(f"   Short position: ${stop_loss_sell:,.2f} (2x ATR above)")

    if atr_percent < 1:
        print("⚠️  Low volatility - range-bound market")
    elif atr_percent > 3:
        print("⚠️  High volatility - trending market")
    else:
        print("➡️  Normal volatility")

    # --- Stochastic Oscillator ---
    print("\n" + "=" * 70)
    print("🎯 Stochastic Oscillator")
    print("-" * 70)

    stoch = Stochastic(k_period=14, d_period=3, smooth_k=3)
    stoch_values = stoch.calculate_single(klines_1h)

    print(f"%K: {stoch_values['k']:.2f}")
    print(f"%D: {stoch_values['d']:.2f}")

    if stoch_values['k'] > 80 and stoch_values['d'] > 80:
        print("⚠️  Overbought (%K and %D > 80)")
    elif stoch_values['k'] < 20 and stoch_values['d'] < 20:
        print("✅ Oversold (%K and %D < 20)")
    else:
        print("➡️  Neutral")

    # Check for crossovers
    if stoch_values['k'] > stoch_values['d']:
        print("📈 Bullish signal (%K crossed above %D)")
    else:
        print("📉 Bearish signal (%K crossed below %D)")

    # --- ADX (Average Directional Index) ---
    print("\n" + "=" * 70)
    print("💪 ADX (Average Directional Index) - Trend Strength")
    print("-" * 70)

    adx = ADX(period=14)
    adx_values = adx.calculate_single(klines_1h)

    print(f"ADX:  {adx_values['adx']:.2f}")
    print(f"+DI:  {adx_values['plus_di']:.2f}")
    print(f"-DI:  {adx_values['minus_di']:.2f}")

    if adx_values['adx'] < 20:
        print("📊 Weak trend (ADX < 20) - avoid trend-following strategies")
    elif adx_values['adx'] < 25:
        print("📊 No clear trend (ADX < 25)")
    elif adx_values['adx'] < 50:
        print("✅ Strong trend (25 < ADX < 50) - trend-following recommended")
    else:
        print("🔥 Very strong trend (ADX > 50)")

    if adx_values['plus_di'] > adx_values['minus_di']:
        print("📈 Bullish trend (+DI > -DI)")
    else:
        print("📉 Bearish trend (-DI > +DI)")

    # --- Pivot Points ---
    print("\n" + "=" * 70)
    print("🎯 Pivot Points (Daily)")
    print("-" * 70)

    # Standard pivots
    pivot_std = PivotPoints(method='standard')
    levels_std = pivot_std.calculate(klines_1d)

    if not levels_std:
        print("❌ Unable to calculate pivot points (insufficient kline data)")
    else:
        nearest = pivot_std.get_nearest_levels(klines_1d, current_price)

        print("Standard Pivot Levels:")
        print(f"  R3: ${levels_std['r3']:,.2f}")
        print(f"  R2: ${levels_std['r2']:,.2f}")
        print(f"  R1: ${levels_std['r1']:,.2f}")
        print(f"  PP: ${levels_std['pivot']:,.2f}")
        print(f"  S1: ${levels_std['s1']:,.2f}")
        print(f"  S2: ${levels_std['s2']:,.2f}")
        print(f"  S3: ${levels_std['s3']:,.2f}")

        print(f"\n🎯 Nearest Levels:")
        print(f"  Support:    ${nearest['nearest_support']:,.2f}")
        print(f"  Resistance: ${nearest['nearest_resistance']:,.2f}")

        # Fibonacci pivots
        pivot_fib = PivotPoints(method='fibonacci')
        levels_fib = pivot_fib.calculate(klines_1d)

        print("\nFibonacci Pivot Levels:")
        print(f"  R3: ${levels_fib['r3']:,.2f}")
        print(f"  R2: ${levels_fib['r2']:,.2f}")
        print(f"  R1: ${levels_fib['r1']:,.2f}")
        print(f"  PP: ${levels_fib['pivot']:,.2f}")
        print(f"  S1: ${levels_fib['s1']:,.2f}")
        print(f"  S2: ${levels_fib['s2']:,.2f}")
        print(f"  S3: ${levels_fib['s3']:,.2f}")

    # --- Fibonacci Retracement ---
    print("\n" + "=" * 70)
    print("📐 Fibonacci Retracement")
    print("-" * 70)

    fib = FibonacciRetracement()
    fib_levels = fib.calculate(klines_1h, lookback=50)

    if fib_levels:
        print(f"Trend: {fib_levels['trend'].upper()}")
        print(f"Swing High: ${fib_levels['swing_high']:,.2f}")
        print(f"Swing Low:  ${fib_levels['swing_low']:,.2f}")
        print(f"Range:      ${fib_levels['range']:,.2f}")

        print("\nRetracement Levels:")
        for level_name, price in sorted(fib_levels['levels'].items(),
                                       key=lambda x: x[1], reverse=True):
            marker = "👉" if abs(price - current_price) < fib_levels['range'] * 0.05 else "  "
            print(f"  {marker} {level_name:5s}: ${price:,.2f}")

        # Get nearest fib level
        nearest_fib = fib.get_nearest_level(klines_1h, current_price, lookback=50)
        if nearest_fib.get('nearest_support'):
            print(f"\n🎯 Nearest Fib Support:    {nearest_fib['nearest_support']['level']} @ ${nearest_fib['nearest_support']['price']:,.2f}")
        if nearest_fib.get('nearest_resistance'):
            print(f"🎯 Nearest Fib Resistance: {nearest_fib['nearest_resistance']['level']} @ ${nearest_fib['nearest_resistance']['price']:,.2f}")

        # Extensions (profit targets)
        extensions = fib.calculate_extension(klines_1h, lookback=50)
        if extensions and 'extensions' in extensions:
            print("\nExtension Levels (Profit Targets):")
            for level_name, price in sorted(extensions['extensions'].items(),
                                           key=lambda x: float(x[0])):
                print(f"  {level_name}: ${price:,.2f}")

    # --- Combined Trading Signals ---
    print("\n" + "=" * 70)
    print("🔍 COMBINED TRADING ANALYSIS")
    print("=" * 70)

    signals = {
        'bullish': 0,
        'bearish': 0,
        'neutral': 0
    }

    # SMA trend
    if sma20_val > sma50_val:
        signals['bullish'] += 1
        print("✅ SMA: Bullish")
    else:
        signals['bearish'] += 1
        print("❌ SMA: Bearish")

    # Stochastic
    if stoch_values['k'] < 20:
        signals['bullish'] += 1
        print("✅ Stochastic: Oversold (potential buy)")
    elif stoch_values['k'] > 80:
        signals['bearish'] += 1
        print("❌ Stochastic: Overbought (potential sell)")
    else:
        signals['neutral'] += 1
        print("➡️  Stochastic: Neutral")

    # ADX trend
    if adx_values['adx'] > 25:
        if adx_values['plus_di'] > adx_values['minus_di']:
            signals['bullish'] += 1
            print("✅ ADX: Strong bullish trend")
        else:
            signals['bearish'] += 1
            print("❌ ADX: Strong bearish trend")
    else:
        signals['neutral'] += 1
        print("➡️  ADX: Weak trend")

    # Price vs Pivot
    if current_price > levels_std['pivot']:
        signals['bullish'] += 1
        print("✅ Pivot: Price above pivot point")
    else:
        signals['bearish'] += 1
        print("❌ Pivot: Price below pivot point")

    print(f"\n📊 Signal Summary:")
    print(f"   Bullish: {signals['bullish']}")
    print(f"   Bearish: {signals['bearish']}")
    print(f"   Neutral: {signals['neutral']}")

    if signals['bullish'] > signals['bearish'] + 1:
        print("\n✅ OVERALL: STRONG BUY")
    elif signals['bullish'] > signals['bearish']:
        print("\n✅ OVERALL: BUY")
    elif signals['bearish'] > signals['bullish'] + 1:
        print("\n❌ OVERALL: STRONG SELL")
    elif signals['bearish'] > signals['bullish']:
        print("\n❌ OVERALL: SELL")
    else:
        print("\n➡️  OVERALL: NEUTRAL / HOLD")

    print("\n" + "=" * 70)


if __name__ == '__main__':
    main()
