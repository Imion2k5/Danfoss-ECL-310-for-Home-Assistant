"""Tests for the number entities: writable setpoints and polling intervals.

A setpoint write is the only way this integration changes the heating
controller. The tests below follow one write through every gate (see
``safety.py``): the write option, value validation, the application check right
before the write, and the read-back afterwards - and assert what actually
reached the controller's registers.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from types import SimpleNamespace

from modbus_connection import ModbusTimeoutError
import pytest

from danfoss_ecl310 import number
from ha_stub import (
    EntityCategory,
    HomeAssistantError,
    NumberExtraStoredData,
    ServiceValidationError,
)


async def _entities(hass, entry) -> dict[str, object]:
    added: list = []
    await number.async_setup_entry(hass, entry, added.extend)
    return {e._attr_unique_id.removeprefix(f"{entry.entry_id}_"): e for e in added}


def _writes(unit) -> list[tuple[int, int]]:
    """Registers written so far, as (address, raw value)."""
    return [(e.address, e.values[0]) for e in unit.write_events]


@pytest.fixture
def record_writes(unit):
    unit.write_events = []
    unit.on_write(unit.write_events.append)
    return unit


# --- reading ---------------------------------------------------------------------


async def test_value_is_scaled(hass, setup_entry, unit) -> None:
    unit.holding[11179] = 215
    entry = await setup_entry()
    assert (await _entities(hass, entry))["number_11179"].native_value == 21.5


async def test_slope_is_dimensionless(hass, setup_entry, unit) -> None:
    unit.holding[11174] = 11
    entry = await setup_entry()
    slope = (await _entities(hass, entry))["number_11174"]
    assert slope.native_value == pytest.approx(1.1)
    assert slope._attr_native_unit_of_measurement is None


async def test_unanswered_setpoint_is_unknown(hass, setup_entry) -> None:
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    entry.runtime_data.status.data["conf_target_comfort"] = None
    assert comfort.native_value is None


async def test_critical_setpoints_start_disabled(hass, setup_entry) -> None:
    """Frost protection and the heat curve have to be enabled on purpose."""
    entities = await _entities(hass, await setup_entry())
    critical = {"number_11174", "number_11076", "number_11077", "number_12075"}
    critical |= {f"number_{a}" for a in range(11399, 11405)}
    for key, entity in entities.items():
        if not key.startswith("number_"):
            continue
        if key in critical:
            assert entity._attr_entity_registry_enabled_default is False, key
            assert entity._attr_entity_category is EntityCategory.CONFIG, key
        else:
            assert entity._attr_entity_registry_enabled_default is True, key
            assert entity._attr_entity_category is None, key


# --- writing: the happy path -----------------------------------------------------


async def test_write_reaches_the_controller(hass, setup_entry, record_writes, caplog) -> None:
    unit = record_writes
    unit.holding[11179] = 200
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    comfort.async_set_context(SimpleNamespace(user_id="user-1", id="ctx-1"))

    with caplog.at_level(logging.INFO, logger="danfoss_ecl310.number"):
        await comfort.async_set_native_value(21.5)

    assert _writes(unit) == [(11179, 215)]
    assert comfort.native_value == 21.5
    # Logged with old and new value and who triggered it.
    (record,) = [r for r in caplog.records if r.getMessage().startswith("Writing")]
    message = record.getMessage()
    assert "register 11179" in message
    assert "20.0 -> 21.5" in message
    assert "user-1" in message


async def test_application_is_checked_right_before_writing(hass, setup_entry, unit) -> None:
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    unit.read_events.clear()
    await comfort.async_set_native_value(21)
    reads = [(e.register_type, e.address) for e in unit.read_events]
    assert reads[0] == ("holding", 2060), "identity first"
    assert reads[-1] == ("holding", 11179), "read-back last"


async def test_p330_7_write(hass, setup_entry, record_writes) -> None:
    entry = await setup_entry("p330_7")
    setback = (await _entities(hass, entry))["number_12180"]
    await setback.async_set_native_value(17.5)
    assert _writes(record_writes) == [(12180, 175)]


# --- writing: the gates ----------------------------------------------------------


@pytest.mark.parametrize("allow_write", [None, False])
async def test_write_option_off_blocks(hass, setup_entry, record_writes, allow_write) -> None:
    entry = await setup_entry(allow_write=allow_write)
    comfort = (await _entities(hass, entry))["number_11179"]
    with pytest.raises(ServiceValidationError) as err:
        await comfort.async_set_native_value(21)
    assert err.value.translation_key == "write_disabled"
    assert _writes(record_writes) == []


async def test_write_option_is_read_on_every_write(hass, setup_entry, record_writes) -> None:
    """Switching the option off takes effect without a reload."""
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    await comfort.async_set_native_value(21)
    entry.options["allow_write"] = False
    with pytest.raises(ServiceValidationError):
        await comfort.async_set_native_value(22)
    assert _writes(record_writes) == [(11179, 210)]


@pytest.mark.parametrize(
    ("unique_id", "value"),
    [
        ("number_11179", 90),  # 1.2.x allowed a 90 °C room setpoint
        ("number_11179", 9.5),
        ("number_11179", 21.3),  # not on the 0.5 step
        ("number_11076", -10),  # would switch frost protection off
        ("number_11076", 1),
        ("number_11399", 0),
        ("number_11174", 3.0),
        ("number_11179", float("nan")),
    ],
)
async def test_invalid_values_are_refused(hass, setup_entry, record_writes, unique_id, value) -> None:
    entry = await setup_entry()
    entity = (await _entities(hass, entry))[unique_id]
    with pytest.raises(ServiceValidationError) as err:
        await entity.async_set_native_value(value)
    assert err.value.translation_key == "invalid_value"
    assert _writes(record_writes) == []


async def test_other_application_blocks(hass, setup_entry, record_writes) -> None:
    """An A247.1 entry must not write to a controller running P330.7."""
    unit = record_writes
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    unit.holding[2060] = 330
    unit.holding[2061] = 7
    with pytest.raises(HomeAssistantError) as err:
        await comfort.async_set_native_value(21)
    assert err.value.translation_key == "application_mismatch_write"
    assert err.value.translation_placeholders["actual"] == "330.7"
    assert _writes(unit) == []


async def test_silent_identity_blocks(hass, setup_entry, record_writes) -> None:
    unit = record_writes
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    unit.fail_read(2060, ModbusTimeoutError("no answer"))
    with pytest.raises(HomeAssistantError) as err:
        await comfort.async_set_native_value(21)
    assert err.value.translation_key == "application_check_failed"
    assert _writes(unit) == []


async def test_rejected_write_is_reported(hass, setup_entry, unit) -> None:
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    unit.fail_write(11179, ModbusTimeoutError("rejected"))
    with pytest.raises(HomeAssistantError) as err:
        await comfort.async_set_native_value(21)
    assert err.value.translation_key == "write_failed"


async def test_value_not_taken_over_is_reported(hass, setup_entry, unit) -> None:
    """A controller that clamps or ignores the value must not look as if it took it."""
    unit.holding[11179] = 200
    entry = await setup_entry()
    comfort = (await _entities(hass, entry))["number_11179"]
    unit.on_write(lambda event: unit.holding.__setitem__(event.address, 200))

    with pytest.raises(HomeAssistantError) as err:
        await comfort.async_set_native_value(21.5)
    assert err.value.translation_key == "write_not_accepted"
    assert err.value.translation_placeholders == {
        "name": "Set: Target Comfort",
        "expected": "21.5",
        "actual": "20.0",
    }
    assert comfort.native_value == 20.0, "the slider shows what the controller holds"


# --- polling interval sliders ----------------------------------------------------


async def test_interval_slider_changes_the_coordinator(hass, setup_entry, record_writes) -> None:
    entry = await setup_entry()
    interval = (await _entities(hass, entry))["interval_interval_temp"]
    assert interval.native_value == 60
    await interval.async_set_native_value(120)
    assert entry.runtime_data.temperature.update_interval == timedelta(seconds=120)
    assert interval.native_value == 120
    assert _writes(record_writes) == [], "an interval is never written to the controller"


async def test_interval_is_restored(hass, setup_entry) -> None:
    entry = await setup_entry()
    interval = (await _entities(hass, entry))["interval_interval_settings"]
    interval.last_number_data = NumberExtraStoredData(native_value=1200)
    await interval.async_added_to_hass()
    assert entry.runtime_data.settings.update_interval == timedelta(seconds=1200)


async def test_interval_without_stored_value_keeps_default(hass, setup_entry) -> None:
    entry = await setup_entry()
    interval = (await _entities(hass, entry))["interval_interval_fast"]
    await interval.async_added_to_hass()
    assert entry.runtime_data.status.update_interval == timedelta(seconds=30)
