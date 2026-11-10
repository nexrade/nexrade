"""
nexrade.utils.parallel
======================

Shared thread pool for firing independent HTTP calls from inside one SDK
method concurrently (e.g. a 24h ticker feed + the bulk bookTicker feed in
``get_tickers_normalize``). One module-level pool is created lazily per
process -- per-call pools would pay thread startup/teardown on every request.

The pool is only for I/O-bound fan-outs; tasks must never submit further
tasks to it and wait on them from within (nested waits could deadlock once
the pool saturates). SDK methods already run on the aggregators' own thread
pools -- nesting is safe because pool tasks only ever do plain HTTP.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

HTTP_POOL = ThreadPoolExecutor(thread_name_prefix='nexrade-parallel')


def run_parallel(*functions: Callable[[], Any]) -> tuple:
    """Run zero or more zero-argument callables concurrently and return
    their results in call order.

    Exceptions propagate from ``result()`` -- a caller that needs one leg
    to be optional must catch it there (or wrap the callable), so a failed
    auxiliary request can't take the whole SDK method down:

        def _book():
            try:
                return self.session_unauth.get_book_ticker({})
            except Exception:
                return []

        raw, book = run_parallel(lambda: self.get_tickers(delay), _book)
    """
    futures = [HTTP_POOL.submit(f) for f in functions]
    return tuple(future.result() for future in futures)


__all__ = ['HTTP_POOL', 'run_parallel']
