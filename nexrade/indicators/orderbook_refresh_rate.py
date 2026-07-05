"""
Order Book Refresh Rate — add/cancel velocity & spoofing detection.

Tracks how fast orders are being added and cancelled at each level
across a sequence of orderbook snapshots. Very high cancellation
rates near a price level often indicate **spoofing** — large orders
parked to bait the market, then pulled before they can fill. Treat
those levels as untrustworthy; persistent, stable orders are the
real liquidity.

Input contract: a sequence of normalised orderbook snapshots. Each
snapshot is a dict `{'timestamp': int (ms), 'orderbook': {...}}`
where `orderbook` is the standard nexrade format from
`get_orderbook_normalize`:
    {'bids': [[price, quantity], ...],
     'asks': [[price, quantity], ...]}
bids sorted highest-first, asks sorted lowest-first.
"""


class OrderBookRefreshRate:
    """
    Calculate orderbook refresh / cancellation velocity and a simple
    spoofing score from a stream of orderbook snapshots.

    "Velocity" here is the per-second rate of size change at each
    price level, aggregated across the snapshot stream. A price
    level that frequently appears with a large order and then
    disappears contributes heavily to `cancel_velocity` and only
    lightly to `add_velocity` — the hallmark of a spoof.

    Usage:
        snapshots = [
            {'timestamp': 1719000000000, 'orderbook': {...}},
            {'timestamp': 1719000001000, 'orderbook': {...}},
            ...
        ]
        obr = OrderBookRefreshRate(depth=10, flash_window_ms=2000)
        result = obr.calculate(snapshots)
        # {
        #   'window_ms': ..., 'snapshot_count': ...,
        #   'bid_add_rate': ..., 'bid_cancel_rate': ...,
        #   'ask_add_rate': ..., 'ask_cancel_rate': ...,
        #   'net_change_rate': ..., 'churn_ratio': ...,
        #   'spoof_score': 0.0..1.0,
        #   'flash_levels': [
        #     {'side': 'bid'|'ask', 'price': ..., 'appearances': ...,
        #      'avg_lifetime_ms': ..., 'flash_ratio': ...}, ...
        #   ],
        # }
    """

    def __init__(self, depth=10, flash_window_ms=2000):
        """
        Args:
            depth:            Top-N levels per side to track (default 10).
            flash_window_ms:  An order is "flashing" if it appears and
                              disappears within this window (default 2000).
        """
        self.depth = max(1, int(depth))
        self.flash_window_ms = max(100, int(flash_window_ms))

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _levels_ok(orderbook):
        return (orderbook and isinstance(orderbook, dict)
                and 'bids' in orderbook and 'asks' in orderbook)

    def _normalize(self, snapshot):
        """Return (timestamp_ms, bids_dict, asks_dict) or None."""
        if not isinstance(snapshot, dict):
            return None
        try:
            ts = int(snapshot['timestamp'])
        except (KeyError, TypeError, ValueError):
            return None
        ob = snapshot.get('orderbook')
        if not self._levels_ok(ob):
            return None
        bids = ob['bids'][:self.depth]
        asks = ob['asks'][:self.depth]
        bid_map = {}
        for lvl in bids:
            try:
                if lvl is None:
                    continue
                bid_map[float(lvl[0])] = float(lvl[1])
            except (TypeError, ValueError, IndexError):
                continue
        ask_map = {}
        for lvl in asks:
            try:
                if lvl is None:
                    continue
                ask_map[float(lvl[0])] = float(lvl[1])
            except (TypeError, ValueError, IndexError):
                continue
        return ts, bid_map, ask_map

    # ----------------------------------------------------------------- calculate

    def calculate(self, snapshots):
        """
        Compute add/cancel velocity and a spoof score from a stream of
        orderbook snapshots.

        Args:
            snapshots: list of {'timestamp': ms, 'orderbook': {...}} dicts,
                       sorted ascending by timestamp. Two or more snapshots
                       are required to compute velocity.

        Returns:
            dict — see class docstring. Safe defaults when input is empty,
            has fewer than two valid snapshots, or every snapshot is malformed.
        """
        empty = {
            'window_ms': 0,
            'snapshot_count': 0,
            'bid_add_rate': 0.0,
            'bid_cancel_rate': 0.0,
            'ask_add_rate': 0.0,
            'ask_cancel_rate': 0.0,
            'net_change_rate': 0.0,
            'churn_ratio': 0.0,
            'spoof_score': 0.0,
            'flash_levels': [],
        }
        if not snapshots:
            return empty

        # Normalize all snapshots; drop malformed.
        normalized = []
        for s in snapshots:
            n = self._normalize(s)
            if n is not None:
                normalized.append(n)
        if len(normalized) < 2:
            empty['snapshot_count'] = len(normalized)
            return empty

        normalized.sort(key=lambda x: x[0])
        first_ts = normalized[0][0]
        last_ts = normalized[-1][0]
        window_ms = max(1, last_ts - first_ts)
        window_s = window_ms / 1000.0
        step_count = len(normalized) - 1

        bid_add = 0.0
        bid_cancel = 0.0
        ask_add = 0.0
        ask_cancel = 0.0

        # Per-level lifetime tracking for "flashing" orders.
        # Map: price -> {'appearances': int, 'last_seen_ts': int,
        #                 'total_lifetime_ms': int, 'flashes': int,
        #                 'side': 'bid'|'ask'}
        bid_levels = {}
        ask_levels = {}

        prev_ts, prev_bids, prev_asks = normalized[0]
        for curr_ts, curr_bids, curr_asks in normalized[1:]:
            # ---- bid side diffs
            all_bid_prices = set(prev_bids.keys()) | set(curr_bids.keys())
            for price in all_bid_prices:
                old = prev_bids.get(price, 0.0)
                new = curr_bids.get(price, 0.0)
                if new > old:
                    bid_add += (new - old)
                elif old > new:
                    bid_cancel += (old - new)
                self._track_lifetime(
                    bid_levels, price, old, new, curr_ts,
                    self.flash_window_ms)

            # ---- ask side diffs
            all_ask_prices = set(prev_asks.keys()) | set(curr_asks.keys())
            for price in all_ask_prices:
                old = prev_asks.get(price, 0.0)
                new = curr_asks.get(price, 0.0)
                if new > old:
                    ask_add += (new - old)
                elif old > new:
                    ask_cancel += (old - new)
                self._track_lifetime(
                    ask_levels, price, old, new, curr_ts,
                    self.flash_window_ms)

            prev_ts, prev_bids, prev_asks = curr_ts, curr_bids, curr_asks

        bid_add_rate = bid_add / window_s
        bid_cancel_rate = bid_cancel / window_s
        ask_add_rate = ask_add / window_s
        ask_cancel_rate = ask_cancel / window_s

        total_add = bid_add + ask_add
        total_cancel = bid_cancel + ask_cancel
        net = total_add - total_cancel
        # churn_ratio: cancels relative to (adds + cancels). 0=stable, 1=all churn.
        churn_ratio = (total_cancel / (total_add + total_cancel)
                       if (total_add + total_cancel) > 0 else 0.0)
        net_change_rate = net / window_s

        flash_levels = self._collect_flash_levels(
            bid_levels, 'bid') + self._collect_flash_levels(ask_levels, 'ask')
        # Highest flash_ratio first — those are the most suspicious.
        flash_levels.sort(key=lambda x: x['flash_ratio'], reverse=True)

        spoof_score = self._compute_spoof_score(churn_ratio, flash_levels)

        return {
            'window_ms': window_ms,
            'snapshot_count': len(normalized),
            'bid_add_rate': bid_add_rate,
            'bid_cancel_rate': bid_cancel_rate,
            'ask_add_rate': ask_add_rate,
            'ask_cancel_rate': ask_cancel_rate,
            'net_change_rate': net_change_rate,
            'churn_ratio': churn_ratio,
            'spoof_score': spoof_score,
            'flash_levels': flash_levels,
        }

    # ----------------------------------------------------------------- internals

    @staticmethod
    def _track_lifetime(levels, price, old_size, new_size, ts, flash_window_ms):
        """Update lifetime bookkeeping for a single price level.

        Captures two spoof patterns:
          1. Appear/disappear:  size 0 → large → 0 inside the window.
          2. Spike/dump:        size small → large → small inside the window.

        Pattern 2 is the more common spoof signature (the order was
        never zero — it just grew huge and shrank back). We detect it
        by remembering when a level last grew; if it shrinks back
        within `flash_window_ms`, that's a flash.
        """
        info = levels.get(price)
        if info is None:
            info = {
                'appearances': 0,        # transitions 0 → positive
                'spikes': 0,             # size-increase events at this level
                'last_seen_ts': None,    # ts of last 0→positive transition
                'last_spike_ts': None,   # ts of last size increase
                'last_size': 0.0,
                'total_lifetime_ms': 0,  # cumulative time spent non-zero
                'flashes': 0,
            }
            levels[price] = info

        appeared = old_size <= 0 < new_size
        disappeared = old_size > 0 and new_size <= 0
        grew = new_size > old_size
        shrank_back = new_size < old_size

        if appeared:
            info['appearances'] += 1
            info['last_seen_ts'] = ts
            # Note: do NOT also set last_spike_ts here. A pure appear→disappear
            # cycle is a lifetime flash only; the spike-flash branch should
            # only fire when the level had grown (not when it first appeared),
            # otherwise flash_ratio is double-counted and exceeds 1.0.
            info['last_size'] = new_size
        elif disappeared:
            # Close out any non-zero lifetime
            if info['last_seen_ts'] is not None:
                lifetime = ts - info['last_seen_ts']
                info['total_lifetime_ms'] += max(0, lifetime)
                if 0 < lifetime <= flash_window_ms:
                    info['flashes'] += 1
                info['last_seen_ts'] = None
            # Close out any spike in progress — the dump counts as a flash too.
            if info['last_spike_ts'] is not None:
                spike_age = ts - info['last_spike_ts']
                if 0 < spike_age <= flash_window_ms:
                    # Only count if it had grown at all (any spike qualifies)
                    info['flashes'] += 1
                info['last_spike_ts'] = None
            info['last_size'] = 0.0
        elif grew:
            # Size is climbing — start (or extend) the spike window.
            if info['last_spike_ts'] is None:
                info['spikes'] += 1
                info['last_spike_ts'] = ts
            info['last_size'] = new_size
        elif shrank_back:
            # Size is dropping after a climb. If the spike was recent,
            # this is the dump half of a flash.
            if info['last_spike_ts'] is not None:
                spike_age = ts - info['last_spike_ts']
                if 0 < spike_age <= flash_window_ms:
                    info['flashes'] += 1
                info['last_spike_ts'] = None
            info['last_size'] = new_size

    @staticmethod
    def _collect_flash_levels(levels, side):
        """Convert internal level dicts into the public flash_levels shape."""
        result = []
        for price, info in levels.items():
            # Use the count of flashes relative to the total non-trivial
            # activity (appearances + spikes) so the ratio stays bounded.
            events = info['appearances'] + info['spikes']
            if events <= 0:
                continue
            flash_count = info['flashes']
            avg_lifetime = (info['total_lifetime_ms'] / info['appearances']
                            if info['appearances'] > 0 else 0)
            flash_ratio = flash_count / events
            result.append({
                'side': side,
                'price': price,
                'appearances': info['appearances'],
                'avg_lifetime_ms': avg_lifetime,
                'flashes': flash_count,
                'flash_ratio': flash_ratio,
            })
        return result

    @staticmethod
    def _compute_spoof_score(churn_ratio, flash_levels):
        """
        Combine churn_ratio (overall cancel pressure) and the worst
        flash_ratio (most suspicious single level) into a 0..1 score.

        The two components are weighted 50/50. The result is clamped
        to [0, 1] so callers can threshold directly.
        """
        worst_flash = 0.0
        for fl in flash_levels:
            if fl['flash_ratio'] > worst_flash:
                worst_flash = fl['flash_ratio']
        score = 0.5 * churn_ratio + 0.5 * worst_flash
        if score < 0:
            return 0.0
        if score > 1:
            return 1.0
        return score
