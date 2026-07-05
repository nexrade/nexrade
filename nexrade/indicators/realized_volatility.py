"""
Realized volatility estimators (OHLC / HL based)

These three estimators use more of each bar's information than a plain
stdev-of-returns. All return an *un-annualized* per-bar variance estimate
(use `math.sqrt(...)` for vol and multiply by `sqrt(periods_per_year)`
for annualized vol).

Garman-Klass (1980):
    Uses OHLC. Most efficient estimator for assets that trade 24/7 with
    no overnight gaps. The most-cited "all-purpose" range estimator.
        var = 0.5 * (ln(H/L))^2
            - (2*ln(2) - 1) * (ln(C/O))^2

Parkinson (1980):
    Uses only the high/low range. Robust to overnight gaps, but throws
    away most of the bar's information.
        var = (1 / (4 * ln(2))) * (ln(H/L))^2

Garman-Klass is the better default for crypto (no overnight gaps);
Parkinson is the conservative fallback when open/close are missing or
unreliable.
"""


import math


class GarmanKlassVolatility:
    """
    Calculate the Garman-Klass realized variance from OHLC klines.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        gk = GarmanKlassVolatility(period=20, annualize=True, periods_per_year=8760)
        latest = gk.calculate_single(klines)
    """

    def __init__(self, period=20, annualize=False, periods_per_year=365):
        """Args:
            period: Window size in bars (default 20).
            annualize: If True, multiply the result by sqrt(periods_per_year)
                       and return volatility (not variance).
            periods_per_year: Bars per year for annualization
                                (default 365; for hourly data use 8760,
                                for 5-min data use ~105120).
        """
        if period < 2:
            raise ValueError("GarmanKlassVolatility period must be >= 2")
        self.period = int(period)
        self.annualize = bool(annualize)
        self.periods_per_year = float(periods_per_year)

    def _per_bar_variance(self, klines):
        """
        Yield (timestamp, per-bar variance) tuples for each bar with
        well-formed OHLC.

        The Garman-Klass estimator is a per-bar quantity, so we compute
        it for every bar independently. The rolling variance in
        `calculate()` is just the mean of those per-bar values over
        the window.
        """
        for k in klines:
            try:
                o = float(k[1])
                h = float(k[2])
                l = float(k[3])
                c = float(k[4])
            except (TypeError, ValueError, IndexError):
                continue
            if h <= 0 or l <= 0 or o <= 0 or c <= 0 or h < l:
                # Invalid bar (zero/negative prices or H < L) — skip.
                # The Garman-Klass formula requires strictly positive
                # prices for the log terms.
                continue
            ln_hl = math.log(h / l)
            ln_co = math.log(c / o)
            var = 0.5 * ln_hl * ln_hl - (2.0 * math.log(2.0) - 1.0) * ln_co * ln_co
            # Variance must be non-negative; clamp tiny floating-point
            # negative values to zero. Real Garman-Klass with realistic
            # OHLC is always non-negative in practice.
            if var < 0.0:
                var = 0.0
            yield k[0], var

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, ...].

        Returns:
            List of [timestamp, gk_value] — at each bar, the rolling
            mean of per-bar Garman-Klass variance over the prior
            `period` bars (inclusive of the current bar).
        """
        if not klines or len(klines) < self.period:
            return []

        per_bar = list(self._per_bar_variance(klines))
        if len(per_bar) < self.period:
            return []

        result = []
        window_sum = sum(v for _, v in per_bar[:self.period])
        scale = math.sqrt(self.periods_per_year) if self.annualize else 1.0
        first_ts, _ = per_bar[self.period - 1]
        result.append([first_ts, math.sqrt(window_sum / self.period) * scale])

        for i in range(self.period, len(per_bar)):
            ts, v = per_bar[i]
            window_sum += v - per_bar[i - self.period][1]
            result.append([ts, math.sqrt(window_sum / self.period) * scale])
        return result

    def calculate_single(self, klines):
        """Returns the latest Garman-Klass volatility (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0


class ParkinsonVolatility:
    """
    Calculate the Parkinson realized variance from HL klines.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        p = ParkinsonVolatility(period=20, annualize=True, periods_per_year=8760)
        latest = p.calculate_single(klines)
    """

    def __init__(self, period=20, annualize=False, periods_per_year=365):
        """Args:
            period: Window size in bars (default 20).
            annualize: If True, multiply the result by sqrt(periods_per_year)
                       and return volatility (not variance).
            periods_per_year: Bars per year for annualization.
        """
        if period < 2:
            raise ValueError("ParkinsonVolatility period must be >= 2")
        self.period = int(period)
        self.annualize = bool(annualize)
        self.periods_per_year = float(periods_per_year)
        # 1 / (4 * ln(2)) is the standard Parkinson constant — precompute.
        self._inv_4ln2 = 1.0 / (4.0 * math.log(2.0))

    def _per_bar_variance(self, klines):
        """Yield (timestamp, per-bar Parkinson variance) for well-formed bars."""
        for k in klines:
            try:
                h = float(k[2])
                l = float(k[3])
            except (TypeError, ValueError, IndexError):
                continue
            if h <= 0 or l <= 0 or h < l:
                continue
            ln_hl = math.log(h / l)
            var = self._inv_4ln2 * ln_hl * ln_hl
            if var < 0.0:
                var = 0.0
            yield k[0], var

    def calculate(self, klines):
        """See GarmanKlassVolatility for the shape of the return."""
        if not klines or len(klines) < self.period:
            return []

        per_bar = list(self._per_bar_variance(klines))
        if len(per_bar) < self.period:
            return []

        result = []
        window_sum = sum(v for _, v in per_bar[:self.period])
        scale = math.sqrt(self.periods_per_year) if self.annualize else 1.0
        first_ts, _ = per_bar[self.period - 1]
        result.append([first_ts, math.sqrt(window_sum / self.period) * scale])

        for i in range(self.period, len(per_bar)):
            ts, v = per_bar[i]
            window_sum += v - per_bar[i - self.period][1]
            result.append([ts, math.sqrt(window_sum / self.period) * scale])
        return result

    def calculate_single(self, klines):
        """Returns the latest Parkinson volatility (0.0 if insufficient data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0
