import esphome.config_validation as cv
import pytest

from components.matter.data_model.device_types import (
    BUTTON_FEATURES,
    DEVICE_TYPES_BY_CONF_KEY,
)


def validate(config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY["generic_switch"].schema())(config)


@pytest.mark.parametrize("config", ["button", {"binary_sensor_id": "button"}])
def test_button(config):
    validated = validate(config)
    assert str(validated["binary_sensor_id"]) == "button"
    assert validated["with_features"] == list(BUTTON_FEATURES)


def test_listed_features_are_not_doubled():
    config = {"binary_sensor_id": "button", "with_features": ["momentary_switch"]}
    assert validate(config)["with_features"] == list(BUTTON_FEATURES)


def test_without_button():
    validated = validate(None)
    assert "binary_sensor_id" not in validated
    assert validated["with_features"] == []
