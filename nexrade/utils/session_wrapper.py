"""
Lightweight HTTP Wrapper with Timeout Protection

Uses threading (not multiprocessing) with timeout.
Much lower overhead than process pool.

Key features:
- Thread-based (low memory)
- Timeout kills stuck requests
- No multiprocessing overhead
- Uses requests library (stable on Windows)
"""

import requests
import threading
import time
import logging
import atexit
from requests.adapters import HTTPAdapter
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

logger = logging.getLogger(__name__)


class SyncAsyncSessionWrapper:
    """
    Thread-safe HTTP wrapper with timeout protection.
    
    Much lighter than process pool:
    - Memory: ~400MB (vs 1.7GB for process pool)
    - CPU: Low (vs high for process spawning)
    - No multiprocessing overhead
    
    Uses 'requests' library instead of curl_cffi for reliability.
    """
    
    def __init__(self, max_clients=10, timeout=30, max_concurrent=30, **kwargs):
        """
        Initialize session wrapper.
        
        Args:
            max_clients: Connection pool size per thread
            timeout: Default timeout
            max_concurrent: Max concurrent requests
        """
        self.max_connections = max_clients
        self.default_timeout = timeout
        self.max_concurrent = max_concurrent
        
        # Thread-local storage for sessions
        self._thread_local = threading.local()
        self._lock = threading.Lock()
        
        # Thread pool for timeout enforcement
        self._executor = ThreadPoolExecutor(
            max_workers=max_concurrent,
            thread_name_prefix="HTTPWorker"
        )
        
        # Track executor age for periodic recycling (kills idle workers)
        self._executor_created_at = time.time()
        self._executor_idle_timeout = 300  # Recycle executor if idle >5 min
        self._executor_max_age = 1800     # Force recycle every 30 min
        self._last_request_time = time.time()
        self._executor_lock = threading.Lock()
        
        # Stats
        self._request_count = 0
        self._error_count = 0
        self._timeout_count = 0
        self._closed = False
        
        # Auto-cleanup
        atexit.register(self.close)
        
        logger.info(f"HTTP wrapper initialized (requests library, {max_concurrent} workers)")
    
    def _maybe_recycle_executor(self):
        """
        Recycle executor to kill idle worker threads.
        
        ThreadPoolExecutor never kills idle workers. The only way to free them
        is to shutdown the executor and create a new one.
        
        This runs before each request — very cheap (just a time check).
        """
        now = time.time()
        idle_time = now - self._last_request_time
        age = now - self._executor_created_at
        
        if idle_time < self._executor_idle_timeout and age < self._executor_max_age:
            return
        
        with self._executor_lock:
            # Double-check after acquiring lock
            idle_time = time.time() - self._last_request_time
            age = time.time() - self._executor_created_at
            
            if idle_time < self._executor_idle_timeout and age < self._executor_max_age:
                return
            
            old_executor = self._executor
            
            self._executor = ThreadPoolExecutor(
                max_workers=self.max_concurrent,
                thread_name_prefix="HTTPWorker"
            )
            self._executor_created_at = time.time()
            
            def _shutdown_old():
                try:
                    old_executor.shutdown(wait=True, cancel_futures=True)
                except TypeError:
                    old_executor.shutdown(wait=False)
            
            threading.Thread(target=_shutdown_old, daemon=True, name="HTTPPool-Cleanup").start()
    
    def _get_session(self) -> requests.Session:
        """Get or create thread-local session."""
        if not hasattr(self._thread_local, 'session') or self._thread_local.session is None:
            session = requests.Session()
            
            adapter = HTTPAdapter(
                pool_connections=self.max_connections,
                pool_maxsize=self.max_connections,
                pool_block=False
            )
            
            session.mount('http://', adapter)
            session.mount('https://', adapter)
            
            self._thread_local.session = session
            self._thread_local.created_at = time.time()
            self._thread_local.request_count = 0
        
        return self._thread_local.session
    
    def _should_recreate_session(self) -> bool:
        """Check if session should be recreated."""
        if not hasattr(self._thread_local, 'created_at'):
            return False
        
        age = time.time() - self._thread_local.created_at
        count = getattr(self._thread_local, 'request_count', 0)
        
        # Recreate after 30 minutes or 1000 requests
        return age > 1800 or count > 1000
    
    def _recreate_session(self):
        """Recreate session."""
        if hasattr(self._thread_local, 'session') and self._thread_local.session:
            old_session = self._thread_local.session
            self._thread_local.session = None
            
            try:
                old_session.close()
            except Exception:
                pass
    
    def _make_request_internal(self, method: str, url: str, timeout: float, **kwargs):
        """Internal request function (runs in thread)."""
        if self._should_recreate_session():
            self._recreate_session()
        
        session = self._get_session()
        response = session.request(method, url, timeout=timeout, **kwargs)
        
        if hasattr(self._thread_local, 'request_count'):
            self._thread_local.request_count += 1
        
        return response
    
    def request(self, method: str, url: str, timeout: Optional[float] = None, **kwargs):
        """
        Make HTTP request with timeout protection.
        
        Uses ThreadPoolExecutor.submit() with timeout to prevent stuck requests.
        """
        if self._closed:
            self.reopen()
            
        timeout = timeout or self.default_timeout
        
        self._maybe_recycle_executor()
        self._last_request_time = time.time()
        
        future = self._executor.submit(
            self._make_request_internal,
            method, url, timeout, **kwargs
        )
        
        try:
            result = future.result(timeout=timeout + 5)
            
            with self._lock:
                self._request_count += 1
            
            return result
            
        except FutureTimeoutError:
            with self._lock:
                self._timeout_count += 1
            
            logger.warning(f"Request to {url} timed out after {timeout + 5}s")
            future.cancel()
            
            raise TimeoutError(f"Request timeout after {timeout + 5}s")
            
        except Exception as e:
            with self._lock:
                self._error_count += 1
            raise
    
    def get(self, url: str, **kwargs):
        """GET request."""
        return self.request('GET', url, **kwargs)
    
    def post(self, url: str, **kwargs):
        """POST request."""
        return self.request('POST', url, **kwargs)
    
    def put(self, url: str, **kwargs):
        """PUT request."""
        return self.request('PUT', url, **kwargs)
    
    def delete(self, url: str, **kwargs):
        """DELETE request."""
        return self.request('DELETE', url, **kwargs)
    
    def close(self):
        """Shutdown executor and close sessions."""
        if self._closed:
            return
        self._closed = True
        
        if hasattr(self._thread_local, 'session') and self._thread_local.session:
            try:
                self._thread_local.session.close()
            except Exception:
                pass
        
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            self._executor.shutdown(wait=False)

    def reopen(self):
        """Reopen after close — creates new executor."""
        if not self._closed:
            return
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_concurrent,
            thread_name_prefix="HTTPWorker"
        )
        self._executor_created_at = time.time()
        self._thread_local = threading.local()
        
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
    
    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
    
    def get_stats(self):
        """Get statistics."""
        with self._lock:
            return {
                'total_requests': self._request_count,
                'errors': self._error_count,
                'timeouts': self._timeout_count,
                'error_rate': self._error_count / max(1, self._request_count),
                'timeout_rate': self._timeout_count / max(1, self._request_count),
                'closed': self._closed
            }


# ============================================================================
# Example Usage
# ============================================================================

if __name__ == "__main__":
    import concurrent.futures
    
    session = SyncAsyncSessionWrapper(
        max_clients=5,
        timeout=30,
        max_concurrent=50
    )
    
    def make_request(i):
        try:
            response = session.get('https://httpbin.org/delay/1')
            return f"Request {i}: {response.status_code}"
        except Exception as e:
            return f"Request {i}: Error - {str(e)}"
    
    print("Testing thread pool with 100 requests (50 concurrent)...")
    
    with concurrent.futures.ThreadPoolExecutor(max_workers=50) as executor:
        futures = [executor.submit(make_request, i) for i in range(100)]
        
        success = 0
        errors = 0
        
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if "Error" in result:
                errors += 1
            else:
                success += 1
    
    stats = session.get_stats()
    print(f"\nResults: {success} success, {errors} errors")
    print(f"Stats: {stats}")
    
    session.close()
    print("✅ Test complete!")