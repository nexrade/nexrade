"""
TSI (True Strength Index) indicator
"""


class TSI:
    """
    Calculate True Strength Index - momentum oscillator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        tsi = TSI(long_period=25, short_period=13, signal_period=13)
        values = tsi.calculate(klines)
        # values = [timestamp, tsi_value, signal_line]
    """

    def __init__(self, long_period=25, short_period=13, signal_period=13):
        """
        Args:
            long_period: Long smoothing period (default 25)
            short_period: Short smoothing period (default 13)
            signal_period: Signal line period (default 13)
        """
        self.long_period = long_period
        self.short_period = short_period
        self.signal_period = signal_period

    def _ema(self, data, period):
        """Calculate EMA"""
        if len(data) < period:
            return []

        multiplier = 2 / (period + 1)
        ema_values = [sum(data[:period]) / period]

        for i in range(period, len(data)):
            ema = (data[i] - ema_values[-1]) * multiplier + ema_values[-1]
            ema_values.append(ema)

        return ema_values

    def calculate(self, klines):
        """
        Calculate TSI from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, tsi_value, signal_line] or empty list if insufficient data
        """
        if not klines or len(klines) < self.long_period + self.short_period + self.signal_period:
            return []

        closes = [float(k[4]) for k in klines]

        # Calculate price changes (momentum)
        momentum = [closes[i] - closes[i - 1] for i in range(1, len(closes))]

        # Double smoothed momentum
        ema_long_momentum = self._ema(momentum, self.long_period)
        if not ema_long_momentum:
            return []

        ema_short_momentum = self._ema(ema_long_momentum, self.short_period)
        if not ema_short_momentum:
            return []

        # Double smoothed absolute momentum
        abs_momentum = [abs(m) for m in momentum]
        ema_long_abs = self._ema(abs_momentum, self.long_period)
        if not ema_long_abs:
            return []

        ema_short_abs = self._ema(ema_long_abs, self.short_period)
        if not ema_short_abs:
            return []

        # Calculate TSI
        tsi_values = []
        for i in range(len(ema_short_momentum)):
            if ema_short_abs[i] == 0:
                tsi = 0
            else:
                tsi = 100 * (ema_short_momentum[i] / ema_short_abs[i])
            tsi_values.append(tsi)

        # Calculate signal line (EMA of TSI)
        signal_line = self._ema(tsi_values, self.signal_period)
        if not signal_line:
            return []

        # Build result
        result = []
        offset = len(tsi_values) - len(signal_line)
        kline_start_idx = len(klines) - len(signal_line)

        for i in range(len(signal_line)):
            result.append([
                klines[kline_start_idx + i][0],
                tsi_values[offset + i],
                signal_line[i]
            ])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest TSI values

        Returns:
            dict with keys: tsi, signal (or both 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'tsi': 0, 'signal': 0}

        latest = result[-1]
        return {
            'tsi': latest[1],
            'signal': latest[2]
        }
