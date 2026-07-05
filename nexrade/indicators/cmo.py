"""
CMO (Chande Momentum Oscillator) indicator
"""


class CMO:
    """
    Calculate Chande Momentum Oscillator - momentum indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        cmo = CMO(period=14)
        values = cmo.calculate(klines)
        # values = [timestamp, cmo_value]
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for CMO calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate CMO from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, cmo_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        closes = [float(k[4]) for k in klines]
        result = []

        for i in range(self.period, len(closes)):
            # Calculate gains and losses for the period
            gains = 0
            losses = 0

            for j in range(i - self.period + 1, i + 1):
                change = closes[j] - closes[j - 1]
                if change > 0:
                    gains += change
                elif change < 0:
                    losses += abs(change)

            # Calculate CMO
            if gains + losses == 0:
                cmo_value = 0
            else:
                cmo_value = 100 * ((gains - losses) / (gains + losses))

            result.append([klines[i][0], cmo_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest CMO value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
