"""What entities do when the device starts."""

import time

LIGHT, SWITCH, BOOT_SWITCH = 1, 2, 9  # endpoints of firmware.yaml

PERSIST = 10  # Seconds after which Matter has certainly stored a level.


def test_startup_attributes_are_unset(node):
    """Otherwise Matter would decide the state after a restart without anyone having asked for it."""
    assert node.read(SWITCH, "OnOff", "StartUpOnOff") is None
    assert node.read(LIGHT, "OnOff", "StartUpOnOff") is None
    assert node.read(LIGHT, "LevelControl", "StartUpCurrentLevel") is None


def test_restore_mode_of_switch(node, api):
    """restore_mode is ALWAYS_ON, and Matter doesn't turn the switch off."""
    assert node.read(BOOT_SWITCH, "OnOff", "OnOff") is True
    assert api.state("test_boot_switch").state is True


def test_restart(node, api, device):
    api.light("test_light", state=True, brightness=0.5)
    api.switch("test_switch", True)
    api.switch("test_boot_switch", False)
    time.sleep(PERSIST)
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == 127
    assert node.read(SWITCH, "OnOff", "OnOff") is True
    assert node.read(BOOT_SWITCH, "OnOff", "OnOff") is False

    device.restart()
    api.reconnect()
    # Matter restores lights.
    assert api.wait_state(
        "test_light", lambda s: s.state and abs(s.brightness - 0.5) < 0.01, 10
    )
    # Switches follow their restore_mode: ALWAYS_OFF and ALWAYS_ON.
    assert api.wait_state("test_switch", lambda s: s.state is False, 10)
    assert api.wait_state("test_boot_switch", lambda s: s.state is True, 10)
    node.reconnect()
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == 127
    assert node.read(SWITCH, "OnOff", "OnOff") is False
    assert node.read(BOOT_SWITCH, "OnOff", "OnOff") is True
