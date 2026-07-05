"""
Pivot Points - calculate support and resistance levels
"""


class PivotPoints:
    """
    Calculate Pivot Points and support/resistance levels

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1D', limit=2)
        pivot = PivotPoints(method='standard')
        levels = pivot.calculate(klines)
    """

    def __init__(self, method='standard'):
        """
        Args:
            method: Calculation method - 'standard', 'fibonacci', 'woodie', 'camarilla', 'demark'
        """
        self.method = method.lower()

    def calculate(self, klines):
        """
        Calculate pivot points from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]
                   OR dict with 'data' key containing the list
                   Typically use previous period (yesterday for daily pivots)

        Returns:
            dict with pivot point and support/resistance levels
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

        if not klines or len(klines) < 1:
            return {}

        # Use the previous completed period (yesterday for daily pivots).
        # The last kline in a `limit=2` request is the in-progress current
        # bar — pivots must be derived from the CLOSED prior bar, otherwise
        # R/S levels change intra-day as the unfinished bar ticks.
        if len(klines) >= 2:
            candle = klines[-2]
        else:
            candle = klines[-1]
        high = float(candle[2])
        low = float(candle[3])
        close = float(candle[4])
        open_price = float(candle[1])

        if self.method == 'standard':
            return self._standard(high, low, close)
        elif self.method == 'fibonacci':
            return self._fibonacci(high, low, close)
        elif self.method == 'woodie':
            return self._woodie(high, low, close)
        elif self.method == 'camarilla':
            return self._camarilla(high, low, close)
        elif self.method == 'demark':
            return self._demark(high, low, close, open_price)
        else:
            return self._standard(high, low, close)

    def _standard(self, high, low, close):
        """Standard Pivot Points"""
        pivot = (high + low + close) / 3
        r1 = 2 * pivot - low
        r2 = pivot + (high - low)
        r3 = high + 2 * (pivot - low)
        s1 = 2 * pivot - high
        s2 = pivot - (high - low)
        s3 = low - 2 * (high - pivot)

        return {
            'pivot': pivot,
            'r1': r1, 'r2': r2, 'r3': r3,
            's1': s1, 's2': s2, 's3': s3
        }

    def _fibonacci(self, high, low, close):
        """Fibonacci Pivot Points"""
        pivot = (high + low + close) / 3
        range_hl = high - low

        r1 = pivot + 0.382 * range_hl
        r2 = pivot + 0.618 * range_hl
        r3 = pivot + 1.000 * range_hl
        s1 = pivot - 0.382 * range_hl
        s2 = pivot - 0.618 * range_hl
        s3 = pivot - 1.000 * range_hl

        return {
            'pivot': pivot,
            'r1': r1, 'r2': r2, 'r3': r3,
            's1': s1, 's2': s2, 's3': s3
        }

    def _woodie(self, high, low, close):
        """Woodie's Pivot Points"""
        pivot = (high + low + 2 * close) / 4
        r1 = 2 * pivot - low
        r2 = pivot + (high - low)
        r3 = high + 2 * (pivot - low)
        s1 = 2 * pivot - high
        s2 = pivot - (high - low)
        s3 = low - 2 * (high - pivot)

        return {
            'pivot': pivot,
            'r1': r1, 'r2': r2, 'r3': r3,
            's1': s1, 's2': s2, 's3': s3
        }

    def _camarilla(self, high, low, close):
        """Camarilla Pivot Points"""
        range_hl = high - low

        r1 = close + range_hl * 1.1 / 12
        r2 = close + range_hl * 1.1 / 6
        r3 = close + range_hl * 1.1 / 4
        r4 = close + range_hl * 1.1 / 2

        s1 = close - range_hl * 1.1 / 12
        s2 = close - range_hl * 1.1 / 6
        s3 = close - range_hl * 1.1 / 4
        s4 = close - range_hl * 1.1 / 2

        return {
            'pivot': close,
            'r1': r1, 'r2': r2, 'r3': r3, 'r4': r4,
            's1': s1, 's2': s2, 's3': s3, 's4': s4
        }

    def _demark(self, high, low, close, open_price):
        """DeMark Pivot Points"""
        if close < open_price:
            x = high + 2 * low + close
        elif close > open_price:
            x = 2 * high + low + close
        else:
            x = high + low + 2 * close

        pivot = x / 4
        r1 = x / 2 - low
        s1 = x / 2 - high

        return {
            'pivot': pivot,
            'r1': r1,
            's1': s1
        }

    def get_nearest_levels(self, klines, current_price):
        """
        Get the nearest support and resistance levels to current price

        Args:
            klines: Kline data
            current_price: Current market price

        Returns:
            dict with nearest_support and nearest_resistance
        """
        levels = self.calculate(klines)
        if not levels:
            return {'nearest_support': 0, 'nearest_resistance': 0}

        # Collect all support and resistance levels
        supports = [v for k, v in levels.items() if k.startswith('s')]
        resistances = [v for k, v in levels.items() if k.startswith('r')]

        # Find nearest support (below current price)
        valid_supports = [s for s in supports if s < current_price]
        nearest_support = max(valid_supports) if valid_supports else 0

        # Find nearest resistance (above current price)
        valid_resistances = [r for r in resistances if r > current_price]
        nearest_resistance = min(valid_resistances) if valid_resistances else 0

        return {
            'nearest_support': nearest_support,
            'nearest_resistance': nearest_resistance,
            'all_levels': levels
        }
