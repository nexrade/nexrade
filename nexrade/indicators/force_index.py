"""
Force Index (Alexander Elder's volume-price momentum)

Combines price change and volume into a single oscillating indicator:

    Force_t = (Close_t - Close_{t-1}) * Volume_t
    smoothed Force = EMA(Force, n)

Interpretation:
    Positive Force              → buyers in control (price up + volume)
    Negative Force              → sellers in control (price down + volume)
    Force crossing zero          → momentum shift
    Divergence with price        → trend weakening
    Smoothed Force < 0           → short-term bearish flow dominates

Common Elder's setting is a 13-period EMA of raw Force. Short smoothing
(2-3) gives a faster signal; long smoothing (20-30) is trend-grade.
"""


class ForceIndex:
    """
    Calculate the Force Index with EMA smoothing.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        fi = ForceIndex(period=13)
        latest = fi.calculate_single(klines)
    """

    def __init__(self, period=13):
        """Args:
            period: EMA smoothing period over raw Force values (default 13).
        """
        if period < 1:
            raise ValueError("ForceIndex period must be >= 1")
        self.period = int(period)

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, force_value] (EMA of raw Force).
            First bar: raw Force = (close[0] - close[0]) * volume = 0 by
            construction. We seed the EMA with the first non-zero Force to
            avoid the EMA being pulled toward zero by a synthetic 0 seed.
        """
        if not klines or len(klines) < self.period + 1:
            return []

        # Build raw Force series. Force[0] is 0 (no prior close).
        closes = [float(k[4]) for k in klines]
        volumes = [float(k[5]) for k in klines]

        raw = [0.0]
        for i in range(1, len(closes)):
            raw.append((closes[i] - closes[i - 1]) * volumes[i])

        # EMA-seeded smoothing. Skip the initial 0 by finding the first
        # non-zero raw Force and seeding from there.
        first_nonzero = 0
        for i, v in enumerate(raw):
            if v != 0.0:
                first_nonzero = i
                break

        if first_nonzero + self.period > len(raw):
            return []

        seed = sum(raw[first_nonzero:first_nonzero + self.period]) / self.period
        k = 2.0 / (self.period + 1.0)

        result = []
        # Emit nothing for the leading zero bar; first output is the seed.
        prev_ema = seed
        result.append([klines[first_nonzero + self.period - 1][0], prev_ema])
        for i in range(first_nonzero + self.period, len(raw)):
            prev_ema = (raw[i] - prev_ema) * k + prev_ema
            result.append([klines[i][0], prev_ema])
        return result

    def calculate_single(self, klines):
        """Returns the latest Force Index value (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0
