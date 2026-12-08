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

"""Six-port controller passthrough for HALSIM.

Every controller port owns a :class:`wpilib.simulation.GenericHIDSim`.  The
dashboard can drive a port from a host gamepad, the keyboard, dashboard
sliders, or a fully virtual controller.  All four sources end up in the same
HALSIM device, so the real robot code cannot tell them apart from a physical
gamepad.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Final

from utils import Constants, GetInt, GetObjectList, GetString, Logger
from wpilib import DriverStation
from wpilib.interfaces import GenericHID
from wpilib.simulation import GenericHIDSim

from .settings import SettingsStore

__all__ = [
    "CONTROLLER_MODES",
    "CONTROLLER_TYPES",
    "ControllerManager",
    "ControllerState",
]

CONTROLLER_MODES: Final = ("disabled", "physical", "keyboard", "slider", "virtual")
CONTROLLER_TYPES: Final = ("xbox", "ps4", "ps5", "stadia", "joystick", "generic")

MAX_PORTS: Final = 6
MAX_AXES: Final = 8
MAX_BUTTONS: Final = 32
MAX_POVS: Final = 2
DEFAULT_DEADBAND: Final = 0.05

_HID_TYPES: Final[dict[str, GenericHID.HIDType]] = {
    "xbox": GenericHID.HIDType.kHIDGamepad,
    "ps4": GenericHID.HIDType.kHIDGamepad,
    "ps5": GenericHID.HIDType.kHIDGamepad,
    "stadia": GenericHID.HIDType.kHIDGamepad,
    "joystick": GenericHID.HIDType.kHIDJoystick,
    "generic": GenericHID.HIDType.kHIDGamepad,
}

_AXIS_COUNTS: Final[dict[str, int]] = {
    "xbox": 6,
    "ps4": 6,
    "ps5": 6,
    "stadia": 6,
    "joystick": 6,
    "generic": MAX_AXES,
}

_BUTTON_COUNTS: Final[dict[str, int]] = {
    "xbox": 16,
    "ps4": 16,
    "ps5": 16,
    "stadia": 16,
    "joystick": 16,
    "generic": MAX_BUTTONS,
}


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _normalize_mode(mode: Any) -> str:
    normalized = str(mode or "disabled").strip().lower()
    return normalized if normalized in CONTROLLER_MODES else "disabled"


def _normalize_type(kind: Any) -> str:
    normalized = str(kind or "xbox").strip().lower()
    return normalized if normalized in CONTROLLER_TYPES else "xbox"


@dataclass(slots=True)
class ControllerConfig:
    """Persistent configuration for one controller port."""

    name: str = ""
    type: str = "xbox"
    mode: str = "disabled"
    enabled: bool = True
    gamepad: int = -1
    deadband: float = DEFAULT_DEADBAND
    configured: bool = False
    keyboard: dict[str, Any] = field(default_factory=dict)
    sliders: dict[str, Any] = field(default_factory=dict)
    virtual: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: Any, *, fallback_name: str = "") -> ControllerConfig:
        if not isinstance(data, dict):
            return cls(name=fallback_name)

        config = cls(name=str(data.get("name") or fallback_name))
        config.type = _normalize_type(data.get("type"))
        config.mode = _normalize_mode(data.get("mode"))
        config.enabled = bool(data.get("enabled", True))
        try:
            config.gamepad = int(data.get("gamepad", -1))
        except (TypeError, ValueError):
            config.gamepad = -1
        config.deadband = _clamp(_finite(data.get("deadband"), DEFAULT_DEADBAND), 0.0, 0.9)
        config.configured = bool(data.get("configured", False))

        keyboard = data.get("keyboard")
        config.keyboard = dict(keyboard) if isinstance(keyboard, dict) else {}
        sliders = data.get("sliders")
        config.sliders = dict(sliders) if isinstance(sliders, dict) else {}
        virtual = data.get("virtual")
        config.virtual = dict(virtual) if isinstance(virtual, dict) else {}
        return config

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "mode": self.mode,
            "enabled": self.enabled,
            "gamepad": self.gamepad,
            "deadband": self.deadband,
            "configured": self.configured,
            "keyboard": dict(self.keyboard),
            "sliders": dict(self.sliders),
            "virtual": dict(self.virtual),
        }


@dataclass(slots=True)
class ControllerState:
    """Live values and configuration for a controller port."""

    port: int
    config: ControllerConfig = field(default_factory=ControllerConfig)
    axes: dict[int, float] = field(default_factory=dict)
    buttons: dict[int, bool] = field(default_factory=dict)
    povs: dict[int, int] = field(default_factory=dict)
    host_connected: bool = False
    host_name: str = ""
    last_input: float = 0.0
    last_push: float = 0.0
    error: str = ""

    def to_json(self) -> dict[str, Any]:
        hardware_connected = DriverStation.isJoystickConnected(self.port)
        active = self.config.enabled and self.config.mode != "disabled"
        if not self.config.enabled:
            status = "disabled"
            label = "Disabled"
        elif self.config.mode == "physical":
            if hardware_connected and self.host_connected:
                status = "connected"
                label = "Physical gamepad active"
            else:
                status = "waiting"
                label = "Waiting for host gamepad"
        elif active and hardware_connected:
            status = "active"
            label = f"{self.config.mode.title()} active"
        elif active:
            status = "waiting"
            label = "Waiting for HALSIM"
        else:
            status = "disabled"
            label = "Disabled"

        return {
            "port": self.port,
            "name": self.config.name or f"Controller {self.port}",
            "type": self.config.type,
            "mode": self.config.mode,
            "enabled": self.config.enabled,
            "configured": self.config.configured,
            "gamepad": self.config.gamepad,
            "deadband": self.config.deadband,
            "active": active,
            "connected": hardware_connected,
            "hardwareConnected": hardware_connected,
            "hostConnected": self.host_connected,
            "hostName": self.host_name,
            "status": status,
            "statusLabel": label,
            "axes": {str(index): round(value, 4) for index, value in sorted(self.axes.items())},
            "buttons": {str(index): value for index, value in sorted(self.buttons.items())},
            "povs": {str(index): value for index, value in sorted(self.povs.items())},
            "lastInput": self.last_input,
            "lastPush": self.last_push,
            "error": self.error,
            "config": self.config.to_json(),
        }


class ControllerManager:
    """Own the six simulated HID devices and keep them in sync."""

    def __init__(self, settings: SettingsStore, logger: Logger) -> None:
        self.settings = settings
        self.logger = logger.Child("controllers")
        self._lock = threading.RLock()
        self._states: list[ControllerState] = [ControllerState(port=port) for port in range(MAX_PORTS)]
        self._sims: dict[int, GenericHIDSim] = {}
        self._started = False

        self._load_saved()

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def _load_saved(self) -> None:
        saved = self.settings.get("controllers", {})
        if not isinstance(saved, dict):
            return

        for port in range(MAX_PORTS):
            entry = saved.get(str(port))
            if entry is None:
                continue
            self._states[port].config = ControllerConfig.from_json(entry, fallback_name=f"Controller {port}")

    def configure_profile(self, controllers: Constants | None) -> None:
        """Apply names, types and ports from the robot profile.

        Saved dashboard settings win over the profile so a user's controller
        mode survives a profile reload.  Ports that are not part of the profile
        keep whatever the user configured.
        """

        with self._lock:
            if controllers is not None:
                try:
                    entries = GetObjectList(controllers, "controllers")
                except (KeyError, TypeError, ValueError) as error:
                    self.logger.Warning("Could not read profile controllers", error=str(error))
                    entries = []

                for entry in entries:
                    try:
                        port = GetInt(entry, "port", -1)
                    except (TypeError, ValueError):
                        continue
                    if not 0 <= port < MAX_PORTS:
                        continue

                    state = self._states[port]
                    if not state.config.configured:
                        name = GetString(entry, "name", f"Controller {port}")
                        kind = GetString(entry, "type", "xbox")
                        state.config.configured = True
                        state.config.name = name
                        state.config.type = _normalize_type(kind)
                        # A profile controller is expected to exist, so start
                        # it in a usable mode instead of leaving it disabled.
                        state.config.mode = "slider" if "dashboard" in name.casefold() else "keyboard"
                        self.logger.Info(
                            "Controller bound to profile",
                            port=port,
                            name=name,
                            mode=state.config.mode,
                        )

            for port in range(MAX_PORTS):
                state = self._states[port]
                if not state.config.name:
                    state.config.name = f"Controller {port}"

    def configure(self, port: int, patch: dict[str, Any], *, save: bool = True) -> ControllerState:
        if not 0 <= port < MAX_PORTS:
            raise ValueError(f"Controller port must be between 0 and {MAX_PORTS - 1}")

        with self._lock:
            state = self._states[port]
            config = state.config

            if "name" in patch:
                config.name = str(patch.get("name") or f"Controller {port}").strip()[:48]
            if "type" in patch:
                config.type = _normalize_type(patch.get("type"))
            if "mode" in patch:
                config.mode = _normalize_mode(patch.get("mode"))
            if "enabled" in patch:
                config.enabled = bool(patch.get("enabled"))
            if "gamepad" in patch:
                try:
                    config.gamepad = int(patch.get("gamepad", -1))
                except (TypeError, ValueError):
                    config.gamepad = -1
            if "deadband" in patch:
                config.deadband = _clamp(_finite(patch.get("deadband"), DEFAULT_DEADBAND), 0.0, 0.9)
            if "keyboard" in patch and isinstance(patch.get("keyboard"), dict):
                config.keyboard = dict(patch["keyboard"])
            if "sliders" in patch and isinstance(patch.get("sliders"), dict):
                config.sliders = dict(patch["sliders"])
            if "virtual" in patch and isinstance(patch.get("virtual"), dict):
                config.virtual = dict(patch["virtual"])
            if "configured" in patch:
                config.configured = bool(patch.get("configured"))

            if not config.enabled or config.mode == "disabled":
                self._clear_port(state)
            else:
                self._ensure_hid(state)

            if save:
                self._persist(port)

            return state

    def apply_settings(self, controllers: Any) -> None:
        """Apply a ``controllers`` settings object coming from the dashboard."""

        if not isinstance(controllers, dict):
            return

        for key, value in controllers.items():
            try:
                port = int(key)
            except (TypeError, ValueError):
                continue
            if not 0 <= port < MAX_PORTS or not isinstance(value, dict):
                continue
            self.configure(port, value, save=False)

    def _persist(self, port: int) -> None:
        with self._lock:
            payload = self._states[port].config.to_json()
        self.settings.set_path(f"controllers.{port}", payload)

    # ------------------------------------------------------------------
    # Live input
    # ------------------------------------------------------------------

    def apply_input(
        self,
        port: int,
        *,
        axes: Any = None,
        buttons: Any = None,
        povs: Any = None,
        connected: bool | None = None,
        name: str | None = None,
    ) -> None:
        if not 0 <= port < MAX_PORTS:
            return

        with self._lock:
            state = self._states[port]
            state.axes = self._parse_axes(axes)
            state.buttons = self._parse_buttons(buttons)
            state.povs = self._parse_povs(povs)
            if connected is not None:
                state.host_connected = bool(connected)
            if name is not None:
                state.host_name = str(name)[:64]
            state.last_input = time.monotonic()

            if not state.config.enabled or state.config.mode == "disabled":
                # A disabled port must not keep a live HID device behind it.
                self._clear_port(state)
            elif state.config.mode == "physical" and not state.host_connected:
                self._clear_port(state)
            else:
                self._ensure_hid(state)

    @staticmethod
    def _parse_axes(raw: Any) -> dict[int, float]:
        result: dict[int, float] = {}
        if isinstance(raw, dict):
            items: list[tuple[Any, Any]] = list(raw.items())
        elif isinstance(raw, (list, tuple)):
            items = list(enumerate(raw))
        else:
            return result

        for key, value in items:
            try:
                index = int(key)
            except (TypeError, ValueError):
                continue
            if 0 <= index < MAX_AXES:
                result[index] = _clamp(_finite(value))
        return result

    @staticmethod
    def _parse_buttons(raw: Any) -> dict[int, bool]:
        result: dict[int, bool] = {}
        if isinstance(raw, dict):
            items: list[tuple[Any, Any]] = list(raw.items())
        elif isinstance(raw, (list, tuple)):
            items = list(enumerate(raw))
        else:
            return result

        for key, value in items:
            try:
                index = int(key)
            except (TypeError, ValueError):
                continue
            if 1 <= index <= MAX_BUTTONS:
                result[index] = bool(value)
        return result

    @staticmethod
    def _parse_povs(raw: Any) -> dict[int, int]:
        result: dict[int, int] = {}
        if isinstance(raw, dict):
            items: list[tuple[Any, Any]] = list(raw.items())
        elif isinstance(raw, (list, tuple)):
            items = list(enumerate(raw))
        else:
            return result

        for key, value in items:
            try:
                index = int(key)
                angle = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= index < MAX_POVS:
                result[index] = angle if 0 <= angle < 360 else -1
        return result

    # ------------------------------------------------------------------
    # HALSIM
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Create HID devices before the robot constructs its controllers."""

        with self._lock:
            if self._started:
                return
            self._started = True
            for state in self._states:
                if state.config.enabled and state.config.mode != "disabled":
                    self._ensure_hid(state)

    def _sim_for(self, port: int) -> GenericHIDSim:
        sim = self._sims.get(port)
        if sim is None:
            sim = GenericHIDSim(port)
            self._sims[port] = sim
        return sim

    def _ensure_hid(self, state: ControllerState) -> None:
        config = state.config
        sim = self._sim_for(state.port)

        sim.setType(_HID_TYPES.get(config.type, GenericHID.HIDType.kHIDGamepad))
        sim.setName(config.name or f"Controller {state.port}")
        sim.setAxisCount(_AXIS_COUNTS.get(config.type, MAX_AXES))
        sim.setButtonCount(_BUTTON_COUNTS.get(config.type, MAX_BUTTONS))
        sim.setPOVCount(1)
        sim.setPOV(0, -1)

        for index, value in state.axes.items():
            sim.setRawAxis(index, value)
        for index in range(_AXIS_COUNTS.get(config.type, MAX_AXES)):
            sim.setRawAxis(index, state.axes.get(index, 0.0))
        for index in range(1, _BUTTON_COUNTS.get(config.type, MAX_BUTTONS) + 1):
            sim.setRawButton(index, state.buttons.get(index, False))
        sim.setPOV(0, state.povs.get(0, -1))
        sim.notifyNewData()
        state.error = ""

    def _clear_port(self, state: ControllerState) -> None:
        sim = self._sims.get(state.port)
        if sim is None:
            return

        try:
            sim.setType(GenericHID.HIDType.kUnknown)
            sim.setName("")
            sim.setAxisCount(0)
            sim.setButtonCount(0)
            sim.setPOVCount(0)
            sim.notifyNewData()
        except Exception as error:  # pragma: no cover - defensive HALSIM guard
            state.error = str(error)

    def push(self) -> None:
        """Write every active port to HALSIM for the current robot loop."""

        now = time.monotonic()
        with self._lock:
            for state in self._states:
                if not state.config.enabled or state.config.mode == "disabled":
                    continue
                if state.config.mode == "physical" and not state.host_connected:
                    self._clear_port(state)
                    continue

                try:
                    self._ensure_hid(state)
                    state.last_push = now
                except Exception as error:  # pragma: no cover - defensive HALSIM guard
                    state.error = str(error)

    def stop(self) -> None:
        with self._lock:
            for state in self._states:
                self._clear_port(state)
            self._started = False

    # ------------------------------------------------------------------
    # Dashboard views
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            states = [state.to_json() for state in self._states]
            available = [state.port for state in self._states if DriverStation.isJoystickConnected(state.port)]
            return {
                "ports": states,
                "connectedPorts": available,
                "maxPorts": MAX_PORTS,
            }

    def port_state(self, port: int) -> dict[str, Any]:
        with self._lock:
            return self._states[port].to_json()
