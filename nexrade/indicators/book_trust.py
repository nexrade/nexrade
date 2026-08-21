"""
Book Trust — how trustworthy is an orderbook, judged over time?

`SpoofFilter` inspects a SINGLE snapshot in space (an isolated thin level
near the touch). This indicator is the temporal half: you snap the same
orderbook repeatedly over a window (seconds to a few minutes) and it tells
you whether the visible liquidity is *stable and real* or *churning and
fake*.

Real liquidity **persists** — the same price levels sit there snapshot
after snapshot. Spoofed liquidity **rotates and flashes** — levels appear,
bait the touch, and get pulled, so the set of visible levels keeps changing
and the spread/depth jitter. BookTrust turns those observations into a
``trust_score`` in ``[0, 1]`` (1 = trustworthy) plus a categorical verdict.

Four components, combined by weight:

* ``persistence_score`` (50%) — size-weighted fraction of snapshots each
  visible level survives. The core signal: do the same levels stick around?
* ``depth_stability``  (20%) — how steady the total visible size near the
  touch is. Big swings mean large orders being added/pulled.
* ``spread_stability`` (20%) — how steady the bid/ask spread is. A flickering
  spread is a classic touch-gaming tell.
* ``touch_stability``  (10%) — how often the best bid/ask price holds still
  between consecutive snapshots.

Each stability metric is ``1 / (1 + CV)`` where CV is the coefficient of
variation (std/mean) of the series — so 1.0 means perfectly steady and the
score degrades smoothly as variability grows. Never raises on bad input.

Input contract: a sequence of snapshots. Each element is EITHER a plain
normalised orderbook ``{'bids': [...], 'asks': [...]}`` OR the wrapper form
used by OrderBookRefreshRate, ``{'timestamp': ms, 'orderbook': {...}}``.
Timestamps are optional (only used to report ``window_ms``).
"""

from .spoof_filter import SpoofFilter


class BookTrust:
    """
    Score how trustworthy an orderbook is from a stream of snapshots.

    Usage:
        # snap the book every few seconds for a couple of minutes
        snapshots = []
        for _ in range(30):
            snapshots.append(exchange.get_orderbook_normalize('FLOWUSDT', 20))
            time.sleep(4)

        bt = BookTrust(depth=10)
        result = bt.calculate(snapshots)
        # {
        #   'trust_score':       0.83,        # 0..1, higher = more trustworthy
        #   'verdict':           'trustworthy',
        #   'persistence_score': 0.90,
        #   'bid_persistence':   0.88,
        #   'ask_persistence':   0.92,
        #   'depth_stability':   0.75,
        #   'spread_stability':  0.81,
        #   'touch_stability':   0.66,
        #   'avg_spread':        0.0018,
        #   'avg_mid':           0.0268,
        #   'snapshot_count':    30,
        #   'window_ms':         116000,
        #   'sufficient_data':   True,
        # }

    Feed the verdict into your bot: only act on signals when
    ``trust_score`` is above your threshold, or down-weight them otherwise.
    """

    # Component weights (sum to 1.0).
    W_PERSISTENCE = 0.50
    W_DEPTH = 0.20
    W_SPREAD = 0.20
    W_TOUCH = 0.10

    def __init__(self, depth=10, trustworthy_at=0.7, suspicious_at=0.4):
        """
        Args:
            depth:          Top-N levels per side considered (default 10).
            trustworthy_at: ``trust_score`` at/above this → 'trustworthy'
                            (default 0.7).
            suspicious_at:  ``trust_score`` at/above this but below
                            ``trustworthy_at`` → 'suspicious'; below it →
                            'untrustworthy' (default 0.4).
        """
        self.depth = max(1, int(depth))
        self.trustworthy_at = float(trustworthy_at)
        self.suspicious_at = float(suspicious_at)

    # --------------------------------------------------------------- helpers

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

    def _extract(self, snap):
        """Return {'ts', 'bids', 'asks'} for one snapshot, or None if bad.

        Accepts either a plain orderbook dict or a
        ``{'timestamp':..., 'orderbook': {...}}`` wrapper.
        """
        if not isinstance(snap, dict):
            return None
        ts = None
        ob = snap
        if 'bids' not in snap or 'asks' not in snap:
            ob = snap.get('orderbook')
            try:
                ts = int(snap.get('timestamp'))
            except (TypeError, ValueError):
                ts = None
        if not isinstance(ob, dict):
            return None
        bids = self._parse_levels(ob.get('bids'), self.depth)
        asks = self._parse_levels(ob.get('asks'), self.depth)
        if not bids or not asks:
            return None
        return {'ts': ts, 'bids': bids, 'asks': asks}

    @staticmethod
    def _mean(values):
        return sum(values) / len(values) if values else 0.0

    @classmethod
    def _std(cls, values):
        if len(values) < 2:
            return 0.0
        m = cls._mean(values)
        return (sum((x - m) ** 2 for x in values) / len(values)) ** 0.5

    @classmethod
    def _stability(cls, series):
        """1/(1+CV) of a positive series; 1.0 when flat or too short."""
        if len(series) < 2:
            return 1.0
        m = cls._mean(series)
        if m <= 0:
            return 1.0
        cv = cls._std(series) / m
        return 1.0 / (1.0 + cv)

    @staticmethod
    def _persistence(snap_levels):
        """Size-weighted persistence of one side across snapshots.

        ``snap_levels`` is a list (per snapshot) of [(price, size), ...].
        Returns a score in [0, 1]: the appearance-fraction of each level
        averaged with its mean size as the weight.
        """
        n = len(snap_levels)
        if n == 0:
            return 0.0
        appearances = {}
        size_sum = {}
        for levels in snap_levels:
            for price, size in levels:
                appearances[price] = appearances.get(price, 0) + 1
                size_sum[price] = size_sum.get(price, 0.0) + size
        if not appearances:
            return 0.0
        num = 0.0
        den = 0.0
        for price, count in appearances.items():
            avg_size = size_sum[price] / count
            weight = avg_size if avg_size > 0 else 1e-12
            num += weight * (count / n)
            den += weight
        return num / den if den > 0 else 0.0

    # --------------------------------------------------------------- calculate

    def calculate(self, snapshots):
        """
        Score the trustworthiness of an orderbook over a snapshot stream.

        Args:
            snapshots: list of orderbooks (or ``{'timestamp','orderbook'}``
                       wrappers), ideally in time order. Two or more valid
                       snapshots are needed for a meaningful score.

        Returns:
            dict — see class docstring. With fewer than two valid snapshots
            the scores are 0 and ``verdict`` is ``'insufficient_data'``.
        """
        empty = {
            'trust_score': 0.0,
            'verdict': 'insufficient_data',
            'persistence_score': 0.0,
            'bid_persistence': 0.0,
            'ask_persistence': 0.0,
            'depth_stability': 0.0,
            'spread_stability': 0.0,
            'touch_stability': 0.0,
            'avg_spread': 0.0,
            'avg_mid': 0.0,
            'snapshot_count': 0,
            'window_ms': 0,
            'sufficient_data': False,
        }
        if not snapshots:
            return empty

        norm = [n for n in (self._extract(s) for s in snapshots) if n is not None]
        empty['snapshot_count'] = len(norm)
        if len(norm) < 2:
            return empty

        # Optional window reporting when timestamps are present.
        ts_list = [n['ts'] for n in norm if n['ts'] is not None]
        if len(ts_list) >= 2:
            empty['window_ms'] = max(0, max(ts_list) - min(ts_list))

        bid_snaps = [n['bids'] for n in norm]
        ask_snaps = [n['asks'] for n in norm]

        # Per-snapshot scalars.
        spreads = []
        mids = []
        depths = []
        for n in norm:
            bb = n['bids'][0][0]
            ba = n['asks'][0][0]
            spreads.append(ba - bb)
            mids.append((bb + ba) / 2.0)
            depths.append(sum(sz for _, sz in n['bids'])
                          + sum(sz for _, sz in n['asks']))

        # Touch stability: fraction of consecutive steps where BOTH best
        # bid and best ask prices hold still.
        steps = len(norm) - 1
        steady = 0
        for i in range(steps):
            if (norm[i]['bids'][0][0] == norm[i + 1]['bids'][0][0]
                    and norm[i]['asks'][0][0] == norm[i + 1]['asks'][0][0]):
                steady += 1
        touch_stability = steady / steps if steps > 0 else 1.0

        bid_persistence = self._persistence(bid_snaps)
        ask_persistence = self._persistence(ask_snaps)
        persistence_score = (bid_persistence + ask_persistence) / 2.0
        depth_stability = self._stability(depths)
        spread_stability = self._stability(spreads)

        trust_score = (self.W_PERSISTENCE * persistence_score
                       + self.W_DEPTH * depth_stability
                       + self.W_SPREAD * spread_stability
                       + self.W_TOUCH * touch_stability)
        trust_score = max(0.0, min(1.0, trust_score))

        if trust_score >= self.trustworthy_at:
            verdict = 'trustworthy'
        elif trust_score >= self.suspicious_at:
            verdict = 'suspicious'
        else:
            verdict = 'untrustworthy'

        return {
            'trust_score': trust_score,
            'verdict': verdict,
            'persistence_score': persistence_score,
            'bid_persistence': bid_persistence,
            'ask_persistence': ask_persistence,
            'depth_stability': depth_stability,
            'spread_stability': spread_stability,
            'touch_stability': touch_stability,
            'avg_spread': self._mean(spreads),
            'avg_mid': self._mean(mids),
            'snapshot_count': len(norm),
            'window_ms': empty['window_ms'],
            'sufficient_data': True,
        }

    def calculate_single(self, snapshots):
        """Alias for ``calculate(snapshots)`` for symmetry with other indicators."""
        return self.calculate(snapshots)


# ── Combined pipeline ────────────────────────────────────────────────────────

def _unwrap_snapshot(snap):
    """Return ``(orderbook_dict, timestamp_ms)`` or ``(None, None)`` if bad.

    Accepts a plain orderbook or a ``{'timestamp','orderbook'}`` wrapper.
    """
    if not isinstance(snap, dict):
        return None, None
    if 'bids' in snap and 'asks' in snap:
        return snap, None
    ob = snap.get('orderbook')
    try:
        ts = int(snap.get('timestamp'))
    except (TypeError, ValueError):
        ts = None
    if isinstance(ob, dict) and 'bids' in ob and 'asks' in ob:
        return ob, ts
    return None, None


def clean_and_score(snapshots, depth=10, spoof_filter=None, book_trust=None,
                    **trust_kwargs):
    """
    Clean every snapshot with :class:`SpoofFilter`, then score the cleaned
    stream with :class:`BookTrust`.

    Why clean first: a trust reading computed on raw snapshots is polluted by
    the spoofs themselves — a flashing spoof drags trust down, while a spoofed
    wall parked for minutes can *inflate* persistence. Removing the fake
    levels first means ``trust_score`` reflects only the real, tradeable
    liquidity. The spoof stats also tell you how much manipulation the book
    saw over the window.

    Args:
        snapshots:   list of orderbooks (or ``{'timestamp','orderbook'}``
                     wrappers), in time order.
        depth:       top-N levels per side (passed to a default BookTrust).
        spoof_filter: optional pre-configured :class:`SpoofFilter`.
        book_trust:  optional pre-configured :class:`BookTrust` (overrides
                     ``depth`` / ``trust_kwargs``).
        trust_kwargs: extra kwargs forwarded to ``BookTrust(...)`` when
                     ``book_trust`` is not given (e.g. ``trustworthy_at=0.8``).

    Returns:
        dict — every :meth:`BookTrust.calculate` field, plus:
            ``orderbook``              the CLEANED latest snapshot, drop-in
                                       ``{'bids': [...], 'asks': [...]}`` —
                                       feed this into your signal
            ``spoofs_removed_total``   total levels removed across all snaps
            ``snapshots_with_spoofs``  snaps that had at least one removal
            ``spoof_rate``             snapshots_with_spoofs / valid snaps

    Usage:
        snaps = [exchange.get_orderbook_normalize('FLOWUSDT', 20) for _ in range(30)]
        out = clean_and_score(snaps, depth=10)
        # out['trust_score'], out['verdict'], out['spoof_rate']
        # out['orderbook'] -> cleaned book to build your signal on
    """
    sf = spoof_filter or SpoofFilter()
    bt = book_trust or BookTrust(depth=depth, **trust_kwargs)

    cleaned_stream = []
    spoofs_total = 0
    snaps_with_spoofs = 0
    n_valid = 0
    last_cleaned_ob = {'bids': [], 'asks': []}

    for snap in (snapshots or []):
        ob, ts = _unwrap_snapshot(snap)
        if ob is None:
            continue
        clean = sf.calculate(ob)
        n_removed = clean['removed_count']
        spoofs_total += n_removed
        if n_removed > 0:
            snaps_with_spoofs += 1
        cleaned_ob = {'bids': clean['bids'], 'asks': clean['asks']}
        if not cleaned_ob['bids'] or not cleaned_ob['asks']:
            continue  # don't feed an emptied book to BookTrust
        n_valid += 1
        last_cleaned_ob = cleaned_ob
        if ts is not None:
            cleaned_stream.append({'timestamp': ts, 'orderbook': cleaned_ob})
        else:
            cleaned_stream.append(cleaned_ob)

    result = bt.calculate(cleaned_stream)
    result['orderbook'] = last_cleaned_ob
    result['spoofs_removed_total'] = spoofs_total
    result['snapshots_with_spoofs'] = snaps_with_spoofs
    result['spoof_rate'] = (snaps_with_spoofs / n_valid) if n_valid > 0 else 0.0
    return result
