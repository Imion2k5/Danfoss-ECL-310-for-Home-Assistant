"""The unique ids of every entity, frozen.

Home Assistant ties an entity's id, name, area, history and every automation
that uses it to its *unique id*. For this integration the unique id is the
config entry id plus a suffix taken from the register map (the sensor key,
``number_<address>``, ``move_<key>`` or ``interval_<key>``). Changing a key or a
setpoint address in ``const.py`` / ``applications.py`` therefore silently
replaces the user's entity with a new one.

The lists below are the ids of the released profiles. If this test fails, the
change orphans existing entities: add a new entity instead of renaming one, or
add a migration.
"""

from __future__ import annotations

from typing import Final

import pytest

from homeassistant.helpers import entity_registry as er

A247_1_UNIQUE_IDS: Final = (
    "flow_target_calc", "interval_interval_fast", "interval_interval_settings",
    "interval_interval_temp", "limit_flow_max", "limit_flow_min", "limit_frost",
    "limit_outdoor_max", "limit_outdoor_min", "manual_pump_1", "manual_pump_2",
    "manual_pump_3", "manual_valve_m1", "manual_valve_m2", "manual_valve_m3",
    "mode_dhw", "mode_heating", "move_valve_m1_opening", "move_valve_m2_opening",
    "move_valve_m3_opening", "number_11076", "number_11077", "number_11174",
    "number_11179", "number_11180", "number_11399", "number_11400", "number_11401",
    "number_11402", "number_11403", "number_11404", "number_12075", "pump_1", "pump_2",
    "pump_3", "pump_circ_frost_status", "pump_frost_status", "pump_start_status",
    "return_limit_day", "return_limit_night", "summer_cutout", "system_app_key",
    "system_firmware", "system_hardware", "system_modbus_addr", "system_serial_number",
    "target_dhw", "target_dhw_setback", "target_flow_status", "target_setback_status",
    "temp_outdoor_acc", "temp_reference", "temp_s1_outdoor", "temp_s2_room",
    "temp_s3_flow", "temp_s4_dhw", "temp_s5", "temp_s6", "valve_m1_closing",
    "valve_m1_opening", "valve_m2_closing", "valve_m2_opening", "valve_m3_closing",
    "valve_m3_opening",
)


P330_7_UNIQUE_IDS: Final = (
    "c1_flow_max", "c1_flow_min", "c1_frost", "c1_pump_frost_status",
    "c1_pump_start_status", "c1_return_influence_max", "c1_return_influence_min",
    "c1_room_influence_max", "c1_room_influence_min", "c1_summer_cutout",
    "c1_target_comfort_status", "c1_target_setback_status", "c2_flow_max",
    "c2_flow_min", "c2_frost", "c2_pump_frost_status", "c2_pump_start_status",
    "c2_return_influence_max", "c2_return_influence_min", "c2_room_influence_max",
    "c2_room_influence_min", "c2_summer_cutout", "c2_target_comfort_status",
    "c2_target_setback_status", "flow_target_circuit_1", "flow_target_circuit_2",
    "heat_curve_c1_00", "heat_curve_c1_m05", "heat_curve_c1_m15", "heat_curve_c1_m30",
    "heat_curve_c1_p05", "heat_curve_c1_p15", "heat_curve_c2_00", "heat_curve_c2_m05",
    "heat_curve_c2_m15", "heat_curve_c2_m30", "heat_curve_c2_p05", "heat_curve_c2_p15",
    "heat_curve_slope_c1", "heat_curve_slope_c2", "interval_interval_fast",
    "interval_interval_settings", "interval_interval_temp", "manual_pump_1",
    "manual_pump_2", "manual_pump_3", "manual_valve_m1", "manual_valve_m2",
    "manual_valve_m3", "master_flow_max", "master_flow_min", "master_pump_frost_status",
    "master_pump_start_status", "meter_1_energy", "meter_1_flow", "meter_1_power",
    "meter_1_return", "meter_1_supply", "meter_1_volume", "meter_2_energy",
    "meter_2_flow", "meter_2_power", "meter_2_return", "meter_2_supply",
    "meter_2_volume", "mode_circuit_1", "mode_circuit_2", "move_valve_m1_opening",
    "move_valve_m2_opening", "move_valve_m3_opening", "number_11179", "number_11180",
    "number_12179", "number_12180", "pump_1", "pump_2", "pump_3", "system_app_key",
    "system_app_subtype", "system_app_version", "system_firmware", "system_hardware",
    "system_modbus_addr", "system_serial_number", "temp_eca_a", "temp_outdoor_acc",
    "temp_s13_room", "temp_s14_room", "temp_s1_outdoor", "temp_s3_flow", "temp_s4",
    "temp_s5", "temp_s6", "temp_s7", "temp_s9", "valve_m1_closing", "valve_m1_opening",
    "valve_m2_closing", "valve_m2_opening", "valve_m3_closing", "valve_m3_opening",
)


@pytest.mark.parametrize(
    ("application", "expected"),
    [("a247_1", A247_1_UNIQUE_IDS), ("p330_7", P330_7_UNIQUE_IDS)],
)
async def test_unique_ids_are_stable(hass, setup_entry, application, expected) -> None:
    """Every entity the entry registers, enabled or not, by its unique id."""
    entry = await setup_entry(application)
    registry = er.async_get(hass)
    unique_ids = sorted(
        e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    )
    assert len(unique_ids) == len(set(unique_ids)), "unique ids must be unique"
    assert unique_ids == sorted(f"{entry.entry_id}_{suffix}" for suffix in expected)
