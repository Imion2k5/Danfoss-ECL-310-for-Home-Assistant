"""Tests for the write safety checks in ``safety.py``.

Every setpoint write is validated here before it reaches the controller: the
value must lie in the declared range, on the declared step and fit a signed
16-bit register, and the controller must report the application the entry was
set up for. When in doubt - a register that does not answer - nothing is
written.
"""

from __future__ import annotations

import math

import pytest

from custom_components.danfoss_ecl310 import safety

COMFORT = {"min": 10, "max": 30, "step": 0.5, "scale": 0.1}
SLOPE = {"min": 0.1, "max": 2.5, "step": 0.1, "scale": 0.1}
FROST = {"min": 2, "max": 10, "step": 1, "scale": 1}


@pytest.mark.parametrize(
    ("config", "value", "raw"),
    [
        (COMFORT, 10, 100),
        (COMFORT, 21.5, 215),
        (COMFORT, 30, 300),
        (SLOPE, 0.1, 1),
        (SLOPE, 1.1, 11),
        (SLOPE, 2.5, 25),
        (FROST, 2, 2),
        (FROST, 10, 10),
    ],
)
def test_valid_values_convert(config, value, raw) -> None:
    assert safety.setpoint_to_raw(value, config) == raw


@pytest.mark.parametrize(
    ("config", "value", "reason"),
    [
        (COMFORT, 9.5, "out_of_range"),
        (COMFORT, 90, "out_of_range"),
        (COMFORT, 21.3, "off_step"),
        (SLOPE, 0, "out_of_range"),
        (SLOPE, 2.6, "out_of_range"),
        (SLOPE, 1.15, "off_step"),
        (FROST, -10, "out_of_range"),
        (FROST, 1, "out_of_range"),
        (FROST, 5.5, "off_step"),
        (COMFORT, math.nan, "not_a_number"),
        (COMFORT, math.inf, "not_a_number"),
    ],
)
def test_invalid_values_are_refused(config, value, reason) -> None:
    with pytest.raises(safety.SetpointError) as err:
        safety.setpoint_to_raw(value, config)
    assert err.value.reason == reason
    assert (err.value.min, err.value.max, err.value.step) == (
        config["min"],
        config["max"],
        config["step"],
    )


def test_raw_value_must_fit_int16() -> None:
    config = {"min": 0, "max": 10000, "step": 1, "scale": 0.1}
    assert safety.setpoint_to_raw(3276, config) == 32760
    with pytest.raises(safety.SetpointError):
        safety.setpoint_to_raw(3277, config)


Identity = safety.ApplicationIdentity
Check = safety.ApplicationCheck


@pytest.mark.parametrize(
    ("expected", "reported", "result"),
    [
        ((247, 1), Identity(247, 1), Check.OK),
        ((330, 7), Identity(330, 7), Check.OK),
        ((247, 1), Identity(330, 7), Check.MISMATCH),
        ((247, 1), Identity(247, 2), Check.MISMATCH),
        # A register that did not answer blocks a write.
        ((247, 1), Identity(None, 1), Check.UNKNOWN),
        ((247, 1), Identity(247, None), Check.UNKNOWN),
        ((247, 1), Identity(None, None), Check.UNKNOWN),
        # A profile without expectations is not checked.
        ((None, None), Identity(None, None), Check.OK),
        ((None, None), Identity(330, 7), Check.OK),
    ],
)
def test_application_check(expected, reported, result) -> None:
    assert safety.check_application_for_write(*expected, reported) is result
