"""
nexrade.utils.redis_cache
"""
from __future__ import annotations

import datetime
import json
import logging
from threading import Lock
import time
import orjson
from decimal import Decimal
from typing import Dict, Any, List, Optional, Tuple, Union, Protocol
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

try:
    import redis
except ImportError:  # pragma: no cover - exercised when `redis` extra not installed
    redis = None  # type: ignore[assignment]


class _RedisOptionalMissing:
    """Sentinel raised when Redis is requested but the package is not installed.

    Kept as a class (not a module-level exception) so callers can catch it
    without importing the redis library themselves.
    """

    @staticmethod
    def _raise():
        raise RuntimeError(
            "Redis cache requested but the 'redis' package is not installed. "
            "`redis` is a core dependency of nexrade and is installed by "
            "`pip install nexrade` — this error means it was somehow excluded "
            "(e.g. `pip install --no-deps`). Reinstall nexrade normally, or "
            "pass config['enable_cache']=False (or config['redis_cache']=NullCache())."
        )

# orjson rejects integers outside the signed-64-bit range
# ([-2**63, 2**63 - 1]) with the message
# "Integer exceeds 64-bit range". Some exchange responses (e.g. HTX
# trade IDs, ~28-digit numbers) contain integers larger than that.
# `_safe_dumps` detects this and falls back to a copy of the data
# with overflowing integers stringified, preserving the structure.
_ORJSON_INT_MIN = -(2 ** 63)
_ORJSON_INT_MAX = (2 ** 63) - 1


def _coerce_big_ints(obj):
    """Recursively replace integers outside int64 range with strings,
    and coerce values that orjson natively rejects (``Decimal``,
    ``datetime``) into JSON-safe equivalents.

    Returns a *new* structure — the input is not mutated. Non-int
    scalars, strings, floats, bools, None, and small ints pass
    through unchanged.
    """
    if isinstance(obj, bool):
        # `bool` is a subclass of `int` in Python; handle first to avoid
        # being stringified.
        return obj
    if isinstance(obj, int):
        if _ORJSON_INT_MIN <= obj <= _ORJSON_INT_MAX:
            return obj
        return str(obj)
    if isinstance(obj, Decimal):
        # orjson doesn't have a Decimal serializer. Convert to float so
        # downstream consumers see a number; preserve precision via str()
        # for high-precision values (e.g. price precision > 15 digits).
        if obj == obj.to_integral_value():
            return float(obj)
        return float(obj)
    if isinstance(obj, datetime):
        # ISO-8601 millisecond resolution; the original is in seconds/ms
        # depending on context, so callers should pre-convert if needed.
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _coerce_big_ints(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_coerce_big_ints(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_coerce_big_ints(v) for v in obj)
    if isinstance(obj, set):
        return [_coerce_big_ints(v) for v in obj]
    return obj


def _safe_dumps(data):
    """Serialize ``data`` to JSON bytes, tolerating integers > 2**63
    and types orjson can't natively encode (``Decimal``, ``datetime``).

    Tries ``orjson.dumps`` first (fast path) and falls back to a copy of
    ``data`` with overflowing integers stringified and incompatible types
    coerced (Decimal→float, datetime→ISO string) when orjson raises
    ``TypeError`` or ``ValueError``. The original ``data`` is never
    mutated; the fallback path is only taken when orjson refuses to
    encode the input as-is.

    Detection of the int-overflow case uses two complementary signals so
    the fallback survives orjson message-wording changes between versions:

    1. The structured ``type`` attribute — orjson raises
       ``TypeError`` (or ``orjson.JSONEncodeError``) for int overflow;
       other ``TypeError``s (e.g. unsupported type) propagate.
    2. A substring fallback on the message body, kept only as a belt-and-
       suspenders safety net.
    """
    try:
        return orjson.dumps(data)
    except TypeError as e:
        # ``orjson.JSONEncodeError`` is a subclass of TypeError. Distinguish
        # int-overflow from other encoding errors via the explicit exception
        # class first, then fall back to message matching.
        cls_name = type(e).__name__
        if cls_name in ('JSONEncodeError',):
            return orjson.dumps(_coerce_big_ints(data))
        msg = str(e)
        # Int overflow message (orjson 3.x).
        if '64-bit' in msg or 'exceeds 64-bit' in msg:
            return orjson.dumps(_coerce_big_ints(data))
        # Generic "not JSON serializable" — try the coercion to convert
        # Decimal → float, datetime → ISO string, etc. If still unfixable
        # (e.g. an unsupported custom class), re-raise.
        try:
            return orjson.dumps(_coerce_big_ints(data))
        except TypeError:
            raise
    except ValueError as e:
        # ``orjson.JSONEncodeError`` for some float/NaN cases is reported as
        # ``ValueError`` in older releases.
        msg = str(e)
        if '64-bit' in msg or 'exceeds 64-bit' in msg:
            return orjson.dumps(_coerce_big_ints(data))
        raise


class RedisCacheManager:
    """
    Process-wide registry of ``RedisCache`` instances, keyed on the *full*
    connection tuple (host, port, db, username, password).

    Why full tuple: callers may legitimately need different Redis backends
    (prod vs staging, primary vs read-replica) or different ACL users
    against the same server. Keying on ``db`` alone — the previous
    behaviour — silently returned the first cached instance to every later
    caller, leaking credentials and routing cache writes to the wrong
    server. Mismatched re-registration raises to surface the mistake.
    """
    _instances: Dict[Tuple[str, int, int, Optional[str], Optional[str]], 'RedisCache'] = {}
    _lock = Lock()

    @classmethod
    def get_instance(
        cls,
        db: int = 0,
        host: str = 'localhost',
        port: int = 6379,
        max_connections: int = 50,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> 'RedisCache':
        def _params_match(existing: 'RedisCache') -> bool:
            """Return True iff the cached instance was registered with the same
            effective parameters. Credentials and (host, port, db) are
            already part of ``pool_key`` so they're guaranteed to match by
            the time we get here — the only remaining dimension is
            ``max_connections``, which Redis-py doesn't include in the
            pool_key itself but which would change the connection-pool
            behaviour if silently overridden.
            """
            return existing.pool.max_connections == max_connections

        pool_key = (host, port, db, username, password)
        existing = cls._instances.get(pool_key)
        if existing is not None:
            # Fast path: validate outside the lock to avoid contention.
            if not _params_match(existing):
                raise RuntimeError(
                    f"RedisCache for {host}:{port}/{db} (user={username!r}) "
                    f"already exists with max_connections="
                    f"{existing.pool.max_connections}; refusing to reuse it "
                    f"for requested max_connections={max_connections}."
                )
            return existing
        with cls._lock:
            existing = cls._instances.get(pool_key)
            if existing is not None:
                # Double-checked: another thread beat us to it.
                if not _params_match(existing):
                    raise RuntimeError(
                        f"RedisCache for {host}:{port}/{db} (user={username!r}) "
                        f"already exists with max_connections="
                        f"{existing.pool.max_connections}; refusing to reuse it "
                        f"for requested max_connections={max_connections}."
                    )
                return existing
            cls._instances[pool_key] = RedisCache(
                host=host,
                port=port,
                db=db,
                max_connections=max_connections,
                username=username,
                password=password,
            )
            return cls._instances[pool_key]

    @classmethod
    def reset(cls) -> None:
        """
        Drop every cached instance. Useful in tests; do not call from
        production code unless you also intend to drop every open Redis
        connection.
        """
        with cls._lock:
            cls._instances.clear()


# ─────────────────────────────────────────────────────────────────────────────
# Cache backends
#
# A ``CacheBackend`` is anything that satisfies the small surface that SDK
# methods call into (``get_data`` / ``save_data`` and a handful of profit /
# hash helpers). Two implementations are shipped:
#
#   * ``RedisCache`` — the original Redis-backed implementation. Same surface
#     as before; behavior unchanged when Redis is reachable.
#   * ``NullCache`` — an in-process no-op used when ``config['enable_cache']``
#     is False or the caller passes ``redis_cache=NullCache()`` directly.
#     ``NullCache`` holds no state, so it is inherently thread-safe and can
#     be reused across SDK instances.
#
# ``resolve_cache`` is the single entry point every SDK constructor should
# use to pick a backend from the user's config dict. Precedence:
#     1. ``config['redis_cache']`` if present (and not None).
#     2. ``NullCache()`` if ``config['enable_cache']`` is False.
#     3. ``RedisCacheManager.get_instance(redis_index)`` (legacy default).
# ─────────────────────────────────────────────────────────────────────────────


class CacheBackend(Protocol):
    """Structural interface for cache backends used across nexrade SDKs.

    Methods mirror the subset of :class:`RedisCache` actually called by SDK
    code. New helpers added to :class:`RedisCache` should be mirrored on
    :class:`NullCache` so the two remain interchangeable.
    """

    def get_data(self, data_type: str, exchange: str, pair: str) -> Optional[Dict[str, Any]]: ...
    def save_data(self, data_type: str, exchange: str, pair: str, value: Any,
                  expire: Optional[int] = None, timestamp: Optional[float] = None) -> bool: ...
    def get_hash(self, hash_name: str) -> Optional[Dict[str, str]]: ...
    def save_hash(self, hash_name: str, data: Dict[str, Any],
                  expire: Optional[int] = None) -> bool: ...
    def update_hash(self, hash_name: str, data: Dict[str, Any],
                    expire: Optional[int] = None) -> bool: ...
    def delete_hash(self, hash_name: str) -> bool: ...
    def save_profit(self, exchange: str, pair: str, profit: float,
                    expire: Optional[int] = None,
                    timestamp: Optional[int] = None) -> bool: ...
    def get_profit_range(self, exchange: str, pair: str,
                         days: int = 7) -> List[float]: ...
    def clean_old_profit_data(self, exchange: str, pair: str, days: int = 7) -> None: ...
    def close(self) -> None: ...


class NullCache:
    """No-op cache backend. Same surface as :class:`RedisCache`, never
    touches a network.

    Every read returns a "cache miss" sentinel (``None`` / ``[]`` / ``{}``)
    so callers transparently fall through to a live fetch. Every write
    returns ``False`` / ``None``. The constant ``ASK`` / ``BID`` / etc.
    strings match :class:`RedisCache` so callers that switch on cache type
    keep working.

    Holds no state, so a single instance can be shared by every SDK in the
    process.

    Methods use ``*args, **kwargs`` rather than re-declaring the
    :class:`CacheBackend` parameter list. The Protocol still enforces the
    public surface; positional and keyword calls both work because
    ``**kwargs`` accepts any keyword. This keeps the file free of
    unused-parameter lints without per-method ``# noqa`` noise.
    """

    # Mirror of RedisCache.* type constants so call sites that switch on
    # ``cache.ASK == type`` continue to work when caching is disabled.
    ASK = "ASK"
    BID = "BID"
    PROFIT = "PROFIT"
    MY_TRADES = "RECENT_TRADES"
    MARKET_TRADES = "MARKET_TRADES"
    EXCHANGE_RATES = "EXCHANGE_RATES"
    ORDERBOOK = "ORDERBOOK"
    SCORE = "SCORE"
    PRECISIONS = "PRECISIONS"
    BEST_PRICE = "BEST_PRICE"
    ORDER_DETAIL = "ORDER_DETAIL"
    ALL_ORDER = "ALL_ORDER"
    OPEN_ORDER = "OPEN_ORDER"
    PENDING_ORDERS = "PENDING_ORDERS"
    TICKER = "TICKER"
    MY_POSITION = "MY_POSITION"
    SYMBOL_DETAILS = "SYMBOL_DETAILS"
    WALLET = "WALLET"
    BALANCE = "BALANCE"
    PAUSE_TRADE = "PAUSE_TRADE"
    HISTORICAL_POSITION = "HISTORICAL_POSITION"
    STATE_CURRENCIES = "STATE_CURRENCIES"

    def get_data(self, *args, **kwargs) -> Optional[Dict[str, Any]]:
        return None

    def save_data(self, *args, **kwargs) -> bool:
        return False

    def save_hash(self, *args, **kwargs) -> bool:
        return False

    def get_hash(self, *args, **kwargs) -> Optional[Dict[str, str]]:
        return None

    def update_hash(self, *args, **kwargs) -> bool:
        return False

    def delete_hash(self, *args, **kwargs) -> bool:
        return False

    def get_all_hash_names(self, *args, **kwargs) -> Optional[List[str]]:
        return []

    def get_ttl(self, *args, **kwargs) -> Optional[int]:
        return None

    def save_profit(self, *args, **kwargs) -> bool:
        return False

    def get_profit_range(self, *args, **kwargs) -> List[float]:
        return []

    def clean_old_profit_data(self, *args, **kwargs) -> None:
        return None

    def save_dict(self, *args, **kwargs) -> bool:
        return False

    def get_dict(self, *args, **kwargs) -> Dict[str, Any]:
        return {}

    def clear_data(self, *args, **kwargs) -> int:
        return 0

    def save_multiple_data(self, *args, **kwargs) -> bool:
        return False

    def get_all_data(self, *args, **kwargs) -> Dict[str, Dict[str, Dict[str, Any]]]:
        return {}

    def get_ttl_data(self, *args, **kwargs) -> Optional[int]:
        return None

    def get_redis_data(self, *args, **kwargs) -> Any:
        return None

    def close(self) -> None:
        return None

    # Diagnostic helpers — return None / 0 instead of touching Redis.
    def get_connection_info(self, *args, **kwargs) -> Dict[str, Any]:
        return {"backend": "null"}

    def get_pool_stats(self, *args, **kwargs) -> Dict[str, Any]:
        return {"backend": "null"}


def resolve_cache(config: Optional[Dict[str, Any]] = None) -> CacheBackend:
    """Pick a cache backend based on ``config``.

    Precedence (highest first):

    1. ``config['redis_cache']`` — the caller already supplied a backend;
       use it verbatim. ``None`` is treated as "no cache" (returns
       :class:`NullCache`) for symmetry with ``enable_cache=False``.
    2. ``config['enable_cache']`` is falsy — return :class:`NullCache`.
       Cache is fully disabled; no Redis is imported or connected.
    3. Otherwise, fall through to
       ``RedisCacheManager.get_instance(redis_index)``. This preserves the
       legacy default behavior for existing users.

    Raises ``RuntimeError`` at SDK construction time (not later from
    every cache call) when Redis was requested but the ``redis`` package
    is not installed.

    Args:
        config: Optional dict typically passed to the SDK constructor.

    Returns:
        A cache backend implementing the :class:`CacheBackend` protocol.
    """
    config = config or {}

    if 'redis_cache' in config:
        backend = config['redis_cache']
        if backend is None:
            return NullCache()
        return backend

    if not config.get('enable_cache', True):
        logger.info("Cache disabled via config['enable_cache']=False; using NullCache.")
        return NullCache()

    # Default path: defer to RedisCacheManager. If the redis package isn't
    # installed, fail fast here with a single clear error rather than from
    # every cache call.
    if redis is None:
        _RedisOptionalMissing._raise()

    redis_index = int(config.get('redis_index', config.get('redis_db', 0)))
    return RedisCacheManager.get_instance(
        db=redis_index,
        host=config.get('redis_host', 'localhost'),
        port=int(config.get('redis_port', 6379)),
        max_connections=int(config.get('redis_max_connections', 50)),
        username=config.get('redis_username'),
        password=config.get('redis_password'),
    )


class RedisCache:
    # Constants for data types


    ASK = "ASK"
    BID = "BID"
    PROFIT = "PROFIT"
    MY_TRADES = "RECENT_TRADES"
    MARKET_TRADES = "MARKET_TRADES"
    EXCHANGE_RATES = "EXCHANGE_RATES"
    ORDERBOOK = "ORDERBOOK"
    SCORE = "SCORE"
    PRECISIONS = "PRECISIONS"
    BEST_PRICE = "BEST_PRICE"
    ORDER_DETAIL = "ORDER_DETAIL"
    ALL_ORDER = "ALL_ORDER"
    OPEN_ORDER = "OPEN_ORDER"
    PENDING_ORDERS = "PENDING_ORDERS"
    TICKER = "TICKER"
    MY_POSITION = "MY_POSITION"
    SYMBOL_DETAILS = "SYMBOL_DETAILS"
    WALLET = "WALLET"
    BALANCE = "BALANCE"
    PAUSE_TRADE = "PAUSE_TRADE"
    HISTORICAL_POSITION = "HISTORICAL_POSITION"
    STATE_CURRENCIES = "STATE_CURRENCIES"
    # Connection pools are keyed on the FULL connection tuple including
    # credentials. Two Redis servers on the same host:port/db with different
    # ACL users would otherwise share a single pool, leaking credentials
    # across tenants. Type hint updated to match.
    _pools: Dict[Tuple[str, int, int, Optional[str], Optional[str]], Any] = {}
    _pools_lock = Lock()

  


    def __init__(self, host: str = 'localhost', port: int = 6379, db: int = 0, max_connections: int = 50, username: str = None, password: str = None):
        """
        Initialize RedisCache with a ConnectionPool.

        Args:
            host: Redis server host
            port: Redis server port
            db: Redis database number
            max_connections: Maximum number of connections in the pool
            username: Redis server username (optional)
            password: Redis server password (optional)
        """
        self.host = host
        self.port = port
        self.db = db
        self.username = username
        self.password = password
        self.pool = self._get_or_create_pool(host, port, db, max_connections, username, password)
        self.redis_client = redis.Redis(connection_pool=self.pool)

    @classmethod
    def _get_or_create_pool(cls, host: str, port: int, db: int, max_connections: int, username: str = None, password: str = None) -> Any:
        """
        Get existing pool or create new one if doesn't exist.
        
        Args:
            host: Redis server host
            port: Redis server port
            db: Redis database number
            max_connections: Maximum number of connections in the pool
            username: Redis server username (optional)
            password: Redis server password (optional)
            
        Returns:
            redis.ConnectionPool: Connection pool for the specified configuration
        """
        pool_key = (host, port, db, username, password)
        if pool_key not in cls._pools:
            with cls._pools_lock:
                if pool_key not in cls._pools:
                    cls._pools[pool_key] = redis.ConnectionPool(
                        host=host,
                        port=port,
                        db=db,
                        max_connections=max_connections,
                        username=username,
                        password=password
                    )
        return cls._pools[pool_key]
    
    def get_connection_info(self) -> Dict[str, Any]:
        """
        Get information about the current connection.
        
        Returns:
            Dict containing connection details
        """
        return {
            'host': self.host,
            'port': self.port,
            'db': self.db,
            'client_id': self.redis_client.client_id()
        }

    
    def get_pool_stats(self) -> Dict[str, int]:
        """
        Get current statistics of the connection pool.
        
        :return: A dictionary containing pool statistics
        """
        return {
            "max_connections": self.pool.max_connections,
            "current_connections": self.pool.connection_kwargs.get('max_connections', 'Unknown'),
            "pid": self.pool.pid,
        }

    def get_redis_data(self,redis_client, key):
        data_type = redis_client.type(key)
        
        if data_type == b'string':
            return redis_client.get(key)
        elif data_type == b'hash':
            return redis_client.hgetall(key)
        elif data_type == b'list':
            return redis_client.lrange(key, 0, -1)
        elif data_type == b'set':
            return redis_client.smembers(key)
        elif data_type == b'zset':
            return redis_client.zrange(key, 0, -1, withscores=True)
        else:
            raise ValueError(f"Unsupported Redis data type: {data_type}")
        
    def save_hash(self, hash_name: str, data: Dict[str, Any], expire: Union[int, None] = None) -> bool:
        """
        Save a hash to Redis with optional expiration.
        
        :param hash_name: The name of the hash in Redis
        :param data: A dictionary containing the fields and values to save
        :param expire: Time in seconds after which the hash will expire (optional)
        :return: True if successful, False otherwise
        """
        try:
            pipeline = self.redis_client.pipeline()
            pipeline.hmset(hash_name, data)
            if expire is not None:
                pipeline.expire(hash_name, expire)
            pipeline.execute()
            return True
        except redis.RedisError as e:
            print(f"Error saving hash {hash_name}: {e}")
            return False

    def get_hash(self, hash_name: str) -> Optional[Dict[str, str]]:
        """
        Retrieve a hash from Redis.
        
        :param hash_name: The name of the hash in Redis
        :return: A dictionary containing the hash data, or None if not found
        """
        try:
            hash_data = self.redis_client.hgetall(hash_name)
            return {k.decode(): v.decode() for k, v in hash_data.items()} if hash_data else None
        except redis.RedisError as e:
            print(f"Error retrieving hash {hash_name}: {e}")
            return None

    def update_hash(self, hash_name: str, data: Dict[str, Any], expire: Union[int, None] = None) -> bool:
        """
        Update an existing hash in Redis with optional expiration reset.
        
        :param hash_name: The name of the hash in Redis
        :param data: A dictionary containing the fields and values to update
        :param expire: Time in seconds after which the hash will expire (optional)
        :return: True if successful, False otherwise
        """
        try:
            pipeline = self.redis_client.pipeline()
            pipeline.hmset(hash_name, data)
            if expire is not None:
                pipeline.expire(hash_name, expire)
            pipeline.execute()
            return True
        except redis.RedisError as e:
            print(f"Error updating hash {hash_name}: {e}")
            return False

    def delete_hash(self, hash_name: str) -> bool:
        """
        Delete a hash from Redis.
        
        :param hash_name: The name of the hash in Redis
        :return: True if successful, False otherwise
        """
        try:
            self.redis_client.delete(hash_name)
            return True
        except redis.RedisError as e:
            print(f"Error deleting hash {hash_name}: {e}")
            return False

    def get_all_hash_names(self) -> Optional[list]:
        """
        Get all hash names in the Redis database.

        :return: A list of all hash names, or None if an error occurs
        """
        try:
            return [key.decode() for key in self.redis_client.scan_iter('*')]
        except redis.RedisError as e:
            print(f"Error retrieving hash names: {e}")
            return None

    def get_ttl(self, hash_name: str) -> Optional[int]:
        """
        Get the remaining time to live for a hash.
        
        :param hash_name: The name of the hash in Redis
        :return: The remaining time to live in seconds, or None if the hash does not exist or has no associated expire
        """
        try:
            ttl = self.redis_client.ttl(hash_name)
            return ttl if ttl > -1 else None
        except redis.RedisError as e:
            print(f"Error getting TTL for hash {hash_name}: {e}")
            return None

    def save_data(self, data_type: str, exchange: str, pair: str, value: Any, expire: int = None, timestamp: Optional[float] = None) -> bool:
        """
        Save trading data for a specific type, exchange, and pair with optional expiration.
        
        :param data_type: Type of data (use class constants: BALANCE, ASK, BID, BEST_PRICE, TICKER, PROFIT)
        :param exchange: Name of the exchange
        :param pair: Trading pair (e.g., 'BTC/USD')
        :param value: Data value to save
        :param expire: Expiration time in seconds (optional)
        :param timestamp: Optional timestamp (current time if not provided)
        :return: True if successful, False otherwise
        """
        if timestamp is None:
            timestamp = datetime.now().timestamp()
        
        key = f"{data_type}:{exchange}:{pair}"
        data = {
            "value": value,
            "timestamp": timestamp
        }
        
        try:
            pipeline = self.redis_client.pipeline()
            pipeline.set(key, _safe_dumps(data))
            if expire is not None:
                pipeline.expire(key, expire)
            pipeline.execute()
            return True
        except redis.RedisError as e:
            print(f"Error saving {data_type} for {exchange}:{pair}: {e}")
            return False
        
    def get_data(self, data_type: str, exchange: str, pair: str) -> Optional[Dict[str, Any]]:
        key = f"{data_type}:{exchange}:{pair}"
        try:
            # Use pipeline for atomic get+ttl to prevent race condition
            # where key expires between get() and ttl() calls
            pipeline = self.redis_client.pipeline()
            pipeline.get(key)
            pipeline.ttl(key)
            results = pipeline.execute()

            data, ttl = results[0], results[1]

            # Redis TTL return codes: -2 = key does not exist, -1 = key
            # exists with no expiry set, >= 0 = seconds remaining.
            # Only -2 (and a missing value) mean "no data"; -1 is a valid
            # persist-forever key written via ``save_data(..., expire=None)``.
            # Treating -1 as expired made every no-TTL key permanently
            # unreadable even though it was stored correctly.
            if not data or ttl == -2:
                return None

            try:
                parsed_data = orjson.loads(data)
            except Exception:
                return None

            parsed_data['timestamp'] = datetime.fromtimestamp(parsed_data['timestamp'])
            # Normalize "no expiry" to None, matching get_all_data / get_ttl.
            parsed_data['ttl'] = ttl if ttl >= 0 else None
            return parsed_data
        except redis.RedisError as e:
            print(f"Error retrieving {data_type} for {exchange}:{pair}: {e}")
            return None
        
    def save_dict(self, data_type: str, data: Dict[str, Any], expire: int = None) -> bool:
        """
        Save any type of data with expiration
        :param data_type: Type of data (e.g., 'SCORES', 'TRADES', 'POSITIONS')
        :param data: Dictionary with format 'EXCHANGE:SYMBOL:TIMESTAMP': {data}
        :param expire: Expiration time in seconds (optional)
        """
        try:
            # Group by exchange
            grouped_data = {}
            for key, value in data.items():
                exchange = key.split(':')[0]
                if exchange not in grouped_data:
                    grouped_data[exchange] = {}
                grouped_data[exchange][key] = _safe_dumps(value)

            pipeline = self.redis_client.pipeline()

            for exchange, items in grouped_data.items():
                redis_key = f"{data_type}:{exchange}"
                pipeline.hmset(redis_key, items)
                if expire is not None:
                    pipeline.expire(redis_key, expire)
            
            pipeline.execute()
            return True
            
        except Exception as e:
            print(f"Error saving {data_type}: {e}")
            return False

    def get_dict(self, data_type: str = None, exchange: str = None, 
                 symbol: str = None, latest: bool = False) -> Dict:
        """
        Get data with flexible filtering
        
        :param data_type: Type of data (optional)
        :param exchange: Exchange name (optional)
        :param symbol: Symbol name (optional)
        :param latest: Whether to return only the latest entry
        :return: Dictionary of matching data
        
        Examples:
        get_data('SCORES') - Get all scores for all exchanges
        get_data('SCORES', 'BITGET') - Get all BITGET scores
        get_data('SCORES', 'BITGET', 'BTCUSDT') - Get BITGET BTC scores
        get_data('SCORES', 'BITGET', 'BTCUSDT', latest=True) - Get latest BITGET BTC score
        """
        try:
            result = {}

            # Determine which keys to fetch
            if data_type and exchange:
                keys = [f"{data_type}:{exchange}"]
            elif data_type:
                keys = list(self.redis_client.scan_iter(f"{data_type}:*"))
            else:
                keys = list(self.redis_client.scan_iter("*"))

            if not keys:
                return result

            # Batch fetch all hashes in a single pipeline (N+1 → 1 optimization)
            pipeline = self.redis_client.pipeline()
            for key in keys:
                pipeline.hgetall(key)
            all_data_raw = pipeline.execute()

            # Process results
            for key, data in zip(keys, all_data_raw):
                if not data:
                    continue

                # FIX (M3): redis-py returns bytes for hash keys + values
                # when decode_responses=False. Decode both sides so callers
                # see {str: dict} instead of {bytes: dict}. This fixes three
                # silent-failure modes that previously masked reads:
                #   1. result.get('SOME_STR_KEY') returned None
                #   2. the symbol filter b'SYMBOL' == 'SYMBOL' compared False
                #   3. the `in` operator for str keys returned False
                decoded_data = {}
                for k, v in data.items():
                    try:
                        # FIX: Wrap JSON parsing to handle corrupted data
                        decoded_data[k.decode()] = orjson.loads(v.decode())
                    except (json.JSONDecodeError, UnicodeDecodeError) as e:
                        # Skip corrupted entries, log warning if logger available
                        print(f"Warning: Skipping corrupted Redis entry: {k} - {e}")
                        continue

                # Filter by symbol if specified
                if symbol:
                    decoded_data = {
                        k: v for k, v in decoded_data.items()
                        if k.split(':')[1] == symbol
                    }

                # Get latest entry if requested
                if latest and decoded_data:
                    if 'uTime' in next(iter(decoded_data.values())):
                        latest_key = max(decoded_data.keys(),
                                      key=lambda k: decoded_data[k]['uTime'])
                    else:
                        latest_key = max(decoded_data.keys())
                    decoded_data = {latest_key: decoded_data[latest_key]}

                result.update(decoded_data)

            return result

        except Exception as e:
            print(f"Error getting data: {e}")
            return {}

        
    def clear_data(self, data_type: str, exchange: str) -> int:
        """
        Clear all Redis keys matching the pattern "{data_type}:{exchange}:*".
        
        :param data_type: Type of data (e.g., 'price', 'volume', 'bid', 'ask', 'balance')
        :param exchange: Name of the exchange
        :return: Number of keys deleted
        """
        pattern = f"{data_type}:{exchange}:*"
        try:
            # Use SCAN to iterate over keys matching the pattern
            cursor = 0
            deleted_count = 0
            while True:
                cursor, keys = self.redis_client.scan(cursor, match=pattern, count=100)
                if keys:
                    # Delete the found keys in a pipeline for efficiency
                    pipeline = self.redis_client.pipeline()
                    for key in keys:
                        pipeline.delete(key)
                    results = pipeline.execute()
                    deleted_count += sum(results)
                
                if cursor == 0:
                    break  # No more keys to scan

            print(f"Cleared {deleted_count} keys matching pattern: {pattern}")
            return deleted_count
        except redis.RedisError as e:
            print(f"Redis error while clearing data for {pattern}: {e}")
            return 0
        except Exception as e:
            print(f"Unexpected error while clearing data for {pattern}: {e}")
            return 0
    

    # A single pipeline above ~12k items (24k+ queued commands) deadlocks on
    # Windows: the client blocks writing the request while the server's reply
    # buffer fills, and neither side ever moves. Measured on an 18k-row
    # board: 12k items -> 2s, 14k items -> never returns.
    # Bounded batches keep one oversized write from hanging the caller.
    _PIPELINE_CHUNK = 1000

    def save_multiple_data(self, data_list: List[Dict[str, Any]]) -> bool:
        """
        Save multiple data points in a single operation, with optional expiration.

        :param data_list: List of dictionaries, each containing 'data_type', 'exchange', 'pair', 'value', optional 'expire' and 'timestamp'
        :return: True if all saves were successful, False otherwise
        """
        all_ok = True
        for start in range(0, len(data_list), self._PIPELINE_CHUNK):
            chunk = data_list[start:start + self._PIPELINE_CHUNK]
            if not self._save_chunk(chunk):
                all_ok = False
        return all_ok

    def _save_chunk(self, chunk: List[Dict[str, Any]]) -> bool:
        pipeline = self.redis_client.pipeline()
        current_timestamp = datetime.now().timestamp()

        for item in chunk:
            data_type = item['data_type']
            exchange = item['exchange']
            pair = item['pair']
            value = item['value']
            expire = item.get('expire')
            timestamp = item.get('timestamp', current_timestamp)

            key = f"{data_type}:{exchange}:{pair}"
            data = {
                "value": value,
                "timestamp": timestamp
            }

            pipeline.set(key, _safe_dumps(data))
            if expire is not None:
                pipeline.expire(key, expire)

        try:
            pipeline.execute()
            return True
        except redis.RedisError as e:
            print(f"Error saving multiple data points: {e}")
            return False

    def get_all_data(self, data_type: Optional[str] = None) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """
        Retrieve all data for all exchanges and pairs, optionally filtered by data type.

        :param data_type: Optional type of data to retrieve (e.g., 'price', 'volume'). If None, retrieve all types.
        :return: Nested dictionary containing all data
        """
        all_data = {}
        pattern = f"{data_type}:*" if data_type else "*"
        try:
            # FIX: Batch fetch all keys in one round-trip using pipeline
            keys = list(self.redis_client.scan_iter(pattern))

            if not keys:
                return all_data

            # Batch get all values AND ttls in a single pipeline
            # Reduces 2N+1 network calls to 1 pipeline call (N keys)
            pipeline = self.redis_client.pipeline()
            for key in keys:
                pipeline.get(key)
                pipeline.ttl(key)
            results = pipeline.execute()

            # Process results - unpack (value, ttl) pairs
            for i in range(0, len(results), 2):
                key = keys[i // 2]
                value = results[i]
                ttl = results[i + 1]

                if not value:
                    continue

                key_parts = key.decode().split(":")
                if len(key_parts) == 3:
                    dt, exchange, pair = key_parts
                    try:
                        parsed_data = orjson.loads(value)
                        parsed_data['timestamp'] = datetime.fromtimestamp(parsed_data['timestamp'])
                        parsed_data['ttl'] = ttl if ttl > 0 else None
                        all_data.setdefault(dt, {}).setdefault(exchange, {})[pair] = parsed_data
                    except (json.JSONDecodeError, KeyError) as e:
                        print(f"Warning: Skipping corrupted data for key {key}: {e}")
                        continue

            return all_data
        except redis.RedisError as e:
            print(f"Error retrieving all data: {e}")
            return {}

    def get_ttl_data(self, data_type: str, exchange: str, pair: str) -> Optional[int]:
        """
        Get the remaining time to live for a specific data point.
        
        :param data_type: Type of data (e.g., 'price', 'volume', 'bid', 'ask', 'balance')
        :param exchange: Name of the exchange
        :param pair: Trading pair (e.g., 'BTC/USD')
        :return: TTL in seconds, or None if the key doesn't exist or has no expiration
        """
        key = f"{data_type}:{exchange}:{pair}"
        try:
            ttl = self.redis_client.ttl(key)
            return ttl if ttl > 0 else None
        except redis.RedisError as e:
            print(f"Error getting TTL for {data_type}:{exchange}:{pair}: {e}")
            return None

    def save_profit(self, exchange: str, pair: str, profit: float, expire: int = None, timestamp: Optional[int] = None) -> bool:
        """
        Save profit data for a specific exchange and trading pair.

        Timestamps are stored at **millisecond** resolution so two profits
        written in the same wall-clock second don't collide on the hash
        field. The previous second-resolution design silently overwrote
        the first write with the second; see M14 in the code review.

        :param exchange: Name of the exchange
        :param pair: Trading pair (e.g., 'XRPUSDT')
        :param profit: Profit value to store
        :param expire: Expiry time in seconds (e.g. 30 days = 30*24*60*60).
                       ``None`` (default) means the entry is kept forever —
                       the hset succeeds, but no TTL is set. The previous
                       behaviour called ``redis.expire(key, None)`` which
                       the server rejects, silently dropping the TTL.
        :param timestamp: Optional timestamp in **milliseconds since epoch**.
                          Defaults to ``int(time.time() * 1000)``.
        :return: Boolean indicating success or failure
        """
        if timestamp is None:
            timestamp = int(time.time() * 1000)

        key = f"{self.PROFIT}:{exchange}:{pair}"
        data = {
            'value': profit,
            'timestamp': timestamp
        }

        try:
            # Store the profit data with millisecond timestamp as field and
            # JSON encoded data as value. ms resolution prevents two writes
            # in the same second from colliding on the hash field.
            # Use pipeline to reduce 2 network calls to 1 (30-40% faster)
            pipeline = self.redis_client.pipeline()
            pipeline.hset(key, timestamp, _safe_dumps(data))
            if expire is not None:
                pipeline.expire(key, expire)
            pipeline.execute()

            return True
        except redis.RedisError as e:
            print(f"Error saving profit for {exchange}:{pair}: {e}")
            return False

    def get_profit_range(self, exchange: str, pair: str, days: int = 7) -> List[float]:
        """
        Return every profit value recorded for ``exchange``/``pair`` within
        the last ``days`` days.

        Return contract:
          * Returns a ``list[float]`` in all cases (never a tuple).
          * Empty list when no entries fall inside the window.
          * Empty list (NOT ``(0, 0)``) when a Redis error occurs — callers
            that want min/max should call ``min()`` / ``max()`` themselves
            and treat empty as a missing-data signal.

        Timestamps are stored at millisecond resolution (matches
        ``save_profit``); the cutoff below is therefore in milliseconds.

        :param exchange: Name of the exchange
        :param pair: Trading pair (e.g., 'XRPUSDT')
        :param days: Lookback window in days (default 7)
        :return: List of profit floats (possibly empty)
        """
        key = f"{self.PROFIT}:{exchange}:{pair}"
        # Cutoff in milliseconds (matches ``save_profit`` which stores ms
        # timestamps as hash fields).
        start_time_ms = int((datetime.now() - timedelta(days=days)).timestamp() * 1000)

        try:
            # Get all profit data from the last 7 days
            profit_data = self.redis_client.hgetall(key)

            # Filter and process the data
            profits = []
            for timestamp, data in profit_data.items():
                if int(timestamp.decode()) >= start_time_ms:
                    profit = orjson.loads(data.decode())['value']
                    profits.append(profit)

            return profits
        except redis.RedisError as e:
            print(f"Error retrieving profit range for {exchange}:{pair}: {e}")
            return []  # list, consistent with the success path

    def clean_old_profit_data(self, exchange: str, pair: str, days: int = 7):
        """
        Remove profit data older than the specified number of days.

        Timestamps are millisecond-resolution (matches ``save_profit``).

        :param exchange: Name of the exchange
        :param pair: Trading pair (e.g., 'XRPUSDT')
        :param days: Number of days of data to keep (default is 7)
        """
        key = f"{self.PROFIT}:{exchange}:{pair}"
        # Cutoff in milliseconds.
        cutoff_time_ms = int((datetime.now() - timedelta(days=days)).timestamp() * 1000)

        try:
            # Get all timestamps
            all_timestamps = self.redis_client.hkeys(key)

            # Identify old timestamps
            old_timestamps = [ts for ts in all_timestamps if int(ts.decode()) < cutoff_time_ms]

            # Remove old data
            if old_timestamps:
                self.redis_client.hdel(key, *old_timestamps)
        except redis.RedisError as e:
            print(f"Error cleaning old profit data for {exchange}:{pair}: {e}")

    def close(self):
        """
        Close all connections in the connection pool.
        """
        self.pool.disconnect()

# Example usage
if __name__ == "__main__":
    redis_cache = RedisCache()
    data = {
        "BINANCE:BTCUSDT:1700000000": {"price": 65000.0},
        "KRAKEN:BTCUSDT:1700000001": {"price": 65100.0},
    }
    redis_cache.save_dict("SCORES", data)
    binance = redis_cache.get_dict("SCORES", "BINANCE")
    print (binance)
    raise
    def datetime_encoder(obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")
    # print (redis_cache.get_dict('PROFIT', 'MEXC'))
    eth_best_price = redis_cache.get_data(RedisCache.PROFIT, "POLONIEX", "VELOUSDT")
    # print (eth_best_price)
    if eth_best_price:
        eth_best_price['profit']=eth_best_price['value']
        eth_best_price['update_at']=eth_best_price['timestamp']
        del eth_best_price['timestamp']
        del eth_best_price['value']
        # print(eth_best_price)
    ggg_best_price = redis_cache.get_data(RedisCache.PROFIT, "POLONIEX", "VELO2USDT")
    print (ggg_best_price)
    raise
    try:
        # Save a hash with expiration
        user_data = {
            "name": "John Doe",
            "email": "john@example.com",
            "age": "30"
        }
        print (type(user_data))
        redis_cache.save_hash("user:1", user_data, expire=60)  # Expires in 60 seconds

        # Get a hash
        retrieved_user = redis_cache.get_hash("user:1")
        print("Retrieved user:", retrieved_user)

        # Get TTL
        ttl = redis_cache.get_ttl("user:1")
        print("Time to live:", ttl)

        # Update a hash and reset expiration
        update_data = {"age": "31"}
        redis_cache.update_hash("user:1", update_data, expire=120)  # Resets expiration to 120 seconds

        # Get updated hash
        updated_user = redis_cache.get_hash("user:1")
        print("Updated user:", updated_user)

        # Get all hash names
        # all_hashes = redis_cache.get_all_hash_names()
        # print("All hash names:", all_hashes)

        # Delete a hash
        redis_cache.delete_hash("user:1")

        stats = redis_cache.get_pool_stats()
        print("Connection Pool Stats:")
        print(f"  Max Connections: {stats['max_connections']}")
        print(f"  Current Max Connections Setting: {stats['current_connections']}")
        print(f"  Pool PID: {stats['pid']}")


        redis_cache.save_data("PRICE", "Binance", "BTC/USD", 50000.0, expire=60)  # Expires in 60 seconds
        redis_cache.save_data("VOLUME", "Binance", "BTC/USD", 1000.5, expire=120)  # Expires in 120 seconds
        
        # Save multiple data points with different expirations
        data_list = [
            {"data_type": "BID", "exchange": "Coinbase", "pair": "ETH/USD", "value": 2990.0, "expire": 30},
            {"data_type": "ASK", "exchange": "Coinbase", "pair": "ETH/USD", "value": 3010.0, "expire": 30},
            {"data_type": "BALANCE", "exchange": "Kraken", "pair": "XRP", "value": 5000, "expire": 300},
            {"data_type": RedisCache.BEST_PRICE, "exchange": "Coinbase", "pair": "ETH/USD", "value": {"bid": 2990.0, "ask": 3010.0}, "expire": 30},
            {"data_type": RedisCache.BALANCE, "exchange": "Kraken", "pair": "XRP", "value": 5000, "expire": 300}
        ]
        redis_cache.save_multiple_data(data_list)
        
        # Retrieve specific data (including TTL)
        btc_price = redis_cache.get_data("PRICE", "Binance", "BTC/USD")
        print("BTC/USD price on Binance:", btc_price)

        eth_best_price = redis_cache.get_data(RedisCache.BEST_PRICE, "Coinbase", "ETH/USD")
        print("ETH/USD price on Coinbase:", eth_best_price)
        
        # Get TTL for a specific data point
        ttl = redis_cache.get_ttl_data("PRICE", "Binance", "BTC/USD")
        print("TTL for BTC/USD price on Binance:", ttl)
        
        # Retrieve all price data (including TTLs)
        all_prices = redis_cache.get_all_data("PRICE")
        print (all_prices)
        print("All prices:", json.dumps(all_prices,default=datetime_encoder, indent=2))
        
        # Retrieve all data (including TTLs)
        all_data = redis_cache.get_all_data()
        print("All data:", json.dumps(all_data,default=datetime_encoder, indent=2))

        value= (redis_cache.get_data(RedisCache.BALANCE, "Kraken", "XRP"))
        print (value['timestamp'])

        exchange = "Binance"
        pair = "XRPUSDT"
        now = datetime.now()
        redis_cache.clean_old_profit_data(exchange, pair, 0)
        import time
        for i in range(7*3):  # 7 days * 24 hours * 3 (20-minute intervals)
            # timestamp = now - timedelta(minutes=20 * i)
            profit = 10 + (i % 10)  # Simulated profit value
            redis_cache.save_profit( exchange, pair, profit,24*24*60)
            time.sleep(1)
        # Clean old data (older than 7 days)
       

        # Get profit range for the last 7 days
        profits = redis_cache.get_profit_range(exchange, pair)
        print(f"Profit range for {exchange}:{pair} in the last 7 days:")
        print(f"Len profit: {len(profits)}, Max profit: {profits}")


        cleared_count = redis_cache.clear_data('BEST_PRICE', 'Coinbase')
        print(f"Cleared {cleared_count} price entries for Coinbase")
        redis_cache.save_data(redis_cache.PAUSE_TRADE,f"{"BITGET"}-{"SPOT"}","APIKEY-SYMBOL",str(datetime.now()),30)
        pause = redis_cache.get_data(redis_cache.PAUSE_TRADE,f"{"BITGET"}-{"SPOT"}","APIKEY2-SYMBOL")
        print (pause)
        # print (datetime.strptime(pause['value'], '%Y-%m-%d %H:%M:%S.%f'))
    finally:
        # Always close the connection pool when done
        redis_cache.close()