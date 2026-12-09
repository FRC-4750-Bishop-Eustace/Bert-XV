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

"""Telemetry session loading and playback for the simulation dashboard.

Sessions are the JSONL files written by the robot's ``TelemetryRecorder``
(retrievable from the roboRIO over SCP/SSH), with a best-effort ``.wpilog``
pose extractor for logs produced by stock WPILib DataLog recording.

The engine owns the playback clock.  ``advance`` is called from the runtime
driver loop; the resulting snapshot block is merged into the normal runtime
snapshot so the field views render the recorded ("ghost") pose exactly like
a live pose.  When re-simulation is active the runtime additionally feeds
the recorded controller inputs back into the real robot code, so the live
simulated robot and the ghost can be compared directly.
"""

from __future__ import annotations

import bisect
import json
import math
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

__all__ = [
    "ReplayEngine",
    "ReplayFrame",
    "ReplaySession",
    "load_session",
]

_POSE_STRUCT = struct.Struct("<ddd")


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _angle_lerp(a: float, b: float, fraction: float) -> float:
    delta = (b - a + 180.0) % 360.0 - 180.0
    return a + delta * fraction


@dataclass(slots=True)
class ReplayFrame:
    """One recorded sample (``t`` is seconds relative to the session start)."""

    t: float
    x: float
    y: float
    heading: float  # degrees
    vx: float = 0.0
    vy: float = 0.0
    omega: float = 0.0
    mode: str = "disabled"
    enabled: bool = False
    alliance: str = ""
    station: int = 0
    inputs: dict[str, Any] = field(default_factory=dict)
    vision: list[float] | None = None
    heartbeat: bool = False


@dataclass(slots=True)
class ReplaySession:
    path: Path
    meta: dict[str, Any] = field(default_factory=dict)
    frames: list[ReplayFrame] = field(default_factory=list)
    markers: list[dict[str, Any]] = field(default_factory=list)
    errors: int = 0
    times: list[float] = field(default_factory=list)

    @property
    def duration(self) -> float:
        if not self.frames:
            return 0.0
        return max(0.0, self.frames[-1].t - self.frames[0].t)

    @property
    def t0(self) -> float:
        return self.frames[0].t if self.frames else 0.0

    def frame_at(self, t: float, *, inputs: bool = True) -> dict[str, Any]:
        """Interpolated pose/speeds at relative time ``t`` plus nearest inputs."""

        if not self.frames:
            return {}
        times = self.times or [f.t for f in self.frames]
        index = bisect.bisect_right(times, t)
        upper = self.frames[min(index, len(self.frames) - 1)]
        lower = self.frames[max(0, index - 1)]
        if lower is upper or upper.t <= lower.t:
            chosen = lower
            fraction = 0.0
        else:
            chosen = lower
            fraction = (t - lower.t) / (upper.t - lower.t)
        fraction = min(1.0, max(0.0, fraction))

        def lerp(a: float, b: float) -> float:
            return a + (b - a) * fraction

        frame_inputs: dict[str, Any] = {}
        if inputs:
            # Heartbeat samples omit inputs; walk back to the last full sample.
            cursor = index - 1
            while cursor >= 0:
                if self.frames[cursor].inputs:
                    frame_inputs = self.frames[cursor].inputs
                    break
                cursor -= 1

        return {
            "pose": {
                "x": lerp(lower.x, upper.x),
                "y": lerp(lower.y, upper.y),
                "heading": _angle_lerp(lower.heading, upper.heading, fraction),
            },
            "speed": {
                "vx": lerp(lower.vx, upper.vx),
                "vy": lerp(lower.vy, upper.vy),
                "omega": lerp(lower.omega, upper.omega),
            },
            "mode": chosen.mode,
            "enabled": chosen.enabled,
            "alliance": chosen.alliance,
            "station": chosen.station,
            "inputs": frame_inputs,
            "vision": chosen.vision,
            "heartbeat": chosen.heartbeat,
        }


def _finalize(session: ReplaySession) -> ReplaySession:
    session.frames.sort(key=lambda frame: frame.t)
    session.times = [frame.t for frame in session.frames]
    return session


def load_session(path: Path) -> ReplaySession:
    """Load a telemetry JSONL session (or best-effort ``.wpilog`` poses)."""

    suffix = path.suffix.lower()
    if suffix == ".wpilog":
        return _load_wpilog(path)
    return _load_jsonl(path)


def _load_jsonl(path: Path) -> ReplaySession:
    session = ReplaySession(path=path)
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                session.errors += 1
                continue
            if not isinstance(record, dict):
                session.errors += 1
                continue

            kind = str(record.get("type", ""))
            stamp = _finite(record.get("t"))
            if kind == "session_start":
                session.meta = record
                continue
            if kind == "sample":
                raw_pose = record.get("pose")
                pose = raw_pose if isinstance(raw_pose, list) else [0.0, 0.0, 0.0]
                raw_speeds = record.get("speeds")
                speeds = raw_speeds if isinstance(raw_speeds, list) else [0.0, 0.0, 0.0]
                frame = ReplayFrame(
                    t=stamp,
                    x=_finite(pose[0]) if len(pose) > 0 else 0.0,
                    y=_finite(pose[1]) if len(pose) > 1 else 0.0,
                    heading=_finite(pose[2]) if len(pose) > 2 else 0.0,
                    vx=_finite(speeds[0]) if len(speeds) > 0 else 0.0,
                    vy=_finite(speeds[1]) if len(speeds) > 1 else 0.0,
                    omega=_finite(speeds[2]) if len(speeds) > 2 else 0.0,
                    mode=str(record.get("mode", "disabled")),
                    enabled=True,
                    alliance=str(record.get("alliance", "")),
                    station=int(_finite(record.get("station"))),
                    inputs=cast(dict[str, Any], record.get("inputs")) if isinstance(record.get("inputs"), dict) else {},
                    vision=record.get("vision") if isinstance(record.get("vision"), list) else None,
                    heartbeat=bool(record.get("heartbeat", False)),
                )
                session.frames.append(frame)
                continue
            if kind in {"pose_reset", "mode", "enabled", "disabled"}:
                session.markers.append({"t": stamp, "type": kind, **record})
                continue
            if kind == "session_end":
                session.meta.setdefault("session_end", record)

    if session.frames:
        # Timeline origin is the first recorded sample, so seek(0) always
        # lands on a real frame (session_start may precede it by seconds).
        origin = session.frames[0].t
        for frame in session.frames:
            frame.t -= origin
        for marker in session.markers:
            marker["t"] = max(0.0, _finite(marker.get("t")) - origin)

    if not session.frames:
        raise ValueError(f"No pose samples found in {path.name}")
    return _finalize(session)


def _load_wpilog(path: Path) -> ReplaySession:
    """Best-effort pose extraction from a stock WPILib ``.wpilog`` file."""

    try:
        from wpilog import DataLogReader  # type: ignore[import-not-found]
    except Exception as error:  # pragma: no cover - optional dependency path
        raise ValueError(f"wpilog reader unavailable: {error}") from error

    session = ReplaySession(path=path, meta={"type": "wpilog", "format": "wpilog"})
    entries: dict[int, tuple[str, str]] = {}
    reader = DataLogReader(str(path))
    if not reader.is_valid():
        raise ValueError(f"Invalid data log: {path.name}")

    for record in reader:
        try:
            if record.is_start():
                data = record.get_start_data()
                entries[data.entry] = (data.name, data.type)
                continue
            if record.is_control():
                continue
            name, entry_type = entries.get(record.get_entry(), ("", ""))
            stamp = record.get_timestamp() / 1e9
            pose: tuple[float, float, float] | None = None
            if entry_type.startswith("struct:") and "pose2d" in entry_type.lower():
                raw = record.get_raw()
                if len(raw) >= _POSE_STRUCT.size:
                    x_value, y_value, radians = _POSE_STRUCT.unpack(raw[: _POSE_STRUCT.size])
                    pose = (x_value, y_value, math.degrees(radians))
            elif entry_type == "double[]" and "pose" in name.lower():
                values = record.get_double_array()
                if len(values) >= 3:
                    pose = (values[0], values[1], values[2])
            if pose is not None:
                frame = ReplayFrame(t=stamp, x=pose[0], y=pose[1], heading=pose[2], enabled=True, mode="teleop")
                session.frames.append(frame)
        except Exception:
            session.errors += 1
            continue

    if not session.frames:
        raise ValueError(f"No Pose2d entries found in {path.name}")
    origin = session.frames[0].t
    for frame in session.frames:
        frame.t -= origin
    return _finalize(session)


class ReplayEngine:
    """Owns the loaded session and the playback clock (driver-thread advanced)."""

    def __init__(self, directory: Path, logger: Any) -> None:
        self.directory = Path(directory)
        self.logger = logger.Child("replay") if hasattr(logger, "Child") else logger
        self._lock = threading.RLock()
        self._session: ReplaySession | None = None
        self._playing = False
        self._rate = 1.0
        self._t = 0.0
        self._files_cache: list[dict[str, Any]] = []
        self._files_at = 0.0

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def files(self) -> list[dict[str, Any]]:
        with self._lock:
            now = time.monotonic()
            if self._files_cache and now - self._files_at < 2.0:
                return list(self._files_cache)
            found: list[dict[str, Any]] = []
            try:
                paths = sorted(
                    [*self.directory.glob("telemetry_*.jsonl"), *self.directory.glob("*.wpilog")],
                    key=lambda entry: entry.stat().st_mtime if entry.exists() else 0.0,
                    reverse=True,
                )
            except OSError:
                paths = []
            for path in paths:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                found.append({"name": path.name, "size": stat.st_size, "mtime": stat.st_mtime})
            self._files_cache = found
            self._files_at = now
            return list(found)

    def _resolve(self, name_or_path: str) -> Path:
        candidate = Path(name_or_path)
        path = candidate if candidate.is_absolute() else self.directory / candidate
        if path.suffix.lower() not in {".jsonl", ".wpilog", ".json"}:
            raise ValueError("Replay sessions must be .jsonl telemetry or .wpilog files")
        if not path.is_file():
            raise ValueError(f"Telemetry session not found: {path.name}")
        return path

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    @property
    def active(self) -> bool:
        with self._lock:
            return self._session is not None

    @property
    def t(self) -> float:
        with self._lock:
            return self._t

    @property
    def duration(self) -> float:
        with self._lock:
            return self._session.duration if self._session else 0.0

    def load(self, name_or_path: str) -> dict[str, Any]:
        path = self._resolve(name_or_path)
        session = load_session(path)
        with self._lock:
            self._session = session
            self._t = 0.0
            self._playing = False
            self._rate = 1.0
            self._files_at = 0.0
        self.logger.Info(
            "Replay session loaded",
            file=path.name,
            duration=round(session.duration, 2),
            samples=len(session.frames),
            errors=session.errors,
        )
        return self.snapshot()

    def unload(self) -> None:
        with self._lock:
            self._session = None
            self._playing = False
            self._t = 0.0

    def set_playing(self, playing: bool) -> None:
        with self._lock:
            if self._session is None:
                return
            if playing and self._t >= self._session.duration:
                self._t = 0.0
            self._playing = bool(playing)

    def seek(self, t: float) -> None:
        with self._lock:
            if self._session is None:
                return
            self._t = min(max(0.0, _finite(t)), self._session.duration)

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self._rate = min(8.0, max(0.05, _finite(rate, 1.0)))

    def advance(self, dt: float) -> None:
        with self._lock:
            if self._session is None or not self._playing:
                return
            self._t += max(0.0, _finite(dt)) * self._rate
            if self._t >= self._session.duration:
                self._t = self._session.duration
                self._playing = False

    # ------------------------------------------------------------------
    # Frame access
    # ------------------------------------------------------------------

    def frame_at(self, t: float | None = None) -> dict[str, Any]:
        with self._lock:
            session = self._session
            current = self._t if t is None else t
        if session is None:
            return {}
        return session.frame_at(current)

    def start_pose(self) -> tuple[float, float, float] | None:
        with self._lock:
            session = self._session
        if session is None or not session.frames:
            return None
        first = session.frames[0]
        return (first.x, first.y, first.heading)

    def controller_ports(self) -> dict[str, int]:
        with self._lock:
            session = self._session
        if session is None:
            return {}
        controllers = session.meta.get("controllers")
        if not isinstance(controllers, dict):
            return {}
        result: dict[str, int] = {}
        for name, port in controllers.items():
            try:
                result[str(name)] = int(port)
            except (TypeError, ValueError):
                continue
        return result

    # ------------------------------------------------------------------
    # Snapshot contract (merged into RobotRuntime.snapshot)
    # ------------------------------------------------------------------

    def snapshot(self, *, resim: bool = False, live_pose: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            session = self._session
            playing = self._playing
            rate = self._rate
            current = self._t
            files = self.files()
        if session is None:
            return {
                "active": False,
                "playing": False,
                "rate": rate,
                "t": 0.0,
                "duration": 0.0,
                "resim": False,
                "files": files,
                "pose": None,
            }

        frame = session.frame_at(current)
        pose = frame.get("pose")
        error: float | None = None
        if resim and live_pose and pose:
            error = math.hypot(
                _finite(live_pose.get("x")) - _finite(pose.get("x")),
                _finite(live_pose.get("y")) - _finite(pose.get("y")),
            )

        meta = session.meta
        return {
            "active": True,
            "name": session.path.name,
            "playing": playing,
            "rate": rate,
            "t": current,
            "duration": session.duration,
            "pose": pose,
            "speed": frame.get("speed"),
            "mode": frame.get("mode", ""),
            "enabled": bool(frame.get("enabled", False)),
            "alliance": str(meta.get("alliance") or frame.get("alliance") or ""),
            "station": int(_finite(meta.get("station", frame.get("station", 0)))),
            "profile": str(meta.get("profile", "")),
            "samples": len(session.frames),
            "errors": session.errors,
            "markers": [{"t": round(_finite(m.get("t")), 3), "type": str(m.get("type", ""))} for m in session.markers],
            "resim": bool(resim),
            "error": error,
            "files": files,
        }
