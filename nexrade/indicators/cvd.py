"""
Cumulative Volume Delta (CVD)

Running sum of (buy_volume - sell_volume) from market trades. The "delta"
in CVD is the signed volume per trade: positive when the taker bought,
negative when the taker sold.

    Buy_i  = Quantity_i if not is_buyer_maker else 0
    Sell_i = Quantity_i if     is_buyer_maker else 0
    CVD_t  = CVD_{t-1} + (Buy_i - Sell_i)

Interpretation:
    CVD rising with price  → real demand, trend confirmed.
    CVD falling with price → real supply, trend confirmed.
    CVD rising with price falling → bullish divergence (accumulation).
    CVD falling with price rising  → bearish divergence (distribution).

Unlike `BuySellPressure`, CVD is a *running* series indexed by bar
timestamp, so it can be aligned with price action for divergence reads.
Unlike `OBV`, it is *signed* — buys and sells cancel out, so flat-price
churn does not accumulate noise the way OBV does.

Input contract (from get_market_trades_normalize):
    trades = [{'price': float, 'quantity': float,
               'timestamp': int, 'is_buyer_maker': bool}, ...]
"""


class CVD:
    """
    Calculate Cumulative Volume Delta from market trades.

    Usage:
        trades = exchange.get_market_trades_normalize('BTCUSDT', limit=500)
        cvd = CVD()
        latest = cvd.calculate_single(trades)
    """

    def __init__(self):
        """No configurable parameters."""
        pass

    def calculate(self, trades):
        """
        Args:
            trades: List of trade dicts with keys: price, quantity,
                    timestamp, is_buyer_maker.

        Returns:
            List of [timestamp, cvd_value] — one entry per unique
            timestamp, in the order trades are supplied.

            Empty list if `trades` is empty or all entries are malformed.
        """
        if not trades:
            return []

        result = []
        cvd_value = 0.0

        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                quantity = float(trade['quantity'])
                is_sell = bool(trade['is_buyer_maker'])
                timestamp = int(trade['timestamp'])
            except (KeyError, TypeError, ValueError):
                continue

            cvd_value += -quantity if is_sell else quantity
            result.append([timestamp, cvd_value])

        return result

    def calculate_single(self, trades):
        """
        Returns the latest CVD value (0.0 if no data).

        Note: returns 0.0 (not the dict used by other indicators) for
        symmetry with scalar indicators. The full series is available
        from `calculate()`.
        """
        history = self.calculate(trades)
        return history[-1][1] if history else 0.0

    def resample_by_time_window(self, trades, window_minutes=5):
        """
        Aggregate CVD into fixed time windows — useful for charting the
        delta as a bar series alongside price.

        Returns:
            List of [window_start_ts, buy_volume, sell_volume, delta]
            in ascending timestamp order.
        """
        if not trades:
            return []

        # Build the per-trade signed delta first, keeping only well-formed
        # entries. Sort by timestamp so window key assignment is stable.
        deltas = []
        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                quantity = float(trade['quantity'])
                is_sell = bool(trade['is_buyer_maker'])
                timestamp = int(trade['timestamp'])
            except (KeyError, TypeError, ValueError):
                continue
            signed = -quantity if is_sell else quantity
            deltas.append((timestamp, quantity if not is_sell else 0.0,
                           quantity if is_sell else 0.0, signed))

        if not deltas:
            return []

        deltas.sort(key=lambda x: x[0])
        window_ms = int(window_minutes) * 60 * 1000
        first_ts = deltas[0][0]

        windows = {}
        for ts, buy, sell, _delta in deltas:
            window_key = ((ts - first_ts) // window_ms) * window_ms + first_ts
            if window_key not in windows:
                windows[window_key] = [0.0, 0.0]  # [buy_vol, sell_vol]
            windows[window_key][0] += buy
            windows[window_key][1] += sell

        result = []
        for window_key in sorted(windows.keys()):
            buy_vol, sell_vol = windows[window_key]
            result.append([window_key, buy_vol, sell_vol, buy_vol - sell_vol])
        return result
