"""The thermostat endpoint stays equal to the ESPHome climate, whichever side changes it."""

import time

from conftest import MatterError
import pytest

THERMOSTAT = 7  # endpoint of firmware.yaml

REPORT = 6  # Seconds until a change has to be visible on the other side.
QUIET = 3  # Seconds to wait for reports that shouldn't come.

OFF, AUTO, COOL, HEAT, DRY = 0, 1, 3, 4, 8  # SystemMode
HEATING, COOLING = "OccupiedHeatingSetpoint", "OccupiedCoolingSetpoint"


def command(api, **kw):
    api._call(api._cli.climate_command, api.entities["test_thermostat"].key, **kw)


def wait_climate(api, pred):
    return api.wait_state("test_thermostat", pred, REPORT)


def read(node, attribute):
    return node.read(THERMOSTAT, "Thermostat", attribute)


def write(node, attribute, value):
    node.write(THERMOSTAT, "Thermostat", attribute, value)


def wait(node, attribute, value, since):
    assert node.wait_report(
        THERMOSTAT, "Thermostat", attribute, value, since=since, timeout=REPORT
    ), f"{attribute} is {read(node, attribute)}, not {value}"


def oscillates(node, attribute, since) -> bool:
    values = node.reports(THERMOSTAT, "Thermostat", attribute, since=since)
    return any(
        a == c and a != b
        for a, b, c in zip(values, values[1:], values[2:], strict=False)
    )


@pytest.fixture
def heating(node, api):
    """Heat/cool thermostat in heat mode, 20 and 25 degrees."""
    command(
        api,
        mode=HEAT_ESPHOME,
        target_temperature_low=20.0,
        target_temperature_high=25.0,
    )
    assert wait_climate(
        api, lambda s: s.mode == HEAT_ESPHOME and s.target_temperature_low == 20
    )
    time.sleep(QUIET)
    assert read(node, "SystemMode") == HEAT


# aioesphomeapi.ClimateMode
OFF_ESPHOME, HEAT_COOL_ESPHOME, COOL_ESPHOME, HEAT_ESPHOME, AUTO_ESPHOME = 0, 1, 2, 3, 6


def test_capabilities(node):
    assert read(node, "ControlSequenceOfOperation") == 4  # CoolingAndHeating
    assert read(node, "AbsMinHeatSetpointLimit") == 1000
    assert read(node, "AbsMaxCoolSetpointLimit") == 3000


@pytest.mark.parametrize(
    ("system_mode", "esphome_mode"),
    [(OFF, OFF_ESPHOME), (COOL, COOL_ESPHOME), (AUTO, HEAT_COOL_ESPHOME)],
)
def test_mode_from_matter(node, api, heating, system_mode, esphome_mode):
    mark = node.mark()
    write(node, "SystemMode", system_mode)
    assert wait_climate(api, lambda s: s.mode == esphome_mode)
    time.sleep(QUIET)
    assert read(node, "SystemMode") == system_mode
    assert not oscillates(node, "SystemMode", mark)


def test_mode_from_esphome(node, api, heating):
    mark = node.mark()
    command(api, mode=COOL_ESPHOME)
    wait(node, "SystemMode", COOL, mark)


def test_unmapped_mode(node, api, heating):
    """ESPHome's auto shows as Matter's auto, which must not turn it into heat_cool."""
    mark = node.mark()
    command(api, mode=AUTO_ESPHOME)
    wait(node, "SystemMode", AUTO, mark)
    write(node, "SystemMode", AUTO)
    write(node, HEATING, 2150)
    assert wait_climate(api, lambda s: s.target_temperature_low == 21.5)
    time.sleep(QUIET)
    assert api.state("test_thermostat").mode == AUTO_ESPHOME


def test_refused_mode(node, api, heating):
    mark = node.mark()
    write(node, "SystemMode", DRY)
    wait(node, "SystemMode", HEAT, mark)
    assert api.state("test_thermostat").mode == HEAT_ESPHOME


def test_setpoints_from_matter(node, api, heating):
    mark = node.mark()
    write(node, HEATING, 2150)
    assert wait_climate(api, lambda s: s.target_temperature_low == 21.5)
    node.invoke(
        THERMOSTAT, "Thermostat", "SetpointRaiseLower", {"mode": 1, "amount": -10}
    )
    assert wait_climate(api, lambda s: s.target_temperature_high == 24)
    time.sleep(QUIET)
    assert (read(node, HEATING), read(node, COOLING)) == (2150, 2400)
    assert api.state("test_thermostat").mode == HEAT_ESPHOME
    assert not oscillates(node, HEATING, mark)
    assert not oscillates(node, COOLING, mark)


def test_setpoints_from_esphome(node, api, heating):
    mark = node.mark()
    command(api, target_temperature_low=17.5, target_temperature_high=27.0)
    wait(node, HEATING, 1750, mark)
    wait(node, COOLING, 2700, mark)


def test_both_setpoints_jump(node, api, heating):
    """Matter moves the old cooling setpoint out of the way, which must not reach the climate."""
    command(api, target_temperature_low=15.0, target_temperature_high=17.0)
    time.sleep(QUIET)
    command(api, target_temperature_low=26.0, target_temperature_high=29.0)
    time.sleep(QUIET)
    state = api.state("test_thermostat")
    assert (state.target_temperature_low, state.target_temperature_high) == (26, 29)
    assert (read(node, HEATING), read(node, COOLING)) == (2600, 2900)


def test_crossing_setpoints(node, api, heating):
    """The climate keeps its setpoints apart in heat_cool, Matter shows the result."""
    command(api, mode=HEAT_COOL_ESPHOME)
    assert wait_climate(api, lambda s: s.mode == HEAT_COOL_ESPHOME)
    write(node, HEATING, 2700)
    assert wait_climate(api, lambda s: s.target_temperature_low == 27)
    time.sleep(QUIET)
    state = api.state("test_thermostat")
    assert state.target_temperature_high >= 27
    assert read(node, HEATING) == 2700
    assert read(node, COOLING) == round(state.target_temperature_high * 100)


def test_out_of_range(node, api, heating):
    with pytest.raises(MatterError):
        write(node, HEATING, 3500)
    with pytest.raises(MatterError):
        write(node, COOLING, 500)
    command(api, target_temperature_high=45.0)
    time.sleep(QUIET)
    state = api.state("test_thermostat")
    assert (state.target_temperature_low, read(node, HEATING)) == (20, 2000)
    assert read(node, COOLING) == round(state.target_temperature_high * 100)


def test_local_temperature(node, api):
    for value, expected in ((21.37, 2137), (float("nan"), None), (18.0, 1800)):
        mark = node.mark()
        api.action("set_room_temperature", value=value)
        wait(node, "LocalTemperature", expected, mark)


def test_converges(node, api, heating):
    """Changes from both sides at once must not leave them in different states."""
    for i in range(10):
        command(api, target_temperature_low=15.0 + i / 2)
        write(node, HEATING, 2000 + i * 10)
        write(node, "SystemMode", (HEAT, COOL, OFF)[i % 3])
        command(api, mode=(COOL_ESPHOME, HEAT_ESPHOME)[i % 2])
    time.sleep(2 * QUIET)
    state = api.state("test_thermostat")
    modes = {OFF_ESPHOME: OFF, HEAT_ESPHOME: HEAT, COOL_ESPHOME: COOL}
    assert read(node, "SystemMode") == modes[state.mode]
    assert read(node, HEATING) == round(state.target_temperature_low * 100)
    assert read(node, COOLING) == round(state.target_temperature_high * 100)
