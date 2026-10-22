"""
Lightweight WebSocket Wrapper
==============================

Two layers:

- :class:`SyncWebSocketWrapper` — low-level, thread-safe. Direct send/recv
  control. Use it for request/response or custom protocols.

- :class:`WebSocketStream` — high-level, declarative. Auto-reconnect,
  built-in subscribe handling, hides threading. Use it for long-running
  feeds.

Both default to secure TLS (system CA store, ``verify_ssl=True``).
Set ``verify_ssl=False`` ONLY together with ``ca_cert_path`` pointing
to a private CA bundle.

Quick start
-----------

::

    from nexrade.utils.websocket_wrapper import (
        WebSocketStream, build_subscribe_frames,
    )

    stream = WebSocketStream(
        url="wss://stream.bybit.com/v5/public/spot",
        on_message=lambda raw: print(raw),
        subscribe={"op": "subscribe", "args": ["tickers.BTCUSDT"]},
    )
    stream.start()
    # ...
    stream.stop()
"""

import websocket
import socket
import ssl
import threading
import time
import logging
from typing import Optional, Callable, Union, List, Dict, Any
import json
import orjson

logger = logging.getLogger(__name__)


# ============================================================================
# Low-level wrapper (request/response or custom protocols)
# ============================================================================

class SyncWebSocketWrapper:
    """
    Thread-safe blocking WebSocket wrapper.

    Low-level: use ``send``/``recv`` directly. For long-running feeds with
    auto-reconnect, use :class:`WebSocketStream` instead.

    Lifecycle::

        ws = SyncWebSocketWrapper(url)
        try:
            ws.send_json({...})
            msg = ws.recv_json()
        finally:
            ws.close()

    Or use as a context manager::

        with SyncWebSocketWrapper(url) as ws:
            ws.send_json({...})
            msg = ws.recv_json()
    """

    def __init__(self, url: str, timeout: float = 30,
                 on_message: Optional[Callable] = None,
                 on_error: Optional[Callable] = None,
                 on_close: Optional[Callable] = None,
                 verify_ssl: bool = True,
                 ca_cert_path: Optional[str] = None):
        self.url = url
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.ca_cert_path = ca_cert_path
        self._ws = None
        self._closed = False
        self._lock = threading.Lock()
        self._connected = threading.Event()

        self._on_message_callback = on_message
        self._on_error_callback = on_error
        self._on_close_callback = on_close

        self._messages_sent = 0
        self._messages_received = 0
        self._reconnect_count = 0

        self._connect()

    def _connect(self):
        """Connect to WebSocket server."""
        try:
            with self._lock:
                if self._closed:
                    raise RuntimeError("WebSocket is closed, cannot connect")

                if self._ws is not None:
                    try:
                        self._ws.close()
                    except Exception:
                        pass

                logger.info(f"Connecting to WebSocket: {self.url}")

                if self.url.startswith("wss://"):
                    if self.verify_ssl:
                        sslopt = {"cert_reqs": ssl.CERT_REQUIRED}
                        if self.ca_cert_path:
                            sslopt["ca_certs"] = self.ca_cert_path
                    else:
                        if not self.ca_cert_path:
                            raise ValueError(
                                "verify_ssl=False requires ca_cert_path pointing "
                                "to a private CA bundle (PEM). Refusing to "
                                "silently disable certificate verification."
                            )
                        sslopt = {
                            "cert_reqs": ssl.CERT_REQUIRED,
                            "ca_certs": self.ca_cert_path,
                        }
                else:
                    sslopt = None

                self._ws = websocket.create_connection(
                    self.url,
                    timeout=self.timeout,
                    sslopt=sslopt,
                )
                self._connected.set()
                logger.info("WebSocket connected")

        except Exception as e:
            logger.error(f"WebSocket connection failed: {e}")
            self._connected.clear()
            raise

    def send(self, message: Union[str, dict], timeout: Optional[float] = None) -> None:
        """
        Send message to WebSocket.

        Args:
            message: String or dict (will be JSON encoded).
            timeout: Send timeout (uses default if None).
        """
        if self._closed:
            raise RuntimeError("WebSocket is closed")

        timeout = timeout or self.timeout

        with self._lock:
            if not self._connected.is_set():
                raise RuntimeError("WebSocket not connected")

            try:
                self._ws.settimeout(timeout)
                if isinstance(message, dict):
                    message = orjson.dumps(message).decode()
                self._ws.send(message)
                self._messages_sent += 1

            except websocket.WebSocketTimeoutException:
                raise TimeoutError(f"WebSocket send timeout after {timeout}s")
            except Exception as e:
                logger.error(f"WebSocket send error: {e}")
                self._connected.clear()
                raise

    def recv(self, timeout: Optional[float] = None) -> str:
        """
        Receive message from WebSocket.

        Args:
            timeout: Receive timeout (uses default if None).

        Returns:
            Received message as string.

        Raises:
            TimeoutError: if no message arrives within ``timeout``.
        """
        if self._closed:
            raise RuntimeError("WebSocket is closed")

        timeout = timeout or self.timeout

        with self._lock:
            if not self._connected.is_set():
                raise RuntimeError("WebSocket not connected")

            try:
                self._ws.settimeout(timeout)
                message = self._ws.recv()
                self._messages_received += 1

                if self._on_message_callback:
                    try:
                        self._on_message_callback(message)
                    except Exception as e:
                        logger.error(f"Message callback error: {e}")

                return message

            except websocket.WebSocketTimeoutException:
                raise TimeoutError(f"WebSocket recv timeout after {timeout}s")
            except Exception as e:
                if self._closed:
                    raise RuntimeError("WebSocket closed during recv")
                logger.error(f"WebSocket recv error: {e}")
                self._connected.clear()
                raise

    def recv_json(self, timeout: Optional[float] = None) -> dict:
        """Receive and parse JSON message."""
        return orjson.loads(self.recv(timeout))

    def send_json(self, data: dict, timeout: Optional[float] = None) -> None:
        """Send JSON message."""
        self.send(orjson.dumps(data).decode(), timeout)

    def _attempt_reconnect(self):
        """Attempt to reconnect WebSocket."""
        if self._closed:
            raise RuntimeError("WebSocket is closed")

        logger.warning("Attempting WebSocket reconnection...")
        self._connected.clear()

        try:
            self._connect()
            self._reconnect_count += 1
            logger.info(f"WebSocket reconnected (attempt #{self._reconnect_count})")
        except Exception as e:
            logger.error(f"Reconnection failed: {e}")
            raise

    def ping(self, data: str = "") -> bool:
        """Send ping and wait for pong."""
        if self._closed:
            return False

        with self._lock:
            try:
                self._ws.ping(data)
                return True
            except Exception as e:
                logger.warning(f"Ping failed: {e}")
                return False

    def close(self, timeout=5):
        """Close WebSocket connection. Thread-safe and non-blocking."""
        if self._closed:
            return

        self._closed = True
        self._connected.clear()

        ws = self._ws
        self._ws = None

        if ws:
            try:
                if ws.sock:
                    ws.sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                if ws.sock:
                    ws.sock.close()
            except Exception:
                pass
            try:
                ws.close()
            except Exception:
                pass

        if self._on_close_callback:
            try:
                self._on_close_callback()
            except Exception as e:
                logger.error(f"Close callback error: {e}")

        logger.info("WebSocket closed")

    def is_connected(self) -> bool:
        """Check if WebSocket is connected."""
        return self._connected.is_set() and not self._closed

    def get_stats(self) -> dict:
        """Get WebSocket statistics."""
        return {
            'connected': self.is_connected(),
            'messages_sent': self._messages_sent,
            'messages_received': self._messages_received,
            'reconnect_count': self._reconnect_count,
            'closed': self._closed
        }

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


# ============================================================================
# High-level declarative stream
# ============================================================================

class WebSocketStream:
    """
    Long-running WebSocket stream with auto-reconnect and declarative subscribe.

    Hides:

    - threading (runs a daemon thread internally)
    - reconnect loops (auto-reconnects on failure)
    - TimeoutError (idle timeouts just continue, no exception)
    - SSL setup (secure by default)

    Subscribe to one topic (static frame)::

        stream = WebSocketStream(
            url="wss://stream.bybit.com/v5/public/spot",
            on_message=lambda raw: print(raw),
            subscribe={"op": "subscribe", "args": ["tickers.BTCUSDT"]},
        )

    Subscribe to many topics via a factory (called once per reconnect)::

        from nexrade.utils.websocket_wrapper import build_subscribe_frames

        stream = WebSocketStream(
            url=...,
            on_message=...,
            subscribe_factory=lambda: build_subscribe_frames(
                [f"tickers.{s}" for s in fetch_symbols()],
                chunk_size=10,
            ),
        )

    Pass exactly one of ``subscribe`` (a static dict or list of dicts)
    or ``subscribe_factory`` (a callable returning either). On every
    reconnect, ``subscribe_factory`` is re-invoked so the topic list can
    change without restarting the bot.
    """

    def __init__(self, url: str,
                 on_message: Optional[Callable[[str], None]] = None,
                 on_error: Optional[Callable[[Exception], None]] = None,
                 on_close: Optional[Callable[[], None]] = None,
                 subscribe: Union[None, Dict, List[Dict]] = None,
                 subscribe_factory: Optional[Callable] = None,
                 auto_reconnect: bool = True,
                 reconnect_delay: float = 5,
                 timeout: float = 30,
                 verify_ssl: bool = True,
                 ca_cert_path: Optional[str] = None):
        if subscribe is not None and subscribe_factory is not None:
            raise ValueError(
                "pass either subscribe= (static) or subscribe_factory= (callable), "
                "not both"
            )
        if subscribe is None and subscribe_factory is None:
            self.subscribe = None
        elif subscribe_factory is not None:
            self.subscribe = subscribe_factory  # resolved per connect
        else:
            self.subscribe = subscribe
        self.url = url
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.auto_reconnect = auto_reconnect
        self.reconnect_delay = reconnect_delay
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.ca_cert_path = ca_cert_path

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._ws: Optional[SyncWebSocketWrapper] = None
        self._stop_event = threading.Event()

    @property
    def is_connected(self) -> bool:
        """True iff the underlying socket is currently up."""
        return self._ws is not None and self._ws.is_connected()

    def is_running(self) -> bool:
        """True iff the stream thread is alive."""
        return self._running

    def _resolve_subscribe_frames(self) -> List[Dict[str, Any]]:
        """Resolve the ``subscribe`` argument to a concrete list of frames."""
        sub = self.subscribe
        if sub is None:
            return []
        if callable(sub):
            sub = sub()
        if isinstance(sub, dict):
            return [sub]
        if isinstance(sub, list):
            return list(sub)
        raise TypeError(
            f"subscribe must be a dict, list of dicts, or callable; "
            f"got {type(sub).__name__}"
        )

    def start(self) -> None:
        """Spawn the daemon thread and begin streaming."""
        if self._running:
            logger.warning("WebSocketStream already running")
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"WS-{self.url[:30]}",
        )
        self._thread.start()
        logger.info(f"WebSocketStream started: {self.url}")

    def _run(self) -> None:
        """Main loop: connect, subscribe, recv, reconnect on failure."""
        while not self._stop_event.is_set():
            ws = None
            try:
                ws = SyncWebSocketWrapper(
                    self.url,
                    timeout=self.timeout,
                    on_message=self.on_message,
                    on_error=self.on_error,
                    on_close=self.on_close,
                    verify_ssl=self.verify_ssl,
                    ca_cert_path=self.ca_cert_path,
                )
                self._ws = ws

                # Send subscribe frames (if any) right after connect.
                for frame in self._resolve_subscribe_frames():
                    if self._stop_event.is_set():
                        break
                    ws.send_json(frame)
                    logger.info(f"WS subscribed: {frame}")
                    time.sleep(0.1)  # pace frames to avoid rate-limits

                # Read loop. Idle timeouts continue; other errors reconnect.
                while not self._stop_event.is_set() and ws.is_connected():
                    try:
                        ws.recv(timeout=10)
                        # on_message callback is invoked inside recv()
                    except TimeoutError:
                        continue

            except Exception as e:
                if self._stop_event.is_set():
                    break
                logger.error(f"WebSocketStream error: {e}")
                if self.on_error:
                    try:
                        self.on_error(e)
                    except Exception:
                        pass
            finally:
                self._ws = None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                if self.on_close:
                    try:
                        self.on_close()
                    except Exception:
                        pass

            if not self._stop_event.is_set():
                if not self.auto_reconnect:
                    break
                logger.info(f"Reconnecting in {self.reconnect_delay}s...")
                end = time.time() + self.reconnect_delay
                while not self._stop_event.is_set() and time.time() < end:
                    time.sleep(0.2)

        self._running = False
        logger.info("WebSocketStream stopped")

    def stop(self, timeout: float = 10) -> None:
        """Signal stop and join the thread (returns once ``timeout`` expires)."""
        if not self._running:
            return
        logger.info("Stopping WebSocketStream...")
        self._stop_event.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        logger.info("WebSocketStream stopped")

    def send(self, frame: Union[Dict, str]) -> None:
        """Send a frame through the current connection.

        Raises ``RuntimeError`` if the stream isn't currently connected.
        """
        if self._ws is None or not self._ws.is_connected():
            raise RuntimeError("WebSocketStream not connected")
        if isinstance(frame, dict):
            self._ws.send_json(frame)
        else:
            self._ws.send(frame)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


# ============================================================================
# Helpers
# ============================================================================

def build_subscribe_frames(
    topics: List[str],
    op: str = "subscribe",
    chunk_size: int = 10,
) -> List[Dict[str, Any]]:
    """Split a flat list of topics into subscribe frames of at most
    ``chunk_size`` topics each.

    Most exchanges cap subscribe args per frame (Bybit: 10, Binance: 200,
    OKX: 30). Pass the raw topic strings and this helper returns the
    batched frames, ready to send one after another.

    Example::

        frames = build_subscribe_frames(
            ["tickers.BTCUSDT", "tickers.ETHUSDT", "tickers.SOLUSDT"],
            chunk_size=2,
        )
        # [
        #   {"op": "subscribe", "args": ["tickers.BTCUSDT", "tickers.ETHUSDT"]},
        #   {"op": "subscribe", "args": ["tickers.SOLUSDT"]},
        # ]

    Args:
        topics: Fully-qualified topic strings.
        op: Subscribe op name (default ``"subscribe"``).
        chunk_size: Max args per frame (default 10).

    Returns:
        List of subscribe frames (empty list if ``topics`` is empty).
    """
    if not topics:
        return []
    return [
        {"op": op, "args": topics[i:i + chunk_size]}
        for i in range(0, len(topics), chunk_size)
    ]
