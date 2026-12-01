"""Consistency checks of the declarative register maps.

The entities are described as data in ``const.py`` and ``applications.py``. A
typo there - a duplicated key, a range that does not fit a register, a
translation key without translations - would not fail anywhere else until it
reaches a user's heating controller, so these rules are checked for every
application profile.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from custom_components.danfoss_ecl310.applications import APPLICATIONS, Application
from custom_components.danfoss_ecl310.const import (
    APP_KEY_REGISTER,
    APP_SUBTYPE_REGISTER,
    GROUP_NAMES,
    INTERVAL_ENTITIES,
    RISK_CRITICAL,
    RISK_NORMAL,
    device_group_for_sensor,
)
from custom_components.danfoss_ecl310.safety import INT16_MAX, INT16_MIN

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "danfoss_ecl310"
PROFILES = list(APPLICATIONS.values())


def _ids(profile: Application) -> str:
    return profile.key


def _sensors(profile: Application) -> list[dict[str, Any]]:
    return [config for _, configs, _ in profile.sensor_groups for config in configs]


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_sensor_keys_are_unique(profile: Application) -> None:
    """The key is part of the unique id and the coordinator's data key."""
    keys = [config["key"] for config in _sensors(profile)]
    keys += [config["key"] for config in profile.numbers]
    assert len(keys) == len(set(keys)), sorted(k for k in keys if keys.count(k) > 1)


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_sensor_configs_are_well_formed(profile: Application) -> None:
    for config in _sensors(profile):
        assert config.get("type", "holding") in ("input", "holding"), config["key"]
        assert 0 <= config["addr"] <= 0xFFFF, config["key"]
        assert config.get("count", 1) in (1, 2), config["key"]
        assert device_group_for_sensor(config) in GROUP_NAMES, config["key"]


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_numbers_are_writable_safely(profile: Application) -> None:
    """Every writable setpoint declares a sane range, step and risk level.

    The extremes of the range must fit a signed 16-bit register once scaled,
    and both ends must lie on the step, so the slider can reach them.
    """
    addresses = [config["address"] for config in profile.numbers]
    assert len(addresses) == len(set(addresses)), "one register, one setpoint"

    for config in profile.numbers:
        name = config["key"]
        assert config["min"] < config["max"], name
        assert config["step"] > 0, name
        assert config.get("risk") in (RISK_NORMAL, RISK_CRITICAL), name
        span = (config["max"] - config["min"]) / config["step"]
        assert abs(span - round(span)) < 1e-6, f"{name}: max is not on the step"
        for bound in (config["min"], config["max"]):
            raw = round(bound / config.get("scale", 1))
            assert INT16_MIN <= raw <= INT16_MAX, name
        assert config["address"] not in (APP_KEY_REGISTER, APP_SUBTYPE_REGISTER), name
        assert config.get("device_group", "controls") in GROUP_NAMES, name


def test_a247_1_ranges() -> None:
    """The ranges agreed for A247.1; widening one has to be a deliberate change."""
    ranges = {
        config["key"]: (config["min"], config["max"], config["risk"])
        for config in APPLICATIONS["a247_1"].numbers
    }
    assert ranges == {
        "conf_target_comfort": (10, 30, RISK_NORMAL),
        "conf_target_setback": (10, 30, RISK_NORMAL),
        "heat_curve_slope": (0.1, 2.5, RISK_CRITICAL),
        "heat_curve_m30": (10, 90, RISK_CRITICAL),
        "heat_curve_m15": (10, 90, RISK_CRITICAL),
        "heat_curve_m05": (10, 90, RISK_CRITICAL),
        "heat_curve_00": (10, 90, RISK_CRITICAL),
        "heat_curve_p05": (10, 90, RISK_CRITICAL),
        "heat_curve_p15": (10, 90, RISK_CRITICAL),
        "conf_pump_frost": (2, 10, RISK_CRITICAL),
        "conf_pump_start": (5, 40, RISK_CRITICAL),
        "conf_pump_circ_frost": (2, 10, RISK_CRITICAL),
    }


def test_p330_7_only_room_setpoints_are_writable() -> None:
    numbers = APPLICATIONS["p330_7"].numbers
    assert sorted(config["address"] for config in numbers) == [11179, 11180, 12179, 12180]
    assert all((config["min"], config["max"]) == (5, 40) for config in numbers)


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_every_profile_declares_its_identity(profile: Application) -> None:
    """Writes are refused unless the controller reports this key and subtype."""
    assert profile.expected_app_key is not None
    assert profile.expected_subtype is not None


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_movement_sensors_use_polled_status_keys(profile: Application) -> None:
    status_keys = {config["key"] for config in profile.sensors_status}
    for _, opening, closing, group in profile.movement_sensors:
        assert {opening, closing} <= status_keys
        assert group in GROUP_NAMES


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_profile_has_the_three_groups(profile: Application) -> None:
    """The setup relies on a status, a temperature and a settings coordinator."""
    assert [name for name, _, _ in profile.sensor_groups] == [
        "status",
        "temperature",
        "settings",
    ]
    assert {config["coordinator"] for config in INTERVAL_ENTITIES} <= {
        "status",
        "temperature",
        "settings",
    }


# --- translations ----------------------------------------------------------------


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _flatten(tree: dict[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in tree.items():
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


STRINGS = _flatten(_load(COMPONENT / "strings.json"))
LANGUAGES = sorted(p.stem for p in (COMPONENT / "translations").glob("*.json"))


@pytest.mark.parametrize("language", LANGUAGES)
def test_translation_is_complete(language: str) -> None:
    """Every language has every text, with the same placeholders."""
    translated = _flatten(_load(COMPONENT / "translations" / f"{language}.json"))
    assert sorted(translated) == sorted(STRINGS)
    for key, text in STRINGS.items():
        assert set(re.findall(r"{(\w+)}", translated[key])) == set(
            re.findall(r"{(\w+)}", text)
        ), f"{language}: {key}"


def test_english_translation_matches_strings() -> None:
    assert _flatten(_load(COMPONENT / "translations" / "en.json")) == STRINGS


@pytest.mark.parametrize("profile", PROFILES, ids=_ids)
def test_sensor_translation_keys_exist(profile: Application) -> None:
    for config in _sensors(profile):
        if (trans_key := config.get("trans_key")) is not None:
            assert any(k.startswith(f"entity.sensor.{trans_key}.state.") for k in STRINGS)


def test_raised_errors_have_translations() -> None:
    """Every ``translation_key=`` in the code has a message or a form error."""
    source = "\n".join(p.read_text(encoding="utf-8") for p in COMPONENT.glob("*.py"))
    for key in set(re.findall(r'translation_key="(\w+)"', source)):
        assert f"exceptions.{key}.message" in STRINGS, key
    for key in set(re.findall(r'errors\[[^]]+\] = "(\w+)"', source)):
        assert f"config.error.{key}" in STRINGS, key
