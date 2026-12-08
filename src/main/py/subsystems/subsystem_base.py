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

from typing import override

from commands2 import Subsystem
from utils import Logger
from wpiutil import SendableBuilder


class SubsystemBase(Subsystem):
    def __init__(self, logger: Logger, name: str | None = None) -> None:
        super().__init__()

        self.parent = logger
        self.name = (name or "").strip() or type(self).__name__
        self.logger = self.parent.Child(self.name)

        self.initialized = False
        self.enabled = True
        self._simulation_hint_logged = False
        self._stopping = False

        super().setName(self.name)

    def GetName(self) -> str:
        return self.name

    def SetName(self, name: str) -> None:
        self.setName(name)

    @override
    def getName(self) -> str:
        return self.name

    @override
    def setName(self, name: str) -> None:
        normalized = (name or "").strip() or type(self).__name__
        if normalized == self.name:
            return

        self.name = normalized
        self.logger = self.parent.Child(self.name)
        super().setName(self.name)

    def GetLogger(self) -> Logger:
        return self.logger

    def Initialize(self) -> None:
        """Default initialization hook.

        Subsystems without hardware or state do not need to override this.
        """

        self.logger.Debug("No custom initialization required")

    def Periodic(self) -> None:
        """Default periodic hook.

        Subsystems that only react to commands can safely leave this empty.
        """

    def SimulationPeriodic(self) -> None:
        """Default simulation hook.

        Subsystems that do not model hardware in simulation do not need to
        override this.  The message is emitted once instead of every loop so a
        forgotten override does not flood the log.
        """

        if not self._simulation_hint_logged:
            self._simulation_hint_logged = True
            self.logger.Debug("No custom SimulationPeriodic implementation")

    @override
    def periodic(self) -> None:
        if not self.initialized:
            self.logger.Debug("Initializing subsystem")
            try:
                self.Initialize()
            except Exception as e:
                self.logger.Except("Unhandled exception in Initialize", e)
                raise

            self.initialized = True

        if not self.enabled:
            return

        try:
            self.Periodic()
        except Exception as e:
            self.logger.Except("Unhandled exception in Periodic", e)
            raise

    @override
    def simulationPeriodic(self) -> None:
        if not self.enabled:
            return

        try:
            self.SimulationPeriodic()
        except Exception as e:
            self.logger.Except("Unhandled exception in SimulationPeriodic", e)
            raise

    @override
    def initSendable(self, builder: SendableBuilder) -> None:
        super().initSendable(builder)
        builder.addStringProperty("Name", self.GetName, lambda _: None)
        builder.addBooleanProperty("Initialized", self.IsInitialized, lambda _: None)
        builder.addBooleanProperty("Enabled", self.IsEnabled, lambda _: None)

    def IsInitialized(self) -> bool:
        return self.initialized

    def IsEnabled(self) -> bool:
        return self.enabled

    def SetEnabled(self, enabled: bool) -> None:
        if enabled == self.enabled:
            return

        self.enabled = enabled
        if enabled:
            self.logger.Info("Subsystem enabled")
            self.OnEnable()
        else:
            self.OnDisable()
            self.Stop()
            self.logger.Info("Subsystem disabled")

    def OnEnable(self) -> None:
        """Default enable hook.

        Subsystems that need to spin up actuators or reset controllers can
        override this.  The base implementation deliberately does nothing.
        """

        self.logger.Debug("No custom OnEnable implementation")

    def OnDisable(self) -> None:
        """Default disable hook.

        The lifecycle wrapper calls :meth:`Stop` after this hook, so the safe
        default is to leave the actual stopping to it.
        """

        self.logger.Debug("No custom OnDisable implementation")

    def Stop(self) -> None:
        """Safety net that stops any owned object exposing ``Stop``.

        Subsystems normally override this to stop their own mechanisms.  When
        they do not, walking the instance attributes ensures motors and child
        subsystems are not left running after the robot is disabled.
        """

        if self._stopping:
            return

        self._stopping = True
        try:
            for value in tuple(vars(self).values()):
                if value is self or isinstance(value, type):
                    continue

                stop = getattr(value, "Stop", None)
                if not callable(stop):
                    continue

                try:
                    stop()
                except Exception as error:
                    self.logger.Except("Failed to stop owned object", error, object=type(value).__name__)
        finally:
            self._stopping = False
