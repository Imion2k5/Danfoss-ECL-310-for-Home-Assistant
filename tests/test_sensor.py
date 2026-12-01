"""Tests for the sensor entities.

A sensor turns a raw register into what the controller's own display shows:
hundredths of a degree for sensor readings, whole degrees for limits, a status
code mapped to a translated state ("Comfort", "Setback", ...), and a packed
firmware word shown as "1.10".
"""

from __future__ import annotations

from danfoss_ecl310 import sensor
from danfoss_ecl310.const import (
    GROUP_DIAGNOSTICS,
    GROUP_PUMPS,
    GROUP_SENSORS,
    device_group_for_sensor,
)
from danfoss_ecl310.device import encode_signed
from ha_stub import EntityCategory, SensorDeviceClass


async def _entities(hass, entry) -> dict[str, object]:
    added: list = []
    await sensor.async_setup_entry(hass, entry, added.extend)
    return {entity._attr_unique_id.removeprefix(f"{entry.entry_id}_"): entity for entity in added}


async def test_temperature_is_scaled_and_signed(hass, setup_entry, unit) -> None:
    unit.input[10200] = encode_signed(-512)
    entry = await setup_entry()
    outdoor = (await _entities(hass, entry))["temp_s1_outdoor"]
    assert outdoor.native_value == -5.12
    assert outdoor._attr_device_class is SensorDeviceClass.TEMPERATURE
    assert outdoor._attr_native_unit_of_measurement == "°C"


async def test_status_code_is_a_translatable_string(hass, setup_entry, unit) -> None:
    """Translations are keyed "0", "1", ...; the state must match exactly."""
    unit.input[4200] = 2  # heating circuit in comfort mode
    entry = await setup_entry()
    mode = (await _entities(hass, entry))["mode_heating"]
    assert mode.native_value == "2"
    assert mode._attr_translation_key == "operating_mode"


async def test_value_fn_formats_the_firmware(hass, setup_entry, unit) -> None:
    unit.holding[34] = 0x010A
    entry = await setup_entry()
    assert (await _entities(hass, entry))["system_firmware"].native_value == "1.10"


async def test_whole_degree_value_is_not_scaled(hass, setup_entry, unit) -> None:
    """The summer cut-out is whole degrees (0 = OFF), see 1.2.3 / 1.2.4."""
    unit.input[11178] = 20
    entry = await setup_entry()
    assert (await _entities(hass, entry))["summer_cutout"].native_value == 20


async def test_unanswered_register_is_unknown(hass, setup_entry, unit) -> None:
    entry = await setup_entry()
    entities = await _entities(hass, entry)
    entry.runtime_data.temperature.data["temp_s1_outdoor"] = None
    assert entities["temp_s1_outdoor"].native_value is None


async def test_movement_sensor(hass, setup_entry, unit) -> None:
    entry = await setup_entry()
    movement = (await _entities(hass, entry))["move_valve_m1_opening"]
    data = entry.runtime_data.status.data

    data.update(valve_m1_opening=1, valve_m1_closing=0)
    assert movement.native_value == "opening"
    data.update(valve_m1_opening=0, valve_m1_closing=1)
    assert movement.native_value == "closing"
    data.update(valve_m1_opening=0, valve_m1_closing=0)
    assert movement.native_value == "stop"


async def test_entities_land_on_their_devices(hass, setup_entry) -> None:
    entry = await setup_entry()
    entities = await _entities(hass, entry)
    devices = entry.runtime_data.device_info
    assert entities["pump_1"]._attr_device_info is devices[GROUP_PUMPS]
    assert entities["system_firmware"]._attr_device_info is devices[GROUP_DIAGNOSTICS]
    assert entities["temp_s1_outdoor"]._attr_device_info is devices[GROUP_SENSORS]


def test_device_group_for_sensor() -> None:
    assert device_group_for_sensor({"key": "pump_2"}) == GROUP_PUMPS
    assert (
        device_group_for_sensor({"key": "x", "entity_category": EntityCategory.DIAGNOSTIC})
        == GROUP_DIAGNOSTICS
    )
    assert device_group_for_sensor({"key": "x"}) == GROUP_SENSORS
    assert device_group_for_sensor({"key": "pump_1", "device_group": "meters"}) == "meters"
