"""
Goodhart's Law — "when a measure becomes a target, it ceases to be a good
measure." Applied to trading signals: once a signal is widely exploited it
gets arbitraged away and its predictive power decays. A signal that used to
predict returns but no longer does has been "Goodharted."

We can't observe crowding directly, but we CAN measure the symptom: the
rolling predictive power (correlation) of a signal with the NEXT bar's
return. We build a momentum signal, split its history into an early and a
recent half, and compare how well each half predicted forward returns. If
the early half predicted well but the recent half no longer does, the
measure has stopped being a good measure — treat it with suspicion.

Input contract (from get_kline_normalize):
    klines = [[timestamp, open, high, low, close, volume,
               quote_volume, trades_count], ...]
"""


class GoodhartIndex:
    """
    Measure the decay of a signal's predictive power (Goodharting).

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=300)
        gh = GoodhartIndex(signal_period=5)
        result = gh.calculate(klines)
        # {
        #   'corr_early':       0.31,   # signal->next-return corr, early half
        #   'corr_recent':      0.02,   # ...recent half
        #   'decay':            0.29,   # early - recent
        #   'goodhart_score':   0.93,   # 0..1, higher = more degraded
        #   'verdict':          'gamed',
        #   'n_samples':        290,
        # }
    """

    def __init__(self, signal_period=5, min_samples=40,
                 decaying_at=0.3, gamed_at=0.6):
        """
        Args:
            signal_period: lookback used to build the momentum signal
                           (default 5).
            min_samples:   minimum aligned signal/forward-return pairs needed
                           (default 40).
            decaying_at:   goodhart_score at/above this -> 'decaying'.
            gamed_at:      goodhart_score at/above this -> 'gamed'.
        """
        self.signal_period = max(1, int(signal_period))
        self.min_samples = max(20, int(min_samples))
        self.decaying_at = float(decaying_at)
        self.gamed_at = float(gamed_at)

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _pearson(xs, ys):
        n = len(xs)
        if n < 3 or n != len(ys):
            return 0.0
        mx = sum(xs) / n
        my = sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        vx = sum((x - mx) ** 2 for x in xs)
        vy = sum((y - my) ** 2 for y in ys)
        if vx <= 0 or vy <= 0:
            return 0.0
        return cov / ((vx ** 0.5) * (vy ** 0.5))

    # --------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Compare early vs recent predictive power of a momentum signal.

        Returns:
            dict — see class docstring. Zeroed with ``verdict='insufficient_data'``
            when there are too few candles.
        """
        empty = {
            'corr_early': 0.0,
            'corr_recent': 0.0,
            'decay': 0.0,
            'goodhart_score': 0.0,
            'verdict': 'insufficient_data',
            'n_samples': 0,
        }
        closes = []
        for k in (klines or []):
            try:
                closes.append(float(k[4]))
            except (TypeError, ValueError, IndexError):
                continue
        p = self.signal_period
        if len(closes) < p + self.min_samples + 1:
            return empty

        # signal_t = momentum (close_t - close_{t-p}); forward return of bar t.
        signals = []
        forwards = []
        for t in range(p, len(closes) - 1):
            if closes[t - p] <= 0 or closes[t] <= 0:
                continue
            signals.append(closes[t] - closes[t - p])
            forwards.append(closes[t + 1] / closes[t] - 1.0)

        n = len(signals)
        if n < self.min_samples:
            return empty

        half = n // 2
        corr_early = self._pearson(signals[:half], forwards[:half])
        corr_recent = self._pearson(signals[-half:], forwards[-half:])

        decay = corr_early - corr_recent
        # Goodhart score: relative loss of |predictive power|, in [0, 1].
        base = abs(corr_early)
        if base > 1e-9:
            goodhart_score = max(0.0, min(1.0, (base - abs(corr_recent)) / base))
        else:
            # The signal never had power — nothing to Goodhart; call it weak.
            goodhart_score = 0.0

        if goodhart_score >= self.gamed_at:
            verdict = 'gamed'
        elif goodhart_score >= self.decaying_at:
            verdict = 'decaying'
        else:
            verdict = 'effective'

        return {
            'corr_early': corr_early,
            'corr_recent': corr_recent,
            'decay': decay,
            'goodhart_score': goodhart_score,
            'verdict': verdict,
            'n_samples': n,
        }

    def calculate_single(self, klines):
        """Alias for ``calculate(klines)`` for symmetry with other indicators."""
        return self.calculate(klines)
