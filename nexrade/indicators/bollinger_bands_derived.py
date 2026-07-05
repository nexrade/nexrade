"""
BollingerBandsDerived — %B and bandwidth from a single Bollinger pass.

%B and bandwidth are the two textbook derived signals on top of a
Bollinger band. They are useful enough that every Bollinger-based
strategy ends up needing them, so the derivation is first-class here
rather than being left to the caller:

    mean     = sum(window) / period
    pop_var  = max(0, sumsq(window) / period − mean²)        # population std-dev
    std      = sqrt(pop_var)
    upper    = mean + std_dev * std
    lower    = mean − std_dev * std
    span     = upper − lower

    pct_b    = (close − lower) / span            if span > 0 else 0
    bandwidth= span / mean * 100                 if mean > 0 else 0
    squeeze  = bandwidth < bandwidth_squeeze_pct

Interpretation:
    pct_b  ≈ 0.5  → close on the midline (the rolling mean)
    pct_b  > 1    → close above the upper band (overbought mean-reversion zone)
    pct_b  < 0    → close below the lower band (oversold mean-reversion zone)
    bandwidth    → (upper − lower) / middle × 100 — drops in squeezes
                   (low-vol regime, expansion imminent) and rises during
                   expansion (trending regime).

The rolling sum-of-squares recurrence is identical to `BollingerBands`
([nexrade/indicators/bb.py](nexrade/indicators/bb.py)) so the band math
matches to floating-point precision — single pass, both signals.
"""


class BollingerBandsDerived:
    """
    Calculate %B and bandwidth from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        bb = BollingerBandsDerived(period=20, std_dev=2)
        v = bb.calculate_single(klines)
        # {
        #   'pct_b':     0.62,        # close position within band; ~0=lower, ~0.5=middle, ~1=upper
        #   'bandwidth': 3.41,        # (upper - lower) / middle × 100
        #   'squeeze_on': False,      # True when bandwidth < bandwidth_squeeze_pct
        #   'signal':    'neutral',   # 'overbought' | 'oversold' | 'neutral'
        #   'cross':     'none',
        #                  # 'bullish_cross' | 'bearish_cross'
        #                  # | 'extreme_overbought_cross' | 'extreme_oversold_cross'
        #                  # | 'none'
        # }

        if v['signal'] == 'overbought':
            print("%B > 1 — price above upper band, mean-reversion sell zone")
        elif v['signal'] == 'oversold':
            print("%B < 0 — price below lower band, mean-reversion buy zone")
        if v['squeeze_on']:
            print("Bandwidth squeeze — expansion likely")
    """

    VALID_SIGNALS = ('overbought', 'oversold', 'neutral')
    VALID_CROSSES = (
        'bullish_cross',
        'bearish_cross',
        'extreme_overbought_cross',
        'extreme_oversold_cross',
        'none',
    )

    def __init__(self, period=20, std_dev=2, overbought=1.0, oversold=0.0,
                 bandwidth_squeeze_pct=2.0):
        """
        Args:
            period:               Lookback in bars (default 20, mirrors `BollingerBands`).
            std_dev:              Number of standard deviations for the band
                                  width (default 2).
            overbought:           %B threshold above which `signal` is
                                  'overbought' and a downward cross is
                                  `extreme_overbought_cross` (default 1.0).
            oversold:             %B threshold below which `signal` is
                                  'oversold' and an upward cross is
                                  `extreme_oversold_cross` (default 0.0).
            bandwidth_squeeze_pct: Bandwidth % below which `squeeze_on` is True
                                  (default 2.0). Set to 0 to disable.
        """
        if period < 2:
            raise ValueError("BollingerBandsDerived period must be >= 2")
        if oversold >= overbought:
            raise ValueError(
                "BollingerBandsDerived oversold threshold must be < overbought threshold"
            )
        if bandwidth_squeeze_pct < 0:
            raise ValueError(
                "BollingerBandsDerived bandwidth_squeeze_pct must be >= 0"
            )

        self.period = int(period)
        self.std_dev = float(std_dev)
        self.overbought = float(overbought)
        self.oversold = float(oversold)
        self.bandwidth_squeeze_pct = float(bandwidth_squeeze_pct)

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate %B and bandwidth history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, pct_b, bandwidth, squeeze_on] aligned with
            ``klines[i]`` for ``i >= period - 1``. Empty list when
            ``len(klines) < period``.
        """
        if not klines or len(klines) < self.period:
            return []

        p = self.period
        std_dev = self.std_dev
        squeeze_threshold = self.bandwidth_squeeze_pct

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
            pop_var = max(0.0, window_sumsq / p - mean * mean)
            std = pop_var ** 0.5

            upper = mean + std_dev * std
            lower = mean - std_dev * std
            span = upper - lower

            # %B = (close - lower) / (upper - lower). When span == 0
            # (constant-price window) the position is undefined; default
            # to 0.5 (the midline) rather than NaN — a degenerate window
            # has no directional information.
            if span > 0:
                pct_b = (float(klines[i][4]) - lower) / span
            else:
                pct_b = 0.5

            # Bandwidth = (upper - lower) / middle × 100. When mean == 0
            # we have no scale to compare to; default to 0.
            if mean > 0:
                bandwidth = span / mean * 100.0
            else:
                bandwidth = 0.0

            squeeze_on = (squeeze_threshold > 0
                          and bandwidth < squeeze_threshold)

            result.append([klines[i][0], pct_b, bandwidth, squeeze_on])

        return result

    def calculate_single(self, klines):
        """
        Return the latest %B, bandwidth, and crossover signal.

        Returns:
            dict with keys:
              - pct_b:      float (close position within band, default 0)
              - bandwidth:  float ((upper - lower) / middle × 100, default 0)
              - squeeze_on: bool (bandwidth < squeeze threshold, default False)
              - signal:     'overbought' | 'oversold' | 'neutral'
                            (vs `overbought` / `oversold` thresholds)
              - cross:      'bullish_cross' | 'bearish_cross'
                            | 'extreme_overbought_cross' | 'extreme_oversold_cross'
                            | 'none'
                            (crossover detected against the immediately
                            previous bar; back-to-back bars are required)
            Safe defaults (0, 0, False, 'neutral', 'none') on empty / short input.
        """
        empty = {
            'pct_b': 0.0, 'bandwidth': 0.0, 'squeeze_on': False,
            'signal': 'neutral', 'cross': 'none',
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, pct_b, bandwidth, squeeze_on = history[-1]

        if pct_b >= self.overbought:
            signal = 'overbought'
        elif pct_b <= self.oversold:
            signal = 'oversold'
        else:
            signal = 'neutral'

        # Crossover detection. Extreme crosses detect ENTRY into the
        # extreme zone (price has just breached the upper/lower band);
        # midline crosses detect re-entry through the 0.5 mean. When
        # both fire on the same bar, extreme takes precedence — it's
        # the actionable mean-reversion trigger.
        cross = 'none'
        if len(history) >= 2:
            prev_pb = history[-2][1]
            if prev_pb > self.oversold and pct_b <= self.oversold:
                # Just entered oversold territory from above
                cross = 'extreme_oversold_cross'
            elif prev_pb < self.overbought and pct_b >= self.overbought:
                # Just entered overbought territory from below
                cross = 'extreme_overbought_cross'
            elif prev_pb <= 0.5 < pct_b:
                # Re-crossed the midline up
                cross = 'bullish_cross'
            elif prev_pb >= 0.5 > pct_b:
                # Re-crossed the midline down
                cross = 'bearish_cross'

        return {
            'pct_b': pct_b,
            'bandwidth': bandwidth,
            'squeeze_on': squeeze_on,
            'signal': signal,
            'cross': cross,
        }