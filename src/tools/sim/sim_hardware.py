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

"""Pure-Python simulation hardware for the live robot.

The robot normally constructs vendor devices (Spark MAX, CANcoder, NavX,
PhotonVision).  Those devices either require a real CAN bus or crash without a
coprocessor, so this module replaces the four hardware factories with small
Python objects while leaving the robot code untouched.

Drivetrain motion is produced by observing the module states the real
drivetrain asks for.  Those states are converted back into a chassis speed with
the robot's own kinematics, integrated into a field pose, and written back into
the encoder and IMU objects the robot already reads.  The robot therefore runs
its genuine pose estimator, PID controllers, commands, vision heuristic and
SmartDashboard publishing every loop.
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from hardware.config import GetChannels, ParseEnum
from hardware.types import (
    AprilTagAlgorithmType,
    AprilTagData,
    CameraParameters,
    CameraType,
    EncoderParameters,
    EncoderType,
    IdleMode,
    IMUParameters,
    IMUType,
    MotorMode,
    MotorParameters,
    MotorType,
)
from utils import (
    Constants,
    GetBool,
    GetFloat,
    GetInt,
    GetPose3d,
    GetString,
)
from utils import constants as robot_constants
from wpilib import Timer
from wpimath.geometry import (
    Pose2d,
    Pose3d,
    Rotation2d,
    Rotation3d,
    Translation2d,
    Translation3d,
)
from wpimath.kinematics import ChassisSpeeds, MecanumDriveWheelSpeeds, SwerveModuleState

from .field import FieldMap, VisibleTag

__all__ = [
    "SimCamera",
    "SimEncoder",
    "SimIMU",
    "SimMotor",
    "SimWorld",
    "install_hardware",
    "install_physics_hooks",
]

_ACTIVE_WORLD: SimWorld | None = None

_ROBOT_TWO_PI = 2.0 * math.pi


def _active_world() -> SimWorld:
    if _ACTIVE_WORLD is None:
        raise RuntimeError("Simulation hardware was used before the simulation world was installed")
    return _ACTIVE_WORLD


def _wrap_angle(angle: float) -> float:
    return math.atan2(math.sin(angle), math.cos(angle))


def _nearest_equivalent(angle: float, reference: float) -> float:
    return reference + math.remainder(angle - reference, _ROBOT_TWO_PI)


def _module_index(name: str, kind: str) -> int:
    lowered = name.casefold()
    front = "front" in lowered
    back = "back" in lowered or "rear" in lowered
    left = "left" in lowered
    right = "right" in lowered

    if kind == "mecanum":
        if front and left:
            return 0
        if front and right:
            return 1
        if back and left:
            return 2
        if back and right:
            return 3
        return 0

    if front and left:
        return 0
    if front and right:
        return 1
    if back and right:
        return 2
    if back and left:
        return 3
    return 0


# ---------------------------------------------------------------------------
# Hardware objects
# ---------------------------------------------------------------------------


class SimMotor:
    """A motor that records the commands the real drivetrain sends."""

    def __init__(self, params: MotorParameters, name: str = "", backend: MotorType = MotorType.STUB) -> None:
        self.params = params
        self.name = name
        self.backend = backend
        self.kind = "motor"
        self.speed = 0.0
        self.voltage = 0.0
        self.position = 0.0
        self.velocity = 0.0
        self.updated_at = time.monotonic()

    def SetParams(self, params: MotorParameters) -> None:
        self.params = params

    def SetSpeed(self, speed: float) -> None:
        self.speed = float(speed)
        self.voltage = self.speed * 12.0
        self.updated_at = time.monotonic()

    def SetVoltage(self, voltage: float) -> None:
        self.voltage = float(voltage)
        self.updated_at = time.monotonic()

    def GetPosition(self) -> float:
        return self.position

    def GetVelocity(self) -> float:
        return self.velocity

    def Stop(self) -> None:
        self.speed = 0.0
        self.voltage = 0.0
        self.updated_at = time.monotonic()

    def set_measurement(self, position: float, velocity: float) -> None:
        self.position = position
        self.velocity = velocity

    def state(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "backend": self.backend.name,
            "deviceId": self.params.device_id,
            "inverted": self.params.inverted,
            "speed": self.speed,
            "voltage": self.voltage,
            "position": self.position,
            "velocity": self.velocity,
        }


class SimEncoder:
    """An encoder whose measurement is written by :class:`SimWorld`."""

    def __init__(self, params: EncoderParameters, name: str = "", backend: EncoderType = EncoderType.STUB) -> None:
        self.params = params
        self.name = name
        self.backend = backend
        self.kind = "encoder"
        self.position = 0.0
        self.velocity = 0.0

    def GetPosition(self) -> float:
        return self.position

    def GetVelocity(self) -> float:
        return self.velocity

    def Reset(self) -> None:
        self.position = 0.0
        self.velocity = 0.0

    def set_measurement(self, position: float, velocity: float) -> None:
        self.position = position
        self.velocity = velocity

    def state(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "backend": self.backend.name,
            "position": self.position,
            "velocity": self.velocity,
        }


class SimIMU:
    """A NavX-compatible IMU backed by the simulated field pose."""

    def __init__(self, params: IMUParameters, backend: IMUType = IMUType.STUB) -> None:
        self.params = params
        self.backend = backend
        self.kind = "imu"
        self.world: SimWorld | None = None

    def _world(self) -> SimWorld:
        return self.world if self.world is not None else _active_world()

    def _relative_heading(self) -> float:
        world = self._world()
        return _wrap_angle(world.pose.rotation().radians() - world.heading_offset)

    def GetPosition(self) -> Translation3d | None:
        world = self._world()
        delta = world.pose.translation() - world.start_pose.translation()
        return Translation3d(delta.X(), delta.Y(), 0.0)

    def GetRotation(self) -> Rotation3d | None:
        return Rotation3d(0.0, 0.0, self._relative_heading())

    def GetAcceleration(self) -> Translation3d | None:
        world = self._world()
        return Translation3d(world.acceleration.X(), world.acceleration.Y(), 0.0)

    def GetRate(self) -> float | None:
        return math.degrees(self._world().omega)

    def GetYaw(self) -> float | None:
        return math.degrees(self._relative_heading())

    def Reset(self, pose: Pose3d | None = None) -> None:
        world = self._world()
        world.heading_offset = world.pose.rotation().radians()
        if pose is not None:
            world.heading_offset = float(pose.rotation().Z())

    def state(self) -> dict[str, Any]:
        world = self._world()
        return {
            "backend": self.backend.name,
            "yaw": math.degrees(self._relative_heading()),
            "rate": math.degrees(world.omega),
            "headingOffset": math.degrees(world.heading_offset),
        }


class SimCamera:
    """An AprilTag camera that observes the official field layout."""

    def __init__(self, params: CameraParameters, backend: CameraType = CameraType.STUB) -> None:
        self.params = params
        self.backend = backend
        self.kind = "camera"
        self.orientation = 0.0
        self.world: SimWorld | None = None

    def _world(self) -> SimWorld:
        return self.world if self.world is not None else _active_world()

    @property
    def offset(self) -> Pose2d:
        translation = self.params.offset.translation()
        return Pose2d(translation.X(), translation.Y(), Rotation2d(float(self.params.offset.rotation().Z())))

    def GetData(self, algo: AprilTagAlgorithmType) -> AprilTagData | None:
        return self._world().sample_vision(self, algo)

    def SetOrientation(self, yaw: float) -> None:
        self.orientation = float(yaw)

    def state(self) -> dict[str, Any]:
        world = self._world()
        observations = world.camera_observations(round_number=world.round_number)
        return {
            "name": self.params.name,
            "backend": self.backend.name,
            "offset": [self.offset.translation().X(), self.offset.translation().Y(), self.offset.rotation().degrees()],
            "orientation": self.orientation,
            "observations": observations,
        }


@dataclass(slots=True)
class SimModule:
    """Mutable state for one simulated drivetrain module."""

    index: int
    name: str = ""
    kind: str = "swerve"
    desired_speed: float = 0.0
    desired_angle: float = 0.0
    actual_speed: float = 0.0
    actual_angle: float = 0.0
    distance: float = 0.0
    lateral_encoder: SimEncoder | None = None
    angular_encoder: SimEncoder | None = None
    lateral_motor: SimMotor | None = None
    angular_motor: SimMotor | None = None


@dataclass(slots=True)
class CameraObservation:
    camera: str
    tags: list[VisibleTag]
    distance: float
    fov: float

    def to_json(self) -> dict[str, Any]:
        return {
            "camera": self.camera,
            "fov": self.fov,
            "distance": self.distance,
            "tags": [item.to_json() for item in self.tags],
        }


# ---------------------------------------------------------------------------
# World
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _PoseSnapshot:
    x: float
    y: float
    heading: float


class SimWorld:
    """Owns the simulated field state shared by every hardware object."""

    def __init__(
        self,
        field_map: FieldMap | None = None,
        *,
        fov: float = 70.0,
        max_vision_distance: float = 8.0,
        seed: int = 4750,
    ) -> None:
        self.field = field_map or FieldMap()
        self.lock = threading.RLock()
        self.fov = float(fov)
        self.max_vision_distance = float(max_vision_distance)
        self._rng = random.Random(seed)

        self.pose = Pose2d()
        self.start_pose = Pose2d()
        self.heading_offset = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self.omega = 0.0
        self.acceleration = Translation2d()
        self._previous_vx = 0.0
        self._previous_vy = 0.0

        self.kind = "swerve"
        self.half_length = 0.3429
        self.max_speed = 4.6
        self.max_omega = 5.0
        self.kinematics: Any = None
        self.drivetrain: Any = None
        self.modules: list[SimModule] = [SimModule(index=index) for index in range(4)]
        self._registered_modules = 0

        self.imu: SimIMU | None = None
        self.motors: dict[str, SimMotor] = {}
        self.encoders: dict[str, SimEncoder] = {}
        self.cameras: dict[str, SimCamera] = {}

        self._capture_epoch = 0
        self._last_epoch = 0
        self.enabled = False
        self.sim_time = 0.0
        self.round_number = 0
        self._observations: list[CameraObservation] = []
        self._observations_round = -1

        self.created_at = time.monotonic()

    # ------------------------------------------------------------------
    # Hardware registration
    # ------------------------------------------------------------------

    def register_motor(self, motor: SimMotor) -> None:
        with self.lock:
            self.motors[motor.name] = motor

    def register_encoder(self, encoder: SimEncoder) -> None:
        with self.lock:
            self.encoders[encoder.name] = encoder

    def register_imu(self, imu: SimIMU) -> None:
        with self.lock:
            imu.world = self
            self.imu = imu

    def register_camera(self, camera: SimCamera) -> None:
        with self.lock:
            camera.world = self
            self.cameras[camera.params.name] = camera

    def _module_for_name(self, name: str, kind: str) -> SimModule:
        index = _module_index(name, kind)
        module = self.modules[index]
        if not module.name:
            module.name = name
        module.kind = kind
        return module

    def register_swerve_module(self, module: Any) -> None:
        lateral_motor = getattr(module, "lateral_motor", None)
        name = str(getattr(lateral_motor, "name", "") or "module")
        with self.lock:
            state = self._module_for_name(name, "swerve")
            state.lateral_motor = lateral_motor if isinstance(lateral_motor, SimMotor) else None
            angular_motor = getattr(module, "angular_motor", None)
            state.angular_motor = angular_motor if isinstance(angular_motor, SimMotor) else None
            lateral_encoder = getattr(module, "lateral_encoder", None)
            state.lateral_encoder = lateral_encoder if isinstance(lateral_encoder, SimEncoder) else None
            angular_encoder = getattr(module, "angular_encoder", None)
            state.angular_encoder = angular_encoder if isinstance(angular_encoder, SimEncoder) else None
            self._registered_modules = min(4, self._registered_modules + 1)

    def register_mecanum_module(self, module: Any) -> None:
        motor = getattr(module, "motor", None)
        name = str(getattr(motor, "name", "") or "module")
        with self.lock:
            state = self._module_for_name(name, "mecanum")
            state.lateral_motor = motor if isinstance(motor, SimMotor) else None
            encoder = getattr(module, "encoder", None)
            state.lateral_encoder = encoder if isinstance(encoder, SimEncoder) else None
            self._registered_modules = min(4, self._registered_modules + 1)

    def attach_drivetrain(self, drivetrain: Any) -> None:
        with self.lock:
            self.drivetrain = drivetrain
            self.kinematics = getattr(drivetrain, "kinematics", None)
            self.kind = "mecanum" if hasattr(drivetrain, "GetWheelPositions") else "swerve"
            for module in self.modules:
                module.kind = self.kind

            try:
                self.half_length = GetFloat(robot_constants.DRIVETRAIN_CONSTANTS, "chassisHalfLength", self.half_length)
                self.max_speed = GetFloat(robot_constants.DRIVETRAIN_CONSTANTS, "maxLateralSpeed", self.max_speed)
                self.max_omega = GetFloat(robot_constants.DRIVETRAIN_CONSTANTS, "maxAngularSpeed", self.max_omega)
            except AttributeError:
                pass

    # ------------------------------------------------------------------
    # Command capture
    # ------------------------------------------------------------------

    def capture_swerve(self, module: Any, state: SwerveModuleState) -> None:
        lateral_motor = getattr(module, "lateral_motor", None)
        name = str(getattr(lateral_motor, "name", "") or "module")
        with self.lock:
            target = self._module_for_name(name, "swerve")
            target.desired_speed = float(state.speed)
            target.desired_angle = float(state.angle.radians())
            self._capture_epoch += 1

    def capture_mecanum(self, module: Any, speed: float) -> None:
        motor = getattr(module, "motor", None)
        name = str(getattr(motor, "name", "") or "module")
        with self.lock:
            target = self._module_for_name(name, "mecanum")
            target.desired_speed = float(speed)
            target.desired_angle = 0.0
            self._capture_epoch += 1

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            self.enabled = bool(enabled)
            if not enabled:
                self._clear_desired_locked()

    def configure_vision(self, *, fov: float | None = None, max_distance: float | None = None) -> None:
        """Update the field-of-view model used by every simulated camera."""

        with self.lock:
            if fov is not None:
                self.fov = max(5.0, min(170.0, float(fov)))
            if max_distance is not None:
                self.max_vision_distance = max(0.5, min(30.0, float(max_distance)))
            self._observations_round = -1

    def _clear_desired_locked(self) -> None:
        for module in self.modules:
            module.desired_speed = 0.0

    # ------------------------------------------------------------------
    # Pose and physics
    # ------------------------------------------------------------------

    def reset_pose(self, pose: Pose2d | None = None) -> Pose2d:
        with self.lock:
            target = pose or self.field.alliance_start_pose("blue", 1)
            margin = max(0.0, self.half_length)
            target = Pose2d(
                Translation2d(
                    min(max(margin, target.translation().X()), max(margin, self.field.length - margin)),
                    min(max(margin, target.translation().Y()), max(margin, self.field.width - margin)),
                ),
                target.rotation(),
            )
            self.pose = target
            self.start_pose = target
            self.heading_offset = target.rotation().radians()
            self.vx = self.vy = self.omega = 0.0
            self._previous_vx = self._previous_vy = 0.0
            self.acceleration = Translation2d()
            self._observations = []
            self._observations_round = -1
            self._clear_desired_locked()
            self._last_epoch = self._capture_epoch
            for module in self.modules:
                module.desired_speed = 0.0
                module.desired_angle = 0.0
                module.actual_speed = 0.0
                module.actual_angle = 0.0
                module.distance = 0.0
                if module.lateral_encoder is not None:
                    module.lateral_encoder.Reset()
                if module.angular_encoder is not None:
                    module.angular_encoder.Reset()
            return target

    def set_pose_estimate(self, pose: Pose2d) -> None:
        """Move the true pose without changing the gyro zero."""

        with self.lock:
            self.pose = pose

    def tick(self, dt: float) -> None:
        if dt <= 0.0:
            return

        with self.lock:
            desired_speeds, has_command = self._chassis_speeds_from_modules_locked()
            self._last_epoch = self._capture_epoch

            if not has_command or not self.enabled:
                desired_speeds = ChassisSpeeds()

            tau = 0.16 if self.kind == "mecanum" else 0.10
            angular_tau = 0.10 if self.kind == "mecanum" else 0.085
            alpha = 1.0 - math.exp(-dt / max(1e-3, tau))
            angular_alpha = 1.0 - math.exp(-dt / max(1e-3, angular_tau))

            self.vx += (desired_speeds.vx - self.vx) * alpha
            self.vy += (desired_speeds.vy - self.vy) * alpha
            self.omega += (desired_speeds.omega - self.omega) * angular_alpha

            if abs(self.vx) < 1e-4:
                self.vx = 0.0
            if abs(self.vy) < 1e-4:
                self.vy = 0.0
            if abs(self.omega) < 1e-4:
                self.omega = 0.0

            heading = self.pose.rotation().radians()

            # Rotate the chassis velocity into the field frame using the
            # midpoint heading for a stable, second-order accurate integration.
            next_heading = heading + self.omega * dt
            mid_heading = heading + self.omega * dt * 0.5
            field_vx = math.cos(mid_heading) * self.vx - math.sin(mid_heading) * self.vy
            field_vy = math.sin(mid_heading) * self.vx + math.cos(mid_heading) * self.vy
            raw_x = self.pose.translation().X() + field_vx * dt
            raw_y = self.pose.translation().Y() + field_vy * dt

            # The field walls are solid: keep the robot center at least a
            # half-length inside the boundary and cancel any velocity
            # pushing through the wall so the robot slides along it.
            margin = max(0.0, self.half_length)
            max_x = max(margin, self.field.length - margin)
            max_y = max(margin, self.field.width - margin)
            new_x = min(max_x, max(margin, raw_x))
            new_y = min(max_y, max(margin, raw_y))

            if new_x != raw_x or new_y != raw_y:
                if new_x != raw_x:
                    field_vx = 0.0
                if new_y != raw_y:
                    field_vy = 0.0
                cos_h = math.cos(heading)
                sin_h = math.sin(heading)
                self.vx = cos_h * field_vx + sin_h * field_vy
                self.vy = -sin_h * field_vx + cos_h * field_vy

            self.pose = Pose2d(Translation2d(new_x, new_y), Rotation2d(next_heading))
            self.sim_time += dt
            self.round_number += 1

            if dt > 1e-6:
                self.acceleration = Translation2d(
                    (self.vx - self._previous_vx) / dt, (self.vy - self._previous_vy) / dt
                )
            self._previous_vx = self.vx
            self._previous_vy = self.vy

            self._update_module_measurements_locked(dt)
            self._update_observations_locked()

    def _chassis_speeds_from_modules_locked(self) -> tuple[ChassisSpeeds, bool]:
        if self.kinematics is None:
            return ChassisSpeeds(), False

        if self._capture_epoch == self._last_epoch:
            return ChassisSpeeds(), False

        if self.kind == "mecanum":
            wheels = MecanumDriveWheelSpeeds(
                frontLeft=self.modules[0].desired_speed,
                frontRight=self.modules[1].desired_speed,
                rearLeft=self.modules[2].desired_speed,
                rearRight=self.modules[3].desired_speed,
            )
            return cast(ChassisSpeeds, self.kinematics.toChassisSpeeds(wheels)), True

        states = tuple(
            SwerveModuleState(module.desired_speed, Rotation2d(module.desired_angle)) for module in self.modules
        )
        return cast(ChassisSpeeds, self.kinematics.toChassisSpeeds(states)), True

    def _update_module_measurements_locked(self, dt: float) -> None:
        if self.kinematics is None:
            return

        if self.kind == "mecanum":
            wheels = cast(
                MecanumDriveWheelSpeeds,
                self.kinematics.toWheelSpeeds(ChassisSpeeds(self.vx, self.vy, self.omega)),
            )
            speeds = (wheels.frontLeft, wheels.frontRight, wheels.rearLeft, wheels.rearRight)
            for module, speed in zip(self.modules, speeds, strict=True):
                module.actual_speed = float(speed)
                module.distance += module.actual_speed * dt
                if module.lateral_encoder is not None:
                    module.lateral_encoder.set_measurement(module.distance, module.actual_speed)
                if module.lateral_motor is not None:
                    module.lateral_motor.set_measurement(module.distance, module.actual_speed)
            return

        states = cast(
            tuple[SwerveModuleState, ...],
            self.kinematics.toSwerveModuleStates(ChassisSpeeds(self.vx, self.vy, self.omega)),
        )
        for module, state in zip(self.modules, states, strict=True):
            module.actual_speed = float(state.speed)
            angle = _nearest_equivalent(float(state.angle.radians()), module.actual_angle)
            module.actual_angle = angle
            module.distance += module.actual_speed * dt

            if module.lateral_encoder is not None:
                module.lateral_encoder.set_measurement(module.distance, module.actual_speed)
            if module.angular_encoder is not None:
                module.angular_encoder.set_measurement(angle / _ROBOT_TWO_PI, module.actual_speed)
            if module.lateral_motor is not None:
                module.lateral_motor.set_measurement(module.distance, module.actual_speed)
            if module.angular_motor is not None:
                module.angular_motor.set_measurement(angle / _ROBOT_TWO_PI, module.actual_speed)

    # ------------------------------------------------------------------
    # Vision
    # ------------------------------------------------------------------

    def camera_observations(self, *, round_number: int | None = None) -> list[CameraObservation]:
        with self.lock:
            if round_number is not None and self._observations_round == round_number:
                return list(self._observations)
            self._update_observations_locked()
            return list(self._observations)

    def _update_observations_locked(self) -> None:
        self._observations = []
        for camera in self.cameras.values():
            tags = self.field.visible_tags(
                self.pose,
                camera.offset,
                fov_degrees=self.fov,
                max_distance=self.max_vision_distance,
                max_tags=8,
            )
            distance = tags[0].distance if tags else 0.0
            self._observations.append(
                CameraObservation(camera=camera.params.name, tags=tags, distance=distance, fov=self.fov)
            )
        self._observations_round = self.round_number

    def sample_vision(self, camera: SimCamera, algo: AprilTagAlgorithmType) -> AprilTagData | None:
        del algo
        with self.lock:
            tags = self.field.visible_tags(
                self.pose,
                camera.offset,
                fov_degrees=self.fov,
                max_distance=self.max_vision_distance,
                max_tags=8,
            )
            if not tags:
                return None

            nearest = tags[0]
            sigma = 0.003 + 0.004 * nearest.distance
            heading_sigma = math.radians(0.10 + 0.06 * nearest.distance)
            noisy_x = self.pose.translation().X() + self._rng.gauss(0.0, sigma)
            noisy_y = self.pose.translation().Y() + self._rng.gauss(0.0, sigma)
            noisy_heading = self.pose.rotation().radians() + self._rng.gauss(0.0, heading_sigma)

            distance = nearest.distance
            area = sum(max(0.0, 0.32 / (item.distance * item.distance)) for item in tags)
            angles = [item.angle for item in tags]
            span = max(angles) - min(angles) if len(angles) > 1 else 0.0
            ambiguity = 0.02 if len(tags) > 1 else min(0.95, 0.12 + 0.035 * distance)
            latency = 0.018 + 0.003 * len(tags)

            return AprilTagData(
                Pose2d(Translation2d(noisy_x, noisy_y), Rotation2d(noisy_heading)),
                latency,
                len(tags),
                span,
                distance,
                area,
                Timer.getFPGATimestamp() - latency,
                ambiguity,
                distance,
            )

    # ------------------------------------------------------------------
    # Dashboard views
    # ------------------------------------------------------------------

    def pose_snapshot(self) -> dict[str, Any]:
        with self.lock:
            pose = self.pose
            return {
                "x": pose.translation().X(),
                "y": pose.translation().Y(),
                "heading": pose.rotation().degrees(),
                "startX": self.start_pose.translation().X(),
                "startY": self.start_pose.translation().Y(),
                "startHeading": self.start_pose.rotation().degrees(),
            }

    def state(self) -> dict[str, Any]:
        with self.lock:
            pose = self.pose
            observations = self._observations
            return {
                "ready": self.kinematics is not None and self._registered_modules >= 4,
                "kind": self.kind,
                "true": {
                    "x": pose.translation().X(),
                    "y": pose.translation().Y(),
                    "heading": pose.rotation().degrees(),
                },
                "start": {
                    "x": self.start_pose.translation().X(),
                    "y": self.start_pose.translation().Y(),
                    "heading": self.start_pose.rotation().degrees(),
                },
                "speed": {"vx": self.vx, "vy": self.vy, "omega": self.omega},
                "acceleration": {"x": self.acceleration.X(), "y": self.acceleration.Y()},
                "gyro": {
                    "yaw": math.degrees(_wrap_angle(pose.rotation().radians() - self.heading_offset)),
                    "rate": math.degrees(self.omega),
                    "offset": math.degrees(self.heading_offset),
                },
                "modules": [
                    {
                        "name": module.name,
                        "speed": module.actual_speed,
                        "desiredSpeed": module.desired_speed,
                        "angle": math.degrees(module.actual_angle),
                        "desiredAngle": math.degrees(module.desired_angle),
                        "distance": module.distance,
                    }
                    for module in self.modules
                ],
                "cameras": [observation.to_json() for observation in observations],
                "motors": [motor.state() for motor in self.motors.values()],
                "simTime": self.sim_time,
                "enabled": self.enabled,
            }

    def field_json(self) -> dict[str, Any]:
        return self.field.to_json()


# ---------------------------------------------------------------------------
# Factory replacement
# ---------------------------------------------------------------------------


def _motor_from_config(config: Constants) -> SimMotor:
    backend = ParseEnum(MotorType, GetString(config, "type"), "motor type")
    params = MotorParameters(
        device_id=GetInt(config, "deviceId"),
        mode=ParseEnum(MotorMode, GetString(config, "mode", "brushless"), "motor mode"),
        inverted=GetBool(config, "inverted"),
        idle=ParseEnum(IdleMode, GetString(config, "idle", "coast"), "idle mode"),
        velocity_factor=GetFloat(config, "velocityFactor"),
        position_factor=GetFloat(config, "positionFactor"),
        current_limit=GetFloat(config, "currentLimit"),
    )
    motor = SimMotor(params, name=GetString(config, "name"), backend=backend)
    _active_world().register_motor(motor)
    return motor


def _create_motor(backend: MotorType, params: MotorParameters) -> SimMotor:
    motor = SimMotor(params, backend=backend)
    _active_world().register_motor(motor)
    return motor


def _encoder_from_config(config: Constants, motors: Mapping[str, Any] | None = None) -> SimEncoder:
    backend = ParseEnum(EncoderType, GetString(config, "type"), "encoder type")
    inverted = GetBool(config, "inverted")

    device_id: int | tuple[int, int] | Any
    if backend == EncoderType.ABSOLUTE:
        motor_name = GetString(config, "motor")
        if not motor_name:
            raise ValueError("Absolute encoder configuration requires a 'motor' entry")
        if motors is None or motor_name not in motors:
            raise KeyError(f"No motor named '{motor_name}' for absolute encoder")
        device_id = motors[motor_name]
    elif backend == EncoderType.WPI:
        device_id = GetChannels(config)
    elif backend == EncoderType.STUB:
        device_id = GetInt(config, "deviceId", 0)
    else:
        device_id = GetInt(config, "deviceId")

    distance_per_pulse = GetFloat(config, "distancePerPulse", 0.0) or None
    encoder = SimEncoder(
        EncoderParameters(device_id, inverted, distance_per_pulse),
        name=GetString(config, "name"),
        backend=backend,
    )
    _active_world().register_encoder(encoder)
    return encoder


def _create_encoder(backend: EncoderType, params: EncoderParameters) -> SimEncoder:
    encoder = SimEncoder(params, backend=backend)
    _active_world().register_encoder(encoder)
    return encoder


def _imu_from_config(config: Constants) -> SimIMU:
    backend = ParseEnum(IMUType, GetString(config, "type"), "IMU type")
    imu = SimIMU(IMUParameters(GetInt(config, "deviceId", 0)), backend=backend)
    _active_world().register_imu(imu)
    return imu


def _create_imu(backend: IMUType, params: IMUParameters) -> SimIMU:
    imu = SimIMU(params, backend=backend)
    _active_world().register_imu(imu)
    return imu


def _camera_from_config(config: Constants) -> SimCamera:
    backend = ParseEnum(CameraType, GetString(config, "type"), "camera type")
    camera = SimCamera(
        CameraParameters(GetString(config, "name"), GetPose3d(config, "offset")),
        backend=backend,
    )
    _active_world().register_camera(camera)
    return camera


def _create_camera(backend: CameraType, params: CameraParameters) -> SimCamera:
    camera = SimCamera(params, backend=backend)
    _active_world().register_camera(camera)
    return camera


def install_hardware(world: SimWorld) -> None:
    """Install ``world`` and replace the hardware factories.

    This must run before the robot modules are imported so their
    ``from hardware import ...`` bindings capture the simulated factories.
    """

    global _ACTIVE_WORLD
    _ACTIVE_WORLD = world

    import hardware
    import hardware.camera
    import hardware.encoder
    import hardware.imu
    import hardware.motor

    hardware.CreateMotorFactory = hardware.CreateMotor  # type: ignore[attr-defined]
    hardware.CreateMotor = _create_motor
    hardware.CreateMotorFromConfig = _motor_from_config
    hardware.CreateEncoder = _create_encoder
    hardware.CreateEncoderFromConfig = _encoder_from_config
    hardware.CreateIMU = _create_imu
    hardware.CreateIMUFromConfig = _imu_from_config
    hardware.CreateCamera = _create_camera
    hardware.CreateCameraFromConfig = _camera_from_config

    hardware.motor.CreateMotor = _create_motor
    hardware.motor.CreateMotorFromConfig = _motor_from_config
    hardware.encoder.CreateEncoder = _create_encoder
    hardware.encoder.CreateEncoderFromConfig = _encoder_from_config
    hardware.imu.CreateIMU = _create_imu
    hardware.imu.CreateIMUFromConfig = _imu_from_config
    hardware.camera.CreateCamera = _create_camera
    hardware.camera.CreateCameraFromConfig = _camera_from_config


def install_physics_hooks(_world: SimWorld) -> None:
    """Patch the real drivetrain modules to report their requested states.

    The hooks look the active world up on every call so a profile restart can
    replace the world without reinstalling the class patches.
    """

    from subsystems.drivetrain.mecanum.module import MecanumModule
    from subsystems.drivetrain.swerve.module import SwerveModule

    if not getattr(SwerveModule, "_simulation_hooked", False):
        original_swerve_init = SwerveModule.__init__
        original_swerve_set = SwerveModule.SetDesiredState

        def swerve_init(self: Any, *args: Any, **kwargs: Any) -> None:
            original_swerve_init(self, *args, **kwargs)
            _active_world().register_swerve_module(self)

        def swerve_set_desired_state(self: Any, state: SwerveModuleState) -> None:
            original_swerve_set(self, state)
            _active_world().capture_swerve(self, state)

        SwerveModule.__init__ = swerve_init  # type: ignore[method-assign]
        SwerveModule.SetDesiredState = swerve_set_desired_state  # type: ignore[method-assign]
        SwerveModule._simulation_hooked = True  # type: ignore[attr-defined]

    if not getattr(MecanumModule, "_simulation_hooked", False):
        original_mecanum_init = MecanumModule.__init__
        original_mecanum_set = MecanumModule.SetDesiredState

        def mecanum_init(self: Any, *args: Any, **kwargs: Any) -> None:
            original_mecanum_init(self, *args, **kwargs)
            _active_world().register_mecanum_module(self)

        def mecanum_set_desired_state(self: Any, state: float) -> None:
            original_mecanum_set(self, state)
            _active_world().capture_mecanum(self, state)

        MecanumModule.__init__ = mecanum_init  # type: ignore[method-assign]
        MecanumModule.SetDesiredState = mecanum_set_desired_state  # type: ignore[method-assign]
        MecanumModule._simulation_hooked = True  # type: ignore[attr-defined]


def current_world() -> SimWorld | None:
    return _ACTIVE_WORLD


__all__ += ["current_world"]
