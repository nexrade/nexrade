"""
Spoof Filter — orderbook cleaner that removes fake (spoofed) orders.

A *spoof* is a limit order placed near the touch with no intention of
being filled: it exists only to distort the perceived best price, mid and
spread, then gets pulled before it can trade. On thin altcoin books a
single spoofed level can shift your signal materially.

Real example (HTX FLOWUSDT) — the lone bid at ``0.026853`` is a spoof:

    bids: [[0.026853, 1315.5],   <- isolated, small, far from the cluster
           [0.025402,  590.6],
           [0.025401, 18467.4],  <- the real wall
           ...]

It sits ~5.7% above the next bid, artificially halves the spread, and its
size is tiny next to the wall one tick below. Real resting liquidity does
not look like that.

Detection — a top-of-book level is removed only when BOTH tests fire
(the AND keeps false positives down):

1. **Isolation**: the gap from the level to the next one is much larger
   than the *local* median gap of the levels behind it
   (``touch_gap > gap_multiplier * local_median_gap``). A genuine wide
   spread on a uniformly thin book does NOT trip this, because the body
   gaps are equally large and the ratio stays ~1.

2. **Thinness**: the level's size is small relative to the biggest level
   sitting just behind it (``size < size_frac * max_size_behind``). A
   large, meaningful order at the touch is kept even if it is isolated.

The check is applied iteratively from the touch inward so stacked spoofs
are peeled one at a time, bounded by ``max_removed`` per side.

Input contract (from get_orderbook_normalize):
    orderbook = {'bids': [[price, quantity], ...],
                 'asks': [[price, quantity], ...]}
bids sorted highest-first, asks sorted lowest-first.
"""


class SpoofFilter:
    """
    Remove spoofed (fake) orders from the top of an orderbook.

    The returned dict is a drop-in for the normalised orderbook — it keeps
    the ``bids`` / ``asks`` keys in the same ``[[price, qty], ...]`` shape —
    plus diagnostics describing what was removed and how the mid/spread
    changed. Feed ``result['bids']`` / ``result['asks']`` straight into your
    other orderbook indicators.

    Usage:
        orderbook = exchange.get_orderbook_normalize('FLOWUSDT', limit=20)
        sf = SpoofFilter()
        clean = sf.calculate(orderbook)
        # {
        #   'bids':          [[p, q], ...],   # cleaned, same format
        #   'asks':          [[p, q], ...],
        #   'removed_bids':  [[p, q], ...],   # levels judged to be spoofs
        #   'removed_asks':  [[p, q], ...],
        #   'removed_count': 1,
        #   'mid_before':    0.027576, 'mid_after': 0.026850,
        #   'spread_before': 0.001446, 'spread_after': 0.002897,
        # }
    """

    def __init__(self, gap_multiplier=4.0, size_frac=0.5, local_window=5,
                 behind_depth=5, min_levels=3, max_removed=3):
        """
        Args:
            gap_multiplier: A top level is "isolated" when its gap to the
                            next level exceeds this multiple of the local
                            median gap (default 4.0). Higher = stricter.
            size_frac:      A top level is "thin" when its size is below
                            this fraction of the largest level behind it
                            (default 0.5). Lower = stricter.
            local_window:   Number of levels behind the top used to compute
                            the local median gap (default 5).
            behind_depth:   Number of levels behind the top scanned for the
                            reference "big order" size (default 5).
            min_levels:     Minimum levels required on a side before any
                            removal can happen (default 3). Thin books are
                            returned untouched.
            max_removed:    Safety cap on levels removed per side per call
                            (default 3) — prevents runaway peeling.
        """
        self.gap_multiplier = max(1.0, float(gap_multiplier))
        self.size_frac = max(0.0, float(size_frac))
        self.local_window = max(2, int(local_window))
        self.behind_depth = max(1, int(behind_depth))
        self.min_levels = max(2, int(min_levels))
        self.max_removed = max(0, int(max_removed))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _median(values):
        """Median of ``values`` (0.0 for empty). No external deps."""
        if not values:
            return 0.0
        s = sorted(values)
        n = len(s)
        mid = n // 2
        if n % 2:
            return float(s[mid])
        return (s[mid - 1] + s[mid]) / 2.0

    @staticmethod
    def _parse_levels(levels):
        """Coerce to [[price, size], ...], dropping malformed entries."""
        out = []
        if not levels:
            return out
        for lvl in levels:
            try:
                if lvl is None:
                    continue
                out.append([float(lvl[0]), float(lvl[1])])
            except (TypeError, ValueError, IndexError):
                continue
        return out

    @staticmethod
    def _mid_spread(bids, asks):
        """(mid, spread) from the best of each side, or (0.0, 0.0)."""
        try:
            bb = float(bids[0][0])
            ba = float(asks[0][0])
        except (TypeError, ValueError, IndexError):
            return 0.0, 0.0
        return (bb + ba) / 2.0, ba - bb

    def _is_spoof(self, levels):
        """Judge whether ``levels[0]`` is a spoof given ``levels[1:]``.

        Returns True only when BOTH the isolation and thinness tests fire.
        """
        top_price, top_size = levels[0]
        next_price = levels[1][0]
        touch_gap = abs(top_price - next_price)

        # Local reference gap: median of gaps among the next `local_window`
        # levels (kept local so deep-book widening doesn't inflate it).
        body_gaps = []
        upper = min(len(levels) - 1, 1 + self.local_window)
        for i in range(1, upper):
            body_gaps.append(abs(levels[i][0] - levels[i + 1][0]))
        ref_gap = self._median(body_gaps)

        # Isolation test.
        if ref_gap <= 0 or touch_gap <= self.gap_multiplier * ref_gap:
            return False

        # Thinness test: top size vs the biggest level just behind it.
        behind = levels[1:1 + self.behind_depth]
        if not behind:
            return False
        behind_max = max(sz for _, sz in behind)
        if behind_max <= 0:
            return False
        if top_size >= self.size_frac * behind_max:
            return False  # substantial order — keep it

        return True

    def _clean_side(self, levels):
        """Peel spoofed top levels from one side.

        Returns ``(cleaned_levels, removed_levels)``.
        """
        parsed = self._parse_levels(levels)
        if len(parsed) < self.min_levels or self.max_removed == 0:
            return parsed, []

        removed = []
        result = parsed
        while (len(removed) < self.max_removed
               and len(result) >= self.min_levels
               and self._is_spoof(result)):
            removed.append(result[0])
            result = result[1:]
        return result, removed

    # --------------------------------------------------------------- calculate

    def calculate(self, orderbook):
        """
        Remove spoofed orders from both sides of the book.

        Args:
            orderbook: normalised orderbook dict with ``bids`` / ``asks``.

        Returns:
            dict — see class docstring. A malformed/empty book is returned
            as-is (empty ``bids``/``asks``, zeroed diagnostics) so this never
            raises.
        """
        empty = {
            'bids': [],
            'asks': [],
            'removed_bids': [],
            'removed_asks': [],
            'removed_count': 0,
            'mid_before': 0.0,
            'mid_after': 0.0,
            'spread_before': 0.0,
            'spread_after': 0.0,
        }
        if not orderbook or not isinstance(orderbook, dict):
            return empty
        raw_bids = orderbook.get('bids')
        raw_asks = orderbook.get('asks')
        if raw_bids is None or raw_asks is None:
            return empty

        bids = self._parse_levels(raw_bids)
        asks = self._parse_levels(raw_asks)
        if not bids or not asks:
            empty['bids'] = bids
            empty['asks'] = asks
            return empty

        mid_before, spread_before = self._mid_spread(bids, asks)

        clean_bids, removed_bids = self._clean_side(bids)
        clean_asks, removed_asks = self._clean_side(asks)

        mid_after, spread_after = self._mid_spread(clean_bids, clean_asks)

        return {
            'bids': clean_bids,
            'asks': clean_asks,
            'removed_bids': removed_bids,
            'removed_asks': removed_asks,
            'removed_count': len(removed_bids) + len(removed_asks),
            'mid_before': mid_before,
            'mid_after': mid_after,
            'spread_before': spread_before,
            'spread_after': spread_after,
        }

    def calculate_single(self, orderbook):
        """Alias for ``calculate(orderbook)`` for symmetry with other indicators."""
        return self.calculate(orderbook)
