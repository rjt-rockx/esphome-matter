import esphome.config_validation as cv
import pytest

from components.matter.const import CONF_CLUSTERS, CONF_WITH_FEATURES
from components.matter.data_model.device_types import DEVICE_TYPES_BY_CONF_KEY
from components.matter.endpoints import Endpoint


def validate(config):
    return cv.Schema(DEVICE_TYPES_BY_CONF_KEY["door_lock"].schema())(config)


def resolve(door_lock: dict) -> None:
    Endpoint(1, {CONF_CLUSTERS: {}, "door_lock": door_lock}).resolve()


def test_short_form():
    assert str(validate("front_door")["lock_id"]) == "front_door"
    assert str(validate({"lock_id": "front_door"})["lock_id"]) == "front_door"
    assert "lock_id" not in validate(None)


def test_bound_lock_has_no_features():
    """A bound lock must not advertise PINs, which it couldn't check."""
    features = [
        feature.conf_key
        for feature in DEVICE_TYPES_BY_CONF_KEY["door_lock"].get_features()
    ]
    resolve({"lock_id": "front_door"})
    for feature in features:
        with pytest.raises(cv.Invalid):
            resolve({"lock_id": "front_door", CONF_WITH_FEATURES: [feature]})
