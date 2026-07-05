"""
Microprice — orderbook-based fair-value estimator.

Input contract (from get_orderbook_normalize):
    orderbook = {'bids': [[price, quantity], ...],
                 'asks': [[price, quantity], ...]}
    bids sorted highest-first, asks sorted lowest-first.

The simple mid-price treats best_bid and best_ask equally, but the order
book often has asymmetric liquidity. Microprice weighs each side by the
OPPOSING side's quantity — when bids are thick relative to asks, the
microprice is pulled toward the ask (fair value is higher than mid);
when asks are thick relative to bids, the microprice is pulled toward
the bid (fair value is lower than mid). See the README for the full
intuition.

Classic Microprice (Stoikov 2018, top of book):
    Microprice = (best_bid * ask_size + best_ask * bid_size) / (bid_size + ask_size)

Multi-level extension:
    For each of the first N levels, weight the price by the opposite side's
    cumulative size, then take a volume-weighted average.

This module also exposes:
    - imbalance_ratio: (bid_size - ask_size) / (bid_size + ask_size) in [-1, +1]
    - displacement_bps: (microprice - mid) / mid * 10000 (basis points)
    - depth_microprice: optional N-level weighted variant
"""


class Microprice:
    """
    Calculate microprice and imbalance metrics from orderbook data.

    Input contract (from get_orderbook_normalize):
        orderbook = {'bids': [[price, quantity], ...],
                     'asks': [[price, quantity], ...]}

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=20)
        mp = Microprice()
        result = mp.calculate(orderbook)
        # {
        #   'microprice': 67891.24,    # size-weighted fair value
        #   'mid':       67891.00,    # simple mid
        #   'displacement_bps': 0.04,  # microprice vs mid (bps)
        #   'imbalance_ratio': -0.18,  # (bid_size - ask_size) / total, in [-1, +1]
        #   'best_bid':  67890.50,
        #   'best_ask':  67891.50,
        #   'bid_size':  5.0,
        #   'ask_size':  7.2,
        #   'depth_microprice': 67891.31  # N-level weighted (default N=5)
        # }
    """

    def __init__(self, depth_levels=5):
        """
        Args:
            depth_levels: Number of orderbook levels to use for the
                          depth-weighted microprice (default 5). The
                          single-level microprice always uses top of book.
        """
        self.depth_levels = max(1, int(depth_levels))

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _levels_ok(orderbook):
        if not orderbook or 'bids' not in orderbook or 'asks' not in orderbook:
            return False
        return bool(orderbook['bids']) and bool(orderbook['asks'])

    @staticmethod
    def _top_of_book(orderbook):
        bids = orderbook['bids']
        asks = orderbook['asks']
        best_bid = float(bids[0][0])
        best_ask = float(asks[0][0])
        bid_size = float(bids[0][1])
        ask_size = float(asks[0][1])
        return best_bid, best_ask, bid_size, ask_size

    def _depth_microprice(self, orderbook):
        """
        Multi-level weighted microprice.

        For each level i in 0..N-1:
            weight_i = size on the OPPOSITE side at the same level
            contribution_i = weight_i * price_i (on its own side)

        depth_microprice = Σ weight_i * price_i / Σ weight_i
        """
        bids = orderbook['bids']
        asks = orderbook['asks']
        n = min(self.depth_levels, len(bids), len(asks))

        cum_weighted_price = 0.0
        cum_weight = 0.0
        for i in range(n):
            bid_price = float(bids[i][0])
            ask_price = float(asks[i][0])
            opposite_bid_size = float(asks[i][1])  # weight the bid price by ask-side size
            opposite_ask_size = float(bids[i][1])  # weight the ask price by bid-side size

            cum_weighted_price += bid_price * opposite_bid_size + ask_price * opposite_ask_size
            cum_weight += opposite_bid_size + opposite_ask_size

        if cum_weight <= 0:
            return 0.0
        return cum_weighted_price / cum_weight

    # ----------------------------------------------------------------- calculate

    def calculate(self, orderbook):
        """
        Calculate microprice metrics from a single orderbook snapshot.

        Args:
            orderbook: Dict with 'bids' and 'asks' arrays
                       [[price, quantity], ...]
                       bids sorted highest-first, asks sorted lowest-first.

        Returns:
            dict with keys: microprice, mid, displacement_bps, imbalance_ratio,
                            best_bid, best_ask, bid_size, ask_size,
                            depth_microprice, spread, spread_bps.
            All values 0 when the orderbook is empty/malformed.
        """
        empty = {
            'microprice': 0,
            'mid': 0,
            'displacement_bps': 0,
            'imbalance_ratio': 0,
            'best_bid': 0,
            'best_ask': 0,
            'bid_size': 0,
            'ask_size': 0,
            'depth_microprice': 0,
            'spread': 0,
            'spread_bps': 0,
        }
        if not self._levels_ok(orderbook):
            return empty

        best_bid, best_ask, bid_size, ask_size = self._top_of_book(orderbook)
        mid = (best_bid + best_ask) / 2.0
        spread = best_ask - best_bid
        spread_bps = (spread / mid * 10000.0) if mid > 0 else 0.0

        total_top = bid_size + ask_size
        if total_top > 0:
            microprice = (best_bid * ask_size + best_ask * bid_size) / total_top
            imbalance_ratio = (bid_size - ask_size) / total_top
        else:
            microprice = mid
            imbalance_ratio = 0.0

        displacement_bps = ((microprice - mid) / mid * 10000.0) if mid > 0 else 0.0

        depth_mp = self._depth_microprice(orderbook)

        return {
            'microprice': microprice,
            'mid': mid,
            'displacement_bps': displacement_bps,
            'imbalance_ratio': imbalance_ratio,
            'best_bid': best_bid,
            'best_ask': best_ask,
            'bid_size': bid_size,
            'ask_size': ask_size,
            'depth_microprice': depth_mp,
            'spread': spread,
            'spread_bps': spread_bps,
        }

    def calculate_single(self, orderbook):
        """
        Convenience alias for `calculate(orderbook)` — included for symmetry
        with other indicators in this package.
        """
        return self.calculate(orderbook)

    # ----------------------------------------------------------------- helpers

    def fair_value_signal(self, orderbook, displacement_threshold_bps=1.0):
        """
        Translate the microprice displacement into a directional signal.

        Args:
            orderbook: orderbook dict
            displacement_threshold_bps: minimum |displacement_bps| required
                                        to call a directional bias (default 1.0).

        Returns:
            dict with keys:
              - signal: 'buy' (microprice > mid, fair value above mid)
                        | 'sell' (microprice < mid)
                        | 'neutral'
              - displacement_bps: signed displacement in bps
              - imbalance_ratio: top-of-book size imbalance in [-1, +1]
        """
        empty = {'signal': 'neutral', 'displacement_bps': 0, 'imbalance_ratio': 0}
        result = self.calculate(orderbook)
        if result['microprice'] == 0:
            return empty

        d = result['displacement_bps']
        if d > displacement_threshold_bps:
            signal = 'buy'
        elif d < -displacement_threshold_bps:
            signal = 'sell'
        else:
            signal = 'neutral'

        return {
            'signal': signal,
            'displacement_bps': d,
            'imbalance_ratio': result['imbalance_ratio'],
        }