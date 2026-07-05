"""
Simple Candlestick Chart Test
Static chart that shows immediately
"""

import nexrade.termplot as plt

print("Creating candlestick chart...")
print()

# Sample OHLC data - 15 candles
opens  = [100, 103, 102, 105, 108, 107, 110, 112, 111, 109, 108, 110, 112, 115, 114]
highs  = [104, 105, 106, 109, 111, 110, 113, 115, 113, 112, 111, 113, 116, 118, 117]
lows   = [ 99, 101, 100, 103, 106, 105, 108, 110, 109, 107, 106, 108, 110, 113, 112]
closes = [103, 102, 105, 108, 107, 110, 112, 111, 109, 108, 110, 112, 115, 114, 116]

# Create chart
plt.clf()

data = {
    "Open": opens,
    "High": highs,
    "Low": lows,
    "Close": closes
}

indices = list(range(len(opens)))

plt.candlestick(indices, data)
plt.title("BTC/USDT - Sample Candlestick Chart")
plt.xlabel("Time Period")
plt.ylabel("Price (USDT)")
plt.plotsize(100, 25)

# Build chart
canvas = plt.build()

print(f"Chart created: {len(canvas)} characters")
print(f"Number of candles: {len(indices)}")
print(f"Price range: ${min(lows)} - ${max(highs)}")
print()

# Display summary
print("Candle Data:")
print("-" * 70)
print(f"{'#':<4} {'Open':<8} {'High':<8} {'Low':<8} {'Close':<8} {'Type':<6}")
print("-" * 70)
for i in range(len(indices)):
    candle_type = "UP" if closes[i] >= opens[i] else "DOWN"
    print(f"{i:<4} {opens[i]:<8.2f} {highs[i]:<8.2f} {lows[i]:<8.2f} {closes[i]:<8.2f} {candle_type:<6}")

print()
print("="*80)
print("Attempting to display chart...")
print("="*80)
print()

# Try to show
try:
    plt.show()
    print()
    print("SUCCESS - Chart displayed!")
except UnicodeEncodeError:
    print("Note: Direct display not supported in this terminal.")
    print()
    print("The chart was generated successfully but cannot be displayed")
    print("in Windows Command Prompt due to encoding limitations.")
    print()
    print("To view the chart:")
    print("  1. Run this script in Windows Terminal (recommended)")
    print("  2. Run this script in WSL")
    print("  3. Or check the saved file below")

    # Save to file
    with open("candlestick_simple.txt", 'w', encoding='utf-8') as f:
        f.write(canvas)

    print()
    print("Chart saved to: candlestick_simple.txt")
    print("Open it with: Windows Terminal, VS Code, or Notepad++")
