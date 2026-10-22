"""Semantic error taxonomy shared by every exchange SDK.

A venue error code means nothing outside its own venue: Binance says -2018,
MEXC says 30002, Gate says BALANCE_NOT_ENOUGH. Every SDK therefore maps its
own codes onto the same small vocabulary of ``PRECISE`` classes (what kind of
failure) and ``TRADE_ERROR`` / ``CANCEL_ERROR`` / ``GENERAL_ERROR`` (where it
belongs), and the ``exceptions`` dict in the SDK's ``EXCHANGE_INFO`` block is
the single source of truth for skip-vs-retry.

Matching rule (see ``Base._classify_error``):

  * a matched key returns ``skip_message`` (all three coarse types mean "skip");
  * an unmatched error returns ``None`` and the caller retries after
    ``error_waiting``.

The dict lives at the top of each SDK file and is the only place policy is
declared -- there are no scope sets, override dicts, or per-code actions
anywhere else.

Top-level ``skip_exception`` (sibling of ``exceptions`` / ``sentinels``) is an
opt-in "skip on every error" switch:
  * ``'skip_exception': 'ANY_ERROR'`` / ``'ALL_ERROR'`` / ``'ALL'``
        skip every error, recorded class = ``AnyError``
  * ``'skip_exception': (PRECISE, COARSE, ...)``
        skip every error, recorded class = PRECISE, coarse types = the rest

Top-level ``unsupported_methods`` lists method names the venue does not offer;
the Base helpers ``is_unsupported(func)`` / ``unsupported_method(func)``
return the skip sentinel with ``last_error_class = 'NotSupported'`` instead of
raising.
"""

import re

# ── Precise classes (-aligned naming) ────────────────────────────────────
INSUFFICIENT_FUNDS = 'InsufficientFunds'
INSUFFICIENT_MARGIN = 'InsufficientMargin'
INVALID_ORDER = 'InvalidOrder'
INVALID_PRICE = 'InvalidPrice'
INVALID_SIZE = 'InvalidSize'
INVALID_COST = 'InvalidCost'
BAD_SYMBOL = 'BadSymbol'
INVALID_ORDER_TYPE = 'InvalidOrderType'
ORDER_NOT_FOUND = 'OrderNotFound'
ORDER_CLOSED = 'OrderClosed'
POSITION_NOT_FOUND = 'PositionNotFound'
REDUCE_ONLY_REJECTED = 'ReduceOnlyRejected'
INVALID_LEVERAGE = 'InvalidLeverage'
RISK_LIMIT_EXCEEDED = 'RiskLimitExceeded'
POST_ONLY_REJECTED = 'PostOnlyRejected'
OPERATION_FAILED = 'OperationFailed'
AUTHENTICATION = 'AuthenticationError'
PERMISSION_DENIED = 'PermissionDenied'
NOT_SUPPORTED = 'NotSupported'
RATE_LIMIT_EXCEEDED = 'RateLimitExceeded'
UNKNOWN = 'Unknown'
ANY_ERROR = 'AnyError'   # wildcard: matches any coarse type

# ── Coarse types (where the error belongs) ───────────────────────────────────
TRADE_ERROR = 'TradeError'
CANCEL_ERROR = 'CancelError'
GENERAL_ERROR = 'GeneralError'

ERROR_TYPES = (TRADE_ERROR, CANCEL_ERROR, GENERAL_ERROR)

# ── Helpers ───────────────────────────────────────────────────────────────────
def normalize(value):
    """Normalise a dict value into a tuple of class labels."""
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def is_numeric_key(key):
    return key.lstrip('-').isdigit()


def token_match(key, text):
    """Token-anchored numeric-code match (avoids -2018 matching -20180)."""
    return re.search(rf'(?<!\d)-?{re.escape(key.lstrip("-"))}(?!\d)', text) is not None
