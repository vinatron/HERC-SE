"""Alter/Display's alter on HERC-SE's own SE (hercules tier): bytes stored at a
real address with Hercules' r command, and shown as they are now."""
import pytest

from tests.helpers import until

pytestmark = pytest.mark.hercules


def test_alter_storage(consoles):
    se = consoles("se")
    se.setup_se("0A0001", "2818", "M05")
    C, api = "/api/cpcs/0A0001", se.api
    api.put(C + "/images/ALT1/profile", {"archmode": "z/Arch", "lparnum": "01", "mainsize": 16, "numcpu": 1, "devices": ["0009 3215"]})
    I = C + "/images/ALT1"
    assert api.post(I + "/actions/alter_storage", {"address": "2000", "data": "00"}, ok=(409,))
    api.post(I + "/actions/activate", {})
    assert until(lambda: api.get("/api/cpcs")[0]["images"][0]["state"] == "active", 30)
    r = api.post(I + "/actions/alter_storage", {"address": "2000", "data": "C1C2 C3C4"})
    assert any("C1C2C3C4" in line.replace(" ", "") for line in r["lines"]), r
    shown = api.post(I + "/actions/display", {"what": "storage", "address": "2000", "length": 4})["lines"]
    assert any("C1C2C3C4" in line.replace(" ", "") for line in shown), shown
    for body in ({"address": "2000", "data": "C1C"}, {"address": "XX", "data": "00"}):
        api.post(I + "/actions/alter_storage", body, ok=(400,))
    api.post(I + "/actions/deactivate", {})
