"""Both sides changing a light at the same time, and changes during a transition."""

import time

import pytest

LIGHT = 1  # Endpoint of firmware.yaml

REPORT = (
    6  # Seconds until a change has to be visible on the other side. Emulation is slow.
)
QUIET = 3  # Seconds to wait for reports that shouldn't come.


def move_to_level(node, level: int, seconds: float) -> None:
    node.invoke(
        LIGHT,
        "LevelControl",
        "MoveToLevel",
        {
            "level": level,
            "transitionTime": round(seconds * 10),
            "optionsMask": {},
            "optionsOverride": {},
        },
    )


def assert_equal(node, api) -> None:
    state = api.state("test_light")
    assert node.read(LIGHT, "OnOff", "OnOff") == state.state
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == round(
        state.brightness * 254
    )


@pytest.fixture
def light_on(node, api):
    api.light("test_light", state=True, brightness=1.0)
    time.sleep(QUIET)
    assert node.read(LIGHT, "LevelControl", "CurrentLevel") == 254


@pytest.mark.parametrize("brightness", [0.2, 0.9])
def test_change_during_transition(node, api, device, light_on, brightness):
    """The light is changed from ESPHome while Matter fades it: the newest change wins."""
    log = device.log_mark()
    move_to_level(node, 100, 6)
    assert api.wait_state("test_light", lambda s: s.brightness < 0.85, REPORT)
    api.light("test_light", brightness=brightness)
    time.sleep(6 + QUIET)
    assert not device.log_lines(log, "assert failed|Rebooting")
    assert api.state("test_light").brightness == pytest.approx(brightness, abs=0.003)
    assert_equal(node, api)


def test_converges(node, api, light_on):
    """Changes from both sides at once must not leave them in different states."""
    for i in range(10):
        api.light("test_light", state=i % 3 != 0, brightness=0.3 + i / 50)
        node.invoke(LIGHT, "OnOff", "Toggle")
        api.light("test_light", brightness=0.6 + i / 50)
        move_to_level(node, 40 + i, 0)
    time.sleep(2 * QUIET)
    assert_equal(node, api)
