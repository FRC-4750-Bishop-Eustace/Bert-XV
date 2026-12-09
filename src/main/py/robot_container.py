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

import atexit
import os
from collections.abc import Hashable

import commands2.cmd as cmd
from commands import DriveWithJoystick, FollowPath
from commands2 import Command
from subsystems import Drivetrain, Vision
from utils import (
    AutonomousSelector,
    BuildAuto,
    ConfigurePathPlanner,
    Controller,
    GetInt,
    GetObjectList,
    GetString,
    ListAutoNames,
    ListPathNames,
    Logger,
    TelemetryRecorder,
    constants,
)
from wpilib import DriverStation, Field2d, SmartDashboard


class RobotContainer:
    def __init__(self, logger: "Logger") -> None:
        self.logger = logger

        self.controller = Controller(self.logger, "driver")
        self.dashboard = Controller(self.logger, "dashboard")

        self.field = Field2d()

        self.drivetrain = Drivetrain(self.logger)
        self.drive = DriveWithJoystick(self.drivetrain, self.controller)

        # PathPlanner follows/feedback use this drivetrain; every .path and
        # .auto found in deploy/pathplanner becomes a selectable autonomous.
        ConfigurePathPlanner(self.drivetrain, self.logger)
        self.selector = self._build_autonomous_selector()

        self.vision = Vision(self.logger, self.drivetrain)

        SmartDashboard.putData("Field", self.field)

        self._mode = "disabled"
        self.recorder = TelemetryRecorder(self.logger)
        self.recorder.Start(
            profile=os.environ.get("BERTXV_PROFILE", "default"),
            drivetrain_type=GetString(constants.DRIVETRAIN_CONSTANTS, "type"),
            controllers={
                GetString(entry, "name"): GetInt(entry, "port", -1)
                for entry in GetObjectList(constants.CONTROLLERS_CONSTANTS, "controllers")
            },
            alliance=self._alliance_name(),
            station=self._station(),
        )
        # Finalize the telemetry session (session_end + flush) on process
        # exit; the sim runtime also calls Close() on in-process restarts.
        atexit.register(self.recorder.Close)

        self.SetDefaults()
        self.ConfigureBindings()

    def Close(self) -> None:
        """Finalize telemetry recording for this robot session (idempotent)."""

        self.recorder.Close()

    def SetMode(self, mode: str) -> None:
        self._mode = mode.strip().lower() or "disabled"

    @staticmethod
    def _alliance_name() -> str:
        alliance = DriverStation.getAlliance()
        return alliance.name.lower() if alliance is not None else ""

    @staticmethod
    def _station() -> int:
        try:
            return int(DriverStation.getLocation() or 0)
        except Exception:
            return 0

    def _inputs_snapshot(self) -> dict[str, object]:
        snapshot: dict[str, object] = {}
        for controller in (self.controller, self.dashboard):
            hid = controller.hid
            if hid is None:
                continue
            name = controller.name or "controller"
            axes = [round(float(controller.GetAxis(index)), 4) for index in range(hid.getAxisCount())]
            buttons = 0
            for button in range(1, hid.getButtonCount() + 1):
                if controller.GetButton(button, False):
                    buttons |= 1 << (button - 1)
            povs = [int(controller.GetPOV(index)) for index in range(hid.getPOVCount())]
            snapshot[name] = {"axes": axes, "buttons": buttons, "povs": povs}
        return snapshot

    def SetDefaults(self) -> None:
        self.drivetrain.setDefaultCommand(self.drive)

    def _build_autonomous_selector(self) -> Command:
        choices: dict[Hashable, Command] = {"None": cmd.none()}
        try:
            for path_name in ListPathNames():
                choices[f"Path: {path_name}"] = FollowPath(self.drivetrain, path_name)
            for auto_name in ListAutoNames():
                auto = BuildAuto(auto_name, self.logger)
                if auto is not None:
                    choices[f"Auto: {auto_name}"] = auto
        except Exception as error:
            self.logger.Except("Could not discover PathPlanner paths/autos", error)
            return AutonomousSelector({"None": cmd.none()})
        return AutonomousSelector(choices)

    def ConfigureBindings(self) -> None:
        self.controller.Bind("faceDown", cmd.runOnce, self.drive.ToggleFieldRelative, self.drivetrain)

    def UpdateField(self) -> None:
        pose = self.drivetrain.GetPose()
        self.field.setRobotPose(pose)
        self.recorder.Update(
            pose=pose,
            speeds=self.drivetrain.GetChassisSpeeds(),
            gyro_yaw=float(self.drivetrain.gyro.GetYaw() or 0.0),
            gyro_rate=float(self.drivetrain.gyro.GetRate() or 0.0),
            modules=self.drivetrain.GetModuleTelemetry(),
            vision=self.vision.GetLastMeasurement(),
            inputs=self._inputs_snapshot(),
            mode=self._mode,
            enabled=DriverStation.isEnabled(),
            alliance=self._alliance_name(),
            station=self._station(),
        )

    def GetAutonomousCommand(self) -> Command:
        return self.selector
