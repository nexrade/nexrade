"""
CCI (Commodity Channel Index) indicator
"""


class CCI:
    """
    Calculate Commodity Channel Index - momentum oscillator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        cci = CCI(period=20)
        values = cci.calculate(klines)
        # values = [timestamp, cci_value]
    """

    def __init__(self, period=20, constant=0.015):
        """
        Args:
            period: Number of periods for CCI calculation (default 20)
            constant: Scaling constant (default 0.015)
        """
        self.period = period
        self.constant = constant

    def calculate(self, klines):
        """
        Calculate CCI from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, cci_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        result = []

        for i in range(self.period - 1, len(klines)):
            # Get typical prices for the period
            typical_prices = []
            for j in range(i - self.period + 1, i + 1):
                high = float(klines[j][2])
                low = float(klines[j][3])
                close = float(klines[j][4])
                typical_price = (high + low + close) / 3
                typical_prices.append(typical_price)

            # Calculate SMA of typical price
            sma = sum(typical_prices) / self.period

            # Calculate mean deviation
            mean_deviation = sum(abs(tp - sma) for tp in typical_prices) / self.period

            # Calculate CCI
            if mean_deviation == 0:
                cci_value = 0
            else:
                current_tp = typical_prices[-1]
                cci_value = (current_tp - sma) / (self.constant * mean_deviation)

            result.append([klines[i][0], cci_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest CCI value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
