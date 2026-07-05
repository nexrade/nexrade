"""
Bollinger Bands indicator
"""

import numpy as np


class BollingerBands:
    """
    Calculate Bollinger Bands

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        bb = BollingerBands(period=20, std_dev=2)
        result = bb.calculate(klines)
        # result = [timestamp, upper_band, middle_band, lower_band]

    Implementation: rolling mean and rolling mean-of-squares (population
    variance) updated in O(1) per bar, giving an O(n) overall compute
    instead of the previous O(n * period) double-pass. The recurrence is:

        sum_{t+1} = sum_t + x_{t+period} - x_t
        sumsq_{t+1} = sumsq_t + x_{t+period}**2 - x_t**2
        mean  = sum / period
        var   = max(0, sumsq / period - mean**2)   # population variance
        std   = sqrt(var)
    """

    def __init__(self, period=20, std_dev=2):
        """
        Args:
            period: Number of periods for moving average (default 20)
            std_dev: Number of standard deviations (default 2)
        """
        self.period = period
        self.std_dev = std_dev

    def calculate(self, klines):
        """
        Calculate Bollinger Bands from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, upper_band, middle_band, lower_band] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        # Vectorise the close-price extraction — numpy float64 is roughly
        # 10x faster than per-element ``float(k[4])`` on Python lists.
        closes = np.fromiter(
            (float(k[4]) for k in klines),
            dtype=np.float64,
            count=len(klines),
        )
        p = self.period

        # Seed the rolling window with the first `period` bars.
        window_sum = float(closes[:p].sum())
        window_sumsq = float((closes[:p] * closes[:p]).sum())

        result = []
        for i in range(p - 1, len(closes)):
            if i > p - 1:
                # O(1) window update: add the entering bar, drop the leaving one.
                add = float(closes[i])
                rem = float(closes[i - p])
                window_sum += add - rem
                window_sumsq += add * add - rem * rem

            mean = window_sum / p
            # Population variance from the sum-of-squares identity. The
            # ``max(0, ...)`` guards against tiny negative values from
            # floating-point cancellation when the price is near-constant.
            var = max(0.0, window_sumsq / p - mean * mean)
            std = var ** 0.5

            upper = mean + self.std_dev * std
            lower = mean - self.std_dev * std
            result.append([klines[i][0], upper, mean, lower])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Bollinger Bands values

        Returns:
            dict with keys: upper, middle, lower (or all 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'upper': 0, 'middle': 0, 'lower': 0}

        latest = result[-1]
        return {
            'upper': latest[1],
            'middle': latest[2],
            'lower': latest[3]
        }
