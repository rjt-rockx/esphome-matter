"""A button sends the events of a momentary switch, in the order that the Matter spec requires."""

import time

BUTTON = 8  # endpoint of firmware.yaml

SHORT = {"hold_ms": 100, "gap_ms": 100}
LONG = {"hold_ms": 1500, "gap_ms": 100}
QUIET = 2  # Seconds after which no more events of a sequence should come.

PRESS = ("InitialPress", {"newPosition": 1})
LONG_PRESS = ("LongPress", {"newPosition": 1})
RELEASE = ("ShortRelease", {"previousPosition": 1})
LONG_RELEASE = ("LongRelease", {"previousPosition": 1})


def ongoing(count):
    return (
        "MultiPressOngoing",
        {"newPosition": 1, "currentNumberOfPressesCounted": count},
    )


def complete(count):
    return (
        "MultiPressComplete",
        {"previousPosition": 1, "totalNumberOfPressesCounted": count},
    )


def switch_events(node, since) -> list[tuple[str, dict]]:
    """The events of the button, ordered by event number: reports can arrive out of order."""
    found = {}
    for record in node.records(since):
        if (
            record["kind"] == "event"
            and record["endpoint"] == BUTTON
            and record["cluster"] == "Switch"
        ):
            for event in record["data"]:
                found[int(event["eventNumber"])] = (record["event"], event["data"])
    return [found[number] for number in sorted(found)]


def collect(node, api, since, expected_length, timeout=30):
    """Waits for the events. Events alone don't cause a report before the subscription's maximum interval, so
    change an unrelated attribute to get them sooner."""
    end = time.monotonic() + timeout
    nudge = 0
    while time.monotonic() < end and len(switch_events(node, since)) < expected_length:
        time.sleep(QUIET)
        nudge += 1
        api.action("set_temp", value=30.0 + nudge % 5)
    # Anything that shouldn't be there.
    time.sleep(QUIET)
    api.action("set_temp", value=40.0)
    time.sleep(QUIET)
    return switch_events(node, since)


def press(node, api, expected, count=1, **timing):
    time.sleep(QUIET)  # ends the previous sequence
    mark = node.mark()
    api.action("press_button", count=count, **timing)
    assert collect(node, api, mark, len(expected)) == expected


def test_single_press(node, api):
    press(node, api, [PRESS, RELEASE, complete(1)], **SHORT)


def test_double_press(node, api):
    expected = [PRESS, RELEASE, PRESS, ongoing(2), RELEASE, complete(2)]
    press(node, api, expected, count=2, **SHORT)


def test_long_press(node, api):
    press(node, api, [PRESS, LONG_PRESS, LONG_RELEASE], **LONG)


def test_current_position(node, api):
    time.sleep(QUIET)
    mark = node.mark()
    api.action("press_button", count=1, hold_ms=8000, gap_ms=100)
    assert node.wait_report(BUTTON, "Switch", "CurrentPosition", 1, since=mark)
    assert node.wait_report(
        BUTTON, "Switch", "CurrentPosition", 0, since=mark, timeout=15
    )


def test_more_presses_than_counted(node, api):
    """After more presses than MultiPressMax, the count is 0."""
    expected = [PRESS, RELEASE]
    for count in (2, 3):
        expected += [PRESS, ongoing(count), RELEASE]
    expected += [PRESS, RELEASE, PRESS, RELEASE, complete(0)]
    press(node, api, expected, count=5, **SHORT)


def test_quick_sequences(node, api, device):
    """No event gets lost when presses follow each other quickly."""
    time.sleep(QUIET)
    log = device.log_mark()
    mark = node.mark()
    # Each release and press happen in consecutive loop iterations.
    api.action("press_button", count=10, hold_ms=0, gap_ms=0)
    expected = [PRESS, RELEASE]
    for count in (2, 3):
        expected += [PRESS, ongoing(count), RELEASE]
    expected += [PRESS, RELEASE] * 7 + [complete(0)]
    assert collect(node, api, mark, len(expected)) == expected
    assert not device.log_lines(log, "Failed to send a switch event")
    assert node.read(BUTTON, "Switch", "CurrentPosition") == 0
    # The next sequence starts from zero again.
    press(node, api, [PRESS, RELEASE, complete(1)], **SHORT)
