"""Number platform for the Danfoss ECL 310.

Two kinds of number entity live here: the writable setpoints that map onto a
holding register, and the virtual sliders that tune each coordinator's polling
interval without writing anything to the controller.

A setpoint write passes the checks in ``safety.py``: writing must be allowed in
the entry's options, the value must be valid, the controller must run the
application the entry was set up for, and the value is read back afterwards.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from modbus_connection import ModbusError

from homeassistant.components.number import NumberEntity, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DanfossCoordinator, DanfossRuntimeData, writes_allowed
from .const import (
    DOMAIN,
    GROUP_CONFIGURATION,
    GROUP_CONTROLS,
    INTERVAL_ENTITIES,
    RISK_CRITICAL,
    RISK_NORMAL,
)
from .device import DanfossEcl310
from .safety import (
    ApplicationCheck,
    SetpointError,
    check_application_for_write,
    setpoint_to_raw,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the number entities for one config entry."""
    runtime: DanfossRuntimeData = entry.runtime_data

    entities: list[NumberEntity] = [
        DanfossNumber(runtime.status, runtime.device, config, entry)
        for config in runtime.application.numbers
    ]
    entities.extend(
        DanfossIntervalNumber(runtime.coordinator(config["coordinator"]), config, entry)
        for config in INTERVAL_ENTITIES
    )

    async_add_entities(entities)


class DanfossNumber(CoordinatorEntity[DanfossCoordinator], NumberEntity):
    """A setpoint held in a holding register.

    These are the only entities that change the heating controller: room
    setpoints (comfort / setback) and, for A247.1, the heat curve and the pump
    frost protection. The value shown is the register as last polled or as
    confirmed by the read-back after a write - never a value the controller has
    not reported.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DanfossCoordinator,
        device: DanfossEcl310,
        config: dict[str, Any],
        entry: ConfigEntry,
    ) -> None:
        """Describe the setpoint from its entry in ``const.py``."""
        super().__init__(coordinator)
        runtime: DanfossRuntimeData = entry.runtime_data

        self._device = device
        self._entry = entry
        self._application = runtime.application
        self._config = config
        self._address = config["address"]
        self._data_key = config["key"]
        self._scale = config.get("scale", 1)

        self._attr_name = config["name"]
        self._attr_unique_id = f"{entry.entry_id}_number_{self._address}"
        self._attr_device_info = runtime.device_info[
            config.get("device_group", GROUP_CONTROLS)
        ]
        self._attr_native_min_value = config["min"]
        self._attr_native_max_value = config["max"]
        self._attr_native_step = config["step"]
        self._attr_icon = config.get("icon")
        # Not every setpoint has a unit: the heat curve slope is dimensionless
        # and must not be labelled with degrees.
        self._attr_native_unit_of_measurement = config.get("unit")
        # A setpoint that can damage the installation when set wrong is
        # registered disabled and filed as configuration, so it only becomes
        # usable once someone enables it on purpose. Home Assistant applies this
        # to newly registered entities only.
        if config.get("risk", RISK_NORMAL) == RISK_CRITICAL:
            self._attr_entity_registry_enabled_default = False
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    def native_value(self) -> float | None:
        """Return the current value of the register."""
        raw = self.coordinator.data.get(self._data_key)
        if raw is None:
            return None
        return float(raw) * self._scale

    async def async_set_native_value(self, value: float) -> None:
        """Check the value and the controller, write, and verify the write.

        The order matters: the cheap local checks come first, so a refused value
        causes no Modbus traffic at all. The application check, the write and
        the read-back run under one lock, so a second write to the same
        controller cannot slip in between the check and the write.
        """
        name = self._attr_name or self.entity_id or "setpoint"

        if not writes_allowed(self._entry):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="write_disabled",
                translation_placeholders={"name": name},
            )

        try:
            raw = setpoint_to_raw(value, self._config)
        except SetpointError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value",
                translation_placeholders={
                    "name": name,
                    "value": str(value),
                    "min": str(err.min),
                    "max": str(err.max),
                    "step": str(err.step),
                },
            ) from err

        async with self._device.write_lock:
            await self._async_check_application(name)

            previous = self.coordinator.data.get(self._data_key)
            context = self._context
            _LOGGER.info(
                "Writing %s (register %s): %s -> %s (raw %s -> %s), user %s, context %s",
                name,
                self._address,
                None if previous is None else round(previous * self._scale, 6),
                value,
                previous,
                raw,
                context.user_id if context else None,
                context.id if context else None,
            )

            try:
                confirmed = await self._device.async_write_verified(self._address, raw)
            except ModbusError as err:
                _LOGGER.warning("Writing %s (register %s) failed: %s", name, self._address, err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="write_failed",
                    translation_placeholders={"name": name},
                ) from err

        # Only a value the controller confirmed is shown.
        data = dict(self.coordinator.data)
        data[self._data_key] = confirmed
        self.coordinator.async_set_updated_data(data)

        if confirmed != raw:
            _LOGGER.warning(
                "%s (register %s): wrote %s but the controller holds %s",
                name,
                self._address,
                raw,
                confirmed,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_not_accepted",
                translation_placeholders={
                    "name": name,
                    "expected": str(value),
                    "actual": str(round(confirmed * self._scale, 6)),
                },
            )

    async def _async_check_application(self, name: str) -> None:
        """Refuse the write unless the controller runs the entry's application."""
        try:
            identity = await self._device.async_read_application()
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="application_check_failed",
                translation_placeholders={"name": name},
            ) from err

        result = check_application_for_write(
            self._application.expected_app_key,
            self._application.expected_subtype,
            identity,
        )
        if result is ApplicationCheck.OK:
            return

        _LOGGER.warning(
            "Not writing %s: expected application %s.%s, controller reports %s.%s",
            name,
            self._application.expected_app_key,
            self._application.expected_subtype,
            identity.app_key,
            identity.subtype,
        )
        if result is ApplicationCheck.UNKNOWN:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="application_check_failed",
                translation_placeholders={"name": name},
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="application_mismatch_write",
            translation_placeholders={
                "name": name,
                "expected": f"{self._application.expected_app_key}.{self._application.expected_subtype}",
                "actual": f"{identity.app_key}.{identity.subtype}",
            },
        )


class DanfossIntervalNumber(RestoreNumber):
    """A virtual slider that tunes one coordinator's polling interval.

    Nothing is written to the controller. A shorter interval makes the values
    fresher but loads the controller, which answers one request at a time and
    is shared with any other Modbus client on the same connection.
    """

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(
        self,
        coordinator: DanfossCoordinator,
        config: dict[str, Any],
        entry: ConfigEntry,
    ) -> None:
        """Describe the slider from its entry in ``const.py``."""
        runtime: DanfossRuntimeData = entry.runtime_data

        self._coordinator = coordinator
        self._default_val = config["default"]

        self._attr_name = config["name"]
        self._attr_unique_id = f"{entry.entry_id}_interval_{config['key']}"
        self._attr_device_info = runtime.device_info[GROUP_CONFIGURATION]
        self._attr_native_min_value = config["min"]
        self._attr_native_max_value = config["max"]
        self._attr_native_step = config["step"]
        self._attr_icon = config["icon"]
        self._attr_entity_category = config.get("category", EntityCategory.CONFIG)

    @property
    def native_value(self) -> float:
        """Return the interval the coordinator is currently polling at."""
        if self._coordinator.update_interval is not None:
            return self._coordinator.update_interval.total_seconds()
        return self._default_val

    async def async_set_native_value(self, value: float) -> None:
        """Apply the interval to the coordinator straight away."""
        self._coordinator.update_interval = timedelta(seconds=value)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Restore the interval chosen before the last restart."""
        await super().async_added_to_hass()
        if (last_data := await self.async_get_last_number_data()) is not None:
            if last_data.native_value is not None:
                self._coordinator.update_interval = timedelta(
                    seconds=last_data.native_value
                )
