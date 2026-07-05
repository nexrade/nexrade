"""
MACD (Moving Average Convergence Divergence) indicator
"""


class MACD:
    """
    Calculate MACD indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        macd = MACD(fast=12, slow=26, signal=9)
        result = macd.calculate(klines)
        # result = [timestamp, macd_line, signal_line, histogram]
    """

    def __init__(self, fast=12, slow=26, signal=9):
        """
        Args:
            fast: Fast EMA period (default 12)
            slow: Slow EMA period (default 26)
            signal: Signal line EMA period (default 9)
        """
        self.fast = fast
        self.slow = slow
        self.signal = signal

    def _calculate_ema(self, data, period):
        """Calculate EMA for given data"""
        if len(data) < period:
            return []

        multiplier = 2 / (period + 1)
        sma = sum(data[:period]) / period
        ema_values = [sma]

        for i in range(period, len(data)):
            ema = (data[i] - ema_values[-1]) * multiplier + ema_values[-1]
            ema_values.append(ema)

        return ema_values

    def calculate(self, klines):
        """
        Calculate MACD from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, macd_line, signal_line, histogram] or empty list if insufficient data
        """
        if not klines or len(klines) < self.slow + self.signal:
            return []

        closes = [float(k[4]) for k in klines]

        # Calculate fast and slow EMAs
        fast_ema = self._calculate_ema(closes, self.fast)
        slow_ema = self._calculate_ema(closes, self.slow)

        if not fast_ema or not slow_ema:
            return []

        # Calculate MACD line (fast EMA - slow EMA)
        # Align arrays by starting from slow EMA start point
        offset = self.slow - self.fast
        macd_line = [fast_ema[i + offset] - slow_ema[i] for i in range(len(slow_ema))]

        # Calculate signal line (EMA of MACD line)
        signal_line = self._calculate_ema(macd_line, self.signal)

        if not signal_line:
            return []

        # Calculate histogram (MACD - signal)
        result = []
        # Signal line starts after we have enough MACD values
        macd_offset = len(macd_line) - len(signal_line)
        kline_start_idx = self.slow - 1 + self.signal - 1

        for i in range(len(signal_line)):
            kline_idx = kline_start_idx + i
            if kline_idx >= len(klines):
                break
            macd_val = macd_line[macd_offset + i]
            signal_val = signal_line[i]
            histogram = macd_val - signal_val
            result.append([klines[kline_idx][0], macd_val, signal_val, histogram])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest MACD values

        Returns:
            dict with keys: macd, signal, histogram (or all 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'macd': 0, 'signal': 0, 'histogram': 0}

        latest = result[-1]
        return {
            'macd': latest[1],
            'signal': latest[2],
            'histogram': latest[3]
        }
