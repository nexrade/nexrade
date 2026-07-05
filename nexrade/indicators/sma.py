"""
Simple Moving Average (SMA) indicator
"""


class SMA:
    """
    Calculate Simple Moving Average

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        sma = SMA(period=20)
        values = sma.calculate(klines)
    """

    def __init__(self, period=20):
        """
        Args:
            period: Number of periods for SMA calculation
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate SMA from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, sma_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        closes = [float(k[4]) for k in klines]
        result = []

        for i in range(self.period - 1, len(closes)):
            period_data = closes[i - self.period + 1:i + 1]
            sma = sum(period_data) / self.period
            result.append([klines[i][0], sma])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest SMA value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
