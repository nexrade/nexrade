"""
Ichimoku Cloud indicator
"""


class IchimokuCloud:
    """
    Calculate Ichimoku Cloud - comprehensive trend indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        ichimoku = IchimokuCloud(tenkan=9, kijun=26, senkou_b=52, displacement=26)
        values = ichimoku.calculate(klines)
        # values = [timestamp, tenkan_sen, kijun_sen, senkou_span_a, senkou_span_b, chikou_span]
    """

    def __init__(self, tenkan=9, kijun=26, senkou_b=52, displacement=26):
        """
        Args:
            tenkan: Tenkan-sen (Conversion Line) period (default 9)
            kijun: Kijun-sen (Base Line) period (default 26)
            senkou_b: Senkou Span B period (default 52)
            displacement: Displacement for Senkou Spans and Chikou Span (default 26)
        """
        self.tenkan = tenkan
        self.kijun = kijun
        self.senkou_b = senkou_b
        self.displacement = displacement

    def _calculate_midpoint(self, highs, lows, period, end_idx):
        """Calculate midpoint of highest high and lowest low over period"""
        start_idx = max(0, end_idx - period + 1)
        period_high = max(highs[start_idx:end_idx + 1])
        period_low = min(lows[start_idx:end_idx + 1])
        return (period_high + period_low) / 2

    def calculate(self, klines):
        """
        Calculate Ichimoku Cloud from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, tenkan_sen, kijun_sen, senkou_span_a, senkou_span_b, chikou_span]
            or empty list if insufficient data
        """
        if not klines or len(klines) < self.senkou_b:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        result = []

        # Start from the point where we can calculate all components
        for i in range(self.kijun - 1, len(klines)):
            # Tenkan-sen (Conversion Line): (9-period high + 9-period low) / 2
            tenkan_sen = self._calculate_midpoint(highs, lows, self.tenkan, i)

            # Kijun-sen (Base Line): (26-period high + 26-period low) / 2
            kijun_sen = self._calculate_midpoint(highs, lows, self.kijun, i)

            # Senkou Span A (Leading Span A): (Tenkan-sen + Kijun-sen) / 2, displaced forward
            senkou_span_a = (tenkan_sen + kijun_sen) / 2

            # Senkou Span B (Leading Span B): (52-period high + 52-period low) / 2, displaced forward
            if i >= self.senkou_b - 1:
                senkou_span_b = self._calculate_midpoint(highs, lows, self.senkou_b, i)
            else:
                senkou_span_b = 0  # Not enough data yet

            # Chikou Span (Lagging Span): close from `displacement` bars ago,
            # displaced backward when plotted. At bar i the Chikou plotted at i
            # reflects the close at bar (i - displacement). Before enough history
            # is available, return 0 as a sentinel (consistent with the
            # senkou_span_b behaviour above).
            chikou_src = i - self.displacement
            chikou_span = closes[chikou_src] if chikou_src >= 0 else 0

            result.append([
                klines[i][0],
                tenkan_sen,
                kijun_sen,
                senkou_span_a,
                senkou_span_b,
                chikou_span
            ])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest Ichimoku values

        Returns:
            dict with keys: tenkan_sen, kijun_sen, senkou_span_a, senkou_span_b, chikou_span
            (or all 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {
                'tenkan_sen': 0,
                'kijun_sen': 0,
                'senkou_span_a': 0,
                'senkou_span_b': 0,
                'chikou_span': 0
            }

        latest = result[-1]
        return {
            'tenkan_sen': latest[1],
            'kijun_sen': latest[2],
            'senkou_span_a': latest[3],
            'senkou_span_b': latest[4],
            'chikou_span': latest[5]
        }
