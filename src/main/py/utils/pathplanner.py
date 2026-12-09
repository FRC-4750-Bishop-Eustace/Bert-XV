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

"""PathPlanner (pathplannerlib) integration helpers.

Everything PathPlanner needs from the robot — pose/speed feedback, the drive
output, the robot configuration and the path-following controller — is wired
to the project drivetrain here, once, instead of at every call site.

Paths (``.path``) and autonomous routines (``.auto``) live in the standard
PathPlanner deploy layout::

    deploy/pathplanner/paths/*.path
    deploy/pathplanner/autos/*.auto
    deploy/pathplanner/settings.json   (generated for the GUI, see WriteGUISettings)

The robot configuration is built from the active profile's drivetrain
constants (see :func:`BuildRobotConfig`), so the swerve (``default``) and
mecanum (``xrp``) profiles each get trajectory generation parameters that
match their hardware.  Both drivetrains are holonomic, so both use a
holonomic ``RobotConfig``/``PPHolonomicDriveController``; only the module
geometry and limits differ.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from commands2 import Command
from pathplannerlib.auto import AutoBuilder
from pathplannerlib.config import ModuleConfig, PIDConstants, RobotConfig
from pathplannerlib.controller import PPHolonomicDriveController
from pathplannerlib.path import PathPlannerPath
from pathplannerlib.pathfinders import LocalADStar
from pathplannerlib.pathfinding import Pathfinding
from pathplannerlib.util import DriveFeedforwards
from wpilib import DriverStation, getDeployDirectory
from wpimath.geometry import Translation2d
from wpimath.kinematics import ChassisSpeeds
from wpimath.system.plant import DCMotor

from . import constants as _constants
from .constants import Constants, GetFloat, GetNumbers, GetObject, GetString
from .logger import Logger

if TYPE_CHECKING:
    from subsystems.drivetrain.drivetrain import Drivetrain

__all__ = [
    "BuildAuto",
    "BuildHolonomicController",
    "BuildRobotConfig",
    "ConfigurePathPlanner",
    "IsPathPlannerConfigured",
    "ListAutoNames",
    "ListPathNames",
    "LoadPath",
    "ShouldFlipPath",
    "WriteGUISettings",
]

_MOTOR_FACTORIES: Final[dict[str, Callable[[int], DCMotor]]] = {
    "krakenX60": DCMotor.krakenX60,
    "krakenX60FOC": DCMotor.krakenX60FOC,
    "krakenX44": DCMotor.krakenX44,
    "falcon500": DCMotor.falcon500,
    "falcon500FOC": DCMotor.falcon500FOC,
    "vortex": DCMotor.neoVortex,
    "NEO": DCMotor.NEO,
    "NEO550": DCMotor.NEO550,
    "CIM": DCMotor.CIM,
    "miniCIM": DCMotor.miniCIM,
}

# The drivetrain the PathPlanner AutoBuilder suppliers read from.  The sim
# runtime recreates the robot (and its drivetrain) in-process on a profile
# switch, while AutoBuilder can only be configured once per process, so the
# suppliers go through this holder and ConfigurePathPlanner simply repoints
# it at the live drivetrain on every boot.
_active_drivetrain: Drivetrain | None = None


def _active() -> Drivetrain:
    if _active_drivetrain is None:
        raise RuntimeError("PathPlanner was used before ConfigurePathPlanner() was called")
    return _active_drivetrain


def _drivetrain_constants() -> Constants:
    return _constants.DRIVETRAIN_CONSTANTS


def _pathplanner_constants() -> Constants:
    """The optional ``pathplanner`` section of drivetrain.json ({} when absent)"""

    try:
        return GetObject(_drivetrain_constants(), "pathplanner")
    except (KeyError, TypeError):
        return {}


def _deploy_pathplanner_dir() -> Path:
    return Path(getDeployDirectory()) / "pathplanner"


def ShouldFlipPath() -> bool:
    """Whether authored (blue-origin) paths must be flipped for the current alliance"""

    alliance = DriverStation.getAlliance()
    return alliance is not None and alliance == DriverStation.Alliance.kRed


def _motor_gearbox(motor_type: str, reduction: float, logger: Logger) -> DCMotor:
    factory = _MOTOR_FACTORIES.get(motor_type.strip())
    if factory is None:
        logger.Warning(
            f"Unknown PathPlanner motor type '{motor_type}', falling back to NEO",
            motor_type=motor_type,
        )
        factory = DCMotor.NEO
    return factory(1).withReduction(reduction)


def BuildRobotConfig(logger: Logger) -> RobotConfig:
    """Build the PathPlanner robot configuration from the active profile.

    Values come from the profile's ``drivetrain.json``: module geometry,
    wheel radius, gearing and speed limits are read directly; mass, MOI,
    wheel friction, motor model and current limit come from the optional
    ``pathplanner`` section with sane defaults for a competition robot.
    """

    drivetrain = _drivetrain_constants()
    settings = _pathplanner_constants()

    half_length = GetFloat(drivetrain, "chassisHalfLength", 0.3)
    module_offsets = [
        Translation2d(half_length, half_length),  # Front left
        Translation2d(half_length, -half_length),  # Front right
        Translation2d(-half_length, half_length),  # Back left
        Translation2d(-half_length, -half_length),  # Back right
    ]

    module_config = ModuleConfig(
        GetFloat(drivetrain, "wheelRadius", 0.05),
        GetFloat(settings, "maxDriveSpeed", GetFloat(drivetrain, "maxLateralSpeed", 1.0)),
        GetFloat(settings, "wheelCOF", 1.0),
        _motor_gearbox(
            GetString(settings, "driveMotorType", "NEO"),
            GetFloat(drivetrain, "driveReduction", 1.0),
            logger,
        ),
        GetFloat(settings, "driveCurrentLimit", 40.0),
        1,
    )

    return RobotConfig(
        GetFloat(settings, "robotMassKg", 31.75),
        GetFloat(settings, "robotMOI", 6.0),
        module_config,
        moduleOffsets=module_offsets,
    )


def _pid_constants(settings: Constants, key: str, drivetrain: Constants, fallback_key: str) -> PIDConstants:
    try:
        gains = GetNumbers(settings, key, 3)
    except (KeyError, TypeError):
        gains = GetNumbers(drivetrain, fallback_key, 3)
    return PIDConstants(gains[0], gains[1], gains[2], 0.0)


def BuildHolonomicController() -> PPHolonomicDriveController:
    """Build the holonomic path-following controller for the active profile.

    Gains come from the ``pathplanner`` section of drivetrain.json
    (``translationPID``/``rotationPID``) and fall back to the drivetrain's
    own ``lateralPID``/``angularPID`` gains.
    """

    drivetrain = _drivetrain_constants()
    settings = _pathplanner_constants()
    return PPHolonomicDriveController(
        _pid_constants(settings, "translationPID", drivetrain, "lateralPID"),
        _pid_constants(settings, "rotationPID", drivetrain, "angularPID"),
    )


def IsPathPlannerConfigured() -> bool:
    """Whether the PathPlanner AutoBuilder has been configured in this process"""

    return bool(AutoBuilder.isConfigured())


def ConfigurePathPlanner(drivetrain: Drivetrain, logger: Logger) -> bool:
    """Wire PathPlanner to ``drivetrain`` (pose, measured speeds, drive output).

    Safe to call on every robot boot: the AutoBuilder is configured only
    once per process, later calls just repoint the suppliers at the live
    drivetrain.  Returns ``False`` (after logging) if configuration fails,
    so a PathPlanner problem can never take the robot down with it.
    """

    global _active_drivetrain
    _active_drivetrain = drivetrain

    if AutoBuilder.isConfigured():
        logger.Debug("PathPlanner AutoBuilder already configured, suppliers repointed")
        return True

    def output(speeds: ChassisSpeeds, _feedforwards: DriveFeedforwards) -> None:
        # Feedforwards are intentionally unused: the drivetrain modules run
        # their own velocity PID + feedforward on the requested wheel speeds.
        _active().DriveChassisSpeeds(speeds)

    try:
        try:
            Pathfinding.setPathfinder(LocalADStar())
        except Exception as error:  # pathfinding is optional; path following is not
            logger.Warning("PathPlanner pathfinding unavailable", error=str(error))

        AutoBuilder.configure(
            lambda: _active().GetPose(),
            lambda pose: _active().ResetPose(pose),
            lambda: _active().GetMeasuredChassisSpeeds(),
            output,
            BuildHolonomicController(),
            BuildRobotConfig(logger),
            ShouldFlipPath,
            drivetrain,
        )
    except Exception as error:
        logger.Except("Failed to configure PathPlanner", error)
        return False

    WriteGUISettings(logger)
    logger.Info(
        "PathPlanner configured",
        paths=ListPathNames(),
        autos=ListAutoNames(),
    )
    return True


def LoadPath(name: str, logger: Logger) -> PathPlannerPath | None:
    """Load a ``deploy/pathplanner/paths/<name>.path`` file, or ``None`` on failure"""

    try:
        path = PathPlannerPath.fromPathFile(name)
    except Exception as error:
        logger.Except(f"Could not load PathPlanner path '{name}'", error, path=name)
        return None

    if not path.name:
        path.name = name
    return path


def BuildAuto(name: str, logger: Logger) -> Command | None:
    """Build a ``deploy/pathplanner/autos/<name>.auto`` routine, or ``None`` on failure"""

    if not IsPathPlannerConfigured():
        logger.Warning(f"Cannot build PathPlanner auto '{name}': PathPlanner is not configured")
        return None

    try:
        return cast(Command, AutoBuilder.buildAuto(name))
    except Exception as error:
        logger.Except(f"Could not build PathPlanner auto '{name}'", error, auto=name)
        return None


def ListPathNames() -> list[str]:
    """Names of every path in ``deploy/pathplanner/paths`` (without the ``.path`` suffix)"""

    directory = _deploy_pathplanner_dir() / "paths"
    if not directory.is_dir():
        return []
    return sorted(entry.stem for entry in directory.glob("*.path"))


def ListAutoNames() -> list[str]:
    """Names of every auto in ``deploy/pathplanner/autos`` (without the ``.auto`` suffix)"""

    directory = _deploy_pathplanner_dir() / "autos"
    if not directory.is_dir():
        return []
    return sorted(entry.stem for entry in directory.glob("*.auto"))


def WriteGUISettings(logger: Logger) -> bool:
    """Generate ``deploy/pathplanner/settings.json`` for the PathPlanner GUI.

    The file is only written when missing, so settings adjusted in the GUI
    are never clobbered.  The robot itself always builds its configuration
    from the profile constants; this file exists so the GUI opens with the
    same robot the code will drive.
    """

    destination = _deploy_pathplanner_dir() / "settings.json"
    if destination.exists():
        return True

    drivetrain = _drivetrain_constants()
    settings = _pathplanner_constants()
    half_length = GetFloat(drivetrain, "chassisHalfLength", 0.3)

    payload = {
        "holonomicMode": True,
        "robotMass": GetFloat(settings, "robotMassKg", 31.75),
        "robotMOI": GetFloat(settings, "robotMOI", 6.0),
        "driveWheelRadius": GetFloat(drivetrain, "wheelRadius", 0.05),
        "driveGearing": GetFloat(drivetrain, "driveReduction", 1.0),
        "maxDriveSpeed": GetFloat(settings, "maxDriveSpeed", GetFloat(drivetrain, "maxLateralSpeed", 1.0)),
        "wheelCOF": GetFloat(settings, "wheelCOF", 1.0),
        "driveMotorType": GetString(settings, "driveMotorType", "NEO"),
        "driveCurrentLimit": GetFloat(settings, "driveCurrentLimit", 40.0),
        "flModuleX": half_length,
        "flModuleY": half_length,
        "frModuleX": half_length,
        "frModuleY": -half_length,
        "blModuleX": -half_length,
        "blModuleY": half_length,
        "brModuleX": -half_length,
        "brModuleY": -half_length,
    }

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        logger.Warning("Could not write PathPlanner GUI settings", error=str(error), path=str(destination))
        return False

    logger.Info("Wrote PathPlanner GUI settings", path=str(destination))
    return True
