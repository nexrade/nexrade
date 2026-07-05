"""
Williams %R indicator
"""


class WilliamsR:
    """
    Calculate Williams %R - momentum indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        wr = WilliamsR(period=14)
        values = wr.calculate(klines)
        # values = [timestamp, williams_r_value]
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for Williams %R calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate Williams %R from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, williams_r_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        result = []

        for i in range(self.period - 1, len(closes)):
            # Get highest high and lowest low in period
            period_high = max(highs[i - self.period + 1:i + 1])
            period_low = min(lows[i - self.period + 1:i + 1])
            current_close = closes[i]

            # Calculate Williams %R
            if period_high == period_low:
                wr_value = -50  # Neutral when no range
            else:
                wr_value = ((period_high - current_close) / (period_high - period_low)) * -100

            result.append([klines[i][0], wr_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Williams %R value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
