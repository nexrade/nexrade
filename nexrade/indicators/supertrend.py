"""
Supertrend indicator
"""


class Supertrend:
    """
    Calculate Supertrend - trend-following indicator based on ATR

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        st = Supertrend(period=10, multiplier=3)
        values = st.calculate(klines)
        # values = [timestamp, supertrend_value, is_uptrend]
    """

    def __init__(self, period=10, multiplier=3):
        """
        Args:
            period: ATR period for calculation (default 10)
            multiplier: ATR multiplier (default 3)
        """
        self.period = period
        self.multiplier = multiplier

    def _calculate_atr(self, klines, start_idx):
        """Return the Wilder-smoothed ATR up to ``start_idx``.

        O(1) when ``calculate()`` has precomputed the ATR series (the
        normal path); falls back to the O(n) recompute only when called
        standalone. The series is cached on the instance so repeated calls
        during a single ``calculate()`` are free.
        """
        cached = getattr(self, '_atr_series', None)
        if cached is not None and 0 <= start_idx < len(cached):
            return cached[start_idx]
        # Standalone fallback (original O(n) behaviour).
        if start_idx < self.period:
            return 0
        true_ranges = []
        for i in range(1, start_idx + 1):
            high = float(klines[i][2])
            low = float(klines[i][3])
            prev_close = float(klines[i - 1][4])
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            true_ranges.append(tr)
        if len(true_ranges) < self.period:
            return 0
        atr = sum(true_ranges[:self.period]) / self.period
        for i in range(self.period, len(true_ranges)):
            atr = ((atr * (self.period - 1)) + true_ranges[i]) / self.period
        return atr

    def calculate(self, klines):
        """
        Calculate Supertrend from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, supertrend_value, is_uptrend] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        # Precompute the Wilder-smoothed ATR for every bar in O(n) so the
        # main loop (and ``_calculate_atr``) are O(1) per bar instead of
        # O(n) -- the previous implementation was O(n^2) overall.
        n = len(klines)
        true_ranges = [0.0] * n
        for i in range(1, n):
            high = float(klines[i][2])
            low = float(klines[i][3])
            prev_close = float(klines[i - 1][4])
            true_ranges[i] = max(high - low, abs(high - prev_close),
                                 abs(low - prev_close))
        atr_series = [0.0] * n
        if n - 1 >= self.period:
            atr = sum(true_ranges[1:self.period + 1]) / self.period
            atr_series[self.period] = atr
            for i in range(self.period + 1, n):
                atr = ((atr * (self.period - 1)) + true_ranges[i]) / self.period
                atr_series[i] = atr
        self._atr_series = atr_series

        result = []
        supertrend = 0
        is_uptrend = True

        for i in range(self.period, len(klines)):
            high = float(klines[i][2])
            low = float(klines[i][3])
            close = float(klines[i][4])

            # Calculate HL average
            hl_avg = (high + low) / 2

            # Calculate ATR
            atr = self._calculate_atr(klines, i)

            # Calculate basic upper and lower bands
            basic_upper = hl_avg + (self.multiplier * atr)
            basic_lower = hl_avg - (self.multiplier * atr)

            # Initialize supertrend on first calculation
            if i == self.period:
                supertrend = basic_lower
                is_uptrend = close > basic_lower
            else:
                # Calculate final upper and lower bands
                prev_close = float(klines[i - 1][4])
                prev_supertrend = supertrend

                # Upper band
                if basic_upper < prev_supertrend or prev_close > prev_supertrend:
                    final_upper = basic_upper
                else:
                    final_upper = prev_supertrend

                # Lower band
                if basic_lower > prev_supertrend or prev_close < prev_supertrend:
                    final_lower = basic_lower
                else:
                    final_lower = prev_supertrend

                # Determine supertrend direction (carry previous direction
                # forward; flip only when close crosses the band on the
                # opposite side of the prior trend).
                if is_uptrend:
                    # Was in uptrend (supertrend = final_lower previously).
                    if close < final_lower:
                        # Reverse to downtrend
                        supertrend = final_upper
                        is_uptrend = False
                    else:
                        # Stay in uptrend
                        supertrend = final_lower
                else:
                    # Was in downtrend (supertrend = final_upper previously).
                    if close > final_upper:
                        # Reverse to uptrend
                        supertrend = final_lower
                        is_uptrend = True
                    else:
                        # Stay in downtrend
                        supertrend = final_upper

            result.append([klines[i][0], supertrend, is_uptrend])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Supertrend value

        Returns:
            dict with keys: supertrend, is_uptrend (or supertrend=0, is_uptrend=True if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'supertrend': 0, 'is_uptrend': True}

        latest = result[-1]
        return {
            'supertrend': latest[1],
            'is_uptrend': latest[2]
        }
