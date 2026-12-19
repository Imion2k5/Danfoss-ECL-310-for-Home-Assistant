"""Sensor platform for the Danfoss ECL 310.

Every read-only value of the controller becomes a sensor. The sensors never
talk to the controller themselves: three coordinators read the registers in
groups (status, temperatures, settings) and the sensors only translate the raw
register into what the controller's own display shows:

* temperatures of the sensor inputs S1...S9 in hundredths of a degree, signed
  (outdoor temperatures go below zero);
* limits and setpoints in whole degrees or tenths, as each register defines;
* status codes (operating mode, pump on/off, manual override) as the plain code
  ``"0"``, ``"1"``, ... which the translations turn into "Comfort", "Setback",
  "Frost protection" and so on;
* packed values such as the firmware version through a ``value_fn``.

A register that did not answer in the last poll is ``None`` and the sensor
reports *unknown* rather than a stale value. The valve movement sensors combine
the two per-valve status registers (opening / closing) into one state.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DanfossCoordinator, DanfossRuntimeData
from .const import device_group_for_sensor


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors for one config entry."""
    runtime: DanfossRuntimeData = entry.runtime_data

    entities = [
        DanfossSensor(
            runtime.coordinator(group),
            config,
            entry,
            device_group_for_sensor(config),
        )
        for group, configs, _ in runtime.application.sensor_groups
        for config in configs
    ]
    entities.extend(
        DanfossMovementSensor(runtime.status, name, opening, closing, entry, group)
        for name, opening, closing, group in runtime.application.movement_sensors
    )

    async_add_entities(entities)


class DanfossSensor(CoordinatorEntity[DanfossCoordinator], SensorEntity):
    """A register-backed sensor.

    Everything about the sensor - register, scaling, unit, device class, which
    device it is filed under - comes from its entry in the register map
    (``const.py`` / ``applications.py``); this class holds no register
    knowledge of its own.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DanfossCoordinator,
        config: dict[str, Any],
        entry: ConfigEntry,
        device_group: str,
    ) -> None:
        """Describe the sensor from its entry in ``const.py``."""
        super().__init__(coordinator)
        runtime: DanfossRuntimeData = entry.runtime_data

        self._config = config
        self._key = config["key"]
        self._scale = config.get("scale", 1)

        self._attr_name = config["name"]
        self._attr_unique_id = f"{entry.entry_id}_{self._key}"
        self._attr_device_info = runtime.device_info[device_group]
        self._attr_device_class = config.get("device_class")
        self._attr_state_class = config.get("state_class")
        self._attr_native_unit_of_measurement = config.get("unit")
        self._attr_icon = config.get("icon")
        self._attr_translation_key = config.get("trans_key")
        self._attr_suggested_display_precision = config.get("precision")
        self._attr_entity_category = config.get("entity_category")
        self._attr_entity_registry_enabled_default = config.get(
            "enabled_default", True
        )

    @property
    def native_value(self) -> Any:
        """Return the register value, scaled and decoded."""
        raw = self.coordinator.data.get(self._key)
        if raw is None:
            return None

        if (value_fn := self._config.get("value_fn")) is not None:
            return value_fn(raw)

        value: int | float = raw * self._scale if self._scale != 1 else raw

        if self._attr_translation_key is not None:
            # The state translations are keyed by the plain status code
            # ("0", "1", ...), so an integral float must not become "0.0".
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            return str(value)

        return value


class DanfossMovementSensor(CoordinatorEntity[DanfossCoordinator], SensorEntity):
    """Valve travel, derived from the opening and closing status registers.

    A motorised valve (M1...M3) is driven by two outputs, one opening and one
    closing it. The controller pulses them for about a second at a time, so
    with the default 30 s polling the sensor mostly reads ``stop``; it shows
    what the valve is doing at the moment of the poll, not its position.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["opening", "closing", "stop"]
    _attr_translation_key = "movement_state"

    def __init__(
        self,
        coordinator: DanfossCoordinator,
        name: str,
        opening_key: str,
        closing_key: str,
        entry: ConfigEntry,
        device_group: str,
    ) -> None:
        """Set up the sensor from its two status registers."""
        super().__init__(coordinator)
        runtime: DanfossRuntimeData = entry.runtime_data

        self._opening_key = opening_key
        self._closing_key = closing_key

        self._attr_name = name
        self._attr_unique_id = f"{entry.entry_id}_move_{opening_key}"
        self._attr_device_info = runtime.device_info[device_group]

    @property
    def native_value(self) -> str:
        """Return where the valve is currently travelling."""
        if self.coordinator.data.get(self._opening_key) == 1:
            return "opening"
        if self.coordinator.data.get(self._closing_key) == 1:
            return "closing"
        return "stop"