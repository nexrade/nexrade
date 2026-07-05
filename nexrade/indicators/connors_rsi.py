"""
ConnorsRSI composite mean-reversion indicator.

ConnorsRSI = (RSI(3, close) + StreakRSI(2) + PercentRank(ROC(1), 100)) / 3

Larry Connors & Cesar Alvarez, "Short Term Trading Strategies That Work"
(2009). The three components are deliberately orthogonal:

  - RSI(3)         captures very short-term mean-reversion of price.
  - StreakRSI(2)   captures mean-reversion of the consecutive-up/down
                   streak (independent of magnitude).
  - PercentRank    places the current 1-bar return inside its rolling
                   distribution (slow, regime-aware).

Reading range [0, 100]:
  - < 10 → deep oversold   (mean-reversion buy)
  - > 90 → deep overbought (mean-reversion sell)

The composite is undefined until the slowest sub-indicator (PercentRank
on `pct_rank_period` ROC samples) has enough history; with defaults that
means 100 ROC samples, each requiring `roc_period` extra klines, so
`len(klines) >= roc_period + pct_rank_period` is the minimum.
"""


class ConnorsRSI:
    """
    Calculate ConnorsRSI from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1d', limit=200)
        crsi = ConnorsRSI()
        v = crsi.calculate_single(klines)
        # {
        #   'connors_rsi': 78.3,
        #   'rsi3':        82.1,   # price RSI(3)
        #   'streak_rsi':  85.0,   # RSI(2) of the up/down streak
        #   'pct_rank':    67.8,   # PercentRank(ROC(1), 100)
        #   'streak':      4,      # current streak (consecutive up/down)
        #   'roc':         0.42,   # current 1-bar ROC in percent
        #   'signal':      'neutral',     # 'overbought' | 'oversold' | 'neutral'
        #   'cross':       'extreme_overbought_cross',
        #                  # 'bullish_cross' | 'bearish_cross'
        #                  # | 'extreme_overbought_cross' | 'extreme_oversold_cross'
        #                  # | 'none'
        # }
    """

    VALID_SIGNALS = ('overbought', 'oversold', 'neutral')
    VALID_CROSSES = (
        'bullish_cross',
        'bearish_cross',
        'extreme_overbought_cross',
        'extreme_oversold_cross',
        'none',
    )

    def __init__(self, rsi_period=3, streak_period=2, roc_period=1,
                 pct_rank_period=100, overbought=90, oversold=10):
        """
        Args:
            rsi_period:       Period for the price RSI (default 3, textbook).
            streak_period:    Period for the RSI applied to the streak
                              series (default 2, textbook).
            roc_period:       Rate-of-change lookback in bars (default 1,
                              textbook). 1 = 1-bar percent change.
            pct_rank_period:  Rolling window for PercentRank of ROC
                              (default 100, textbook).
            overbought:       Threshold above which `signal` is
                              'overbought' and a downward cross is
                              `extreme_overbought_cross` (default 90).
            oversold:         Threshold below which `signal` is 'oversold'
                              and an upward cross is
                              `extreme_oversold_cross` (default 10).
        """
        if rsi_period < 1:
            raise ValueError("ConnorsRSI rsi_period must be >= 1")
        if streak_period < 1:
            raise ValueError("ConnorsRSI streak_period must be >= 1")
        if roc_period < 1:
            raise ValueError("ConnorsRSI roc_period must be >= 1")
        if pct_rank_period < 1:
            raise ValueError("ConnorsRSI pct_rank_period must be >= 1")
        if oversold >= overbought:
            raise ValueError(
                "ConnorsRSI oversold threshold must be < overbought threshold"
            )

        self.rsi_period = int(rsi_period)
        self.streak_period = int(streak_period)
        self.roc_period = int(roc_period)
        self.pct_rank_period = int(pct_rank_period)
        self.overbought = float(overbought)
        self.oversold = float(oversold)

        # First composite bar (kline index, 0-based) where every
        # sub-component has enough history:
        #   rsi3       : needs `rsi_period` klines (rsi_period+1 closes via diffs)
        #   streak_rsi : needs `streak_period` klines
        #   pct_rank   : needs `roc_period + pct_rank_period - 1` klines
        self._first_valid_idx = max(
            self.rsi_period,
            self.streak_period,
            self.roc_period + self.pct_rank_period - 1,
        )

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _wilder_rsi_series(series, period):
        """
        Wilder RSI of `series` (all numeric) aligned with input indices;
        returns a list of the same length with None in the warmup region.

        Seed: simple mean of the first `period` diffs.
        Recurrence: avg = (avg*(p-1) + new) / p.

        Returned value at index `i` (for i >= period) corresponds to the
        close at series[i] — the same convention as `RSI.calculate`.
        """
        n = len(series)
        if n < period + 1:
            return [None] * n

        diffs = [series[i] - series[i - 1] for i in range(1, n)]
        gains = [max(d, 0.0) for d in diffs]
        losses = [max(-d, 0.0) for d in diffs]

        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period

        def _rsi(g, l):
            if l == 0:
                return 100.0
            rs = g / l
            return 100.0 - (100.0 / (1.0 + rs))

        out = [None] * n
        # First RSI aligns with the close that produced the period-th diff
        # (= series index `period`).
        out[period] = _rsi(avg_gain, avg_loss)
        for j in range(period, len(diffs)):
            avg_gain = (avg_gain * (period - 1) + gains[j]) / period
            avg_loss = (avg_loss * (period - 1) + losses[j]) / period
            out[j + 1] = _rsi(avg_gain, avg_loss)
        return out

    def _streak_series(self, closes):
        """
        Consecutive-up / consecutive-down streak aligned with `closes`.

        Rules:
          - streak[0]          = 0 (no prior close)
          - close[i] > prev    → streak[i] = streak[i-1] + 1
          - close[i] < prev    → streak[i] = streak[i-1] - 1
          - close[i] == prev   → streak[i] = 0   (doji reset)
        """
        n = len(closes)
        if n == 0:
            return []
        streak = [0] * n
        for i in range(1, n):
            if closes[i] > closes[i - 1]:
                streak[i] = streak[i - 1] + 1
            elif closes[i] < closes[i - 1]:
                streak[i] = streak[i - 1] - 1
            else:
                streak[i] = 0
        return streak

    def _roc_series(self, closes):
        """
        Rate of change in percent: (closes[i] - closes[i-period]) / closes[i-period] * 100.
        Indices [0, roc_period) get 0 (no prior lookback).
        """
        n = len(closes)
        roc = [0.0] * n
        for i in range(self.roc_period, n):
            prev = closes[i - self.roc_period]
            if prev == 0:
                roc[i] = 0.0
            else:
                roc[i] = (closes[i] - prev) / prev * 100.0
        return roc

    def _pct_rank_series(self, roc):
        """
        Rolling PercentRank of `roc` over `pct_rank_period` bars.

        pct_rank[i] = count(roc[j] < roc[i] for j in [i-N+1, i]) / N * 100

        First valid at i = roc_period + pct_rank_period - 1. Returns 0
        in the warmup region.
        """
        n = len(roc)
        out = [0.0] * n
        N = self.pct_rank_period
        for i in range(self.roc_period, n):
            if i < self.roc_period + N - 1:
                continue
            window = roc[i - N + 1:i + 1]
            target = roc[i]
            less = sum(1 for v in window if v < target)
            out[i] = less / N * 100.0
        return out

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate ConnorsRSI history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, connors_rsi, rsi3, streak_rsi, pct_rank,
                     streak, roc] aligned with ``klines[i]`` for
             ``i >= first_valid_idx``. Empty list when insufficient data.
        """
        first = self._first_valid_idx
        if not klines or len(klines) <= first:
            return []

        closes = [float(k[4]) for k in klines]
        n = len(closes)

        rsi3 = self._wilder_rsi_series(closes, self.rsi_period)
        streak = self._streak_series(closes)
        streak_rsi = self._wilder_rsi_series(streak, self.streak_period)
        roc = self._roc_series(closes)
        pct_rank = self._pct_rank_series(roc)

        result = []
        for i in range(first, n):
            r3 = rsi3[i]
            sr = streak_rsi[i]
            pr = pct_rank[i]
            if r3 is None or sr is None:
                # Should not happen at i >= first, but guard anyway.
                continue
            crsi = (r3 + sr + pr) / 3.0
            result.append([
                klines[i][0], crsi, r3, sr, pr, streak[i], roc[i],
            ])
        return result

    def calculate_single(self, klines):
        """
        Return the latest ConnorsRSI with all sub-components and crossover.

        Returns:
            dict with keys:
              - connors_rsi: float (composite, 0 if insufficient data)
              - rsi3:        float (price RSI(3))
              - streak_rsi:  float (RSI(2) of the streak series)
              - pct_rank:    float (PercentRank(ROC(1), 100))
              - streak:      int   (current streak count; negative for down)
              - roc:         float (current 1-bar rate-of-change %)
              - signal:      'overbought' | 'oversold' | 'neutral'
              - cross:       'bullish_cross' | 'bearish_cross'
                             | 'extreme_overbought_cross' | 'extreme_oversold_cross'
                             | 'none'
            Safe defaults (all components 0, 'neutral', 'none') on
            empty / insufficient input.
        """
        empty = {
            'connors_rsi': 0.0, 'rsi3': 0.0, 'streak_rsi': 0.0,
            'pct_rank': 0.0, 'streak': 0, 'roc': 0.0,
            'signal': 'neutral', 'cross': 'none',
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, crsi, r3, sr, pr, streak, roc = history[-1]

        if crsi >= self.overbought:
            signal = 'overbought'
        elif crsi <= self.oversold:
            signal = 'oversold'
        else:
            signal = 'neutral'

        cross = 'none'
        if len(history) >= 2:
            prev_crsi = history[-2][1]
            if prev_crsi < self.oversold and crsi >= self.oversold:
                cross = 'extreme_oversold_cross'
            elif prev_crsi < self.overbought and crsi >= self.overbought:
                cross = 'extreme_overbought_cross'
            elif prev_crsi <= 50 < crsi:
                # Crosses above/below the 50 centerline.
                cross = 'bullish_cross'
            elif prev_crsi >= 50 > crsi:
                cross = 'bearish_cross'

        return {
            'connors_rsi': crsi,
            'rsi3': r3,
            'streak_rsi': sr,
            'pct_rank': pr,
            'streak': streak,
            'roc': roc,
            'signal': signal,
            'cross': cross,
        }
