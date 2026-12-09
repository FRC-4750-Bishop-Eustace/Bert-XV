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

import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from wpimath.geometry import Pose2d
from wpimath.kinematics import ChassisSpeeds

from .logger import Logger
from .uuid import GetLogDirectory

__all__ = [
    "TelemetryRecorder",
]

_DEFAULT_MAX_BYTES = 256 * 1024 * 1024
_DEFAULT_MIN_FREE_BYTES = 64 * 1024 * 1024
_ENV_DIR = "BERTXV_TELEMETRY_DIR"
_ENV_MAX_BYTES = "BERTXV_TELEMETRY_MAX_BYTES"
_ENV_MIN_FREE_BYTES = "BERTXV_TELEMETRY_MIN_FREE_BYTES"
_ENV_ENABLED = "BERTXV_TELEMETRY_ENABLED"


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _env_disabled() -> bool:
    return os.environ.get(_ENV_ENABLED, "").strip().lower() in {"0", "false", "no", "off"}


def _round(value: float, digits: int = 4) -> float:
    return round(float(value), digits)


def _now() -> float:
    """Recording clock: wall/monotonic seconds.

    On a real roboRIO this tracks FPGA time 1:1.  In simulation the HAL
    FPGA clock advances faster than wall time (the sim loop steps it in
    addition to the driver's stepTiming), which would dilate recordings;
    the monotonic clock keeps sim-recorded sessions replayable at real
    time.  Only differences within a file are used.
    """

    return time.monotonic()


class TelemetryRecorder:
    """Buffered, gated JSONL telemetry recorder (one file per robot boot).

    The recorder is the robot-side half of pose/data backtracking: the
    simulation tool replays these files (ghost playback and input
    re-simulation).  Recording is deliberately frugal:

    * nothing is sampled while the robot is disabled (mode transitions and
      enable/disable edges are still recorded as events);
    * while enabled but stationary with unchanged controller inputs, only
      a 1 Hz heartbeat sample is written instead of 50 Hz samples;
    * samples stop if the log volume would exceed its disk budget.  The
      recorder publishes ``/Telemetry/CleanupRequested`` and waits for a
      human to set ``/Telemetry/ConfirmCleanup`` before deleting the
      oldest log files — it never deletes data unconfirmed.
    """

    def __init__(self, logger: Logger) -> None:
        self.logger = logger.Child("telemetry")

        env_dir = os.environ.get(_ENV_DIR, "").strip()
        self._env_dir = Path(env_dir) if env_dir else None
        self.directory = self._env_dir or GetLogDirectory()
        self._cleanup_root = self._env_dir or GetLogDirectory().parent

        max_bytes = _env_int(_ENV_MAX_BYTES)
        min_free = _env_int(_ENV_MIN_FREE_BYTES)
        enabled = not _env_disabled()
        try:
            from . import constants as robot_constants
            from .constants import GetBool, GetInt

            general = robot_constants.GENERAL_CONSTANTS
            if max_bytes is None:
                max_bytes = GetInt(general, "telemetryMaxBytes", _DEFAULT_MAX_BYTES)
            if min_free is None:
                min_free = GetInt(general, "telemetryMinFreeBytes", _DEFAULT_MIN_FREE_BYTES)
            if not GetBool(general, "telemetryEnabled", True):
                enabled = False
        except Exception:
            pass

        self._max_bytes = max(0, max_bytes if max_bytes is not None else _DEFAULT_MAX_BYTES)
        self._min_free_bytes = max(0, min_free if min_free is not None else _DEFAULT_MIN_FREE_BYTES)
        self._enabled_setting = enabled

        self._file: TextIO | None = None
        self._path: Path | None = None
        self._mode: str | None = None
        self._was_enabled = False
        self._last_pose: Pose2d | None = None
        self._last_inputs_key: str | None = None
        self._last_vision_t: float | None = None
        self._quiet = False
        self._last_sample_mono = 0.0
        self._last_flush_mono = 0.0
        self._samples_written = 0
        self._samples_dropped = 0
        self._update_count = 0
        self._bytes_since_check = 0
        self._last_space_check = time.monotonic()
        self._cleanup_requested = False
        self._paused = False
        self._confirm_consumed = False
        self._warned_at = 0.0

        self._pose_pub: Any = None
        self._recording_pub: Any = None
        self._cleanup_pub: Any = None
        self._confirm_sub: Any = None
        try:
            import ntcore

            table = ntcore.NetworkTableInstance.getDefault().getTable("Telemetry")
            self._pose_pub = table.getStructTopic("Pose", Pose2d).publish()
            self._recording_pub = table.getBooleanTopic("Recording").publish()
            self._cleanup_pub = table.getBooleanTopic("CleanupRequested").publish()
            self._confirm_sub = table.getBooleanTopic("ConfirmCleanup").subscribe(False)
        except Exception as error:  # pragma: no cover - NT must never block the robot
            self.logger.Warning("Telemetry NetworkTables unavailable", error=str(error))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def recording(self) -> bool:
        return self._file is not None and not self._paused

    def Start(
        self,
        *,
        profile: str,
        drivetrain_type: str,
        controllers: dict[str, int],
        alliance: str,
        station: int,
    ) -> None:
        if not self._enabled_setting:
            self.logger.Telemetry("recording_disabled", False, reason="configuration")
            return

        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = self.directory / f"telemetry_{stamp}.jsonl"
            suffix = 1
            while path.exists():
                suffix += 1
                path = self.directory / f"telemetry_{stamp}_{suffix}.jsonl"

            self._path = path
            self._file = path.open("w", encoding="utf-8", buffering=8192)
            self._last_space_check = time.monotonic()
            self._bytes_since_check = 0
            self._write(
                {
                    "type": "session_start",
                    "t": _round(_now()),
                    "wall": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                    "profile": profile,
                    "drivetrain": drivetrain_type,
                    "controllers": controllers,
                    "alliance": alliance,
                    "station": station,
                }
            )
            self._publish_recording()
            self.logger.Telemetry("session_start", path.name, profile=profile, drivetrain=drivetrain_type)
        except Exception as error:  # pragma: no cover - recording must never block startup
            self._file = None
            self.logger.Warning("Telemetry recording could not start", error=str(error))

    def Close(self) -> None:
        try:
            import atexit

            atexit.unregister(self.Close)
        except Exception:  # pragma: no cover - shutdown safety
            pass
        if self._file is None:
            return
        try:
            self._write(
                {
                    "type": "session_end",
                    "t": _round(_now()),
                    "samples": self._samples_written,
                    "dropped": self._samples_dropped,
                }
            )
            self._file.flush()
            self._file.close()
        except Exception:  # pragma: no cover - shutdown safety
            pass
        self._file = None
        self._publish_recording()

    # ------------------------------------------------------------------
    # Per-loop update (called from RobotContainer.UpdateField)
    # ------------------------------------------------------------------

    def Update(
        self,
        *,
        pose: Pose2d,
        speeds: ChassisSpeeds,
        gyro_yaw: float,
        gyro_rate: float,
        modules: list[list[float]],
        vision: list[float] | None,
        inputs: dict[str, Any],
        mode: str,
        enabled: bool,
        alliance: str,
        station: int,
    ) -> None:
        try:
            self._update(
                pose=pose,
                speeds=speeds,
                gyro_yaw=gyro_yaw,
                gyro_rate=gyro_rate,
                modules=modules,
                vision=vision,
                inputs=inputs,
                mode=mode,
                enabled=enabled,
                alliance=alliance,
                station=station,
            )
        except Exception as error:  # pragma: no cover - telemetry must never break the loop
            now = time.monotonic()
            if now - self._warned_at > 5.0:
                self._warned_at = now
                self.logger.Warning("Telemetry update failed", error=str(error))

    def _update(
        self,
        *,
        pose: Pose2d,
        speeds: ChassisSpeeds,
        gyro_yaw: float,
        gyro_rate: float,
        modules: list[list[float]],
        vision: list[float] | None,
        inputs: dict[str, Any],
        mode: str,
        enabled: bool,
        alliance: str,
        station: int,
    ) -> None:
        if self._pose_pub is not None:
            self._pose_pub.set(pose)

        if self._file is None:
            return

        self._update_count += 1
        now_mono = time.monotonic()
        stamp = _round(_now())

        # Disk-budget checks must run even while disabled or paused for
        # cleanup: a pending confirmation is processed here, and pausing
        # happens inside _check_space itself.
        if self._update_count % 250 == 0:
            self._check_space()

        # Flush at most once a second regardless of mode, so recent
        # samples survive a crash or power loss while disabled/paused.
        if now_mono - self._last_flush_mono >= 1.0:
            self._last_flush_mono = now_mono
            self._file.flush()

        if mode != self._mode:
            self._mode = mode
            self._write({"type": "mode", "t": stamp, "mode": mode, "enabled": enabled})

        if enabled and not self._was_enabled:
            self._write({"type": "enabled", "t": stamp, "mode": mode})
            self._quiet = False
            self._last_sample_mono = 0.0
        elif not enabled and self._was_enabled:
            self._write({"type": "disabled", "t": stamp, "mode": mode})
        self._was_enabled = enabled

        if not enabled:
            self._last_pose = pose
            return

        if self._paused:
            self._samples_dropped += 1
            return

        previous = self._last_pose
        jump = False
        moving = True
        if previous is not None:
            delta = pose.translation() - previous.translation()
            distance = delta.norm()
            heading_delta = abs((pose.rotation() - previous.rotation()).radians())
            jump = distance > 0.5
            moving = (
                distance > 0.005
                or heading_delta > 0.0017
                or abs(speeds.vx) > 0.02
                or abs(speeds.vy) > 0.02
                or abs(speeds.omega) > 0.02
            )

        inputs_key = json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
        inputs_changed = inputs_key != self._last_inputs_key

        if jump:
            self._write(
                {
                    "type": "pose_reset",
                    "t": stamp,
                    "pose": [_round(pose.X()), _round(pose.Y()), _round(pose.rotation().degrees(), 2)],
                }
            )

        write_sample = jump or moving or inputs_changed
        heartbeat = False
        if not write_sample:
            self._quiet = True
            if now_mono - self._last_sample_mono >= 1.0:
                write_sample = True
                heartbeat = True
        else:
            self._quiet = False

        if write_sample:
            record: dict[str, Any] = {
                "type": "sample",
                "t": stamp,
                "mode": mode,
                "alliance": alliance,
                "station": station,
                "pose": [_round(pose.X()), _round(pose.Y()), _round(pose.rotation().degrees(), 2)],
                "speeds": [_round(speeds.vx), _round(speeds.vy), _round(speeds.omega)],
                "gyro": [_round(gyro_yaw, 2), _round(gyro_rate, 2)],
                "modules": modules,
            }
            if vision is not None:
                vision_fresh = self._last_vision_t is None or vision[3] != self._last_vision_t
                if not heartbeat or vision_fresh:
                    record["vision"] = vision
                    self._last_vision_t = vision[3]
            if not heartbeat:
                record["inputs"] = inputs
                self._last_inputs_key = inputs_key
            else:
                record["heartbeat"] = True
            self._write(record)
            self._samples_written += 1
            self._last_sample_mono = now_mono

        self._last_pose = pose

    # ------------------------------------------------------------------
    # Disk budget / confirmed cleanup
    # ------------------------------------------------------------------

    def _publish_recording(self) -> None:
        if self._recording_pub is not None:
            self._recording_pub.set(self.recording)

    def _telemetry_bytes(self) -> int:
        pattern = "telemetry_*.jsonl"
        files = self._cleanup_root.glob(pattern) if self._env_dir is not None else self._cleanup_root.rglob(pattern)
        total = 0
        for entry in files:
            try:
                total += entry.stat().st_size
            except OSError:
                continue
        return total

    def _cleanup_candidates(self) -> list[Path]:
        now = time.time()
        candidates: list[Path] = []

        def consider(path: Path) -> None:
            if self._path is not None and path.resolve() == self._path.resolve():
                return
            try:
                if now - path.stat().st_mtime < 60.0:
                    return
            except OSError:
                return
            candidates.append(path)

        if self._env_dir is not None:
            for entry in self._cleanup_root.glob("telemetry_*.jsonl"):
                consider(entry)
        else:
            current_session = GetLogDirectory().resolve()
            for entry in self._cleanup_root.rglob("*"):
                if not entry.is_file():
                    continue
                try:
                    if entry.resolve().is_relative_to(current_session):
                        continue
                except (OSError, ValueError):
                    continue
                consider(entry)

        def mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        candidates.sort(key=mtime)
        return candidates

    def _run_cleanup(self, total: int, free: int) -> int:
        target_total = int(self._max_bytes * 0.8) if self._max_bytes > 0 else 0
        deleted = 0
        freed = 0
        for candidate in self._cleanup_candidates():
            if total <= target_total and free + freed >= self._min_free_bytes:
                break
            try:
                size = candidate.stat().st_size
                candidate.unlink()
            except OSError:
                continue
            deleted += 1
            freed += size
            total -= size
        return deleted

    def _check_space(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_space_check
        self._last_space_check = now
        rate = (self._bytes_since_check / elapsed) if elapsed > 0.5 else 0.0
        self._bytes_since_check = 0

        if self._confirm_sub is not None and not self._confirm_sub.get():
            self._confirm_consumed = False

        try:
            free = shutil.disk_usage(self._cleanup_root).free
        except OSError:
            return
        total = self._telemetry_bytes()
        projected_free = free - rate * 60.0
        needs_cleanup = (
            (self._max_bytes > 0 and total > self._max_bytes)
            or free < self._min_free_bytes
            or projected_free < self._min_free_bytes
        )
        if not needs_cleanup:
            return

        if not self._cleanup_requested:
            self._cleanup_requested = True
            self._paused = True
            if self._cleanup_pub is not None:
                self._cleanup_pub.set(True)
            self._publish_recording()
            self.logger.Telemetry(
                "cleanup_requested",
                True,
                totalBytes=total,
                freeBytes=free,
                projectedFreeBytes=round(projected_free),
            )
            self.logger.Warning(
                "Telemetry disk budget reached; recording paused pending cleanup confirmation",
                total_bytes=total,
                free_bytes=free,
            )
            return

        confirmed = bool(self._confirm_sub.get()) if self._confirm_sub is not None else False
        if confirmed and not self._confirm_consumed:
            self._confirm_consumed = True
            deleted = self._run_cleanup(total, free)
            self._cleanup_requested = False
            self._paused = False
            if self._cleanup_pub is not None:
                self._cleanup_pub.set(False)
            self._publish_recording()
            self.logger.Telemetry("cleanup_completed", deleted)
            self.logger.Info("Telemetry cleanup completed", deleted_files=deleted)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def _write(self, record: dict[str, Any]) -> None:
        if self._file is None:
            return
        line = json.dumps(record, separators=(",", ":"), default=str)
        self._file.write(line + "\n")
        self._bytes_since_check += len(line) + 1
