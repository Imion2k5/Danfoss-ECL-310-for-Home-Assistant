"""Safety checks applied before anything is written to the controller.

A write changes how a real heating system behaves, so it passes three gates
before it reaches the wire:

1. The value must lie within the range and on the step the entity declares, and
   the raw register value must fit a signed 16-bit word. Home Assistant checks
   the range of a ``number.set_value`` call as well, but the integration must not
   depend on that alone.
2. The controller must report the application key and subtype the entry was set
   up for. Writing to a controller running another application would hit
   registers that mean something else there.
3. After the write, the register is read back; a value the controller did not
   take over is reported instead of being shown as accepted.

This module knows nothing about Home Assistant or Modbus, so the rules can be
tested on their own.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
import math
from typing import Any, Final

#: Range of a signed 16-bit register.
INT16_MIN: Final = -0x8000
INT16_MAX: Final = 0x7FFF

#: Tolerance when checking that a value sits on the declared step. Values come in
#: as floats (``0.1`` steps), so an exact modulo would reject valid input.
_STEP_TOLERANCE: Final = 1e-6


class SetpointError(ValueError):
    """A value that must not be written."""

    def __init__(self, reason: str, config: Mapping[str, Any]) -> None:
        """Remember why the value was refused and the declared limits."""
        super().__init__(reason)
        self.reason = reason
        self.min = config["min"]
        self.max = config["max"]
        self.step = config["step"]


def setpoint_to_raw(value: float, config: Mapping[str, Any]) -> int:
    """Validate a setpoint and convert it to the raw register value.

    Raises :class:`SetpointError` when the value is not a finite number, lies
    outside ``min``...``max``, is not a multiple of ``step`` counted from
    ``min``, or does not fit a signed 16-bit register once scaled.
    """
    minimum = float(config["min"])
    maximum = float(config["max"])
    step = float(config["step"])
    scale = float(config.get("scale", 1))

    if not math.isfinite(value):
        raise SetpointError("not_a_number", config)
    if value < minimum - _STEP_TOLERANCE or value > maximum + _STEP_TOLERANCE:
        raise SetpointError("out_of_range", config)

    steps = (value - minimum) / step
    if abs(steps - round(steps)) > _STEP_TOLERANCE * max(1.0, abs(steps)):
        raise SetpointError("off_step", config)

    raw = round(value / scale)
    if not INT16_MIN <= raw <= INT16_MAX:
        raise SetpointError("out_of_range", config)
    return raw


class ApplicationCheck(StrEnum):
    """Outcome of comparing the controller's application with the entry's."""

    OK = "ok"
    #: The controller reports a different application key or subtype.
    MISMATCH = "mismatch"
    #: A register the check needs did not answer, so nothing is known.
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ApplicationIdentity:
    """Application key and subtype as reported by the controller."""

    app_key: int | None
    subtype: int | None


def check_application_for_write(
    expected_key: int | None,
    expected_subtype: int | None,
    reported: ApplicationIdentity,
) -> ApplicationCheck:
    """Decide whether a write may go to a controller reporting ``reported``.

    Unlike the setup, which lets an unanswered register pass, a write is refused
    unless every expected value was reported and matches: when in doubt, nothing
    is written. A profile that declares no expected value at all is not checked.
    """
    for expected, actual in (
        (expected_key, reported.app_key),
        (expected_subtype, reported.subtype),
    ):
        if expected is None:
            continue
        if actual is None:
            return ApplicationCheck.UNKNOWN
        if actual != expected:
            return ApplicationCheck.MISMATCH
    return ApplicationCheck.OK
