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

"""NetworkTables discovery, editing and SendableChooser support.

The robot writes SmartDashboard values through the normal WPILib publishing
path.  The dashboard reads the same in-process NetworkTables instance, so no
extra bridge or dependency is required.  An NT4 server is started so external
tools such as OutlineViewer or Elastic can connect at the same time.
"""

from __future__ import annotations

import base64
import contextlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Final

import ntcore
from utils import Logger
from wpilib.simulation import SendableChooserSim

__all__ = [
    "NtBridge",
    "NtTopic",
]

_NT_PORT: Final = 5810
_CHOOSER_SUFFIXES: Final = ("options", "selected", "active", "default")
_READ_LIMIT: Final = 20_000


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return {"__raw__": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


@dataclass(slots=True)
class NtTopic:
    """One discovered NetworkTables topic."""

    name: str
    type: str
    value: Any
    last_change: float = 0.0
    properties: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "value": self.value,
            "lastChange": self.last_change,
            "properties": self.properties,
        }


class NtBridge:
    """Read and write the robot's in-process NetworkTables instance."""

    def __init__(self, logger: Logger) -> None:
        self.logger = logger.Child("networktables")
        self.instance = ntcore.NetworkTableInstance.getDefault()
        self._lock = threading.RLock()
        self._server_started = False
        self._started_at = time.monotonic()
        self._last_error = ""
        self._chooser_cache: dict[str, SendableChooserSim] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._server_started:
                return
            try:
                self.instance.startServer()
                self._server_started = True
                self.logger.Info("NetworkTables server started", port=_NT_PORT)
            except Exception as error:  # pragma: no cover - version/state dependent
                self._last_error = str(error)
                self.logger.Warning("Could not start NetworkTables server", error=str(error))

            with contextlib.suppress(Exception):
                self.instance.flush()

    def stop(self) -> None:
        with self._lock:
            self._chooser_cache.clear()
            with contextlib.suppress(Exception):
                self.instance.flush()
            self._server_started = False

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def _safe_entry_value(self, name: str) -> Any:
        try:
            entry = self.instance.getEntry(name)
            return _json_value(entry.value)
        except Exception:
            return None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            try:
                infos = self.instance.getTopicInfo()
            except Exception as error:  # pragma: no cover - defensive
                self._last_error = str(error)
                return {"topics": [], "choosers": [], "stats": self.stats(), "error": str(error)}

            topics: list[NtTopic] = []
            values: dict[str, Any] = {}
            try:
                for info in infos[:_READ_LIMIT]:
                    name = str(info.name)
                    type_name = str(info.type_str)
                    value = self._safe_entry_value(name)
                    values[name] = value
                    try:
                        last_change = float(self.instance.getEntry(name).getLastChange()) / 1_000_000.0
                    except Exception:
                        last_change = 0.0
                    raw_properties = getattr(info, "properties", None)
                    properties = (
                        {str(key): _json_value(item) for key, item in raw_properties.items()}
                        if isinstance(raw_properties, dict)
                        else {}
                    )
                    topics.append(
                        NtTopic(
                            name=name,
                            type=type_name,
                            value=value,
                            last_change=last_change,
                            properties=properties,
                        )
                    )
            except Exception as error:  # pragma: no cover - defensive
                self._last_error = str(error)

            topics.sort(key=lambda topic: topic.name)
            choosers = self._collect_choosers(values)

            return {
                "topics": [topic.to_json() for topic in topics],
                "choosers": choosers,
                "stats": self.stats(),
                "error": self._last_error,
            }

    def _collect_choosers(self, values: dict[str, Any]) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for name, value in values.items():
            parts = name.rsplit("/", 1)
            if len(parts) != 2 or parts[1] not in _CHOOSER_SUFFIXES:
                continue
            base, suffix = parts
            groups.setdefault(base, {})[suffix] = value

        choosers: list[dict[str, Any]] = []
        for base, entries in sorted(groups.items()):
            options = entries.get("options")
            if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
                continue
            selected = entries.get("selected")
            active = entries.get("active")
            default = entries.get("default")
            choosers.append(
                {
                    "path": base,
                    "title": base.rsplit("/", 1)[-1],
                    "options": list(options),
                    "selected": selected if isinstance(selected, str) else None,
                    "active": active if isinstance(active, str) else None,
                    "default": default if isinstance(default, str) else None,
                }
            )
        return choosers

    def read(self, name: str) -> Any:
        with self._lock:
            return self._safe_entry_value(name)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def write(self, name: str, value_type: str, value: Any) -> None:
        if not name.startswith("/"):
            raise ValueError("NetworkTables names must start with '/'")

        normalized = value_type.strip().lower()
        with self._lock:
            entry = self.instance.getEntry(name)
            if normalized == "boolean":
                entry.setBoolean(bool(value))
            elif normalized == "int":
                entry.setInteger(int(value))
            elif normalized == "double":
                entry.setDouble(float(value))
            elif normalized == "float":
                entry.setFloat(float(value))
            elif normalized == "string":
                entry.setString(str(value))
            elif normalized == "boolean[]":
                entry.setBooleanArray([bool(item) for item in _as_list(value)])
            elif normalized == "int[]":
                entry.setIntegerArray([int(item) for item in _as_list(value)])
            elif normalized == "double[]":
                entry.setDoubleArray([float(item) for item in _as_list(value)])
            elif normalized == "float[]":
                entry.setFloatArray([float(item) for item in _as_list(value)])
            elif normalized == "string[]":
                entry.setStringArray([str(item) for item in _as_list(value)])
            elif normalized == "raw":
                entry.setRaw(bytes(value))
            else:
                raise ValueError(f"Unsupported NetworkTables type '{value_type}'")

            self.instance.flush()

    def select_chooser(self, path: str, selected: str) -> bool:
        """Select an option on a robot SendableChooser.

        ``SendableChooserSim`` writes through the same HAL-backed chooser
        mechanism the robot uses.  Writing the ``selected`` topic directly is a
        best-effort fallback for custom choosers that are not WPILib
        ``SendableChooser`` objects.
        """

        with self._lock:
            try:
                chooser = self._chooser_cache.get(path)
                if chooser is None:
                    chooser = SendableChooserSim(path)
                    self._chooser_cache[path] = chooser
                chooser.setSelected(str(selected))
                self.instance.flush()
                return True
            except Exception as error:
                self._last_error = str(error)
                try:
                    self.instance.getEntry(f"{path}/selected").setString(str(selected))
                    self.instance.flush()
                    return True
                except Exception as fallback_error:
                    self._last_error = str(fallback_error)
                    self.logger.Warning(
                        "Could not select chooser option",
                        path=path,
                        option=selected,
                        error=str(fallback_error),
                    )
                    return False

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------

    def connections(self) -> list[dict[str, Any]]:
        with self._lock:
            try:
                raw = self.instance.getConnections()
            except Exception:
                return []

            result: list[dict[str, Any]] = []
            for connection in raw:
                result.append(
                    {
                        "id": str(getattr(connection, "remote_id", "")),
                        "ip": str(getattr(connection, "remote_ip", "")),
                        "port": int(getattr(connection, "remote_port", 0)),
                        "protocol": int(getattr(connection, "protocol_version", 0)),
                        "lastUpdate": float(getattr(connection, "last_update", 0)),
                    }
                )
            return result

    def stats(self) -> dict[str, Any]:
        try:
            mode = self.instance.getNetworkMode()
        except Exception:
            mode = 0

        try:
            connected = bool(self.instance.isConnected())
        except Exception:
            connected = False

        return {
            "serverRunning": self._server_started,
            "connected": connected,
            "mode": int(mode) if isinstance(mode, int) else str(mode),
            "port": _NT_PORT,
            "uptime": time.monotonic() - self._started_at,
            "connections": len(self.connections()),
            "error": self._last_error,
        }

    def flush(self) -> None:
        with self._lock, contextlib.suppress(Exception):
            self.instance.flush()


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return [value]
