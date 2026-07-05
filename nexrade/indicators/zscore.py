"""
Z-Score indicator — statistical distance of close from its rolling mean.

The textbook z-score of the latest close against the rolling distribution of
the last `period` closes:

    mean  = sum(closes) / period
    var   = sum((x - mean)**2 for x in window) / (period - ddof)
    std   = sqrt(var)
    z     = (close - mean) / std   if std > 0 else 0

This is the canonical building block for mean-reversion work: it feeds
Bollinger %B (z * std = close − mean), ConnorsRSI, Ornstein-Uhlenbeck and
Kalman filters, pairs/spread trading, and regime classifiers.

`ddof=1` (default) uses Bessel-corrected sample std-dev — the textbook
definition most charting libraries follow. `ddof=0` matches the
population-variance convention used by `BollingerBands`, useful when you
want z-score outputs to align with the BB band math.

Implementation: O(n) per bar via a rolling sum and sum-of-squares
recurrence (same trick as `BollingerBands`):

    sum_{t+1}   = sum_t   + x_{t+period} − x_t
    sumsq_{t+1} = sumsq_t + x_{t+period}**2 − x_t**2
    mean = sum / p
    var  = max(0, sumsq/(p − ddof) − mean**2)
"""


class ZScore:
    """
    Calculate the rolling z-score of close.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        zs = ZScore(period=20, ddof=1)
        v = zs.calculate_single(klines)
        # {
        #   'zscore':  1.84,
        #   'mean':    67890.12,
        #   'stdev':   42.55,
        #   'signal':  'overbought',     # 'overbought' | 'oversold' | 'neutral'
        #   'cross':   'extreme_overbought_cross',
        #              # 'bullish_cross' | 'bearish_cross'
        #              # | 'extreme_overbought_cross' | 'extreme_oversold_cross'
        #              # | 'none'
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

    def __init__(self, period=20, ddof=1, overbought=2.0, oversold=-2.0):
        """
        Args:
            period:      Lookback in bars (default 20). Must exceed `ddof` so
                         the variance denominator is positive.
            ddof:        1 = sample std-dev (textbook z-score, default);
                         0 = population std-dev (matches `BollingerBands`).
            overbought:  Z threshold above which `signal` is 'overbought'
                         and a downward cross is `extreme_overbought_cross`
                         (default +2.0).
            oversold:    Z threshold below which `signal` is 'oversold' and
                         an upward cross is `extreme_oversold_cross`
                         (default -2.0).
        """
        if period < 2:
            raise ValueError("ZScore period must be >= 2")
        if ddof not in (0, 1):
            raise ValueError("ZScore ddof must be 0 (population) or 1 (sample)")
        if period - ddof < 1:
            raise ValueError(
                f"ZScore period ({period}) must be > ddof ({ddof}) "
                "so the variance denominator is positive"
            )
        if oversold >= overbought:
            raise ValueError(
                "ZScore oversold threshold must be < overbought threshold"
            )

        self.period = int(period)
        self.ddof = int(ddof)
        self.overbought = float(overbought)
        self.oversold = float(oversold)

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate z-score history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, zscore, mean, stdev] aligned with
            ``klines[i]`` for ``i >= period-1``. Empty list when
            ``len(klines) < period``.
        """
        if not klines or len(klines) < self.period:
            return []

        p = self.period
        denom = p - self.ddof  # > 0 guaranteed by __init__ validation
        overbought = self.overbought
        oversold = self.oversold

        # Seed the rolling window with the first `period` closes.
        seed_closes = [float(k[4]) for k in klines[:p]]
        window_sum = sum(seed_closes)
        window_sumsq = sum(c * c for c in seed_closes)

        result = []
        for i in range(p - 1, len(klines)):
            if i > p - 1:
                add = float(klines[i][4])
                rem = float(klines[i - p][4])
                window_sum += add - rem
                window_sumsq += add * add - rem * rem

            mean = window_sum / p
            # The sum-of-squares recurrence gives population variance directly
            # (E[X²] − (E[X])²). The ``max(0, ...)`` guards against tiny
            # negative values from floating-point cancellation when the
            # series is near-constant. The Bessel correction factor
            # ``p / (p − ddof)`` then converts to sample variance when
            # ``ddof=1``; for ``ddof=0`` the factor is 1 (unchanged).
            pop_var = max(0.0, window_sumsq / p - mean * mean)
            var = pop_var * p / denom
            std = var ** 0.5

            if std > 0:
                z = (float(klines[i][4]) - mean) / std
            else:
                # Constant-price window: distance is zero by construction.
                z = 0.0

            result.append([klines[i][0], z, mean, std])

        return result

    def calculate_single(self, klines):
        """
        Return the latest z-score with classification and crossover signal.

        Returns:
            dict with keys:
              - zscore: float (0 if insufficient data)
              - mean:   float (rolling mean, 0 if insufficient data)
              - stdev:  float (rolling std-dev, 0 if insufficient data)
              - signal: 'overbought' | 'oversold' | 'neutral'
                        (vs `overbought` / `oversold` thresholds)
              - cross:  'bullish_cross' | 'bearish_cross'
                        | 'extreme_overbought_cross' | 'extreme_oversold_cross'
                        | 'none'
                        (crossover detected against the immediately previous
                        bar; back-to-back bars are required)
            Safe defaults (all 0, 'neutral', 'none') on empty/short input.
        """
        empty = {
            'zscore': 0.0, 'mean': 0.0, 'stdev': 0.0,
            'signal': 'neutral', 'cross': 'none',
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, z, mean, std = history[-1]

        # Classification vs the configured thresholds.
        if z >= self.overbought:
            signal = 'overbought'
        elif z <= self.oversold:
            signal = 'oversold'
        else:
            signal = 'neutral'

        # Crossover detection. Requires at least two history rows so we
        # can compare the current bar to the previous one. Extreme crosses
        # detect ENTRY into the extreme zone (e.g. price has just stretched
        # past the overbought/oversold threshold from the inside); zero
        # crosses detect re-entry through the mean. When both fire on the
        # same bar, extreme takes precedence — it's the actionable
        # mean-reversion trigger.
        cross = 'none'
        if len(history) >= 2:
            prev_z = history[-2][1]
            if prev_z < self.oversold and z >= self.oversold:
                # Just entered oversold territory from above
                cross = 'extreme_oversold_cross'
            elif prev_z < self.overbought and z >= self.overbought:
                # Just entered overbought territory from below
                cross = 'extreme_overbought_cross'
            elif prev_z <= 0 < z:
                # Re-entered the mean from below
                cross = 'bullish_cross'
            elif prev_z >= 0 > z:
                # Re-entered the mean from above
                cross = 'bearish_cross'

        return {
            'zscore': z,
            'mean': mean,
            'stdev': std,
            'signal': signal,
            'cross': cross,
        }
