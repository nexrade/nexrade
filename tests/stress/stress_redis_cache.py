#!/usr/bin/env python3
"""
Stress test for nexrade.utils.redis_cache.RedisCache.

Spins up N worker threads that hammer a real Redis instance with a mix of
save/get/hash/profit/pipeline operations, then reports throughput, latency
percentiles, and error counts. Also exercises the connection pool under
contention (workers >> max_connections) to surface pool-exhaustion issues.

Requires a reachable Redis. Point it at a throwaway DB — the script writes
and deletes keys under its own prefix and FLUSHes that db on exit by default.

Usage:
    python tests/stress/stress_redis_cache.py
    python tests/stress/stress_redis_cache.py --workers 64 --duration 30 --db 15
    python tests/stress/stress_redis_cache.py --host localhost --port 6379 \
        --max-connections 50 --no-flush

Exit code is non-zero if any operation errored.
"""
from __future__ import annotations

import argparse
import random
import statistics
import string
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, List

# Allow running from the repo root without installing the package.
sys.path.insert(0, ".")

from nexrade.utils.redis_cache import RedisCache  # noqa: E402

EXCHANGES = ["binance", "bybit", "okx", "gate", "mexc", "kucoin", "htx", "bitget"]
PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT"]
DATA_TYPES = [
    RedisCache.ASK, RedisCache.BID, RedisCache.BEST_PRICE,
    RedisCache.TICKER, RedisCache.BALANCE, RedisCache.ORDERBOOK,
]


def _rand_pair() -> str:
    return random.choice(PAIRS)


def _rand_exchange() -> str:
    return random.choice(EXCHANGES)


def _rand_value():
    """Return a realistic-ish payload: sometimes a scalar, sometimes a nested
    dict resembling an orderbook/ticker snapshot."""
    kind = random.random()
    if kind < 0.4:
        return round(random.uniform(0.0001, 90000.0), 8)
    if kind < 0.7:
        return {
            "bid": round(random.uniform(1, 90000), 4),
            "ask": round(random.uniform(1, 90000), 4),
            "ts": int(time.time() * 1000),
        }
    return {
        "bids": [[round(random.uniform(1, 90000), 2), round(random.uniform(0, 10), 4)]
                 for _ in range(20)],
        "asks": [[round(random.uniform(1, 90000), 2), round(random.uniform(0, 10), 4)]
                 for _ in range(20)],
        # Include a >int64 value to exercise the _safe_dumps fallback path.
        "big_id": random.choice([12345, 9999999999999999999999999999]),
    }


@dataclass
class Stats:
    """Per-worker collected metrics, merged at the end."""
    op_counts: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    latencies_us: List[float] = field(default_factory=list)

    def merge(self, other: "Stats") -> None:
        self.op_counts.update(other.op_counts)
        self.errors.update(other.errors)
        self.latencies_us.extend(other.latencies_us)


def _build_ops(cache: RedisCache, prefix: str) -> List[Callable[[Stats], None]]:
    """Return a list of weighted operation callables. Each records its own
    latency and errors into the passed-in Stats.

    Keys are namespaced under ``prefix`` so a targeted cleanup is possible and
    the test doesn't collide with real data if run against a shared db.
    """

    def _ex() -> str:
        return f"{prefix}:{_rand_exchange()}"

    def op_save_data(st: Stats) -> None:
        cache.save_data(random.choice(DATA_TYPES), _ex(), _rand_pair(),
                        _rand_value(), expire=60)

    def op_get_data(st: Stats) -> None:
        cache.get_data(random.choice(DATA_TYPES), _ex(), _rand_pair())

    def op_save_multiple(st: Stats) -> None:
        batch = [
            {"data_type": random.choice(DATA_TYPES), "exchange": _ex(),
             "pair": _rand_pair(), "value": _rand_value(), "expire": 60}
            for _ in range(random.randint(2, 10))
        ]
        cache.save_multiple_data(batch)

    def op_hash(st: Stats) -> None:
        name = f"{prefix}:HASH:{_rand_exchange()}"
        cache.save_hash(name, {"a": "1", "b": "2", "ts": str(time.time())}, expire=60)
        cache.get_hash(name)
        cache.get_ttl(name)

    def op_profit(st: Stats) -> None:
        ex, pair = _ex(), _rand_pair()
        cache.save_profit(ex, pair, round(random.uniform(-5, 5), 4), expire=3600)
        cache.get_profit_range(ex, pair, days=7)

    def op_get_all(st: Stats) -> None:
        # Deliberately heavier scan-based read to stress SCAN + pipeline paths.
        cache.get_all_data(random.choice(DATA_TYPES))

    # (callable, weight)
    weighted = [
        (op_save_data, 35),
        (op_get_data, 35),
        (op_save_multiple, 8),
        (op_hash, 10),
        (op_profit, 8),
        (op_get_all, 4),
    ]
    ops: List[Callable[[Stats], None]] = []
    for fn, weight in weighted:
        ops.extend([fn] * weight)
    return ops


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def run(args: argparse.Namespace) -> int:
    prefix = "STRESS_" + "".join(random.choices(string.ascii_uppercase, k=6))
    print(f"Connecting to redis://{args.host}:{args.port}/{args.db} "
          f"(max_connections={args.max_connections})")
    cache = RedisCache(host=args.host, port=args.port, db=args.db,
                       max_connections=args.max_connections)

    # Fail fast if Redis is unreachable rather than burying it in worker errors.
    try:
        cache.redis_client.ping()
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: cannot reach Redis: {e}", file=sys.stderr)
        return 2

    print(f"Prefix: {prefix}  workers: {args.workers}  duration: {args.duration}s")
    worker_stats = [Stats() for _ in range(args.workers)]
    barrier = threading.Barrier(args.workers + 1)

    threads = []
    # stop_at is computed relative to when workers are released; use a mutable
    # holder so we can set it right before releasing the barrier.
    holder = {}

    def _worker_wrap(idx: int) -> None:
        ops = _build_ops(cache, prefix)
        st = worker_stats[idx]
        barrier.wait()
        deadline = holder["stop_at"]
        while time.perf_counter() < deadline:
            op = random.choice(ops)
            name = op.__name__
            t0 = time.perf_counter()
            try:
                op(st)
                st.latencies_us.append((time.perf_counter() - t0) * 1e6)
                st.op_counts[name] += 1
            except Exception as e:  # noqa: BLE001
                st.errors[f"{name}:{type(e).__name__}"] += 1

    for i in range(args.workers):
        t = threading.Thread(target=_worker_wrap, args=(i,), daemon=True)
        t.start()
        threads.append(t)

    holder["stop_at"] = time.perf_counter() + args.duration + 0.001
    wall_start = time.perf_counter()
    barrier.wait()  # release
    # Reset start to just after release for accurate throughput.
    wall_start = time.perf_counter()
    holder["stop_at"] = wall_start + args.duration

    for t in threads:
        t.join()
    wall = time.perf_counter() - wall_start

    merged = Stats()
    for st in worker_stats:
        merged.merge(st)

    total_ops = sum(merged.op_counts.values())
    total_errs = sum(merged.errors.values())
    lat = sorted(merged.latencies_us)

    print("\n" + "=" * 60)
    print("RESULTS")
    print("=" * 60)
    print(f"Wall time         : {wall:.2f}s")
    print(f"Total operations  : {total_ops:,}")
    print(f"Throughput        : {total_ops / wall:,.0f} ops/s")
    print(f"Errors            : {total_errs:,}")
    print("\nOps by type:")
    for name, count in sorted(merged.op_counts.items(), key=lambda x: -x[1]):
        print(f"  {name:<20} {count:>10,}")

    if lat:
        print("\nLatency per op (us):")
        print(f"  min  : {lat[0]:>10.1f}")
        print(f"  p50  : {_percentile(lat, 50):>10.1f}")
        print(f"  p90  : {_percentile(lat, 90):>10.1f}")
        print(f"  p99  : {_percentile(lat, 99):>10.1f}")
        print(f"  max  : {lat[-1]:>10.1f}")
        print(f"  mean : {statistics.mean(lat):>10.1f}")

    if merged.errors:
        print("\nErrors by type:")
        for name, count in sorted(merged.errors.items(), key=lambda x: -x[1]):
            print(f"  {name:<40} {count:>8,}")

    try:
        print("\nPool stats:", cache.get_pool_stats())
    except Exception as e:  # noqa: BLE001
        print(f"\nPool stats unavailable: {e}")

    # Cleanup: delete only this run's keys, or flush the whole db.
    if args.flush:
        print(f"\nFlushing db {args.db} ...")
        cache.redis_client.flushdb()
    else:
        print(f"\nDeleting keys under {prefix}* ...")
        deleted = 0
        for key in cache.redis_client.scan_iter(f"*{prefix}*"):
            cache.redis_client.delete(key)
            deleted += 1
        print(f"Deleted {deleted} keys (best-effort; scan pattern may miss some).")

    cache.close()
    return 1 if total_errs else 0


def main() -> int:
    p = argparse.ArgumentParser(description="Stress test RedisCache.")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=6379)
    p.add_argument("--db", type=int, default=15,
                   help="Redis db to use (default 15 — use a throwaway db).")
    p.add_argument("--workers", type=int, default=32,
                   help="Number of concurrent worker threads.")
    p.add_argument("--duration", type=float, default=15.0,
                   help="Seconds to run the load.")
    p.add_argument("--max-connections", type=int, default=50,
                   help="Pool size; set below --workers to stress contention.")
    flush = p.add_mutually_exclusive_group()
    flush.add_argument("--flush", dest="flush", action="store_true",
                       help="FLUSHDB the target db on exit (default).")
    flush.add_argument("--no-flush", dest="flush", action="store_false",
                       help="Only delete this run's prefixed keys on exit.")
    p.set_defaults(flush=True)
    args = p.parse_args()

    if args.db == 0:
        print("WARNING: running against db 0. Ctrl-C now if that's not a "
              "throwaway db (it will be flushed on exit unless --no-flush).")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
