"""Tests for setting up and unloading a config entry.

Setting up an entry reads three groups of registers on their own schedules
(status every 30 s, temperatures every 60 s, settings every 600 s), registers
the controller in the device registry with its serial number and firmware, and
hangs one child device per entity group under it.
"""

from __future__ import annotations

from datetime import timedelta

from modbus_connection import ModbusTimeoutError
import pytest

from conftest import HOST, make_entry
from danfoss_ecl310 import (
    PLATFORMS,
    _controller_device_info,
    async_setup_entry,
    async_unload_entry,
    get_application,
    writes_allowed,
)
from danfoss_ecl310.const import DOMAIN, GROUPS
import ha_stub


async def test_setup_creates_three_coordinators(hass, setup_entry, unit) -> None:
    unit.input[10200] = 1234  # outdoor temperature, 12.34 °C
    entry = await setup_entry()
    runtime = entry.runtime_data

    assert runtime.application.key == "a247_1"
    assert runtime.status.update_interval == timedelta(seconds=30)
    assert runtime.temperature.update_interval == timedelta(seconds=60)
    assert runtime.settings.update_interval == timedelta(seconds=600)
    assert runtime.temperature.data["temp_s1_outdoor"] == 1234
    assert runtime.coordinator("status") is runtime.status
    assert hass.config_entries.forwarded == [(entry, PLATFORMS)]


async def test_setpoints_are_polled_with_the_status_signed(setup_entry, unit) -> None:
    """The sliders follow the controller, and a value below zero stays negative."""
    unit.holding[11179] = 215
    unit.holding[11076] = 0xFFFB  # -5 °C
    entry = await setup_entry()
    status = entry.runtime_data.status.data
    assert status["conf_target_comfort"] == 215
    assert status["conf_pump_frost"] == -5


async def test_setup_fails_when_the_controller_is_silent(setup_entry, unit) -> None:
    """Home Assistant retries the setup instead of creating dead entities."""
    unit.fail_requests(ModbusTimeoutError("down"))
    with pytest.raises(ha_stub.ConfigEntryNotReady):
        await setup_entry()


async def test_failed_poll_marks_the_coordinator_failed(setup_entry, unit) -> None:
    entry = await setup_entry()
    coordinator = entry.runtime_data.temperature
    unit.fail_requests(ModbusTimeoutError("down"))
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False

    unit.fail_requests(None)
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True


async def test_controller_device_and_child_devices(hass, setup_entry, unit) -> None:
    unit.holding[33] = 2  # hardware revision
    unit.holding[34] = 0x010A  # firmware 1.10
    unit.holding[36] = 54321  # serial number (A247.1 reads one register)
    entry = await setup_entry()

    (created,) = hass.device_registry.created
    info = created["info"]
    assert info.identifiers == {(DOMAIN, entry.entry_id)}
    assert info.serial_number == "54321"
    assert info.sw_version == "1.10"
    assert info.hw_version == "Rev 2"
    assert info.configuration_url == f"http://{HOST}"

    children = entry.runtime_data.device_info
    assert set(children) == set(GROUPS)
    for group, child in children.items():
        assert child.parent_device_id == "device_1"
        assert child.identifiers == {(DOMAIN, f"{entry.entry_id}_{group}")}


def test_unanswered_identity_registers_are_left_unset() -> None:
    """``None`` would be written to the registry; an unset field is not."""
    info = _controller_device_info(make_entry(), {})
    assert info.serial_number is ha_stub.UNDEFINED
    assert info.sw_version is ha_stub.UNDEFINED
    assert info.hw_version is ha_stub.UNDEFINED


async def test_p330_7_setup(setup_entry, unit) -> None:
    unit.holding[35] = [4, 61646]
    entry = await setup_entry("p330_7")
    assert entry.runtime_data.application.key == "p330_7"
    assert entry.runtime_data.settings.data["system_serial_number"] == 323790


async def test_unload(hass, setup_entry) -> None:
    entry = await setup_entry()
    await async_unload_entry(hass, entry)
    assert hass.config_entries.unloaded == [(entry, PLATFORMS)]


def test_entry_without_application_is_a247_1() -> None:
    """Entries from before the application was selectable keep their register map."""
    assert get_application(make_entry(None)).key == "a247_1"


@pytest.mark.parametrize(
    ("allow_write", "expected"), [(None, False), (False, False), (True, True)]
)
def test_writes_allowed(allow_write, expected) -> None:
    """Entries from before the write option existed are read-only."""
    assert writes_allowed(make_entry(allow_write=allow_write)) is expected


async def test_setup_uses_the_entry_host(hass, unit) -> None:
    entry = make_entry()
    entry.data["host"] = "192.0.2.99"
    with pytest.raises(Exception, match="not reachable"):
        await async_setup_entry(hass, entry)
