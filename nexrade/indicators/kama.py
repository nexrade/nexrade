"""
KAMA (Kaufman's Adaptive Moving Average) indicator
"""


class KAMA:
    """
    Calculate KAMA - adaptive moving average that adjusts to market volatility

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        kama = KAMA(period=10, fast=2, slow=30)
        values = kama.calculate(klines)
        # values = [timestamp, kama_value]
    """

    def __init__(self, period=10, fast=2, slow=30):
        """
        Args:
            period: Efficiency Ratio period (default 10)
            fast: Fast EMA constant (default 2)
            slow: Slow EMA constant (default 30)
        """
        self.period = period
        self.fast = fast
        self.slow = slow

    def calculate(self, klines):
        """
        Calculate KAMA from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, kama_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        closes = [float(k[4]) for k in klines]
        result = []

        # Calculate smoothing constants
        fastest = 2 / (self.fast + 1)
        slowest = 2 / (self.slow + 1)

        # Initialize KAMA with first close
        kama = closes[self.period]
        result.append([klines[self.period][0], kama])

        for i in range(self.period + 1, len(closes)):
            # Calculate change (direction)
            change = abs(closes[i] - closes[i - self.period])

            # Calculate volatility (sum of absolute price changes)
            volatility = sum(abs(closes[j] - closes[j - 1]) for j in range(i - self.period + 1, i + 1))

            # Calculate efficiency ratio
            if volatility == 0:
                efficiency_ratio = 0
            else:
                efficiency_ratio = change / volatility

            # Calculate smoothing constant
            smoothing = (efficiency_ratio * (fastest - slowest) + slowest) ** 2

            # Calculate KAMA
            kama = kama + smoothing * (closes[i] - kama)

            result.append([klines[i][0], kama])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest KAMA value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
