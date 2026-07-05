"""
Donchian Channels indicator

The classic N-bar high/low envelope. Foundation of the original "Turtle
Trading" breakout system:

    Upper  = highest high over the last N bars
    Middle = (Upper + Lower) / 2
    Lower  = lowest low over the last N bars

Breakouts above the upper channel = bullish regime.
Breakouts below the lower channel = bearish regime.
Channels compressing (upper - lower narrowing) = low volatility, expect expansion.
"""


class DonchianChannels:
    """
    Calculate Donchian Channels from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        dc = DonchianChannels(period=20)
        result = dc.calculate_single(klines)
        # {'upper': 45500, 'middle': 44800, 'lower': 44100,
        #  'width_pct': 3.11, 'is_breakout_up': True, 'is_breakout_down': False}
    """

    def __init__(self, period=20):
        """
        Args:
            period: Lookback window in bars (default 20).
        """
        self.period = max(1, int(period))

    # ----------------------------------------------------------------- internals

    def _window_levels(self, klines, i):
        """Return (upper, lower) over the period ending at index i (inclusive)."""
        start = i - self.period + 1
        highs = [float(k[2]) for k in klines[start:i + 1]]
        lows = [float(k[3]) for k in klines[start:i + 1]]
        return max(highs), min(lows)

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate Donchian Channels for every bar where the full window fits.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, upper, middle, lower] or empty list if
            insufficient data (fewer than `period` bars).
        """
        if not klines or len(klines) < self.period:
            return []

        result = []
        for i in range(self.period - 1, len(klines)):
            upper, lower = self._window_levels(klines, i)
            middle = (upper + lower) / 2.0
            result.append([klines[i][0], upper, middle, lower])
        return result

    def calculate_single(self, klines):
        """
        Return the latest Donchian Channels values plus derived signals.

        Returns:
            dict with keys:
              - upper, middle, lower: float (all 0 if insufficient data)
              - width_pct: float ((upper - lower) / middle * 100)
              - is_breakout_up: bool (close > upper)
              - is_breakout_down: bool (close < lower)
              - position_pct: float ((close - lower) / (upper - lower) * 100)
                0 = at lower band, 100 = at upper band, 50 = middle.
        """
        empty = {
            'upper': 0, 'middle': 0, 'lower': 0,
            'width_pct': 0, 'is_breakout_up': False, 'is_breakout_down': False,
            'position_pct': 0,
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, upper, middle, lower = history[-1]

        try:
            close = float(klines[-1][4])
        except (TypeError, ValueError, IndexError):
            return {**empty, 'upper': upper, 'middle': middle, 'lower': lower}

        width = upper - lower
        if middle > 0:
            width_pct = (width / middle) * 100.0
        else:
            width_pct = 0.0

        if width > 0:
            position_pct = (close - lower) / width * 100.0
        else:
            position_pct = 50.0  # No range — neutral

        return {
            'upper': upper,
            'middle': middle,
            'lower': lower,
            'width_pct': width_pct,
            'is_breakout_up': close > upper,
            'is_breakout_down': close < lower,
            'position_pct': position_pct,
        }

    # ----------------------------------------------------------------- helpers

    def is_breakout(self, klines, klines_prev=None):
        """
        Detect whether the latest close just broke out of the channel
        relative to the previous bar.

        A breakout is the state change:
          - Up:   prev_close <= prev_upper  AND  close > prev_upper
          - Down: prev_close >= prev_lower  AND  close < prev_lower

        Args:
            klines: current klines window (uses the latest bar's close).
                    Must contain at least `period + 1` bars so we can also
                    compute the channel WITHOUT the current bar.
            klines_prev: optional previous klines window used for the
                         "previous bar" comparison. If omitted, klines[:-1]
                         is used. Pass this when you maintain a rolling
                         window externally to avoid recomputing the channel.

        Returns:
            dict with keys: breakout ('up' | 'down' | 'none'),
                            close, upper, lower.
        """
        empty = {'breakout': 'none', 'close': 0, 'upper': 0, 'lower': 0}
        if not klines or len(klines) < self.period + 1:
            return empty
        try:
            close = float(klines[-1][4])
            prev_close = float(klines[-2][4])
        except (TypeError, ValueError, IndexError):
            return empty

        # Channel WITHOUT the current bar is the "prior" channel for the
        # state-change comparison. Reuse caller-supplied window if provided.
        prev_window = klines_prev if klines_prev is not None else klines[:-1]
        prev_ch = self.calculate_single(prev_window)
        prev_upper = prev_ch['upper']
        prev_lower = prev_ch['lower']
        ch = self.calculate_single(klines)

        if close > prev_upper and prev_close <= prev_upper:
            direction = 'up'
        elif close < prev_lower and prev_close >= prev_lower:
            direction = 'down'
        else:
            direction = 'none'

        return {
            'breakout': direction,
            'close': close,
            'upper': ch['upper'],
            'lower': ch['lower'],
        }