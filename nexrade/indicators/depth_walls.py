"""
Depth Walls / Liquidity Clusters — orderbook-based indicator.

Identifies price levels with abnormally large limit orders stacked —
"walls" that act as magnets (price tends to gravitate toward large
passive liquidity pools, especially into reversals). Heatmap views
on spot and futures books visualise exactly this.

Heuristic: a level is a "wall" when its size exceeds the median
size on its side by a configurable multiplier. This automatically
adapts to per-asset liquidity — no magic absolute threshold needed.

Input contract (from get_orderbook_normalize):
    orderbook = {'bids': [[price, quantity], ...],
                 'asks': [[price, quantity], ...]}
bids sorted highest-first, asks sorted lowest-first.
"""


class DepthWalls:
    """
    Identify large passive orders (depth walls) on each side of the book.

    A bid wall acts as support; an ask wall as resistance. The relative
    size of bid vs ask walls (the `wall_imbalance`) tells you which side
    of the book is "heavier" — useful for predicting which way price
    tends to bounce.

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
        dw = DepthWalls(wall_multiplier=5.0, depth=50)
        result = dw.calculate(orderbook)
        # {
        #   'mid':              67891.00,
        #   'wall_multiplier':  5.0,
        #   'bid_walls':        [{price, size, distance_from_mid_pct}, ...],
        #   'ask_walls':        [...],
        #   'largest_bid_wall': {...} or None,
        #   'largest_ask_wall': {...} or None,
        #   'total_bid_wall_size': 1234.5,
        #   'total_ask_wall_size': 876.2,
        #   'wall_imbalance':    0.17,    # (bid - ask) / total in [-1, +1]
        #   'pressure':         'support_heavy'|'resistance_heavy'|'balanced',
        # }
    """

    def __init__(self, wall_multiplier=5.0, depth=50, min_levels=3):
        """
        Args:
            wall_multiplier: A level is a wall when its size is at least
                             this multiple of the side's median size
                             (default 5.0). Higher = stricter (fewer walls).
            depth:           Top-N levels per side to scan (default 50).
            min_levels:      Minimum number of well-formed levels required
                             on a side before wall detection runs (default 3).
                             Avoids calling one outlier a wall on a thin book.
        """
        self.wall_multiplier = max(1.0, float(wall_multiplier))
        self.depth = max(1, int(depth))
        self.min_levels = max(2, int(min_levels))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _levels_ok(orderbook):
        if not orderbook or not isinstance(orderbook, dict):
            return False
        if 'bids' not in orderbook or 'asks' not in orderbook:
            return False
        # Defensive: bids/asks must be iterable (not None).
        bids = orderbook.get('bids')
        asks = orderbook.get('asks')
        if bids is None or asks is None:
            return False
        return bool(bids) and bool(asks)

    @staticmethod
    def _mid_price(orderbook):
        try:
            return (float(orderbook['bids'][0][0])
                    + float(orderbook['asks'][0][0])) / 2.0
        except (TypeError, ValueError, IndexError):
            return 0.0

    @staticmethod
    def _parse_levels(levels, n):
        """Return [(price, size), ...] for up to n well-formed levels."""
        out = []
        if not levels:
            return out
        for lvl in levels[:n]:
            try:
                if lvl is None:
                    continue
                out.append((float(lvl[0]), float(lvl[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return out

    @staticmethod
    def _median(values):
        """Median of `values` (0 for empty). No external deps."""
        if not values:
            return 0.0
        s = sorted(values)
        n = len(s)
        mid = n // 2
        if n % 2:
            return float(s[mid])
        return (s[mid - 1] + s[mid]) / 2.0

    def _detect_walls(self, parsed_levels, mid, side):
        """Return list of wall dicts on one side."""
        if len(parsed_levels) < self.min_levels or mid <= 0:
            return []
        sizes = [sz for _, sz in parsed_levels]
        med = self._median(sizes)
        if med <= 0:
            return []
        threshold = med * self.wall_multiplier
        walls = []
        for price, size in parsed_levels:
            if size >= threshold:
                # Signed distance from mid: bids below mid → negative,
                # asks above mid → positive. No need to flip the sign.
                distance_pct = ((price - mid) / mid) * 100.0
                walls.append({
                    'side': side,
                    'price': price,
                    'size': size,
                    'distance_from_mid_pct': distance_pct,
                    'multiple_of_median': size / med,
                })
        # Largest wall first
        walls.sort(key=lambda w: w['size'], reverse=True)
        return walls

    # --------------------------------------------------------------- calculate

    def calculate(self, orderbook):
        """
        Detect depth walls on both sides of the book.

        Args:
            orderbook: normalised orderbook dict.

        Returns:
            dict — see class docstring. All counts/sizes are 0 and wall
            lists are empty when the book is malformed.
        """
        empty = {
            'mid': 0.0,
            'wall_multiplier': self.wall_multiplier,
            'bid_walls': [],
            'ask_walls': [],
            'largest_bid_wall': None,
            'largest_ask_wall': None,
            'total_bid_wall_size': 0.0,
            'total_ask_wall_size': 0.0,
            'wall_imbalance': 0.0,
            'pressure': 'balanced',
        }
        if not self._levels_ok(orderbook):
            return empty

        bids = self._parse_levels(orderbook['bids'], self.depth)
        asks = self._parse_levels(orderbook['asks'], self.depth)
        if not bids or not asks:
            empty['mid'] = self._mid_price(orderbook)
            return empty

        mid = self._mid_price(orderbook)
        bid_walls = self._detect_walls(bids, mid, 'bid')
        ask_walls = self._detect_walls(asks, mid, 'ask')

        total_bid = sum(w['size'] for w in bid_walls)
        total_ask = sum(w['size'] for w in ask_walls)
        total = total_bid + total_ask
        wall_imbalance = ((total_bid - total_ask) / total) if total > 0 else 0.0

        # Pressure classification: meaningful only when we actually have walls.
        if not bid_walls and not ask_walls:
            pressure = 'balanced'
        elif wall_imbalance > 0.1:
            pressure = 'support_heavy'   # bid walls dominate → expect bounce up
        elif wall_imbalance < -0.1:
            pressure = 'resistance_heavy'
        else:
            pressure = 'balanced'

        return {
            'mid': mid,
            'wall_multiplier': self.wall_multiplier,
            'bid_walls': bid_walls,
            'ask_walls': ask_walls,
            'largest_bid_wall': bid_walls[0] if bid_walls else None,
            'largest_ask_wall': ask_walls[0] if ask_walls else None,
            'total_bid_wall_size': total_bid,
            'total_ask_wall_size': total_ask,
            'wall_imbalance': wall_imbalance,
            'pressure': pressure,
        }

    def calculate_single(self, orderbook):
        """Alias for `calculate(orderbook)` for symmetry with other indicators."""
        return self.calculate(orderbook)
