"""
Bayes' Theorem — update the probability of an up-candle given evidence.

Bayes' rule lets you revise a belief when new evidence arrives:

    P(up | evidence) = P(evidence | up) * P(up) / P(evidence)

We use it to turn history + the current momentum reading into a calibrated
probability that the next candle is bullish:

* **Prior** ``P(up)``      — the base rate of up-candles in the lookback.
* **Evidence**             — the current short-term momentum (is price above
                             where it was ``momentum_period`` bars ago?).
* **Likelihoods**          — how often that momentum sign showed up on
                             candles that ended up vs down.
* **Posterior**            — the updated probability of an up move.

The ``edge`` (posterior - prior) tells you how much the current evidence
actually shifted the odds. A model that ignores evidence has edge ~ 0.

Input contract (from get_kline_normalize):
    klines = [[timestamp, open, high, low, close, volume,
               quote_volume, trades_count], ...]
"""


class BayesianDirection:
    """
    Estimate P(next candle up | current momentum evidence) via Bayes.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        bd = BayesianDirection(lookback=150, momentum_period=5)
        result = bd.calculate(klines)
        # {
        #   'prior_up':     0.52,   # base rate of up candles
        #   'posterior_up': 0.66,   # P(up | current evidence)
        #   'edge':         0.14,   # posterior - prior
        #   'evidence':     'positive_momentum',
        #   'signal':       'bullish',
        #   'n_samples':    145,
        # }
    """

    def __init__(self, lookback=150, momentum_period=5,
                 bullish_at=0.55, bearish_at=0.45):
        """
        Args:
            lookback:        candles used to estimate the probabilities
                             (default 150).
            momentum_period: bars looked back to define the momentum
                             evidence (default 5).
            bullish_at:      posterior at/above this -> 'bullish' (default .55).
            bearish_at:      posterior at/below this -> 'bearish' (default .45).
        """
        self.lookback = max(20, int(lookback))
        self.momentum_period = max(1, int(momentum_period))
        self.bullish_at = float(bullish_at)
        self.bearish_at = float(bearish_at)

    # --------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Compute the Bayesian posterior for the next candle being up.

        Returns:
            dict — see class docstring. Zeroed with ``signal='insufficient_data'``
            when there are too few candles.
        """
        empty = {
            'prior_up': 0.0,
            'posterior_up': 0.0,
            'edge': 0.0,
            'evidence': 'none',
            'signal': 'insufficient_data',
            'n_samples': 0,
        }
        closes = []
        for k in (klines or []):
            try:
                closes.append(float(k[4]))
            except (TypeError, ValueError, IndexError):
                continue
        closes = closes[-self.lookback:]
        if len(closes) < self.momentum_period + 10:
            return empty

        k = self.momentum_period
        # Label each candle (from index k onward) as up/down and record
        # whether its momentum (close vs close k bars earlier) was positive.
        up_with_pos = up_with_neg = 0
        down_with_pos = down_with_neg = 0
        for i in range(k, len(closes)):
            is_up = closes[i] >= closes[i - 1]
            mom_pos = closes[i] > closes[i - k]
            if is_up:
                if mom_pos:
                    up_with_pos += 1
                else:
                    up_with_neg += 1
            else:
                if mom_pos:
                    down_with_pos += 1
                else:
                    down_with_neg += 1

        n_up = up_with_pos + up_with_neg
        n_down = down_with_pos + down_with_neg
        n_samples = n_up + n_down
        if n_samples == 0 or n_up == 0 or n_down == 0:
            return empty

        prior_up = n_up / n_samples
        prior_down = 1.0 - prior_up
        # Likelihoods of the momentum evidence given each outcome.
        p_pos_given_up = up_with_pos / n_up
        p_pos_given_down = down_with_pos / n_down

        # Current evidence from the latest candle.
        current_mom_pos = closes[-1] > closes[-1 - k]
        evidence = 'positive_momentum' if current_mom_pos else 'negative_momentum'

        if current_mom_pos:
            num = p_pos_given_up * prior_up
            den = num + p_pos_given_down * prior_down
        else:
            p_neg_up = 1.0 - p_pos_given_up
            p_neg_down = 1.0 - p_pos_given_down
            num = p_neg_up * prior_up
            den = num + p_neg_down * prior_down

        posterior_up = num / den if den > 0 else prior_up
        edge = posterior_up - prior_up

        if posterior_up >= self.bullish_at:
            signal = 'bullish'
        elif posterior_up <= self.bearish_at:
            signal = 'bearish'
        else:
            signal = 'neutral'

        return {
            'prior_up': prior_up,
            'posterior_up': posterior_up,
            'edge': edge,
            'evidence': evidence,
            'signal': signal,
            'n_samples': n_samples,
        }

    def calculate_single(self, klines):
        """Alias for ``calculate(klines)`` for symmetry with other indicators."""
        return self.calculate(klines)
