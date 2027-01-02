"""A cover stays equal to its Window Covering cluster, whichever side moves it.

Matter positions are hundredths of a percent closed, ESPHome's position 1.0 is open.
"""

import time

import pytest

COVER = 4  # endpoint of firmware.yaml
CLUSTER = "WindowCovering"
CURRENT = "CurrentPositionLiftPercent100ths"
TARGET = "TargetPositionLiftPercent100ths"

MOVE = 20  # Seconds for a move of the slow cover, which takes 5 s from end to end.
QUIET = 3  # Seconds to wait for reports that shouldn't come.


def read(node, attribute):
    return node.read(COVER, CLUSTER, attribute)


def status(value) -> tuple[int, int]:
    """Global and lift field of OperationalStatus: 0 stopped, 1 opening, 2 closing."""
    if isinstance(value, dict):
        return value.get("global", 0), value.get("lift", 0)
    return value & 3, value >> 2 & 3


STOPPED, OPENING, CLOSING = (0, 0), (1, 1), (2, 2)


def wait_position(node, api, position: float, timeout: float = MOVE):
    """Wait until both sides have stopped at `position`, a Matter position."""
    assert api.wait_state(
        "test_cover",
        lambda s: (
            s.current_operation == 0 and abs(s.position - (1 - position / 1e4)) < 0.001
        ),
        timeout,
    ), api.state("test_cover")
    time.sleep(QUIET)
    assert read(node, CURRENT) == position
    assert read(node, TARGET) == position
    assert status(read(node, "OperationalStatus")) == STOPPED


def monotonic(values: list) -> bool:
    return values in (sorted(values), sorted(values, reverse=True))


def commands(device, since: int) -> list[str]:
    return device.log_lines(since, "cover moves to")


@pytest.fixture
def cover_open(node, api):
    api.action("set_cover_refuse", refuse=False)
    api.cover("test_cover", position=1.0, tilt=1.0)
    wait_position(node, api, 0)


def test_cover_from_matter(node, api, device, cover_open):
    log, mark = device.log_mark(), node.mark()
    node.invoke(COVER, CLUSTER, "GoToLiftPercentage", {"liftPercent100thsValue": 5000})
    assert node.wait_report(
        COVER, CLUSTER, "OperationalStatus", lambda v: status(v) == CLOSING, since=mark
    )
    wait_position(node, api, 5000)
    # One command reaches the cover once, and nothing goes back and forth.
    assert len(commands(device, log)) == 1
    assert node.reports(COVER, CLUSTER, TARGET, since=mark) == [5000]
    assert monotonic(node.reports(COVER, CLUSTER, CURRENT, since=mark))

    node.invoke(COVER, CLUSTER, "DownOrClose")
    wait_position(node, api, 10000)
    node.invoke(COVER, CLUSTER, "UpOrOpen")
    wait_position(node, api, 0)
    assert len(commands(device, log)) == 3


def test_cover_from_esphome(node, api, device, cover_open):
    mark = node.mark()
    api.cover("test_cover", position=0.0)
    assert node.wait_report(
        COVER, CLUSTER, "OperationalStatus", lambda v: status(v) == CLOSING, since=mark
    )
    assert node.wait_report(COVER, CLUSTER, TARGET, 10000, since=mark)
    wait_position(node, api, 10000)
    assert monotonic(node.reports(COVER, CLUSTER, CURRENT, since=mark))
    assert node.reports(COVER, CLUSTER, TARGET, since=mark) == [10000]

    mark = node.mark()
    api.cover("test_cover", position=0.7)
    assert node.wait_report(
        COVER, CLUSTER, "OperationalStatus", lambda v: status(v) == OPENING, since=mark
    )
    wait_position(node, api, 3000)


def test_cover_esphome_overrides_matter(node, api, device, cover_open):
    """The cover can be sent elsewhere while it moves to a target of Matter."""
    mark = node.mark()
    node.invoke(COVER, CLUSTER, "GoToLiftPercentage", {"liftPercent100thsValue": 5000})
    assert node.wait_report(COVER, CLUSTER, CURRENT, lambda v: v > 0, since=mark)
    api.cover("test_cover", position=0.0)
    wait_position(node, api, 10000)


def test_cover_stop(node, api, device, cover_open):
    log, mark = device.log_mark(), node.mark()
    node.invoke(COVER, CLUSTER, "DownOrClose")
    assert node.wait_report(
        COVER, CLUSTER, CURRENT, lambda v: v >= 2000, since=mark, timeout=MOVE
    )
    node.invoke(COVER, CLUSTER, "StopMotion")
    assert api.wait_state("test_cover", lambda s: s.current_operation == 0, MOVE)
    time.sleep(QUIET)
    position = read(node, CURRENT)
    assert 2000 <= position < 10000
    wait_position(node, api, position)
    assert len(commands(device, log)) == 1


def test_cover_refuses_command(node, api, device, cover_open):
    """Matter must not keep showing a target that the cover didn't accept."""
    api.action("set_cover_refuse", refuse=True)
    log = device.log_mark()
    node.invoke(COVER, CLUSTER, "DownOrClose")
    assert device.wait_log("cover command refused", since=log)
    time.sleep(QUIET)
    wait_position(node, api, 0)


def test_cover_tilt(node, api, device, cover_open):
    log = device.log_mark()
    node.invoke(COVER, CLUSTER, "GoToTiltPercentage", {"tiltPercent100thsValue": 3000})
    assert api.wait_state("test_cover", lambda s: abs(s.tilt - 0.7) < 0.001, MOVE)
    time.sleep(QUIET)
    assert read(node, "CurrentPositionTiltPercent100ths") == 3000
    assert read(node, "TargetPositionTiltPercent100ths") == 3000
    assert status(read(node, "OperationalStatus")) == STOPPED
    assert not commands(device, log)

    # UpOrOpen and DownOrClose move lift and tilt.
    node.invoke(COVER, CLUSTER, "DownOrClose")
    wait_position(node, api, 10000)
    assert api.state("test_cover").tilt == 0
    assert read(node, "TargetPositionTiltPercent100ths") == 10000
