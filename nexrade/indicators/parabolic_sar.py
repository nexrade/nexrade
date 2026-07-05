"""
Parabolic SAR (Stop and Reverse) indicator
"""


class ParabolicSAR:
    """
    Calculate Parabolic SAR - trend-following indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        psar = ParabolicSAR(start=0.02, increment=0.02, maximum=0.2)
        values = psar.calculate(klines)
        # values = [timestamp, sar_value, is_uptrend]
    """

    def __init__(self, start=0.02, increment=0.02, maximum=0.2):
        """
        Args:
            start: Starting acceleration factor (default 0.02)
            increment: Acceleration factor increment (default 0.02)
            maximum: Maximum acceleration factor (default 0.2)
        """
        self.start = start
        self.increment = increment
        self.maximum = maximum

    def calculate(self, klines):
        """
        Calculate Parabolic SAR from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, sar_value, is_uptrend] or empty list if insufficient data
        """
        if not klines or len(klines) < 2:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]

        result = []

        # Initialize with first two candles
        is_uptrend = highs[1] > highs[0]
        sar = lows[0] if is_uptrend else highs[0]
        extreme_point = highs[0] if is_uptrend else lows[0]
        acceleration = self.start

        result.append([klines[0][0], sar, is_uptrend])

        for i in range(1, len(klines)):
            # Update SAR
            sar = sar + acceleration * (extreme_point - sar)

            # Check for trend reversal
            if is_uptrend:
                # Uptrend: SAR should be below price
                if sar > lows[i]:
                    # Reversal to downtrend
                    is_uptrend = False
                    sar = extreme_point  # Use previous extreme as new SAR
                    extreme_point = lows[i]
                    acceleration = self.start
                else:
                    # Continue uptrend
                    if highs[i] > extreme_point:
                        extreme_point = highs[i]
                        acceleration = min(acceleration + self.increment, self.maximum)
            else:
                # Downtrend: SAR should be above price
                if sar < highs[i]:
                    # Reversal to uptrend
                    is_uptrend = True
                    sar = extreme_point  # Use previous extreme as new SAR
                    extreme_point = highs[i]
                    acceleration = self.start
                else:
                    # Continue downtrend
                    if lows[i] < extreme_point:
                        extreme_point = lows[i]
                        acceleration = min(acceleration + self.increment, self.maximum)

            result.append([klines[i][0], sar, is_uptrend])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Parabolic SAR value

        Returns:
            dict with keys: sar, is_uptrend (or sar=0, is_uptrend=True if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'sar': 0, 'is_uptrend': True}

        latest = result[-1]
        return {
            'sar': latest[1],
            'is_uptrend': latest[2]
        }
