"""
Example: Using technical indicators with nexrade

This example demonstrates how to use EMA, MACD, Bollinger Bands, and RSI indicators
with kline data from any exchange.
"""

import nexrade
from nexrade.indicators import EMA, MACD, BollingerBands, RSI


def main():
    # Initialize exchange (using Binance as example)
    binance = nexrade.Binance({
        'api_key': 'your_api_key',
        'api_secret': 'your_api_secret'
    })

    # Fetch kline data
    symbol = 'BTCUSDT'
    timeframe = '1h'
    limit = 100

    print(f"Fetching {limit} {timeframe} candles for {symbol}...\n")
    klines = binance.get_kline_normalize(symbol, timeframe, limit=limit)

    if not klines:
        print("Failed to fetch kline data")
        return

    print(f"Received {len(klines)} candles\n")
    print("=" * 60)

    # --- EMA Indicator ---
    print("\n📈 EMA (Exponential Moving Average)")
    print("-" * 60)

    ema_20 = EMA(period=20)
    ema_50 = EMA(period=50)

    latest_ema_20 = ema_20.calculate_single(klines)
    latest_ema_50 = ema_50.calculate_single(klines)

    print(f"EMA 20: {latest_ema_20:.2f}")
    print(f"EMA 50: {latest_ema_50:.2f}")

    if latest_ema_20 > latest_ema_50:
        print("✅ Bullish signal (EMA 20 > EMA 50)")
    else:
        print("❌ Bearish signal (EMA 20 < EMA 50)")

    # --- MACD Indicator ---
    print("\n📊 MACD (Moving Average Convergence Divergence)")
    print("-" * 60)

    macd = MACD(fast=12, slow=26, signal=9)
    macd_values = macd.calculate_single(klines)

    print(f"MACD Line:   {macd_values['macd']:.4f}")
    print(f"Signal Line: {macd_values['signal']:.4f}")
    print(f"Histogram:   {macd_values['histogram']:.4f}")

    if macd_values['histogram'] > 0:
        print("✅ Bullish signal (Histogram > 0)")
    else:
        print("❌ Bearish signal (Histogram < 0)")

    # --- Bollinger Bands ---
    print("\n📉 Bollinger Bands")
    print("-" * 60)

    bb = BollingerBands(period=20, std_dev=2)
    bb_values = bb.calculate_single(klines)

    current_price = float(klines[-1][4])
    print(f"Upper Band:  {bb_values['upper']:.2f}")
    print(f"Middle Band: {bb_values['middle']:.2f}")
    print(f"Lower Band:  {bb_values['lower']:.2f}")
    print(f"Current Price: {current_price:.2f}")

    band_width = ((bb_values['upper'] - bb_values['lower']) / bb_values['middle']) * 100
    print(f"Band Width: {band_width:.2f}%")

    if current_price > bb_values['upper']:
        print("⚠️  Price above upper band (overbought)")
    elif current_price < bb_values['lower']:
        print("✅ Price below lower band (oversold)")
    else:
        print("➡️  Price within bands (neutral)")

    # --- RSI Indicator ---
    print("\n🎯 RSI (Relative Strength Index)")
    print("-" * 60)

    rsi = RSI(period=14)
    rsi_value = rsi.calculate_single(klines)

    print(f"RSI (14): {rsi_value:.2f}")

    if rsi_value > 70:
        print("⚠️  Overbought (RSI > 70)")
    elif rsi_value < 30:
        print("✅ Oversold (RSI < 30)")
    else:
        print("➡️  Neutral (30 < RSI < 70)")

    # --- Combined Analysis ---
    print("\n" + "=" * 60)
    print("🔍 COMBINED ANALYSIS")
    print("=" * 60)

    bullish_signals = 0
    bearish_signals = 0

    if latest_ema_20 > latest_ema_50:
        bullish_signals += 1
    else:
        bearish_signals += 1

    if macd_values['histogram'] > 0:
        bullish_signals += 1
    else:
        bearish_signals += 1

    if rsi_value < 30:
        bullish_signals += 1
    elif rsi_value > 70:
        bearish_signals += 1

    if current_price < bb_values['lower']:
        bullish_signals += 1
    elif current_price > bb_values['upper']:
        bearish_signals += 1

    print(f"Bullish Signals: {bullish_signals}")
    print(f"Bearish Signals: {bearish_signals}")

    if bullish_signals > bearish_signals:
        print("\n✅ Overall: BULLISH")
    elif bearish_signals > bullish_signals:
        print("\n❌ Overall: BEARISH")
    else:
        print("\n➡️  Overall: NEUTRAL")

    # --- Full History Example ---
    print("\n" + "=" * 60)
    print("📜 FULL HISTORY (Last 5 values)")
    print("=" * 60)

    ema_history = ema_20.calculate(klines)[-5:]
    print("\nEMA 20 (last 5):")
    for ts, value in ema_history:
        print(f"  {ts}: {value:.2f}")

    macd_history = macd.calculate(klines)[-5:]
    print("\nMACD (last 5):")
    for item in macd_history:
        print(f"  {item[0]}: MACD={item[1]:.4f}, Signal={item[2]:.4f}, Hist={item[3]:.4f}")


if __name__ == '__main__':
    main()
