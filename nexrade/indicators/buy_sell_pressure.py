"""
Buy/Sell Pressure & Whale Alerts — market trades based indicator.

Two complementary views of executed-trade flow:

  1. Aggregate pressure — total buy vs sell volume and the signed delta.
     The `pressure` field is `delta / total_volume` in `[-1, +1]`.

  2. Whale alerts — `calculate_large_trades` filters trades by size
     (configurable percentile or absolute USD notional threshold) and
     reports `whale_pressure` for the subset. Use it to:
       * confirm institutional interest (cluster of large buys at a level)
       * spot distribution early (block sells hitting the bid)

Input contract (from get_market_trades_normalize):
    trades = [{'price': float, 'quantity': float,
               'timestamp': int, 'is_buyer_maker': bool}, ...]
"""


class BuySellPressure:
    """
    Calculate buy/sell pressure and whale (block-trade) alerts from
    market trades data. Analyzes actual executed trades to determine
    market sentiment and detect large-player activity.

    Input contract (from get_market_trades_normalize):
        trades = [{'price': float, 'quantity': float,
                   'timestamp': int, 'is_buyer_maker': bool}, ...]

    Usage:
        trades = exchange.get_market_trades_normalize('BTCUSDT', limit=500)
        bsp = BuySellPressure()
        pressure = bsp.calculate(trades)
        whales = bsp.calculate_large_trades(trades, threshold_percentile=90)
    """

    def __init__(self):
        """
        No configurable parameters
        """
        pass

    def calculate(self, trades):
        """
        Calculate buy/sell pressure from trades

        Args:
            trades: List of trade dicts with keys: price, quantity, timestamp, is_buyer_maker
                    is_buyer_maker: True = sell (taker sold), False = buy (taker bought)

        Returns:
            dict with keys:
                - buy_volume: total buy volume
                - sell_volume: total sell volume
                - buy_count: number of buy trades
                - sell_count: number of sell trades
                - pressure: float (-1 to 1, positive = buying pressure)
                - delta: buy_volume - sell_volume
        """
        if not trades:
            return {
                'buy_volume': 0,
                'sell_volume': 0,
                'buy_count': 0,
                'sell_count': 0,
                'pressure': 0,
                'delta': 0
            }

        buy_volume = 0
        sell_volume = 0
        buy_count = 0
        sell_count = 0

        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                # Only read canonical normalized fields — never raw exchange aliases.
                quantity = float(trade['quantity'])
                is_sell = bool(trade['is_buyer_maker'])
            except (KeyError, TypeError, ValueError):
                continue

            if is_sell:
                sell_volume += quantity
                sell_count += 1
            else:
                buy_volume += quantity
                buy_count += 1

        total_volume = buy_volume + sell_volume
        delta = buy_volume - sell_volume

        if total_volume == 0:
            pressure = 0
        else:
            pressure = delta / total_volume

        return {
            'buy_volume': buy_volume,
            'sell_volume': sell_volume,
            'buy_count': buy_count,
            'sell_count': sell_count,
            'pressure': pressure,
            'delta': delta
        }

    def calculate_large_trades(self, trades, threshold_percentile=90,
                               min_notional_usd=None):
        """
        Analyze large trades (whales) separately — for whale alerts.

        Trades are flagged "large" by EITHER:
          * size at or above the `threshold_percentile` of the trade-size
            distribution in this window (default 90th percentile), OR
          * USD notional `price * quantity` at or above `min_notional_usd`
            when provided (e.g. 500_000 for "$500K+ block trades").

        Args:
            trades: list of trades
            threshold_percentile: percentile of trade size considered
                "large" (default 90)
            min_notional_usd: optional absolute USD floor for a trade to
                count as a block trade. Useful when whale size varies
                per asset.

        Returns:
            dict with keys:
                - large_buy_volume: total base volume of large aggressive buys
                - large_sell_volume: total base volume of large aggressive sells
                - large_trades_count: number of trades flagged as large
                - large_buy_notional: USD notional of large buys
                - large_sell_notional: USD notional of large sells
                - whale_pressure: (buy - sell) / total in [-1, +1]
                - threshold: size threshold used (base-asset units)
                - min_notional_usd: echo of the absolute floor (or None)
        """
        if not trades:
            return {
                'large_buy_volume': 0,
                'large_sell_volume': 0,
                'large_trades_count': 0,
                'large_buy_notional': 0,
                'large_sell_notional': 0,
                'whale_pressure': 0,
                'threshold': 0,
                'min_notional_usd': min_notional_usd,
            }

        # Get all trade sizes — defensive against malformed entries.
        # Only read canonical normalized fields.
        sizes = []
        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                sizes.append(float(trade['quantity']))
            except (KeyError, TypeError, ValueError):
                continue
        sizes.sort()

        # Find size threshold for large trades
        threshold_idx = int(len(sizes) * (threshold_percentile / 100))
        if threshold_idx >= len(sizes):
            threshold_idx = len(sizes) - 1
        size_threshold = sizes[threshold_idx] if sizes else 0

        # Analyze large trades
        large_buy_volume = 0
        large_sell_volume = 0
        large_buy_notional = 0
        large_sell_notional = 0
        large_trades_count = 0

        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                quantity = float(trade['quantity'])
                price = float(trade['price'])
            except (KeyError, TypeError, ValueError):
                continue

            notional = quantity * price
            is_large = quantity >= size_threshold
            if min_notional_usd is not None and notional >= min_notional_usd:
                is_large = True
            if not is_large:
                continue

            large_trades_count += 1
            is_sell = bool(trade['is_buyer_maker'])

            if is_sell:
                large_sell_volume += quantity
                large_sell_notional += notional
            else:
                large_buy_volume += quantity
                large_buy_notional += notional

        total_large = large_buy_volume + large_sell_volume
        if total_large == 0:
            whale_pressure = 0
        else:
            whale_pressure = (large_buy_volume - large_sell_volume) / total_large

        return {
            'large_buy_volume': large_buy_volume,
            'large_sell_volume': large_sell_volume,
            'large_trades_count': large_trades_count,
            'large_buy_notional': large_buy_notional,
            'large_sell_notional': large_sell_notional,
            'whale_pressure': whale_pressure,
            'threshold': size_threshold,
            'min_notional_usd': min_notional_usd,
        }

    def calculate_by_time_window(self, trades, window_minutes=5):
        """
        Calculate pressure within time windows

        Args:
            trades: list of trades (must have timestamp)
            window_minutes: window size in minutes

        Returns:
            list of [timestamp, buy_volume, sell_volume, pressure] per window
        """
        if not trades:
            return []

        # Sort by timestamp
        sorted_trades = sorted(trades, key=lambda x: x.get('timestamp', x.get('time', 0)))

        if not sorted_trades:
            return []

        # Group into windows. Only read canonical normalized fields.
        window_ms = window_minutes * 60 * 1000

        # Get first valid timestamp
        first_time = 0
        for t in sorted_trades:
            if isinstance(t, dict) and 'timestamp' in t:
                try:
                    first_time = int(t['timestamp'])
                    break
                except (TypeError, ValueError):
                    continue

        windows = {}
        for trade in sorted_trades:
            if not isinstance(trade, dict):
                continue
            try:
                timestamp = int(trade['timestamp'])
                quantity = float(trade['quantity'])
                is_sell = bool(trade['is_buyer_maker'])
            except (KeyError, TypeError, ValueError):
                continue

            window_key = ((timestamp - first_time) // window_ms) * window_ms + first_time

            if window_key not in windows:
                windows[window_key] = {'buy': 0, 'sell': 0}

            if is_sell:
                windows[window_key]['sell'] += quantity
            else:
                windows[window_key]['buy'] += quantity

        # Build result
        result = []
        for timestamp in sorted(windows.keys()):
            data = windows[timestamp]
            total = data['buy'] + data['sell']
            pressure = (data['buy'] - data['sell']) / total if total > 0 else 0

            result.append([timestamp, data['buy'], data['sell'], pressure])

        return result
