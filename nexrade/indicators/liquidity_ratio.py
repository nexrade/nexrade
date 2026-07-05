"""
LiquidityRatio — orderbook-based pressure gauge.

A simpler, more transparent alternative to `OrderFlowImbalance` and a
natural complement to `Microprice`. Where OrderFlowImbalance normalises by
total volume and Microprice weights by price × size, LiquidityRatio looks
at the gross bid/ask size ratio at the top N levels and at a configurable
price band around mid.

Two complementary views are computed:
    1. Top-N ratio:      Σ bid_size / Σ ask_size   (raw size pressure)
    2. Band-N ratio:     Σ bid_size_in_X% / Σ ask_size_in_X%
                         (size within ±X% of mid — useful for thin books
                          where top levels can be misleading)

Plus a one-sided depth within the band (in base asset) so you can spot
"empty book" situations before they bite.
"""


class LiquidityRatio:
    """
    Calculate orderbook liquidity / pressure ratios.

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
        lr = LiquidityRatio(depth=20, band_pct=0.5)
        result = lr.calculate(orderbook)
        # {
        #   'top_ratio':       1.35,    # bid/ask ratio at top N levels (>1 = bid-heavy)
        #   'band_ratio':      2.10,    # bid/ask ratio within ±band_pct of mid
        #   'bid_volume':      1234.5,  # total bid size (base asset) at top N
        #   'ask_volume':      914.2,   # total ask size (base asset) at top N
        #   'bid_volume_band': 5678.9,  # bid size within ±band_pct of mid
        #   'ask_volume_band': 2704.7,
        #   'band_pct':        0.5,
        #   'depth':           20
        # }
    """

    def __init__(self, depth=20, band_pct=0.5):
        """
        Args:
            depth:   Top-N levels to sum for `top_ratio` (default 20).
            band_pct: Price band around mid (in %) for `band_ratio`.
                      Example: 0.5 means ±0.5% around mid (default 0.5).
        """
        self.depth = max(1, int(depth))
        self.band_pct = max(0.0, float(band_pct))

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _levels_ok(orderbook):
        if not orderbook or not isinstance(orderbook, dict):
            return False
        if 'bids' not in orderbook or 'asks' not in orderbook:
            return False
        return bool(orderbook['bids']) and bool(orderbook['asks'])

    @staticmethod
    def _sum_sizes(levels, idx_range=None):
        """Sum sizes for the requested slice of levels (defensive parsing)."""
        if idx_range is None:
            iterable = levels
        else:
            iterable = (levels[i] for i in idx_range if 0 <= i < len(levels))
        total = 0.0
        for lvl in iterable:
            if lvl is None:
                continue
            try:
                total += float(lvl[1])
            except (TypeError, ValueError, IndexError):
                continue
        return total

    def _mid_price(self, orderbook):
        """Top-of-book mid price (0 if book is malformed)."""
        try:
            return (float(orderbook['bids'][0][0]) + float(orderbook['asks'][0][0])) / 2.0
        except (TypeError, ValueError, IndexError):
            return 0.0

    # ----------------------------------------------------------------- calculate

    def calculate(self, orderbook):
        """
        Calculate liquidity ratios from a single orderbook snapshot.

        Args:
            orderbook: Dict from `get_orderbook_normalize`:
                       {'bids': [[price, qty], ...], 'asks': [[price, qty], ...]}

        Returns:
            dict with keys:
              - top_ratio: bid_volume / ask_volume at top N levels
                           (float('inf') if ask_volume == 0 and bid_volume > 0;
                            1.0 if both are 0)
              - band_ratio: same, restricted to ±band_pct around mid
              - bid_volume, ask_volume: float (top-N totals)
              - bid_volume_band, ask_volume_band: float (band totals)
              - band_pct, depth: echo of the config
              - mid: float (top-of-book mid price)
            All values 0 / safe defaults when the orderbook is malformed.
        """
        empty = {
            'top_ratio': 1.0,
            'band_ratio': 1.0,
            'bid_volume': 0.0,
            'ask_volume': 0.0,
            'bid_volume_band': 0.0,
            'ask_volume_band': 0.0,
            'band_pct': self.band_pct,
            'depth': self.depth,
            'mid': 0.0,
        }
        if not self._levels_ok(orderbook):
            return empty

        bids = orderbook['bids']
        asks = orderbook['asks']

        # --- Top-N ratio
        n = min(self.depth, len(bids), len(asks))
        bid_vol_top = self._sum_sizes(bids, range(n))
        ask_vol_top = self._sum_sizes(asks, range(n))
        top_ratio = self._safe_ratio(bid_vol_top, ask_vol_top)

        # --- Band-N ratio
        mid = self._mid_price(orderbook)
        band_threshold = mid * self.band_pct / 100.0 if mid > 0 else 0.0
        bid_vol_band = 0.0
        ask_vol_band = 0.0
        if band_threshold > 0:
            for bid in bids:
                try:
                    price = float(bid[0]); qty = float(bid[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if abs(price - mid) <= band_threshold:
                    bid_vol_band += qty
            for ask in asks:
                try:
                    price = float(ask[0]); qty = float(ask[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if abs(price - mid) <= band_threshold:
                    ask_vol_band += qty
        band_ratio = self._safe_ratio(bid_vol_band, ask_vol_band)

        return {
            'top_ratio': top_ratio,
            'band_ratio': band_ratio,
            'bid_volume': bid_vol_top,
            'ask_volume': ask_vol_top,
            'bid_volume_band': bid_vol_band,
            'ask_volume_band': ask_vol_band,
            'band_pct': self.band_pct,
            'depth': self.depth,
            'mid': mid,
        }

    def calculate_single(self, orderbook):
        """Alias for `calculate(orderbook)` for symmetry with other indicators."""
        return self.calculate(orderbook)

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _safe_ratio(numerator, denominator):
        """
        bid/ask ratio that never returns infinity.

        Returns:
          - numerator / denominator          (normal case)
          - `_NO_ASKS_NUMERATOR` sentinel    (ask side empty, bids present)
          - 1.0                              (both sides empty — neutral)
        Callers comparing or JSON-serialising the result must use finite
        arithmetic; the sentinel is a large finite value so `ratio > x`
        thresholds behave intuitively while remaining JSON-safe.
        """
        if denominator <= 0:
            if numerator > 0:
                return LiquidityRatio._NO_ASKS_NUMERATOR
            return 1.0
        return numerator / denominator

    # Finite sentinel for "no asks, only bids" — large enough to dwarf any
    # real-world bid/ask ratio but safely JSON-serialisable.
    _NO_ASKS_NUMERATOR = 1e9

    def pressure_label(self, orderbook, threshold=1.5):
        """
        Classify book pressure from `top_ratio` against a threshold.

        Args:
            orderbook: orderbook dict.
            threshold: ratio above which pressure is 'bid_heavy'
                       and below which is 'ask_heavy'. The "neutral" band
                       is [1/threshold, threshold] (default 1.5).

        Returns:
            dict with keys:
              - pressure: 'bid_heavy' | 'ask_heavy' | 'neutral'
              - top_ratio: float
              - band_ratio: float
        """
        empty = {'pressure': 'neutral', 'top_ratio': 1.0, 'band_ratio': 1.0}
        result = self.calculate(orderbook)
        if result['bid_volume'] == 0 and result['ask_volume'] == 0:
            return empty

        r = result['top_ratio']
        if r > threshold:
            pressure = 'bid_heavy'
        elif r < 1.0 / threshold:
            pressure = 'ask_heavy'
        else:
            pressure = 'neutral'

        return {
            'pressure': pressure,
            'top_ratio': r,
            'band_ratio': result['band_ratio'],
        }