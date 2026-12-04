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

from .profile import resolve_profile
from .server import WebServer


def _format_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="python -m src.tools.sim",
        description="RobotPy simulation dashboard for the Beʳᵗ XV robot.",
    )

    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind address (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=5800,
        help="HTTP port (default: 5800)",
    )
    parser.add_argument(
        "--profile",
        default="",
        help="Initial robot profile (default: persisted profile)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the dashboard in a browser",
    )
    parser.add_argument(
        "--no-robot",
        action="store_true",
        help="Start the dashboard without the robot loop",
    )

    return parser


def _prepare_environment(profile: str, *, configure_wpilib: bool = True) -> None:
    main_path = str(Path().resolve())

    if main_path not in sys.path:
        sys.path.insert(0, main_path)

    # Make the selected profile available to the robot runtime
    os.environ["BERTXV_PROFILE"] = profile

    if configure_wpilib:
        import wpilib

        wpilib.getDeployDirectory = lambda: main_path + "/deploy"


def _open_browser(url: str) -> None:
    """Open the dashboard in the default browser."""
    time.sleep(0.8)

    with contextlib.suppress(Exception):
        webbrowser.open(url, new=2)


def main(argv: list[str] | None = None) -> int:
    print("")
    print("Beʳᵗ XV · Simulation Dashboard")
    print("─" * 34)
    print("")

    args = _format_parser().parse_args(argv)

    # Resolve and persist the selected robot profile.
    profile = resolve_profile(args.profile)

    # Configure the environment before initializing the robot runtime.
    _prepare_environment(
        profile,
        configure_wpilib=not args.no_robot,
    )

    # TODO: Get settings for the profile

    # TODO: Initialize/setup robot runtime
    robot_started = False

    if args.no_robot:
        print("Robot runtime disabled")
    else:
        print("Starting robot runtime:")
        print(f"    Using robot profile: {profile}")

        try:
            # TODO: Start the runtime engine
            robot_started = True

        except Exception as error:
            print(f"Failed to start runtime engine: {error}")

    dashboard = Path("src/tools/sim/dashboard/index.html").resolve()

    try:
        with WebServer(args.host, args.port, dashboard) as server:
            print("Dashboard server started:")
            print(f"    Dashboard URL: {server.get_url()}")

            if not args.no_browser:
                print("Opening dashboard in your browser...")

                Thread(
                    target=_open_browser,
                    args=(server.get_url(),),
                    name="Dashboard Browser",
                    daemon=True,
                ).start()

            else:
                print(f"    Automatic page opening disabled, open {server.get_url()} in your browser")

            print("")
            print("Simulation is running...")
            print("─" * 34)
            print("Press CTRL+C to stop the simulation")
            print("")

            try:
                server.wait()

            except KeyboardInterrupt:
                print("")
                print("Shutting down application:")

            finally:
                print("    Shutting down dashboard server...")

    finally:
        if robot_started:
            print("    Stopping robot runtime...")

            with contextlib.suppress(Exception):
                pass  # TODO: Stop robot

    return 0
