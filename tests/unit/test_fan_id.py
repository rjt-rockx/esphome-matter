import esphome.config_validation as cv
import pytest

from components.matter.data_model.device_types import DEVICE_TYPES_BY_CONF_KEY


def validate(config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY["fan"].schema())(config)


def test_short_form():
    assert str(validate("ceiling")["fan_id"]) == "ceiling"
    assert str(validate({"fan_id": "ceiling"})["fan_id"]) == "ceiling"
    assert "fan_id" not in validate(None)


def test_unknown_key():
    with pytest.raises(cv.Invalid):
        validate({"switch_id": "relay"})
