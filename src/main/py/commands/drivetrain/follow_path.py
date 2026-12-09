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

"""Follow a PathPlanner path with the project drivetrain.

Wraps ``pathplannerlib``'s ``FollowPathCommand`` (trajectory generation,
holonomic feedback and event markers) and adapts it to this project's
``Drivetrain`` interface:

* pose feedback from :meth:`Drivetrain.GetPose`,
* measured robot-relative speeds from :meth:`Drivetrain.GetMeasuredChassisSpeeds`,
* drive output through :meth:`Drivetrain.DriveChassisSpeeds` (the modules'
  own velocity PID/feedforward handles the rest, so PathPlanner's
  feedforwards are ignored).

Works the same on the swerve (``default``) and mecanum (``xrp``) profiles:
the trajectory is generated for a holonomic ``RobotConfig`` built from the
active profile, and wheel-speed saturation in the drivetrain protects a
slower drivetrain if a path was authored with faster constraints.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from commands2 import Command
from pathplannerlib.commands import FollowPathCommand
from pathplannerlib.controller import PPHolonomicDriveController
from pathplannerlib.path import PathPlannerPath
from pathplannerlib.util import DriveFeedforwards, FlippingUtil
from subsystems import Drivetrain
from utils.pathplanner import BuildHolonomicController, BuildRobotConfig, LoadPath, ShouldFlipPath
from wpimath.kinematics import ChassisSpeeds

if TYPE_CHECKING:
    from wpimath.geometry import Pose2d


class FollowPath(Command):
    """Follow a PathPlanner path (from a ``.path`` file name or a loaded path).

    Args:
        drivetrain: The drivetrain to drive.
        path: Name of a path in ``deploy/pathplanner/paths`` (without the
            ``.path`` suffix), or an already-loaded ``PathPlannerPath``.
        reset_to_start: Reset the pose estimator to the path's ideal
            starting pose (flipped for the red alliance) before following,
            the usual behaviour for an autonomous routine.  Pass ``False``
            when testing mid-field or chaining paths in a routine.

    A path that cannot be loaded or followed only logs an error and makes
    the command finish immediately — it never takes the robot down.
    """

    def __init__(
        self,
        drivetrain: Drivetrain,
        path: str | PathPlannerPath,
        *,
        reset_to_start: bool = True,
    ) -> None:
        # No super().__init__(): commands2 sets up the command in __new__
        # (and its __init__ is untyped), matching DriveWithJoystick.
        self.drivetrain = drivetrain
        self._reset_to_start = reset_to_start
        self._controller: PPHolonomicDriveController | None = None
        self._inner: FollowPathCommand | None = None

        logger = drivetrain.logger
        resolved: PathPlannerPath | None = None
        if isinstance(path, str):
            resolved = LoadPath(path, logger)
            self._path_name = path
        else:
            resolved = path
            self._path_name = path.name

        self._path = resolved
        self.setName(f"FollowPath({self._path_name})" if self._path_name else "FollowPath")
        self.addRequirements(self.drivetrain)

        if resolved is None:
            return

        def output(speeds: ChassisSpeeds, _feedforwards: DriveFeedforwards) -> None:
            drivetrain.DriveChassisSpeeds(speeds)

        try:
            self._controller = BuildHolonomicController()
            self._inner = FollowPathCommand(
                resolved,
                drivetrain.GetPose,
                drivetrain.GetMeasuredChassisSpeeds,
                output,
                self._controller,
                BuildRobotConfig(logger),
                ShouldFlipPath,
                drivetrain,
            )
        except Exception as error:
            logger.Except(f"Could not prepare PathPlanner path '{self._path_name}'", error, path=self._path_name)
            self._inner = None
            self._controller = None

    def _starting_pose(self) -> Pose2d | None:
        if self._path is None:
            return None
        start = cast("Pose2d | None", self._path.getStartingHolonomicPose())
        if start is not None and ShouldFlipPath() and not self._path.preventFlipping:
            start = cast("Pose2d", FlippingUtil.flipFieldPose(start))
        return start

    def initialize(self) -> None:
        if self._inner is None or self._path is None:
            self.drivetrain.logger.Error(
                "FollowPath has no path to follow",
                path=self._path_name,
            )
            return

        if self._reset_to_start:
            start = self._starting_pose()
            if start is not None:
                self.drivetrain.ResetPose(start)

        self._inner.initialize()
        self.drivetrain.logger.Info(
            f"Following PathPlanner path '{self._path_name}'",
            path=self._path_name,
            reset_to_start=self._reset_to_start,
        )

    def execute(self) -> None:
        if self._inner is not None:
            self._inner.execute()

    def isFinished(self) -> bool:
        return self._inner is None or bool(self._inner.isFinished())

    def end(self, interrupted: bool) -> None:
        if self._inner is None:
            return

        if not interrupted and self._controller is not None:
            try:
                error = self._controller.getPositionalError()
            except Exception:  # controller never calculated (cancelled instantly)
                error = -1.0
            self.drivetrain.logger.Info(
                f"Finished PathPlanner path '{self._path_name}'",
                path=self._path_name,
                positional_error_m=round(error, 3),
            )

        self._inner.end(interrupted)
