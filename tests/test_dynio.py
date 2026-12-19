"""Dynamic I/O (hercules tier): an IOCDS made active while the CPC runs, as
HCD's ACTIVATE: a device new in it is attached to the running partition (a
guest uses it at once), one gone is detached; a change that needs a
power-on reset (an OSA channel) is refused."""
import re
import subprocess
import time

import pytest

from tests.helpers import hercules_bin, until
from tests.test_hercules import mkprog

pytestmark = pytest.mark.hercules

HEAD = """         ID    MSG1='DYNIO',SYSTEM=(2828,1)
         RESOURCE PARTITION=((CSS(0),(P1,1)))
         CHPID PATH=(CSS(0),05),SHARED,PART=((P1)),TYPE=CNC
         CHPID PATH=(CSS(0),20),SHARED,PART=((P1)),TYPE=FC
         CNTLUNIT CUNUMBR=000C,PATH=((CSS(0),05)),UNIT=3505
         IODEVICE ADDRESS=0009,CUNUMBR=000C,UNIT=3215
         CNTLUNIT CUNUMBR=0A80,PATH=((CSS(0),20)),UNIT=3990,UNITADD=((80,16))
"""
ONE = HEAD + "         IODEVICE ADDRESS=(0A80,1),CUNUMBR=0A80,UNIT=3390,UNITADD=80\n"
TWO = HEAD + "         IODEVICE ADDRESS=(0A80,2),CUNUMBR=0A80,UNIT=3390,UNITADD=80\n"
OSA = TWO + """         CHPID PATH=(CSS(0),F0),SHARED,PART=((P1)),TYPE=OSD
         CNTLUNIT CUNUMBR=0400,PATH=((CSS(0),F0)),UNIT=OSA
         IODEVICE ADDRESS=(0400,3),CUNUMBR=0400,UNIT=OSA
"""


def test_activate_iocds_on_a_running_cpc(consoles, tmp_path):
    se = consoles("se")
    se.setup_se("0B0002", "2828", "H06")
    C, api = "/api/cpcs/0B0002", se.api
    util = hercules_bin().rsplit("/", 1)[0]
    for n in ("a80", "a81"):
        subprocess.run([f"{util}/dasdinit", "-z", str(tmp_path / f"{n}.cckd"), "3390", f"DY0{n.upper()}", "30"],
                       check=True, capture_output=True)
    api.put(C + "/iocp-devmap", {"map": {"0A80": {"file": str(tmp_path / "a80.cckd")}, "0A81": {"file": str(tmp_path / "a81.cckd")}}})
    for slot, src in (("A0", ONE), ("A1", TWO), ("A2", OSA)):
        api.put(f"{C}/iocds/{slot}/source", {"source": src})
        assert api.post(f"{C}/iocds/{slot}/build")["ok"], slot
    api.put(C + "/images/P1/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1, "devices": []})
    api.put(C + "/profiles/reset/DYNRST", {"description": "IOCDS A0", "partitions": ["P1"], "load_delay": 0, "iocds": "A0"})
    api.post(C + "/profiles/assign", {"name": "DYNRST"})
    api.post(C + "/actions/activate", {})
    img = lambda: next(i for i in api.get("/api/cpcs")[0]["images"] if i["name"] == "P1")   # noqa: E731
    assert until(lambda: img()["state"] == "active", 90)
    devs = lambda: {d.get("devnum") for d in api.get(C + "/images/P1/devices", ok=None).get("devices", [])}   # noqa: E731
    assert until(lambda: "0A80" in devs(), 30) and "0A81" not in devs()
    prog = tmp_path / "prog"
    for dev in ("0A80", "0A81"):
        for mode in ("write", "read"):
            mkprog(prog / dev, mode, dev, f"DYNAMIC I/O ON {dev}")

    def run(ins):
        t = time.time()
        api.post(C + "/images/P1/actions/load", {"address": str(ins), "clear": True, "timeout": 60})

        def psw():
            ms = api.get(C + "/images/P1/messages")
            for m in ms if isinstance(ms, list) else ms.get("messages", []):
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ \S{4}(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(psw, 40)
    time.sleep(2)
    assert run(prog / "0A80" / "write.ins") == "600D"
    assert run(prog / "0A81" / "write.ins") == "0BA1"                      # no such device yet

    # A1 adds 0A81: attached to the running partition
    plan = api.get(C + "/iocds/A1/dynamic")
    assert "0A81" in str(plan), plan
    r = api.post(C + "/iocds/A1/dynamic", {})
    assert r["ok"], r
    assert until(lambda: "0A81" in devs(), 30)
    assert run(prog / "0A81" / "write.ins") == "600D"
    assert run(prog / "0A80" / "read.ins") == "600D"                       # 0A80 was not touched
    assert img()["state"] == "active"
    # an OSA channel needs a power-on reset: refused, nothing changed
    r = api.post(C + "/iocds/A2/dynamic", {}, ok=(409,))
    assert not r["ok"] and "0400" in str(r), r
    assert "0400" not in devs()
    # back to A0: 0A81 is detached
    assert api.post(C + "/iocds/A0/dynamic", {})["ok"]
    assert until(lambda: "0A81" not in devs(), 30)
    # gone: no subchannel (0BA1), or one not operational until the channel report is taken (0BA3)
    assert run(prog / "0A81" / "read.ins") in ("0BA1", "0BA3")
    api.post(C + "/images/P1/actions/deactivate", {})
