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

import contextlib
import os
import sys
import time
import webbrowser
from argparse import ArgumentParser
from pathlib import Path
from threading import Thread


def format_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="python -m src.tools.sim",
        description="RobotPy simulation dashboard for the Bert XV robot.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5800, help="HTTP port (default: 5800)")
    parser.add_argument("--profile", default="", help="Initial robot profile (default: persisted profile)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the dashboard in a browser")
    parser.add_argument("--no-robot", action="store_true", help="Start the dashboard without the robot loop")
    return parser


def prepare_environment(profile: str) -> None:
    import wpilib

    main_path = str(Path().resolve())
    wpilib.getDeployDirectory = lambda: main_path + "/deploy"

    if main_path not in sys.path:
        sys.path.insert(0, main_path)
    if profile:
        os.environ["BERTXV_PROFILE"] = profile


def open_browser(url: str) -> None:
    time.sleep(0.8)
    with contextlib.suppress(Exception):
        webbrowser.open(url, new=2)


def main(argv: list[str] | None = None) -> int:
    args = format_parser().parse_args(argv)
    prepare_environment(args.profile.strip())

    # TODO: Get settings for the profile

    # TODO: Initialize/setup robot runtime

    if not args.no_robot:
        try:
            pass  # TODO: Start the runtime engine
        except Exception as error:
            raise error  # TODO: Add message to robot's internal logger system

    url = f"http://{args.host}:{args.port}/"
    # TODO: Start up web server for dashboard

    if not args.no_browser:
        Thread(target=open_browser, args=(url,), daemon=True).start()

    try:
        pass  # TODO: Keep app running (stalled) until a shutdown is requested
    except KeyboardInterrupt:
        raise  # TODO: Add message to robots internal logger system
    finally:
        with contextlib.suppress(Exception):
            pass  # TODO: Shut down web server
        with contextlib.suppress(Exception):
            pass  # TODO: Stop robot

    return 0
