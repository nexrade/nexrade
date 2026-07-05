"""
RSI (Relative Strength Index) indicator
"""

import numpy as np


class RSI:
    """
    Calculate RSI indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        rsi = RSI(period=14)
        values = rsi.calculate(klines)
        # values = [timestamp, rsi_value]

    Implementation: vectorised close-price extraction and gain/loss arrays
    with a one-pass recurrence for the Wilder-smoothed averages. This is
    O(n) overall — the previous Python-loop version paid Python-level
    overhead per bar.
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for RSI calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate RSI from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, rsi_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        # Vectorise close-price extraction.
        closes = np.fromiter(
            (float(k[4]) for k in klines),
            dtype=np.float64,
            count=len(klines),
        )
        p = self.period
        diff = np.diff(closes)                # length n-1
        gains = np.maximum(diff, 0.0)
        losses = np.maximum(-diff, 0.0)

        # Seed Wilder averages with the simple mean of the first `period`
        # diffs (matches the original implementation).
        avg_gain = float(gains[:p].sum()) / p
        avg_loss = float(losses[:p].sum()) / p

        result = []

        def _rsi(g, l):
            if l == 0:
                return 100.0
            rs = g / l
            return 100.0 - (100.0 / (1.0 + rs))

        # First RSI aligns with the close at index `p` (the close that
        # produced the p-th diff). Wilder-smooth the remainder.
        result.append([klines[p][0], _rsi(avg_gain, avg_loss)])

        for i in range(p, len(diff)):
            avg_gain = (avg_gain * (p - 1) + gains[i]) / p
            avg_loss = (avg_loss * (p - 1) + losses[i]) / p
            result.append([klines[i + 1][0], _rsi(avg_gain, avg_loss)])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest RSI value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
