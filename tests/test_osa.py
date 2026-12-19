"""OSA channels (hercules tier): a partition with a QDIO OSA (Hercules QETH)
and a non-QDIO one (LCS): the SE's OSA status, the cards' details, their
OATs (Display OAT) and OSA/SF's configuration of the LCS channel. Needs
/dev/net/tun and root, or a setuid hercifc (for the tap interfaces)."""
import os
import stat
import subprocess

import pytest

from tests.helpers import hercules_bin, until

pytestmark = pytest.mark.hercules


def _can_make_taps() -> bool:
    if not os.path.exists("/dev/net/tun"):
        return False
    hercifc = os.path.join(os.path.dirname(hercules_bin()), "hercifc")
    return os.geteuid() == 0 or (os.path.exists(hercifc) and os.stat(hercifc).st_mode & stat.S_ISUID != 0)


@pytest.mark.skipif(not _can_make_taps(), reason="needs /dev/net/tun and root or a setuid hercifc")
def test_osa_channels(consoles):
    se = consoles("se")
    se.setup_se("0C0003")
    C, api = "/api/cpcs/0C0003", se.api
    api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1, "devices": [
        "0009 3215", "0400.3 QETH chpid F0 ifname qtst0 ipaddr 192.168.231.1 netmask 255.255.255.0",
        "0E20.2 LCS -n /dev/net/tun 192.168.232.2"]})
    api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: next(i for i in api.get("/api/cpcs")[0]["images"] if i["name"] == "GUEST")["state"] == "active", 60)
    rows = until(lambda: {r["chpid"]: r for r in api.get(C + "/osa-status")["rows"]} if len(api.get(C + "/osa-status")["rows"]) == 2 else None, 20)
    assert rows["F0"]["type"] == "OSD" and rows["F0"]["devices"] == "0400-0402" and rows["F0"]["iface"] == "qtst0"
    assert rows["0E"]["type"] == "OSE" and rows["0E"]["devices"] == "0E20-0E21" and rows["0E"]["status"] == "Operating"
    lcs_if = rows["0E"]["iface"]
    assert lcs_if and lcs_if in subprocess.run(["ip", "-brief", "link"], capture_output=True, text=True).stdout   # Hercules made it
    card = api.get(C + "/images/GUEST/osa/0E")
    assert card["started"] and "LCS" in card["description"]
    oat = api.get(C + "/images/GUEST/osa/0E/oat")["rows"]
    assert [(r["session"], r["ip"]) for r in oat] == [("TCPIP", "192.168.232.2")]
    qoat = api.get(C + "/images/GUEST/osa/F0/oat")["rows"]
    assert [r["device"] for r in qoat] == ["0400", "0401", "0402"] and all(r["session"].startswith("QDIO") for r in qoat)
    # OSA/SF: the LCS channel's configuration and its source
    assert api.get(C + "/images/GUEST/osa/0E/config", ok=None) is not None and api.status == 200
    src = api.get(C + "/images/GUEST/osa/0E/source", ok=None)
    assert api.status == 200 and src
    assert "not an OSC channel" in api.get(C + "/images/GUEST/osa/0E/active", ok=(400, 404, 409))["error"]
    api.post(C + "/images/GUEST/actions/deactivate", {})
    assert until(lambda: lcs_if not in subprocess.run(["ip", "-brief", "link"], capture_output=True, text=True).stdout, 20)


SHARED_DECK = """         ID    MSG1='SHOSA',SYSTEM=(2828,1)
         RESOURCE PARTITION=((CSS(0),(P1,1),(P2,2)))
         CHPID PATH=(CSS(0),05),SHARED,PART=((P1,P2)),TYPE=CNC
         CHPID PATH=(CSS(0),0E),SHARED,PART=((P1,P2)),TYPE=OSE
         CNTLUNIT CUNUMBR=000C,PATH=((CSS(0),05)),UNIT=3505
         IODEVICE ADDRESS=0009,CUNUMBR=000C,UNIT=3215
         CNTLUNIT CUNUMBR=0E20,PATH=((CSS(0),0E)),UNIT=OSA
         IODEVICE ADDRESS=(0E20,2),CUNUMBR=0E20,UNIT=OSA
"""


@pytest.mark.skipif(not _can_make_taps(), reason="needs /dev/net/tun and root or a setuid hercifc")
def test_shared_osa_port(consoles):
    """A shared OSE channel (IOCP Mode): both partitions' interfaces join one
    host bridge, the port; one OAT lists both partitions; the bridge goes
    when the partitions are deactivated."""
    import time
    se = consoles("se")
    se.setup_se("0B0002", "2828", "H06")
    C, api = "/api/cpcs/0B0002", se.api
    for n in ("P1", "P2"):
        api.put(f"{C}/images/{n}/profile", {"archmode": "ESA/390", "lparnum": n[1], "mainsize": 16, "numcpu": 1, "devices": []})
    api.put(C + "/iocds/A0/source", {"source": SHARED_DECK})
    assert api.post(C + "/iocds/A0/build")["ok"]
    api.put(C + "/profiles/reset/SH", {"description": "", "partitions": ["P1", "P2"], "load_delay": 0, "iocds": "A0"})
    api.post(C + "/profiles/assign", {"name": "SH"})
    api.post(C + "/actions/activate", {})
    assert until(lambda: all(i["state"] == "active" for i in api.get("/api/cpcs")[0]["images"] if i["name"] in ("P1", "P2")), 90)
    port = until(lambda: (lambda p: p if p.get("rows") and all(r["state"] == "Joined" for r in p["rows"]) else None)(
        api.get(C + "/images/P1/osa/0E/shared")), 30)
    assert port, "the partitions did not join the port"
    bridge = port["bridge"]
    assert [r["partition"] for r in port["rows"]] == ["P1", "P2"] and port["up"]
    for r in port["rows"]:
        assert os.path.basename(os.readlink(f"/sys/class/net/{r['iface']}/master")) == bridge     # on the bridge
    rows = api.get(C + "/osa-status")["rows"]
    assert {r["partition"] for r in rows if r["chpid"] == "0E"} == {"P1", "P2"} and all(r["shared"] == 2 for r in rows)
    oat = api.get(C + "/images/P1/osa/0E/oat")
    assert oat["shared"] and [r["lpar"] for r in oat["rows"]] == ["P1", "P2"]
    api.post(C + "/actions/deactivate", {}, ok=None)
    assert until(lambda: not os.path.exists(f"/sys/class/net/{bridge}"), 30), "the bridge was not removed"
    time.sleep(1)
