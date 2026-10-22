"""Gate.io spot order-queue mixin.

When ``order_transport='queue'`` is set in the SDK config, all order
mutations (place / batch / cancel) are pushed onto a per-account Redis
list instead of being sent to the exchange immediately.  Call
``process_queue()`` to drain the list and execute via Gate's batch
endpoints with automatic rate-limit handling.
"""

import json
import orjson
import time as _time
import uuid
from time import sleep
from typing import Any, Dict, List

# Queue envelope types stored in the Redis order queue (one JSON blob per
# list element).
Q_QUEUE_KEY = "gate:spot:order_queue"
Q_OP_PLACE = "place"
Q_OP_CANCEL = "cancel"
Q_CANCEL_RESULT_KEY = "gate:spot:cancel_result"
Q_CANCEL_RESULT_TTL = 6000  # 100 minutes — skip re-cancel within this window
_TERMINAL_CANCEL_LABELS = {"ORDER_NOT_FOUND", "ORDER_ALREADY_CANCELLED", "ORDER_FULLY_FILLED"}


class GateSpotQueueMixin:
    """Mixin that adds Redis-backed order queuing to GateSpotSdk.

    Expects the host class to provide:
      - ``self.order_transport`` (str)
      - ``self.redis_cache`` (CacheBackend from ``resolve_cache``)
      - ``self._user_key(suffix)`` → str  (from Base)
      - ``self._order_session()`` → API client with ``batch_order`` / ``cancel_orders``
      - ``self.log(msg)``
    """

    # ── helpers ──────────────────────────────────────────────────────────

    def _queue_key(self) -> str:
        """Per-account Redis list key for the deferred order queue."""
        return f"{Q_QUEUE_KEY}:{self._user_key('orders')}"

    def _queue_available(self) -> bool:
        """Return True when queue transport is enabled *and* Redis is reachable."""
        if self.order_transport != 'queue':
            return False
        rc = getattr(self.redis_cache, 'redis_client', None)
        return rc is not None

    def _enqueue_item(self, op: str, params: dict) -> dict:
        """Push one operation onto the Redis order queue.

        Args:
            op: ``Q_OP_PLACE`` or ``Q_OP_CANCEL``.
            params: The parameter dict that would have been sent to the
                API in non-queue mode.

        Returns:
            ``{"queued": True, "id": <uuid>, "queue_size": <int>}``.
        """
        rc = self.redis_cache.redis_client
        item_id = uuid.uuid4().hex[:12]
        entry = orjson.dumps({
            "op": op,
            "params": params,
            "ts": _time.time(),
            "id": item_id,
        })
        key = self._queue_key()
        rc.rpush(key, entry)
        rc.expire(key, getattr(self, 'queue_expire', 60))
        size = rc.llen(key)
        self.log(f"[queue] enqueued {op} | queue_size={size}")
        return {"queued": True, "id": item_id, "queue_size": size}

    def queue_size(self) -> int:
        """Return the number of pending operations in the order queue."""
        rc = getattr(self.redis_cache, 'redis_client', None)
        if rc is None:
            return 0
        return rc.llen(self._queue_key())

    def clear_queue(self) -> int:
        """Delete all pending operations from the order queue.

        Returns:
            The number of entries that were removed.
        """
        rc = getattr(self.redis_cache, 'redis_client', None)
        if rc is None:
            return 0
        key = self._queue_key()
        size = rc.llen(key)
        if size > 0:
            rc.delete(key)
        return size

    # ── cancel result cache ──────────────────────────────────────────────

    def _cancel_result_key(self, order_id: str, currency_pair: str) -> str:
        """Per-account Redis key for a cached cancel result."""
        return f"{Q_CANCEL_RESULT_KEY}:{self._user_key('orders')}:{order_id}:{currency_pair}"

    def _get_cached_cancel_results(self, items: List[dict]) -> tuple:
        """Split *items* into (uncached, cached_results).

        Each item whose ``(id, currency_pair)`` already has a terminal
        result stored in Redis is moved to *cached_results*; the rest
        stay in *uncached* for live execution.
        """
        rc = getattr(self.redis_cache, 'redis_client', None)
        if rc is None:
            return items, []

        uncached: List[dict] = []
        cached: List[dict] = []
        pipe = rc.pipeline()
        keys: List[str] = []
        for item in items:
            oid = str(item.get('id', ''))
            pair = item.get('currency_pair', '')
            rkey = self._cancel_result_key(oid, pair)
            keys.append(rkey)
            pipe.get(rkey)

        try:
            results = pipe.execute()
        except Exception:
            return items, []

        for item, raw in zip(items, results):
            if raw is not None:
                try:
                    cached.append(orjson.loads(raw))
                except (json.JSONDecodeError, TypeError):
                    uncached.append(item)
            else:
                uncached.append(item)

        if cached:
            self.log(f"[queue] cancel cache hit: {len(cached)} skipped")
        return uncached, cached

    def _store_cancel_results(self, batch_resp) -> None:
        """Persist terminal cancel results to Redis with a 10-min TTL.

        Gate's ``cancel_batch_orders`` returns either a list of per-order
        dicts or a single error envelope dict.  Only results whose
        ``label`` is in ``_TERMINAL_CANCEL_LABELS`` (or ``succeeded`` is
        True) are cached — transient errors are left to retry naturally.
        """
        rc = getattr(self.redis_cache, 'redis_client', None)
        if rc is None:
            return

        items: List[dict] = []
        if isinstance(batch_resp, list):
            items = batch_resp
        elif isinstance(batch_resp, dict):
            label = batch_resp.get('label', '')
            if label in _TERMINAL_CANCEL_LABELS:
                items = [batch_resp]

        if not items:
            return

        pipe = rc.pipeline()
        stored = 0
        for entry in items:
            oid = str(entry.get('id', ''))
            pair = entry.get('currency_pair', '')
            succeeded = entry.get('succeeded', False)
            label = entry.get('label', '')
            if not oid or not pair:
                continue
            # Cache if the cancel succeeded OR if it hit a terminal error
            # (ORDER_NOT_FOUND, ALREADY_CANCELLED, FULLY_FILLED) so we
            # don't re-send it within the TTL window.
            if succeeded or label in _TERMINAL_CANCEL_LABELS:
                rkey = self._cancel_result_key(oid, pair)
                pipe.setex(rkey, Q_CANCEL_RESULT_TTL, orjson.dumps(entry).decode())
                stored += 1

        if stored:
            try:
                pipe.execute()
            except Exception as exc:
                self.log(f"[queue] failed to store cancel results: {exc}")

    # ── drain & execute ──────────────────────────────────────────────────

    def process_queue(self, batch_size: int = 20) -> dict:
        """Drain the Redis order queue and execute via batch endpoints.

        Items are popped atomically via ``LPOP`` so concurrent callers
        won't double-execute.  Place and cancel items are batched
        separately and sent to Gate's ``batch_orders`` /
        ``cancel_batch_orders`` endpoints in chunks of at most
        *batch_size* orders (Gate hard-caps at 20) and at most 4
        distinct currency pairs per call.

        Returns:
            ``{"placed": [...], "cancelled": [...], "errors": [...]}``
        """
        rc = getattr(self.redis_cache, 'redis_client', None)
        if rc is None:
            return {"placed": [], "cancelled": [], "errors": ["Redis unavailable"]}

        key = self._queue_key()
        place_items: List[dict] = []
        cancel_items: List[dict] = []
        errors: List[str] = []

        # Drain the entire list into local memory first.
        while True:
            raw = rc.lpop(key)
            if raw is None:
                break
            try:
                entry = orjson.loads(raw)
                op = entry.get("op")
                if op == Q_OP_PLACE:
                    place_items.append(entry["params"])
                elif op == Q_OP_CANCEL:
                    cancel_items.append(entry["params"])
                else:
                    errors.append(f"unknown op: {op}")
            except (json.JSONDecodeError, KeyError) as exc:
                errors.append(f"bad queue entry: {exc}")

        if not place_items and not cancel_items:
            return {"placed": [], "cancelled": [], "errors": errors}

        if getattr(self, 'enable_deduplication', True):
            # ── deduplicate cancel items ─────────────────────────────────
            # For each (id, currency_pair) keep only the last enqueued cancel
            # so we don't double-cancel when a bot re-queues the same order.
            cancel_seen: Dict[tuple, dict] = {}
            for item in cancel_items:
                ckey = (item.get('id', ''), item.get('currency_pair', ''))
                cancel_seen[ckey] = item
            cancel_items = list(cancel_seen.values())

            # ── deduplicate place items ──────────────────────────────────
            # For each (currency_pair, side, price) keep only the last enqueued
            # order so we don't double-place when a bot re-queues the same level.
            seen: Dict[tuple, dict] = {}
            for item in place_items:
                key = (item.get('currency_pair', ''), item.get('side', ''), item.get('price', ''))
                seen[key] = item  # last-write-wins keeps the newest
            place_items = list(seen.values())

        # ── cap BUY orders per symbol ────────────────────────────────────
        # Never send more than ``queue_max_buy_per_symbol`` (default 6)
        # buy orders for the same currency_pair in a single drain; the
        # oldest excess is dropped.
        max_buy = getattr(self, 'queue_max_buy_per_symbol', 6)
        if max_buy and max_buy > 0:
            buy_by_pair: Dict[str, list] = {}
            capped_items: List[dict] = []
            for item in place_items:
                if item.get('side', '').lower() != 'buy':
                    capped_items.append(item)
                    continue
                pair = item.get('currency_pair', '')
                bucket = buy_by_pair.setdefault(pair, [])
                if len(bucket) < max_buy:
                    bucket.append(item)
                    capped_items.append(item)
                else:
                    self.log(f"[queue] dropped buy {pair} (max {max_buy} per symbol)")
            place_items = capped_items

        # ── prioritise SELL over BUY ─────────────────────────────────────
        sell_items = [i for i in place_items if i.get('side', '').lower() == 'sell']
        buy_items  = [i for i in place_items if i.get('side', '').lower() != 'sell']
        place_items = sell_items + buy_items

        # Gate caps batch_orders / cancel_batch_orders at 4 distinct
        # currency_pairs AND 20 orders per call.  Group by pair, then pack the
        # groups into chunks that stay inside both limits.
        def _group_by_pair(items, pair_key):
            groups: Dict[str, list] = {}
            for item in items:
                pair = item.get(pair_key, '')
                groups.setdefault(pair, []).append(item)
            return groups

        def _chunk_multi_pair(groups, max_orders, max_pairs=4):
            """Yield request-sized chunks spanning several currency pairs.

            Each chunk holds at most *max_orders* orders across at most
            *max_pairs* distinct pairs (Gate's per-call limits).  Items are
            taken round-robin so every pair in a chunk makes progress.
            """
            pairs = [pair for pair in groups if groups[pair]]
            if not pairs or max_orders <= 0:
                return
            for start in range(0, len(pairs), max_pairs):
                pools = [list(groups[pair]) for pair in pairs[start:start + max_pairs]]
                chunk: List[dict] = []
                while any(pools):
                    if len(chunk) >= max_orders:
                        yield chunk
                        chunk = []
                    for pool in pools:
                        if pool and len(chunk) < max_orders:
                            chunk.append(pool.pop(0))
                if chunk:
                    yield chunk

        def _pair_label(chunk):
            return ','.join(sorted({i.get('currency_pair', '') for i in chunk}))

        def _is_rate_limited(resp) -> bool:
            """Detect Gate rate-limit from body or header."""
            if isinstance(resp, dict):
                label = str(resp.get('label', ''))
                msg = str(resp.get('message', '')).lower()
                if 'TOO_MANY_REQUESTS' in label or 'too_many_requests' in msg or ('rate' in msg and 'limit' in msg):
                    return True
                if resp.get('code') == 429 or ('_http_status' in resp and resp.get('_http_status') == 429):
                    return True
            hdr = getattr(self._order_session(), 'header', None) or {}
            if hdr.get('x-gate-ratelimit-requests-remain') is not None:
                try:
                    if int(hdr.get('x-gate-ratelimit-requests-remain')) <= 0:
                        return True
                except Exception:
                    pass
            s = str(resp).lower()
            if 'too_many_requests' in s or '429' in s:
                return True
            return False

        def _wait_for_ratelimit():
            """Sleep until Gate's reset timestamp if we are rate-limited."""
            hdr = getattr(self._order_session(), 'header', None) or {}
            remain = hdr.get('x-gate-ratelimit-requests-remain')
            reset = hdr.get('x-gate-ratelimit-reset-timestamp')
            if reset is not None:
                try:
                    reset_ts = int(float(reset))
                    now = int(_time.time())
                    wait = reset_ts - now + 1
                    if wait > 0:
                        wait = min(wait, 60)
                        self.log(f"[queue] rate-limited remain={remain} reset={reset_ts} now={now} -> sleep {wait}s")
                        sleep(wait)
                        return
                except Exception:
                    pass
            self.log("[queue] rate-limited (no reset header) -> sleep 2s")
            sleep(2)

        def _exec_with_ratelimit_wait(fn, chunk, pair_label=""):
            """Call fn(chunk) with one retry if rate-limited."""
            resp = fn(chunk)
            if _is_rate_limited(resp):
                _wait_for_ratelimit()
                resp = fn(chunk)
            hdr = getattr(self._order_session(), 'header', None) or {}
            try:
                remain = hdr.get('x-gate-ratelimit-requests-remain')
                if remain is not None and int(remain) <= 1:
                    _wait_for_ratelimit()
            except Exception:
                pass
            return resp


        cancelled: List[dict] = []
        # ── batch cancel ─────────────────────────────────────────────────
        # Filter out cancels whose (id, currency_pair) already has a
        # terminal result cached in Redis (succeeded or ORDER_NOT_FOUND /
        # ORDER_ALREADY_CANCELLED within the last 10 min).  Re-sending
        # those only produces redundant API errors.
        pending_cancel_items, cached_cancel_results = self._get_cached_cancel_results(cancel_items)
        cancelled.extend(cached_cancel_results)

        for chunk in _chunk_multi_pair(_group_by_pair(pending_cancel_items, 'currency_pair'), batch_size):
            pair = _pair_label(chunk)
            try:
                resp = _exec_with_ratelimit_wait(self._order_session().cancel_orders, chunk, pair)
                cancelled.append(resp)
                self._store_cancel_results(resp)
            except Exception as exc:
                if '429' in str(exc) or 'TOO_MANY_REQUESTS' in str(exc) or 'rate' in str(exc).lower():
                    _wait_for_ratelimit()
                    try:
                        resp = self._order_session().cancel_orders(chunk)
                        cancelled.append(resp)
                        self._store_cancel_results(resp)
                        continue
                    except Exception as exc2:
                        errors.append(f"batch_cancel error ({pair}) after wait: {exc2}")
                        continue
                errors.append(f"batch_cancel error ({pair}): {exc}")


        # ── batch place ──────────────────────────────────────────────────
        placed: List[dict] = []
        for chunk in _chunk_multi_pair(_group_by_pair(place_items, 'currency_pair'), batch_size):
            pair = _pair_label(chunk)
            try:
                resp = _exec_with_ratelimit_wait(self._order_session().batch_order, chunk, pair)
                placed.append(resp)
                if isinstance(resp, dict) and resp.get('label') == 'TOO_MANY_CURRENCY_PAIRS':
                    errors.append(f"batch_place TOO_MANY_CURRENCY_PAIRS ({pair}): {resp}")
            except Exception as exc:
                if '429' in str(exc) or 'TOO_MANY_REQUESTS' in str(exc) or 'rate' in str(exc).lower():
                    _wait_for_ratelimit()
                    try:
                        resp = self._order_session().batch_order(chunk)
                        placed.append(resp)
                        continue
                    except Exception as exc2:
                        errors.append(f"batch_place error ({pair}) after wait: {exc2}")
                        continue
                errors.append(f"batch_place error ({pair}): {exc}")



        self.log(
            f"[queue] processed {len(place_items)} places, "
            f"{len(cancel_items)} cancels | errors={len(errors)}"
        )
        return {"placed": placed, "cancelled": cancelled, "errors": errors}

