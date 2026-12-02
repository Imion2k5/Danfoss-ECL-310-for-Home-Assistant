"""Shared fixtures: a real Home Assistant and a simulated ECL 310.

Home Assistant
--------------
The tests run against a real Home Assistant (the version pinned in
``requirements_test.txt``), started in a temporary configuration directory with
its registries, config entries, the entity platforms and the real ``modbus``
integration. The integration is loaded from this repository as
``custom_components.danfoss_ecl310``, the same way a user's installation loads
it.

``pytest-homeassistant-custom-component``, the usual harness for custom
integrations, trails Home Assistant releases; its current release cannot be
used with the Home Assistant version this integration needs. The ``hass``
fixture below therefore sets Home Assistant up the same way, with only what
these tests need.

The controller
--------------
Home Assistant's ``modbus`` integration is used unchanged, down to the shared
connection handling. Only the network link at its very bottom is replaced: the
connection it builds is an in-memory ``MockModbusConnection`` from
``modbus_connection`` (the library the ``modbus`` integration uses), and every
connection to ``HOST`` reaches the same simulated controller, the ``controller``
fixture. A test sets the controller's registers (``controller.holding[11179] =
215``) and asserts what the integration read (``controller.read_events``) or
wrote (``controller.holding``, ``controller.on_write``). Any other host does not
answer.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
import logging
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from modbus_connection import ModbusConnectionError
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest

from homeassistant import auth, config_entries, loader
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    category_registry as cr,
    device_registry as dr,
    entity,
    entity_registry as er,
    floor_registry as fr,
    frame,
    issue_registry as ir,
    label_registry as lr,
    restore_state as rs,
    translation,
)

from custom_components.danfoss_ecl310.const import (
    APP_KEY_REGISTER,
    APP_SUBTYPE_REGISTER,
    APPLICATION_A247_1,
    APPLICATION_P330_7,
    DEFAULT_UNIT_ID,
    DOMAIN,
)

HOST = "192.0.2.10"

#: Application key and subtype each profile expects in registers 2060 / 2061.
IDENTITY = {APPLICATION_A247_1: (247, 1), APPLICATION_P330_7: (330, 7)}


# --- the controller --------------------------------------------------------------


@pytest.fixture
def controller() -> MockModbusUnit:
    """The simulated ECL 310 at ``HOST``, unit 254, running A247.1.

    All other registers read 0 until a test sets them.
    """
    unit = MockModbusConnection().for_unit(DEFAULT_UNIT_ID)
    unit.holding[APP_KEY_REGISTER] = 247
    unit.holding[APP_SUBTYPE_REGISTER] = 1
    return unit


@pytest.fixture(autouse=True)
def modbus_link(controller: MockModbusUnit) -> Any:
    """Make every Modbus connection Home Assistant builds an in-memory one.

    Home Assistant closes a connection once nobody holds it any more (the config
    flow's probe does exactly that), and a closed connection cannot be reopened.
    Every new connection is therefore a fresh one that reaches the same
    simulated controller, which is how a real controller behaves across
    reconnects.
    """

    def connect(params: Any) -> MockModbusConnection:
        connection = MockModbusConnection()
        if params.host == HOST:
            unit = controller
            # Re-home the controller onto the new, open connection.
            unit._conn = connection  # noqa: SLF001 - test double plumbing
        else:
            unit = connection.for_unit(DEFAULT_UNIT_ID)
            unit.fail_requests(ModbusConnectionError(f"{params.host} is unreachable"))
        connection.for_unit = lambda unit_id: unit
        return connection

    with patch(
        "homeassistant.components.modbus.connection.ModbusConnection",
        side_effect=connect,
    ) as factory:
        yield factory


# --- Home Assistant --------------------------------------------------------------


@pytest.fixture
async def hass(tmp_path) -> AsyncGenerator[HomeAssistant]:
    """A running Home Assistant with empty registries in a temporary directory."""
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True

    hass.config_entries = config_entries.ConfigEntries(hass, {})
    hass.config_entries._initialized.set()  # noqa: SLF001
    hass.bus.async_listen_once(
        EVENT_HOMEASSISTANT_STOP,
        hass.config_entries._async_shutdown,  # noqa: SLF001
    )

    frame.async_setup(hass)
    entity.async_setup(hass)
    loader.async_setup(hass)
    hass.data[translation.TRANSLATION_FLATTEN_CACHE] = translation._TranslationCache(  # noqa: SLF001
        hass
    )
    dr.async_setup(hass)
    for registry in (ar, cr, dr, er, fr, ir, lr, rs):
        await registry.async_load(hass)

    # Users, so an action can be called on behalf of one.
    hass.auth = await auth.auth_manager_from_config(hass, [], [])

    hass.set_state(CoreState.running)
    yield hass
    await hass.async_stop(force=True)


async def add_entry(
    hass: HomeAssistant,
    application: str | None = APPLICATION_A247_1,
    *,
    allow_write: bool | None = True,
    host: str = HOST,
) -> config_entries.ConfigEntry:
    """Add a config entry as the config flow creates it, and set it up.

    ``application=None`` models an entry from before the application was
    selectable; ``allow_write=None`` one from before the write option existed.
    """
    data: dict[str, Any] = {"host": host, "port": 502, "name": "ECL 1"}
    if application is not None:
        data["application"] = application
    entry = config_entries.ConfigEntry(
        domain=DOMAIN,
        title="ECL 1",
        data=data,
        options={} if allow_write is None else {"allow_write": allow_write},
        source=config_entries.SOURCE_USER,
        unique_id=host,
        version=1,
        minor_version=1,
        discovery_keys=MappingProxyType({}),
        subentries_data=None,
    )
    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def setup_entry(
    hass: HomeAssistant, controller: MockModbusUnit
) -> Callable[..., Awaitable[config_entries.ConfigEntry]]:
    """Set up an entry against ``controller`` and return it.

    The controller is made to report the identity of the chosen application, so
    the write gate lets writes through unless a test changes it.
    ``enable_all=True`` also enables the entities that are disabled by default
    (the critical setpoints, optional sensors) and reloads the entry.
    """

    async def _setup(
        application: str | None = APPLICATION_A247_1,
        *,
        enable_all: bool = False,
        **kwargs: Any,
    ) -> config_entries.ConfigEntry:
        key, subtype = IDENTITY[application or APPLICATION_A247_1]
        controller.holding[APP_KEY_REGISTER] = key
        controller.holding[APP_SUBTYPE_REGISTER] = subtype
        entry = await add_entry(hass, application, **kwargs)
        if enable_all:
            registry = er.async_get(hass)
            for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
                if reg_entry.disabled_by is not None:
                    registry.async_update_entity(reg_entry.entity_id, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
        return entry

    return _setup


def entity_id(hass: HomeAssistant, entry: config_entries.ConfigEntry, platform: str, suffix: str) -> str:
    """Look an entity up by the suffix of its unique id (``number_11179``)."""
    result = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{suffix}"
    )
    assert result is not None, f"no {platform} with unique id suffix {suffix}"
    return result


def entity_object(hass: HomeAssistant, entity_id_: str) -> Any:
    """The entity object behind an entity id, for calling it directly."""
    platform = entity_id_.split(".")[0]
    return hass.data["entity_components"][platform].get_entity(entity_id_)


@pytest.fixture(autouse=True)
def no_deprecated_api_use(caplog) -> Any:
    """Fail a test in which Home Assistant reports a deprecated API use.

    Home Assistant logs "Detected that custom integration 'danfoss_ecl310' ..."
    when the integration calls something that is deprecated or will stop
    working in a coming release. Running the tests against the real Home
    Assistant is what lets this check exist.
    """
    # Home Assistant warns about every custom integration; that is expected.
    logging.getLogger("homeassistant.loader").setLevel(logging.ERROR)
    yield
    reports = [
        record.getMessage()
        for phase in ("setup", "call")
        for record in caplog.get_records(phase)
        if record.getMessage().startswith("Detected that custom integration")
        and f"'{DOMAIN}'" in record.getMessage()
    ]
    assert not reports, "\n".join(reports)
