"""
StochasticRSI indicator

Applies the Stochastic Oscillator formula to the RSI series rather than to
raw price. This produces a much more sensitive overbought/oversold signal
than RSI alone — StochRSI reaches 0/100 frequently even when RSI is only
moderately extended.

Pipeline:
    1. Compute RSI(period=rsi_period) for every bar.
    2. Compute raw %K over the RSI series:
           raw_K = ((RSI - min_RSI) / (max_RSI - min_RSI)) * 100
       where the min/max are over the last `stoch_period` RSI values.
    3. Smooth raw_K with an SMA of `smooth_k` (typically 3) → %K.
    4. %D = SMA of %K over `d_period` (typically 3).

Interpretation:
    %K > 80  → overbought
    %K < 20  → oversold
    %K crosses above %D from below → bullish trigger
    %K crosses below %D from above → bearish trigger
    Divergences with price are strong reversal signals.
"""


class StochasticRSI:
    """
    Calculate StochasticRSI from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        srsi = StochasticRSI(rsi_period=14, stoch_period=14, smooth_k=3, d_period=3)
        result = srsi.calculate_single(klines)
        # {'k': 92.5, 'd': 85.3, 'rsi': 71.2,
        #  'signal': 'overbought',
        #  'cross': 'bearish_cross'}  # if %K just crossed below %D
    """

    def __init__(self, rsi_period=14, stoch_period=14, smooth_k=3, d_period=3):
        """
        Args:
            rsi_period: RSI lookback (default 14).
            stoch_period: Lookback over which to compute Stochastic of RSI (default 14).
            smooth_k: SMA period applied to raw %K (default 3).
            d_period: SMA period for the %D signal line (default 3).
        """
        self.rsi_period = rsi_period
        self.stoch_period = stoch_period
        self.smooth_k = max(1, smooth_k)
        self.d_period = max(1, d_period)

    # ----------------------------------------------------------------- internals

    def _rsi_series(self, klines):
        """
        Compute RSI aligned with klines (None for the warmup region).

        Returns a list the same length as klines.
        """
        if len(klines) < self.rsi_period + 1:
            return [None] * len(klines)

        closes = [float(k[4]) for k in klines]
        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(0.0, c) for c in changes]
        losses = [max(0.0, -c) for c in changes]

        avg_gain = sum(gains[:self.rsi_period]) / self.rsi_period
        avg_loss = sum(losses[:self.rsi_period]) / self.rsi_period

        def _rsi(g, l):
            if l == 0:
                return 100.0
            rs = g / l
            return 100.0 - (100.0 / (1.0 + rs))

        out = [None] * len(klines)
        out[self.rsi_period] = _rsi(avg_gain, avg_loss)

        for i in range(self.rsi_period, len(changes)):
            avg_gain = (avg_gain * (self.rsi_period - 1) + gains[i]) / self.rsi_period
            avg_loss = (avg_loss * (self.rsi_period - 1) + losses[i]) / self.rsi_period
            out[i + 1] = _rsi(avg_gain, avg_loss)
        return out

    @staticmethod
    def _classify(k):
        if k >= 80:
            return 'overbought'
        if k <= 20:
            return 'oversold'
        return 'neutral'

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate StochasticRSI history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, k, d, rsi] or empty list if insufficient data.
            Required data length: rsi_period + stoch_period + smooth_k + d_period.
        """
        needed = self.rsi_period + self.stoch_period + self.smooth_k + self.d_period
        if not klines or len(klines) < needed:
            return []

        rsi = self._rsi_series(klines)

        # Build a non-None RSI sequence for the rolling min/max.
        # We work on indices where RSI is defined and stoch_period is enough history.
        def _rsi_at(i):
            # rsi[i] requires rsi_period prior closes, so we need i >= rsi_period.
            if i < self.rsi_period:
                return None
            return rsi[i]

        raw_k = []
        raw_k_ts = []
        for i in range(len(klines)):
            v = _rsi_at(i)
            if v is None:
                continue
            if i - self.rsi_period + 1 < self.stoch_period:
                # Not enough history of valid RSI values yet for stoch_period window.
                continue
            window = [rsi[j] for j in range(i - self.stoch_period + 1, i + 1)
                      if rsi[j] is not None]
            if len(window) < self.stoch_period:
                continue
            hi = max(window)
            lo = min(window)
            if hi == lo:
                k_val = 50.0
            else:
                k_val = (v - lo) / (hi - lo) * 100.0
            raw_k.append(k_val)
            raw_k_ts.append(klines[i][0])

        if len(raw_k) < self.smooth_k + self.d_period - 1:
            return []

        # Smooth raw %K
        if self.smooth_k > 1:
            smoothed = []
            smoothed_ts = []
            for i in range(self.smooth_k - 1, len(raw_k)):
                window = raw_k[i - self.smooth_k + 1:i + 1]
                smoothed.append(sum(window) / self.smooth_k)
                smoothed_ts.append(raw_k_ts[i])
        else:
            smoothed = raw_k
            smoothed_ts = raw_k_ts

        if len(smoothed) < self.d_period:
            return []

        # O(1) timestamp -> kline-index lookup, replaces the O(n) inner scan
        # that used to live inside the result loop. Without this, building the
        # result is O(n^2) in the number of klines.
        ts_to_idx = {k[0]: i for i, k in enumerate(klines)}

        result = []
        for i in range(self.d_period - 1, len(smoothed)):
            window = smoothed[i - self.d_period + 1:i + 1]
            d_val = sum(window) / self.d_period
            ts = smoothed_ts[i]
            # Attach the RSI of the bar at this timestamp.
            kline_idx = ts_to_idx.get(ts)
            rsi_val = rsi[kline_idx] if kline_idx is not None else 0.0
            result.append([ts, smoothed[i], d_val, rsi_val or 0.0])

        return result

    def calculate_single(self, klines):
        """
        Return the latest StochasticRSI values plus crossover detection.

        Returns:
            dict with keys:
              - k: float (latest %K, 0 if insufficient data)
              - d: float (latest %D)
              - rsi: float (underlying RSI at the same bar)
              - signal: 'overbought' | 'oversold' | 'neutral'
              - cross: 'bullish_cross' | 'bearish_cross' | 'none'
            Safe defaults (all 0, 'neutral', 'none') on empty input.
        """
        empty = {'k': 0, 'd': 0, 'rsi': 0, 'signal': 'neutral', 'cross': 'none'}
        history = self.calculate(klines)
        if not history:
            return empty

        ts, k, d, rsi = history[-1]

        cross = 'none'
        if len(history) >= 2:
            prev_k = history[-2][1]
            prev_d = history[-2][2]
            if prev_k <= prev_d and k > d:
                cross = 'bullish_cross'
            elif prev_k >= prev_d and k < d:
                cross = 'bearish_cross'

        return {
            'k': k,
            'd': d,
            'rsi': rsi,
            'signal': self._classify(k),
            'cross': cross,
        }

    # ----------------------------------------------------------------- helpers

    def detect_divergence(self, klines, lookback=20):
        """
        Detect StochRSI-vs-price divergence over the last `lookback` bars.

        Returns:
            dict with keys:
              - divergence: 'bullish' | 'bearish' | 'none'
              - price_trend: 'up' | 'down' | 'none'
              - k_trend: 'up' | 'down' | 'none'
            Bullish: price lower-low, %K higher-low.
            Bearish: price higher-high, %K lower-high.
        """
        empty = {'divergence': 'none', 'price_trend': 'none', 'k_trend': 'none'}
        if not klines or len(klines) < lookback + 1:
            return empty

        history = self.calculate(klines)
        if len(history) < lookback:
            return empty

        mid = lookback // 2
        recent_close = float(klines[-1][4])
        mid_close = float(klines[-1 - mid][4])
        recent_k = history[-1][1]
        mid_k = history[-1 - mid][1] if len(history) > mid else history[0][1]

        if recent_close > mid_close and recent_k < mid_k:
            return {'divergence': 'bearish', 'price_trend': 'up', 'k_trend': 'down'}
        if recent_close < mid_close and recent_k > mid_k:
            return {'divergence': 'bullish', 'price_trend': 'down', 'k_trend': 'up'}
        return empty