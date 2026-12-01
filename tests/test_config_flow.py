"""Tests for the setup, reconfigure and options flows.

The setup only reads from the controller: it proves the controller answers
(operating mode, register 4200) and that it runs the selected application
(application key and subtype, registers 2060 / 2061). Writing is an option of
the entry, off unless chosen.
"""

from __future__ import annotations

from modbus_connection import ModbusTimeoutError
import pytest
import voluptuous as vol

from conftest import HOST, make_entry
from danfoss_ecl310.config_flow import (
    DanfossEcl310ConfigFlow,
    DanfossEcl310OptionsFlow,
    _application_matches,
)
import ha_stub

USER_INPUT = {
    "host": HOST,
    "port": 502,
    "application": "a247_1",
    "name": "Heizung",
    "allow_write": False,
}


def _flow(hass, reconfigure_entry=None) -> DanfossEcl310ConfigFlow:
    flow = DanfossEcl310ConfigFlow()
    flow.hass = hass
    flow.reconfigure_entry = reconfigure_entry
    return flow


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


async def test_form_is_shown(hass, unit) -> None:
    result = await _flow(hass).async_step_user()
    assert result["type"] == "form"
    assert result["errors"] == {}
    schema = result["data_schema"]
    # Writing is off unless chosen.
    assert schema({"host": HOST})["allow_write"] is False
    assert schema({"host": HOST})["application"] == "a247_1"
    with pytest.raises(vol.Invalid):
        schema({"host": HOST, "application": "x999"})


async def test_setup_creates_a_read_only_entry_by_default(hass, unit) -> None:
    unit.read_events.clear()
    result = await _flow(hass).async_step_user(dict(USER_INPUT))
    assert result == {
        "type": "create_entry",
        "title": "Heizung",
        "data": {"host": HOST, "port": 502, "application": "a247_1", "name": "Heizung"},
        "options": {"allow_write": False},
    }
    # The setup only reads.
    assert {e.register_type for e in unit.read_events} <= {"input", "holding"}
    assert unit.holding.keys() == {2060, 2061}


async def test_setup_with_writing(hass, unit) -> None:
    result = await _flow(hass).async_step_user({**USER_INPUT, "allow_write": True})
    assert result["options"] == {"allow_write": True}


async def test_default_name(hass, unit) -> None:
    hass.config_entries.entries.append(make_entry())
    hass.config_entries.entries[0].unique_id = "192.0.2.1"
    result = await _flow(hass).async_step_user({**USER_INPUT, "name": ""})
    assert result["title"] == "ECL 2"


async def test_unreachable_controller(hass, unit) -> None:
    unit.fail_requests(ModbusTimeoutError("down"))
    result = await _flow(hass).async_step_user(dict(USER_INPUT))
    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_wrong_application_is_refused(hass, unit) -> None:
    unit.holding[2060] = 330
    unit.holding[2061] = 7
    result = await _flow(hass).async_step_user(dict(USER_INPUT))
    assert result["errors"] == {"application": "application_mismatch"}


async def test_same_controller_twice_is_refused(hass, unit) -> None:
    hass.config_entries.entries.append(make_entry())
    with pytest.raises(ha_stub.AbortFlow, match="already_configured"):
        await _flow(hass).async_step_user(dict(USER_INPUT))


# --- reconfigure -----------------------------------------------------------------


async def test_reconfigure_changes_the_address(hass, unit) -> None:
    entry = make_entry()
    ha_stub.MODBUS_UNITS["192.0.2.20"] = unit
    result = await _flow(hass, entry).async_step_reconfigure(
        {"host": "192.0.2.20", "port": 502}
    )
    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data["host"] == "192.0.2.20"
    assert entry.unique_id == "192.0.2.20"
    assert entry.data["application"] == "a247_1"


async def test_reconfigure_refuses_other_application(hass, unit) -> None:
    entry = make_entry()
    unit.holding[2060] = 330
    result = await _flow(hass, entry).async_step_reconfigure({"host": HOST, "port": 502})
    assert result["errors"] == {"base": "application_mismatch"}


async def test_reconfigure_unreachable(hass, unit) -> None:
    entry = make_entry()
    result = await _flow(hass, entry).async_step_reconfigure(
        {"host": "192.0.2.77", "port": 502}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data["host"] == HOST


# --- options ---------------------------------------------------------------------


def _options_flow(entry) -> DanfossEcl310OptionsFlow:
    flow = DanfossEcl310ConfigFlow.async_get_options_flow(entry)
    flow.config_entry = entry
    return flow


@pytest.mark.parametrize(("stored", "shown"), [(None, False), (True, True), (False, False)])
async def test_options_form_shows_current_value(stored, shown) -> None:
    result = await _options_flow(make_entry(allow_write=stored)).async_step_init()
    assert result["type"] == "form"
    assert result["data_schema"]({})["allow_write"] is shown


async def test_options_switch_writing(unit) -> None:
    entry = make_entry(allow_write=False)
    entry.options["other"] = "kept"
    result = await _options_flow(entry).async_step_init({"allow_write": True})
    assert result == {"type": "create_entry", "data": {"other": "kept", "allow_write": True}}


@pytest.mark.parametrize("step", ["user", "reconfigure"])
async def test_unexpected_error_is_reported(hass, unit, monkeypatch, step) -> None:
    """A bug while probing shows "unexpected error" instead of a stack trace."""

    async def _boom(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr("danfoss_ecl310.config_flow._async_probe", _boom)
    flow = _flow(hass, make_entry())
    if step == "user":
        result = await flow.async_step_user(dict(USER_INPUT))
    else:
        result = await flow.async_step_reconfigure({"host": HOST, "port": 502})
    assert result["errors"] == {"base": "unknown"}
