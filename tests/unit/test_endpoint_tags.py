from esphome.core import ID

from components.matter.const import CONF_CLUSTERS
from components.matter.endpoints import Endpoint, set_endpoint_tags


def tags(configs: dict, full_config: dict) -> dict:
    endpoints = [
        Endpoint(endpoint_id, {CONF_CLUSTERS: {}, **config})
        for endpoint_id, config in configs.items()
    ]
    set_endpoint_tags(endpoints, full_config)
    return {e.endpoint_id: (e.label, e.number) for e in endpoints}


def plug(switch_id: str | None = None) -> dict:
    config = {"switch_id": ID(switch_id)} if switch_id else {}
    return {"on_off_plug_in_unit": config}


def test_tags():
    """Only endpoints that share a device type are tagged, with the name of the entity if there is one."""
    full_config = {
        "switch": [
            {"id": ID("a"), "name": "Desk Lamp"},
            {"id": ID("b"), "name": "é" * 40},
        ],
        "sensor": [{"platform": "x", "temperature": {"id": ID("t"), "name": "Room"}}],
    }
    temperature = {"temperature_sensor": {"temperature": ID("t")}}
    assert tags(
        {1: plug("a"), 2: plug("b"), 3: plug(), 4: temperature}, full_config
    ) == {
        1: ("Desk Lamp", None),
        2: ("é" * 32, None),  # 64 bytes
        3: (None, 1),
        4: (None, None),
    }
    assert tags({1: temperature, 2: temperature}, full_config)[1] == ("Room", None)
