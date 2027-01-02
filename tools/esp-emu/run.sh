#!/usr/bin/env bash
# tools/qemu/run.sh for an ESP32-C6 on Wi-Fi, booted in Espressif's esp-emu (https://github.com/espressif/esp-emulator,
# Apache-2.0). The modes and environment variables are the same. See docs/dev/runtime-tests.md.
#
#   tools/esp-emu/run.sh build|run|test|cmd [yaml]
#
# Environment, besides that of tools/qemu/run.sh:
#   ESP_EMU_DIR  where esp-emu is unpacked     (default: ~/tools/esp-emu, auto-downloaded)
#   BUILD_DIR    build root                    (default: ~/build-esp-emu)
# shellcheck disable=SC2034 # the variables are for the script that is sourced at the end
set -euo pipefail

TOOLS=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ESP_EMU_VERSION=1.7.0
# Of the x86_64 Linux archive. Change it together with the version, see SHA256SUMS of the release.
ESP_EMU_SHA256=1f76d0a7857846cbbb5d2f0c2ab56bc1c3109097722e003b859b9c6b544dc95d
ESP_EMU_NAME=esp-emu-$ESP_EMU_VERSION-x86_64-unknown-linux-gnu
ESP_EMU_DIR=${ESP_EMU_DIR:-$HOME/tools/esp-emu}
export ESP_EMU_DISABLE_AUTOUPDATES=1

fetch_esp_emu() {
  [ -x "$ESP_EMU_DIR/$ESP_EMU_NAME/esp-emu" ] && return 0
  mkdir -p "$ESP_EMU_DIR"
  local archive=$ESP_EMU_DIR/$ESP_EMU_NAME.tar.gz
  echo "Downloading esp-emu $ESP_EMU_VERSION" >&2
  curl -fsSL -o "$archive" \
    "https://github.com/espressif/esp-emulator/releases/download/v$ESP_EMU_VERSION/$ESP_EMU_NAME.tar.gz"
  echo "$ESP_EMU_SHA256  $archive" | sha256sum --check >&2
  tar xzf "$archive" -C "$ESP_EMU_DIR"
}

esp_emu_cmd() {
  # User-mode networking on the built-in access point (the default SSID and password), forwarding the same ports as
  # QEMU does. --save-state writes NVS back into the image when the emulator stops, so that it survives a restart.
  QEMU_CMD=("$ESP_EMU_DIR/$ESP_EMU_NAME/esp-emu" --chip esp32c6 --firmware "$IMAGE" --save-state
    --net "user,net=10.0.2.0/24,hostfwd=udp:127.0.0.1:$MATTER_PORT-:5540,hostfwd=tcp:127.0.0.1:$API_PORT-:6053")
}

FETCH=fetch_esp_emu
EMU_CMD=esp_emu_cmd
EMU_CHIP=esp32c6
EMU_FLASH_FREQ=80m
BUILD_DIR=${BUILD_DIR:-$HOME/build-esp-emu}
DEFAULT_YAML=$TOOLS/../tests/runtime/firmware-esp32c6.yaml
. "$TOOLS/qemu/run.sh"
