"""
Squeeze (TTM-style volatility squeeze) indicator

Detects when Bollinger Bands collapse inside Keltner Channels — the
"volatility squeeze". The interpretation is:
    squeeze ON  → volatility is compressed, expect a directional breakout
    squeeze OFF → volatility is expanding, momentum already underway

Direction is taken from a momentum oscillator (close-vs-N-bar-ago delta),
mirroring the TTM Squeeze histogram.

The squeeze is ON when:
    BB_lower > KC_lower  AND  BB_upper < KC_upper
    (i.e. Bollinger Bands are entirely inside the Keltner Channels)

The squeeze just FIRED (fresh signal) when:
    squeeze ON this bar AND squeeze OFF on the previous bar.

The squeeze just RELEASED when:
    squeeze OFF this bar AND squeeze ON on the previous bar.
"""


class Squeeze:
    """
    Detect volatility squeeze (BB inside KC) with momentum direction.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        sq = Squeeze(bb_period=20, bb_std=2.0, kc_period=20, kc_atr=10, kc_mult=2.0)
        result = sq.calculate_single(klines)
        # {
        #   'squeeze_on': False,
        #   'just_fired': False,
        #   'just_released': True,
        #   'momentum': 12.5,
        #   'direction': 'bullish',  # 'bullish' | 'bearish' | 'neutral'
        #   'bb': {'upper': ..., 'middle': ..., 'lower': ...},
        #   'kc': {'upper': ..., 'middle': ..., 'lower': ...}
        # }
    """

    def __init__(self, bb_period=20, bb_std=2.0,
                 kc_period=20, kc_atr_period=10, kc_multiplier=2.0,
                 momentum_period=20):
        """
        Args:
            bb_period: Bollinger Bands SMA period (default 20).
            bb_std: Bollinger Bands standard-deviation multiplier (default 2.0).
            kc_period: Keltner Channels EMA period (default 20).
            kc_atr_period: Keltner Channels ATR period (default 10).
            kc_multiplier: Keltner Channels ATR multiplier (default 2.0).
            momentum_period: Lookback for the momentum oscillator
                             (close - close_n). Default 20.
        """
        self.bb_period = bb_period
        self.bb_std = bb_std
        self.kc_period = kc_period
        self.kc_atr_period = kc_atr_period
        self.kc_multiplier = kc_multiplier
        self.momentum_period = momentum_period

    # ----------------------------------------------------------------- internals

    def _bollinger(self, klines):
        """List aligned with klines; each row [upper, middle, lower] or None."""
        if not klines or len(klines) < self.bb_period:
            return [None] * len(klines)

        closes = [float(k[4]) for k in klines]
        out = [None] * len(klines)
        for i in range(self.bb_period - 1, len(closes)):
            window = closes[i - self.bb_period + 1:i + 1]
            middle = sum(window) / self.bb_period
            variance = sum((x - middle) ** 2 for x in window) / self.bb_period
            std = variance ** 0.5
            out[i] = [middle + self.bb_std * std, middle, middle - self.bb_std * std]
        return out

    def _keltner(self, klines):
        """List aligned with klines; each row [upper, middle, lower, atr] or None."""
        if not klines or len(klines) < max(self.kc_period, self.kc_atr_period) + 1:
            return [None] * len(klines)

        closes = [float(k[4]) for k in klines]
        k = 2.0 / (self.kc_period + 1.0)

        # EMA aligned with closes
        ema = [None] * len(closes)
        seed = sum(closes[:self.kc_period]) / self.kc_period
        ema[self.kc_period - 1] = seed
        for i in range(self.kc_period, len(closes)):
            seed = (closes[i] - seed) * k + seed
            ema[i] = seed

        # ATR aligned with klines
        if len(klines) < self.kc_atr_period + 1:
            atr = [None] * len(klines)
        else:
            trs = []
            for i in range(1, len(klines)):
                h = float(klines[i][2])
                l = float(klines[i][3])
                pc = float(klines[i - 1][4])
                trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            a = sum(trs[:self.kc_atr_period]) / self.kc_atr_period
            atr = [None] * len(klines)
            atr[self.kc_atr_period] = a
            for i in range(self.kc_atr_period, len(trs)):
                a = ((a * (self.kc_atr_period - 1)) + trs[i]) / self.kc_atr_period
                atr[i + 1] = a

        out = [None] * len(klines)
        for i in range(len(klines)):
            if ema[i] is None or atr[i] is None:
                continue
            out[i] = [
                ema[i] + self.kc_multiplier * atr[i],
                ema[i],
                ema[i] - self.kc_multiplier * atr[i],
                atr[i],
            ]
        return out

    @staticmethod
    def _classify_momentum(value, threshold=0.0):
        if value > threshold:
            return 'bullish'
        if value < -threshold:
            return 'bearish'
        return 'neutral'

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate squeeze state for every bar where BB and KC are both defined.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, squeeze_on, momentum, direction, bb_upper,
                     bb_middle, bb_lower, kc_upper, kc_middle, kc_lower].
            `squeeze_on` is bool, `direction` is 'bullish'|'bearish'|'neutral'.
        """
        if not klines:
            return []

        bb = self._bollinger(klines)
        kc = self._keltner(klines)
        closes = [float(k[4]) for k in klines]

        result = []
        prev_on = False
        for i in range(len(klines)):
            b = bb[i]
            k = kc[i]
            if b is None or k is None:
                continue

            bb_up, bb_mid, bb_lo = b
            kc_up, kc_mid, kc_lo, _kc_atr = k

            # Squeeze is ON when BB is entirely inside KC
            squeeze_on = bool(bb_lo > kc_lo and bb_up < kc_up)

            # Momentum = close - close_n_periods_ago (TTM-style histogram)
            mom_idx = i - self.momentum_period
            if mom_idx >= 0:
                momentum = closes[i] - closes[mom_idx]
            else:
                momentum = 0.0

            direction = self._classify_momentum(momentum)
            result.append([
                klines[i][0],
                squeeze_on,
                momentum,
                direction,
                bb_up, bb_mid, bb_lo,
                kc_up, kc_mid, kc_lo,
            ])
            prev_on = squeeze_on

        return result

    def calculate_single(self, klines):
        """
        Return the latest squeeze state with derived signals.

        Returns:
            dict with keys:
              - squeeze_on: bool (BB currently inside KC)
              - just_fired: bool (squeeze just turned ON this bar)
              - just_released: bool (squeeze just turned OFF this bar)
              - momentum: float (close - close_n)
              - direction: 'bullish' | 'bearish' | 'neutral'
              - bb: {'upper', 'middle', 'lower'}
              - kc: {'upper', 'middle', 'lower'}
            Safe defaults (False, 0) when insufficient data.
        """
        empty = {
            'squeeze_on': False,
            'just_fired': False,
            'just_released': False,
            'momentum': 0,
            'direction': 'neutral',
            'bb': {'upper': 0, 'middle': 0, 'lower': 0},
            'kc': {'upper': 0, 'middle': 0, 'lower': 0},
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, on, momentum, direction, bb_u, bb_m, bb_l, kc_u, kc_m, kc_l = history[-1]

        prev_on = False
        if len(history) >= 2:
            prev_on = history[-2][1]

        return {
            'squeeze_on': bool(on),
            'just_fired': bool(on and not prev_on),
            'just_released': bool((not on) and prev_on),
            'momentum': momentum,
            'direction': direction,
            'bb': {'upper': bb_u, 'middle': bb_m, 'lower': bb_l},
            'kc': {'upper': kc_u, 'middle': kc_m, 'lower': kc_l},
        }

    # ----------------------------------------------------------------- helpers

    def squeeze_bars_count(self, klines):
        """
        Count how many consecutive bars the squeeze has been ON at the end.

        Returns:
            int (0 if the latest bar is not in a squeeze).
        """
        history = self.calculate(klines)
        if not history:
            return 0
        count = 0
        for row in reversed(history):
            if row[1]:
                count += 1
            else:
                break
        return count if history[-1][1] else 0