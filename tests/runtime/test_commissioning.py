"""Pairing the device again after the last controller removed it."""

import contextlib

from conftest import MatterError


def test_pair_again_after_removal(node, api, device):
    index = node.read(0, "OperationalCredentials", "CurrentFabricIndex")
    log = device.log_mark()
    # The session closes together with the fabric, sometimes before the response has arrived.
    with contextlib.suppress(MatterError):
        node.invoke(0, "OperationalCredentials", "RemoveFabric", {"fabricIndex": index})
    assert device.wait_log("Fabric removed", log, 30)
    assert device.wait_log("Commissioning window opened", log, 30)

    node.forget()
    node.commission()
    node.start()
    node.subscribe()

    mark = node.mark()
    api.action("set_temp", value=21.5)
    assert node.wait_report(
        3,
        "TemperatureMeasurement",
        "MeasuredValue",
        lambda v: v == 2150,
        since=mark,
        timeout=60,
    )
