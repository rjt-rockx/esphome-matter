"""The Door Lock cluster follows the lock, and never claims more than the lock does."""

import time

from conftest import MatterError
import pytest
from test_entities import QUIET, REPORT, oscillates

LOCK = 5  # Endpoint of firmware.yaml

# LockState of the Door Lock cluster
NOT_FULLY_LOCKED, LOCKED, UNLOCKED = 0, 1, 2
# LockState of the ESPHome API
API_LOCKED, API_UNLOCKED = 1, 2


def lock_state(node):
    return node.read(LOCK, "DoorLock", "LockState")


def lock_runs(device, since=0):
    """How often the lock was told to lock or unlock."""
    return device.log_lines(since, "lock_action run|unlock_action run|lock refused")


@pytest.fixture
def unlocked(node, api):
    api.action("set_lock_refuse", refuse=False)
    api.lock("test_lock", False)
    assert api.wait_state("test_lock", lambda s: s.state == API_UNLOCKED, REPORT)
    time.sleep(QUIET)
    assert lock_state(node) == UNLOCKED


def test_boot_only_reports(node, device):
    """The state from before Matter started is reported, without operating the lock."""
    assert lock_state(node) == UNLOCKED
    assert not lock_runs(device)


def test_lock_from_matter(node, api, device, unlocked):
    mark = node.mark()
    log = device.log_mark()
    node.invoke(LOCK, "DoorLock", "LockDoor")
    assert api.wait_state("test_lock", lambda s: s.state == API_LOCKED, REPORT)
    assert node.wait_report(LOCK, "DoorLock", "LockState", LOCKED, mark, REPORT)
    event = node.wait_event(LOCK, "DoorLock", "LockOperation", mark, REPORT)
    assert event and event[0]["data"]["lockOperationType"] == 0  # Lock
    time.sleep(QUIET)
    assert not oscillates(node.reports(LOCK, "DoorLock", "LockState", since=mark))
    # The command isn't echoed back to the lock.
    assert len(lock_runs(device, log)) == 1

    mark = node.mark()
    node.invoke(LOCK, "DoorLock", "UnlockDoor")
    assert api.wait_state("test_lock", lambda s: s.state == API_UNLOCKED, REPORT)
    assert node.wait_report(LOCK, "DoorLock", "LockState", UNLOCKED, mark, REPORT)


def test_lock_from_esphome(node, api, unlocked):
    mark = node.mark()
    api.lock("test_lock", True)
    assert node.wait_report(LOCK, "DoorLock", "LockState", LOCKED, mark, REPORT)


def test_lock_refuses_command(node, api, device, unlocked):
    """Matter must never show a lock as locked when it isn't."""
    api.action("set_lock_refuse", refuse=True)
    mark = node.mark()
    log = device.log_mark()
    node.invoke(LOCK, "DoorLock", "LockDoor")
    assert device.wait_log("lock refused", since=log, timeout=REPORT)
    time.sleep(QUIET)
    assert lock_state(node) == UNLOCKED
    assert LOCKED not in node.reports(LOCK, "DoorLock", "LockState", since=mark)


def test_lock_rejects_pin(node, device, unlocked):
    """PINs aren't supported, so one that can't be checked must not be accepted."""
    log = device.log_mark()
    with pytest.raises(MatterError):
        node.invoke(LOCK, "DoorLock", "LockDoor", {"pinCode": "hex:31323334"})
    time.sleep(QUIET)
    assert not lock_runs(device, log)
    assert lock_state(node) == UNLOCKED


def test_lock_jammed(node, api, unlocked):
    api.lock("test_lock", True)
    time.sleep(QUIET)
    mark = node.mark()
    api.action("jam_lock")
    assert node.wait_report(
        LOCK, "DoorLock", "LockState", NOT_FULLY_LOCKED, mark, REPORT
    )
    assert lock_state(node) == NOT_FULLY_LOCKED


def test_lock_in_transition_is_not_locked(node, api, unlocked):
    mark = node.mark()
    api.action("start_locking")
    assert node.wait_report(
        LOCK, "DoorLock", "LockState", NOT_FULLY_LOCKED, mark, REPORT
    )
    time.sleep(QUIET)
    assert LOCKED not in node.reports(LOCK, "DoorLock", "LockState", since=mark)
