"""
Integration tests for cache isolation.

These tests can be run against a real Redis instance to verify
that cache isolation works correctly in a production-like environment.
"""

import sys
from pathlib import Path
import hashlib
import time
import os

# Fix Windows console encoding issues
if sys.platform == 'win32':
    import codecs
    sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')
    sys.stderr = codecs.getwriter('utf-8')(sys.stderr.buffer, 'strict')

# Add project root to path
root_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root_dir))

import nexrade
from nexrade.utils.redis_cache import RedisCacheManager


def test_basic_cache_key_generation():
    """Test basic cache key generation for different accounts."""
    print("\n" + "="*80)
    print("TEST 1: Basic Cache Key Generation")
    print("="*80)

    # Create two accounts
    config1 = {'api_key': 'user1_test_key', 'secret': 'secret1'}
    config2 = {'api_key': 'user2_test_key', 'secret': 'secret2'}

    sdk1 = nexrade.BinanceSpot(config1)
    sdk2 = nexrade.BinanceSpot(config2)

    # Generate cache keys
    key1 = sdk1._user_key('USDT')
    key2 = sdk2._user_key('USDT')

    print(f"Account 1 (user1_test_key) → Cache Key: {key1}")
    print(f"Account 2 (user2_test_key) → Cache Key: {key2}")

    # Verify they are different
    if key1 != key2:
        print("✅ PASS: Cache keys are different for different accounts")
        return True
    else:
        print("❌ FAIL: Cache keys are identical (VULNERABILITY!)")
        return False


def test_cache_key_format():
    """Test that cache keys follow the expected format."""
    print("\n" + "="*80)
    print("TEST 2: Cache Key Format")
    print("="*80)

    config = {'api_key': 'format_test_key', 'secret': 'secret'}
    sdk = nexrade.BinanceSpot(config)

    cache_key = sdk._user_key('BTCUSDT')
    print(f"Generated Cache Key: {cache_key}")

    # Check format: hash:token
    if ':' not in cache_key:
        print("❌ FAIL: Cache key doesn't contain ':' separator")
        return False

    parts = cache_key.split(':')
    hash_part = parts[0]
    token_part = parts[1]

    print(f"  Hash part: {hash_part} (length: {len(hash_part)})")
    print(f"  Token part: {token_part}")

    # Verify hash part is 16 hex characters
    if len(hash_part) != 16:
        print(f"❌ FAIL: Hash part should be 16 chars, got {len(hash_part)}")
        return False

    if not all(c in '0123456789abcdef' for c in hash_part):
        print("❌ FAIL: Hash part should be hex characters")
        return False

    # Verify token part
    if token_part != 'BTCUSDT':
        print(f"❌ FAIL: Token part should be 'BTCUSDT', got '{token_part}'")
        return False

    # Verify API key is NOT in cache key
    if 'format_test_key' in cache_key:
        print("❌ FAIL: Raw API key found in cache key (SECURITY RISK!)")
        return False

    print("✅ PASS: Cache key format is correct")
    return True


def test_no_vulnerable_pattern():
    """Test that cache keys don't use the vulnerable f"{token}" pattern."""
    print("\n" + "="*80)
    print("TEST 3: No Vulnerable Pattern")
    print("="*80)

    config = {'api_key': 'vulnerability_test', 'secret': 'secret'}
    sdk = nexrade.BinanceSpot(config)

    cache_key = sdk._user_key('USDT')
    print(f"Cache Key: {cache_key}")

    # Critical: should NOT be just "USDT"
    if cache_key == 'USDT':
        print("❌ FAIL: Cache key is just the token! CRITICAL VULNERABILITY!")
        return False

    if cache_key == 'f"{token}"':
        print("❌ FAIL: Cache key is literal f-string! Code error!")
        return False

    print("✅ PASS: No vulnerable pattern detected")
    return True


def test_consistency():
    """Test that same API key always generates same cache key."""
    print("\n" + "="*80)
    print("TEST 4: Cache Key Consistency")
    print("="*80)

    config = {'api_key': 'consistent_key', 'secret': 'secret'}

    # Create multiple instances
    sdk1 = nexrade.BinanceSpot(config)
    sdk2 = nexrade.BinanceSpot(config)
    sdk3 = nexrade.BinanceSpot(config)

    # Generate cache keys
    key1 = sdk1._user_key('USDT')
    key2 = sdk2._user_key('USDT')
    key3 = sdk3._user_key('USDT')

    print(f"Instance 1: {key1}")
    print(f"Instance 2: {key2}")
    print(f"Instance 3: {key3}")

    if key1 == key2 == key3:
        print("✅ PASS: Cache keys are consistent across instances")
        return True
    else:
        print("❌ FAIL: Cache keys should be identical for same API key")
        return False


def test_multiple_exchanges():
    """Test cache isolation across multiple exchange SDKs."""
    print("\n" + "="*80)
    print("TEST 5: Multiple Exchange SDKs")
    print("="*80)

    exchanges = [
        ('Binance', nexrade.BinanceSpot),
        ('Bybit', nexrade.BybitSpot),
        ('Gate', nexrade.GateSpot),
        ('OKX', nexrade.OkxSpot),
        ('MEXC', nexrade.MexcSpot),
    ]

    results = []
    for name, exchange_class in exchanges:
        config1 = {'api_key': f'{name.lower()}_key1', 'secret': 'secret1'}
        config2 = {'api_key': f'{name.lower()}_key2', 'secret': 'secret2'}

        try:
            sdk1 = exchange_class(config1)
            sdk2 = exchange_class(config2)

            key1 = sdk1._user_key('USDT')
            key2 = sdk2._user_key('USDT')

            is_isolated = key1 != key2
            status = "✅" if is_isolated else "❌"

            print(f"{status} {name:15} User1: {key1}")
            print(f"   {' '*15} User2: {key2}")

            results.append(is_isolated)
        except Exception as e:
            print(f"⚠️  {name:15} Error: {e}")
            results.append(False)

    if all(results):
        print("\n✅ PASS: All exchanges have proper cache isolation")
        return True
    else:
        print("\n❌ FAIL: Some exchanges have cache collision issues")
        return False


def test_full_redis_key_structure():
    """Test the complete Redis key structure."""
    print("\n" + "="*80)
    print("TEST 6: Full Redis Key Structure")
    print("="*80)

    config = {'api_key': 'redis_test_key', 'secret': 'secret'}
    sdk = nexrade.BinanceSpot(config)

    # Build full Redis key components
    data_type = 'BALANCE'
    exchange_key = sdk._cache_key()
    user_token = sdk._user_key('USDT')

    full_key = f"{data_type}:{exchange_key}:{user_token}"

    print(f"Full Redis Key: {full_key}")
    print(f"  Data Type: {data_type}")
    print(f"  Exchange:  {exchange_key}")
    print(f"  User+Token: {user_token}")

    # Verify structure
    parts = full_key.split(':')
    print(f"  Parts: {parts}")

    if len(parts) != 4:
        print(f"❌ FAIL: Expected 4 parts, got {len(parts)}")
        return False

    if parts[0] != 'BALANCE':
        print(f"❌ FAIL: First part should be 'BALANCE', got '{parts[0]}'")
        return False

    if 'SPOT' not in parts[1]:
        print(f"❌ FAIL: Second part should contain 'SPOT', got '{parts[1]}'")
        return False

    if len(parts[2]) != 16:
        print(f"❌ FAIL: Third part (hash) should be 16 chars, got {len(parts[2])}")
        return False

    if parts[3] != 'USDT':
        print(f"❌ FAIL: Fourth part should be 'USDT', got '{parts[3]}'")
        return False

    print("✅ PASS: Redis key structure is correct")
    return True


def test_collision_resistance():
    """Test that different API keys don't collide."""
    print("\n" + "="*80)
    print("TEST 7: Collision Resistance")
    print("="*80)

    # Create many different API keys
    api_keys = [
        'user_001',
        'user_002',
        'user_003',
        'similar_key_a',
        'similar_key_b',
        'test_account_1',
        'test_account_2',
        'prod_key_alpha',
        'prod_key_beta',
        'demo_key_001',
    ]

    cache_keys = []
    for api_key in api_keys:
        config = {'api_key': api_key, 'secret': 'secret'}
        sdk = nexrade.BinanceSpot(config)
        cache_key = sdk._user_key('USDT')
        cache_keys.append(cache_key)

    print(f"Testing {len(api_keys)} different API keys...")

    # Check for collisions
    unique_keys = set(cache_keys)
    if len(unique_keys) == len(cache_keys):
        print(f"✅ PASS: All {len(cache_keys)} cache keys are unique")
        return True
    else:
        collisions = len(cache_keys) - len(unique_keys)
        print(f"❌ FAIL: Found {collisions} collision(s)!")
        return False


def test_security_no_api_key_exposure():
    """Test that API keys are never exposed in cache keys."""
    print("\n" + "="*80)
    print("TEST 8: Security - No API Key Exposure")
    print("="*80)

    sensitive_keys = [
        'my_secret_api_key_12345',
        'production_key_abc',
        'personal_trading_key',
    ]

    for api_key in sensitive_keys:
        config = {'api_key': api_key, 'secret': 'secret'}
        sdk = nexrade.BinanceSpot(config)
        cache_key = sdk._user_key('BTCUSDT')

        print(f"API Key: {api_key}")
        print(f"Cache Key: {cache_key}")

        if api_key in cache_key:
            print(f"❌ FAIL: API key found in cache key! SECURITY RISK!")
            return False

        # Also check that no substring of the API key is exposed
        if len(api_key) > 8:
            # Check for long substrings (8+ chars)
            for i in range(len(api_key) - 7):
                substring = api_key[i:i+8]
                if substring in cache_key:
                    print(f"❌ FAIL: API key substring '{substring}' found in cache key!")
                    return False

        print(f"  ✓ API key properly hashed\n")

    print("✅ PASS: No API key exposure detected")
    return True


def run_all_tests():
    """Run all integration tests."""
    print("\n" + "="*80)
    print("CACHE ISOLATION INTEGRATION TESTS")
    print("="*80)
    print("Testing that cache keys are properly isolated per account")
    print("to prevent data leakage between different API credentials.")
    print("="*80)

    tests = [
        ("Basic Cache Key Generation", test_basic_cache_key_generation),
        ("Cache Key Format", test_cache_key_format),
        ("No Vulnerable Pattern", test_no_vulnerable_pattern),
        ("Cache Key Consistency", test_consistency),
        ("Multiple Exchange SDKs", test_multiple_exchanges),
        ("Full Redis Key Structure", test_full_redis_key_structure),
        ("Collision Resistance", test_collision_resistance),
        ("Security - No API Key Exposure", test_security_no_api_key_exposure),
    ]

    results = []
    for test_name, test_func in tests:
        try:
            passed = test_func()
            results.append((test_name, passed))
        except Exception as e:
            print(f"\n❌ EXCEPTION in {test_name}: {e}")
            import traceback
            traceback.print_exc()
            results.append((test_name, False))

    # Summary
    print("\n" + "="*80)
    print("TEST SUMMARY")
    print("="*80)

    passed_count = sum(1 for _, passed in results if passed)
    total_count = len(results)

    for test_name, passed in results:
        status = "✅ PASS" if passed else "❌ FAIL"
        print(f"{status} - {test_name}")

    print("\n" + "="*80)
    print(f"Result: {passed_count}/{total_count} tests passed")
    print("="*80)

    if passed_count == total_count:
        print("\n🎉 ALL TESTS PASSED! Cache isolation is working correctly.")
        return 0
    else:
        print(f"\n⚠️  {total_count - passed_count} test(s) failed. Review the output above.")
        return 1


if __name__ == '__main__':
    exit_code = run_all_tests()
    sys.exit(exit_code)
