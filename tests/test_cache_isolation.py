"""
Test suite for cache isolation across multiple accounts.

Tests verify that cache keys are properly scoped per account to prevent
data leakage between different API credentials.
"""

import pytest
import hashlib
from unittest.mock import Mock, MagicMock, patch
import sys
from pathlib import Path

# Add project root to path
root_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root_dir))

import nexrade
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager


class TestCacheIsolation:
    """Test that different accounts have isolated cache entries."""

    @pytest.fixture(autouse=True)
    def setup(self):
        """Setup test environment before each test."""
        # Reset Redis cache manager singleton
        RedisCacheManager.reset()
        yield
        # Cleanup after test
        RedisCacheManager.reset()

    def test_different_accounts_different_cache_keys(self):
        """Test that different API keys generate different cache keys."""
        # Create two SDK instances with different API keys
        config1 = {'api_key': 'user1_key_abc123', 'secret': 'user1_secret'}
        config2 = {'api_key': 'user2_key_xyz789', 'secret': 'user2_secret'}

        sdk1 = nexrade.BinanceSpot(config1)
        sdk2 = nexrade.BinanceSpot(config2)

        # Generate cache keys for same token
        key1 = sdk1._user_key('USDT')
        key2 = sdk2._user_key('USDT')

        # Keys should be different
        assert key1 != key2, f"Cache keys should be different: {key1} vs {key2}"

        # Both should contain the token
        assert 'USDT' in key1
        assert 'USDT' in key2

        # Neither should contain the raw API key
        assert 'user1_key_abc123' not in key1
        assert 'user2_key_xyz789' not in key2

    def test_cache_key_format(self):
        """Test that cache keys follow the expected format."""
        config = {'api_key': 'test_key_123', 'secret': 'test_secret'}
        sdk = nexrade.BinanceSpot(config)

        cache_key = sdk._user_key('BTCUSDT')

        # Should be in format: hash:token
        assert ':' in cache_key
        parts = cache_key.split(':')
        assert len(parts) == 2

        # First part should be 16-char hash
        assert len(parts[0]) == 16
        assert all(c in '0123456789abcdef' for c in parts[0])

        # Second part should be the token
        assert parts[1] == 'BTCUSDT'

    def test_cache_key_consistency(self):
        """Test that same API key always generates same cache key."""
        config = {'api_key': 'consistent_key', 'secret': 'secret'}

        sdk1 = nexrade.BinanceSpot(config)
        sdk2 = nexrade.BinanceSpot(config)

        key1 = sdk1._user_key('USDT')
        key2 = sdk2._user_key('USDT')

        # Same API key should generate same cache key
        assert key1 == key2

    @patch('nexrade.api.binance.BinanceSpotApi.get_account_info')
    @patch('nexrade.utils.redis_cache.RedisCache.get_data')
    @patch('nexrade.utils.redis_cache.RedisCache.save_data')
    def test_balance_cache_isolation(self, mock_save, mock_get, mock_api):
        """Test that balance cache is isolated per account."""
        # Setup mock API responses
        mock_api.side_effect = [
            # User 1 response
            {'balances': [{'asset': 'USDT', 'free': '1000.0', 'locked': '0.0'}]},
            # User 2 response
            {'balances': [{'asset': 'USDT', 'free': '5000.0', 'locked': '0.0'}]}
        ]

        # Mock cache returns None (cache miss)
        mock_get.return_value = None

        # Create two accounts
        config1 = {'api_key': 'user1_api_key', 'secret': 'user1_secret'}
        config2 = {'api_key': 'user2_api_key', 'secret': 'user2_secret'}

        sdk1 = nexrade.BinanceSpot(config1)
        sdk2 = nexrade.BinanceSpot(config2)

        # Get balance for both accounts
        bal1 = sdk1.get_balance('USDT', delay=0)
        bal2 = sdk2.get_balance('USDT', delay=0)

        # get_balance() writes two cache entries per call: a WALLET snapshot
        # (raw account info) and a BALANCE entry (parsed per-token balance).
        # Isolation is defined on the BALANCE entries — same token, different
        # accounts must map to different cache keys. Filter to those calls so
        # the count and key comparison aren't thrown off by the WALLET writes.
        balance_saves = [
            call[0] for call in mock_save.call_args_list
            if call[0][0] == 'BALANCE'
        ]

        # One BALANCE write per account
        assert len(balance_saves) == 2, \
            f"expected 2 BALANCE saves (one per account), got {len(balance_saves)}"

        # Third argument is the user-scoped cache key (pair parameter)
        cache_key1 = balance_saves[0][2]
        cache_key2 = balance_saves[1][2]

        # Cache keys should be different across accounts
        assert cache_key1 != cache_key2, \
            f"Cache keys should be isolated: {cache_key1} vs {cache_key2}"

        # Cache keys should not be just the token
        assert cache_key1 != 'USDT'
        assert cache_key2 != 'USDT'


class TestMultipleExchangeIsolation:
    """Test cache isolation across multiple exchange SDKs."""

    @pytest.fixture(autouse=True)
    def setup(self):
        """Setup test environment."""
        RedisCacheManager.reset()
        yield
        RedisCacheManager.reset()

    @pytest.mark.parametrize('exchange_class,exchange_name', [
        (nexrade.BinanceSpot, 'binance'),
        (nexrade.BybitSpot, 'bybit'),
        (nexrade.GateSpot, 'gate'),
        (nexrade.OkxSpot, 'okx'),
        (nexrade.MexcSpot, 'mexc'),
    ])
    def test_exchange_cache_isolation(self, exchange_class, exchange_name):
        """Test cache isolation for each exchange SDK."""
        config1 = {'api_key': f'{exchange_name}_key1', 'secret': 'secret1'}
        config2 = {'api_key': f'{exchange_name}_key2', 'secret': 'secret2'}

        sdk1 = exchange_class(config1)
        sdk2 = exchange_class(config2)

        key1 = sdk1._user_key('USDT')
        key2 = sdk2._user_key('USDT')

        assert key1 != key2, \
            f"{exchange_name}: Different accounts should have different cache keys"

        # Verify format
        assert ':USDT' in key1
        assert ':USDT' in key2


class TestCacheKeyVulnerability:
    """Test that the vulnerability has been fixed."""

    @pytest.fixture(autouse=True)
    def setup(self):
        """Setup test environment."""
        RedisCacheManager.reset()
        yield
        RedisCacheManager.reset()

    def test_no_token_only_cache_keys(self):
        """Test that cache keys are not just the token (vulnerable pattern)."""
        exchanges_to_test = [
            nexrade.BinanceSpot,
            nexrade.BybitSpot,
            nexrade.GateSpot,
            nexrade.BitgetSpot,
            nexrade.MexcSpot,
            nexrade.OkxSpot,
            nexrade.HtxSpot,
            nexrade.KucoinSpot,
        ]

        for exchange_class in exchanges_to_test:
            config = {'api_key': 'test_key', 'secret': 'test_secret'}
            sdk = exchange_class(config)

            # Get cache key
            cache_key = sdk._user_key('USDT')

            # CRITICAL: Cache key should NOT be just "USDT"
            assert cache_key != 'USDT', \
                f"{exchange_class.__name__} is using vulnerable cache key pattern!"

            assert cache_key != 'f"{token}"', \
                f"{exchange_class.__name__} has literal f-string in cache key!"

    def test_cache_key_includes_account_hash(self):
        """Test that cache keys include account-specific hash."""
        config = {'api_key': 'specific_test_key', 'secret': 'secret'}
        sdk = nexrade.BinanceSpot(config)

        cache_key = sdk._user_key('BTCUSDT')

        # Manually compute what the hash should be
        expected_hash = hashlib.sha256('specific_test_key'.encode()).hexdigest()[:16]

        # Cache key should start with this hash
        assert cache_key.startswith(expected_hash), \
            f"Cache key should start with account hash: {cache_key}"


class TestRedisCacheKeyGeneration:
    """Test Redis cache key generation at a lower level."""

    def test_redis_cache_full_key_format(self):
        """Test the full Redis key format including all components."""
        config = {'api_key': 'test_api_key_123', 'secret': 'secret'}
        sdk = nexrade.BinanceSpot(config)

        # Components of the full Redis key:
        # 1. Data type (e.g., "BALANCE")
        # 2. Exchange-market combo (e.g., "BINANCE-SPOT")
        # 3. User-scoped token (e.g., "a3f2d1e4:USDT")

        data_type = 'BALANCE'
        cache_key = sdk._cache_key()  # "BINANCE-SPOT"
        user_token = sdk._user_key('USDT')  # "hash:USDT"

        # Full Redis key would be: BALANCE:BINANCE-SPOT:hash:USDT
        full_key = f"{data_type}:{cache_key}:{user_token}"

        # Verify structure
        parts = full_key.split(':')
        assert len(parts) == 4, f"Redis key should have 4 parts: {full_key}"
        assert parts[0] == 'BALANCE'
        assert 'SPOT' in parts[1]
        assert len(parts[2]) == 16  # Hash portion
        assert parts[3] == 'USDT'

    def test_same_token_different_accounts_different_keys(self):
        """Test that same token for different accounts generates different Redis keys."""
        config1 = {'api_key': 'account_a', 'secret': 'secret_a'}
        config2 = {'api_key': 'account_b', 'secret': 'secret_b'}

        sdk1 = nexrade.BinanceSpot(config1)
        sdk2 = nexrade.BinanceSpot(config2)

        # Both checking USDT balance
        token = 'USDT'

        key1 = f"BALANCE:{sdk1._cache_key()}:{sdk1._user_key(token)}"
        key2 = f"BALANCE:{sdk2._cache_key()}:{sdk2._user_key(token)}"

        # Keys must be different
        assert key1 != key2, \
            f"Same token for different accounts must generate different Redis keys!\n" \
            f"Account A: {key1}\n" \
            f"Account B: {key2}"


class TestSecurityProperties:
    """Test security properties of the cache key system."""

    def test_api_key_not_in_cache_key(self):
        """Test that raw API key never appears in cache keys."""
        sensitive_api_key = 'my_secret_api_key_abc123'
        config = {'api_key': sensitive_api_key, 'secret': 'secret'}

        sdk = nexrade.BinanceSpot(config)
        cache_key = sdk._user_key('BTCUSDT')

        # API key should NOT be in the cache key
        assert sensitive_api_key not in cache_key, \
            "SECURITY: Raw API key found in cache key!"

    def test_cache_key_is_deterministic(self):
        """Test that cache keys are deterministic (same input = same output)."""
        api_key = 'deterministic_test_key'
        config = {'api_key': api_key, 'secret': 'secret'}

        # Create multiple instances
        sdk1 = nexrade.BinanceSpot(config)
        sdk2 = nexrade.BinanceSpot(config)
        sdk3 = nexrade.BinanceSpot(config)

        # All should generate the same cache key
        key1 = sdk1._user_key('USDT')
        key2 = sdk2._user_key('USDT')
        key3 = sdk3._user_key('USDT')

        assert key1 == key2 == key3, \
            "Cache keys should be deterministic for same API key"

    def test_collision_resistance(self):
        """Test that different API keys produce different hashes (collision resistance)."""
        keys = [
            'user1_key',
            'user2_key',
            'user3_key',
            'similar_key_1',
            'similar_key_2',
        ]

        cache_keys = []
        for api_key in keys:
            config = {'api_key': api_key, 'secret': 'secret'}
            sdk = nexrade.BinanceSpot(config)
            cache_key = sdk._user_key('USDT')
            cache_keys.append(cache_key)

        # All cache keys should be unique
        assert len(cache_keys) == len(set(cache_keys)), \
            "Different API keys produced colliding cache keys!"


class TestCacheBackendResolution:
    """Every SDK must resolve its backend through ``resolve_cache``.

    Two SDKs resolved it by hand instead::

        self.redis_cache = config.get(
            'redis_cache', RedisCacheManager.get_instance(self.redis_index))

    which is wrong twice over. ``dict.get`` evaluates its default argument
    **eagerly**, so ``RedisCacheManager.get_instance`` ran on EVERY
    construction — including when the caller had supplied a backend
    explicitly. A caller who deliberately passed their own cache (or
    ``None``, which means "no cache") still got a Redis connection opened,
    and still got the "redis package is not installed" failure, because the
    manager is constructed before ``.get`` ever decides to use it. The second
    defect is that this pattern never consults ``enable_cache``, so
    ``enable_cache: False`` was silently ignored.
    """

    def test_supplied_backend_does_not_construct_the_manager(self, monkeypatch):
        """An explicit backend must be used verbatim, with no Redis at all."""
        from nexrade.utils import redis_cache as rc

        def explode(*a, **kw):
            raise AssertionError("Redis manager built despite an explicit backend")

        monkeypatch.setattr(rc.RedisCacheManager, "get_instance", explode)

        import nexrade.sdk.future.hyperliquid as hl
        import nexrade.sdk.spot.hotcoin as hc

        class Sentinel:
            """Stands in for a caller-supplied backend.

            Distinct from NullCache on purpose: the assertion is that the
            object arrives UNTOUCHED, not merely that caching ended up off.
            """

            def get_data(self, *a, **kw):
                return None

            def save_data(self, *a, **kw):
                return None

        supplied = Sentinel()
        for sdk_cls in (hc.HotcoinSpotSdk, hl.HyperliquidFutureSdk):
            sdk = sdk_cls({'redis_cache': supplied, 'is_show_error': False})
            assert sdk.redis_cache is supplied, sdk_cls.__name__

        # ``None`` explicitly means "no cache" — still no Redis.
        for sdk_cls in (hc.HotcoinSpotSdk, hl.HyperliquidFutureSdk):
            sdk = sdk_cls({'redis_cache': None, 'is_show_error': False})
            assert isinstance(sdk.redis_cache, rc.NullCache), sdk_cls.__name__

    def test_enable_cache_false_gives_null_cache_everywhere(self, monkeypatch):
        """No SDK may connect to Redis when caching is switched off.

        Driven through the aggregators so the whole registered surface is
        covered rather than a hand-maintained list that silently rots.

        The baseline pass matters: an aggregator **silently drops** an
        exchange whose SDK raises during ``__init__`` (it logs "Failed to
        init" and carries on). So an SDK that wrongly reaches for Redis does
        not show up as a wrong cache type — it just vanishes from
        ``list()``, and a sweep that only checked "is every survivor a
        NullCache?" would pass. Comparing against the baseline set catches
        that too.
        """
        from nexrade.utils import redis_cache as rc

        baseline = {}
        for factory in (nexrade.Spot, nexrade.Futures):
            agg = factory({'enable_cache': False, 'is_show_error': False,
                           'redis_cache': rc.NullCache()})
            baseline[factory.__name__] = set(agg.list())
            assert baseline[factory.__name__], \
                f"{factory.__name__} registered no exchanges"

        def explode(*a, **kw):
            raise AssertionError("Redis manager built despite enable_cache=False")

        monkeypatch.setattr(rc.RedisCacheManager, "get_instance", explode)

        offenders, dropped = {}, {}
        for factory in (nexrade.Spot, nexrade.Futures):
            agg = factory({'enable_cache': False, 'is_show_error': False})
            loaded = set(agg.list())
            missing = baseline[factory.__name__] - loaded
            if missing:
                dropped[factory.__name__] = sorted(missing)
            for exchange in loaded:
                sdk = agg.get(exchange)
                cache = getattr(sdk, 'redis_cache', None)
                if not isinstance(cache, rc.NullCache):
                    offenders[exchange] = type(cache).__name__

        assert not dropped, (
            "exchanges silently dropped — the aggregator swallows __init__ "
            f"errors, so this is how a wrong cache lookup shows up: {dropped}")
        assert not offenders, f"enable_cache=False ignored by: {offenders}"

    def test_redis_index_still_reaches_the_manager(self, monkeypatch):
        """``redis_index`` must still select the database on the default path."""
        from nexrade.utils import redis_cache as rc

        seen = []

        class FakeRedisCache:
            def __init__(self, db):
                self.db = db

        def fake_get_instance(db=0, **kw):
            seen.append(db)
            return FakeRedisCache(db)

        monkeypatch.setattr(rc.RedisCacheManager, "get_instance", fake_get_instance)

        import nexrade.sdk.future.hyperliquid as hl
        import nexrade.sdk.spot.hotcoin as hc

        for sdk_cls in (hc.HotcoinSpotSdk, hl.HyperliquidFutureSdk):
            sdk = sdk_cls({'redis_index': 3, 'is_show_error': False})
            assert sdk.redis_cache.db == 3, sdk_cls.__name__

        assert seen and set(seen) == {3}, seen


if __name__ == '__main__':
    # Run tests with verbose output
    pytest.main([__file__, '-v', '--tb=short'])
