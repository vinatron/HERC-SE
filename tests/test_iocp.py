"""IOCP Mode (fast tier): building an IOCDS from IOCP statements, the
errors a deck gets, and the Hercules device statements a partition gets."""
import pytest

from hmcse import iocp

DECK = """         ID    MSG1='TEST',SYSTEM=(2828,1)
         RESOURCE PARTITION=((CSS(0),(P1,1),(P2,2)))
         CHPID PATH=(CSS(0),05),SHARED,PART=((P1,P2)),TYPE=CNC
         CHPID PATH=(CSS(0),20),SHARED,PART=((P1,P2)),TYPE=FC
         CHPID PATH=(CSS(0),F0),PART=((P1)),TYPE=OSD
         CNTLUNIT CUNUMBR=000C,PATH=((CSS(0),05)),UNIT=3505
         IODEVICE ADDRESS=0009,CUNUMBR=000C,UNIT=3215
         CNTLUNIT CUNUMBR=0A80,PATH=((CSS(0),20)),UNIT=3990,UNITADD=((80,16))
         IODEVICE ADDRESS=(0A80,2),CUNUMBR=0A80,UNIT=3390,UNITADD=80
         IODEVICE ADDRESS=0A82,CUNUMBR=0A80,UNIT=3390,UNITADD=82,PARTITION=((CSS(0),P2))
         CNTLUNIT CUNUMBR=0400,PATH=((CSS(0),F0)),UNIT=OSA
         IODEVICE ADDRESS=(0400,3),CUNUMBR=0400,UNIT=OSA
"""


def errors(src):
    r = iocp.build(src)
    return r["ok"], " | ".join(m["text"] for m in r["messages"] if m["severity"] == "E")


def test_a_deck_builds():
    r = iocp.build(DECK)
    assert r["ok"], r["messages"]
    cfg = r["config"]
    assert set(cfg["partitions"]) >= {"P1", "P2"}
    assert {d["devnum"] for d in cfg["devices"]} == {"0009", "0A80", "0A81", "0A82", "0400", "0401", "0402"}
    devmap = {"0A80": {"file": "/v/a80.cckd"}, "0A81": {"file": "/v/a81.cckd"}, "0A82": {"file": "/v/a82.cckd"},
              "0400": {"options": "ifname q0 ipaddr 10.1.1.1 netmask 255.255.255.0"}}
    d1, problems1 = iocp.partition_devices(cfg, "P1", devmap)
    d2, problems2 = iocp.partition_devices(cfg, "P2", devmap)
    assert not problems1 and not problems2, (problems1, problems2)
    p1 = [d["statement"] for d in d1 if d["statement"]]
    p2 = [d["statement"] for d in d2 if d["statement"]]
    j1, j2 = "\n".join(p1), "\n".join(p2)
    assert {d["devnum"]: d["chpid"] for d in d1}["0A80"] == "20"
    # a disk with no image file in the device map is left out, with a problem
    _, problems = iocp.partition_devices(cfg, "P1", {k: v for k, v in devmap.items() if k != "0A81"})
    assert problems == ["Device 0A81 (3390) has no image file in the device map; not defined"]
    # 0A80-0A81 are in both partitions: shared through the SE's shared I/O controller, no direct statement
    assert all(d["shared"] and d["statement"] is None for d in d1 + d2 if d["devnum"] in ("0A80", "0A81"))
    assert "0A82" not in j1                                                                        # 0A82: P2 only
    assert "0A82 3390 /v/a82.cckd" in j2 and "0400" not in j2                                        # the OSD channel: P1 only
    assert any(x.startswith("0400.3 QETH chpid F0 ifname q0") for x in p1), p1                       # three OSA devices, one interface
    assert any(x.startswith("0009 3215") for x in p1)


@pytest.mark.parametrize("change, text", [
    (("CHPID PATH=(CSS(0),20)", "CHPID PATH=(CSS(0),2G)"), "not 2 hexadecimal digits"),
    (("PATH=((CSS(0),20)),UNIT=3990", "PATH=((CSS(0),21)),UNIT=3990"), "channel path 0.21 is not defined by a CHPID statement"),
    (("CUNUMBR=0A80,UNIT=3390,UNITADD=80\n", "CUNUMBR=0A99,UNIT=3390,UNITADD=80\n"), "control unit 0A99 is not defined"),
    (("PARTITION=((CSS(0),P2))", "PARTITION=((CSS(0),P9))"), "partition P9 is not named in RESOURCE"),
    (("ADDRESS=(0A80,2)", "ADDRESS=(0A80,300)"), "1-256 devices"),
    (("UNITADD=82,", "UNITADD=FF,"), None),          # one device at FF: fine
    (("ADDRESS=(0A80,2),CUNUMBR=0A80,UNIT=3390,UNITADD=80", "ADDRESS=(0A80,2),CUNUMBR=0A80,UNIT=3390,UNITADD=FF"),
     "go past unit address FF"),
    (("RESOURCE PARTITION=((CSS(0),(P1,1),(P2,2)))", "RESOURCE PARTITION=((CSS(0),(P1,1),(P2,2))"), "not balanced"),
    (("         ID ", "         IDENT "), "IDENT is not an IOCP statement"),
])
def test_deck_errors(change, text):
    ok, errs = errors(DECK.replace(*change, 1))
    if text is None:
        assert ok, errs
    else:
        assert not ok and text in errs, errs


def test_a_chpid_twice_and_a_control_unit_twice():
    deck = DECK + "         CHPID PATH=(CSS(0),20),SHARED,PART=((P1)),TYPE=FC\n"
    assert "channel path 0.20 is defined twice" in errors(deck)[1] or "defined twice" in errors(deck)[1]
    deck = DECK + "         CNTLUNIT CUNUMBR=0A80,PATH=((CSS(0),20)),UNIT=3990,UNITADD=((80,16))\n"
    assert "control unit 0A80 is defined twice" in errors(deck)[1]
