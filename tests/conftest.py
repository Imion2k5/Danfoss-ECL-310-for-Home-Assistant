"""Shared fixtures for the Danfoss ECL 310 tests.

The integration is imported against the Home Assistant stand-in in
``ha_stub.py`` and talks to the in-memory ``MockModbusUnit`` of
``modbus_connection``. A test configures the controller's registers on that
unit (``unit.holding[...]`` / ``unit.input[...]``) and asserts what the
integration read or wrote (``unit.read_events``, ``unit.holding``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))

import ha_stub  # noqa: E402

ha_stub.install()

from modbus_connection.mock import MockModbusConnection, MockModbusUnit  # noqa: E402

from danfoss_ecl310 import async_setup_entry  # noqa: E402
from danfoss_ecl310.const import (  # noqa: E402
    APP_KEY_REGISTER,
    APP_SUBTYPE_REGISTER,
    APPLICATION_A247_1,
    APPLICATION_P330_7,
    DEFAULT_UNIT_ID,
)

HOST = "192.0.2.10"

#: Application key and subtype each profile expects in registers 2060 / 2061.
IDENTITY = {APPLICATION_A247_1: (247, 1), APPLICATION_P330_7: (330, 7)}


@pytest.fixture
def hass() -> ha_stub.HomeAssistant:
    """A fresh stand-in Home Assistant."""
    return ha_stub.HomeAssistant()


@pytest.fixture
def unit() -> MockModbusUnit:
    """An ECL 310 on unit 254 that runs A247.1 and is reachable at ``HOST``.

    All other registers read 0 until a test sets them.
    """
    mock = MockModbusConnection().for_unit(DEFAULT_UNIT_ID)
    mock.holding[APP_KEY_REGISTER] = 247
    mock.holding[APP_SUBTYPE_REGISTER] = 1
    ha_stub.MODBUS_UNITS[HOST] = mock
    yield mock
    ha_stub.MODBUS_UNITS.clear()


def make_entry(
    application: str | None = APPLICATION_A247_1,
    *,
    allow_write: bool | None = True,
) -> ha_stub.ConfigEntry:
    """A config entry as the config flow creates it.

    ``application=None`` models an entry from before the application was
    selectable; ``allow_write=None`` one from before the write option existed.
    """
    data: dict[str, Any] = {"host": HOST, "port": 502, "name": "ECL 1"}
    if application is not None:
        data["application"] = application
    options = {} if allow_write is None else {"allow_write": allow_write}
    return ha_stub.ConfigEntry(data=data, options=options, unique_id=HOST)


@pytest.fixture
def setup_entry(
    hass: ha_stub.HomeAssistant, unit: MockModbusUnit
) -> Callable[..., Awaitable[ha_stub.ConfigEntry]]:
    """Set up an entry against ``unit`` and return it with its runtime data.

    The controller is made to report the identity of the chosen application, so
    the write gate lets writes through unless a test changes it.
    """

    async def _setup(
        application: str | None = APPLICATION_A247_1, **kwargs: Any
    ) -> ha_stub.ConfigEntry:
        key, subtype = IDENTITY[application or APPLICATION_A247_1]
        unit.holding[APP_KEY_REGISTER] = key
        unit.holding[APP_SUBTYPE_REGISTER] = subtype
        entry = make_entry(application, **kwargs)
        hass.config_entries.entries.append(entry)
        await async_setup_entry(hass, entry)
        return entry

    return _setup
