"""
Unit tests for nexrade.utils.redis_cache.

These tests do not require a running Redis server. They patch ``redis.Redis``
to return a ``fakeredis.FakeRedis`` instance, so every operation is
in-process, deterministic, and fast.

Coverage
--------
* ``_safe_dumps`` / ``_coerce_big_ints``     — handling of HTX-style
  integer trade IDs that exceed orjson's signed-64-bit range
* ``RedisCacheManager``                       — singleton behavior, key
  composition (host, port, db, username, password), max_connections
  conflict detection (C7 fix)
* ``RedisCache`` core methods                — save_data / get_data /
  save_hash / get_hash / update_hash / delete_hash / save_multiple_data /
  save_dict / get_dict / clear_data / save_profit / clean_old_profit_data
* TTL behavior                                — explicit expire is set;
  ``expire=None`` must NOT call ``redis.expire`` (C8 fix)
* Graceful degradation                        — error paths return False /
  None / empty rather than raising

Run with:
    pytest tests/test_redis_cache.py -v
"""

from __future__ import annotations

import math
import os
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import fakeredis
import pytest
import redis as _redis_pkg

# fakeredis 2.x ships a deprecation warning when hmset() is called from
# the production code under test. We can't fix the legacy call sites here
# (see C9 in the code review), so silence the noise for the duration of
# these tests.
pytestmark = pytest.mark.filterwarnings(
    "ignore:Call to deprecated hmset:DeprecationWarning"
)

# Make the repo root importable when pytest is invoked from any cwd.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nexrade.utils import redis_cache as rc_module  # noqa: E402
from nexrade.utils.redis_cache import (  # noqa: E402
    RedisCache,
    RedisCacheManager,
    _coerce_big_ints,
    _safe_dumps,
)


# ─────────────────────────────────────────────────────────────────── fixtures
#  A session-scoped autouse fixture that swaps ``redis.Redis`` for a
#  ``fakeredis.FakeRedis`` factory. The original is restored at session
#  teardown so the rest of the test suite (and any code that runs after
#  pytest exits) is unaffected.
#
#  Why session-scoped: per-test patching would require re-constructing the
#  patched callable on every test, and the cost (a few imports) is paid
#  only once anyway. Each test that needs a fresh RedisCache still creates
#  one (see the ``cache`` fixture).

@pytest.fixture(autouse=True)
def _patch_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace ``redis.Redis`` with a fakeredis factory for every test."""

    def fake_redis_constructor(*args: Any, **kwargs: Any) -> fakeredis.FakeRedis:
        # Drop kwargs the production code passes but fakeredis doesn't accept.
        kwargs.pop("connection_pool", None)
        return fakeredis.FakeRedis()

    monkeypatch.setattr(_redis_pkg, "Redis", fake_redis_constructor)


@pytest.fixture(autouse=True)
def _reset_singletons() -> None:
    """Clear the per-process singleton registries between tests.

    Otherwise one test's ``RedisCacheManager.get_instance(...)`` would be
    seen by the next test, and the max_connections conflict check would
    fire spuriously.
    """
    RedisCacheManager.reset()
    # Also clear the connection-pool cache.
    with rc_module.RedisCache._pools_lock:
        rc_module.RedisCache._pools.clear()
    yield
    RedisCacheManager.reset()
    with rc_module.RedisCache._pools_lock:
        rc_module.RedisCache._pools.clear()


@pytest.fixture
def cache() -> RedisCache:
    """A fresh ``RedisCache`` backed by fakeredis."""
    return RedisCache(host="localhost", port=6379, db=0)


def _spy_pipeline_expire(
    cache: RedisCache, monkeypatch: pytest.MonkeyPatch
) -> List[Any]:
    """Record every ``expire()`` issued on a pipeline built by ``cache``.

    Several write paths (``save_data``, ``save_profit``) batch their
    hset/set + expire into one pipeline for a single round trip. A spy on
    ``cache.redis_client.expire`` therefore never fires, and an assertion
    that it was *not* called passes vacuously. Wrapping the pipeline
    factory keeps those assertions meaningful.

    Returns the list the calls are appended to (mutated in place).
    """
    expire_calls: List[Any] = []
    orig_pipeline = cache.redis_client.pipeline

    def spy_pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = orig_pipeline(*args, **kwargs)
        orig_expire = pipe.expire

        def spy_expire(*a: Any, **kw: Any) -> Any:
            expire_calls.append((a, kw))
            return orig_expire(*a, **kw)

        monkeypatch.setattr(pipe, "expire", spy_expire)
        return pipe

    monkeypatch.setattr(cache.redis_client, "pipeline", spy_pipeline)
    return expire_calls


# ─────────────────────────────────────────────────────── _safe_dumps (pure)
# These don't touch Redis — they validate the JSON path that the rest of
# the SDK relies on for serializing exchange responses (HTX trade IDs are
# the canonical case that overflows orjson's int64 range).

class TestSafeDumps:
    """Unit tests for ``_safe_dumps`` and ``_coerce_big_ints``."""

    def test_round_trip_small_dict(self) -> None:
        """Plain dicts serialize and deserialize without surprises."""
        obj = {"price": 65000.0, "qty": 0.5, "side": "buy"}
        import orjson
        assert orjson.loads(_safe_dumps(obj)) == obj

    def test_round_trip_int64_boundary(self) -> None:
        """Ints within the signed-64-bit range pass through as ints."""
        boundary = 2 ** 63 - 1
        obj = {"id": boundary}
        import orjson
        assert orjson.loads(_safe_dumps(obj)) == obj

    def test_oversized_int_is_stringified(self) -> None:
        """Ints above 2**63 - 1 are stringified, not rejected.

        HTX trade IDs (~28 digits) are the canonical case. The whole point
        of ``_safe_dumps`` is to make them survive the JSON round trip
        without raising.
        """
        # A 30-digit number — way past 2**63 (~19 digits).
        huge = 10 ** 30
        result = _safe_dumps({"trade_id": huge})
        import orjson
        parsed = orjson.loads(result)
        assert parsed == {"trade_id": str(huge)}

    def test_oversized_int_does_not_mutate_input(self) -> None:
        """The original input must be untouched on the fallback path."""
        huge = 10 ** 30
        obj = {"trade_id": huge, "nested": {"id": 10 ** 25}}
        _safe_dumps(obj)
        # Original ints preserved in the input dict.
        assert obj["trade_id"] == huge
        assert obj["nested"]["id"] == 10 ** 25

    def test_negative_oversized_int(self) -> None:
        """Negative values past -2**63 are also stringified."""
        huge = -(10 ** 30)
        parsed = _safe_dumps({"id": huge})
        import orjson
        assert orjson.loads(parsed) == {"id": str(huge)}

    def test_bool_passes_through_as_bool(self) -> None:
        """``bool`` is a subclass of ``int`` — don't stringify True/False.

        Regression guard: if ``_coerce_big_ints`` checked ``isinstance(int)``
        first, every ``True``/``False`` value would be stringified to
        ``"True"``/``"False"``.
        """
        import orjson
        parsed = orjson.loads(_safe_dumps({"is_buyer_maker": True, "is_open": False}))
        assert parsed == {"is_buyer_maker": True, "is_open": False}
        assert isinstance(parsed["is_buyer_maker"], bool)
        assert isinstance(parsed["is_open"], bool)

    def test_none_passes_through(self) -> None:
        import orjson
        assert orjson.loads(_safe_dumps({"x": None})) == {"x": None}

    def test_nested_structures(self) -> None:
        """Recursion walks lists, dicts, tuples."""
        obj = {
            "list": [1, 2, 10 ** 30, "x"],
            "tuple": (1, 2, 3),
            "nested": {"inner": [10 ** 25, {"deep": 10 ** 28}]},
        }
        import orjson
        parsed = orjson.loads(_safe_dumps(obj))
        assert parsed["list"][2] == str(10 ** 30)
        assert parsed["nested"]["inner"][0] == str(10 ** 25)
        assert parsed["nested"]["inner"][1]["deep"] == str(10 ** 28)

    def test_set_is_iterated(self) -> None:
        """Sets are iterable; the helper walks them and returns a list."""
        out = _coerce_big_ints({1, 2, 3})
        assert sorted(out) == [1, 2, 3]

    def test_non_int_scalars_unchanged(self) -> None:
        """Floats, strings, None pass through verbatim."""
        assert _coerce_big_ints(3.14) == 3.14
        assert _coerce_big_ints("hello") == "hello"
        assert _coerce_big_ints(None) is None


# ─────────────────────────────────────────────────── RedisCacheManager (C7)

class TestRedisCacheManager:
    """Verify the singleton registry isolates by full connection tuple."""

    def test_same_params_returns_same_instance(self) -> None:
        a = RedisCacheManager.get_instance(host="h", port=6379, db=0,
                                          username="u", password="p")
        b = RedisCacheManager.get_instance(host="h", port=6379, db=0,
                                          username="u", password="p")
        assert a is b

    def test_different_host_returns_different_instance(self) -> None:
        a = RedisCacheManager.get_instance(host="cache-a")
        b = RedisCacheManager.get_instance(host="cache-b")
        assert a is not b

    def test_different_db_returns_different_instance(self) -> None:
        a = RedisCacheManager.get_instance(db=0)
        b = RedisCacheManager.get_instance(db=1)
        assert a is not b

    def test_different_password_returns_different_instance(self) -> None:
        """C7 fix: credentials are part of the pool key."""
        a = RedisCacheManager.get_instance(password="p1")
        b = RedisCacheManager.get_instance(password="p2")
        assert a is not b

    def test_different_username_returns_different_instance(self) -> None:
        a = RedisCacheManager.get_instance(username="u1")
        b = RedisCacheManager.get_instance(username="u2")
        assert a is not b

    def test_mismatched_max_connections_raises(self) -> None:
        """C7 fix: a second call with a different ``max_connections`` for
        the same connection tuple is rejected, not silently ignored."""
        RedisCacheManager.get_instance(host="h", db=0, max_connections=100)
        with pytest.raises(RuntimeError, match="max_connections"):
            RedisCacheManager.get_instance(host="h", db=0, max_connections=99)

    def test_reset_clears_registry(self) -> None:
        a = RedisCacheManager.get_instance(host="h")
        RedisCacheManager.reset()
        b = RedisCacheManager.get_instance(host="h")
        assert a is not b


class TestResolveCache:
    def test_resolve_cache_passes_connection_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured = {}

        def fake_get_instance(**kwargs):
            captured.update(kwargs)
            return "cache"

        monkeypatch.setattr(RedisCacheManager, "get_instance", fake_get_instance)
        result = rc_module.resolve_cache({
            'redis_host': 'redis.internal',
            'redis_port': '6380',
            'redis_db': '2',
            'redis_username': 'bot',
            'redis_password': 'secret',
            'redis_max_connections': '7',
        })

        assert result == "cache"
        assert captured == {
            'db': 2,
            'host': 'redis.internal',
            'port': 6380,
            'max_connections': 7,
            'username': 'bot',
            'password': 'secret',
        }

    def test_resolve_cache_legacy_redis_index_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured = {}

        def fake_get_instance(**kwargs):
            captured.update(kwargs)
            return "cache"

        monkeypatch.setattr(RedisCacheManager, "get_instance", fake_get_instance)
        rc_module.resolve_cache({'redis_index': '3', 'redis_db': '2'})
        assert captured['db'] == 3


# ──────────────────────────────────────────────────────── RedisCache basics

class TestRedisCacheBasics:
    """Core save/get round trip on a fresh fakeredis-backed cache."""

    def test_save_data_then_get_data(self, cache: RedisCache) -> None:
        ok = cache.save_data(RedisCache.BALANCE, "binance", "BTCUSDT",
                             {"balance": 1.5, "available": 1.0}, expire=60)
        assert ok is True
        result = cache.get_data(RedisCache.BALANCE, "binance", "BTCUSDT")
        assert result is not None
        assert result["value"] == {"balance": 1.5, "available": 1.0}
        assert isinstance(result["timestamp"], datetime)
        assert result["ttl"] is not None
        assert 0 < result["ttl"] <= 60

    def test_get_data_returns_none_for_missing(self, cache: RedisCache) -> None:
        assert cache.get_data(RedisCache.BALANCE, "binance", "DOES_NOT_EXIST") is None

    def test_save_data_without_expire(self, cache: RedisCache) -> None:
        """``expire=None`` must persist the data without a TTL."""
        ok = cache.save_data(RedisCache.BALANCE, "binance", "BTC", 0.5, expire=None)
        assert ok is True
        result = cache.get_data(RedisCache.BALANCE, "binance", "BTC")
        assert result is not None
        assert result["value"] == 0.5
        # No TTL was set.
        assert result["ttl"] is None

    def test_save_multiple_data(self, cache: RedisCache) -> None:
        items = [
            {"data_type": RedisCache.ASK, "exchange": "binance",
             "pair": "BTCUSDT", "value": 65000.1, "expire": 30},
            {"data_type": RedisCache.BID, "exchange": "binance",
             "pair": "BTCUSDT", "value": 64999.9, "expire": 30},
            {"data_type": RedisCache.BALANCE, "exchange": "kraken",
             "pair": "XRP", "value": 100, "expire": 60},
        ]
        ok = cache.save_multiple_data(items)
        assert ok is True
        for item in items:
            result = cache.get_data(item["data_type"], item["exchange"], item["pair"])
            assert result is not None
            assert result["value"] == item["value"]

    def test_save_multiple_data_is_written_in_bounded_batches(
            self, cache: RedisCache, monkeypatch) -> None:
        """One pipeline per chunk, not one pipeline for everything.

        An unbounded pipeline deadlocks on Windows above ~12k items: the
        client blocks sending while the server's reply buffer fills, and
        neither side moves (measured: 12k items -> 2s, 14k -> never
        returns). A large board writes ~18k rows per cycle, which hung the
        whole cycle until the writes were chunked.
        """
        monkeypatch.setattr(RedisCache, "_PIPELINE_CHUNK", 10)
        sizes = []
        real_pipeline = cache.redis_client.pipeline

        def _spy_pipeline(*args, **kwargs):
            pipe = real_pipeline(*args, **kwargs)
            real_execute = pipe.execute

            def _execute(*a, **k):
                sizes.append(len(pipe.command_stack))
                return real_execute(*a, **k)

            pipe.execute = _execute
            return pipe

        monkeypatch.setattr(cache.redis_client, "pipeline", _spy_pipeline)
        items = [{"data_type": RedisCache.TICKER, "exchange": "ex",
                  "pair": f"P{i}USDT", "value": i, "expire": 30}
                 for i in range(35)]
        assert cache.save_multiple_data(items) is True
        # 35 items / 10 per batch = 4 pipelines (10, 10, 10, 5), each with a
        # SET plus an EXPIRE per item.
        assert [n // 2 for n in sizes] == [10, 10, 10, 5]
        for item in items:
            got = cache.get_data(item["data_type"], item["exchange"],
                                 item["pair"])
            assert got is not None and got["value"] == item["value"]


# ──────────────────────────────────────────────────────────── hash methods

class TestRedisCacheHashes:
    def test_save_hash_and_get_hash(self, cache: RedisCache) -> None:
        data = {"name": "alice", "age": "30", "email": "alice@example.com"}
        assert cache.save_hash("user:1", data, expire=120) is True
        result = cache.get_hash("user:1")
        assert result == data

    def test_get_hash_missing(self, cache: RedisCache) -> None:
        assert cache.get_hash("user:nonexistent") is None

    def test_update_hash_overwrites(self, cache: RedisCache) -> None:
        cache.save_hash("user:1", {"a": "1", "b": "2"})
        cache.update_hash("user:1", {"b": "22", "c": "3"}, expire=240)
        result = cache.get_hash("user:1")
        assert result == {"a": "1", "b": "22", "c": "3"}
        # TTL was reset to 240.
        assert cache.get_ttl("user:1") is not None

    def test_delete_hash(self, cache: RedisCache) -> None:
        cache.save_hash("user:1", {"a": "1"})
        assert cache.delete_hash("user:1") is True
        assert cache.get_hash("user:1") is None

    def test_ttl(self, cache: RedisCache) -> None:
        cache.save_hash("user:1", {"a": "1"}, expire=42)
        ttl = cache.get_ttl("user:1")
        assert ttl is not None
        assert 0 < ttl <= 42

    def test_ttl_missing_key(self, cache: RedisCache) -> None:
        assert cache.get_ttl("does-not-exist") is None


# ───────────────────────────────────────────────────────────── dict methods

class TestRedisCacheDict:
    """Tests for ``save_dict`` / ``get_dict``.

    Round-trip a multi-exchange dict through ``save_dict`` → ``get_dict`` and
    verify that:
      * keys come back as ``str`` (not bytes)
      * the by-exchange filter works
      * the by-symbol filter works
      * ``latest=True`` returns the entry with the largest ``uTime``
    """

    def test_save_dict_and_get_dict_by_type(self, cache: RedisCache) -> None:
        data = {
            "BINANCE:BTCUSDT:1700000000": {"price": 65000.0},
            "BINANCE:ETHUSDT:1700000001": {"price": 3500.0},
            "KRAKEN:BTCUSDT:1700000002": {"price": 65100.0},
        }
        assert cache.save_dict("SCORES", data, expire=60) is True
        result = cache.get_dict("SCORES")
        assert "BINANCE:BTCUSDT:1700000000" in result
        assert result["BINANCE:BTCUSDT:1700000000"] == {"price": 65000.0}
        assert "KRAKEN:BTCUSDT:1700000002" in result

    def test_get_dict_filters_by_exchange(self, cache: RedisCache) -> None:
        data = {
            "BINANCE:BTCUSDT:1700000000": {"price": 65000.0},
            "KRAKEN:BTCUSDT:1700000001": {"price": 65100.0},
        }
        cache.save_dict("SCORES", data)
        binance = cache.get_dict("SCORES", "BINANCE")
        assert "BINANCE:BTCUSDT:1700000000" in binance
        assert "KRAKEN:BTCUSDT:1700000001" not in binance

    def test_get_dict_filters_by_symbol(self, cache: RedisCache) -> None:
        data = {
            "BINANCE:BTCUSDT:1700000000": {"price": 65000.0},
            "BINANCE:ETHUSDT:1700000001": {"price": 3500.0},
        }
        cache.save_dict("SCORES", data)
        btc = cache.get_dict("SCORES", "BINANCE", "BTCUSDT")
        assert "BINANCE:BTCUSDT:1700000000" in btc
        assert "BINANCE:ETHUSDT:1700000001" not in btc

    def test_get_dict_latest_by_uTime(self, cache: RedisCache) -> None:
        """When ``latest=True`` and entries carry ``uTime``, return only the
        one with the largest uTime."""
        data = {
            "BINANCE:BTCUSDT:1700000000": {"uTime": 1000, "price": 1.0},
            "BINANCE:BTCUSDT:1700000001": {"uTime": 3000, "price": 3.0},
            "BINANCE:BTCUSDT:1700000002": {"uTime": 2000, "price": 2.0},
        }
        cache.save_dict("SCORES", data)
        latest = cache.get_dict("SCORES", "BINANCE", "BTCUSDT", latest=True)
        # The dict with uTime=3000 should win.
        assert list(latest.values()) == [{"uTime": 3000, "price": 3.0}]


# ───────────────────────────────────────────────────────────── clear_data

class TestClearData:
    def test_clear_removes_only_matching_keys(self, cache: RedisCache) -> None:
        cache.save_data(RedisCache.BALANCE, "binance", "BTC", 1.0)
        cache.save_data(RedisCache.BALANCE, "binance", "ETH", 2.0)
        cache.save_data(RedisCache.BALANCE, "kraken", "BTC", 3.0)
        cache.save_data(RedisCache.ASK, "binance", "BTC", 65000.0)

        deleted = cache.clear_data(RedisCache.BALANCE, "binance")
        assert deleted == 2

        # Binance balances are gone, kraken balance and binance ask remain.
        assert cache.get_data(RedisCache.BALANCE, "binance", "BTC") is None
        assert cache.get_data(RedisCache.BALANCE, "binance", "ETH") is None
        assert cache.get_data(RedisCache.BALANCE, "kraken", "BTC") is not None
        assert cache.get_data(RedisCache.ASK, "binance", "BTC") is not None

    def test_clear_no_matches(self, cache: RedisCache) -> None:
        deleted = cache.clear_data("NONEXISTENT", "nobody")
        assert deleted == 0


# ─────────────────────────────────────────────────────────── profit methods

class TestProfit:
    """C8 fix: ``save_profit(expire=None)`` must NOT call ``redis.expire``."""

    def test_save_profit_round_trip(self, cache: RedisCache) -> None:
        ts = int(time.time() * 1000)  # ms-resolution timestamp
        assert cache.save_profit("binance", "BTCUSDT", 123.45,
                                 expire=3600, timestamp=ts) is True
        # Field is the timestamp.
        data = cache.redis_client.hget("PROFIT:binance:BTCUSDT", str(ts))
        assert data is not None
        import orjson
        parsed = orjson.loads(data)
        assert parsed["value"] == 123.45

    def test_save_profit_expire_none_skips_redis_expire(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C8 fix: ``expire=None`` must not issue an ``expire`` at all.

        Previously, the production code called ``redis.expire(key, None)``
        unconditionally, which the server rejected (silently under the
        existing ``except`` handler), and the key lived forever despite
        the caller asking for "no expiry" — which is actually the correct
        behaviour, but the implementation was wrong. Now ``expire=None``
        skips the call entirely.

        ``save_profit`` batches hset+expire into a single pipeline, so the
        spy must sit on the pipeline rather than on ``redis_client``.
        Spying on the client directly would make this test pass
        vacuously — the client's ``expire`` is never called either way.
        """
        expire_calls = _spy_pipeline_expire(cache, monkeypatch)

        ts = int(datetime.now().timestamp())
        ok = cache.save_profit("binance", "BTCUSDT", 50.0, expire=None,
                               timestamp=ts)
        assert ok is True
        assert expire_calls == [], (
            "expire() must NOT be called when expire=None; "
            f"observed calls: {expire_calls}"
        )
        # And the key really does persist with no TTL (-1).
        assert cache.redis_client.ttl("PROFIT:binance:BTCUSDT") == -1

    def test_save_profit_explicit_expire_sets_ttl(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C8 fix: when ``expire`` is provided, the TTL must be set on the
        resulting key.

        See the note above: the spy goes on the pipeline, because
        ``save_profit`` batches hset+expire into one round trip.
        """
        expire_calls = _spy_pipeline_expire(cache, monkeypatch)

        ts = int(datetime.now().timestamp())
        ok = cache.save_profit("binance", "BTCUSDT", 50.0, expire=3600,
                               timestamp=ts)
        assert ok is True
        assert len(expire_calls) == 1
        # Verify the TTL was actually applied.
        ttl = cache.redis_client.ttl("PROFIT:binance:BTCUSDT")
        assert 0 < ttl <= 3600

    def test_save_profit_two_writes_same_ms_overwrites(
        self, cache: RedisCache
    ) -> None:
        """M14 fix: two profits in the same millisecond collide on the
        hash field by design (the timestamp IS the field). Two distinct
        ms-precision writes do NOT collide."""
        import time as _t
        ts1 = int(_t.time() * 1000)
        ts2 = ts1 + 1  # one ms later
        cache.save_profit("binance", "BTC", 100.0, timestamp=ts1)
        cache.save_profit("binance", "BTC", 200.0, timestamp=ts2)
        # Both writes preserved.
        data1 = cache.redis_client.hget("PROFIT:binance:BTC", str(ts1))
        data2 = cache.redis_client.hget("PROFIT:binance:BTC", str(ts2))
        import orjson
        assert orjson.loads(data1)["value"] == 100.0
        assert orjson.loads(data2)["value"] == 200.0

    def test_save_profit_default_timestamp_uses_ms(
        self, cache: RedisCache
    ) -> None:
        """The default timestamp must be millisecond-resolution.

        Sanity check: 13-digit timestamp (ms) is a year around 2020+.
        Second-resolution would be 10 digits.
        """
        import time as _t
        before = int(_t.time() * 1000)
        cache.save_profit("binance", "BTC", 50.0)
        after = int(_t.time() * 1000)
        # Find the field that was written.
        keys = cache.redis_client.hkeys("PROFIT:binance:BTC")
        assert len(keys) == 1
        ts = int(keys[0].decode())
        # 13-digit ms timestamp.
        assert before <= ts <= after
        assert ts > 10**12  # well past the 1e12 seconds-vs-ms boundary

    def test_get_profit_range_returns_profits_in_window(
        self, cache: RedisCache
    ) -> None:
        """The current contract: returns a list of profit values within
        the last ``days`` days, empty list if none.

        (See C10 in the code review — the type annotation is wrong, but
        the runtime behaviour is "list of floats". We test what's there.)
        """
        now_ms = int(time.time() * 1000)
        cache.save_profit("binance", "BTC", 1.0, timestamp=now_ms - 60_000)   # 60 s ago
        cache.save_profit("binance", "BTC", 2.0, timestamp=now_ms - 30_000)   # 30 s ago
        cache.save_profit("binance", "BTC", 3.0, timestamp=now_ms - 1_000)    # 1 s ago

        result = cache.get_profit_range("binance", "BTC", days=1)
        assert isinstance(result, list)
        assert sorted(result) == [1.0, 2.0, 3.0]

    def test_get_profit_range_empty(self, cache: RedisCache) -> None:
        result = cache.get_profit_range("binance", "NONEXISTENT", days=1)
        assert result == []

    def test_get_profit_range_excludes_old_data(
        self, cache: RedisCache
    ) -> None:
        """Entries older than the window are excluded."""
        now_ms = int(time.time() * 1000)
        cache.save_profit("binance", "BTC", 99.0, timestamp=now_ms - 10 * 86_400_000)
        cache.save_profit("binance", "BTC", 1.0, timestamp=now_ms - 60_000)
        result = cache.get_profit_range("binance", "BTC", days=7)
        assert result == [1.0]

    def test_clean_old_profit_data(self, cache: RedisCache) -> None:
        now_ms = int(time.time() * 1000)
        old_ts = now_ms - 10 * 86_400_000
        recent_ts = now_ms - 60_000
        cache.save_profit("binance", "BTC", 99.0, timestamp=old_ts)
        cache.save_profit("binance", "BTC", 1.0, timestamp=recent_ts)
        cache.clean_old_profit_data("binance", "BTC", days=7)
        # Old field gone, recent one remains.
        assert cache.redis_client.hget("PROFIT:binance:BTC", str(old_ts)) is None
        assert cache.redis_client.hget("PROFIT:binance:BTC", str(recent_ts)) is not None


# ──────────────────────────────────────────────────────────────── misc

class TestRedisCacheMisc:
    def test_get_all_data_filters_by_type(self, cache: RedisCache) -> None:
        cache.save_data(RedisCache.BALANCE, "binance", "BTC", 1.0)
        cache.save_data(RedisCache.ASK, "binance", "BTC", 65000.0)
        all_bal = cache.get_all_data(RedisCache.BALANCE)
        # All returned keys are BALANCE:...
        for dt, exchanges in all_bal.items():
            assert dt == RedisCache.BALANCE
            for ex, pairs in exchanges.items():
                for pair, payload in pairs.items():
                    assert "value" in payload
                    assert "timestamp" in payload

    def test_get_all_data_all_types(self, cache: RedisCache) -> None:
        cache.save_data(RedisCache.BALANCE, "binance", "BTC", 1.0)
        cache.save_data(RedisCache.ASK, "kraken", "ETH", 3500.0)
        all_data = cache.get_all_data()
        assert RedisCache.BALANCE in all_data or RedisCache.ASK in all_data

    def test_get_pool_stats(self, cache: RedisCache) -> None:
        stats = cache.get_pool_stats()
        assert "max_connections" in stats
        assert stats["max_connections"] == cache.pool.max_connections
        assert "pid" in stats

    def test_get_connection_info(self, cache: RedisCache) -> None:
        info = cache.get_connection_info()
        assert info["host"] == "localhost"
        assert info["port"] == 6379
        assert info["db"] == 0
        # client_id is a non-negative int (or None if not connected).
        assert info["client_id"] is None or isinstance(info["client_id"], int)

    def test_close_is_safe(self, cache: RedisCache) -> None:
        """``close()`` should not raise even on a fakeredis-backed pool."""
        cache.close()  # must not raise
        # Idempotent: calling twice is also fine.
        try:
            cache.close()
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"second close() raised: {e}")

    def test_get_all_hash_names_lists_keys(self, cache: RedisCache) -> None:
        cache.save_data(RedisCache.BALANCE, "binance", "BTC", 1.0)
        cache.save_data(RedisCache.ASK, "binance", "BTC", 65000.0)
        keys = cache.get_all_hash_names()
        assert keys is not None
        assert any(k.endswith("BTCUSDT") for k in keys) or any("BTC" in k for k in keys)


# ─────────────────────────────────────────────────────── error handling

class TestErrorHandling:
    """Graceful degradation: methods must not raise on Redis errors."""

    def test_save_data_returns_false_on_connection_error(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise _redis_pkg.RedisError("simulated connection failure")

        monkeypatch.setattr(cache.redis_client, "pipeline", boom)
        # Should return False, not raise.
        assert cache.save_data(RedisCache.BALANCE, "x", "y", 1) is False

    def test_get_data_returns_none_on_connection_error(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise _redis_pkg.RedisError("simulated failure")

        monkeypatch.setattr(cache.redis_client, "get", boom)
        assert cache.get_data(RedisCache.BALANCE, "x", "y") is None

    def test_get_hash_returns_none_on_connection_error(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise _redis_pkg.RedisError("simulated failure")

        monkeypatch.setattr(cache.redis_client, "hgetall", boom)
        assert cache.get_hash("user:1") is None

    def test_save_profit_returns_false_on_connection_error(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``save_profit`` degrades to False rather than raising.

        The write goes through a pipeline, so the failure must be injected
        at ``pipeline.execute()`` — patching ``redis_client.hset`` would
        never be reached and the call would wrongly report success.
        """
        orig_pipeline = cache.redis_client.pipeline

        def boom_pipeline(*args: Any, **kwargs: Any) -> Any:
            pipe = orig_pipeline(*args, **kwargs)

            def boom_execute(*a: Any, **kw: Any) -> None:
                raise _redis_pkg.RedisError("simulated failure")

            monkeypatch.setattr(pipe, "execute", boom_execute)
            return pipe

        monkeypatch.setattr(cache.redis_client, "pipeline", boom_pipeline)
        assert cache.save_profit("binance", "BTC", 1.0) is False


# ───────────────────────────────────────── regression tests for code-review fixes
#
# These tests guard against the specific bugs called out in REVIEW_REPORT.md.
# Keep them tight and well-named; they should fail loudly if the bug
# regresses.

class TestGetProfitRangeReturnType:
    """C10 regression: ``get_profit_range`` must return ``list[float]``
    on BOTH the success path AND the error path — never a tuple.

    Pre-fix bug: success returned a list, error returned ``(0, 0)``. Any
    caller doing ``min(profits)`` would crash on the empty/error path.
    """

    def test_returns_list_on_success(self, cache: RedisCache) -> None:
        now_ms = int(time.time() * 1000)
        cache.save_profit("binance", "BTC", 5.0, timestamp=now_ms)
        result = cache.get_profit_range("binance", "BTC", days=1)
        assert isinstance(result, list), (
            f"expected list, got {type(result).__name__}"
        )
        assert result == [5.0]

    def test_returns_empty_list_when_no_entries(self, cache: RedisCache) -> None:
        result = cache.get_profit_range("binance", "BTC", days=1)
        assert result == []
        assert isinstance(result, list)

    def test_returns_empty_list_on_redis_error(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The error path must also return ``[]``, not ``(0, 0)``.

        Regression guard: previously the except-branch returned the tuple
        ``(0, 0)``, which then failed any caller that iterated the result.
        """
        def boom(*args: Any, **kwargs: Any) -> None:
            raise _redis_pkg.RedisError("simulated failure")

        monkeypatch.setattr(cache.redis_client, "hgetall", boom)
        result = cache.get_profit_range("binance", "BTC", days=1)
        assert isinstance(result, list), (
            f"error path must return list, got {type(result).__name__}: {result!r}"
        )
        assert result == []

    def test_return_type_is_consistent_across_paths(
        self, cache: RedisCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Both paths must yield the same Python type (``list``).

        A mixed return (list on success, tuple on error) is what the
        original bug looked like — callers couldn't write a single
        iteration statement.
        """
        # success path
        now_ms = int(time.time() * 1000)
        cache.save_profit("binance", "BTC", 1.0, timestamp=now_ms)
        ok_result = cache.get_profit_range("binance", "BTC", days=1)
        ok_type = type(ok_result)

        # error path
        def boom(*args: Any, **kwargs: Any) -> None:
            raise _redis_pkg.RedisError("simulated failure")
        monkeypatch.setattr(cache.redis_client, "hgetall", boom)
        err_result = cache.get_profit_range("binance", "BTC", days=1)
        err_type = type(err_result)

        assert ok_type is err_type, (
            f"success type {ok_type.__name__} != error type {err_type.__name__}"
        )


class TestUserKeyNoBraces:
    """Regression guard: no spot SDK may call ``_user_key({...})`` with a
    set literal. Pre-fix, 78+ sites passed a set to a function expecting
    a string. Single-element sets have deterministic repr so it sort-of
    worked, but the cache keys were dirty and the call was obviously
    wrong.

    This test walks every spot SDK source and fails if any
    ``_user_key({...})`` pattern remains.
    """

    SPOT_SDK_DIR = os.path.join(_ROOT, "nexrade", "sdk", "spot")

    def test_no_user_key_with_set_literal_in_spot_sdks(self) -> None:
        import re
        # Match `_user_key({...})` — any content inside braces, no
        # nested braces (which don't appear in practice).
        pattern = re.compile(r"_user_key\(\{[^(){}]*\}\)")
        offenders: Dict[str, List[str]] = {}
        for name in sorted(os.listdir(self.SPOT_SDK_DIR)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(self.SPOT_SDK_DIR, name)
            with open(path, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, start=1):
                    for match in pattern.finditer(line):
                        offenders.setdefault(name, []).append(
                            f"  line {i}: {line.rstrip()}"
                        )
        assert not offenders, (
            "Spot SDKs still call _user_key({...}) with a set literal — "
            "strip the braces (fix from code-review finding 3):\n"
            + "\n".join(
                f"{fname}:\n" + "\n".join(lines)
                for fname, lines in offenders.items()
            )
        )

    def test_user_key_returns_clean_string(self) -> None:
        """Direct unit test: ``_user_key`` must produce a string with no
        braces, regardless of input. Stub out the ``Base`` parent so we
        can call ``_user_key`` in isolation.
        """
        from nexrade.sdk.base import Base
        # Build a bare Base (skip __init__ side-effects).
        obj = Base.__new__(Base)
        obj.api_key = "TEST_KEY"

        for suffix in ["", "all", "BTCUSDT", "order_123", "open_orders"]:
            key = obj._user_key(suffix)
            assert isinstance(key, str)
            assert "{" not in key
            assert "}" not in key
            # Empty suffix → just the hash; otherwise hash:suffix.
            if suffix:
                assert key.endswith(f":{suffix}"), (
                    f"key {key!r} should end with :{suffix!r}"
                )
            else:
                assert ":" not in key

    def test_user_key_is_deterministic(self) -> None:
        """Same api_key + suffix must always produce the same cache key."""
        from nexrade.sdk.base import Base
        a = Base.__new__(Base)
        a.api_key = "MY_KEY"
        b = Base.__new__(Base)
        b.api_key = "MY_KEY"
        assert a._user_key("BTCUSDT") == b._user_key("BTCUSDT")

    def test_user_key_different_keys_produce_different_hashes(self) -> None:
        """Two API keys must hash to different cache-key prefixes."""
        from nexrade.sdk.base import Base
        a = Base.__new__(Base)
        a.api_key = "KEY_A"
        b = Base.__new__(Base)
        b.api_key = "KEY_B"
        assert a._user_key("") != b._user_key("")
