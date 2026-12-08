# MIT License
#
# Copyright (c) 2026 Beʳᵗ FRC Team 4750
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Static dashboard server with a small RFC 6455 WebSocket endpoint.

The standard library is enough here: the dashboard needs one bidirectional
socket and a handful of files, so pulling in an ASGI framework would add a
dependency for no benefit.  Every client owns a bounded outbound queue and a
sender thread, which keeps a slow or wedged browser from blocking the robot loop
or the other clients.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import mimetypes
import socket
import struct
import threading
from collections import deque
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

if TYPE_CHECKING:
    from .app import Application

__all__ = [
    "WebServer",
    "WebSocketClient",
]

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_MESSAGE = 2 * 1024 * 1024
_MAX_QUEUE = 512

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/json", ".json")


def _frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", length))
    return bytes(header) + payload


class WebSocketClient:
    """One browser connection with a non-blocking outbound queue."""

    def __init__(self, sock: socket.socket, reader: Any, app: Application) -> None:
        self.sock = sock
        self.reader = reader
        self.app = app
        self.closed = False
        self.address = getattr(sock, "getpeername", lambda: ("", 0))()
        self._queue: deque[bytes] = deque(maxlen=_MAX_QUEUE)
        self._condition = threading.Condition()
        self._write_lock = threading.Lock()
        self._sender = threading.Thread(target=self._send_loop, name="Beʳᵗ · WS Sender", daemon=True)
        self._sender.start()

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    def send_json(self, payload: dict[str, Any]) -> None:
        closed = self.closed
        if closed:
            return
        try:
            data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            return

        with self._condition:
            if self.closed:
                return
            self._queue.append(_frame(0x1, data))
            self._condition.notify()

    def send_pong(self, payload: bytes) -> None:
        self._send_raw(_frame(0xA, payload[:125]))

    def _send_raw(self, data: bytes) -> None:
        with self._write_lock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.close()

    def _send_loop(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self.closed:
                    self._condition.wait(timeout=0.25)
                if self.closed:
                    return
                data = self._queue.popleft()
            with self._write_lock:
                try:
                    self.sock.sendall(data)
                except OSError:
                    self.close()
                    return

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    def _read_exact(self, count: int) -> bytes:
        chunks: list[bytes] = []
        remaining = count
        while remaining > 0:
            chunk = self.reader.read(remaining)
            if not chunk:
                raise ConnectionError("WebSocket connection closed")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def read_message(self) -> str | None:
        """Return the next text message, or ``None`` when the client closes."""

        fragments: list[bytes] = []
        message_opcode = 0

        while True:
            header = self._read_exact(2)
            first, second = header[0], header[1]
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F

            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]

            if length > _MAX_MESSAGE:
                self.close(1009, "message too large")
                return None

            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked and payload:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))

            if opcode == 0x8:  # close
                self.close()
                return None
            if opcode == 0x9:  # ping
                self.send_pong(payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x0:  # continuation
                fragments.append(payload)
            elif opcode == 0x1:
                message_opcode = opcode
                fragments = [payload]
            else:
                continue

            if not fin:
                continue

            data = b"".join(fragments)
            fragments = []
            if message_opcode != 0x1:
                continue
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                self.close(1007, "invalid utf-8")
                return None

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def close(self, code: int = 1000, reason: str = "") -> None:
        with self._condition:
            if self.closed:
                return
            self.closed = True
            self._condition.notify_all()

        try:
            payload = struct.pack(">H", code) + reason.encode("utf-8")[:120]
            with self._write_lock:
                self.sock.sendall(_frame(0x8, payload))
        except OSError:
            pass

        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)


class _DashboardHandler(SimpleHTTPRequestHandler):
    app: Application
    dashboard_name: str = "index.html"

    server_version = "BertSim/1.0"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/ws" and self._is_websocket():
            self._handle_websocket()
            return
        if parsed.path.startswith("/api/"):
            self._handle_api(parsed.path, parse_qs(parsed.query))
            return
        self._serve_static(parsed)

    def do_HEAD(self) -> None:
        self._serve_static(urlsplit(self.path), head=True)

    def _is_websocket(self) -> bool:
        return self.headers.get("Upgrade", "").strip().lower() == "websocket"

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def _serve_static(self, parsed: Any, *, head: bool = False) -> None:
        if parsed.path in ("", "/"):
            self.path = "/" + quote(self.dashboard_name)
        elif parsed.path.endswith("/"):
            self.path = parsed.path + self.dashboard_name
        else:
            self.path = urlunsplit(("", "", parsed.path, parsed.query, ""))
        if head:
            super().do_HEAD()
        else:
            super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def translate_path(self, path: str) -> str:
        translated = Path(super().translate_path(path)).resolve()
        root = Path(self.directory).resolve()
        try:
            translated.relative_to(root)
        except ValueError:
            return str(root / "__forbidden__")
        return str(translated)

    def log_message(self, _format: str, *_args: object) -> None:
        return

    # ------------------------------------------------------------------
    # JSON API
    # ------------------------------------------------------------------

    def _handle_api(self, path: str, query: dict[str, list[str]]) -> None:
        try:
            payload = self.app.http_api(path, query)
        except KeyError:
            self._send_json({"error": "not found"}, status=404)
            return
        except Exception as error:  # pragma: no cover - defensive
            self._send_json({"error": str(error)}, status=500)
            return

        body, content_type = payload
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        body = (json.dumps(payload) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ------------------------------------------------------------------
    # WebSocket
    # ------------------------------------------------------------------

    def _handle_websocket(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key", "")
        if not key:
            self._send_json({"error": "missing websocket key"}, status=400)
            return

        accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.close_connection = True

        client = WebSocketClient(self.connection, self.rfile, self.app)
        self.app.on_client(client)
        try:
            while not client.closed:
                message = client.read_message()
                if message is None:
                    break
                self.app.on_message(client, message)
        except (ConnectionError, OSError):
            pass
        except Exception as error:  # pragma: no cover - defensive
            self.app.logger.Warning("WebSocket client failed", error=str(error))
        finally:
            client.close()
            self.app.on_client_closed(client)


class _ThreadingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WebServer:
    """Serve the dashboard directory and the WebSocket endpoint."""

    def __init__(self, host: str, port: int, dashboard: Path, app: Application) -> None:
        self.directory = dashboard.resolve()
        index = self.directory / "index.html"
        if not index.is_file():
            raise FileNotFoundError(f"Dashboard HTML file not found: {index}")
        if not 0 <= port <= 65535:
            raise ValueError(f"Invalid port: {port}")

        handler = type(
            "_BoundDashboardHandler",
            (_DashboardHandler,),
            {"app": app, "dashboard_name": index.name},
        )

        self.httpd = _ThreadingServer((host, port), partial(handler, directory=str(self.directory)))
        self.httpd.timeout = 0.25
        self.host = host
        self.port = self.httpd.server_address[1]

        if host in ("", "0.0.0.0"):
            self.host = "127.0.0.1"
        elif host == "::":
            self.host = "::1"
        if ":" in self.host and not self.host.startswith("["):
            self.host = f"[{self.host}]"

        self.thread: threading.Thread | None = None
        self._closed = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def run(self) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Cannot start a closed server")
            if self.thread is not None and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
            self.thread.start()

    def wait(self, timeout: float | None = None) -> None:
        thread = self.thread
        if thread is not None:
            thread.join(timeout)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            thread = self.thread
            self.thread = None

        self.httpd.shutdown()
        self.httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def get_url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    @property
    def is_running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def __enter__(self) -> WebServer:
        self.run()
        return self

    def __exit__(self, *args: object) -> None:
        self.shutdown()
