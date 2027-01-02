#!/usr/bin/env bash
# Run some of Matter's certification scripts against a firmware image in QEMU, see docs/dev/runtime-tests.md.
#
#   sudo tools/qemu/certify.sh path/to/flash.bin
#
# Needs root (for a TAP interface), Docker, iproute2 and dnsmasq. Takes QEMU_DIR and QEMU_TAG like run.sh.
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
FLASH=${1:?usage: $0 flash.bin}
LOGS=$HERE/../../test-artifacts/certification
# The Python test harness of connectedhomeip, commit 8f6d27359d.
IMAGE=ghcr.io/matter-js/chip@sha256:002f1fe86304d3e3ea4994ca3326e1185922c7b043215299edba4837bd41ca5c
TAP=matter-cert
WORK=$(mktemp -d)
QEMU_PID='' DHCP_PID=''

stop_device() {
  [ -n "$QEMU_PID" ] && kill "$QEMU_PID" 2>/dev/null && wait "$QEMU_PID"
  QEMU_PID=''
}

cleanup() {
  stop_device
  docker rm -f matter-cert >/dev/null 2>&1
  [ -n "$DHCP_PID" ] && { kill "$DHCP_PID"; ip link del "$TAP"; }
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Boots a factory-new device and waits until it is ready.
start_device() {
  local log=$1 cmd
  cp "$FLASH" "$WORK/flash.bin" || return 1
  cmd=$(FLASH_IMAGE=$WORK/flash.bin QEMU_NIC=tap,model=open_eth,ifname=$TAP,script=no,downscript=no \
    "$HERE/run.sh" cmd) || return 1
  eval "set -- $cmd"
  "$@" </dev/null >"$log" 2>&1 &
  QEMU_PID=$!
  for _ in $(seq 300); do
    grep -q "Server ready!" "$log" && return 0
    kill -0 "$QEMU_PID" 2>/dev/null || break
    sleep 1
  done
  tail -30 "$log"
  return 1
}

# certify <script> [arguments...]
certify() {
  local script=$1 name=${1%.py} rc result
  shift
  echo "== $name"
  if ! start_device "$LOGS/$name.device.log"; then
    echo "FAIL $name: the device did not boot" | tee -a "$LOGS/summary.txt"
    failed=1
    stop_device
    return
  fi
  # Every run gets a new container, so also a new controller and fabric. The controller uses Avahi for mDNS.
  timeout -k 30 600 docker run --rm --init --name matter-cert --network host "$IMAGE" \
    sh -c 'dbus-daemon --system --fork && avahi-daemon -D && exec python3 "$@"' sh "/src/python_testing/$script" \
    --commissioning-method on-network --discriminator 3840 --passcode 20202021 \
    --paa-trust-store-path /credentials/development/paa-root-certs "$@" </dev/null >"$LOGS/$name.log" 2>&1
  rc=$?
  docker rm -f matter-cert >/dev/null 2>&1
  stop_device
  result=$(grep -ao 'Test results:.*' "$LOGS/$name.log" | tail -1)
  # Everything that was requested has to pass: nothing skipped, and not an empty run.
  if [ "$rc" = 0 ] && grep -qE 'Error 0, Executed ([1-9][0-9]*), Failed 0, Passed \1, Requested \1, Skipped 0' <<<"$result"; then
    echo "PASS $name: $result" | tee -a "$LOGS/summary.txt"
  else
    echo "FAIL $name: exit code $rc, ${result:-no result line}" | tee -a "$LOGS/summary.txt"
    tail -50 "$LOGS/$name.log"
    failed=1
  fi
}

[ -f "$FLASH" ] || { echo "No such image: $FLASH" >&2; exit 2; }
rm -rf "$LOGS" && mkdir -p "$LOGS"
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker pull -q "$IMAGE" || exit 1

# A TAP interface rather than QEMU's user network, because the controller has to find the device with mDNS.
ip tuntap add dev "$TAP" mode tap || exit 1
ip addr add 192.168.5.1/24 dev "$TAP" && ip link set "$TAP" up || { ip link del "$TAP"; exit 1; }
dnsmasq --keep-in-foreground --conf-file=/dev/null --port=0 --interface="$TAP" --bind-interfaces \
  --dhcp-range=192.168.5.2,192.168.5.2 --leasefile-ro --log-facility=- >"$LOGS/dhcp.log" 2>&1 &
DHCP_PID=$!

failed=0
certify TC_DeviceBasicComposition.py
certify TC_DeviceConformance.py
# The test firmware has test vendor values, which these arguments allow.
certify TC_DefaultWarnings.py --bool-arg pixit_allow_test_in_product_name:True \
  pixit_allow_test_in_vendor_name:True pixit_allow_default_vendor_id:True \
  pixit_allow_fixed_label_default_values:True pixit_allow_default_manufacturing_date:True

echo
cat "$LOGS/summary.txt"
exit "$failed"
