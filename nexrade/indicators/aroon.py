"""
Aroon indicator (Tushar Chande, 1995)

Measures how recently price made a new N-period high/low. Two components,
each in [0, 100]:

    Aroon Up   = ((period - bars_since_highest_high) / period) * 100
    Aroon Down = ((period - bars_since_lowest_low)  / period) * 100
    Oscillator = Aroon Up − Aroon Down   (range −100 … +100)

Where `bars_since_highest_high` is the count of bars ago (counting from the
current bar as 0) that the highest high occurred. Same for lowest low.

Interpretation:
    Aroon Up crosses above Aroon Down → bullish regime starting.
    Aroon Down crosses above Aroon Up → bearish regime starting.
    Both near 100 → strong trend; both near 0 → consolidation.
    Oscillator > 0 → up bias, < 0 → down bias.
"""


class Aroon:
    """
    Calculate Aroon from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        aroon = Aroon(period=25)
        v = aroon.calculate_single(klines)
        # {'aroon_up': 96.0, 'aroon_down': 12.0, 'oscillator': 84.0,
        #  'bars_since_high': 1, 'bars_since_low': 22,
        #  'signal': 'strong_uptrend'}
    """

    def __init__(self, period=25):
        """
        Args:
            period: Lookback in bars (default 25).
        """
        if period < 2:
            raise ValueError("Aroon period must be >= 2")
        self.period = int(period)

    # ----------------------------------------------------------------- internals

    @staticmethod
    def _classify(oscillator):
        if oscillator >= 50:
            return 'strong_uptrend'
        if oscillator >= 0:
            return 'uptrend'
        if oscillator <= -50:
            return 'strong_downtrend'
        return 'downtrend'

    def _window_indices(self, klines, i):
        """Return (highest_index, lowest_index) within klines[i-period+1..i]."""
        start = i - self.period + 1
        window = klines[start:i + 1]
        # Track indices relative to original klines, not the slice.
        highest_offset = 0
        lowest_offset = 0
        highest = float('-inf')
        lowest = float('inf')
        for offset, k in enumerate(window):
            try:
                high = float(k[2]); low = float(k[3])
            except (TypeError, ValueError, IndexError):
                continue
            if high >= highest:
                highest = high
                highest_offset = offset
            if low <= lowest:
                lowest = low
                lowest_offset = offset
        return start + highest_offset, start + lowest_offset

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate Aroon history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, aroon_up, aroon_down, oscillator,
                     bars_since_high, bars_since_low] or empty list.
        """
        if not klines or len(klines) < self.period:
            return []

        result = []
        for i in range(self.period - 1, len(klines)):
            high_idx, low_idx = self._window_indices(klines, i)
            bars_since_high = i - high_idx
            bars_since_low = i - low_idx

            aroon_up = ((self.period - bars_since_high) / self.period) * 100.0
            aroon_down = ((self.period - bars_since_low) / self.period) * 100.0
            oscillator = aroon_up - aroon_down

            result.append([
                klines[i][0],
                aroon_up,
                aroon_down,
                oscillator,
                bars_since_high,
                bars_since_low,
            ])
        return result

    def calculate_single(self, klines):
        """
        Return the latest Aroon values with a derived trend label.

        Returns:
            dict with keys:
              - aroon_up: float (0..100)
              - aroon_down: float (0..100)
              - oscillator: float (-100..+100)
              - bars_since_high, bars_since_low: int
              - signal: 'strong_uptrend' | 'uptrend' | 'downtrend' |
                        'strong_downtrend'
            All values 0 / 'neutral' when insufficient data.
        """
        empty = {
            'aroon_up': 0, 'aroon_down': 0, 'oscillator': 0,
            'bars_since_high': 0, 'bars_since_low': 0,
            'signal': 'neutral',
        }
        history = self.calculate(klines)
        if not history:
            return empty
        ts, up, down, osc, since_high, since_low = history[-1]
        return {
            'aroon_up': up,
            'aroon_down': down,
            'oscillator': osc,
            'bars_since_high': since_high,
            'bars_since_low': since_low,
            'signal': self._classify(osc),
        }

    # ----------------------------------------------------------------- helpers

    def crossover_signal(self, klines):
        """
        Detect the most recent Aroon Up vs Aroon Down crossover.

        Returns:
            dict with keys:
              - signal: 'bullish_cross' | 'bearish_cross' | 'none'
              - bars_ago: int (how many bars ago the cross happened,
                               0 if the cross was on the latest bar,
                               -1 if no cross in the visible window)
        """
        empty = {'signal': 'none', 'bars_ago': -1}
        history = self.calculate(klines)
        if len(history) < 2:
            return empty

        for i in range(len(history) - 1, 0, -1):
            up_prev, down_prev = history[i - 1][1], history[i - 1][2]
            up_now, down_now = history[i][1], history[i][2]
            if up_prev <= down_prev and up_now > down_now:
                return {'signal': 'bullish_cross', 'bars_ago': len(history) - 1 - i}
            if up_prev >= down_prev and up_now < down_now:
                return {'signal': 'bearish_cross', 'bars_ago': len(history) - 1 - i}
        return empty