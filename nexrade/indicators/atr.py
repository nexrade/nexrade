"""
ATR (Average True Range) indicator
"""


class ATR:
    """
    Calculate Average True Range - measures volatility

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        atr = ATR(period=14)
        values = atr.calculate(klines)
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for ATR calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate ATR from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, atr_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        true_ranges = []

        # Calculate True Range for each period
        for i in range(1, len(klines)):
            high = float(klines[i][2])
            low = float(klines[i][3])
            prev_close = float(klines[i - 1][4])

            # True Range = max of:
            # 1. Current High - Current Low
            # 2. abs(Current High - Previous Close)
            # 3. abs(Current Low - Previous Close)
            tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close)
            )
            true_ranges.append(tr)

        if len(true_ranges) < self.period:
            return []

        result = []

        # First ATR is simple average
        atr = sum(true_ranges[:self.period]) / self.period
        result.append([klines[self.period][0], atr])

        # Subsequent ATRs use smoothing: ATR = ((prior ATR * (period - 1)) + current TR) / period
        for i in range(self.period, len(true_ranges)):
            atr = ((atr * (self.period - 1)) + true_ranges[i]) / self.period
            result.append([klines[i + 1][0], atr])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest ATR value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
