"""Entities stay equal to their Matter attributes, whichever side changes them."""

import time

import pytest

LIGHT, SWITCH, TEMPERATURE = 1, 2, 3  # endpoints of firmware.yaml

REPORT = (
    6  # Seconds until a change has to be visible on the other side. Emulation is slow.
)
QUIET = 3  # Seconds to wait for reports that shouldn't come.


def oscillates(values: list) -> bool:
    """Whether the reports went back and forth, which means that a change was echoed."""
    return any(
        a == c and a != b
        for a, b, c in zip(values, values[1:], values[2:], strict=False)
    )


def test_brightness_at_first_start(node, api):
    """A light that was never used must not turn on at the lowest level. Runs before the light is changed."""
    assert api.state("test_light").brightness == 1
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == 254


@pytest.fixture
def switch_off(node, api):
    api.action("set_refuse", refuse=False)
    api.switch("test_switch", False)
    assert api.wait_state("test_switch", lambda s: s.state is False, REPORT)
    time.sleep(QUIET)
    assert node.read(SWITCH, "OnOff", "OnOff") is False


def test_switch_from_matter(node, api, switch_off):
    mark = node.mark()
    node.invoke(SWITCH, "OnOff", "On")
    assert api.wait_state("test_switch", lambda s: s.state is True, REPORT)
    time.sleep(QUIET)
    assert node.reports(SWITCH, "OnOff", "OnOff", since=mark)[-1] is True
    assert not oscillates(node.reports(SWITCH, "OnOff", "OnOff", since=mark))


def test_switch_from_esphome(node, api, switch_off):
    mark = node.mark()
    api.switch("test_switch", True)
    assert node.wait_report(SWITCH, "OnOff", "OnOff", True, since=mark, timeout=REPORT)


def test_switch_refuses_command(node, api, device, switch_off):
    """Matter must not keep showing a state that the switch didn't accept."""
    api.action("set_refuse", refuse=True)
    log = device.log_mark()
    node.invoke(SWITCH, "OnOff", "On")
    assert device.wait_log("turn_on refused", since=log, timeout=REPORT)
    time.sleep(QUIET)
    assert node.read(SWITCH, "OnOff", "OnOff") is False


def test_switch_converges(node, api, switch_off):
    """Changes from both sides at once must not leave them in different states."""
    for _ in range(20):
        api.switch("test_switch", not api.state("test_switch").state)
        node.invoke(SWITCH, "OnOff", "Toggle")
    time.sleep(2 * QUIET)
    assert node.read(SWITCH, "OnOff", "OnOff") == api.state("test_switch").state


def test_light(node, api):
    api.light("test_light", state=False)
    time.sleep(QUIET)
    mark = node.mark()
    node.invoke(LIGHT, "OnOff", "On")
    node.invoke(
        LIGHT,
        "LevelControl",
        "MoveToLevel",
        {"level": 128, "transitionTime": 0, "optionsMask": {}, "optionsOverride": {}},
    )
    assert api.wait_state(
        "test_light", lambda s: s.state and abs(s.brightness - 0.5) < 0.01, REPORT
    )
    time.sleep(QUIET)
    assert not oscillates(node.reports(LIGHT, "OnOff", "OnOff", since=mark))
    assert not oscillates(
        node.reports(LIGHT, "LevelControl", "CurrentLevel", since=mark)
    )

    api.light("test_light", state=False)
    assert node.wait_report(LIGHT, "OnOff", "OnOff", False, since=mark, timeout=REPORT)


def test_light_transition(node, api):
    """A transition has to keep up: writing the level to flash on every step made it many times too slow."""
    api.light("test_light", state=True, brightness=1.0)
    assert node.wait_report(LIGHT, "LevelControl", "CurrentLevel", 254, timeout=REPORT)
    time.sleep(QUIET)
    node.invoke(
        LIGHT,
        "LevelControl",
        "MoveToLevel",
        {"level": 100, "transitionTime": 30, "optionsMask": {}, "optionsOverride": {}},
    )
    # 154 steps in 3 s. Leaves room for a loaded machine, but not for a flash write per step.
    assert api.wait_state(
        "test_light", lambda s: abs(s.brightness - 100 / 254) < 0.002, timeout=20
    )
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == 100
    api.light("test_light", state=False)


def test_sensor_burst(node, api, device):
    """The last one of many quick updates has to arrive."""
    log = device.log_mark()
    api.action_burst(
        "set_temp", [{"value": 20 + i / 10} for i in range(49)] + [{"value": 19.0}]
    )
    time.sleep(QUIET)
    assert node.read(TEMPERATURE, "TemperatureMeasurement", "MeasuredValue") == 1900
    assert not device.log_lines(log, "Failed to schedule")


def test_names(node):
    """Endpoints with the same device type are told apart by the name of their entity."""
    for endpoint, name in ((SWITCH, "Test Switch"), (9, "Test Boot Switch")):
        (tag,) = node.read(endpoint, "Descriptor", "TagList")
        assert tag["label"] == name
