# Tests

Python 3.14.2 or newer (Home Assistant 2026.11 needs it):

```bash
pip install -r requirements_test.txt
python -m pytest
ruff check custom_components tests
```

## How the tests run

The tests do not need a controller, but they do run against a real Home
Assistant.

* **Home Assistant:** the version in `requirements_test.txt` (the minimum this
  integration supports, see `hacs.json`). The `hass` fixture in
  [`conftest.py`](conftest.py) starts it in a temporary directory with its
  registries, config entries and the real `modbus` integration, and loads this
  integration from the repository as `custom_components.danfoss_ecl310`. Tests
  drive it the way a user does: the config flow through the flow manager,
  setpoints through the `number.set_value` action, values read from the states
  Home Assistant holds.
  `pytest-homeassistant-custom-component`, the usual harness, is not used: it
  trails Home Assistant releases and its current release does not work with
  2026.11.
* **The controller:** the `modbus` integration is used unchanged; only the
  network link at its bottom is replaced by the in-memory `MockModbusConnection`
  from `modbus_connection` (the library the `modbus` integration uses). Every
  connection to `HOST` reaches the same simulated ECL 310, the `controller`
  fixture, which reports application A247.1 (`2060 = 247`, `2061 = 1`). A test
  sets its registers (`controller.holding[11179] = 215`) and asserts what the
  integration read (`controller.read_events`) and wrote (`controller.holding`,
  `controller.on_write`). Any other host does not answer.
* **Deprecated APIs:** a test fails when Home Assistant reports that the
  integration uses an API that is deprecated or will stop working
  ("Detected that custom integration 'danfoss_ecl310' ...").

When a new Home Assistant release is supported, raise `homeassistant` in
`requirements_test.txt` (and the Modbus library versions to what its `modbus`
manifest pins) and run the tests.

## What is covered

| File | What it protects |
| --- | --- |
| `test_device.py` | Decoding of signed and 32-bit registers, grouping of neighbouring registers into one request, behaviour when a block or the whole controller does not answer, signed encoding and range check of writes, the read-back. |
| `test_safety.py` | The write rules: range, step, 16-bit limit, application key / subtype; an unanswered identity register blocks a write. |
| `test_number.py` | The setpoint write path end to end through `number.set_value`: write option off (and switched by the options flow without reload), Home Assistant's and the integration's own value checks, wrong or silent application, Modbus error, value not taken over by the controller, logging with the user; critical setpoints disabled by default; the polling interval sliders and their restore after a reload. |
| `test_sensor.py` | States as Home Assistant shows them: scaling, signed temperatures, status codes as translatable states, firmware formatting, unknown on a failed register, valve movement, device grouping. |
| `test_setup.py` | Entry setup: the three coordinators and their intervals, setpoints polled signed, the controller device (serial, firmware, hardware) and its child devices, retry when the controller is silent or unreachable, entities unavailable on a failed poll, unload and reload, legacy entries. |
| `test_config_flow.py` | Setup only reads; application check; writing off by default; duplicate controllers; reconfigure; the options flow. |
| `test_profiles.py` | Consistency of the register maps: unique keys and addresses, ranges that fit a register, the agreed A247.1 ranges, P330.7 writes only room setpoints, translations complete in every language with the same placeholders. |
| `test_unique_ids.py` | The unique id of every entity in the entity registry, frozen. A renamed key would orphan users' entities, history and automations. |
