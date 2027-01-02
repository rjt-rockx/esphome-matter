import esphome.config_validation as cv
import pytest

from components.matter.data_model.device_types import DEVICE_TYPES_BY_CONF_KEY


def validate(device_type: str, config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY[device_type].schema())(config)


@pytest.mark.parametrize(
    "device_type", ["on_off_plug_in_unit", "mounted_on_off_control"]
)
def test_short_form(device_type):
    assert str(validate(device_type, "relay")["switch_id"]) == "relay"
    assert str(validate(device_type, {"switch_id": "relay"})["switch_id"]) == "relay"
    assert "switch_id" not in validate(device_type, None)


def test_on_off_light_takes_one_entity():
    assert "switch_id" in validate("on_off_light", {"switch_id": "relay"})
    assert "light_id" in validate("on_off_light", {"light_id": "lamp"})
    with pytest.raises(cv.Invalid):
        validate("on_off_light", {"switch_id": "relay", "light_id": "lamp"})
