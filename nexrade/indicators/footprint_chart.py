"""
Footprint Chart — candle-level buy/sell volume profile.

A footprint chart shows the exact buy vs sell volume traded at each
price level inside every candle. "Imbalance" cells (heavy buy or sell
delta at one level) reveal strong-conviction zones:

  * Heavy buy delta at support  → institutional accumulation
  * Heavy sell delta at resistance → institutional distribution

This is the granularity scalpers and day traders use to pick entries
inside a bar — far more precise than candle-level delta alone.

Inputs:
  klines = [[timestamp, open, high, low, close, volume,
             quote_volume, trades_count], ...]
  trades = [{'price': float, 'quantity': float,
             'timestamp': int, 'is_buyer_maker': bool}, ...]
Both are normalised outputs from nexrade SDKs.
"""


class FootprintChart:
    """
    Build a per-candle footprint (buy vs sell volume at each price level).

    For each candle in `klines`, trades whose timestamps fall within
    `[candle_open_ts, candle_close_ts)` are bucketed by price into
    `levels` evenly-spaced slices across the candle's [low, high]
    range. Each bucket reports buy volume, sell volume, net delta,
    total volume, and an imbalance ratio.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '5m', limit=100)
        trades = exchange.get_market_trades_normalize('BTCUSDT', limit=5000)
        fp = FootprintChart(levels=10)
        candles = fp.calculate(klines, trades)
        # Each candle: {
        #   'timestamp': 1719000000000,
        #   'open': ..., 'high': ..., 'low': ..., 'close': ...,
        #   'levels': [
        #     [price, buy_volume, sell_volume, delta, total, imbalance],
        #     ...
        #   ],
        #   'total_buy': ..., 'total_sell': ..., 'total_delta': ...,
        #   'max_imbalance_level': [price, imbalance, 'buy'|'sell'],
        # }
    """

    def __init__(self, levels=10):
        """
        Args:
            levels: Number of price buckets per candle (default 10).
                    More levels = finer granularity but sparser buckets.
        """
        self.levels = max(2, int(levels))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _parse_kline(kline):
        """Read canonical normalized kline fields, returning None on error."""
        if not isinstance(kline, (list, tuple)) or len(kline) < 5:
            return None
        try:
            return {
                'timestamp': int(kline[0]),
                'open':      float(kline[1]),
                'high':      float(kline[2]),
                'low':       float(kline[3]),
                'close':     float(kline[4]),
            }
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_trade(trade):
        """Read canonical normalized trade fields, returning None on error."""
        if not isinstance(trade, dict):
            return None
        try:
            return {
                'price':          float(trade['price']),
                'quantity':       float(trade['quantity']),
                'timestamp':      int(trade['timestamp']),
                'is_buyer_maker': bool(trade['is_buyer_maker']),
            }
        except (KeyError, TypeError, ValueError):
            return None

    def _bucket_index(self, price, low, bucket_size):
        """Index of the bucket containing `price`; clamped to [0, levels)."""
        if bucket_size <= 0:
            return 0
        idx = int((price - low) / bucket_size)
        if idx < 0:
            return 0
        if idx >= self.levels:
            return self.levels - 1
        return idx

    # --------------------------------------------------------------- calculate

    def calculate(self, klines, trades):
        """
        Build the per-candle footprint.

        Args:
            klines: list of normalized klines (ascending by timestamp).
            trades: list of normalized trades. Trades outside any candle's
                    `[open_ts, next_open_ts)` window are dropped — pass
                    enough trades to cover the full kline range.

        Returns:
            list of dicts (one per candle, in input order). Empty candles
            (no trades in window) still appear with all-zero levels.
            The final candle's close bound is derived from the prior
            candle's interval when at least two candles are supplied;
            otherwise it defaults to `open_ts + 60_000` (single-candle
            input has no neighbour to copy from). Use `calculate_for_candle`
            for an exact window on a live bar.
        """
        if not klines or not isinstance(klines, (list, tuple)):
            return []

        parsed_klines = []
        for k in klines:
            pk = self._parse_kline(k)
            if pk is not None:
                parsed_klines.append(pk)
        if not parsed_klines:
            return []

        # Pre-parse trades once; defensive against malformed entries.
        parsed_trades = []
        if trades:
            for t in trades:
                pt = self._parse_trade(t)
                if pt is not None:
                    parsed_trades.append(pt)

        result = []
        n = len(parsed_klines)
        for i, k in enumerate(parsed_klines):
            open_ts = k['timestamp']
            if i + 1 < n:
                close_ts = parsed_klines[i + 1]['timestamp']
            elif n >= 2:
                # Final candle — derive the close bound from the prior
                # candle's interval so non-1m candles are handled correctly.
                prev_open = parsed_klines[i - 1]['timestamp']
                interval = open_ts - prev_open
                close_ts = open_ts + (interval if interval > 0 else 60_000)
            else:
                # Single-candle input — fall back to a generous default.
                close_ts = open_ts + 60_000
            result.append(self._build_levels(k, open_ts, close_ts, parsed_trades))
        return result

    # -- internal: stitch klines + bucket ----------------------------------

    def _build_levels(self, k, open_ts, close_ts, parsed_trades):
        """Build zero-filled levels then aggregate trades in window."""
        low = k['low']
        high = k['high']
        price_range = high - low
        bucket_size = price_range / self.levels if price_range > 0 else 0.0

        levels = []
        for i in range(self.levels):
            level_price = low + bucket_size * (i + 0.5) if bucket_size > 0 else low
            levels.append([level_price, 0.0, 0.0, 0.0, 0.0, 0.0])
            # [price, buy_vol, sell_vol, delta, total, imbalance]

        total_buy = 0.0
        total_sell = 0.0
        for t in parsed_trades:
            if t['timestamp'] < open_ts or t['timestamp'] >= close_ts:
                continue
            if t['price'] < low or t['price'] > high:
                continue
            idx = self._bucket_index(t['price'], low, bucket_size)
            if t['is_buyer_maker']:
                levels[idx][2] += t['quantity']
                total_sell += t['quantity']
            else:
                levels[idx][1] += t['quantity']
                total_buy += t['quantity']

        # Fill delta/total/imbalance per level.
        max_imbalance = 0.0
        max_imbalance_level = None
        for lvl in levels:
            buy_v = lvl[1]
            sell_v = lvl[2]
            lvl[3] = buy_v - sell_v
            lvl[4] = buy_v + sell_v
            total = lvl[4]
            lvl[5] = ((buy_v - sell_v) / total) if total > 0 else 0.0
            if abs(lvl[5]) > abs(max_imbalance) and total > 0:
                max_imbalance = lvl[5]
                max_imbalance_level = [
                    lvl[0],
                    lvl[5],
                    'buy' if lvl[5] > 0 else 'sell',
                    lvl[3],
                    lvl[4],
                ]

        return {
            'timestamp': k['timestamp'],
            'open': k['open'],
            'high': k['high'],
            'low': k['low'],
            'close': k['close'],
            'levels': levels,
            'total_buy': total_buy,
            'total_sell': total_sell,
            'total_delta': total_buy - total_sell,
            'max_imbalance_level': max_imbalance_level,
        }

    def calculate_for_candle(self, candle, trades, open_ts=None, close_ts=None):
        """
        Convenience for a single candle.

        Args:
            candle: normalized kline `[ts, o, h, l, c, ...]`
            trades: list of normalized trades
            open_ts: candle open timestamp (ms). Defaults to candle[0].
            close_ts: candle close timestamp (ms). Defaults to open_ts +
                      60_000 if not provided.

        Returns:
            dict — same shape as items returned by `calculate`.
        """
        k = self._parse_kline(candle)
        if k is None:
            return {
                'timestamp': 0, 'open': 0, 'high': 0, 'low': 0, 'close': 0,
                'levels': [], 'total_buy': 0, 'total_sell': 0,
                'total_delta': 0, 'max_imbalance_level': None,
            }
        if open_ts is None:
            open_ts = k['timestamp']
        if close_ts is None:
            close_ts = open_ts + 60_000

        parsed_trades = []
        if trades:
            for t in trades:
                pt = self._parse_trade(t)
                if pt is not None:
                    parsed_trades.append(pt)

        return self._build_levels(k, open_ts, close_ts, parsed_trades)
