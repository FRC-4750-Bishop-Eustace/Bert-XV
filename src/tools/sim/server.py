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

from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import quote, urlsplit, urlunsplit


class DashboardHandler(SimpleHTTPRequestHandler):
    index_file: str

    def do_GET(self) -> None:
        self._rewrite_index()
        return super().do_GET()

    def do_HEAD(self) -> None:
        self._rewrite_index()
        return super().do_HEAD()

    def _rewrite_index(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            self.path = urlunsplit(
                (
                    parsed.scheme,
                    parsed.netloc,
                    "/" + quote(self.index_file),
                    parsed.query,
                    parsed.fragment,
                )
            )

    def translate_path(self, path: str) -> str:
        translated = Path(super().translate_path(path)).resolve()
        root = Path(self.directory).resolve()

        try:
            translated.relative_to(root)
        except ValueError:
            return str(root / "__forbidden__")

        return str(translated)

    def log_message(self, format: str, *args: object) -> None:
        pass


class WebServer:
    def __init__(self, host: str, port: int, html: Path) -> None:
        self.html = html.resolve()
        if not self.html.is_file():
            raise FileNotFoundError(f"Dashboard HTML file not found: {self.html}")

        if not 0 <= port <= 65535:
            raise ValueError(f"Invalid port: {port}")

        handler = type(
            "DashboardHandler",
            (DashboardHandler,),
            {"index_file": self.html.name},
        )

        self.httpd = ThreadingHTTPServer(
            (host, port),
            partial(handler, directory=str(self.html.parent)),
        )
        self.httpd.daemon_threads = True
        self.httpd.timeout = 0.25

        self.host = host
        self.port = self.httpd.server_address[1]

        if host in ("", "0.0.0.0"):
            self.host = "127.0.0.1"
        elif host == "::":
            self.host = "::1"
        if ":" in self.host and not self.host.startswith("["):
            self.host = f"[{self.host}]"

        self.thread: Thread | None = None
        self.stop_event = Event()
        self.lock = Lock()
        self.closed = False

    def run(self) -> None:
        with self.lock:
            if self.closed:
                raise RuntimeError("Cannot start a closed server.")

            if self.thread is not None and self.thread.is_alive():
                return

        self.stop_event.clear()

        self.thread = Thread(
            target=self.serve,
            name="Beʳᵗ · Simulation Engine",
            daemon=True,
        )
        self.thread.start()

    def serve(self) -> None:
        while not self.stop_event.is_set():
            self.httpd.handle_request()

    def wait(self, timeout: float | None = None) -> None:
        thread = self.thread

        if thread is not None:
            thread.join(timeout)

    def shutdown(self) -> None:
        with self.lock:
            if self.closed:
                return

            self.stop_event.set()
            thread = self.thread

        if thread is not None and thread.is_alive():
            thread.join()

        with self.lock:
            self.httpd.server_close()
            self.closed = True
            self.thread = None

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
