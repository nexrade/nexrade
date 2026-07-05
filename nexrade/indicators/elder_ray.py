"""
Elder's Ray (Bull Power / Bear Power)

Elder's interpretation of price action relative to a smoothing average:

    EMA_t     = EMA(close, period)
    BullPower = High_t  - EMA_t   (how far price pokes above the trend)
    BearPower = Low_t   - EMA_t   (how far price dips below the trend)

Both are signed:
    BullPower > 0  → highs are above the EMA (buyers pushing)
    BullPower < 0  → even the highs sit below the EMA (weak)
    BearPower < 0  → lows are below the EMA (sellers pushing)
    BearPower > 0  → even the lows stay above the EMA (strong)

Combined reads:
    BullPower > 0 AND BearPower rising from negative
        → trend up, buyers strengthening.
    BullPower < 0 AND BearPower falling further
        → trend down, sellers strengthening.
    BullPower > 0 AND BearPower > 0
        → bar fully above the EMA (strongest up bar).
    BullPower < 0 AND BearPower < 0
        → bar fully below the EMA (strongest down bar).

Common Elder's setting is a 13-period EMA.
"""


class ElderRay:
    """
    Calculate Elder's Ray Index (Bull Power / Bear Power).

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        er = ElderRay(period=13)
        v = er.calculate_single(klines)
        # {'bull_power': ..., 'bear_power': ..., 'ema': ...}
    """

    def __init__(self, period=13):
        """Args:
            period: EMA period for the smoothing baseline (default 13).
        """
        if period < 2:
            raise ValueError("ElderRay period must be >= 2")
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
            List of [timestamp, bull_power, bear_power, ema] or [].
            EMA / bull / bear all share the same timestamp.
        """
        if not klines or len(klines) < self.period:
            return []

        closes = [float(k[4]) for k in klines]
        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        ema = self._ema_series(closes)

        result = []
        for i in range(self.period - 1, len(klines)):
            e = ema[i]
            if e is None:
                continue
            result.append([
                klines[i][0],
                highs[i] - e,
                lows[i] - e,
                e,
            ])
        return result

    def calculate_single(self, klines):
        """
        Returns the latest Elder Ray values.

        Dict: {'bull_power': float, 'bear_power': float, 'ema': float}.
        All 0.0 if insufficient data.
        """
        empty = {'bull_power': 0.0, 'bear_power': 0.0, 'ema': 0.0}
        history = self.calculate(klines)
        if not history:
            return empty
        ts, bull, bear, ema = history[-1]
        return {'bull_power': bull, 'bear_power': bear, 'ema': ema}
