import functools
import hashlib
import inspect
import json
import os
import random
import time

from datetime import datetime, timedelta
from time import sleep
import re

from nexrade.utils.normalize import (
    unwrap_trades_response,
    parse_buyer_maker,
    normalize_ticker_record,
    unwrap_tickers_response,
    clean_symbol,
    normalize_position_record,
    unwrap_positions_response,
)
from nexrade.sdk.errors import NOT_SUPPORTED

_MISSING = object()


class Base:
    _NEXRADE_REQ_ERROR_MESSAGES = frozenset({
        'timeout',
        'all proxy attempts failed',
        'upstream response body could not be read',
        'upstream response body exceeded limits',
    })

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        is_success = cls.__dict__.get('is_success')
        if is_success is None or getattr(is_success, '_nexrade_req_guarded', False):
            return

        @functools.wraps(is_success)
        def guarded_is_success(self, response, *args, **kwargs):
            if self._is_nexrade_req_error(response):
                return False
            return is_success(self, response, *args, **kwargs)

        guarded_is_success._nexrade_req_guarded = True
        setattr(cls, 'is_success', guarded_is_success)

    @classmethod
    def _is_nexrade_req_error(cls, response):
        """Return whether a parsed nexrade_req gateway failure was received."""
        error = response.get('error') if isinstance(response, dict) else None
        return isinstance(error, str) and error in cls._NEXRADE_REQ_ERROR_MESSAGES

    # Class-level state shared by every Base subclass. Tracks the timestamp of
    # the most recent full-heap collection so callers firing on a hot path
    # (per-message, per-tick) can't accidentally stall the process by paying
    # for a full gc.collect() walk on every call.
    _gc_last_collected_at: float = 0.0
    _gc_min_interval_seconds: float = 60.0

    def __init__(self):

        self.is_stop = False
        # self.update_time = datetime.now()
        self.error_waiting = 30
        self.title = ""
        self.error_message= {'msg': 'failed'}
        self.skip_message= {'msg': 'skip'}
        self.logger =None
        # Exchange precision/contract map, keyed by unified symbol. Always a
        # dict so `self.symbol_details.get(sym)` is safe before any fetch.
        # Populated by `load_symbols()` (see below), which SDK __init__s call
        # when `create_symbol_details` is set.
        self.symbol_details = {}
        # Default: dump non-sensitive request context into error logs. Set False to silence.
        self.is_show_error = True
        # Last error classification, populated by _default_handle_error (or its
        # override). Empty until the first error is processed.
        self.last_error_class = ''
        self.last_error_types = []

    # Per-venue metadata + exception map. SDKs override this at class level
    # via the top-of-file EXCHANGE_INFO constant.
    EXCHANGE_INFO = {}

    def _error_sentinel(self, func):
        """Return the configured sentinel for `func` (or None if none)."""
        info = getattr(self, 'EXCHANGE_INFO', {}) or {}
        sentinels = info.get('sentinels', {}) or {}
        return sentinels.get(func)

    def is_unsupported(self, func) -> bool:
        """True when ``EXCHANGE_INFO['unsupported_methods']`` names `func`.

        Aggregators use this to pre-filter fan-outs (skip venues that
        declaratively lack a method) instead of discovering it at call time.
        """
        info = getattr(self, 'EXCHANGE_INFO', {}) or {}
        return func in (info.get('unsupported_methods') or ())

    def unsupported_method(self, func):
        """Sentinel for a method this venue does not offer — never raises.

        Returns `skip_message` (an unsupported method is permanent, so a
        retry can never succeed) and records ``last_error_class =
        'NotSupported'`` for the caller's diagnostics.
        """
        self.last_error_class = NOT_SUPPORTED
        self.last_error_types = []
        return self.skip_message

    def get_ticker_normalize(self, delay=-1):
        """Deprecated pre-rename alias — resolves to ``get_tickers_normalize``.

        Kept so callers (bots, the Rust bridge) written against the old
        singular name keep working. Subclasses that define
        ``get_tickers_normalize`` need no override; this resolves through
        the MRO. Remove in a future major release.
        """
        return self.get_tickers_normalize(delay)

    def _classify_error(self, error):
        """Return (precise_class, coarse_types_tuple) if an exceptions key
        matches, else None.

        Numeric keys (``'404'``, ``'-2018'``) match as token-anchored codes —
        ``-2018`` never matches ``-20180``. Text keys match as
        case-insensitive substrings.
        """
        info = getattr(self, 'EXCHANGE_INFO', {}) or {}
        exceptions = info.get('exceptions', {}) or {}
        text = str(error).lower()
        for key, value in exceptions.items():
            labels = (value,) if isinstance(value, str) else tuple(value)
            if not labels:
                continue
            if key.lstrip('-').isdigit():
                if re.search(rf'(?<!\d)-?{key.lstrip("-")}(?!\d)', text) is None:
                    continue
            elif key.lower() not in text:
                continue
            # value = (precise_class, coarse_type, ...)
            return labels[0], labels[1:]
        return None

    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        """Generic error handler driven by EXCHANGE_INFO['exceptions'].

        A matched key returns `skip_message` (all coarse types mean skip);
        the precise class and coarse types are recorded on
        `last_error_class` / `last_error_types` for the caller. An unmatched
        error is treated as transient: sleep `error_waiting` then return
        `error_message` (retry).

        Sentinels (per-func data sentinels such as `get_price → 0` from
        EXCHANGE_INFO['sentinels']) are applied by the caller — data funcs
        check `_error_sentinel(func)` before calling the handler, so a
        rejected market never yields a skip dict where a zero belongs.
        """
        if getattr(self, 'is_show_error', True):
            exchange = getattr(self, 'exchange', '') or ''
            market = getattr(self, 'market_type', '') or ''
            venue = f"{exchange}-{market}" if exchange and market else (exchange or market)
            mess = f"*ERROR* {func} | {venue} | {error}" if venue else f"*ERROR* {func} | {error}"
            if html_error := self.extract_html_error(error):
                mess += f" | html_error={html_error}"
            if params:
                mess += f" | params={params}"
            self.log(mess)
        # Sentinel-first: data funcs (get_price, get_bid_ask, get_balance, ...)
        # never return skip_message; they return their configured sentinel so a
        # rejected market can't masquerade as a dict a caller subscripts.
        sentinel = self._error_sentinel(func)
        if sentinel is not None:
            self.last_error_class = ''
            self.last_error_types = []
            return sentinel
        info = getattr(self, 'EXCHANGE_INFO', {}) or {}
        # Top-level skip switch (sibling of 'exceptions'/'sentinels'). An SDK
        # can opt into "skip on every error" without filling an exceptions dict:
        #   'skip_exception': 'ANY_ERROR'                 -> skip all, class=AnyError
        #   'skip_exception': (PRECISE, COARSE, ...)      -> skip all, record those
        # If 'exceptions' is missing/empty the SDK also skips on every error.
        skip = info.get('skip_exception', _MISSING)
        if skip is not _MISSING and isinstance(skip, (str, tuple, list)):
            # Resolve the recorded class/types from the supplied value.
            if isinstance(skip, str):
                if skip.strip().upper() in ('ANY_ERROR', 'ALL_ERROR', 'ALL'):
                    self.last_error_class = 'AnyError'
                    self.last_error_types = []
                else:
                    self.last_error_class = skip
                    self.last_error_types = []
            else:
                labels = tuple(skip)
                self.last_error_class = labels[0] if labels else 'AnyError'
                self.last_error_types = list(labels[1:]) if len(labels) > 1 else []
            return self.skip_message
        if not info.get('exceptions'):
            self.last_error_class = 'AnyError'
            self.last_error_types = []
            return self.skip_message
        classification = self._classify_error(error)
        if classification is not None:
            self.last_error_class, types = classification
            self.last_error_types = list(types)
            return self.skip_message
        self.last_error_class = ''
        self.last_error_types = []
        # Transient error: sleep then retry. `debug=True` skips the sleep so
        # script-based debugging doesn't stall between attempts.
        if not getattr(self, 'debug', False):
            self.sleep_custom(self.error_waiting)
        return self.error_message

    @classmethod
    def gc_collect(cls, force: bool = False) -> bool:
        """
        Run a full-heap ``gc.collect()`` with a small cooldown guard.

        Walking the full object graph on a multi-GB worker process can take
        50-300 ms, so this helper is rate-limited: a call within
        ``cls._gc_min_interval_seconds`` of the previous one is a no-op
        (returns ``False``). The default cooldown is 60 s.

        Use ``force=True`` to bypass the cooldown (e.g. immediately after
        dropping a large graph, like a force-restart path that just did
        ``strategy.__dict__.clear()``).

        Returns ``True`` if a collection actually ran, ``False`` if skipped.

        Typical use sites:
          * UI process: a low-frequency ``QTimer`` (``timeout.connect(Base.gc_collect)``)
            reclaims the UI heap (SymbolLogger pipelines, log HTML strings,
            status-table items) without imposing cost on a per-event path.
          * Worker process: a periodic call from a long-running ``main()``
            loop. Already wired into the WS utility examples.
          * Force-restart: keep the immediate ``gc.collect()`` in
            ``process_worker._handle_force_restart_command`` — that one is
            intentional and does not need this helper.
        """
        now = time.monotonic()
        if not force and now - cls._gc_last_collected_at < cls._gc_min_interval_seconds:
            return False
        cls._gc_last_collected_at = now
        import gc
        gc.collect()
        return True

    # ── Symbol precision loading ───────────────────────────────────────────────
    def load_symbols(self, force_reload: bool = False):
        """Populate ``self.symbol_details`` from ``get_precision()``, once.

        Every SDK's ``__init__`` calls this when ``create_symbol_details`` is
        set, but it is also safe to call lazily so a caller that needs
        precision can pay the fetch cost on demand instead of at construction
        time.

        Idempotent: a second call is a no-op while ``symbol_details`` holds a
        populated dict. An empty result is NOT treated as loaded -- a failed
        fetch (``get_precision`` returns ``{}``, or routes through
        ``log_error`` and returns ``error_message``/``None``) stays retryable
        instead of being cached as "no symbols exist" for the process
        lifetime. Pass ``force_reload=True`` to re-fetch a populated map.

        Never raises: ``get_precision`` already funnels failures through
        ``log_error``, and a non-dict sentinel is coerced to ``{}`` here so
        ``self.symbol_details`` is always a dict for ``.get()`` callers.
        """
        if not force_reload and getattr(self, 'symbol_details', None):
            return self.symbol_details
        # The aggregators (Spot/Futures/Delivery) and the public data providers
        # also inherit Base but have no precision endpoint to call.
        get_precision = getattr(self, 'get_precision', None)
        if not callable(get_precision):
            return self.symbol_details
        details = get_precision()
        # get_precision may hand back error_message/skip_message/None via
        # log_error. error_message is itself a dict ({'msg': 'failed'}), so an
        # isinstance check alone would store it -- and being truthy, it would
        # then look "loaded" and block every retry for the process lifetime.
        if not isinstance(details, dict) or details in (self.error_message, self.skip_message):
            details = {}
        self.symbol_details = details
        return self.symbol_details


    # ── Cache-key helpers ──────────────────────────────────────────────────────
    # `api_key` must NEVER appear in plaintext in Redis cache keys. Anyone with
    # `redis-cli` access (or a shared Redis instance) would otherwise see user
    # API keys in cleartext. `_user_key` returns a sha256-derived fingerprint
    # scoped to the SDK instance's credentials, used as the per-account suffix
    # in cache lookups.
    def _user_key(self, suffix: str = '') -> str:
        """
        Build a per-account cache key suffix that does NOT contain the raw api_key.

        Use this anywhere you'd otherwise embed ``self.api_key`` into a Redis
        cache key:

            self.redis_cache.get_data(TYPE, self._cache_key(), self._user_key(symbol))
            self.redis_cache.save_data(TYPE, self._cache_key(), self._user_key(token), value, ttl)
            cache_key = self._user_key(order_id or client_oid)

        Two processes using different API keys against the same exchange get
        separate cache entries without leaking the raw key.

        Args:
            suffix: Optional pair / token / order-id string to append. Use
                    empty string (default) when the call already passes
                    ``self._cache_key()`` as the second argument.

        Returns:
            A short string ``"<16-hex-hash>"`` or ``"<16-hex-hash>:<suffix>"``.
        """
        h = hashlib.sha256((getattr(self, 'api_key', '') or '').encode('utf-8')).hexdigest()[:16]
        return f"{h}:{suffix}" if suffix else h

    def _cache_key(self):
        """Generate cache key prefix for this exchange and market type"""
        return f"{self.exchange}-{self.market_type}"

    def _to_ms(self, t):
        """Convert datetime/int/float to milliseconds. None → None.
        Ints > 10**12 are treated as already-ms; smaller ints are seconds.
        """
        if t is None:
            return None
        if hasattr(t, 'timestamp'):
            return int(t.timestamp() * 1000)
        v = int(t)
        return v if v >= 10**12 else v * 1000
    # `api_key`, `secret`, `signature`, `X-MBX-APIKEY`, etc., even when a
    # SDK's _default_handle_error prints the full `params` dict.
    _SENSITIVE_KEY_RE = re.compile(
        r'(secret|signature|api_?key|access_?key|token|passphrase|password)',
        re.IGNORECASE,
    )

    @classmethod
    def redact_sensitive(cls, obj):
        """Recursively replace values of sensitive keys with '***'.

        Applied to ``local_vars`` before they reach ``handle_error``. Walks
        dicts, lists, and tuples; everything else passes through unchanged.

        Examples:
            >>> Base.redact_sensitive({'api_key': 'abc', 'side': 'BUY'})
            {'api_key': '***', 'side': 'BUY'}
            >>> Base.redact_sensitive({'headers': {'X-MBX-APIKEY': 'x'}})
            {'headers': {'X-MBX-APIKEY': '***'}}
        """
        if isinstance(obj, dict):
            return {
                k: ('***' if cls._SENSITIVE_KEY_RE.search(k) else cls.redact_sensitive(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [cls.redact_sensitive(x) for x in obj]
        if isinstance(obj, tuple):
            return tuple(cls.redact_sensitive(x) for x in obj)
        return obj

    def log(self, message=""):
        """Short function for logging or printing messages."""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{self.title}:{message}")

    def log_error(self, error):
        """Log an error, automatically detecting the calling function's name and its arguments.
        Returns whatever handle_error returns, so callers can do: return self.log_error(e)

        handle_error signature (both default and override):
            func   (str)  – name of the method that raised the error
            error         – the exception or error object
            params (dict) – caller's local variables, with sensitive values
                            (api_key, secret, signature, …) redacted to '***'.
                            Only populated when is_show_error=True.

        Sensitive values are ALWAYS redacted regardless of is_show_error;
        is_show_error only controls whether non-sensitive context is shown
        at all. Default is_show_error=True shows non-sensitive context; set
        it False for a quiet, minimal-logging mode.
        """
        frame = inspect.currentframe().f_back
        caller = frame.f_code.co_name
        if not getattr(self, 'is_show_error', True):
            return self.handle_error(caller, error, None)
        try:
            local_vars = {k: v for k, v in frame.f_locals.items() if k != 'self'}
        except RuntimeError:
            # Python 3.13+ can raise if locals mutated mid-flight
            local_vars = None
        if local_vars is not None:
            local_vars = self.redact_sensitive(local_vars)
        return self.handle_error(caller, error, local_vars)
            
    def extract_html_error(self,error):
        if not isinstance(error, json.JSONDecodeError):
            return None
        try:
            match = re.search(r'id="challenge-error-text"[^>]*>([^<]+)<', error.doc)
            if match:
                return match.group(1).strip()
            clean = re.sub(r'<[^>]+>', ' ', error.doc)
            clean = re.sub(r'\s+', ' ', clean).strip()
            return clean[:200]
        except Exception:
            return None

    def stop_trade(self):
        self.is_stop = True

    def last_time(self):
        return self.update_time
    
    def _is_cache_valid(self, cache_dict, delay):
        """Check if cached data is still valid"""
        if not cache_dict or 'timestamp' not in cache_dict:
            return False
        return datetime.now() - cache_dict['timestamp'] <= timedelta(seconds=delay)

    # ── Static helpers (re-exported from nexrade.utils.normalize) ──────────────
    # These live in nexrade.utils.normalize for reuse, but are exposed on Base
    # for backward compatibility with existing SDK callers.
    unwrap_trades_response = staticmethod(unwrap_trades_response)
    parse_buyer_maker = staticmethod(parse_buyer_maker)
    normalize_ticker_record = staticmethod(normalize_ticker_record)
    unwrap_tickers_response = staticmethod(unwrap_tickers_response)
    clean_symbol = staticmethod(clean_symbol)
    normalize_position_record = staticmethod(normalize_position_record)
    unwrap_positions_response = staticmethod(unwrap_positions_response)

    def sleep_custom(self, seconds, multi=1, step=5):
        seconds = int(seconds * multi)
        while seconds > 0:
            if 'is_stop' in self.__dict__ and self.is_stop :
                raise Exception("Trade stopped")
            # send heartbeat to keep health checker happy
            self.update_time = datetime.now()
            try:
                update_signal = getattr(self, 'update_signal', None)
                if callable(update_signal):
                    update_signal()
            except Exception:
                pass
            chunk = min(seconds, step)
            sleep(chunk)
            seconds -= chunk


