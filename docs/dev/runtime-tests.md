# Runtime tests

`tests/runtime` runs real firmware in Espressif's fork of QEMU and uses it from both sides at once: a
[matter.js](https://github.com/matter-js/matter.js) controller commissions the device and sends it commands, and
`aioesphomeapi` changes and reads the ESPHome entities. This finds problems that compiling can't: changes that are echoed
back, updates that get lost, and states that stay different on both sides.

```sh
.venv/bin/python -m pip install esphome==2026.12.3 pytest
(cd tools/harness && npm ci)          # needs Node 22
sudo apt-get install libslirp0 libglib2.0-0
.venv/bin/python -m pytest tests/runtime -v
```

The first run downloads QEMU and builds the firmware, which takes a while. After that, it's only rebuilt when the YAML or
the component changes. UDP port 5540 and TCP port 6053 must be free.

- `tests/runtime/firmware.yaml`: the firmware. Add an entity when a test needs one.
- `tests/runtime/conftest.py`: the fixtures, and the environment variables that change paths and timeouts.
- `tools/harness`: the controller. It can also be used on a real device, see `node tools/harness/src/cli.mjs help`.
- `tools/qemu/run.sh`: builds and boots a config without the tests.

After a test run, the logs of the device and the controller are in `test-artifacts/runtime`.

QEMU only emulates Ethernet. Wi-Fi, Thread and BLE have to be tested on hardware.
