"""Tests for the setup, reconfigure and options flows.

The flows run through Home Assistant's flow manager, the way the "Add
integration" dialog drives them. The setup only reads from the controller: it
proves the controller answers (operating mode, register 4200) and that it runs
the selected application (application key and subtype, registers 2060 / 2061).
Writing is an option of the entry, off unless chosen.
"""

from __future__ import annotations

from modbus_connection import ModbusTimeoutError
import pytest
import voluptuous as vol

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from conftest import HOST, add_entry
from custom_components.danfoss_ecl310.config_flow import _application_matches
from custom_components.danfoss_ecl310.const import DOMAIN

USER_INPUT = {
    "host": HOST,
    "port": 502,
    "application": "a247_1",
    "name": "Heizung",
    "allow_write": False,
}


async def _start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def _submit(hass, user_input):
    flow = await _start(hass)
    return await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)


# --- application check -----------------------------------------------------------


@pytest.mark.parametrize(
    ("application", "probed", "matches"),
    [
        ("a247_1", {"app_key": 247, "app_subtype": 1}, True),
        ("a247_1", {"app_key": 330, "app_subtype": 7}, False),
        ("p330_7", {"app_key": 330, "app_subtype": 7}, True),
        ("p330_7", {"app_key": 330, "app_subtype": 3}, False),
        # A register that did not answer does not block the setup.
        ("p330_7", {"app_key": None, "app_subtype": None}, True),
        ("p330_7", {"app_key": 330, "app_subtype": None}, True),
    ],
)
def test_application_matches(application, probed, matches) -> None:
    assert _application_matches(application, probed) is matches


# --- setup -----------------------------------------------------------------------


async def test_form_is_shown(hass) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    schema = result["data_schema"]
    # Writing is off unless chosen; A247.1 is the default application.
    assert schema({"host": HOST})["allow_write"] is False
    assert schema({"host": HOST})["application"] == "a247_1"
    with pytest.raises(vol.Invalid):
        schema({"host": HOST, "application": "x999"})


async def test_setup_creates_a_read_only_entry_by_default(hass, controller) -> None:
    writes: list = []
    controller.on_write(writes.append)

    result = await _submit(hass, dict(USER_INPUT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Heizung"
    assert result["data"] == {
        "host": HOST,
        "port": 502,
        "application": "a247_1",
        "name": "Heizung",
    }
    assert result["options"] == {"allow_write": False}
    assert result["result"].unique_id == HOST
    assert writes == [], "setting up never writes"


async def test_setup_with_writing(hass, controller) -> None:
    result = await _submit(hass, {**USER_INPUT, "allow_write": True})
    assert result["options"] == {"allow_write": True}


async def test_default_name(hass, controller) -> None:
    await add_entry(hass, host="192.0.2.1")
    result = await _submit(hass, {**USER_INPUT, "name": ""})
    assert result["title"] == "ECL 2"


async def test_unreachable_controller(hass, controller) -> None:
    controller.fail_requests(ModbusTimeoutError("down"))
    result = await _submit(hass, dict(USER_INPUT))
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unknown_host(hass) -> None:
    result = await _submit(hass, {**USER_INPUT, "host": "192.0.2.77"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_wrong_application_is_refused(hass, controller) -> None:
    controller.holding[2060] = 330
    controller.holding[2061] = 7
    result = await _submit(hass, dict(USER_INPUT))
    assert result["errors"] == {"application": "application_mismatch"}


async def test_same_controller_twice_is_refused(hass, controller) -> None:
    await add_entry(hass)
    result = await _submit(hass, dict(USER_INPUT))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_unexpected_error_is_reported(hass, controller, monkeypatch) -> None:
    """A bug while probing shows "unexpected error" instead of a stack trace."""

    async def _boom(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr("custom_components.danfoss_ecl310.config_flow._async_probe", _boom)
    result = await _submit(hass, dict(USER_INPUT))
    assert result["errors"] == {"base": "unknown"}


# --- reconfigure -----------------------------------------------------------------


async def _reconfigure(hass, entry, user_input):
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert flow["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)


async def test_reconfigure_keeps_the_application(hass, controller) -> None:
    entry = await add_entry(hass)
    result = await _reconfigure(hass, entry, {"host": HOST, "port": 5020})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["port"] == 5020
    assert entry.data["application"] == "a247_1"


async def test_reconfigure_refuses_other_application(hass, controller) -> None:
    entry = await add_entry(hass)
    controller.holding[2060] = 330
    result = await _reconfigure(hass, entry, {"host": HOST, "port": 502})
    assert result["errors"] == {"base": "application_mismatch"}


async def test_reconfigure_unreachable(hass, controller) -> None:
    entry = await add_entry(hass)
    result = await _reconfigure(hass, entry, {"host": "192.0.2.77", "port": 502})
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data["host"] == HOST


async def test_reconfigure_unexpected_error(hass, controller, monkeypatch) -> None:
    entry = await add_entry(hass)

    async def _boom(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr("custom_components.danfoss_ecl310.config_flow._async_probe", _boom)
    result = await _reconfigure(hass, entry, {"host": HOST, "port": 502})
    assert result["errors"] == {"base": "unknown"}


# --- options ---------------------------------------------------------------------


@pytest.mark.parametrize(("stored", "shown"), [(None, False), (True, True), (False, False)])
async def test_options_form_shows_current_value(hass, controller, stored, shown) -> None:
    entry = await add_entry(hass, allow_write=stored)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({})["allow_write"] is shown


async def test_options_switch_writing(hass, controller) -> None:
    entry = await add_entry(hass, allow_write=False)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"allow_write": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"allow_write": True}
