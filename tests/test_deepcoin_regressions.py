"""
Deepcoin funding-rate regression — the current-rate route is the venue's
least reliable endpoint.

The SDK used ``deepcoin/trade/fund-rate/current-funding-rate``, but that
route hangs on a venue-side funding service that has outage windows
(2026-11-13: nginx answered 502 after a ~10s upstream hang on EVERY symbol,
and the alternate ``trade/funding-rate`` path returned code 50 with the
backend timeout leaked in ``msg`` — "Get http://10.100.35.180:8100/
funding/cfg: context deadline exceeded"). Bots saw a client-side
``ReadTimeout (read timeout=10)`` instead of data.

``trade/fund-rate/history`` is served independently of that backend and
stayed up through the outage, latest row first::

    {"code": "0", "data": {"rows": [
        {"instrumentID": "SOPHUSDT", "rate": "-0.000173",
         "CreateTime": 1794556800, "ratePeriodSec": 0}, ...]}}

``get_funding_rate_normalize`` now falls back to the latest settled row —
at most one 8h funding period old in normal operation — before giving up.
Every consumer of ``get_funding_rate_normalize`` (funding-rate bots, grid
bots) reads it, so they all benefit; the raw
``get_funding_rate`` stays an honest pass-through of the venue response.

These are offline unit tests: the network layer is stubbed, no API is hit.

Run with:
    pytest --ignore=tests/termplot tests/test_deepcoin_regressions.py -v
    # Offline:
    pytest --skip-integration tests/test_deepcoin_regressions.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
import requests

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.deepcoin import DeepcoinFutureSdk


def _sdk() -> DeepcoinFutureSdk:
    """Unauthenticated client with caching off and no error sleep — no API,
    no Redis, and a failing leg costs the test nothing in wall time."""
    return DeepcoinFutureSdk({'create_symbol_details': False, 'debug': True,
                              'enable_cache': False, 'error_waiting': 0,
                              'is_show_error': False})


# Live-captured response shapes.
_CURRENT_OK: Dict[str, Any] = {
    'code': '0', 'msg': '',
    'data': {'current_fund_rates': [
        {'instrumentId': 'SOPHUSDT', 'fundingRate': 0.00017994}]},
}
# What the degraded backend answers on the alternate funding-rate path:
# HTTP 200, code 50, Deepcoin's internal upstream error in msg.
_CURRENT_DEGRADED: Dict[str, Any] = {
    'code': '50',
    'msg': '{"retCode":-1,"retMsg":"Get \\"http://10.100.35.180:8100/'
           'funding/cfg?symbol=SOPH-USDT-SWAP\\": context deadline '
           'exceeded (Client.Timeout exceeded while awaiting headers)"}',
    'data': None,
}
_HISTORY_OK: Dict[str, Any] = {
    'code': '0', 'msg': '',
    'data': {'rows': [
        {'instrumentID': 'SOPHUSDT', 'rate': '-0.000173',
         'CreateTime': 1794556800, 'ratePeriodSec': 0},
        {'instrumentID': 'SOPHUSDT', 'rate': '-0.000109',
         'CreateTime': 1794542400, 'ratePeriodSec': 0},
    ]},
}


class _FakeUnauth:
    """Stand-in for ``sdk.session_unauth`` covering just the funding routes.

    ``current`` is the response (or a callable) for current-funding-rate;
    ``current_raises`` makes it throw instead — the wire signature of the
    outage (client-side ``requests.ReadTimeout`` racing the venue's 10s).
    ``history`` answers the settled-rate route. Both record the params they
    were handed so tests can pin instId/instType construction.
    """

    def __init__(self, current: Any = None, history: Any = None,
                 current_raises: bool = False):
        self.current = current
        self.history = history
        self.current_raises = current_raises
        self.current_calls = 0
        self.history_calls = 0
        self.current_params: Optional[dict] = None
        self.history_params: Optional[dict] = None

    def get_funding_rate(self, params):
        self.current_calls += 1
        self.current_params = params
        if self.current_raises:
            raise requests.ReadTimeout('read timeout=10')
        return self.current

    def get_funding_rate_history(self, params):
        self.history_calls += 1
        self.history_params = params
        return self.history


def test_normalize_falls_back_when_current_route_times_out():
    """The outage signature: current raises ReadTimeout -> settled rate."""
    sdk = _sdk()
    fake = _FakeUnauth(current_raises=True, history=_HISTORY_OK)
    sdk.session_unauth = fake

    out = sdk.get_funding_rate_normalize('SOPHUSDT')

    assert out != sdk.error_message
    assert out['funding_rate'] == -0.000173          # latest settled row
    assert out['next_funding_time'] == 0
    assert out['mark_price'] == 0.0
    assert fake.current_calls == 1 and fake.history_calls == 1
    # Native instId + SwapU product group on BOTH legs.
    expected = {'instType': 'SwapU', 'instId': 'SOPH-USDT-SWAP'}
    assert fake.current_params == expected
    assert fake.history_params == expected


def test_normalize_falls_back_on_degraded_error_envelope():
    """code-50 with the upstream timeout leaked in msg -> settled rate."""
    sdk = _sdk()
    fake = _FakeUnauth(current=_CURRENT_DEGRADED, history=_HISTORY_OK)
    sdk.session_unauth = fake

    out = sdk.get_funding_rate_normalize('SOPHUSDT')

    assert out != sdk.error_message
    assert out['funding_rate'] == -0.000173


def test_normalize_falls_back_when_current_fund_rates_is_empty():
    """An OK envelope with no rows is the same dead backend — fall back."""
    sdk = _sdk()
    fake = _FakeUnauth(current={'code': '0', 'msg': '', 'data': {}},
                       history=_HISTORY_OK)
    sdk.session_unauth = fake

    out = sdk.get_funding_rate_normalize('SOPHUSDT')

    assert out != sdk.error_message
    assert out['funding_rate'] == -0.000173


def test_normalize_healthy_current_rate_skips_history():
    """Happy path unchanged — and the history route must not be hit."""
    sdk = _sdk()
    fake = _FakeUnauth(current=_CURRENT_OK, history=_HISTORY_OK)
    sdk.session_unauth = fake

    out = sdk.get_funding_rate_normalize('SOPHUSDT')

    assert out != sdk.error_message
    assert out['funding_rate'] == 0.00017994         # live rate, not settled
    assert fake.history_calls == 0


def test_normalize_returns_sentinel_when_both_routes_are_down():
    """History down too (or empty) -> the error sentinel, never a raise."""
    sdk = _sdk()
    fake = _FakeUnauth(current_raises=True,
                       history={'code': '51', 'msg': 'bad instType',
                                'data': None})
    sdk.session_unauth = fake
    assert sdk.get_funding_rate_normalize('SOPHUSDT') == sdk.error_message

    # History up but zero rows for the symbol — same outcome.
    fake = _FakeUnauth(current_raises=True,
                       history={'code': '0', 'msg': '', 'data': {'rows': []}})
    sdk.session_unauth = fake
    assert sdk.get_funding_rate_normalize('SOPHUSDT') == sdk.error_message


def test_raw_get_funding_rate_stays_sentinel_only():
    """The raw method never hands back a failed venue response — code 50
    becomes the error sentinel (repo convention) and the history route is
    not consulted there; the fallback belongs to normalize only."""
    sdk = _sdk()
    fake = _FakeUnauth(current=_CURRENT_DEGRADED)
    sdk.session_unauth = fake

    assert sdk.get_funding_rate('SOPHUSDT') == sdk.error_message
    assert fake.history_calls == 0
