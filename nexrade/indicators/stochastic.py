"""
Stochastic Oscillator indicator
"""


class Stochastic:
    """
    Calculate Stochastic Oscillator - momentum indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        stoch = Stochastic(k_period=14, d_period=3)
        values = stoch.calculate(klines)
    """

    def __init__(self, k_period=14, d_period=3, smooth_k=3):
        """
        Args:
            k_period: Number of periods for %K calculation (default 14)
            d_period: Number of periods for %D (signal line) calculation (default 3)
            smooth_k: Smoothing period for %K (default 3, set to 1 for fast stochastic)
        """
        self.k_period = k_period
        self.d_period = d_period
        self.smooth_k = smooth_k

    def calculate(self, klines):
        """
        Calculate Stochastic from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, %K, %D] or empty list if insufficient data
        """
        if not klines or len(klines) < self.k_period + self.smooth_k + self.d_period - 2:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        # Calculate raw %K values
        raw_k = []
        for i in range(self.k_period - 1, len(closes)):
            period_high = max(highs[i - self.k_period + 1:i + 1])
            period_low = min(lows[i - self.k_period + 1:i + 1])
            current_close = closes[i]

            if period_high == period_low:
                k_value = 50  # Neutral when no range
            else:
                k_value = ((current_close - period_low) / (period_high - period_low)) * 100

            raw_k.append(k_value)

        # Smooth %K if smooth_k > 1
        if self.smooth_k > 1:
            smoothed_k = []
            for i in range(self.smooth_k - 1, len(raw_k)):
                smooth_val = sum(raw_k[i - self.smooth_k + 1:i + 1]) / self.smooth_k
                smoothed_k.append(smooth_val)
            k_values = smoothed_k
            k_offset = self.k_period + self.smooth_k - 2
        else:
            k_values = raw_k
            k_offset = self.k_period - 1

        # Calculate %D (SMA of %K)
        result = []
        for i in range(self.d_period - 1, len(k_values)):
            d_value = sum(k_values[i - self.d_period + 1:i + 1]) / self.d_period
            idx = k_offset + i
            result.append([klines[idx][0], k_values[i], d_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Stochastic values

        Returns:
            dict with keys: k, d (or both 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'k': 0, 'd': 0}

        latest = result[-1]
        return {
            'k': latest[1],
            'd': latest[2]
        }
