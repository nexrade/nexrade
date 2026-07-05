"""
Fibonacci Retracement - identify potential reversal levels
"""


class FibonacciRetracement:
    """
    Calculate Fibonacci Retracement levels

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        fib = FibonacciRetracement()
        levels = fib.calculate(klines)
    """

    def __init__(self, levels=None):
        """
        Args:
            levels: Custom Fibonacci ratios (default: standard ratios)
        """
        if levels is None:
            self.levels = {
                '0.0': 0.0,
                '0.236': 0.236,
                '0.382': 0.382,
                '0.5': 0.5,
                '0.618': 0.618,
                '0.786': 0.786,
                '1.0': 1.0
            }
        else:
            self.levels = levels

    def calculate(self, klines, lookback=None):
        """
        Calculate Fibonacci retracement levels from recent high/low

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]
                   OR dict with 'data' key containing the list
            lookback: Number of candles to look back (default: all available)

        Returns:
            dict with trend, swing_high, swing_low, and fib levels
        """
        # Handle dict format (from get_kline_normalize)
        if isinstance(klines, dict):
            # Check if it's an error response
            if 'msg' in klines and 'data' not in klines:
                return {}
            if 'data' in klines:
                klines = klines['data']
            else:
                return {}

        if not klines or len(klines) < 2:
            return {}

        # Determine lookback period
        if lookback is None:
            lookback = len(klines)
        else:
            lookback = min(lookback, len(klines))

        recent_klines = klines[-lookback:]

        # Find swing high and swing low
        swing_high = max(float(k[2]) for k in recent_klines)
        swing_low = min(float(k[3]) for k in recent_klines)

        # Find timestamps
        high_time = next(k[0] for k in recent_klines if float(k[2]) == swing_high)
        low_time = next(k[0] for k in recent_klines if float(k[3]) == swing_low)

        # Determine trend direction
        trend = 'uptrend' if low_time < high_time else 'downtrend'

        # Calculate range
        range_price = swing_high - swing_low

        # Calculate Fibonacci levels
        fib_levels = {}
        if trend == 'uptrend':
            # For uptrend: retracement from high down to low
            for name, ratio in self.levels.items():
                fib_levels[name] = swing_high - (range_price * ratio)
        else:
            # For downtrend: retracement from low up to high
            for name, ratio in self.levels.items():
                fib_levels[name] = swing_low + (range_price * ratio)

        return {
            'trend': trend,
            'swing_high': swing_high,
            'swing_low': swing_low,
            'swing_high_time': high_time,
            'swing_low_time': low_time,
            'range': range_price,
            'levels': fib_levels
        }

    def calculate_extension(self, klines, lookback=None):
        """
        Calculate Fibonacci extension levels (for profit targets)

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]
            lookback: Number of candles to look back (default: all available)

        Returns:
            dict with extension levels
        """
        if not klines or len(klines) < 2:
            return {}

        # Get base retracement
        base = self.calculate(klines, lookback)
        if not base:
            return {}

        swing_high = base['swing_high']
        swing_low = base['swing_low']
        range_price = base['range']
        trend = base['trend']

        # Extension ratios
        extension_ratios = {
            '1.272': 1.272,
            '1.414': 1.414,
            '1.618': 1.618,
            '2.0': 2.0,
            '2.618': 2.618
        }

        extension_levels = {}
        if trend == 'uptrend':
            # Extensions above swing high
            for name, ratio in extension_ratios.items():
                extension_levels[name] = swing_high + (range_price * (ratio - 1))
        else:
            # Extensions below swing low
            for name, ratio in extension_ratios.items():
                extension_levels[name] = swing_low - (range_price * (ratio - 1))

        return {
            'trend': trend,
            'swing_high': swing_high,
            'swing_low': swing_low,
            'extensions': extension_levels
        }

    def get_nearest_level(self, klines, current_price, lookback=None):
        """
        Find the nearest Fibonacci level to current price

        Args:
            klines: Kline data
            current_price: Current market price
            lookback: Number of candles to look back

        Returns:
            dict with nearest level info
        """
        result = self.calculate(klines, lookback)
        if not result or 'levels' not in result:
            return {}

        levels = result['levels']

        # Find nearest level above and below
        above = {k: v for k, v in levels.items() if v > current_price}
        below = {k: v for k, v in levels.items() if v < current_price}

        nearest_above = min(above.items(), key=lambda x: x[1]) if above else (None, None)
        nearest_below = max(below.items(), key=lambda x: x[1]) if below else (None, None)

        return {
            'trend': result['trend'],
            'current_price': current_price,
            'nearest_support': {
                'level': nearest_below[0],
                'price': nearest_below[1]
            } if nearest_below[0] else None,
            'nearest_resistance': {
                'level': nearest_above[0],
                'price': nearest_above[1]
            } if nearest_above[0] else None,
            'all_levels': result['levels']
        }
