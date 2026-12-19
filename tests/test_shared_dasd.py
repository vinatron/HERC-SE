"""The HMC's Shared DASD Server across CPCs (hercules tier): one volume is
device 0C00 of a partition on each of two CPCs; a guest on the first writes
it, a guest on the second reads what was written."""
import re
import time

import pytest

from tests.helpers import until

pytestmark = pytest.mark.hercules


def _run(se, C, img, ins):
    t = time.time()
    se.api.post(f"{C}/images/{img}/actions/load", {"address": str(ins), "clear": True, "timeout": 60})

    def psw():
        ms = se.api.get(f"{C}/images/{img}/messages")
        for m in ms if isinstance(ms, list) else ms.get("messages", []):
            g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ \S{4}(\w{4})", m["text"])
            if g:
                return g.group(1)
    return until(psw, 40)


def test_shared_dasd_server_across_cpcs(consoles, tmp_path):
    from tests.test_hercules import mkprog
    hmc, se1, se2 = consoles("hmc"), consoles("se"), consoles("se")
    hmc.setup_hmc()
    for se, serial in ((se1, "0C0003"), (se2, "0C0004")):
        se.setup_se(serial)
        hmc.logon("ACSADMIN").post("/api/se-definitions", {"url": se.url, "token": se.config()["api_token"], "name": serial})
    sp = hmc.logon("SYSPROG")
    assert until(lambda: len([c for c in sp.get("/api/cpcs") if c["se"]["reachable"]]) == 2, 30)
    sp.post("/api/shared-dasd/volumes", {"name": "shr.cckd", "devtype": "3390", "model": "3", "volser": "SHR001"})
    sp.put("/api/shared-dasd", {"autostart": True, "devices": [
        {"devnum": "0C00", "type": "3390", "file": "shr.cckd", "description": "both CPCs",
         "partitions": ["0C0003.GUEST", "0C0004.GUEST"]}]})
    sp.post("/api/shared-dasd/start")
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        mkprog(prog, f"{mode}:s", "0C00", "SHARED BY TWO CPCS")
    for se, serial in ((se1, "0C0003"), (se2, "0C0004")):
        C = f"/api/cpcs/{serial}"
        se.api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                                 "devices": ["0009 3215"]})
        se.api.post(C + "/images/GUEST/actions/activate", {})
        assert until(lambda: next(i for i in se.api.get("/api/cpcs")[0]["images"] if i["name"] == "GUEST")["state"] == "active", 60)
        assert until(lambda: any(d.get("devnum") == "0C00" for d in se.api.get(C + "/images/GUEST/devices", ok=None).get("devices", [])), 30), \
            "the shared device is not in the partition"
    time.sleep(2)
    assert _run(se2, "/api/cpcs/0C0004", "GUEST", prog / "read-s.ins") in ("0BA4", "0BA5")   # not written yet
    assert _run(se1, "/api/cpcs/0C0003", "GUEST", prog / "write-s.ins") == "600D"
    assert _run(se2, "/api/cpcs/0C0004", "GUEST", prog / "read-s.ins") == "600D"
    state = sp.get("/api/shared-dasd")
    assert state.get("running") or state.get("state") in ("running", "Running"), state
    for se, serial in ((se1, "0C0003"), (se2, "0C0004")):
        se.api.post(f"/api/cpcs/{serial}/images/GUEST/actions/deactivate", {})
    sp.post("/api/shared-dasd/stop", ok=None)
