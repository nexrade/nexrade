"""
TRIX indicator (Triple Exponential Rate of Change)

Three-stage smoothing of price, then percent change of that smoothed
series. The triple smoothing strips out almost all short-term noise, so
TRIX is exceptionally clean for spotting trend reversals and divergences.

    EMA1 = EMA(close, period)
    EMA2 = EMA(EMA1, period)
    EMA3 = EMA(EMA2, period)
    TRIX = ((EMA3_t - EMA3_{t-1}) / EMA3_{t-1}) * 10000   (in basis points)

A signal line (EMA of TRIX) is also produced — crosses between TRIX and
its signal line generate entry/exit triggers, and divergences between
TRIX and price are among the most reliable reversal warnings.

Output units:
    TRIX is multiplied by 10000 to give basis-point-style values. A TRIX
    reading of 25 means the triple-smoothed series is rising at 0.25%/bar.
"""


class TRIX:
    """
    Calculate TRIX from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        trix = TRIX(period=15, signal_period=9)
        v = trix.calculate_single(klines)
        # {'trix': 12.5, 'signal': 8.3, 'histogram': 4.2,
        #  'cross': 'bullish_cross', 'ema3': 67891.0}
    """

    def __init__(self, period=15, signal_period=9):
        """
        Args:
            period: EMA period for the triple smoothing (default 15).
            signal_period: EMA period for the signal line (default 9).
        """
        if period < 2:
            raise ValueError("TRIX period must be >= 2")
        if signal_period < 1:
            raise ValueError("TRIX signal_period must be >= 1")
        self.period = int(period)
        self.signal_period = int(signal_period)

    # ----------------------------------------------------------------- internals

    def _ema_series(self, values):
        """
        EMA of `values` (all numeric) aligned with input indices (None in warmup).

        Uses SMA-seeded EMA for stability.
        """
        n = len(values)
        if n < self.period:
            return [None] * n

        k = 2.0 / (self.period + 1.0)
        ema = sum(values[:self.period]) / self.period
        out = [None] * (self.period - 1) + [ema]
        for i in range(self.period, n):
            ema = (values[i] - ema) * k + ema
            out.append(ema)
        return out

    @staticmethod
    def _ema_of(values, period):
        """
        Generic EMA helper used to build the signal line from an already-
        numeric series (no None entries).
        """
        if not values:
            return []
        k = 2.0 / (period + 1.0)
        ema = values[0]
        out = [ema]
        for v in values[1:]:
            ema = (v - ema) * k + ema
            out.append(ema)
        return out

    def _ema_from_valid(self, source, first_valid):
        """
        EMA computed over the contiguous non-None tail of `source` starting
        at index `first_valid`, with the result placed back into a full-
        length list aligned with `source` (None in the warmup region).

        Used to chain EMA-of-EMA-of-EMA without contaminating the SMA seed
        with zero-padded warmup values.
        """
        n = len(source)
        clean = [v for v in source[first_valid:] if v is not None]
        local = self._ema_series(clean)  # length len(clean), first period-1 are None
        # local[period-1] is the first defined value, corresponding to source[first_valid + period - 1].
        first_valid_out = first_valid + self.period - 1
        out = [None] * n
        # Skip local's own warmup so we don't overwrite out's warmup slots with None.
        for j in range(self.period - 1, len(local)):
            idx = first_valid + j  # original index in `source`
            if idx < n:
                out[idx] = local[j]
        return out

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate TRIX history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, trix, signal, histogram, ema3] or empty list.
            Required data length: 3*period + signal_period - 2 bars.
        """
        if not klines or len(klines) < 3 * self.period + self.signal_period - 2:
            return []

        closes = [float(k[4]) for k in klines]

        # Build ema1, ema2, ema3 as aligned lists (None in warmup). Crucially,
        # each stage is seeded from the FIRST `period` non-None values of the
        # previous stage — never from zero-padded warmup slots, which would
        # contaminate the SMA seed with meaningless zeros.
        ema1 = self._ema_series(closes)
        ema1_first_valid = self.period - 1
        ema2 = self._ema_from_valid(ema1, ema1_first_valid)
        ema2_first_valid = ema1_first_valid + self.period - 1  # = 2*period - 2
        ema3 = self._ema_from_valid(ema2, ema2_first_valid)
        ema3_first_valid = ema2_first_valid + self.period - 1  # = 3*period - 3

        # TRIX = (ema3_t - ema3_{t-1}) / ema3_{t-1} * 10000
        # First valid TRIX is at ema3_first_valid + 1 (needs both t and t-1).
        trix_first_valid = ema3_first_valid + 1
        trix_series = [None] * len(klines)
        for i in range(trix_first_valid, len(klines)):
            if ema3[i] is None or ema3[i - 1] is None or ema3[i - 1] == 0:
                continue
            trix_series[i] = (ema3[i] - ema3[i - 1]) / ema3[i - 1] * 10000.0

        # Signal = EMA of the contiguous non-None TRIX values.
        trix_clean = [v for v in trix_series if v is not None]
        if len(trix_clean) < self.signal_period:
            return []
        signal_clean = self._ema_of(trix_clean, self.signal_period)

        # Map signal back to full-length list aligned with klines.
        result = []
        signal_idx = 0
        for i in range(len(klines)):
            t = trix_series[i]
            if t is None:
                continue
            sig = signal_clean[signal_idx]
            signal_idx += 1
            result.append([klines[i][0], t, sig, t - sig, ema3[i]])

        return result

    def calculate_single(self, klines):
        """
        Return the latest TRIX values with crossover detection.

        Returns:
            dict with keys:
              - trix: float (basis-point-style value, 0 if insufficient data)
              - signal: float (EMA of TRIX)
              - histogram: float (trix - signal)
              - ema3: float (the underlying triple-smoothed price level)
              - cross: 'bullish_cross' | 'bearish_cross' | 'none'
            Safe defaults (all 0, 'none') on empty input.
        """
        empty = {'trix': 0, 'signal': 0, 'histogram': 0, 'ema3': 0, 'cross': 'none'}
        history = self.calculate(klines)
        if not history:
            return empty

        ts, trix, signal, hist, ema3 = history[-1]

        cross = 'none'
        if len(history) >= 2:
            prev_trix = history[-2][1]
            prev_signal = history[-2][2]
            if prev_trix <= prev_signal and trix > signal:
                cross = 'bullish_cross'
            elif prev_trix >= prev_signal and trix < signal:
                cross = 'bearish_cross'

        return {
            'trix': trix,
            'signal': signal,
            'histogram': hist,
            'ema3': ema3,
            'cross': cross,
        }

    # ----------------------------------------------------------------- helpers

    def detect_divergence(self, klines, lookback=30):
        """
        Detect TRIX-vs-price divergence over the last `lookback` bars.

        Returns:
            dict with keys:
              - divergence: 'bullish' | 'bearish' | 'none'
              - price_trend: 'up' | 'down' | 'none'
              - trix_trend: 'up' | 'down' | 'none'
            Bullish: price lower-low, TRIX higher-low.
            Bearish: price higher-high, TRIX lower-high.
        """
        empty = {'divergence': 'none', 'price_trend': 'none', 'trix_trend': 'none'}
        if not klines or len(klines) < lookback + 1:
            return empty

        history = self.calculate(klines)
        if len(history) < lookback:
            return empty

        mid = lookback // 2
        recent_close = float(klines[-1][4])
        mid_close = float(klines[-1 - mid][4])
        recent_trix = history[-1][1]
        mid_trix = history[-1 - mid][1] if len(history) > mid else history[0][1]

        if recent_close > mid_close and recent_trix < mid_trix:
            return {'divergence': 'bearish', 'price_trend': 'up', 'trix_trend': 'down'}
        if recent_close < mid_close and recent_trix > mid_trix:
            return {'divergence': 'bullish', 'price_trend': 'down', 'trix_trend': 'up'}
        return empty