"""
Law of Diminishing Returns — trend exhaustion detector.

The economic law says each extra unit of input yields less additional
output. Mapped to a price move: **volume is the effort, price progress is
the output.** A healthy trend keeps converting volume into price movement.
An exhausting trend keeps spending volume but gets less and less price
progress per unit — diminishing returns — which often precedes a stall or
reversal.

We split the lookback into equal segments, measure the price progress per
unit volume in each (the "efficiency"), and compare the earlier segments to
the later ones. Falling efficiency while effort stays high = exhaustion.

Input contract (from get_kline_normalize):
    klines = [[timestamp, open, high, low, close, volume,
               quote_volume, trades_count], ...]
"""


class DiminishingReturns:
    """
    Detect diminishing returns / exhaustion in the current trend.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        dr = DiminishingReturns(lookback=40, segments=4)
        result = dr.calculate(klines)
        # {
        #   'segment_efficiencies': [0.9, 0.7, 0.4, 0.2],  # progress/volume
        #   'early_efficiency':     0.8,
        #   'late_efficiency':      0.3,
        #   'decline_ratio':        0.375,   # late / early
        #   'exhaustion_score':     0.625,   # 0..1, higher = more exhausted
        #   'diminishing':          True,
        #   'trend_direction':      'up',
        #   'interpretation':       'exhausting_uptrend',
        # }
    """

    def __init__(self, lookback=40, segments=4, decline_threshold=0.8):
        """
        Args:
            lookback:        number of recent candles analysed (default 40).
            segments:        how many equal slices to split it into
                             (default 4). Must be >= 2.
            decline_threshold: ``decline_ratio`` below this counts as
                             diminishing (default 0.8).
        """
        self.lookback = max(6, int(lookback))
        self.segments = max(2, int(segments))
        self.decline_threshold = float(decline_threshold)

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _series(klines):
        closes, volumes = [], []
        for k in klines:
            try:
                closes.append(float(k[4]))
                volumes.append(float(k[5]))
            except (TypeError, ValueError, IndexError):
                continue
        return closes, volumes

    # --------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Measure per-segment price-per-volume efficiency and its decline.

        Returns:
            dict — see class docstring. Zeroed with
            ``interpretation='insufficient_data'`` when there are too few
            candles.
        """
        empty = {
            'segment_efficiencies': [],
            'early_efficiency': 0.0,
            'late_efficiency': 0.0,
            'decline_ratio': 0.0,
            'exhaustion_score': 0.0,
            'diminishing': False,
            'trend_direction': 'flat',
            'interpretation': 'insufficient_data',
        }
        closes, volumes = self._series(klines or [])
        n = min(len(closes), len(volumes))
        if n < self.segments * 2:
            return empty

        closes = closes[-self.lookback:]
        volumes = volumes[-self.lookback:]
        n = len(closes)
        if n < self.segments * 2:
            return empty

        # Overall trend direction across the window.
        net = closes[-1] - closes[0]
        if net > 0:
            trend_direction = 'up'
        elif net < 0:
            trend_direction = 'down'
        else:
            trend_direction = 'flat'

        # Per-segment efficiency = |price progress| / volume.
        seg_len = n // self.segments
        efficiencies = []
        for s in range(self.segments):
            start = s * seg_len
            end = start + seg_len if s < self.segments - 1 else n
            if end - start < 2:
                continue
            progress = abs(closes[end - 1] - closes[start])
            vol = sum(volumes[start:end])
            efficiencies.append(progress / vol if vol > 0 else 0.0)

        if len(efficiencies) < 2:
            return empty

        half = len(efficiencies) // 2
        early = efficiencies[:half]
        late = efficiencies[-half:]
        early_eff = sum(early) / len(early)
        late_eff = sum(late) / len(late)

        decline_ratio = (late_eff / early_eff) if early_eff > 0 else 0.0
        exhaustion_score = max(0.0, min(1.0, 1.0 - decline_ratio))
        diminishing = decline_ratio < self.decline_threshold

        if diminishing and trend_direction == 'up':
            interpretation = 'exhausting_uptrend'
        elif diminishing and trend_direction == 'down':
            interpretation = 'exhausting_downtrend'
        elif diminishing:
            interpretation = 'exhausting'
        else:
            interpretation = 'sustained'

        return {
            'segment_efficiencies': efficiencies,
            'early_efficiency': early_eff,
            'late_efficiency': late_eff,
            'decline_ratio': decline_ratio,
            'exhaustion_score': exhaustion_score,
            'diminishing': diminishing,
            'trend_direction': trend_direction,
            'interpretation': interpretation,
        }

    def calculate_single(self, klines):
        """Alias for ``calculate(klines)`` for symmetry with other indicators."""
        return self.calculate(klines)
