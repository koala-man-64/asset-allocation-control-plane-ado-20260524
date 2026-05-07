"""One-shot HTTPS loopback listener for Schwab OAuth callbacks."""

from __future__ import annotations

import queue
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from schwab.loopback_cert import ensure_cert


class LoopbackListenerError(RuntimeError):
    """Base loopback listener error."""


class LoopbackPortBusyError(LoopbackListenerError):
    """Raised when the fixed Schwab loopback port is already bound."""


class LoopbackTimeoutError(LoopbackListenerError):
    """Raised when Schwab does not call back before the listener timeout."""


class LoopbackCallbackError(LoopbackListenerError):
    """Raised when the callback request does not include an authorization code."""


class LoopbackCallbackListener:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8182,
        cert_paths: tuple[Path, Path] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._cert_paths = cert_paths
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._result: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=1)

    def start(self) -> None:
        if self._server is not None:
            return

        listener = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                codes = params.get("code") or []
                if codes and str(codes[0]).strip():
                    listener._put_result("code", str(codes[0]).strip())
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"<html><body>You may close this tab.</body></html>")
                else:
                    listener._put_result("error", "Schwab callback did not include an OAuth authorization code.")
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"Missing OAuth authorization code.")
                threading.Thread(target=listener.close, daemon=True).start()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
                return

        try:
            server = ThreadingHTTPServer((self.host, self.port), _Handler)
        except OSError as exc:
            raise LoopbackPortBusyError(f"Schwab loopback port {self.host}:{self.port} is already in use.") from exc

        cert_path, key_path = self._cert_paths or ensure_cert()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()

    def wait_for_code(self, *, timeout: int = 300) -> str:
        try:
            kind, value = self._result.get(timeout=timeout)
        except queue.Empty as exc:
            self.close()
            raise LoopbackTimeoutError(f"Timed out waiting {timeout} seconds for Schwab OAuth callback.") from exc
        if kind == "code":
            return value
        raise LoopbackCallbackError(value)

    def close(self) -> None:
        server = self._server
        self._server = None
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()

    def _put_result(self, kind: str, value: str) -> None:
        try:
            self._result.put_nowait((kind, value))
        except queue.Full:
            pass


__all__ = [
    "LoopbackCallbackError",
    "LoopbackCallbackListener",
    "LoopbackListenerError",
    "LoopbackPortBusyError",
    "LoopbackTimeoutError",
]
