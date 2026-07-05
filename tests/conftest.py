"""
Pytest configuration for nexrade.

Integration tests (those that hit live exchange APIs) RUN by default.
Run ``pytest --skip-integration`` to opt out of live-network calls — useful
for offline CI environments, sandboxed runners, or fast unit-only smoke
runs.

Why the default is "on": the library's value prop is multi-exchange live
trading, and the test suite is the cheapest way to verify a real bot's
connectivity against the production exchanges. CI runners and developer
laptops that *can't* reach the exchanges opt out with ``--skip-integration``.

How to run only offline unit tests:

    pytest --skip-integration

How to run a specific integration test directly:

    pytest tests/test_kline_normalize_spot.py
    pytest tests/test_nexrade_spot.py
"""

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--skip-integration",
        action="store_true",
        default=False,
        help="Skip integration tests that hit live exchange APIs. "
             "Default is to run them so live connectivity is verified.",
    )


def pytest_collection_modifyitems(config, items):
    """Run @pytest.mark.integration tests by default; skip only when
    ``--skip-integration`` is on the command line."""
    if not config.getoption("--skip-integration"):
        # Default mode: leave integration tests in the run queue as-is.
        return
    skip_integration = pytest.mark.skip(
        reason="integration test (skipped via --skip-integration)"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)