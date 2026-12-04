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

from pathlib import Path
from tempfile import NamedTemporaryFile

from platformdirs import user_config_path

CONFIG_DIR = user_config_path("Bert", appauthor=False)
PROFILE_FILE = CONFIG_DIR / "simulation" / "profile"


def load_profile() -> str:
    try:
        profile = PROFILE_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "default"
    return profile or "default"


def save_profile(profile: str) -> None:
    PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=PROFILE_FILE.parent,
            prefix=".profile-",
            suffix=".tmp",
            delete=True,
        ) as file:
            tmp = Path(file.name)
            file.write(profile + "\n")
        tmp.replace(PROFILE_FILE)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def resolve_profile(profile: str) -> str:
    profile = profile.strip()
    if profile:
        save_profile(profile)
        return profile
    return load_profile()
