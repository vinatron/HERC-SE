"""R3: an SE that stopped without shutting down (a crash, a kill -9) gives
back, when it starts again, the tape library volumes its partitions held:
uploaded when they were written, demounted at the library either way.
Hercules tier: the partition runs on Hercules."""
import json
import os

import pytest

from tests.helpers import Client, processes_under, until

C = "/api/cpcs/0C0003"


@pytest.fixture
def lab(consoles):
    tl, se = consoles("tape"), consoles("se")
    tapi = tl.setup_admin()
    tapi.post("/api/volumes/insert", {"first": "L00000", "count": 2, "category": "0002"})
    key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    se.setup_se("0C0003")
    se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key})
    se.api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                            "devices": ["0009 3215", "0580 3490 tl:TL01/VTD000"]})
    tl.key = key
    return tl, se


def activate(se):
    se.api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: any(d["devnum"] == "0580" and d.get("tape_library")
                             for d in se.api.get(C + "/images/GUEST/devices", ok=None).get("devices", [])), 40)


def drives(tl):
    return {d["name"]: d["volume"] for d in tl.api.get("/api/state")["drives"] if d["volume"]}


@pytest.mark.hercules
def test_written_volume_given_back_after_a_crash(lab):
    tl, se = lab
    activate(se)
    r = se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "volser": "L00001"})
    assert r["volser"] == "L00001" and drives(tl) == {"VTD000": "L00001"}
    copy = os.path.join(se.dir, "data", "tapecache", "TL01", "L00001.het")
    assert os.path.exists(copy)
    with open(copy, "ab") as f:                 # what the guest wrote before the crash
        f.write(b"WRITTEN BEFORE THE CRASH" * 100)
    written = open(copy, "rb").read()
    se.kill()
    assert drives(tl) == {"VTD000": "L00001"}  # the library still has it mounted for the CPC
    orphans = [pid for pid, cmd in processes_under(se.dir) if "hercules" in cmd]
    assert orphans, "the partition's Hercules should outlive the killed SE"
    se.restart()
    assert until(lambda: not any(pid == p for p, _ in processes_under(se.dir) for pid in orphans), 15), \
        "the restarted SE did not end the Hercules process the last run left"
    assert until(lambda: not drives(tl), 60), f"still mounted at the library: {drives(tl)}"
    # what was written reached the library
    host = Client(tl.url, tl.key)
    host.post("/api/attach/mount", {"drive": 6, "volser": "L00001"})
    assert host.get("/api/attach/volume/L00001") == written
    assert not os.path.exists(copy)             # the SE's copy is gone
    se.api.post("/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
    events = [e["text"] for e in se.api.get("/api/console-events")]
    assert any("L00001" in t and "written" in t and "Support Element stopped" in t for t in events), events[-8:]
    assert any("GUEST" in t and "was still running" in t for t in events), events[-8:]
    activate(se)                                # the partition can be activated again


def test_crash_during_a_mount(lab):
    """The SE stopped after the library mounted a scratch volume for it and
    before the download ended: it gives the volume back when it starts, and
    the partial copy goes. A copy that no record names goes too."""
    tl, se = lab
    se.kill()
    host = Client(tl.url, tl.key)
    volser = host.post("/api/attach/mount", {"drive": 0, "scratch": "0002"})["volume"]["volser"]
    cfg_path = os.path.join(se.dir, "c.json")
    cfg = json.load(open(cfg_path))
    cfg["tape_mounts"] = {"TL01/0": {"pending": True, "volser": None, "image": "GUEST", "devnum": "0580", "since": 1}}
    json.dump(cfg, open(cfg_path, "w"))
    cache = os.path.join(se.dir, "data", "tapecache", "TL01")
    os.makedirs(cache, exist_ok=True)
    for f in (f"{volser}.het.part", "OLD001.het"):
        open(os.path.join(cache, f), "wb").write(b"left over")
    assert drives(tl) == {"VTD000": volser}
    se.restart()
    assert until(lambda: not drives(tl), 60), f"still mounted at the library: {drives(tl)}"
    assert os.listdir(cache) == []
    assert json.load(open(cfg_path)).get("tape_mounts") == {}
