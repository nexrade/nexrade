"""
KST (Know Sure Thing) indicator
"""


class KST:
    """
    Calculate Know Sure Thing - momentum oscillator based on smoothed rate of change

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        kst = KST()
        values = kst.calculate(klines)
        # values = [timestamp, kst_value, signal_line]
    """

    def __init__(self, roc1=10, roc2=15, roc3=20, roc4=30,
                 sma1=10, sma2=10, sma3=10, sma4=15, signal=9):
        """
        Args:
            roc1-4: ROC periods (default 10, 15, 20, 30)
            sma1-4: SMA smoothing periods for each ROC (default 10, 10, 10, 15)
            signal: Signal line period (default 9)
        """
        self.roc_periods = [roc1, roc2, roc3, roc4]
        self.sma_periods = [sma1, sma2, sma3, sma4]
        self.signal = signal
        self.weights = [1, 2, 3, 4]  # Standard KST weights

    def _calculate_roc(self, closes, period):
        """Calculate Rate of Change"""
        if len(closes) < period + 1:
            return []

        roc_values = []
        for i in range(period, len(closes)):
            if closes[i - period] == 0:
                roc = 0
            else:
                roc = ((closes[i] - closes[i - period]) / closes[i - period]) * 100
            roc_values.append(roc)

        return roc_values

    def _calculate_sma(self, data, period):
        """Calculate Simple Moving Average"""
        if len(data) < period:
            return []

        sma_values = []
        for i in range(period - 1, len(data)):
            sma = sum(data[i - period + 1:i + 1]) / period
            sma_values.append(sma)

        return sma_values

    def calculate(self, klines):
        """
        Calculate KST from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, kst_value, signal_line] or empty list if insufficient data
        """
        max_period = max(self.roc_periods) + max(self.sma_periods) + self.signal
        if not klines or len(klines) < max_period:
            return []

        closes = [float(k[4]) for k in klines]

        # Calculate ROC and smoothed ROC for each timeframe
        smoothed_rocs = []
        min_length = float('inf')

        for roc_p, sma_p in zip(self.roc_periods, self.sma_periods):
            roc = self._calculate_roc(closes, roc_p)
            if not roc:
                return []

            smoothed = self._calculate_sma(roc, sma_p)
            if not smoothed:
                return []

            smoothed_rocs.append(smoothed)
            min_length = min(min_length, len(smoothed))

        # Align all smoothed ROCs to the same length
        aligned_rocs = [roc[-min_length:] for roc in smoothed_rocs]

        # Calculate KST values (weighted sum of smoothed ROCs)
        kst_values = []
        for i in range(min_length):
            kst = sum(aligned_rocs[j][i] * self.weights[j] for j in range(4))
            kst_values.append(kst)

        # Calculate signal line (SMA of KST)
        signal_line = self._calculate_sma(kst_values, self.signal)
        if not signal_line:
            return []

        # Build result
        result = []
        offset = len(kst_values) - len(signal_line)
        kline_start_idx = len(klines) - len(signal_line)

        for i in range(len(signal_line)):
            result.append([
                klines[kline_start_idx + i][0],
                kst_values[offset + i],
                signal_line[i]
            ])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest KST values

        Returns:
            dict with keys: kst, signal (or both 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'kst': 0, 'signal': 0}

        latest = result[-1]
        return {
            'kst': latest[1],
            'signal': latest[2]
        }
