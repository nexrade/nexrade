"""
Rolling Beta (CAPM-style)

Beta of one asset's returns against a reference asset's returns over a
rolling window. The classic CAPM regression slope:

    beta_t = Cov(R_target, R_ref) / Var(R_ref)

Where R_target and R_ref are simple arithmetic returns (close-to-close
pct change). For crypto pairs, the reference is typically BTC or USDT;
the result tells you how much the target moves per unit move of the
reference.

    beta ≈ 1.0  → target tracks the reference.
    beta > 1.0  → target amplifies reference moves (leveraged).
    beta < 0.0  → target moves opposite the reference (hedge).

Input contract: two kline series for the same symbol/timeframe,
aligned by timestamp. Both are accepted as the standard
get_kline_normalize() format — List[[ts, o, h, l, c, v, qv, n], ...].
The two lists are aligned by their common timestamps before beta is
computed. Non-overlapping bars are ignored.
"""


class Beta:
    """
    Calculate the rolling beta of one asset against a reference.

    Usage:
        target = exchange.get_kline_normalize('ETHUSDT', '1h', limit=200)
        ref    = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        b = Beta(period=20)
        latest = b.calculate_single(target, ref)
    """

    def __init__(self, period=20):
        """Args:
            period: Rolling window in bars (default 20).
        """
        if period < 2:
            raise ValueError("Beta period must be >= 2")
        self.period = int(period)

    def _align_by_timestamp(self, a, b):
        """
        Inner-join two kline lists on timestamp and return a single
        list of `(timestamp, a_close, b_close)` tuples. Returns an empty
        list if either input is empty or no timestamps overlap.

        The return type is *always* a list — never a tuple — so the
        `if not joined: return []` check downstream is reliable
        (an empty tuple would be falsy too but would crash on
        `row[1]` access; an empty list is consistent with the rest
        of the calculation).
        """
        if not a or not b:
            return []

        b_by_ts = {}
        for k in b:
            try:
                ts = int(k[0])
                c = float(k[4])
            except (TypeError, ValueError, IndexError):
                continue
            b_by_ts[ts] = c

        joined = []
        for k in a:
            try:
                ts = int(k[0])
                c = float(k[4])
            except (TypeError, ValueError, IndexError):
                continue
            if ts in b_by_ts:
                joined.append((ts, c, b_by_ts[ts]))
        return joined

    @staticmethod
    def _returns(prices):
        """
        Simple arithmetic returns: (p_t - p_{t-1}) / p_{t-1}.

        Returns an empty list if any prior price is 0 (would divide
        by zero). Callers should treat empty returns as "no signal".
        """
        out = []
        for i in range(1, len(prices)):
            prev = prices[i - 1]
            if prev == 0:
                return []
            out.append((prices[i] - prev) / prev)
        return out

    @staticmethod
    def _window_beta(a_returns, b_returns):
        """
        Compute beta = cov(a, b) / var(b) for two equal-length return
        series. Returns 0.0 if variance of b is zero (no reference
        movement → beta is undefined).
        """
        n = len(a_returns)
        if n < 2:
            return 0.0

        a_mean = sum(a_returns) / n
        b_mean = sum(b_returns) / n

        cov = 0.0
        var_b = 0.0
        for i in range(n):
            da = a_returns[i] - a_mean
            db = b_returns[i] - b_mean
            cov += da * db
            var_b += db * db

        if var_b == 0.0:
            return 0.0
        return cov / var_b

    def calculate(self, target_klines, ref_klines):
        """
        Args:
            target_klines: Klines for the asset being measured.
            ref_klines:    Klines for the reference (e.g. BTC).

        Returns:
            List of [timestamp, beta_value] — one per bar of the
            aligned series starting once `period` returns are available
            (i.e. `period + 1` aligned closes).

            Empty list if either input is empty, the series don't
            overlap, or there isn't enough data.
        """
        joined = self._align_by_timestamp(target_klines, ref_klines)
        if not joined:
            return []

        a_closes = [row[1] for row in joined]
        b_closes = [row[2] for row in joined]
        a_returns = self._returns(a_closes)
        b_returns = self._returns(b_closes)

        if not a_returns or len(a_returns) < self.period:
            return []

        result = []
        # Return i is realized at the timestamp of closes[i + 1] in
        # the joined list, which is joined[i + 1][0].
        for i in range(self.period - 1, len(a_returns)):
            a_window = a_returns[i - self.period + 1:i + 1]
            b_window = b_returns[i - self.period + 1:i + 1]
            beta = self._window_beta(a_window, b_window)
            result.append([joined[i + 1][0], beta])
        return result

    def calculate_single(self, target_klines, ref_klines):
        """
        Returns the latest beta value (0.0 if insufficient data).

        For full statistics (R², alpha, etc.) call `calculate()` and
        inspect the full series — this is just the latest scalar.
        """
        history = self.calculate(target_klines, ref_klines)
        return history[-1][1] if history else 0.0
