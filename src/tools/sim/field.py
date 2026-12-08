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

"""Official FRC field metadata used by the simulation dashboard.

The AprilTag positions and the field dimensions come from WPILib's
``AprilTagFieldLayout`` rather than from values copied into this project, so
the dashboard always matches the field used by the robot code.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from robotpy_apriltag import AprilTagField, AprilTagFieldLayout
from wpimath.geometry import Pose2d, Rotation2d, Transform2d, Translation2d

__all__ = [
    "BLUE",
    "RED",
    "FieldMap",
    "Tag",
    "VisibleTag",
]

BLUE: Final = "blue"
RED: Final = "red"

_ALLIANCE_STATIONS: Final = ("blue", "red")


@dataclass(frozen=True, slots=True)
class Tag:
    """A single AprilTag on the official field."""

    id: int
    x: float
    y: float
    z: float
    yaw: float

    def to_json(self) -> dict[str, float | int]:
        return {
            "id": self.id,
            "x": self.x,
            "y": self.y,
            "z": self.z,
            "yaw": self.yaw,
        }


@dataclass(frozen=True, slots=True)
class VisibleTag:
    """A tag observed by a simulated camera."""

    tag: Tag
    distance: float
    angle: float

    def to_json(self) -> dict[str, float | int]:
        return {
            "id": self.tag.id,
            "distance": self.distance,
            "angle": self.angle,
        }


class FieldMap:
    """The official field layout plus deterministic starting poses."""

    def __init__(self, layout: AprilTagFieldLayout | None = None) -> None:
        self.layout = layout or AprilTagFieldLayout.loadField(AprilTagField.kDefaultField)
        self.length = float(self.layout.getFieldLength())
        self.width = float(self.layout.getFieldWidth())
        self.name = "2026 Rebuilt (welded)"

        self.tags: tuple[Tag, ...] = tuple(
            sorted(
                (
                    Tag(
                        id=int(tag.ID),
                        x=float(tag.pose.translation().X()),
                        y=float(tag.pose.translation().Y()),
                        z=float(tag.pose.translation().Z()),
                        yaw=math.degrees(float(tag.pose.rotation().Z())),
                    )
                    for tag in self.layout.getTags()
                ),
                key=lambda tag: tag.id,
            )
        )

        self.tags_by_id: dict[int, Tag] = {tag.id: tag for tag in self.tags}

    def alliance_start_pose(self, alliance: str, station: int) -> Pose2d:
        """Return the field-side starting pose for an alliance station.

        Stations are numbered from the driver's left to right.  Blue starts
        against the ``x = 0`` wall facing ``+X``; red starts against the
        ``x = length`` wall facing ``-X``.
        """

        normalized = alliance.strip().lower()
        if normalized not in _ALLIANCE_STATIONS:
            raise ValueError(f"Unknown alliance '{alliance}'")

        station = max(1, min(3, int(station)))
        # Station 1 is on the driver's left.  Looking toward the field from
        # the blue wall, +Y is left; from the red wall, -Y is left.
        blue_ys = (0.75, 0.5, 0.25)
        red_ys = (0.25, 0.5, 0.75)
        fraction = (blue_ys if normalized == BLUE else red_ys)[station - 1]
        y = self.width * fraction

        if normalized == BLUE:
            return Pose2d(1.0, y, Rotation2d(0.0))
        return Pose2d(self.length - 1.0, y, Rotation2d.fromDegrees(180.0))

    def start_poses(self) -> dict[str, dict[str, list[float]]]:
        result: dict[str, dict[str, list[float]]] = {}
        for alliance in _ALLIANCE_STATIONS:
            stations: dict[str, list[float]] = {}
            for station in (1, 2, 3):
                pose = self.alliance_start_pose(alliance, station)
                stations[str(station)] = [
                    pose.translation().X(),
                    pose.translation().Y(),
                    pose.rotation().degrees(),
                ]
            result[alliance] = stations
        return result

    def visible_tags(
        self,
        robot_pose: Pose2d,
        camera_offset: Pose2d,
        *,
        fov_degrees: float = 70.0,
        max_distance: float = 6.5,
        max_tags: int = 8,
    ) -> list[VisibleTag]:
        """Return the tags a camera at ``camera_offset`` can see."""

        camera_pose = robot_pose.transformBy(Transform2d(camera_offset.translation(), camera_offset.rotation()))
        camera_x = camera_pose.translation().X()
        camera_y = camera_pose.translation().Y()
        camera_heading = camera_pose.rotation().radians()
        half_fov = math.radians(max(5.0, fov_degrees) / 2.0)

        visible: list[VisibleTag] = []
        for tag in self.tags:
            dx = tag.x - camera_x
            dy = tag.y - camera_y
            distance = math.hypot(dx, dy)
            if distance <= 1e-6 or distance > max_distance:
                continue

            angle = math.atan2(dy, dx) - camera_heading
            angle = math.atan2(math.sin(angle), math.cos(angle))
            if abs(angle) > half_fov:
                continue

            visible.append(VisibleTag(tag=tag, distance=distance, angle=math.degrees(angle)))

        visible.sort(key=lambda item: item.distance)
        return visible[:max_tags]

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "length": self.length,
            "width": self.width,
            "tags": [tag.to_json() for tag in self.tags],
            "startPoses": self.start_poses(),
        }

    def tag_pose(self, tag_id: int, alliance: str = BLUE) -> Pose2d:
        """Return a tag's pose in the blue-origin field frame.

        The layout is stored in the blue-origin frame, so the red variant is
        only useful to callers that mirror the field themselves.  The sim
        dashboard always uses the blue-origin frame.
        """

        tag = self.tags_by_id.get(int(tag_id))
        if tag is None:
            raise KeyError(f"Unknown AprilTag id {tag_id}")

        rotation = Rotation2d.fromDegrees(tag.yaw)
        if alliance.strip().lower() == RED:
            rotation = Rotation2d.fromDegrees(180.0) - rotation

        return Pose2d(Translation2d(tag.x, tag.y), rotation)
