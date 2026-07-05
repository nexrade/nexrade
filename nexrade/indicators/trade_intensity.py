"""
Trade Intensity & Aggression — market trades based indicator.

Trade flow analysis: measures how many trades are hitting the market
per second and whether they're lifting asks (aggressive buys) or hitting
bids (aggressive sells). A spike in aggressive buying with increasing
frequency = momentum building.

Input contract (from get_market_trades_normalize):
    trades = [{'price': float, 'quantity': float,
               'timestamp': int, 'is_buyer_maker': bool}, ...]

`is_buyer_maker` interpretation:
    False  → taker bought (aggressive buy, lifted the ask)
    True   → taker sold (aggressive sell, hit the bid)
"""


class TradeIntensity:
    """
    Calculate trade frequency and aggression from market trades.

    Measures trading activity and aggressive buying/selling — useful as a
    real-time momentum gauge. A spike in aggressive buys with rising
    trades_per_second typically signals momentum building.

    Input contract (from get_market_trades_normalize):
        trades = [{'price': float, 'quantity': float,
                   'timestamp': int, 'is_buyer_maker': bool}, ...]

    Usage:
        trades = exchange.get_market_trades_normalize('BTCUSDT', limit=500)
        ti = TradeIntensity()
        intensity = ti.calculate(trades)
    """

    def __init__(self):
        """
        No configurable parameters
        """
        pass

    def calculate(self, trades):
        """
        Calculate trade intensity / aggression metrics.

        Args:
            trades: List of trade dicts from `get_market_trades_normalize`.

        Returns:
            dict with keys:
                - total_trades: total number of trades in the window
                - total_volume: total base-asset volume traded
                - avg_trade_size: mean size per trade
                - trades_per_second: trades / second (real-time frequency)
                - trades_per_minute: trades / minute (smoother aggregate)
                - aggressive_buy_ratio: ratio of aggressive buys in [0, 1]
                - aggressive_sell_ratio: ratio of aggressive sells in [0, 1]
                - aggression_delta: buy_ratio - sell_ratio in [-1, +1]
        """
        if not trades or len(trades) < 2:
            return {
                'total_trades': 0,
                'total_volume': 0,
                'avg_trade_size': 0,
                'trades_per_second': 0,
                'trades_per_minute': 0,
                'aggressive_buy_ratio': 0,
                'aggressive_sell_ratio': 0,
                'aggression_delta': 0,
            }

        total_volume = 0
        aggressive_buys = 0
        aggressive_sells = 0
        valid_trades = 0

        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                # Validate BOTH canonical fields up front; skip the trade
                # entirely if either is missing or malformed.
                quantity = float(trade['quantity'])
                is_buyer_maker = bool(trade['is_buyer_maker'])
            except (KeyError, TypeError, ValueError):
                continue
            total_volume += quantity
            valid_trades += 1
            # False = taker bought (aggressive buy); True = taker sold.
            if is_buyer_maker:
                aggressive_sells += 1
            else:
                aggressive_buys += 1

        # total_trades is the count of VALIDATED trades (not raw input
        # length) — the previous `len(trades)` denominator pulled filtered
        # malformed trades into every rate and ratio.
        total_trades = valid_trades
        avg_trade_size = total_volume / total_trades if total_trades > 0 else 0

        # Calculate time span — only read canonical normalized fields
        def _safe_ts(t):
            if not isinstance(t, dict):
                return 0
            try:
                return float(t['timestamp'])
            except (KeyError, TypeError, ValueError):
                return 0

        first_time = _safe_ts(trades[0]) if trades else 0
        last_time = _safe_ts(trades[-1]) if trades else 0
        time_span_seconds = (last_time - first_time) / 1000.0   # ms → seconds
        time_span_minutes = time_span_seconds / 60.0

        if time_span_seconds > 0:
            trades_per_second = total_trades / time_span_seconds
        else:
            trades_per_second = 0
        if time_span_minutes > 0:
            trades_per_minute = total_trades / time_span_minutes
        else:
            trades_per_minute = 0

        aggressive_buy_ratio = aggressive_buys / total_trades if total_trades > 0 else 0
        aggressive_sell_ratio = aggressive_sells / total_trades if total_trades > 0 else 0
        aggression_delta = aggressive_buy_ratio - aggressive_sell_ratio

        return {
            'total_trades': total_trades,
            'total_volume': total_volume,
            'avg_trade_size': avg_trade_size,
            'trades_per_second': trades_per_second,
            'trades_per_minute': trades_per_minute,
            'aggressive_buy_ratio': aggressive_buy_ratio,
            'aggressive_sell_ratio': aggressive_sell_ratio,
            'aggression_delta': aggression_delta,
        }

    def calculate_price_impact(self, trades):
        """
        Calculate average price impact of trades

        Returns:
            dict with price impact metrics
        """
        if not trades or len(trades) < 2:
            return {
                'avg_price_change': 0,
                'price_momentum': 0,
                'volatility': 0
            }

        price_changes = []
        prices = []

        for i in range(1, len(trades)):
            prev_trade = trades[i - 1]
            curr_trade = trades[i]
            if not isinstance(prev_trade, dict) or not isinstance(curr_trade, dict):
                continue
            try:
                # Only read canonical normalized fields
                prev_price = float(prev_trade['price'])
                curr_price = float(curr_trade['price'])
            except (KeyError, TypeError, ValueError):
                continue
            prices.append(curr_price)

            if prev_price > 0:
                price_change = ((curr_price - prev_price) / prev_price) * 100
                price_changes.append(price_change)

        if not price_changes:
            return {
                'avg_price_change': 0,
                'price_momentum': 0,
                'volatility': 0
            }

        avg_price_change = sum(price_changes) / len(price_changes)

        # Price momentum (sum of price changes weighted by recency)
        momentum = 0
        for i, change in enumerate(price_changes):
            weight = (i + 1) / len(price_changes)  # More recent = higher weight
            momentum += change * weight

        # Volatility (standard deviation of price changes)
        variance = sum((x - avg_price_change) ** 2 for x in price_changes) / len(price_changes)
        volatility = variance ** 0.5

        return {
            'avg_price_change': avg_price_change,
            'price_momentum': momentum,
            'volatility': volatility
        }

    def calculate_trade_size_distribution(self, trades):
        """
        Analyze distribution of trade sizes

        Returns:
            dict with size distribution metrics
        """
        if not trades:
            return {
                'small_trades': 0,
                'medium_trades': 0,
                'large_trades': 0,
                'avg_size': 0,
                'median_size': 0
            }

        sizes = []
        for trade in trades:
            if not isinstance(trade, dict):
                continue
            try:
                # Only read canonical normalized fields
                sizes.append(float(trade['quantity']))
            except (KeyError, TypeError, ValueError):
                continue
        sizes.sort()

        if not sizes:
            return {
                'small_trades': 0,
                'medium_trades': 0,
                'large_trades': 0,
                'avg_size': 0,
                'median_size': 0
            }

        avg_size = sum(sizes) / len(sizes)
        median_size = sizes[len(sizes) // 2]

        # Define thresholds
        threshold_small = avg_size * 0.5
        threshold_large = avg_size * 2.0

        small_trades = sum(1 for s in sizes if s < threshold_small)
        large_trades = sum(1 for s in sizes if s > threshold_large)
        medium_trades = len(sizes) - small_trades - large_trades

        return {
            'small_trades': small_trades,
            'medium_trades': medium_trades,
            'large_trades': large_trades,
            'avg_size': avg_size,
            'median_size': median_size
        }
