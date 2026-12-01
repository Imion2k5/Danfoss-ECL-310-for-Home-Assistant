"""Tests for the number entities: writable setpoints and polling intervals.

A setpoint write is the only way this integration changes the heating
controller. The tests follow a write from Home Assistant's ``number.set_value``
action - what a dashboard slider or an automation calls - through every gate
(see ``safety.py``): the write option, value validation, the application check
right before the write, and the read-back afterwards. They assert what actually
reached the controller's registers.
"""

from __future__ import annotations

from datetime import timedelta
import logging

from modbus_connection import ModbusTimeoutError
import pytest

from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler

from conftest import entity_id, entity_object

CRITICAL = {"number_11174", "number_11076", "number_11077", "number_12075"} | {
    f"number_{address}" for address in range(11399, 11405)
}


@pytest.fixture
def writes(controller) -> list[tuple[int, int]]:
    """Registers the integration writes during the test, as (address, raw)."""
    events: list[tuple[int, int]] = []
    controller.on_write(lambda event: events.append((event.address, event.values[0])))
    return events


async def _set(hass, entity_id_: str, value: float, context: Context | None = None) -> None:
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id_, ATTR_VALUE: value},
        blocking=True,
        context=context,
    )


# --- reading ---------------------------------------------------------------------


async def test_value_is_scaled(hass, setup_entry, controller) -> None:
    controller.holding[11179] = 215
    entry = await setup_entry()
    state = hass.states.get(entity_id(hass, entry, "number", "number_11179"))
    assert float(state.state) == 21.5
    assert (state.attributes["min"], state.attributes["max"], state.attributes["step"]) == (10, 30, 0.5)


async def test_slope_is_dimensionless(hass, setup_entry, controller) -> None:
    controller.holding[11174] = 11
    entry = await setup_entry(enable_all=True)
    state = hass.states.get(entity_id(hass, entry, "number", "number_11174"))
    assert float(state.state) == pytest.approx(1.1)
    assert "unit_of_measurement" not in state.attributes


async def test_critical_setpoints_start_disabled(hass, setup_entry) -> None:
    """Frost protection and the heat curve have to be enabled on purpose."""
    entry = await setup_entry()
    registry = er.async_get(hass)
    numbers = [
        e
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.domain == "number" and "_number_" in e.unique_id
    ]
    assert len(numbers) == 12
    for reg in numbers:
        suffix = reg.unique_id.removeprefix(f"{entry.entry_id}_")
        if suffix in CRITICAL:
            assert reg.disabled_by is RegistryEntryDisabler.INTEGRATION, suffix
            assert reg.entity_category is EntityCategory.CONFIG, suffix
            assert hass.states.get(reg.entity_id) is None, suffix
        else:
            assert reg.disabled_by is None, suffix
            assert reg.entity_category is None, suffix


# --- writing: the happy path -----------------------------------------------------


async def test_write_reaches_the_controller(hass, setup_entry, controller, writes, caplog) -> None:
    controller.holding[11179] = 200
    entry = await setup_entry()
    comfort = entity_id(hass, entry, "number", "number_11179")

    user = await hass.auth.async_create_user("Heating admin")
    with caplog.at_level(logging.INFO, logger="custom_components.danfoss_ecl310.number"):
        await _set(hass, comfort, 21.5, Context(user_id=user.id))

    assert writes == [(11179, 215)]
    assert float(hass.states.get(comfort).state) == 21.5
    # Logged with old and new value and who triggered it.
    (message,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Writing")]
    assert "register 11179" in message
    assert "20.0 -> 21.5" in message
    assert user.id in message


async def test_application_is_checked_right_before_writing(hass, setup_entry, controller) -> None:
    entry = await setup_entry()
    controller.read_events.clear()
    await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21)
    reads = [(e.register_type, e.address) for e in controller.read_events]
    assert reads[0] == ("holding", 2060), "identity first"
    assert reads[-1] == ("holding", 11179), "read-back last"


async def test_negative_value_round_trips(hass, setup_entry, controller, writes) -> None:
    """Signed encoding on the way out, signed decoding on the way back."""
    entry = await setup_entry(enable_all=True)
    frost = entity_object(hass, entity_id(hass, entry, "number", "number_11076"))
    frost._config = {**frost._config, "min": -10}  # noqa: SLF001 - widen for the test
    await frost.async_set_native_value(-5)
    assert writes == [(11076, 0xFFFB)]
    assert frost.native_value == -5


async def test_p330_7_write(hass, setup_entry, writes) -> None:
    entry = await setup_entry("p330_7")
    await _set(hass, entity_id(hass, entry, "number", "number_12180"), 17.5)
    assert writes == [(12180, 175)]


# --- writing: the gates ----------------------------------------------------------


@pytest.mark.parametrize("allow_write", [None, False])
async def test_write_option_off_blocks(hass, setup_entry, writes, allow_write) -> None:
    entry = await setup_entry(allow_write=allow_write)
    with pytest.raises(ServiceValidationError) as err:
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21)
    assert err.value.translation_key == "write_disabled"
    assert writes == []


async def test_options_flow_switches_writing_without_reload(hass, setup_entry, writes) -> None:
    entry = await setup_entry(allow_write=False)
    comfort = entity_id(hass, entry, "number", "number_11179")

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"allow_write": True})
    await _set(hass, comfort, 21)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"allow_write": False})
    with pytest.raises(ServiceValidationError):
        await _set(hass, comfort, 22)

    assert writes == [(11179, 210)]


async def test_home_assistant_rejects_values_outside_the_range(hass, setup_entry, writes) -> None:
    """The first line of defence: Home Assistant's own range check."""
    entry = await setup_entry()
    with pytest.raises(ServiceValidationError):
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 90)
    assert writes == []


@pytest.mark.parametrize(
    ("suffix", "value"),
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
async def test_integration_refuses_invalid_values(hass, setup_entry, writes, suffix, value) -> None:
    """The second line: the integration's own check, independent of Home Assistant."""
    entry = await setup_entry(enable_all=True)
    entity = entity_object(hass, entity_id(hass, entry, "number", suffix))
    with pytest.raises(ServiceValidationError) as err:
        await entity.async_set_native_value(value)
    assert err.value.translation_key == "invalid_value"
    assert writes == []


async def test_off_step_value_through_the_action(hass, setup_entry, writes) -> None:
    """Home Assistant does not check the step; the integration does."""
    entry = await setup_entry()
    with pytest.raises(ServiceValidationError) as err:
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21.3)
    assert err.value.translation_key == "invalid_value"
    assert writes == []


async def test_other_application_blocks(hass, setup_entry, controller, writes) -> None:
    """An A247.1 entry must not write to a controller running P330.7."""
    entry = await setup_entry()
    controller.holding[2060] = 330
    controller.holding[2061] = 7
    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21)
    assert err.value.translation_key == "application_mismatch_write"
    assert err.value.translation_placeholders["actual"] == "330.7"
    assert writes == []


async def test_silent_identity_blocks(hass, setup_entry, controller, writes) -> None:
    entry = await setup_entry()
    controller.fail_read(2060, ModbusTimeoutError("no answer"))
    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21)
    assert err.value.translation_key == "application_check_failed"
    assert writes == []


async def test_rejected_write_is_reported(hass, setup_entry, controller) -> None:
    entry = await setup_entry()
    controller.fail_write(11179, ModbusTimeoutError("rejected"))
    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, entity_id(hass, entry, "number", "number_11179"), 21)
    assert err.value.translation_key == "write_failed"


async def test_value_not_taken_over_is_reported(hass, setup_entry, controller) -> None:
    """A controller that clamps or ignores the value must not look as if it took it."""
    controller.holding[11179] = 200
    entry = await setup_entry()
    comfort = entity_id(hass, entry, "number", "number_11179")
    controller.on_write(lambda event: controller.holding.__setitem__(event.address, 200))

    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, comfort, 21.5)
    assert err.value.translation_key == "write_not_accepted"
    assert err.value.translation_placeholders == {
        "name": "Set: Target Comfort",
        "expected": "21.5",
        "actual": "20.0",
    }
    assert float(hass.states.get(comfort).state) == 20.0, "shows what the controller holds"


# --- polling interval sliders ----------------------------------------------------


async def test_interval_slider_changes_the_coordinator(hass, setup_entry, writes) -> None:
    entry = await setup_entry()
    interval = entity_id(hass, entry, "number", "interval_interval_temp")
    assert float(hass.states.get(interval).state) == 60
    await _set(hass, interval, 120)
    assert entry.runtime_data.temperature.update_interval == timedelta(seconds=120)
    assert float(hass.states.get(interval).state) == 120
    assert writes == [], "an interval is never written to the controller"


async def test_interval_survives_a_reload(hass, setup_entry) -> None:
    """The chosen interval is restored when the entry is set up again."""
    entry = await setup_entry()
    interval = entity_id(hass, entry, "number", "interval_interval_settings")
    await _set(hass, interval, 1200)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.settings.update_interval == timedelta(seconds=1200)
    assert float(hass.states.get(interval).state) == 1200


async def test_interval_without_stored_value_keeps_default(hass, setup_entry) -> None:
    entry = await setup_entry()
    assert entry.runtime_data.status.update_interval == timedelta(seconds=30)
