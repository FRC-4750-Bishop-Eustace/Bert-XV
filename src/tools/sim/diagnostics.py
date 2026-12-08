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

"""Health and wiring checks for the live simulation dashboard.

Diagnostics are read-only.  Every section is collected defensively so a single
broken robot attribute never prevents the rest of the report from rendering, and
the dashboard can tell an absent subsystem apart from a failing one.
"""

from __future__ import annotations

import time
from typing import Any

from commands2 import CommandScheduler
from wpilib import DriverStation, RobotController

from .controllers import ControllerManager
from .logs import LogStore
from .nt_bridge import NtBridge
from .settings import SettingsStore

__all__ = [
    "Check",
    "Diagnostics",
]

_STATUS_RANK = {"ok": 0, "info": 1, "warn": 2, "error": 3, "unknown": 4}


def _check(identifier: str, label: str, status: str, detail: str = "", category: str = "general") -> Check:
    return Check(
        id=identifier,
        label=label,
        status=status,
        detail=detail,
        category=category,
    )


class Check:
    """One diagnostic check row."""

    __slots__ = ("category", "detail", "id", "label", "status")

    def __init__(self, *, id: str, label: str, status: str, detail: str = "", category: str = "general") -> None:
        self.id = id
        self.label = label
        self.status = status if status in _STATUS_RANK else "unknown"
        self.detail = detail
        self.category = category

    def to_json(self) -> dict[str, str]:
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "category": self.category,
        }


class Diagnostics:
    """Gather a consistent, serialisable health report."""

    def __init__(
        self,
        settings: SettingsStore,
        runtime: Any,
        controllers: ControllerManager,
        nt: NtBridge,
        logs: LogStore,
    ) -> None:
        self.settings = settings
        self.runtime = runtime
        self.controllers = controllers
        self.nt = nt
        self.logs = logs
        self._started_at = time.monotonic()
        self._last_error = ""

    # ------------------------------------------------------------------
    # Collection
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Collect a full report; never raises for a broken robot."""

        try:
            runtime = self.runtime.snapshot()
        except Exception as error:  # pragma: no cover - defensive
            self._last_error = str(error)
            runtime = {"error": str(error)}

        try:
            controllers = self.controllers.snapshot()
        except Exception as error:  # pragma: no cover - defensive
            self._last_error = str(error)
            controllers = {"ports": [], "error": str(error)}

        try:
            nt = self.nt.snapshot()
        except Exception as error:  # pragma: no cover - defensive
            self._last_error = str(error)
            nt = {"topics": [], "choosers": [], "stats": {"error": str(error)}}

        try:
            log_stats = self.logs.stats()
        except Exception as error:  # pragma: no cover - defensive
            self._last_error = str(error)
            log_stats = {"error": str(error)}

        subsystems = self._subsystems()
        checks = self._checks(runtime, controllers, nt, log_stats, subsystems)
        error_count = sum(1 for check in checks if check.status == "error")
        warn_count = sum(1 for check in checks if check.status == "warn")

        return {
            "time": time.time(),
            "uptime": time.monotonic() - self._started_at,
            "runtime": runtime,
            "subsystems": subsystems,
            "controllers": controllers,
            "networktables": {
                "stats": nt.get("stats", {}),
                "topics": len(nt.get("topics", [])),
                "choosers": nt.get("choosers", []),
                "connections": nt.get("stats", {}).get("connections", 0),
            },
            "vision": self._vision(runtime),
            "halsim": self._halsim(),
            "logging": log_stats,
            "checks": [check.to_json() for check in checks],
            "summary": {
                "errors": error_count,
                "warnings": warn_count,
                "checks": len(checks),
                "status": "error" if error_count else ("warn" if warn_count else "ok"),
            },
            "error": self._last_error,
        }

    def _subsystems(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        scheduler = CommandScheduler.getInstance()
        registered = getattr(scheduler, "_subsystems", None)
        if registered is None:
            registered = []

        try:
            entries = list(registered)
        except TypeError:
            entries = []

        for subsystem in entries:
            try:
                rows.append(
                    {
                        "name": str(subsystem.getName()),
                        "type": type(subsystem).__name__,
                        "initialized": bool(getattr(subsystem, "initialized", False)),
                        "enabled": bool(getattr(subsystem, "enabled", True)),
                        "defaultCommand": self._command_name(scheduler.getDefaultCommand(subsystem)),
                        "currentCommand": self._command_name(subsystem.getCurrentCommand()),
                    }
                )
            except Exception:  # pragma: no cover - defensive
                continue

        rows.sort(key=lambda row: row["name"].casefold())
        return rows

    @staticmethod
    def _command_name(command: Any) -> str:
        if command is None:
            return ""
        try:
            return str(command.getName())
        except Exception:  # pragma: no cover - defensive
            return type(command).__name__

    def _vision(self, runtime: dict[str, Any]) -> dict[str, Any]:
        world = runtime.get("world") or {}
        cameras = world.get("cameras") or []
        visible = sum(len(camera.get("tags") or []) for camera in cameras)
        return {
            "cameras": len(cameras),
            "visibleTags": visible,
            "observations": cameras,
        }

    def _halsim(self) -> dict[str, Any]:
        try:
            can = RobotController.getCANStatus()
            can_usage = float(getattr(can, "percentBusUtilization", 0.0))
            can_tx = int(getattr(can, "txFullCount", 0))
        except Exception:  # pragma: no cover - defensive
            can_usage = 0.0
            can_tx = 0

        try:
            voltage = float(RobotController.getBatteryVoltage())
            temperature = float(RobotController.getCPUTemp())
            browned = bool(RobotController.isBrownedOut())
        except Exception:  # pragma: no cover - defensive
            voltage = 0.0
            temperature = 0.0
            browned = False

        connected = [port for port in range(6) if DriverStation.isJoystickConnected(port)]
        alliance = "blue"
        try:
            current = DriverStation.getAlliance()
            if current is not None and "red" in current.name.lower():
                alliance = "red"
        except Exception:  # pragma: no cover - pre-match HAL state
            pass

        return {
            "dsAttached": bool(DriverStation.isDSAttached()),
            "enabled": bool(DriverStation.isEnabled()),
            "mode": self._ds_mode(),
            "alliance": alliance,
            "voltage": voltage,
            "temperature": temperature,
            "brownedOut": browned,
            "canUtilization": can_usage,
            "canTxFull": can_tx,
            "joysticks": connected,
        }

    @staticmethod
    def _ds_mode() -> str:
        if DriverStation.isAutonomous():
            return "autonomous"
        if DriverStation.isTest():
            return "test"
        if DriverStation.isTeleop():
            return "teleop"
        return "disabled"

    def _checks(
        self,
        runtime: dict[str, Any],
        controllers: dict[str, Any],
        nt: dict[str, Any],
        logs: dict[str, Any],
        subsystems: list[dict[str, Any]],
    ) -> list[Check]:
        checks: list[Check] = []
        checks.extend(self._runtime_checks(runtime))
        checks.extend(self._controller_checks(controllers))
        checks.extend(self._nt_checks(nt))
        checks.extend(self._subsystem_checks(subsystems))
        checks.extend(self._log_checks(logs))
        checks.extend(self._halsim_checks(runtime.get("health") or {}))
        return checks

    @staticmethod
    def _runtime_checks(runtime: dict[str, Any]) -> list[Check]:
        checks: list[Check] = []
        if runtime.get("error"):
            checks.append(_check("runtime.error", "Robot runtime", "error", str(runtime["error"]), "runtime"))
        elif not runtime.get("started"):
            checks.append(_check("runtime.stopped", "Robot runtime", "warn", "Robot loop is not running", "runtime"))
        elif not runtime.get("ready"):
            checks.append(_check("runtime.initializing", "Robot runtime", "info", "Waiting for subsystems", "runtime"))
        elif not runtime.get("robotAlive"):
            checks.append(
                _check("runtime.thread", "Robot thread", "error", "Robot thread stopped unexpectedly", "runtime")
            )
        else:
            checks.append(
                _check("runtime.ok", "Robot runtime", "ok", f"Loop {runtime.get('loopHz', 0):.1f} Hz", "runtime")
            )

        if runtime.get("kind"):
            checks.append(
                _check(
                    "runtime.drivetrain",
                    "Drivetrain",
                    "ok",
                    f"{runtime.get('kind', 'unknown')} · {runtime.get('modules', 0)} modules",
                    "runtime",
                )
            )
        else:
            checks.append(_check("runtime.drivetrain", "Drivetrain", "warn", "No drivetrain detected", "runtime"))

        return checks

    @staticmethod
    def _controller_checks(controllers: dict[str, Any]) -> list[Check]:
        checks: list[Check] = []
        ports = controllers.get("ports") or []
        active = [port for port in ports if port.get("active")]
        if not ports:
            checks.append(_check("controllers.none", "Controllers", "warn", "No controller provider", "controllers"))
        elif not active:
            checks.append(
                _check("controllers.idle", "Controllers", "warn", "Every controller is disabled", "controllers")
            )
        else:
            checks.append(
                _check(
                    "controllers.active",
                    "Controllers",
                    "ok",
                    f"{len(active)} active · {len(controllers.get('connectedPorts') or [])} connected",
                    "controllers",
                )
            )

        for port in ports:
            if port.get("mode") == "physical" and not port.get("hostConnected"):
                checks.append(
                    _check(
                        f"controllers.p{port.get('port')}",
                        f"Controller {port.get('port')}",
                        "warn",
                        "Physical mode waiting for a host gamepad",
                        "controllers",
                    )
                )
            if port.get("error"):
                checks.append(
                    _check(
                        f"controllers.p{port.get('port')}.error",
                        f"Controller {port.get('port')}",
                        "error",
                        str(port["error"]),
                        "controllers",
                    )
                )
        return checks

    @staticmethod
    def _nt_checks(nt: dict[str, Any]) -> list[Check]:
        stats = nt.get("stats") or {}
        checks: list[Check] = []
        if stats.get("error"):
            checks.append(_check("nt.error", "NetworkTables", "warn", str(stats["error"]), "networktables"))
        else:
            checks.append(
                _check(
                    "nt.ok",
                    "NetworkTables",
                    "ok",
                    f"{len(nt.get('topics') or [])} topics · {stats.get('connections', 0)} connections",
                    "networktables",
                )
            )
        if stats.get("serverRunning"):
            checks.append(
                _check("nt.server", "NT server", "ok", f"Listening on port {stats.get('port', 5810)}", "networktables")
            )
        else:
            checks.append(_check("nt.server", "NT server", "warn", "Server not running", "networktables"))
        return checks

    @staticmethod
    def _subsystem_checks(subsystems: list[dict[str, Any]]) -> list[Check]:
        checks: list[Check] = []
        for subsystem in subsystems:
            if not subsystem.get("initialized"):
                status = "warn"
                detail = "Not initialized yet"
            elif not subsystem.get("enabled"):
                status = "warn"
                detail = "Disabled"
            else:
                status = "ok"
                detail = subsystem.get("currentCommand") or subsystem.get("defaultCommand") or "Idle"
            checks.append(
                _check(
                    f"subsystem.{subsystem.get('name')}",
                    str(subsystem.get("name")),
                    status,
                    detail,
                    "subsystems",
                )
            )
        if not subsystems:
            checks.append(_check("subsystem.none", "Subsystems", "warn", "No subsystems registered", "subsystems"))
        return checks

    @staticmethod
    def _log_checks(logs: dict[str, Any]) -> list[Check]:
        checks: list[Check] = []
        levels = logs.get("levels") or {}
        errors = int(levels.get("ERROR", 0)) + int(levels.get("FATAL", 0))
        if errors:
            checks.append(_check("logs.errors", "Log health", "error", f"{errors} error records", "logging"))
        else:
            checks.append(_check("logs.ok", "Log health", "ok", f"{logs.get('buffered', 0)} buffered", "logging"))
        return checks

    def _halsim_checks(self, health: dict[str, Any]) -> list[Check]:
        checks: list[Check] = []
        halsim = self._halsim()
        if halsim["dsAttached"]:
            checks.append(_check("halsim.ds", "Driver station", "ok", "Attached", "halsim"))
        else:
            checks.append(_check("halsim.ds", "Driver station", "warn", "Not attached", "halsim"))

        if halsim["brownedOut"]:
            checks.append(_check("halsim.brownout", "Power", "error", "Brownout detected", "halsim"))
        elif halsim["voltage"] and halsim["voltage"] < 10.0:
            checks.append(_check("halsim.voltage", "Power", "warn", f"{halsim['voltage']:.2f} V", "halsim"))
        else:
            checks.append(_check("halsim.voltage", "Power", "ok", f"{halsim['voltage']:.2f} V", "halsim"))

        if health.get("fatal"):
            checks.append(_check("halsim.fatal", "Robot health", "error", "Fatal fault latched", "halsim"))

        if halsim["canUtilization"] >= 85.0:
            checks.append(_check("halsim.can", "CAN bus", "warn", f"{halsim['canUtilization']:.1f}% used", "halsim"))
        else:
            checks.append(_check("halsim.can", "CAN bus", "ok", f"{halsim['canUtilization']:.1f}% used", "halsim"))
        return checks
