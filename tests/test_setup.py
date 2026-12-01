"""Tests for setting up, polling and unloading a config entry.

Setting up an entry reads three groups of registers on their own schedules
(status every 30 s, temperatures every 60 s, settings every 600 s), registers
the controller in the device registry with its serial number and firmware, and
hangs one child device per entity group under it. A controller that does not
answer leaves the entry in "retry", so Home Assistant tries again later instead
of creating dead entities.
"""

from __future__ import annotations

from datetime import timedelta

from modbus_connection import ModbusTimeoutError
import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr

from conftest import HOST, add_entry, entity_id
from custom_components.danfoss_ecl310 import get_application, writes_allowed
from custom_components.danfoss_ecl310.const import DOMAIN, GROUP_NAMES


def _controller_device(hass, entry) -> dr.DeviceEntry:
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )


async def test_setup_creates_three_coordinators(hass, setup_entry, controller) -> None:
    controller.input[10200] = 1234  # outdoor temperature, 12.34 °C
    entry = await setup_entry()
    runtime = entry.runtime_data

    assert entry.state is ConfigEntryState.LOADED
    assert runtime.application.key == "a247_1"
    assert runtime.status.update_interval == timedelta(seconds=30)
    assert runtime.temperature.update_interval == timedelta(seconds=60)
    assert runtime.settings.update_interval == timedelta(seconds=600)
    assert runtime.temperature.data["temp_s1_outdoor"] == 1234
    assert runtime.coordinator("status") is runtime.status


async def test_setpoints_are_polled_with_the_status_signed(setup_entry, controller) -> None:
    """The sliders follow the controller, and a value below zero stays negative."""
    controller.holding[11179] = 215
    controller.holding[11076] = 0xFFFB  # -5 °C
    entry = await setup_entry()
    status = entry.runtime_data.status.data
    assert status["conf_target_comfort"] == 215
    assert status["conf_pump_frost"] == -5


async def test_setup_retries_when_the_controller_is_silent(hass, controller) -> None:
    controller.fail_requests(ModbusTimeoutError("down"))
    entry = await add_entry(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unreachable_host_retries(hass) -> None:
    entry = await add_entry(hass, host="192.0.2.99")
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_failed_poll_marks_entities_unavailable(hass, setup_entry, controller) -> None:
    controller.input[10200] = 1234
    entry = await setup_entry()
    outdoor = entity_id(hass, entry, "sensor", "temp_s1_outdoor")
    coordinator = entry.runtime_data.temperature

    controller.fail_requests(ModbusTimeoutError("down"))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(outdoor).state == STATE_UNAVAILABLE

    controller.fail_requests(None)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(outdoor).state == "12.34"


async def test_controller_device_and_child_devices(hass, setup_entry, controller) -> None:
    controller.holding[33] = 2  # hardware revision
    controller.holding[34] = 0x010A  # firmware 1.10
    controller.holding[36] = 54321  # serial number (A247.1 reads one register)
    entry = await setup_entry()
    registry = dr.async_get(hass)

    device = registry.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
    assert device is not None
    assert (device.manufacturer, device.model) == ("Danfoss", "ECL 310")
    assert device.serial_number == "54321"
    assert device.sw_version == "1.10"
    assert device.hw_version == "Rev 2"
    assert device.configuration_url == f"http://{HOST}"

    children = {
        child.name: child
        for child in registry.child_devices
        if child.parent_device_id == device.id
    }
    # A child device exists once an entity uses it; A247.1 has no circuit devices.
    assert set(children) == {"Controls", "Sensors", "Pumps", "Configuration", "Diagnostics"}
    for group in ("controls", "sensors", "pumps", "configuration", "diagnostics"):
        child = registry.async_get_child_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_{group}"), entry.entry_id
        )
        assert child is not None, group
    assert set(children) <= set(GROUP_NAMES.values())


async def test_unanswered_identity_registers_are_left_empty(hass, setup_entry, controller) -> None:
    """A register that did not answer must not reach the registry as ``None``."""
    controller.fail_read(33, ModbusTimeoutError("no answer"))  # block 33-34
    controller.holding[36] = 54321
    entry = await setup_entry()
    device = _controller_device(hass, entry)
    assert device.hw_version is None
    assert device.sw_version is None
    assert device.serial_number == "54321"


async def test_p330_7_setup(hass, setup_entry, controller) -> None:
    controller.holding[35] = [4, 61646]
    entry = await setup_entry("p330_7")
    assert entry.runtime_data.application.key == "p330_7"
    assert entry.runtime_data.settings.data["system_serial_number"] == 323790
    device = _controller_device(hass, entry)
    assert device.serial_number == "323790"


async def test_unload_and_reload(hass, setup_entry, controller) -> None:
    entry = await setup_entry()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_entry_without_application_is_a247_1(hass, setup_entry) -> None:
    """Entries from before the application was selectable keep their register map."""
    entry = await setup_entry(None)
    assert get_application(entry).key == "a247_1"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(("allow_write", "expected"), [(None, False), (False, False), (True, True)])
async def test_writes_allowed(setup_entry, allow_write, expected) -> None:
    """Entries from before the write option existed are read-only."""
    assert writes_allowed(await setup_entry(allow_write=allow_write)) is expected
