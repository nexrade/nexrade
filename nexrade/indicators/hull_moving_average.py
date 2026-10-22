"""
Hull Moving Average (HMA) indicator

Alan Hull's moving average designed for low lag without smoothing-induced
overshoot. The standard formula:

    HMA(n) = WMA( 2 * WMA(n/2) − WMA(n),  sqrt(n) )

Where WMA is a linearly-weighted moving average:
    WMA_k = Σ( (i+1) * price[k-period+1+i] ) / Σ(1..period)
          = (price[k-period+1]*1 + price[k-period+2]*2 + ... + price[k]*period) / sum_1_to_n

The intermediate series `2*WMA(n/2) − WMA(n)` is then smoothed again with
a WMA of length sqrt(n), which dramatically reduces lag while keeping the
output smooth.

Notes:
    n should be even so n/2 and sqrt(n) are clean integers. We round n/2
    up and sqrt(n) down so HMA still works for odd n, but even n is
    recommended.
"""


def _wma(values, period):
    """
    Weighted Moving Average for the last `period` values of `values`.

    Linear weights: most recent value gets weight `period`, oldest gets 1.
    Returns None if there aren't enough values.
    """
    if len(values) < period or period <= 0:
        return None
    window = values[-period:]
    # weight i = (period - i) ... actually most-recent is highest weight.
    # window[0] is oldest → weight 1; window[-1] is newest → weight period.
    weighted_sum = 0.0
    weight_total = 0
    for i, v in enumerate(window):
        weighted_sum += (i + 1) * v
        weight_total += (i + 1)
    return weighted_sum / weight_total if weight_total else None


def _wma_prefix(closes):
    """Prefix sums of closes and index-weighted closes, in increasing index
    order. Used by ``_rolling_wma`` for O(1) per-bar WMA."""
    n = len(closes)
    P = [0.0] * (n + 1)
    WP = [0.0] * (n + 1)
    for i, v in enumerate(closes):
        P[i + 1] = P[i] + v
        WP[i + 1] = WP[i] + (i + 1) * v
    return P, WP


def _rolling_wma(closes, period):
    """O(n) WMA series aligned with ``closes`` (None in warmup).

    Numerically identical to calling ``_wma(closes[i+1-period:i+1], period)``
    for every i, because the weighted sum is decomposed into prefix sums
    accumulated in the same (oldest->newest) order as the original loop.
    """
    n = len(closes)
    out = [None] * n
    if period <= 0 or n < period:
        return out
    P, WP = _wma_prefix(closes)
    denom = period * (period + 1) // 2
    for i in range(period - 1, n):
        a = i + 1 - period   # window start index
        b = i + 1            # window end (exclusive)
        weighted = (WP[b] - WP[a]) - a * (P[b] - P[a])
        out[i] = weighted / denom
    return out


class HullMovingAverage:
    """
    Calculate Hull Moving Average from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        hma = HullMovingAverage(period=20)
        v = hma.calculate_single(klines)
        # {'hma': 67891.5, 'wma_half': 67880.2, 'wma_full': 67840.1,
        #  'raw_hma': 67920.3}
    """

    def __init__(self, period=20):
        """
        Args:
            period: Lookback for the full WMA (default 20). Should be even
                    so n/2 is integer; the code adapts for odd n by
                    rounding up. Must be >= 4 — the canonical Hull formula
                    requires sqrt(period) >= 2 to retain its smoothing;
                    smaller periods degenerate to no smoothing at all.
        """
        if period < 4:
            raise ValueError("HullMovingAverage period must be >= 4 "
                             "(the formula requires sqrt(period) >= 2)")
        self.period = int(period)
        self._half_period = (self.period + 1) // 2   # ceil(period/2)
        self._sqrt_period = max(1, int(self.period ** 0.5))

    # ----------------------------------------------------------------- internals

    def _raw_series(self, closes):
        """
        Compute the intermediate series `2*WMA(n/2) - WMA(n)` and the final
        WMA(sqrt(n)) over it. Both lists are aligned with `closes` (None
        in the warmup region).

        Returns:
            (raw_hma_list, final_hma_list) — same length as closes.
        """
        n = len(closes)
        half = self._half_period
        full = self.period
        sqrt_p = self._sqrt_period

        # First pass: rolling WMA(n/2) and WMA(n) in O(n) total.
        wma_half_list = _rolling_wma(closes, half)
        wma_full_list = _rolling_wma(closes, full)

        # Intermediate: raw = 2 * wma_half - wma_full, dropping Nones
        raw_series = []
        raw_index = []  # original indices that produced each raw value
        for i in range(n):
            h = wma_half_list[i]
            f = wma_full_list[i]
            if h is not None and f is not None:
                raw_series.append(2.0 * h - f)
                raw_index.append(i)

        # Final HMA = rolling WMA(sqrt(n)) over the raw series.
        # Map raw_series positions back to original indices.
        final_hma_list = [None] * n
        if len(raw_series) >= sqrt_p:
            rolled = _rolling_wma(raw_series, sqrt_p)
            for j in range(sqrt_p - 1, len(raw_series)):
                final_hma_list[raw_index[j]] = rolled[j]
        return wma_half_list, wma_full_list, final_hma_list

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate HMA history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, hma, raw_hma, wma_half, wma_full] or empty
            list if insufficient data.
        """
        if not klines or len(klines) < self.period + self._sqrt_period - 1:
            return []

        closes = [float(k[4]) for k in klines]
        wma_half_list, wma_full_list, final_hma_list = self._raw_series(closes)

        result = []
        for i in range(len(klines)):
            h = final_hma_list[i]
            if h is None:
                continue
            raw = 2.0 * wma_half_list[i] - wma_full_list[i] \
                if wma_half_list[i] is not None and wma_full_list[i] is not None else h
            result.append([klines[i][0], h, raw, wma_half_list[i], wma_full_list[i]])
        return result

    def calculate_single(self, klines):
        """
        Return the latest HMA values plus intermediates for inspection.

        Returns:
            dict with keys:
              - hma: float (the Hull value at the latest bar; 0 if insufficient)
              - raw_hma: float (2*WMA_half - WMA_full at the latest bar)
              - wma_half: float (latest WMA(n/2))
              - wma_full: float (latest WMA(n))
        """
        empty = {'hma': 0, 'raw_hma': 0, 'wma_half': 0, 'wma_full': 0}
        history = self.calculate(klines)
        if not history:
            return empty
        ts, hma, raw, half, full = history[-1]
        return {'hma': hma, 'raw_hma': raw, 'wma_half': half, 'wma_full': full}

    # ----------------------------------------------------------------- helpers

    def is_above(self, klines):
        """
        Convenience: return True if the latest close is above the latest HMA.
        """
        if not klines:
            return False
        try:
            close = float(klines[-1][4])
        except (TypeError, ValueError, IndexError):
            return False
        s = self.calculate_single(klines)
        if s['hma'] == 0:
            return False
        return close > s['hma']


class WMA:
    """
    Standalone Weighted Moving Average (linear weights, newest = highest).

    Useful on its own and as the building block for HMA. Same input/output
    contract as `EMA`/`SMA` in this package.

    Usage:
        wma = WMA(period=20)
        v = wma.calculate_single(klines)
    """

    def __init__(self, period=20):
        if period < 1:
            raise ValueError("WMA period must be >= 1")
        self.period = int(period)

    def calculate(self, klines):
        if not klines or len(klines) < self.period:
            return []
        result = []
        closes = [float(k[4]) for k in klines]
        rolled = _rolling_wma(closes, self.period)
        for i in range(self.period - 1, len(closes)):
            value = rolled[i]
            if value is not None:
                result.append([klines[i][0], value])
        return result

    def calculate_single(self, klines):
        history = self.calculate(klines)
        return history[-1][1] if history else 0