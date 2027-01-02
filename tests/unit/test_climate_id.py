import esphome.config_validation as cv
import pytest

from components.matter.data_model.device_types import DEVICE_TYPES_BY_CONF_KEY


def validate(config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY["thermostat"].schema())(config)


def test_short_form():
    assert str(validate("heater")["climate_id"]) == "heater"
    assert str(validate({"climate_id": "heater"})["climate_id"]) == "heater"
    assert "climate_id" not in validate({"with_features": ["heating"]})


@pytest.mark.parametrize("feature", ["heating", "cooling", "auto_mode"])
def test_climate_decides_the_features(feature):
    with pytest.raises(cv.Invalid):
        validate({"climate_id": "heater", "with_features": [feature]})
