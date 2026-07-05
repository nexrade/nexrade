"""
DEMA / TEMA (Double / Triple Exponential Moving Average)

DEMA = 2 * EMA(close, n) - EMA(EMA(close, n), n)
    = Patrick Mulloy's reduction-of-lag MA. Removes much of the lag
    intrinsic to a single EMA while keeping the smoothing benefit.

TEMA = 3 * EMA1 - 3 * EMA2 + EMA3
     where EMA2 = EMA(EMA1, n), EMA3 = EMA(EMA2, n)
    = Even stronger lag reduction than DEMA, at the cost of a noisier
    output. Useful for fast trend detection.

Both are SMA-seeded for stability (same convention as the package's
plain `EMA` and `TRIX`).
"""


class DEMA:
    """
    Calculate Double Exponential Moving Average (DEMA).

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        dema = DEMA(period=20)
        latest = dema.calculate_single(klines)
    """

    def __init__(self, period=20):
        """Args:
            period: EMA lookback (default 20).
        """
        if period < 2:
            raise ValueError("DEMA period must be >= 2")
        self.period = int(period)

    def _ema_series(self, values):
        """
        SMA-seeded EMA aligned with `values` (None in the warmup region).
        Length == len(values).
        """
        n = len(values)
        if n < self.period:
            return [None] * n

        k = 2.0 / (self.period + 1.0)
        seed = sum(values[:self.period]) / self.period
        out = [None] * (self.period - 1) + [seed]
        prev = seed
        for i in range(self.period, n):
            prev = (values[i] - prev) * k + prev
            out.append(prev)
        return out

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, dema_value] (or [] if insufficient data).
            First DEMA bar is at index 2*(period-1) — needs EMA seed
            (period-1 bars) plus EMA-of-EMA seed (another period-1 bars).
        """
        if not klines or len(klines) < 2 * self.period - 1:
            return []

        closes = [float(k[4]) for k in klines]
        ema1 = self._ema_series(closes)
        ema2 = self._ema_series([v for v in ema1 if v is not None])

        # Map ema2 (length = n - (period-1)) back to full-length indices.
        first_valid = self.period - 1
        ema2_aligned = [None] * len(klines)
        for j, v in enumerate(ema2):
            idx = first_valid + j
            if idx < len(klines):
                ema2_aligned[idx] = v

        result = []
        for i in range(2 * self.period - 2, len(klines)):
            if ema1[i] is None or ema2_aligned[i] is None:
                continue
            dema = 2.0 * ema1[i] - ema2_aligned[i]
            result.append([klines[i][0], dema])
        return result

    def calculate_single(self, klines):
        """Returns the latest DEMA value (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0


class TEMA:
    """
    Calculate Triple Exponential Moving Average (TEMA).

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        tema = TEMA(period=20)
        latest = tema.calculate_single(klines)
    """

    def __init__(self, period=20):
        """Args:
            period: EMA lookback (default 20).
        """
        if period < 2:
            raise ValueError("TEMA period must be >= 2")
        self.period = int(period)

    def _ema_series(self, values):
        """SMA-seeded EMA aligned with `values` (None in warmup)."""
        n = len(values)
        if n < self.period:
            return [None] * n

        k = 2.0 / (self.period + 1.0)
        seed = sum(values[:self.period]) / self.period
        out = [None] * (self.period - 1) + [seed]
        prev = seed
        for i in range(self.period, n):
            prev = (values[i] - prev) * k + prev
            out.append(prev)
        return out

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, tema_value] (or [] if insufficient data).
            First TEMA bar is at index 3*(period-1) — three EMA seeds
            (one per EMA layer) are needed.
        """
        first_idx = 3 * (self.period - 1)
        if not klines or len(klines) < first_idx + 1:
            return []

        closes = [float(k[4]) for k in klines]
        ema1 = self._ema_series(closes)
        ema2_clean = [v for v in ema1 if v is not None]
        ema2_full = self._ema_series(ema2_clean)
        ema3_clean = [v for v in ema2_full if v is not None]
        ema3_full = self._ema_series(ema3_clean)

        # ema2_full and ema3_full are aligned with their respective input
        # series; map them back to the original kline index space so the
        # three EMAs can be combined at each bar.
        ema2_aligned = self._align(ema2_full, 2 * (self.period - 1), len(klines))
        ema3_aligned = self._align(ema3_full, first_idx, len(klines))

        result = []
        for i in range(first_idx, len(klines)):
            if ema1[i] is None or ema2_aligned[i] is None or ema3_aligned[i] is None:
                continue
            tema = 3.0 * ema1[i] - 3.0 * ema2_aligned[i] + ema3_aligned[i]
            result.append([klines[i][0], tema])
        return result

    @staticmethod
    def _align(ema_list, first_index, total_length):
        """Place an EMA result back into the original kline-length index space."""
        out = [None] * total_length
        for j, v in enumerate(ema_list):
            idx = first_index + j
            if idx < total_length:
                out[idx] = v
        return out

    def calculate_single(self, klines):
        """Returns the latest TEMA value (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0
