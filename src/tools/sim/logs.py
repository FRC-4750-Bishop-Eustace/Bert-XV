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

"""Collect every project log record into a bounded, searchable buffer.

The robot's :class:`utils.Logger` fans out every record to the global listener
set before applying its own console threshold.  Registering one listener here
therefore captures records from every logger in the project, including child
loggers created by subsystems, without changing the robot code.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections import Counter, deque
from pathlib import Path
from typing import Any

from utils.logger import AddLogListener, LogLevel, RemoveLogListener

LEVEL_NAMES = ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL")
LEVEL_INDEX = {name: index for index, name in enumerate(LEVEL_NAMES)}
LEVEL_COLORS = {
    "TRACE": "\033[36;1m",
    "DEBUG": "\033[34;1m",
    "INFO": "\033[32;1m",
    "WARNING": "\033[33;1m",
    "ERROR": "\033[31;1m",
    "FATAL": "\033[35;1m",
}
ANSI_RESET = "\033[0m"


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, Path):
        return str(value)
    return str(value)


class LogStore:
    """Thread-safe ring buffer for project log records."""

    def __init__(self, capacity: int = 50_000, threshold: str = "INFO") -> None:
        self.capacity = max(1_000, int(capacity))
        self._records: deque[dict[str, Any]] = deque(maxlen=self.capacity)
        self._lock = threading.RLock()
        self._seq = 0
        self._cleared_at = 0
        self._dropped = 0
        self._threshold = threshold if threshold in LEVEL_INDEX else "INFO"
        self._level_counts: Counter[str] = Counter()
        self._source_counts: Counter[str] = Counter()
        self._total = 0
        self._closed = False

        AddLogListener(self._on_record)

    # ------------------------------------------------------------------
    # Listener plumbing
    # ------------------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        RemoveLogListener(self._on_record)

    def _on_record(self, record: dict[str, Any]) -> None:
        # Dashboard logging must never break robot logging.
        with contextlib.suppress(Exception):
            self._append(record)

    def _append(self, record: dict[str, Any]) -> None:
        level = str(record.get("level", "INFO")).upper()
        if level not in LEVEL_INDEX:
            level = "INFO"

        entry: dict[str, Any] = {
            "seq": 0,
            "timestamp": str(record.get("timestamp", "")),
            "uptime": float(record.get("uptime", 0.0)),
            "level": level,
            "tag": str(record.get("tag", "")),
            "message": str(record.get("message", "")),
        }

        fields = record.get("fields")
        if isinstance(fields, dict) and fields:
            entry["fields"] = _json_safe(fields)

        traceback_text = record.get("traceback")
        if traceback_text:
            entry["traceback"] = str(traceback_text)

        with self._lock:
            if self._closed:
                return
            self._seq += 1
            entry["seq"] = self._seq
            if len(self._records) == self.capacity:
                self._dropped += 1
            self._records.append(entry)
            self._level_counts[level] += 1
            self._source_counts[entry["tag"]] += 1
            self._total += 1

    # ------------------------------------------------------------------
    # Threshold and statistics
    # ------------------------------------------------------------------

    @property
    def threshold(self) -> str:
        with self._lock:
            return self._threshold

    def set_threshold(self, threshold: str) -> None:
        normalized = str(threshold).strip().upper()
        if normalized not in LEVEL_INDEX:
            raise ValueError(f"Unknown log level '{threshold}'")
        with self._lock:
            self._threshold = normalized

    @property
    def sequence(self) -> int:
        with self._lock:
            return self._seq

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sequence": self._seq,
                "total": self._total,
                "buffered": len(self._records),
                "dropped": self._dropped,
                "threshold": self._threshold,
                "levels": dict(self._level_counts),
                "sources": dict(self._source_counts.most_common(64)),
                "capacity": self.capacity,
            }

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def _matches(self, entry: dict[str, Any], threshold: str, search: str, tags: set[str] | None) -> bool:
        if LEVEL_INDEX.get(str(entry.get("level")), 0) < LEVEL_INDEX[threshold]:
            return False
        if tags is not None and entry.get("tag") not in tags:
            return False
        if search:
            needle = search.casefold()
            haystack = f"{entry.get('tag', '')} {entry.get('message', '')} {entry.get('level', '')}"
            fields = entry.get("fields")
            if isinstance(fields, dict):
                haystack += " " + " ".join(f"{key}={value}" for key, value in fields.items())
            traceback_text = entry.get("traceback")
            if traceback_text:
                haystack += " " + str(traceback_text)
            if needle not in haystack.casefold():
                return False
        return True

    def records_since(
        self,
        sequence: int,
        *,
        threshold: str | None = None,
        search: str = "",
        tags: list[str] | None = None,
        limit: int = 4_000,
    ) -> dict[str, Any]:
        with self._lock:
            threshold_name = (threshold or self._threshold).upper()
            if threshold_name not in LEVEL_INDEX:
                threshold_name = "INFO"
            tag_set = set(tags) if tags else None
            first = self._records[0]["seq"] if self._records else self._seq + 1
            lost = max(0, first - max(0, int(sequence)) - 1)
            selected: list[dict[str, Any]] = []
            for entry in self._records:
                if entry["seq"] <= sequence:
                    continue
                if self._matches(entry, threshold_name, search, tag_set):
                    selected.append(entry)
                    if len(selected) >= limit:
                        break

            # When the caller's limit cut the batch short, only acknowledge the
            # records actually delivered so the next request resumes the gap
            # instead of silently skipping it.
            delivered = self._seq if len(selected) < limit else selected[-1]["seq"]

            return {
                "records": selected,
                "sequence": delivered,
                "first": first,
                "lost": lost,
                "dropped": self._dropped,
            }

    def latest(self, limit: int = 1_500, *, threshold: str | None = None) -> dict[str, Any]:
        with self._lock:
            threshold_name = (threshold or self._threshold).upper()
            if threshold_name not in LEVEL_INDEX:
                threshold_name = "INFO"
            selected = [
                entry
                for entry in self._records
                if LEVEL_INDEX.get(str(entry.get("level")), 0) >= LEVEL_INDEX[threshold_name]
            ][-max(1, int(limit)) :]
            return {
                "records": selected,
                "sequence": self._seq,
                "clearedAt": self._cleared_at,
                "dropped": self._dropped,
            }

    def clear(self) -> int:
        with self._lock:
            self._records.clear()
            self._cleared_at = self._seq
            self._dropped = 0
            return self._seq

    def export_text(self, records: list[dict[str, Any]]) -> bytes:
        lines: list[str] = []
        for entry in records:
            level = str(entry.get("level", "INFO"))
            prefix = f"[{entry.get('timestamp', '')}][{float(entry.get('uptime', 0.0)):09.3f}]"
            prefix += f"[{entry.get('tag', '')}][{level}]:"
            prefix = LEVEL_COLORS.get(level, "") + prefix + ANSI_RESET
            line = f"{prefix} {entry.get('message', '')}"
            fields = entry.get("fields")
            if isinstance(fields, dict) and fields:
                line += " " + " ".join(f"{key}={value!r}" for key, value in fields.items())
            lines.append(line)
            traceback_text = entry.get("traceback")
            if traceback_text:
                lines.append(str(traceback_text).rstrip("\n"))

        return ("\n".join(lines) + "\n").encode("utf-8", errors="replace")

    def export_json(self, records: list[dict[str, Any]]) -> bytes:
        return (json.dumps(records, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


__all__ = [
    "LEVEL_COLORS",
    "LEVEL_INDEX",
    "LEVEL_NAMES",
    "LogLevel",
    "LogStore",
]
