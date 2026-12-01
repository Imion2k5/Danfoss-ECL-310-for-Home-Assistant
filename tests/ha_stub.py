"""A minimal stand-in for the parts of Home Assistant this integration uses.

Why a stand-in instead of the real thing
-----------------------------------------
The integration needs Home Assistant 2026.11 (``modbus.async_get_unit``,
``ChildDeviceInfo``, ``DeviceInfo`` as a dataclass). That release is not
something a test run can rely on being installable, and installing all of Home
Assistant makes every CI run slow. The tests are about *this* integration's
behaviour - which registers are read, what is written, how values are decoded -
so they run against this stand-in and the real ``modbus_connection`` mock
backend instead.

What it is not
--------------
It does not check that the integration uses Home Assistant's API correctly; a
renamed or removed Home Assistant API is not caught here. It only models the
behaviour the integration relies on, deliberately small:

* exceptions carry their translation key and placeholders, so a test can assert
  *which* error the user sees;
* a config flow returns plain dicts (``{"type": "form" | "create_entry" |
  "abort", ...}``);
* a coordinator calls ``_async_update_data`` on refresh and maps
  ``UpdateFailed`` to ``ConfigEntryNotReady`` on the first refresh;
* ``modbus.async_get_unit`` / ``async_get_temporary_unit`` hand out whatever
  unit the test put into :data:`MODBUS_UNITS` for the host.

:func:`install` registers the modules in ``sys.modules``; ``conftest.py`` calls
it before the integration is imported.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
import sys
import types
from typing import Any, Generic, TypeVar

import voluptuous as vol

_T = TypeVar("_T")

#: Modbus units the fake ``modbus`` integration hands out, keyed by host. A host
#: that is missing raises ``ModbusConnectionError`` like an unreachable device.
MODBUS_UNITS: dict[str, Any] = {}


def _module(name: str, **attrs: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


# --- homeassistant.const ---------------------------------------------------------


class Platform(StrEnum):
    NUMBER = "number"
    SENSOR = "sensor"


class EntityCategory(StrEnum):
    CONFIG = "config"
    DIAGNOSTIC = "diagnostic"


class UnitOfTemperature(StrEnum):
    CELSIUS = "°C"


class UnitOfTime(StrEnum):
    SECONDS = "s"


class UnitOfEnergy(StrEnum):
    KILO_WATT_HOUR = "kWh"


class UnitOfPower(StrEnum):
    KILO_WATT = "kW"


class UnitOfVolume(StrEnum):
    CUBIC_METERS = "m³"


class UnitOfVolumeFlowRate(StrEnum):
    LITERS_PER_HOUR = "L/h"


# --- homeassistant.exceptions ----------------------------------------------------


class HomeAssistantError(Exception):
    """Carries the translation key the user would see."""

    def __init__(
        self,
        *args: Any,
        translation_domain: str | None = None,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
    ) -> None:
        super().__init__(*args or (translation_key,))
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class ServiceValidationError(HomeAssistantError):
    """An error caused by the input of a service call."""


class ConfigEntryNotReady(HomeAssistantError):
    """Setup cannot finish yet; Home Assistant would retry."""


# --- homeassistant.core ----------------------------------------------------------


def callback(func: Callable[..., _T]) -> Callable[..., _T]:
    return func


class _ConfigEntries:
    def __init__(self) -> None:
        self.forwarded: list[tuple[Any, list[Any]]] = []
        self.unloaded: list[tuple[Any, list[Any]]] = []
        self.entries: list[ConfigEntry] = []

    async def async_forward_entry_setups(self, entry: Any, platforms: list[Any]) -> None:
        self.forwarded.append((entry, list(platforms)))

    async def async_unload_platforms_or_raise(
        self, entry: Any, platforms: list[Any]
    ) -> None:
        self.unloaded.append((entry, list(platforms)))


class _DeviceRegistry:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def async_get_or_create_from_info(
        self, *, config_entry_id: str, device_info: Any
    ) -> Any:
        self.created.append({"config_entry_id": config_entry_id, "info": device_info})
        return types.SimpleNamespace(id=f"device_{len(self.created)}")


class HomeAssistant:
    """Only what the integration touches: config entries and the device registry."""

    def __init__(self) -> None:
        self.config_entries = _ConfigEntries()
        self.device_registry = _DeviceRegistry()


# --- homeassistant.config_entries ------------------------------------------------


class ConfigEntry(Generic[_T]):
    def __init__(
        self,
        *,
        data: dict[str, Any],
        options: dict[str, Any] | None = None,
        title: str = "ECL 1",
        entry_id: str = "entry1",
        unique_id: str | None = None,
    ) -> None:
        self.data = dict(data)
        self.options = dict(options or {})
        self.title = title
        self.entry_id = entry_id
        self.unique_id = unique_id
        self.runtime_data: Any = None


ConfigFlowResult = dict


class AbortFlow(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _FlowBase:
    def async_show_form(
        self, *, step_id: str, data_schema: Any = None, errors: dict | None = None
    ) -> dict:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
        }

    def add_suggested_values_to_schema(self, schema: Any, values: Any) -> Any:
        return schema


class ConfigFlow(_FlowBase):
    """Enough of a config flow to drive the steps directly."""

    def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.DOMAIN = domain

    def __init__(self) -> None:
        self.hass: Any = None
        self.unique_id: str | None = None
        self.reconfigure_entry: ConfigEntry | None = None

    async def async_set_unique_id(self, unique_id: str) -> None:
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self) -> None:
        if any(e.unique_id == self.unique_id for e in self.hass.config_entries.entries):
            raise AbortFlow("already_configured")

    def _async_current_entries(self) -> list[ConfigEntry]:
        return list(self.hass.config_entries.entries)

    def _get_reconfigure_entry(self) -> ConfigEntry:
        assert self.reconfigure_entry is not None
        return self.reconfigure_entry

    def async_create_entry(
        self, *, title: str, data: dict, options: dict | None = None
    ) -> dict:
        return {"type": "create_entry", "title": title, "data": data, "options": options}

    def async_update_reload_and_abort(
        self, entry: ConfigEntry, *, unique_id: str, data_updates: dict
    ) -> dict:
        entry.unique_id = unique_id
        entry.data.update(data_updates)
        return {"type": "abort", "reason": "reconfigure_successful"}


class OptionsFlow(_FlowBase):
    config_entry: ConfigEntry

    def async_create_entry(self, *, data: dict) -> dict:
        return {"type": "create_entry", "data": data}


# --- homeassistant.helpers.device_registry ---------------------------------------


class _Undefined:
    def __repr__(self) -> str:
        return "UNDEFINED"


UNDEFINED: Any = _Undefined()


@dataclass
class DeviceInfo:
    identifiers: set[tuple[str, str]]
    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    configuration_url: str | None = None
    serial_number: Any = UNDEFINED
    sw_version: Any = UNDEFINED
    hw_version: Any = UNDEFINED


@dataclass
class ChildDeviceInfo:
    identifiers: set[tuple[str, str]]
    parent_device_id: str
    name: str


def _device_registry_async_get(hass: HomeAssistant) -> _DeviceRegistry:
    return hass.device_registry


# --- homeassistant.helpers.update_coordinator ------------------------------------


class UpdateFailed(HomeAssistantError):
    """A refresh failed; the entities become unavailable."""


class DataUpdateCoordinator(Generic[_T]):
    def __init__(
        self,
        hass: Any,
        logger: Any,
        *,
        config_entry: Any,
        name: str,
        update_interval: timedelta | None,
    ) -> None:
        self.hass = hass
        self.logger = logger
        self.config_entry = config_entry
        self.name = name
        self.update_interval = update_interval
        self.data: _T = None  # type: ignore[assignment]
        self.last_update_success = True
        self.updates: list[Any] = []

    async def _async_update_data(self) -> _T:  # pragma: no cover - overridden
        raise NotImplementedError

    async def async_config_entry_first_refresh(self) -> None:
        try:
            self.data = await self._async_update_data()
        except UpdateFailed as err:
            raise ConfigEntryNotReady(str(err)) from err

    async def async_refresh(self) -> None:
        try:
            self.data = await self._async_update_data()
            self.last_update_success = True
        except UpdateFailed:
            self.last_update_success = False

    def async_set_updated_data(self, data: _T) -> None:
        self.data = data
        self.updates.append(data)


# --- entities --------------------------------------------------------------------


class Entity:
    _attr_name: str | None = None
    _attr_unique_id: str | None = None
    _attr_device_info: Any = None
    _attr_entity_category: Any = None
    _attr_entity_registry_enabled_default: bool = True
    _attr_icon: str | None = None
    _attr_has_entity_name = False
    _attr_translation_key: str | None = None

    entity_id: str | None = None
    hass: Any = None
    _context: Any = None
    state_writes = 0

    def async_write_ha_state(self) -> None:
        self.state_writes += 1

    def async_set_context(self, context: Any) -> None:
        self._context = context

    async def async_added_to_hass(self) -> None:
        return None


class CoordinatorEntity(Entity, Generic[_T]):
    def __init__(self, coordinator: _T) -> None:
        self.coordinator = coordinator


class NumberEntity(Entity):
    _attr_native_min_value: float = 0
    _attr_native_max_value: float = 100
    _attr_native_step: float | None = None
    _attr_native_unit_of_measurement: str | None = None


@dataclass
class NumberExtraStoredData:
    native_value: float | None
    native_min_value: float | None = None
    native_max_value: float | None = None
    native_step: float | None = None
    native_unit_of_measurement: str | None = None


class RestoreNumber(NumberEntity):
    #: What the restore cache holds for this entity; tests set it.
    last_number_data: NumberExtraStoredData | None = None

    async def async_get_last_number_data(self) -> NumberExtraStoredData | None:
        return self.last_number_data


class SensorDeviceClass(StrEnum):
    ENERGY = "energy"
    ENUM = "enum"
    POWER = "power"
    TEMPERATURE = "temperature"
    VOLUME = "volume"
    VOLUME_FLOW_RATE = "volume_flow_rate"


class SensorStateClass(StrEnum):
    MEASUREMENT = "measurement"
    TOTAL_INCREASING = "total_increasing"


class SensorEntity(Entity):
    _attr_device_class: Any = None
    _attr_state_class: Any = None
    _attr_native_unit_of_measurement: str | None = None
    _attr_suggested_display_precision: int | None = None
    _attr_options: list[str] | None = None


# --- selectors and validation ----------------------------------------------------


class _Selector:
    def __init__(self, config: Any = None) -> None:
        self.config = config

    def __call__(self, value: Any) -> Any:
        return value


class BooleanSelector(_Selector):
    def __call__(self, value: Any) -> bool:
        if not isinstance(value, bool):
            raise vol.Invalid("expected a boolean")
        return value


class SelectSelector(_Selector):
    def __call__(self, value: Any) -> Any:
        allowed = [option["value"] for option in self.config.options]
        if value not in allowed:
            raise vol.Invalid(f"{value!r} is not one of {allowed}")
        return value


@dataclass
class SelectSelectorConfig:
    options: list[Any] = field(default_factory=list)
    mode: Any = None


class SelectSelectorMode(StrEnum):
    DROPDOWN = "dropdown"


def SelectOptionDict(*, value: str, label: str) -> dict[str, str]:  # noqa: N802
    return {"value": value, "label": label}


port = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))


# --- homeassistant.components.modbus ---------------------------------------------


def _unit_for(params: Any) -> Any:
    from modbus_connection import ModbusConnectionError

    try:
        return MODBUS_UNITS[params.host]
    except KeyError:
        raise ModbusConnectionError(f"{params.host} is not reachable") from None


def async_get_unit(hass: Any, entry: Any, params: Any, unit_id: int) -> Any:
    return _unit_for(params)


@asynccontextmanager
async def async_get_temporary_unit(hass: Any, params: Any, unit_id: int):
    yield _unit_for(params)


# --- registration ----------------------------------------------------------------


def install() -> None:
    """Register the stand-in modules, replacing any real Home Assistant."""
    _module("homeassistant")
    _module("homeassistant.components")
    _module(
        "homeassistant.components.modbus",
        async_get_unit=async_get_unit,
        async_get_temporary_unit=async_get_temporary_unit,
    )
    _module(
        "homeassistant.components.number",
        NumberEntity=NumberEntity,
        RestoreNumber=RestoreNumber,
        NumberExtraStoredData=NumberExtraStoredData,
    )
    _module(
        "homeassistant.components.sensor",
        SensorDeviceClass=SensorDeviceClass,
        SensorEntity=SensorEntity,
        SensorStateClass=SensorStateClass,
    )
    _module(
        "homeassistant.config_entries",
        AbortFlow=AbortFlow,
        ConfigEntry=ConfigEntry,
        ConfigFlow=ConfigFlow,
        ConfigFlowResult=ConfigFlowResult,
        OptionsFlow=OptionsFlow,
    )
    _module(
        "homeassistant.const",
        CONF_HOST="host",
        CONF_PORT="port",
        EntityCategory=EntityCategory,
        Platform=Platform,
        UnitOfEnergy=UnitOfEnergy,
        UnitOfPower=UnitOfPower,
        UnitOfTemperature=UnitOfTemperature,
        UnitOfTime=UnitOfTime,
        UnitOfVolume=UnitOfVolume,
        UnitOfVolumeFlowRate=UnitOfVolumeFlowRate,
    )
    _module("homeassistant.core", HomeAssistant=HomeAssistant, callback=callback)
    _module(
        "homeassistant.exceptions",
        ConfigEntryNotReady=ConfigEntryNotReady,
        HomeAssistantError=HomeAssistantError,
        ServiceValidationError=ServiceValidationError,
    )
    helpers = _module("homeassistant.helpers")
    helpers.config_validation = _module(
        "homeassistant.helpers.config_validation", port=port
    )
    helpers.device_registry = _module(
        "homeassistant.helpers.device_registry",
        ChildDeviceInfo=ChildDeviceInfo,
        DeviceInfo=DeviceInfo,
        UNDEFINED=UNDEFINED,
        async_get=_device_registry_async_get,
    )
    _module(
        "homeassistant.helpers.entity_platform",
        AddConfigEntryEntitiesCallback=Callable,
    )
    _module(
        "homeassistant.helpers.selector",
        BooleanSelector=BooleanSelector,
        SelectOptionDict=SelectOptionDict,
        SelectSelector=SelectSelector,
        SelectSelectorConfig=SelectSelectorConfig,
        SelectSelectorMode=SelectSelectorMode,
    )
    _module(
        "homeassistant.helpers.update_coordinator",
        CoordinatorEntity=CoordinatorEntity,
        DataUpdateCoordinator=DataUpdateCoordinator,
        UpdateFailed=UpdateFailed,
    )
