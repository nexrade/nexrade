"""
Zipf's Law — orderbook depth rank-size distribution.

Zipf's law says the n-th largest item in a natural distribution is about
1/n the size of the largest: ``size(rank) ~ C * rank^(-alpha)`` with
``alpha ~ 1``. Real, organically-built orderbooks tend to spread liquidity
across many sizes in roughly this way. Books that deviate strongly are
interesting:

* ``alpha`` very LOW (flat sizes)  → liquidity looks synthetic / painted —
  many same-sized orders, common with bots grid-painting the book.
* ``alpha`` very HIGH              → one or two dominant walls tower over
  everything; the book is concentrated and easy to move.
* poor ``r_squared``               → no clean structure at all.

We rank every visible level (both sides) by size, fit
``log(size) = log(C) - alpha * log(rank)`` by ordinary least squares, and
report the exponent, fit quality, and a 0..1 "naturalness" score.

Input contract (from get_orderbook_normalize):
    orderbook = {'bids': [[price, quantity], ...],
                 'asks': [[price, quantity], ...]}
"""


class ZipfLaw:
    """
    Fit Zipf's law to the orderbook's depth-size distribution.

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
        z = ZipfLaw(depth=50)
        result = z.calculate(orderbook)
        # {
        #   'zipf_exponent':     1.12,   # alpha; ~1 = natural Zipf
        #   'r_squared':         0.87,   # goodness of the log-log fit
        #   'top_concentration': 0.31,   # largest level / total size
        #   'zipf_score':        0.78,   # 0..1 naturalness
        #   'level_count':       96,
        #   'structure':         'natural',
        # }
    """

    def __init__(self, depth=50, min_levels=4, concentration_at=0.45):
        """
        Args:
            depth:            Top-N levels per side to include (default 50).
            min_levels:       Minimum usable levels before a fit is attempted
                              (default 4). Fewer than this returns zeros.
            concentration_at: ``top_concentration`` above this marks the book
                              'concentrated_walls' regardless of the fitted
                              exponent (default 0.45). A true Zipf book's top
                              level is ~1/H_N (~0.2 for 40 levels), so a much
                              larger share means one/two walls dominate.
        """
        self.depth = max(2, int(depth))
        self.min_levels = max(3, int(min_levels))
        self.concentration_at = max(0.05, min(1.0, float(concentration_at)))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _parse_sizes(levels, n):
        out = []
        if not levels:
            return out
        for lvl in levels[:n]:
            try:
                if lvl is None:
                    continue
                sz = float(lvl[1])
                if sz > 0:
                    out.append(sz)
            except (TypeError, ValueError, IndexError):
                continue
        return out

    @staticmethod
    def _linreg(xs, ys):
        """OLS slope/intercept/r_squared for paired xs, ys. No numpy."""
        n = len(xs)
        if n < 2:
            return 0.0, 0.0, 0.0
        sx = sum(xs)
        sy = sum(ys)
        sxx = sum(x * x for x in xs)
        sxy = sum(x * y for x, y in zip(xs, ys))
        denom = n * sxx - sx * sx
        if denom == 0:
            return 0.0, sy / n, 0.0
        slope = (n * sxy - sx * sy) / denom
        intercept = (sy - slope * sx) / n
        # R^2
        mean_y = sy / n
        ss_tot = sum((y - mean_y) ** 2 for y in ys)
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
        r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
        return slope, intercept, max(0.0, min(1.0, r_squared))

    # --------------------------------------------------------------- calculate

    def calculate(self, orderbook):
        """
        Fit the rank-size distribution and score how "natural" it is.

        Returns:
            dict — see class docstring. Zeroed with ``structure='insufficient_data'``
            when the book is malformed or too thin.
        """
        empty = {
            'zipf_exponent': 0.0,
            'r_squared': 0.0,
            'top_concentration': 0.0,
            'zipf_score': 0.0,
            'level_count': 0,
            'structure': 'insufficient_data',
        }
        if not orderbook or not isinstance(orderbook, dict):
            return empty
        sizes = (self._parse_sizes(orderbook.get('bids'), self.depth)
                 + self._parse_sizes(orderbook.get('asks'), self.depth))
        if len(sizes) < self.min_levels:
            empty['level_count'] = len(sizes)
            return empty

        # Rank by size, largest first; rank starts at 1.
        sizes.sort(reverse=True)
        total = sum(sizes)
        top_concentration = sizes[0] / total if total > 0 else 0.0

        xs = []
        ys = []
        for rank, sz in enumerate(sizes, start=1):
            xs.append(_log(rank))
            ys.append(_log(sz))

        slope, _, r_squared = self._linreg(xs, ys)
        alpha = -slope  # size ~ rank^(-alpha)

        # Naturalness: good fit AND exponent near the Zipf ideal of 1.
        zipf_score = r_squared * (1.0 / (1.0 + abs(alpha - 1.0)))
        zipf_score = max(0.0, min(1.0, zipf_score))

        if top_concentration > self.concentration_at or alpha > 1.5:
            structure = 'concentrated_walls'
        elif alpha < 0.5:
            structure = 'flat_synthetic'
        else:
            structure = 'natural'

        return {
            'zipf_exponent': alpha,
            'r_squared': r_squared,
            'top_concentration': top_concentration,
            'zipf_score': zipf_score,
            'level_count': len(sizes),
            'structure': structure,
        }

    def calculate_single(self, orderbook):
        """Alias for ``calculate(orderbook)`` for symmetry with other indicators."""
        return self.calculate(orderbook)


def _log(x):
    """Natural log guarded against non-positive input."""
    import math
    return math.log(x) if x > 0 else 0.0
