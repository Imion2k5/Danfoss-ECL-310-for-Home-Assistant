"""Tests for the sensor entities, as Home Assistant shows them.

A sensor turns a raw register into what the controller's own display shows:
hundredths of a degree for sensor readings, whole degrees for limits, a status
code mapped to a translated state ("Comfort", "Setback", ...), and a packed
firmware word shown as "1.10". The assertions read the state Home Assistant
holds for the entity, exactly what a dashboard or an automation sees.
"""

from __future__ import annotations

from modbus_connection import ModbusTimeoutError

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNKNOWN, EntityCategory
from homeassistant.helpers import device_registry as dr, entity_registry as er

from conftest import entity_id
from custom_components.danfoss_ecl310.const import (
    GROUP_DIAGNOSTICS,
    GROUP_PUMPS,
    GROUP_SENSORS,
    device_group_for_sensor,
)
from custom_components.danfoss_ecl310.device import encode_signed


def _state(hass, entry, suffix: str):
    return hass.states.get(entity_id(hass, entry, "sensor", suffix))


async def test_temperature_is_scaled_and_signed(hass, setup_entry, controller) -> None:
    controller.input[10200] = encode_signed(-512)
    entry = await setup_entry()
    outdoor = _state(hass, entry, "temp_s1_outdoor")
    assert float(outdoor.state) == -5.12
    assert outdoor.attributes["device_class"] == "temperature"
    assert outdoor.attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C"


async def test_status_code_is_a_translatable_state(hass, setup_entry, controller) -> None:
    """Translations are keyed "0", "1", ...; the state must match exactly."""
    controller.input[4200] = 2  # heating circuit in comfort mode
    entry = await setup_entry()
    assert _state(hass, entry, "mode_heating").state == "2"
    registry_entry = er.async_get(hass).async_get(entity_id(hass, entry, "sensor", "mode_heating"))
    assert registry_entry.translation_key == "operating_mode"


async def test_firmware_is_formatted(hass, setup_entry, controller) -> None:
    controller.holding[34] = 0x010A
    entry = await setup_entry()
    assert _state(hass, entry, "system_firmware").state == "1.10"


async def test_whole_degree_value_is_not_scaled(hass, setup_entry, controller) -> None:
    """The summer cut-out is whole degrees (0 = OFF), see 1.2.3 / 1.2.4."""
    controller.input[11178] = 20
    entry = await setup_entry()
    assert _state(hass, entry, "summer_cutout").state == "20"


async def test_unanswered_register_is_unknown(hass, setup_entry, controller) -> None:
    controller.input[10200] = 1234
    entry = await setup_entry()
    # Only the temperature block fails; the rest of the poll still answers.
    controller.fail_read(10200, ModbusTimeoutError("no answer"), register_type="input")
    await entry.runtime_data.temperature.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entry, "temp_s1_outdoor").state == STATE_UNKNOWN


async def test_movement_sensor(hass, setup_entry, controller) -> None:
    entry = await setup_entry()
    status = entry.runtime_data.status

    async def movement(opening: int, closing: int) -> str:
        controller.input[3999] = [opening, closing]
        await status.async_refresh()
        await hass.async_block_till_done()
        return _state(hass, entry, "move_valve_m1_opening").state

    assert await movement(1, 0) == "opening"
    assert await movement(0, 1) == "closing"
    assert await movement(0, 0) == "stop"


async def test_entities_land_on_their_devices(hass, setup_entry) -> None:
    entry = await setup_entry()
    entities = er.async_get(hass)
    devices = dr.async_get(hass)

    def device_of(suffix: str) -> str:
        device_id = entities.async_get(entity_id(hass, entry, "sensor", suffix)).device_id
        return devices.async_get(device_id).name

    assert device_of("pump_1") == "Pumps"
    assert device_of("system_firmware") == "Diagnostics"
    assert device_of("temp_s1_outdoor") == "Sensors"


def test_device_group_for_sensor() -> None:
    assert device_group_for_sensor({"key": "pump_2"}) == GROUP_PUMPS
    assert (
        device_group_for_sensor({"key": "x", "entity_category": EntityCategory.DIAGNOSTIC})
        == GROUP_DIAGNOSTICS
    )
    assert device_group_for_sensor({"key": "x"}) == GROUP_SENSORS
    assert device_group_for_sensor({"key": "pump_1", "device_group": "meters"}) == "meters"
