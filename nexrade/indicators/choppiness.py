"""
Choppiness Index (Bill Dreiss / E.W. Dreiss)

A 0–100 regime classifier that compares the cumulative True Range over a
window to the total range covered in that same window. Pure-trend
markets compress the range relative to the path travelled, so the index
nears 100; pure chop expands the range while barely moving, so the index
nears 0.

    ATR_sum  = sum(TR_i, i = t-period+1 .. t)
    Range    = HighestHigh(t-period+1 .. t) - LowestLow(t-period+1 .. t)
    CI_t     = 100 * ln(ATR_sum / Range) / ln(period)

Reading:
    CI > 61.8  → strong trend (E.W. Dreiss's "trending" threshold)
    CI < 38.2  → strong chop (consolidation)
    Otherwise  → mixed regime

Pairs naturally with ADX, Squeeze, and Hurst-style regime filters.
"""


import math


class ChoppinessIndex:
    """
    Calculate the Choppiness Index.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        ci = ChoppinessIndex(period=14)
        latest = ci.calculate_single(klines)
    """

    def __init__(self, period=14):
        """Args:
            period: Lookback window (default 14).
        """
        if period < 2:
            raise ValueError("ChoppinessIndex period must be >= 2")
        self.period = int(period)
        # log(period) is constant — precompute once to avoid
        # recomputing on every bar.
        self._log_period = math.log(self.period)

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, ci_value] (or [] if insufficient data).
            First bar is at index `period` (needs `period` TRs).
        """
        if not klines or len(klines) < self.period + 1:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        # Pre-compute True Range for every bar after the first.
        tr = [0.0]
        for i in range(1, len(klines)):
            high = highs[i]
            low = lows[i]
            prev_close = closes[i - 1]
            tr.append(max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close),
            ))

        result = []
        for i in range(self.period, len(klines)):
            window = slice(i - self.period + 1, i + 1)
            atr_sum = sum(tr[window])
            range_window = max(highs[window]) - min(lows[window])
            if range_window <= 0 or atr_sum <= 0:
                # No range / no TR means prices were flat — treat as
                # perfectly "choppy" (numerator collapses to zero) and
                # define the index as 0. This matches the visual intuition
                # of "price is not moving".
                result.append([klines[i][0], 0.0])
                continue
            ci = 100.0 * math.log(atr_sum / range_window) / self._log_period
            # Clamp to [0, 100] for safety — the formula is theoretically
            # bounded but floating-point noise can push it slightly out.
            if ci < 0.0:
                ci = 0.0
            elif ci > 100.0:
                ci = 100.0
            result.append([klines[i][0], ci])
        return result

    def calculate_single(self, klines):
        """Returns the latest Choppiness Index value (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0
