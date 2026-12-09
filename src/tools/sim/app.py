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

"""Application wiring for the simulation dashboard.

This module composes the persistent settings, log capture, controller manager,
NetworkTables bridge, robot runtime, diagnostics and web server.  It also owns
the WebSocket protocol: the browser sends small JSON actions and receives
``hello``/``state``/``nt``/``logs``/``diagnostics`` frames.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import sys
import threading
import time
import webbrowser
from argparse import ArgumentParser
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .profile import resolve_profile
from .server import WebServer

if TYPE_CHECKING:
    from .controllers import ControllerManager
    from .diagnostics import Diagnostics
    from .logs import LogStore
    from .nt_bridge import NtBridge
    from .runtime import RobotRuntime
    from .server import WebSocketClient
    from .settings import SettingsStore

__all__ = [
    "Application",
    "main",
]

APP_VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[3]
MAIN_PY = ROOT / "src" / "main" / "py"
DEPLOY_DIR = ROOT / "src" / "main" / "deploy"
DASHBOARD_DIR = ROOT / "src" / "tools" / "sim" / "dashboard"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _prepare_environment(profile: str, *, configure_wpilib: bool = True) -> None:
    """Patch the deploy directory before any robot module is imported."""

    for entry in (str(ROOT), str(MAIN_PY)):
        if entry not in sys.path:
            sys.path.insert(0, entry)

    os.environ["BERTXV_PROFILE"] = profile

    if configure_wpilib:
        import wpilib

        wpilib.getDeployDirectory = lambda: str(DEPLOY_DIR)


def _format_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="python -m src.tools.sim",
        description="RobotPy simulation dashboard for the Beʳᵗ XV robot.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5800, help="HTTP port (default: 5800)")
    parser.add_argument("--profile", default="", help="Initial robot profile (default: persisted profile)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the dashboard in a browser")
    parser.add_argument("--no-robot", action="store_true", help="Start the dashboard without the robot loop")
    return parser


def _open_browser(url: str) -> None:
    time.sleep(0.8)
    with contextlib.suppress(Exception):
        webbrowser.open(url, new=2)


@dataclass(slots=True)
class _ClientState:
    log_seq: int = 0


class Application:
    """Bridge the web layer to the robot runtime."""

    def __init__(
        self,
        settings: SettingsStore,
        logger: Any,
        controllers: ControllerManager,
        nt: NtBridge,
        logs: LogStore,
        runtime: RobotRuntime,
        diagnostics: Diagnostics,
    ) -> None:
        self.settings = settings
        self.logger = logger.Child("dashboard")
        self.controllers = controllers
        self.nt = nt
        self.logs = logs
        self.runtime = runtime
        self.diagnostics = diagnostics

        self._clients: dict[WebSocketClient, _ClientState] = {}
        self._clients_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._vision: tuple[float, float] = self._vision_from_settings()
        self._started_at = time.monotonic()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._broadcast_loop, name="Beʳᵗ · Dashboard Push", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._thread = None

        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            client.close()

    # ------------------------------------------------------------------
    # Client management
    # ------------------------------------------------------------------

    def on_client(self, client: WebSocketClient) -> None:
        state = _ClientState(log_seq=self.logs.sequence)
        with self._clients_lock:
            self._clients[client] = state

        self.logger.Debug("Dashboard connected", address=str(client.address))
        client.send_json(self._hello())

    def on_client_closed(self, client: WebSocketClient) -> None:
        with self._clients_lock:
            self._clients.pop(client, None)
        self.logger.Debug("Dashboard disconnected", address=str(client.address))

    def _hello(self) -> dict[str, Any]:
        return {
            "type": "hello",
            "version": APP_VERSION,
            "time": time.time(),
            "settings": self.settings.data,
            "field": self.runtime.field_json(),
            "runtime": self.runtime.snapshot(),
            "controllers": self.controllers.snapshot(),
            "nt": self.nt.snapshot(),
            # Always deliver every level; the dashboard filters severity
            # locally so lowering the threshold can reveal older records.
            "logs": self.logs.latest(3000, threshold="TRACE"),
            "diagnostics": self.diagnostics.snapshot(),
            "meta": {
                "app": APP_VERSION,
                "python": platform.python_version(),
                "platform": platform.system(),
                "pid": os.getpid(),
                "uptime": time.monotonic() - self._started_at,
                "profiles": self._profiles(),
                "settingsPath": str(self.settings.path),
                "telemetryDir": str(getattr(self.runtime, "telemetry_dir", "")),
            },
        }

    @staticmethod
    def _profiles() -> list[str]:
        root = DEPLOY_DIR / "profiles"
        try:
            return sorted(entry.name for entry in root.iterdir() if entry.is_dir())
        except OSError:
            return ["default"]

    # ------------------------------------------------------------------
    # Inbound messages
    # ------------------------------------------------------------------

    def on_message(self, client: WebSocketClient, text: str) -> None:
        try:
            message = json.loads(text)
        except json.JSONDecodeError:
            client.send_json({"type": "error", "message": "Invalid JSON"})
            return

        if not isinstance(message, dict):
            client.send_json({"type": "error", "message": "Expected a JSON object"})
            return

        try:
            self._dispatch(client, message)
        except Exception as error:  # pragma: no cover - defensive
            self.logger.Except("Dashboard action failed", error, action=message.get("action"))
            client.send_json(
                {
                    "type": "error",
                    "action": message.get("action"),
                    "id": message.get("id"),
                    "message": str(error),
                }
            )

    def _dispatch(self, client: WebSocketClient, message: dict[str, Any]) -> None:
        action = str(message.get("action", "")).strip()
        request_id = message.get("id")

        if action == "ping":
            client.send_json({"type": "pong", "t": message.get("t"), "server": time.time()})
        elif action == "hello":
            client.send_json(self._hello())
        elif action == "settings.update":
            patch = message.get("patch")
            if not isinstance(patch, dict):
                raise ValueError("settings.update requires an object 'patch'")
            data = self.settings.update(patch)
            self.apply_settings(data)
            self._broadcast_settings(data)
        elif action == "settings.reset":
            data = self.settings.reset()
            self.apply_settings(data)
            self._broadcast_settings(data)
        elif action == "settings.save":
            self.settings.flush()
        elif action == "runtime.mode":
            self.runtime.set_mode(str(message.get("mode", "disabled")), enabled=message.get("enabled"))
            self._push_state()
        elif action == "runtime.enabled":
            self.runtime.set_enabled(bool(message.get("enabled")))
            self._push_state()
        elif action == "runtime.alliance":
            self.runtime.set_alliance(str(message.get("alliance", "blue")), int(message.get("station", 1)))
            self.settings.update(
                {
                    "alliance": str(message.get("alliance", "blue")),
                    "station": int(message.get("station", 1)),
                }
            )
            self._push_state()
        elif action == "runtime.pose":
            pose = message.get("pose")
            if isinstance(pose, (list, tuple)) and len(pose) >= 3:
                from wpimath.geometry import Pose2d, Rotation2d, Translation2d

                target = Pose2d(
                    Translation2d(float(pose[0]), float(pose[1])),
                    Rotation2d.fromDegrees(float(pose[2])),
                )
                self.runtime.reset_pose(target)
            else:
                self.runtime.reset_pose()
            self._push_state()
        elif action == "runtime.profile":
            profile = str(message.get("profile", "")).strip()
            if not profile:
                raise ValueError("runtime.profile requires a profile name")
            self.runtime.set_profile(profile)
            self._push_state()
        elif action == "runtime.restart":
            self.runtime.restart()
            self._push_state()
        elif action == "runtime.simRate":
            self.runtime.set_sim_rate(float(message.get("rate", 50)))
            self._push_state()
        elif action == "replay.load":
            name = str(message.get("name", message.get("path", ""))).strip()
            if not name:
                raise ValueError("replay.load requires a session 'name'")
            self.runtime.load_replay(name)
            client.send_json({"type": "ack", "id": request_id, "action": action})
            self._push_state()
        elif action == "replay.unload":
            self.runtime.unload_replay()
            client.send_json({"type": "ack", "id": request_id, "action": action})
            self._push_state()
        elif action == "replay.play":
            self.runtime.replay_set_playing(bool(message.get("playing", False)))
            self._push_state()
        elif action == "replay.seek":
            self.runtime.replay_seek(float(message.get("t", 0.0)))
            self._push_state()
        elif action == "replay.rate":
            self.runtime.replay_set_rate(float(message.get("rate", 1.0)))
            self._push_state()
        elif action == "replay.resim":
            self.runtime.replay_set_resim(bool(message.get("enabled", False)))
            client.send_json({"type": "ack", "id": request_id, "action": action})
            self._push_state()
        elif action == "replay.files":
            client.send_json({"type": "ack", "id": request_id, "action": action, "files": self.runtime.replay_files()})
        elif action == "vision.configure":
            fov = float(message.get("fov", 70.0))
            max_distance = float(message.get("maxDistance", 8.0))
            self.runtime.configure_vision(fov, max_distance)
            self._vision = (fov, max_distance)
            self._push_state()
        elif action == "controller.configure":
            port = int(message.get("port", -1))
            patch = message.get("patch")
            if not isinstance(patch, dict):
                raise ValueError("controller.configure requires an object 'patch'")
            self.controllers.configure(port, patch)
            self._broadcast_controllers()
            self.settings.update({"controllers": {str(port): self.controllers.port_state(port)["config"]}})
        elif action == "controller.input":
            port = int(message.get("port", -1))
            self.controllers.apply_input(
                port,
                axes=message.get("axes"),
                buttons=message.get("buttons"),
                povs=message.get("povs"),
                connected=message.get("connected"),
                name=message.get("name"),
            )
        elif action == "nt.write":
            name = str(message.get("name", ""))
            value_type = str(message.get("valueType", message.get("type", "double")))
            self.nt.write(name, value_type, message.get("value"))
            client.send_json({"type": "ack", "id": request_id, "action": action})
            self._push_nt()
        elif action == "nt.chooser":
            path = str(message.get("path", ""))
            selected = str(message.get("value", ""))
            ok = self.nt.select_chooser(path, selected)
            if path.rsplit("/", 1)[-1].casefold() == "profile choices" or "profile" in path.casefold():
                self.runtime.set_profile(selected)
            client.send_json({"type": "ack", "id": request_id, "action": action, "ok": ok})
            self._push_nt()
            self._push_state()
        elif action == "nt.refresh":
            client.send_json({"type": "nt", **self.nt.snapshot()})
        elif action == "logs.filter":
            # The server streams every level and the client filters locally,
            # so there is no server-side state to change here.
            client.send_json({"type": "ack", "id": request_id, "action": action})
        elif action == "logs.clear":
            self.logs.clear()
            with self._clients_lock:
                for state in self._clients.values():
                    state.log_seq = self.logs.sequence
            self._broadcast({"type": "logs.reset", "sequence": self.logs.sequence})
        elif action == "logs.history":
            result = self.logs.records_since(
                0,
                threshold=str(message.get("threshold", "INFO")),
                search=str(message.get("search", "")),
                tags=message.get("tags") if isinstance(message.get("tags"), list) else None,
                limit=int(message.get("limit", 4000)),
            )
            client.send_json({"type": "logs.history", "id": request_id, **result})
        elif action == "diagnostics.refresh":
            client.send_json({"type": "diagnostics", **self.diagnostics.snapshot()})
        elif action == "ui.notify":
            pass
        else:
            raise ValueError(f"Unknown action '{action}'")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def _vision_from_settings(self) -> tuple[float, float]:
        vision = self.settings.get("vision", {}) or {}
        try:
            return (float(vision.get("fov", 70.0)), float(vision.get("maxDistance", 8.0)))
        except (TypeError, ValueError):
            return (70.0, 8.0)

    def apply_settings(self, data: dict[str, Any]) -> None:
        """Apply persisted settings to the runtime before it starts."""

        try:
            rate = float(data.get("simRate", 50))
            if abs(self.runtime.sim_rate - rate) >= 0.5:
                self.runtime.set_sim_rate(rate)
        except (TypeError, ValueError):
            pass

        try:
            alliance = str(data.get("alliance", "blue"))
            station = int(data.get("station", 1))
            if alliance in ("blue", "red") and (alliance != self.runtime.alliance or station != self.runtime.station):
                self.runtime.set_alliance(alliance, station)
        except (TypeError, ValueError):
            pass

        vision = data.get("vision") or {}
        try:
            pair = (float(vision.get("fov", 70.0)), float(vision.get("maxDistance", 8.0)))
        except (TypeError, ValueError):
            pair = (70.0, 8.0)
        if pair != self._vision:
            self.runtime.configure_vision(*pair)
            self._vision = pair

        profile = str(data.get("profile", "")).strip()
        if profile and profile != self.runtime.profile:
            self.runtime.set_profile(profile)

        controllers = data.get("controllers")
        if isinstance(controllers, dict):
            self.controllers.apply_settings(controllers)

        level = str(data.get("logLevel", "INFO")).upper()
        if level in ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"):
            self.logs.set_threshold(level)

    # ------------------------------------------------------------------
    # Outbound frames
    # ------------------------------------------------------------------

    def _broadcast_loop(self) -> None:
        last_state = last_nt = last_diag = last_logs = 0.0
        while not self._stop.is_set():
            with self._clients_lock:
                clients = list(self._clients.items())

            if clients:
                now = time.monotonic()
                if now - last_state >= 0.05:
                    self._broadcast(self._state_frame(), clients=clients)
                    last_state = now
                if now - last_nt >= 0.5:
                    self._broadcast(self._nt_frame(), clients=clients)
                    last_nt = now
                if now - last_diag >= 1.0:
                    self._broadcast(self._diagnostics_frame(), clients=clients)
                    last_diag = now
                if now - last_logs >= 0.15:
                    for client, state in clients:
                        client.send_json(self._logs_frame(state))
                    last_logs = now

            self._stop.wait(0.02)

    def _state_frame(self) -> dict[str, Any]:
        return {
            "type": "state",
            "time": time.time(),
            "runtime": self.runtime.snapshot(),
            "controllers": self.controllers.snapshot(),
        }

    def _nt_frame(self) -> dict[str, Any]:
        return {"type": "nt", "time": time.time(), **self.nt.snapshot()}

    def _diagnostics_frame(self) -> dict[str, Any]:
        return {"type": "diagnostics", "time": time.time(), **self.diagnostics.snapshot()}

    def _logs_frame(self, state: _ClientState) -> dict[str, Any]:
        result = self.logs.records_since(state.log_seq, threshold="TRACE", limit=1500)
        state.log_seq = result["sequence"]
        return {"type": "logs", **result}

    def _push_state(self) -> None:
        self._broadcast(self._state_frame())

    def _push_nt(self) -> None:
        self._broadcast(self._nt_frame())

    def _broadcast_settings(self, data: dict[str, Any]) -> None:
        self._broadcast({"type": "settings", "settings": data})

    def _broadcast_controllers(self) -> None:
        self._broadcast({"type": "controllers", "controllers": self.controllers.snapshot()})

    def _broadcast(
        self, payload: dict[str, Any], *, clients: list[tuple[WebSocketClient, _ClientState]] | None = None
    ) -> None:
        if clients is None:
            with self._clients_lock:
                clients = list(self._clients.items())
        for client, _ in clients:
            client.send_json(payload)

    # ------------------------------------------------------------------
    # HTTP API
    # ------------------------------------------------------------------

    def http_api(self, path: str, query: dict[str, list[str]]) -> tuple[bytes, str]:
        if path == "/api/health":
            return (
                json.dumps({"ok": True, "version": APP_VERSION, "time": time.time()}).encode("utf-8"),
                "application/json",
            )
        if path == "/api/field":
            return (json.dumps(self.runtime.field_json()).encode("utf-8"), "application/json")
        if path == "/api/settings":
            return (json.dumps(self.settings.data).encode("utf-8"), "application/json")
        if path == "/api/state":
            return (json.dumps(self.runtime.snapshot()).encode("utf-8"), "application/json")
        if path == "/api/nt":
            return (json.dumps(self.nt.snapshot()).encode("utf-8"), "application/json")
        if path == "/api/profiles":
            return (json.dumps({"profiles": self._profiles()}).encode("utf-8"), "application/json")
        if path == "/api/replay/files":
            payload = {"files": self.runtime.replay_files(), "telemetryDir": str(self.runtime.telemetry_dir)}
            return (json.dumps(payload).encode("utf-8"), "application/json")
        if path == "/api/logs":
            return self._logs_export(query)
        raise KeyError(path)

    def _logs_export(self, query: dict[str, list[str]]) -> tuple[bytes, str]:
        def first(key: str, default: str = "") -> str:
            values = query.get(key)
            return values[0] if values else default

        threshold = first("threshold", "TRACE").upper()
        search = first("search", "")
        tags = [tag.strip() for tag in first("tags", "").split(",") if tag.strip()] or None
        result = self.logs.records_since(0, threshold=threshold, search=search, tags=tags, limit=50_000)
        records = result["records"]
        if first("format", "text").lower() == "json":
            return (self.logs.export_json(records), "application/json")
        return (self.logs.export_text(records), "text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _print_rule(title: str) -> None:
    print("")
    print(title)
    print("─" * 38)


def main(argv: list[str] | None = None) -> int:
    args = _format_parser().parse_args(argv)

    _print_rule("Beʳᵗ XV · Simulation Dashboard")

    profile = resolve_profile(args.profile)
    _prepare_environment(profile, configure_wpilib=not args.no_robot)

    # The runtime modules import the robot project, so they must be loaded only
    # after the deploy directory has been redirected.
    from utils import Logger, LogLevel

    from .controllers import ControllerManager
    from .diagnostics import Diagnostics
    from .logs import LogStore
    from .nt_bridge import NtBridge
    from .runtime import RobotRuntime
    from .settings import SettingsStore

    settings = SettingsStore()
    logs = LogStore(threshold=str(settings.get("logLevel", "INFO")))
    logger = Logger("sim", level=LogLevel.INFO, log_file=False)

    controllers = ControllerManager(settings, logger)
    nt = NtBridge(logger)
    runtime = RobotRuntime(settings, logger, controllers, nt)
    diagnostics = Diagnostics(settings, runtime, controllers, nt, logs)
    app = Application(settings, logger, controllers, nt, logs, runtime, diagnostics)
    app.apply_settings(settings.data)
    settings.update({"profile": profile})
    runtime.set_profile(profile)

    robot_started = False
    if args.no_robot:
        print("Robot runtime disabled (--no-robot)")
    else:
        print(f"Starting robot runtime with profile '{profile}'…")
        try:
            nt.start()
            robot_started = runtime.start(wait=True, timeout=30.0)
        except Exception as error:
            logger.Except("Failed to start the robot runtime", error)
            robot_started = False

        if robot_started:
            print("Robot runtime started")
        else:
            print("Robot runtime did not become ready; check the dashboard diagnostics")

    server = WebServer(args.host, args.port, DASHBOARD_DIR, app)
    app.start()
    server.run()

    _print_rule("Dashboard")
    print(f"  URL: {server.get_url()}")
    print(f"  NetworkTables server port: {nt.stats().get('port', 5810)}")
    if args.no_browser:
        print(f"  Automatic page opening disabled, open {server.get_url()} in your browser")
    else:
        print("  Opening dashboard in your browser…")
        threading.Thread(target=_open_browser, args=(server.get_url(),), name="Dashboard Browser", daemon=True).start()

    _print_rule("Simulation running")
    print("Press CTRL+C to stop the simulation")

    stop = threading.Event()
    try:
        stop.wait()
    except KeyboardInterrupt:
        print("")
        _print_rule("Shutting down")

    print("  Stopping dashboard…")
    app.stop()
    server.shutdown()

    if robot_started:
        print("  Stopping robot runtime…")
        with contextlib.suppress(Exception):
            runtime.stop()

    with contextlib.suppress(Exception):
        nt.stop()
    with contextlib.suppress(Exception):
        logs.close()
    with contextlib.suppress(Exception):
        settings.close()
    with contextlib.suppress(Exception):
        logger.Close()

    print("Done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
