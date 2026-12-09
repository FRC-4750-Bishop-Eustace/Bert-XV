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

from typing import Protocol

from hardware import IMU
from utils import GetString, Logger, constants
from wpimath.controller import ProfiledPIDController
from wpimath.geometry import Pose2d, Rotation2d, Translation2d
from wpimath.kinematics import ChassisSpeeds

from ..subsystem_base import SubsystemBase


class PoseEstimator(Protocol):
    """The pose estimator operations shared by the drivetrain and vision code"""

    def getEstimatedPosition(self) -> Pose2d:
        raise NotImplementedError

    def addVisionMeasurement(self, visionRobotPose: Pose2d, timestamp: float) -> None:
        raise NotImplementedError

    def setVisionMeasurementStdDevs(self, visionMeasurementStdDevs: tuple[float, float, float]) -> None:
        raise NotImplementedError


class Drivetrain(SubsystemBase):
    """Common drivetrain interface; constructing one selects the configured implementation"""

    gyro: IMU
    estimator: PoseEstimator
    angularPid: ProfiledPIDController

    # `parent` is consumed by the selected subclass's `__init__`
    def __new__(cls, parent: Logger) -> Drivetrain:  # noqa: ARG004
        if cls is Drivetrain:
            kind = GetString(constants.DRIVETRAIN_CONSTANTS, "type").strip().lower()
            if kind == "swerve":
                from .swerve.drivetrain import SwerveDrivetrain

                cls = SwerveDrivetrain
            elif kind == "mecanum":
                from .mecanum.drivetrain import MecanumDrivetrain

                cls = MecanumDrivetrain
            else:
                raise ValueError(f"Unknown drivetrain type '{kind}' (expected 'swerve' or 'mecanum')")

        return super().__new__(cls)

    def Drive(self, x: float, y: float, theta: float, field_relative: bool, period: float = 0.02) -> None:
        raise NotImplementedError

    def DriveChassisSpeeds(self, speeds: ChassisSpeeds) -> None:
        """Drive with robot-relative chassis speeds (e.g. from PathPlanner)"""
        raise NotImplementedError

    def Stop(self) -> None:
        raise NotImplementedError

    def GetPose(self) -> Pose2d:
        raise NotImplementedError

    def GetPosition(self) -> Translation2d:
        raise NotImplementedError

    def GetRotation(self) -> Rotation2d:
        raise NotImplementedError

    def GetChassisSpeeds(self) -> ChassisSpeeds:
        """The last commanded (discretized) chassis speeds, for telemetry"""
        return ChassisSpeeds()

    def GetMeasuredChassisSpeeds(self) -> ChassisSpeeds:
        """Robot-relative chassis speeds measured from the modules, for feedback loops"""
        return ChassisSpeeds()

    def ResetPose(self, pose: Pose2d) -> None:
        """Reset the pose estimator to ``pose`` (keeping the current gyro heading)"""
        raise NotImplementedError

    def GetModuleTelemetry(self) -> list[list[float]]:
        """Per-module ``[distance_m, speed_mps, angle_deg]`` rows, for telemetry"""
        return []
