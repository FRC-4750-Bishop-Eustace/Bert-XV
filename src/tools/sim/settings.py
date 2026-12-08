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

"""Persistent dashboard settings.

Settings are intentionally stored as plain JSON so a user can inspect, copy or
delete the file without special tooling.  Writes are atomic and debounced so
dragging a splitter does not hammer the disk.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, cast

from platformdirs import user_config_path

DEFAULT_SETTINGS: dict[str, Any] = {
    "version": 1,
    "theme": "dark",
    "viewMode": "2d",
    "view": "field",
    "alliance": "blue",
    "station": 1,
    "profile": "default",
    "simRate": 50,
    "logLevel": "INFO",
    "autoScrollLogs": True,
    "sidebarCollapsed": False,
    "layout": {
        "fieldDrawer": 336,
        "fieldSplit": 0.5,
        "ntCatalog": 320,
        "diagnosticsColumns": 3,
    },
    "nt": {
        "tabs": [],
        "activeTab": None,
    },
    "controllers": {},
    "vision": {
        "fov": 70.0,
        "maxDistance": 8.0,
    },
    "camera": {
        "mode": "orbit",
        "perspective": "driver",
    },
}

_SETTINGS_PATH_OVERRIDE = "BERTXV_SIM_SETTINGS"


def _config_path() -> Path:
    override = os.environ.get(_SETTINGS_PATH_OVERRIDE, "").strip()
    if override:
        return Path(override).expanduser()
    return user_config_path("Bert", appauthor=False) / "simulation" / "settings.json"


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in patch.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = _deep_merge(current, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _json_safe(value: Any) -> Any:
    """Return a JSON-serializable copy of ``value``."""

    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return str(value)
    return copy.deepcopy(value)


class SettingsStore:
    """Thread-safe, atomically persisted settings store."""

    def __init__(self, path: Path | None = None, *, save_debounce: float = 0.35) -> None:
        self.path = (path or _config_path()).expanduser()
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        self._dirty = False
        self._last_save = 0.0
        self._save_debounce = save_debounce
        self._closed = False
        self.load()

    # ------------------------------------------------------------------
    # Loading and saving
    # ------------------------------------------------------------------

    def load(self) -> dict[str, Any]:
        with self._lock:
            data: dict[str, Any] = {}
            try:
                raw = self.path.read_text(encoding="utf-8")
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    data = cast(dict[str, Any], loaded)
                else:
                    self._quarantine("settings file does not contain an object")
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as error:
                self._quarantine(str(error))

            self._data = _deep_merge(DEFAULT_SETTINGS, data)
            self._sanitize()
            self._dirty = False
            return copy.deepcopy(self._data)

    def _quarantine(self, reason: str) -> None:
        with contextlib.suppress(OSError):
            self.path.with_suffix(self.path.suffix + ".corrupt").write_text(
                f"Invalid settings: {reason}\n", encoding="utf-8"
            )

    def _sanitize(self) -> None:
        theme = self._data.get("theme")
        if theme not in ("dark", "light", "system"):
            self._data["theme"] = "dark"

        view = self._data.get("view")
        if view not in ("field", "controllers", "nt", "logs", "diagnostics", "settings"):
            self._data["view"] = "field"

        view_mode = self._data.get("viewMode")
        if view_mode not in ("2d", "3d", "split"):
            self._data["viewMode"] = "2d"

        alliance = self._data.get("alliance")
        if alliance not in ("blue", "red"):
            self._data["alliance"] = "blue"

        try:
            station = int(self._data.get("station", 1))
        except (TypeError, ValueError):
            station = 1
        self._data["station"] = max(1, min(3, station))

        try:
            sim_rate = float(self._data.get("simRate", 50))
        except (TypeError, ValueError):
            sim_rate = 50.0
        self._data["simRate"] = max(10.0, min(120.0, sim_rate))

        profile = self._data.get("profile")
        self._data["profile"] = profile.strip() if isinstance(profile, str) and profile.strip() else "default"

        level = self._data.get("logLevel")
        if level not in ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"):
            self._data["logLevel"] = "INFO"

        layout = self._data.setdefault("layout", {})
        if not isinstance(layout, dict):
            layout = {}
            self._data["layout"] = layout
        for key, default, low, high in (
            ("fieldDrawer", 336, 240, 720),
            ("fieldSplit", 0.5, 0.2, 0.8),
            ("ntCatalog", 320, 220, 720),
            ("diagnosticsColumns", 3, 1, 4),
        ):
            try:
                value = float(layout.get(key, default))
            except (TypeError, ValueError):
                value = float(default)
            layout[key] = max(low, min(high, value))

        nt = self._data.setdefault("nt", {})
        if not isinstance(nt, dict):
            nt = {}
            self._data["nt"] = nt
        tabs = nt.setdefault("tabs", [])
        if not isinstance(tabs, list):
            nt["tabs"] = []

        controllers = self._data.get("controllers")
        if not isinstance(controllers, dict):
            self._data["controllers"] = {}

    def save(self, *, force: bool = False) -> bool:
        with self._lock:
            if self._closed:
                return False
            if not force and not self._dirty:
                return False
            now = time.monotonic()
            if not force and now - self._last_save < self._save_debounce:
                return False
            snapshot = copy.deepcopy(self._data)
            self._dirty = False

        payload = json.dumps(snapshot, indent=2, sort_keys=True) + "\n"
        with self._save_lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_suffix(self.path.suffix + ".tmp")
                temporary.write_text(payload, encoding="utf-8")
                temporary.replace(self.path)
            except OSError:
                with self._lock:
                    self._dirty = True
                return False

            self._last_save = time.monotonic()
            return True

    def flush(self) -> None:
        self.save(force=True)

    def close(self) -> None:
        self.save(force=True)
        with self._lock:
            self._closed = True

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    @property
    def data(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def update(self, patch: dict[str, Any], *, save: bool = True) -> dict[str, Any]:
        with self._lock:
            self._data = _deep_merge(self._data, {key: _json_safe(value) for key, value in patch.items()})
            self._sanitize()
            self._dirty = True
            result = copy.deepcopy(self._data)

        if save:
            self.save()
        return result

    def set_path(self, path: str, value: Any, *, save: bool = True) -> dict[str, Any]:
        parts = [part for part in path.split(".") if part]
        if not parts:
            return self.data

        with self._lock:
            node = self._data
            for part in parts[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = {}
                    node[part] = child
                node = child
            node[parts[-1]] = _json_safe(value)
            self._sanitize()
            self._dirty = True
            result = copy.deepcopy(self._data)

        if save:
            self.save()
        return result

    def replace(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._data = _deep_merge(DEFAULT_SETTINGS, data)
            self._sanitize()
            self._dirty = True
            result = copy.deepcopy(self._data)

        self.save(force=True)
        return result

    def reset(self) -> dict[str, Any]:
        return self.replace(copy.deepcopy(DEFAULT_SETTINGS))


__all__ = [
    "DEFAULT_SETTINGS",
    "SettingsStore",
]
