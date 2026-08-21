"""
Power Law — fat-tail risk of the return distribution.

Financial returns are NOT Gaussian; their tails follow a power law
``P(|r| > x) ~ x^(-alpha)``. The tail exponent ``alpha`` measures how fat
the tails are:

* ``alpha`` LOW  (< ~2.5) → very fat tails: extreme moves happen far more
  often than a bell curve predicts. High crash / liquidation risk.
* ``alpha`` HIGH (> ~4)   → thin tails: moves behave more tamely.

We estimate ``alpha`` with the **Hill estimator** on the largest absolute
returns (the standard tool for power-law tails) and also report excess
kurtosis as a complementary fat-tail reading. Use this to size risk: a
low tail exponent means your stop-loss assumptions are more likely to be
jumped.

Input contract (from get_kline_normalize):
    klines = [[timestamp, open, high, low, close, volume,
               quote_volume, trades_count], ...]
"""


class PowerLaw:
    """
    Estimate the power-law tail exponent of the return distribution.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=300)
        pl = PowerLaw(tail_fraction=0.1)
        result = pl.calculate(klines)
        # {
        #   'tail_exponent':    2.31,   # Hill alpha; lower = fatter tails
        #   'excess_kurtosis':  4.8,    # >0 = fatter than normal
        #   'tail_risk_score':  0.92,   # 0..1, higher = more dangerous
        #   'risk_label':       'fat_tail_high_risk',
        #   'n_returns':        299,
        #   'n_tail_used':      29,
        # }
    """

    def __init__(self, tail_fraction=0.1, min_returns=30):
        """
        Args:
            tail_fraction: fraction of the largest |returns| used by the
                           Hill estimator (default 0.1 = top 10%).
            min_returns:   minimum returns needed before estimating
                           (default 30).
        """
        self.tail_fraction = max(0.01, min(0.5, float(tail_fraction)))
        self.min_returns = max(10, int(min_returns))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _returns(klines):
        closes = []
        for k in klines:
            try:
                closes.append(float(k[4]))
            except (TypeError, ValueError, IndexError):
                continue
        rets = []
        for i in range(1, len(closes)):
            if closes[i - 1] > 0:
                rets.append(closes[i] / closes[i - 1] - 1.0)
        return rets

    @staticmethod
    def _hill(sorted_desc, k):
        """Hill estimator on values already sorted descending.

        alpha = 1 / ( (1/k) * sum_{i=1..k} ln(x_i / x_{k+1}) )
        """
        if k < 1 or k + 1 > len(sorted_desc):
            return 0.0
        threshold = sorted_desc[k]  # x_{k+1} (0-indexed k)
        if threshold <= 0:
            return 0.0
        acc = 0.0
        for i in range(k):
            xi = sorted_desc[i]
            if xi <= threshold:
                continue
            acc += _log(xi / threshold)
        if acc <= 0:
            return 0.0
        return k / acc

    @staticmethod
    def _excess_kurtosis(values):
        n = len(values)
        if n < 4:
            return 0.0
        mean = sum(values) / n
        m2 = sum((v - mean) ** 2 for v in values) / n
        if m2 <= 0:
            return 0.0
        m4 = sum((v - mean) ** 4 for v in values) / n
        return (m4 / (m2 * m2)) - 3.0

    # --------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Estimate tail exponent and fat-tail risk from klines.

        Returns:
            dict — see class docstring. Zeroed with
            ``risk_label='insufficient_data'`` when there are too few returns.
        """
        empty = {
            'tail_exponent': 0.0,
            'excess_kurtosis': 0.0,
            'tail_risk_score': 0.0,
            'risk_label': 'insufficient_data',
            'n_returns': 0,
            'n_tail_used': 0,
        }
        rets = self._returns(klines or [])
        empty['n_returns'] = len(rets)
        if len(rets) < self.min_returns:
            return empty

        abs_sorted = sorted((abs(r) for r in rets), reverse=True)
        k = max(5, min(int(len(rets) * self.tail_fraction), len(rets) - 1))
        alpha = self._hill(abs_sorted, k)
        kurt = self._excess_kurtosis(rets)

        # Map alpha to a 0..1 risk score: alpha<=2 -> ~1, alpha>=6 -> ~0.
        tail_risk_score = max(0.0, min(1.0, (6.0 - alpha) / 4.0)) if alpha > 0 else 1.0

        if alpha <= 0:
            risk_label = 'insufficient_data'
        elif alpha < 2.5:
            risk_label = 'fat_tail_high_risk'
        elif alpha <= 4.0:
            risk_label = 'moderate_tail'
        else:
            risk_label = 'thin_tail_low_risk'

        return {
            'tail_exponent': alpha,
            'excess_kurtosis': kurt,
            'tail_risk_score': tail_risk_score,
            'risk_label': risk_label,
            'n_returns': len(rets),
            'n_tail_used': k,
        }

    def calculate_single(self, klines):
        """Alias for ``calculate(klines)`` for symmetry with other indicators."""
        return self.calculate(klines)


def _log(x):
    import math
    return math.log(x) if x > 0 else 0.0
