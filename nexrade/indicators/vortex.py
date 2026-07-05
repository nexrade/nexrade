"""
Vortex Indicator
"""


class VortexIndicator:
    """
    Calculate Vortex Indicator - trend strength and direction

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        vi = VortexIndicator(period=14)
        values = vi.calculate(klines)
        # values = [timestamp, vi_plus, vi_minus]
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for VI calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate Vortex Indicator from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, vi_plus, vi_minus] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        result = []

        for i in range(self.period, len(klines)):
            # Calculate vortex movements and true ranges for the period
            vm_plus = 0  # Vortex Movement Plus
            vm_minus = 0  # Vortex Movement Minus
            true_range_sum = 0

            for j in range(i - self.period + 1, i + 1):
                # Vortex movements
                vm_plus += abs(highs[j] - lows[j - 1])
                vm_minus += abs(lows[j] - highs[j - 1])

                # True Range
                high = highs[j]
                low = lows[j]
                prev_close = closes[j - 1]

                tr = max(
                    high - low,
                    abs(high - prev_close),
                    abs(low - prev_close)
                )
                true_range_sum += tr

            # Calculate VI+ and VI-
            if true_range_sum == 0:
                vi_plus = 1
                vi_minus = 1
            else:
                vi_plus = vm_plus / true_range_sum
                vi_minus = vm_minus / true_range_sum

            result.append([klines[i][0], vi_plus, vi_minus])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Vortex Indicator values

        Returns:
            dict with keys: vi_plus, vi_minus (or both 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'vi_plus': 0, 'vi_minus': 0}

        latest = result[-1]
        return {
            'vi_plus': latest[1],
            'vi_minus': latest[2]
        }
