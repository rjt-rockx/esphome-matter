"""A 3-speed ESPHome fan and the Fan Control cluster stay equal, whichever side changes them."""

import time

import pytest

FAN = 6  # endpoint of firmware.yaml

REPORT = (
    6  # Seconds until a change has to be visible on the other side. Emulation is slow.
)
QUIET = 3  # Seconds to wait for reports that shouldn't come.

OFF, LOW, MEDIUM, HIGH, ON = range(5)  # FanMode


def oscillates(values: list) -> bool:
    return any(
        a == c and a != b
        for a, b, c in zip(values, values[1:], values[2:], strict=False)
    )


def read(node, attribute):
    return node.read(FAN, "FanControl", attribute)


def write(node, attribute, value):
    node.write(FAN, "FanControl", attribute, value)


def drive(node):
    """FanMode, PercentSetting, PercentCurrent, SpeedSetting and SpeedCurrent."""
    return tuple(
        read(node, a)
        for a in (
            "FanMode",
            "PercentSetting",
            "PercentCurrent",
            "SpeedSetting",
            "SpeedCurrent",
        )
    )


def command(api, **kw):
    api._call(api._cli.fan_command, api.entities["test_fan"].key, **kw)


def wait_fan(api, state, speed=None):
    return api.wait_state(
        "test_fan",
        lambda s: s.state is state and (speed is None or s.speed_level == speed),
        REPORT,
    )


@pytest.fixture
def fan_off(node, api):
    api.action("set_refuse", refuse=False)
    command(api, state=False, oscillating=False, direction=0)
    assert wait_fan(api, False)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)


def test_features(node):
    assert read(node, "SpeedMax") == 3
    assert read(node, "FanModeSequence") == 0  # Off, Low, Medium, High


@pytest.mark.parametrize(
    "mode,speed,percent,current",
    [(LOW, 1, 33, 33), (MEDIUM, 2, 66, 66), (HIGH, 3, 100, 100), (ON, 3, 100, 100)],
)
def test_mode_from_matter(node, api, device, fan_off, mode, speed, percent, current):
    log = device.log_mark()
    write(node, "FanMode", mode)
    assert wait_fan(api, True, speed)
    time.sleep(QUIET)
    # FanMode=On means the highest speed.
    assert drive(node) == (min(mode, HIGH), percent, current, speed, speed)
    # One write changes three linked attributes, but is a single call.
    assert len(device.log_lines(log, "fan published")) == 1

    write(node, "FanMode", OFF)
    assert wait_fan(api, False)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)


@pytest.mark.parametrize(
    "percent,speed,mode,current",
    [
        (1, 1, LOW, 33),
        (33, 1, LOW, 33),
        (34, 2, MEDIUM, 66),
        (50, 2, MEDIUM, 66),
        (66, 2, MEDIUM, 66),
        (67, 3, HIGH, 100),
    ],
)
def test_percent_from_matter(node, api, fan_off, percent, speed, mode, current):
    mark = node.mark()
    write(node, "PercentSetting", percent)
    assert wait_fan(api, True, speed)
    time.sleep(QUIET)
    # The written percentage stays, PercentCurrent is the actual speed.
    assert drive(node) == (mode, percent, current, speed, speed)
    assert not oscillates(node.reports(FAN, "FanControl", "PercentSetting", since=mark))

    write(node, "PercentSetting", 0)
    assert wait_fan(api, False)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)


def test_speed_from_matter(node, api, device, fan_off):
    log = device.log_mark()
    write(node, "SpeedSetting", 2)
    assert wait_fan(api, True, 2)
    time.sleep(QUIET)
    assert drive(node) == (MEDIUM, 66, 66, 2, 2)
    assert len(device.log_lines(log, "fan published")) == 1

    write(node, "SpeedSetting", 0)
    assert wait_fan(api, False)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)


def test_from_esphome(node, api, fan_off):
    mark = node.mark()
    command(api, state=True, speed_level=1)
    assert node.wait_report(
        FAN, "FanControl", "SpeedCurrent", 1, since=mark, timeout=REPORT
    )
    time.sleep(QUIET)
    assert drive(node) == (LOW, 33, 33, 1, 1)
    command(api, speed_level=3)
    time.sleep(QUIET)
    assert drive(node) == (HIGH, 100, 100, 3, 3)
    command(api, state=False)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)


def test_esphome_replaces_written_percent(node, api, fan_off):
    write(node, "PercentSetting", 50)
    assert wait_fan(api, True, 2)
    command(api, speed_level=3)
    time.sleep(QUIET)
    assert drive(node) == (HIGH, 100, 100, 3, 3)


def test_oscillation_and_direction(node, api, fan_off):
    write(node, "RockSetting", {"rockLeftRight": True})
    write(node, "AirflowDirection", 1)
    assert api.wait_state(
        "test_fan", lambda s: s.oscillating and s.direction == 1, REPORT
    )
    # Neither of them turns the fan on.
    assert api.state("test_fan").state is False

    mark = node.mark()
    command(api, oscillating=False, direction=0)
    assert node.wait_report(
        FAN, "FanControl", "AirflowDirection", 0, since=mark, timeout=REPORT
    )
    time.sleep(QUIET)
    assert not any(read(node, "RockSetting").values())


def test_refused_command(node, api, device, fan_off):
    """Matter must not keep showing a state that the fan didn't accept."""
    api.action("set_refuse", refuse=True)
    log = device.log_mark()
    write(node, "FanMode", HIGH)
    assert device.wait_log("fan refused", since=log, timeout=REPORT)
    time.sleep(QUIET)
    assert drive(node) == (OFF, 0, 0, 0, 0)
    api.action("set_refuse", refuse=False)


def test_converges(node, api, fan_off):
    """Changes from both sides at once must not leave them in different states."""
    for i in range(12):
        command(api, state=True, speed_level=1 + i % 3)
        write(node, "PercentSetting", (i * 29) % 101)
    time.sleep(2 * QUIET)
    state = api.state("test_fan")
    mode, percent, current, setting, speed = drive(node)
    if state.state:
        assert (setting, speed) == (state.speed_level, state.speed_level)
        assert current == state.speed_level * 100 // 3
        assert mode == state.speed_level
        assert -(-3 * percent // 100) == state.speed_level
    else:
        assert (mode, percent, current, setting, speed) == (OFF, 0, 0, 0, 0)
