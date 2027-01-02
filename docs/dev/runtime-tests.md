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

- `tests/runtime/common.yaml`: the firmware. Add an entity when a test needs one. `firmware.yaml` and
  `firmware-esp32c6.yaml` add the board and network of each target.
- `tests/runtime/conftest.py`: the fixtures, and the environment variables that change paths and timeouts.
- `tools/harness`: the controller. It can also be used on a real device, see `node tools/harness/src/cli.mjs help`.
- `tools/qemu/run.sh`: builds and boots a config without the tests.

After a test run, the logs of the device and the controller are in `test-artifacts/runtime`.

QEMU only emulates Ethernet.

## ESP32-C6 over Wi-Fi

The same tests also run on an ESP32-C6 that connects to Wi-Fi, in Espressif's
[esp-emu](https://github.com/espressif/esp-emulator) (Apache-2.0, x86_64 Linux here):

```sh
RUNTIME_TARGET=esp32c6 .venv/bin/python -m pytest tests/runtime -v
```

`tools/esp-emu/run.sh` takes the place of `tools/qemu/run.sh`. It downloads a pinned version of esp-emu and verifies its
checksum. No root is needed: the device joins an access point that esp-emu emulates, and esp-emu's user-mode networking
forwards the same two ports as QEMU does, so the controller reaches the device at 127.0.0.1.

Over QEMU, this adds the RISC-V build that most boards use, ESP-IDF's Wi-Fi driver and connection, and Matter sharing the
Wi-Fi stack and mDNS with ESPHome. It doesn't prove anything about the radio (range, loss, retries, power save), about
timing, or about coexistence with BLE or Thread. It also doesn't cover commissioning over BLE, mDNS discovery or IPv6,
since the controller connects to a given IPv4 address. Thread, BLE and the rest have to be tested on hardware.

esp-emu relays the mDNS of the device, so it may be visible on your network while the tests run.

## Certification scripts

`tools/qemu/certify.sh` runs three of Matter's certification scripts from connectedhomeip against the firmware. CI runs
it after the runtime tests in QEMU, on the same image.

- `TC_DeviceBasicComposition`: the structure of the data model, such as descriptors, tags and global attributes.
- `TC_DeviceConformance`: whether endpoints have the clusters, features and elements that their device types require.
- `TC_DefaultWarnings`: values that were left at their defaults.

It needs Linux, root, Docker, iproute2 and dnsmasq (`sudo apt-get install iproute2 dnsmasq-base`), and IPv6 enabled in
the kernel. While it runs, it adds the network interface `matter-cert` with the subnet `192.168.5.0/24`.

```sh
PATH=$PWD/.venv/bin:$PATH tools/qemu/run.sh build    # the image of the runtime tests
sudo QEMU_DIR="$HOME/tools/qemu/x/qemu" tools/qemu/certify.sh ~/build-qemu/firmware/flash.bin
```

Every script gets a factory-new device. A script only passes if all its tests pass and none are skipped. The logs are
in `test-artifacts/certification`.
