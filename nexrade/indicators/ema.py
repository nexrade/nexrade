"""
Exponential Moving Average (EMA) indicator
"""


class EMA:
    """
    Calculate Exponential Moving Average

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        ema = EMA(period=20)
        values = ema.calculate(klines)
    """

    def __init__(self, period=20):
        """
        Args:
            period: Number of periods for EMA calculation
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate EMA from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, ema_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        closes = [float(k[4]) for k in klines]
        multiplier = 2 / (self.period + 1)

        # Initialize with SMA
        sma = sum(closes[:self.period]) / self.period
        ema_values = [[klines[self.period - 1][0], sma]]

        # Calculate EMA
        for i in range(self.period, len(closes)):
            ema = (closes[i] - ema_values[-1][1]) * multiplier + ema_values[-1][1]
            ema_values.append([klines[i][0], ema])

        return ema_values

    def calculate_single(self, klines):
        """
        Calculate only the latest EMA value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
