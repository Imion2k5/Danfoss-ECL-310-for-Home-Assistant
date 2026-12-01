# Tests

```bash
pip install -r requirements_test.txt
python -m pytest
ruff check custom_components tests
```

## How the tests run

The tests do not need a controller or a Home Assistant installation.

* **Controller:** the in-memory `MockModbusUnit` from `modbus_connection` (the
  library Home Assistant's Modbus integration uses). A test sets the
  controller's registers (`unit.holding[11179] = 215`) and asserts what the
  integration read (`unit.read_events`) and wrote (`unit.holding`, `unit.on_write`).
  The `unit` fixture is an ECL 310 on unit 254 that reports application A247.1
  (`2060 = 247`, `2061 = 1`).
* **Home Assistant:** a small stand-in in [`ha_stub.py`](ha_stub.py). The
  integration needs Home Assistant 2026.11, which cannot be relied on to be
  installable in CI, so only the behaviour the integration depends on is
  modelled (exceptions with translation keys, config flow results,
  coordinators, entity base classes). The stand-in does **not** catch a change in
  Home Assistant's own API; check a new Home Assistant release on a real install.

## What is covered

| File | What it protects |
| --- | --- |
| `test_device.py` | Decoding of signed and 32-bit registers, grouping of neighbouring registers into one request, behaviour when a block or the whole controller does not answer, signed encoding and range check of writes, the read-back. |
| `test_safety.py` | The write rules: range, step, 16-bit limit, application key / subtype; an unanswered identity register blocks a write. |
| `test_number.py` | The setpoint write path end to end: write option off, invalid values, wrong or silent application, Modbus error, value not taken over by the controller, logging; critical setpoints disabled by default; the polling interval sliders. |
| `test_sensor.py` | Scaling, signed temperatures, status codes as translatable states, firmware formatting, valve movement, device grouping. |
| `test_setup.py` | Entry setup: the three coordinators and their intervals, setpoints polled signed, device registry entry (serial, firmware, hardware), child devices, retry when the controller is silent, unload, legacy entries. |
| `test_config_flow.py` | Setup only reads; application check; writing off by default; duplicate controllers; reconfigure; the options flow. |
| `test_profiles.py` | Consistency of the register maps: unique keys and addresses, ranges that fit a register, the agreed A247.1 ranges, P330.7 writes only room setpoints, translations complete in every language with the same placeholders. |
| `test_unique_ids.py` | The unique id of every entity, frozen. A renamed key would orphan users' entities, history and automations. |
