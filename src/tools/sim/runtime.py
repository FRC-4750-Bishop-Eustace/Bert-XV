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

"""The live robot runtime behind the simulation dashboard.

The runtime owns three things:

* **The real robot.**  ``src/main/py/robot.py`` is imported and stepped exactly
  as the roboRIO would step it.  Nothing about the robot code is reimplemented.
* **The simulation clock.**  ``stepTiming`` advances simulated time and runs the
  robot's periodic functions from a background driver thread.
* **The world.**  Simulated motors, encoders, IMU and cameras are wired into the
  robot through the factory patches in :mod:`sim_hardware`, and a small
  first-order model turns the drivetrain's requested module states into field
  motion.

The dashboard reads :meth:`RobotRuntime.snapshot` and changes state through the
small, thread-safe control surface (``set_mode``, ``set_alliance``, ...).  All
mutable robot state is touched only from the driver thread.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import sys
import threading
import time
from pathlib import Path
from typing import Any

from wpilib.simulation import DriverStationSim, stepTiming
from wpimath.geometry import Pose2d, Rotation2d, Rotation3d

from .controllers import ControllerManager
from .field import FieldMap
from .nt_bridge import NtBridge
from .settings import SettingsStore
from .sim_hardware import SimWorld, install_hardware, install_physics_hooks

__all__ = [
    "RobotRuntime",
    "prepare_environment",
]

REPO_ROOT = Path(__file__).resolve().parents[3]
MAIN_PY = REPO_ROOT / "src" / "main" / "py"
DEPLOY_DIR = REPO_ROOT / "src" / "main" / "deploy"
DASHBOARD_DIR = REPO_ROOT / "src" / "tools" / "sim" / "dashboard"
ROBOT_FILE = MAIN_PY / "robot.py"

_MODES = ("disabled", "teleop", "auto", "test")
_MODE_PERIOD = 0.02  # The TimedRobot loop period in simulated seconds.
_ALLIANCE_STATIONS = {"blue": 4, "red": 1}  # hal.AllianceStationID.kBlue1 / kRed1


def prepare_environment() -> None:
    """Make the robot project importable exactly as the roboRIO sees it."""

    for entry in (str(REPO_ROOT), str(MAIN_PY)):
        if entry not in sys.path:
            sys.path.insert(0, entry)

    import wpilib

    wpilib.getDeployDirectory = lambda: str(DEPLOY_DIR)


def _import_robot_module() -> Any:
    prepare_environment()
    module = sys.modules.get("robot")
    if module is not None and hasattr(module, "Robot"):
        return module

    loaded = importlib.import_module("robot")
    return loaded


class RobotRuntime:
    """Own the live robot, the simulated world and the driver loop."""

    def __init__(
        self,
        settings: SettingsStore,
        logger: Any,
        controllers: ControllerManager,
        nt: NtBridge,
    ) -> None:
        self.logger = logger.Child("runtime")
        self.settings = settings
        self.controllers = controllers
        self.nt = nt

        self.field = FieldMap()
        self.world = self._make_world(settings)

        self._control_lock = threading.RLock()
        self._state_lock = threading.RLock()

        self._mode = "disabled"
        self._enabled = False
        self._alliance = str(settings.get("alliance", "blue"))
        self._station = int(settings.get("station", 1))
        self._sim_rate = float(settings.get("simRate", 50))
        self._profile = str(settings.get("profile", "default"))
        self._pending_pose: Pose2d | None = None
        self._pending_profile: str | None = None
        self._pending_vision: tuple[float, float] | None = None
        self._last_mode = "disabled"

        self._driver_thread: threading.Thread | None = None
        self._robot_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._init_event = threading.Event()

        self._started = False
        self._ready = False
        self._robot: Any = None
        self._drivetrain: Any = None
        self._health: Any = None
        self._last_error = ""
        self._loop_hz = 0.0
        self._started_at = time.monotonic()
        self._restarts = 0
        self._restart_requested = False

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _make_world(self, settings: SettingsStore) -> SimWorld:
        vision = settings.get("vision", {}) or {}
        try:
            fov = float(vision.get("fov", 70.0))
            max_distance = float(vision.get("maxDistance", 8.0))
        except (TypeError, ValueError):
            fov, max_distance = 70.0, 8.0
        return SimWorld(self.field, fov=fov, max_vision_distance=max_distance)

    @staticmethod
    def _station_id(alliance: str, station: int) -> Any:
        import hal

        base = _ALLIANCE_STATIONS.get(alliance.strip().lower(), 4)
        return hal.AllianceStationID(base + max(0, min(2, int(station) - 1)))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self, *, wait: bool = True, timeout: float = 30.0) -> bool:
        if self._started:
            return self._ready

        self._started = True
        self._stop_event.clear()
        self._ready_event.clear()
        self._driver_thread = threading.Thread(
            target=self._driver_loop,
            name="Beʳᵗ · Simulation Driver",
            daemon=True,
        )
        self._driver_thread.start()

        if wait:
            self._ready_event.wait(timeout)
        return self._ready

    def stop(self) -> None:
        if not self._started:
            return

        self._stop_event.set()
        thread = self._driver_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=8.0)

        self._teardown_robot()
        self.controllers.stop()
        self.world.set_enabled(False)
        self._started = False
        self._ready = False
        self._driver_thread = None

    def _teardown_robot(self) -> None:
        robot = self._robot
        self._robot = None
        self._drivetrain = None
        self._health = None

        if robot is not None:
            try:
                robot.endCompetition()
            except Exception as error:  # pragma: no cover - shutdown safety
                self.logger.Warning("Could not end robot competition", error=str(error))

        thread = self._robot_thread
        self._robot_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

        try:
            from commands2 import CommandScheduler

            CommandScheduler.resetInstance()
        except Exception as error:  # pragma: no cover - version dependent
            self.logger.Warning("Could not reset the command scheduler", error=str(error))

    # ------------------------------------------------------------------
    # Control surface (called from the HTTP/WebSocket threads)
    # ------------------------------------------------------------------

    def set_mode(self, mode: str, *, enabled: bool | None = None) -> None:
        normalized = str(mode).strip().lower()
        if normalized not in _MODES:
            raise ValueError(f"Unknown robot mode '{mode}'")

        with self._control_lock:
            if normalized != self._last_mode:
                if normalized == "auto":
                    self._pending_pose = self._start_pose()
                self._last_mode = normalized
            self._mode = normalized
            if enabled is not None:
                self._enabled = bool(enabled)
            elif normalized == "disabled":
                self._enabled = False
            else:
                self._enabled = True

        self.logger.Info("Robot mode requested", mode=normalized, enabled=self._enabled)

    def set_enabled(self, enabled: bool) -> None:
        with self._control_lock:
            self._enabled = bool(enabled)
            if enabled and self._mode == "disabled":
                self._mode = "teleop"
                self._last_mode = "teleop"

    def set_alliance(self, alliance: str, station: int) -> None:
        normalized = str(alliance).strip().lower()
        if normalized not in _ALLIANCE_STATIONS:
            raise ValueError(f"Unknown alliance '{alliance}'")

        normalized_station = max(1, min(3, int(station)))
        with self._control_lock:
            changed = (normalized, normalized_station) != (self._alliance, self._station)
            self._alliance = normalized
            self._station = normalized_station
            if changed:
                self._pending_pose = self._start_pose()

        self.settings.update({"alliance": normalized, "station": normalized_station})

    def reset_pose(self, pose: Pose2d | None = None) -> None:
        with self._control_lock:
            self._pending_pose = pose or self._start_pose()

    def set_profile(self, profile: str) -> None:
        name = str(profile).strip() or "default"
        with self._control_lock:
            self._pending_profile = name

    def restart(self) -> None:
        with self._control_lock:
            self._restart_requested = True

    def set_sim_rate(self, rate: float) -> None:
        with self._control_lock:
            self._sim_rate = max(10.0, min(120.0, float(rate)))
        self.settings.update({"simRate": self._sim_rate})

    def configure_vision(self, fov: float, max_distance: float) -> None:
        with self._control_lock:
            self._pending_vision = (float(fov), float(max_distance))
        self.settings.update({"vision": {"fov": float(fov), "maxDistance": float(max_distance)}})

    def _start_pose(self) -> Pose2d:
        return self.field.alliance_start_pose(self._alliance, self._station)

    # ------------------------------------------------------------------
    # Driver loop
    # ------------------------------------------------------------------

    def _driver_loop(self) -> None:
        try:
            self._bootstrap()
        except Exception as error:
            self._last_error = f"{type(error).__name__}: {error}"
            self.logger.Except("Could not start the robot runtime", error)
            self._ready_event.set()
            return

        try:
            while not self._stop_event.is_set():
                profile = None
                pose = None
                vision = None
                restart_requested = False
                with self._control_lock:
                    profile = self._pending_profile
                    self._pending_profile = None
                    pose = self._pending_pose
                    self._pending_pose = None
                    vision = self._pending_vision
                    self._pending_vision = None
                    restart_requested = self._restart_requested
                    self._restart_requested = False
                    mode = self._mode
                    enabled = self._enabled
                    alliance = self._alliance
                    station = self._station
                    sim_rate = self._sim_rate

                # An explicit restart rebuilds the robot even when the profile
                # did not change; a profile switch always asks for a rebuild.
                if restart_requested and profile is None:
                    profile = self._profile
                if (
                    profile is not None
                    and (profile != self._profile or restart_requested)
                    and not self._restart(profile)
                ):
                    self._enabled = False
                    continue

                if vision is not None:
                    self.world.configure_vision(fov=vision[0], max_distance=vision[1])

                if pose is not None:
                    self._apply_pose(pose)

                robot_alive = self._robot_thread is not None and self._robot_thread.is_alive()
                if self._started and not robot_alive:
                    self._last_error = self._last_error or "Robot thread stopped unexpectedly"
                    self.logger.Error("Robot thread stopped unexpectedly")
                    self._enabled = False
                    self._stop_event.set()
                    break

                self._apply_driver_station(mode, enabled and mode != "disabled", alliance, station)
                self.world.set_enabled(enabled and mode != "disabled")
                self.controllers.push()

                start = time.perf_counter()
                stepTiming(_MODE_PERIOD)
                self.world.tick(_MODE_PERIOD)

                elapsed = time.perf_counter() - start
                frame = 1.0 / max(1e-3, sim_rate)
                remaining = frame - elapsed
                if remaining > 0:
                    time.sleep(min(remaining, 0.25))

                total = time.perf_counter() - start
                if total > 1e-6:
                    measured = 1.0 / total
                    self._loop_hz = self._loop_hz * 0.9 + measured * 0.1 if self._loop_hz else measured

        except Exception as error:
            self._last_error = f"{type(error).__name__}: {error}"
            self.logger.Except("Robot driver loop failed", error)
        finally:
            with contextlib.suppress(Exception):  # pragma: no cover - shutdown safety
                self._teardown_robot()

    def _bootstrap(self) -> None:
        prepare_environment()
        self._load_constants(self._profile, initial=True)
        self._install_simulation()
        self._start_robot()

        # Wait for the drivetrain to appear before attaching the world.
        deadline = time.monotonic() + 15.0
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            if self._ensure_drivetrain():
                break
            stepTiming(_MODE_PERIOD)
            time.sleep(0.01)

        if self._drivetrain is None:
            raise RuntimeError("The robot did not initialize a drivetrain")

        self._apply_pose(self._start_pose())
        self._apply_driver_station(self._mode, False, self._alliance, self._station)
        self._ready = True
        self._ready_event.set()
        self.logger.Info(
            f"Robot ready · profile '{self._profile}'",
            profile=self._profile,
            kind=self.world.kind,
            alliance=self._alliance,
            station=self._station,
        )

    def _install_simulation(self) -> None:
        install_hardware(self.world)
        install_physics_hooks(self.world)

    def _load_constants(self, profile: str, *, initial: bool = False) -> None:
        from utils import InitializeConstants
        from utils import constants as robot_constants

        InitializeConstants(profile)
        self._profile = profile
        self.settings.update({"profile": profile})

        controllers = getattr(robot_constants, "CONTROLLERS_CONSTANTS", None)
        self.controllers.configure_profile(controllers)
        self.controllers.start()

        if not initial:
            self.logger.Info("Constants reloaded", profile=profile)

    def _start_robot(self) -> None:
        module = _import_robot_module()
        base = module.Robot
        runtime = self

        def robot_init(robot_self: Any) -> None:
            base.robotInit(robot_self)
            runtime._on_robot_init(robot_self)

        simulation_robot = type("SimulationRobot", (base,), {"robotInit": robot_init})
        robot = simulation_robot()

        self._robot = robot
        self._init_event.clear()
        self._robot_thread = threading.Thread(
            target=self._competition,
            args=(robot,),
            name="Beʳᵗ · Robot Loop",
            daemon=True,
        )
        self._robot_thread.start()
        self._init_event.wait(timeout=20.0)

    def _competition(self, robot: Any) -> None:
        try:
            robot.startCompetition()
        except BaseException as error:  # pragma: no cover - the robot crashed
            self._last_error = f"{type(error).__name__}: {error}"
            self.logger.Except("Unhandled exception in the robot loop", error)
        finally:
            self.logger.Debug("Robot competition loop ended")

    def _on_robot_init(self, robot: Any) -> None:
        with self._state_lock:
            self._robot = robot
            self._health = getattr(robot, "health", None)
        self._init_event.set()

    def _ensure_drivetrain(self) -> bool:
        robot = self._robot
        if robot is None:
            return False

        container = getattr(robot, "robot", None)
        drivetrain = getattr(container, "drivetrain", None)
        if drivetrain is None:
            return False

        if not hasattr(drivetrain, "kinematics"):
            try:
                drivetrain.periodic()
            except Exception as error:  # pragma: no cover - initialization failure
                self._last_error = f"{type(error).__name__}: {error}"
                self.logger.Except("Drivetrain did not initialize", error)
                return False

        if not hasattr(drivetrain, "kinematics"):
            return False

        with self._state_lock:
            self._drivetrain = drivetrain
        self.world.attach_drivetrain(drivetrain)
        return True

    def _restart(self, profile: str) -> bool:
        self.logger.Info("Restarting robot", profile=profile)
        self._restarts += 1
        self._teardown_robot()

        # Stop the old world before any new hardware is constructed.
        self.world.set_enabled(False)
        self.world = self._make_world(self.settings)
        try:
            self._load_constants(profile, initial=True)
            self._install_simulation()
            self._start_robot()
        except Exception as error:
            self._last_error = f"{type(error).__name__}: {error}"
            self.logger.Except("Could not restart the robot", error)
            return False

        deadline = time.monotonic() + 15.0
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            if self._ensure_drivetrain():
                break
            stepTiming(_MODE_PERIOD)
            time.sleep(0.01)

        if self._drivetrain is None:
            self._last_error = "Restarted robot did not initialize a drivetrain"
            self.logger.Error(self._last_error)
            return False

        self._apply_pose(self._start_pose())
        self._last_error = ""
        self.logger.Info("Robot restarted", profile=profile)
        return True

    def _apply_driver_station(self, mode: str, enabled: bool, alliance: str, station: int) -> None:
        try:
            DriverStationSim.setDsAttached(True)
            DriverStationSim.setAllianceStationId(self._station_id(alliance, station))
            DriverStationSim.setAutonomous(mode == "auto")
            DriverStationSim.setTest(mode == "test")
            DriverStationSim.setEnabled(enabled)
            DriverStationSim.notifyNewData()
        except Exception as error:  # pragma: no cover - HAL guard
            self._last_error = f"{type(error).__name__}: {error}"

    def _apply_pose(self, pose: Pose2d) -> None:
        drivetrain = self._drivetrain
        self.world.reset_pose(pose)

        if drivetrain is None:
            return

        try:
            gyro = getattr(drivetrain, "gyro", None)
            rotation = Rotation2d()
            if gyro is not None:
                reading = gyro.GetRotation() or Rotation3d()
                rotation = reading.toRotation2d()

            if hasattr(drivetrain, "GetWheelPositions"):
                positions: Any = drivetrain.GetWheelPositions()
            else:
                positions = tuple(module.GetPosition() for module in drivetrain.modules)

            drivetrain.estimator.resetPosition(rotation, positions, pose)
            self.logger.Debug(
                "Pose reset",
                x=round(pose.translation().X(), 3),
                y=round(pose.translation().Y(), 3),
                heading=round(pose.rotation().degrees(), 1),
            )
        except Exception as error:  # pragma: no cover - estimator guard
            self.logger.Warning("Could not reset the pose estimator", error=str(error))

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def field_json(self) -> dict[str, Any]:
        return self.world.field.to_json()

    def snapshot(self) -> dict[str, Any]:
        with self._control_lock:
            mode = self._mode
            enabled = self._enabled
            alliance = self._alliance
            station = self._station
            sim_rate = self._sim_rate
            profile = self._profile

        world_state = self.world.state()
        estimate = None
        drivetrain = self._drivetrain
        if drivetrain is not None:
            try:
                pose = drivetrain.GetPose()
                estimate = {
                    "x": pose.translation().X(),
                    "y": pose.translation().Y(),
                    "heading": pose.rotation().degrees(),
                }
            except Exception:  # pragma: no cover - estimator guard
                estimate = None

        with self._state_lock:
            robot = self._robot
            health_state = self._health
            robot_thread = self._robot_thread
            driver_thread = self._driver_thread

        health: dict[str, Any] = {"fatal": False}
        if health_state is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - defensive
                health["fatal"] = bool(getattr(health_state, "fatal", False))

        robot_present = robot is not None
        robot_alive = bool(robot_thread is not None and robot_thread.is_alive())
        driver_alive = bool(driver_thread is not None and driver_thread.is_alive())

        return {
            "started": self._started,
            "ready": self._ready,
            "mode": mode,
            "enabled": bool(enabled and mode != "disabled"),
            "alliance": alliance,
            "station": station,
            "profile": profile,
            "simRate": sim_rate,
            "robotPresent": robot_present,
            "robotAlive": robot_alive,
            "driverAlive": driver_alive,
            "loopHz": round(self._loop_hz, 2),
            "simTime": world_state.get("simTime", 0.0),
            "wallTime": time.monotonic() - self._started_at,
            "kind": world_state.get("kind"),
            "modules": len(world_state.get("modules", [])),
            "pose": world_state.get("true"),
            "start": world_state.get("start"),
            "estimate": estimate,
            "speed": world_state.get("speed"),
            "gyro": world_state.get("gyro"),
            "world": world_state,
            "health": health,
            "restarts": self._restarts,
            "error": self._last_error,
        }

    @property
    def started(self) -> bool:
        return self._started

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def profile(self) -> str:
        return self._profile

    @property
    def alliance(self) -> str:
        with self._control_lock:
            return self._alliance

    @property
    def station(self) -> int:
        with self._control_lock:
            return self._station

    @property
    def sim_rate(self) -> float:
        with self._control_lock:
            return self._sim_rate

    @property
    def drivetrain(self) -> Any:
        return self._drivetrain

    @property
    def robot(self) -> Any:
        return self._robot
