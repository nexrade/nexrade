"""
Keltner Channels indicator

ATR-based envelope around an EMA. Complementary to Bollinger Bands:
- Bollinger Bands use standard deviation of close → sensitive to outliers
- Keltner Channels use ATR of the candle range → smoother

Common usage is the "squeeze": when Bollinger Bands collapse inside the
Keltner Channels, the market is in a low-volatility consolidation and a
breakout move is likely. See `nexrade.indicators.squeeze.Squeeze` for a
dedicated detector.

Middle = EMA(close, period)
Upper  = Middle + multiplier * ATR(atr_period)
Lower  = Middle - multiplier * ATR(atr_period)
"""


class KeltnerChannels:
    """
    Calculate Keltner Channels from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        kc = KeltnerChannels(period=20, atr_period=10, multiplier=2.0)
        result = kc.calculate_single(klines)
        # {'upper': 45100, 'middle': 44900, 'lower': 44700, 'atr': 100}
    """

    def __init__(self, period=20, atr_period=10, multiplier=2.0):
        """
        Args:
            period: EMA period for the middle line (default 20).
            atr_period: Period for the ATR used in band width (default 10).
            multiplier: ATR multiplier for band width (default 2.0).
        """
        self.period = period
        self.atr_period = atr_period
        self.multiplier = multiplier

    # ----------------------------------------------------------------- internals

    def _ema(self, closes):
        """EMA seeded with SMA, returning list aligned with `closes`."""
        if len(closes) < self.period:
            return [None] * len(closes)

        k = 2.0 / (self.period + 1.0)
        ema = sum(closes[:self.period]) / self.period
        out = [None] * (self.period - 1) + [ema]

        for i in range(self.period, len(closes)):
            ema = (closes[i] - ema) * k + ema
            out.append(ema)
        return out

    def _atr(self, klines):
        """ATR list aligned with klines (same length, None for pre-ATR bars)."""
        if len(klines) < self.atr_period + 1:
            return [None] * len(klines)

        # trs[i] corresponds to klines[i+1] (True Range uses previous close).
        trs = []
        for i in range(1, len(klines)):
            h = float(klines[i][2])
            l = float(klines[i][3])
            pc = float(klines[i - 1][4])
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))

        atr = sum(trs[:self.atr_period]) / self.atr_period
        out = [None] * len(klines)
        # First ATR aligned with klines[atr_period] (since trs[0..period-1]
        # covers klines[1..atr_period]).
        out[self.atr_period] = atr

        for i in range(self.atr_period, len(trs)):
            atr = ((atr * (self.atr_period - 1)) + trs[i]) / self.atr_period
            out[i + 1] = atr
        return out

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate Keltner Channels for every kline.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, upper, middle, lower, atr] or empty list.
            Only includes bars where both EMA and ATR are available.
        """
        if not klines or len(klines) < max(self.period, self.atr_period) + 1:
            return []

        closes = [float(k[4]) for k in klines]
        ema = self._ema(closes)
        atr = self._atr(klines)

        result = []
        for i in range(len(klines)):
            m = ema[i]
            a = atr[i]
            if m is None or a is None:
                continue
            upper = m + self.multiplier * a
            lower = m - self.multiplier * a
            result.append([klines[i][0], upper, m, lower, a])
        return result

    def calculate_single(self, klines):
        """
        Return the latest Keltner Channels values.

        Returns:
            dict with keys: upper, middle, lower, atr (all 0 if insufficient data).
        """
        empty = {'upper': 0, 'middle': 0, 'lower': 0, 'atr': 0}
        history = self.calculate(klines)
        if not history:
            return empty
        ts, upper, middle, lower, atr = history[-1]
        return {'upper': upper, 'middle': middle, 'lower': lower, 'atr': atr}

    # ----------------------------------------------------------------- helpers

    def is_breakout(self, klines, klines_prev=None):
        """
        Detect whether the latest close broke outside the upper or lower band.

        Args:
            klines: current klines (uses the most recent bar's close).
            klines_prev: optional previous klines window used to check that
                         the breakout just happened (previous close was inside).

        Returns:
            dict with keys:
              - breakout: 'up' | 'down' | 'none'
              - close: latest close
              - upper: upper band value
              - lower: lower band value
        """
        empty = {'breakout': 'none', 'close': 0, 'upper': 0, 'lower': 0}
        if not klines:
            return empty
        try:
            close = float(klines[-1][4])
        except (TypeError, ValueError, IndexError):
            return empty

        ch = self.calculate_single(klines)
        if ch['upper'] == 0:
            return {**empty, 'close': close}

        prev_close = close
        if klines_prev is not None and len(klines_prev) >= 1:
            try:
                prev_close = float(klines_prev[-1][4])
            except (TypeError, ValueError, IndexError):
                prev_close = close

        if close > ch['upper'] and prev_close <= ch['upper']:
            direction = 'up'
        elif close < ch['lower'] and prev_close >= ch['lower']:
            direction = 'down'
        else:
            direction = 'none'

        return {
            'breakout': direction,
            'close': close,
            'upper': ch['upper'],
            'lower': ch['lower'],
        }