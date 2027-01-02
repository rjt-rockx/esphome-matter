import esphome.config_validation as cv

from components.matter.data_model.device_types import DEVICE_TYPES_BY_CONF_KEY


def validate(config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY["window_covering"].schema())(config)


def test_cover_id():
    assert str(validate("blind")["cover_id"]) == "blind"
    assert str(validate({"cover_id": "blind"})["cover_id"]) == "blind"
    assert "cover_id" not in validate(None)
