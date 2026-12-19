"""R8: older tape models (tape.sh --model): an IBM 3494 with a Virtual Tape
Server B20 and a manual IBM 3480 tape subsystem, and what the SE makes of
their drives."""
from types import SimpleNamespace

import pytest

from hmcse.common import ConfigFile
from hmcse.tape.attach import TapeLibraries
from hmcse.tape.model import Library, TLError
from tests.helpers import Client


def lib(tmp_path, model=None, name="c.json"):
    return Library(ConfigFile(str(tmp_path / name), {}), str(tmp_path / "data"), model)


def test_vts_b20(tmp_path):
    lb = lib(tmp_path, "vts")
    assert lb.model == "vts" and lb.drives == 128 and lb.m["mtm"] == "3494-B20" and lb.d["name"].startswith("VTS-")
    hid = lb.mkhost("CPC1")
    lb.insert("V00000", count=2, category="0002")
    assert lb.d["volumes"]["V00000"]["media"] == "ECCST"
    lb.set_construct("sg", "SGPAY", "constructs: Advanced Policy Management")
    for call in (lambda: lb.set_construct("dc", "W", worm=True), lambda: lb.set_category_def("0012", "X", True, expire_hours=5),
                 lambda: lb.copy_export(["V00000"]), lambda: lb.request(["STATUS"]) if lb.need("lireq") else None):
        with pytest.raises(TLError, match="3494 VTS B20 has no"):
            call()
    lb.mount(hid, "VTD07F", scratch="0002")                       # the last drive of 8 control units
    with pytest.raises(TLError, match="VTD000-VTD07F"):
        lb.mount(hid, "VTD080", volser="V00001")
    assert lb.host_view(hid)["drives"] == 128 and lb.host_view(hid)["device"] == "3490"
    # a library keeps its model once it has volumes or hosts
    with pytest.raises(ValueError, match="keeps its model"):
        lib(tmp_path, "ts7760")
    assert lib(tmp_path).model == "vts"


def test_manual_3480_console(consoles):
    c = consoles("tape", "--model", "3480")
    a = c.setup_admin()
    info = a.get("/api/info")
    assert info["mtm"] == "3480-A22" and info["label"] == "3480 Tape Subsystem" and info["features"] == []
    hid = a.post("/api/hosts", {"name": "CPC370"})["result"]
    host = Client(c.url, a.get(f"/api/hosts/{hid}/key")["key"])
    a.post("/api/volumes/insert", {"first": "T00000", "count": 3, "category": "FF00"})
    assert a.get("/api/state")["volumes"][0]["media"] == "CST"
    hv = host.get("/api/attach/info")
    assert hv["device"] == "3480" and hv["drives"] == 8 and hv["automated"] is False

    # a host's mount request waits for the operator
    r = host.post("/api/attach/mount", {"drive": 2, "volser": "T00001"})
    assert r["pending"] and r["drive"] == "VTD002" and r["volser"] == "T00001"
    host.post("/api/attach/mount", {"drive": 3, "scratch": "0002"})
    reqs = a.get("/api/state")["requests"]
    assert [(q["drive_name"], q["volser"], q["host_name"]) for q in reqs] == [("VTD002", "T00001", "CPC370"), ("VTD003", "SCRTCH", "CPC370")]
    assert any("Mount request from CPC370: T00001 on VTD002" in e["text"] for e in a.get("/api/state")["events"])
    # the operator mounts the cartridge: the request is answered, the host has the volume
    a.post("/api/drives/02/mount", {"host": hid, "volser": "T00001"})
    st = a.get("/api/state")
    assert [q["drive_name"] for q in st["requests"]] == ["VTD003"]
    assert next(d for d in st["drives"] if d["id"] == 2)["volume"] == "T00001"
    assert host.get("/api/attach/info")["mounted"][0]["volume"] == "T00001"
    a.delete(f"/api/requests/{st['requests'][0]['id']}")
    assert a.get("/api/state")["requests"] == []
    assert "TL0501E" in host.post("/api/attach/mount", {"drive": 8, "volser": "T00002"}, ok=(400,))["error"]

    # what a 3480 subsystem does not have
    assert "TL0013E" in a.post("/api/request", {"keywords": ["STATUS"]}, ok=(400,))["error"]
    assert "TL0013E" in a.put("/api/constructs/sg/SG1", {"desc": "x"}, ok=(400,))["error"]
    Client(c.url)("POST", "/api/v1/token", {"username": "admin", "password": "x"}, ok=(404, 405))


def test_se_takes_the_drive_type_from_the_library(tmp_path):
    tl = TapeLibraries(SimpleNamespace(config=SimpleNamespace(data={"tape_libraries": {"TL01": {"url": "x", "key": "k"}}}),
                                       data_dir=str(tmp_path)))
    tl.state["TL01"] = {"connected": True, "info": {"device": "3480", "drives": 8}}
    out, problems = tl.resolve_lines("LP1", ["0480 3480 tl:TL01/VTD007", "0481 3490 tl:TL01/VTD001", "0482 3480 tl:TL01/VTD008"])
    assert out == ["0480 3480 *"]
    assert len(problems) == 2 and all("is a 3480 device, VTD000-VTD007" in p for p in problems)
    cfg = {"cus": {"0480": {"unit": "3490", "paths": ["0.40"], "cuadd": "0"}, "0490": {"unit": "3480", "paths": ["0.40"], "cuadd": "1"}}}
    res = tl.iocp_resolver(cfg, "LP1")
    assert "has 3480 drives, not 3490" in res({"cus": ["0480"], "devnum": "0580", "unitadd": "00"}, "3490")[1]
    assert "past VTD007" in res({"cus": ["0490"], "devnum": "0590", "unitadd": "00"}, "3480")[1]      # CUADD 1: drive 16
    tl.state["TL01"]["info"] = {"device": "3490", "drives": 256}
    stmt, problem = res({"cus": ["0480"], "devnum": "0580", "unitadd": "05"}, "3490")
    assert stmt == "0580 3490 *" and problem is None


# ------------------------------------------------- with guests (hercules tier)

def _guest_lab(consoles, model, devices, archmode):
    import time
    from tests.helpers import until
    tl, se = consoles("tape", "--model", model), consoles("se")
    ta = tl.setup_admin()
    ta.post("/api/volumes/insert", {"first": "T00000", "count": 3, "category": "0002"})
    hid = ta.post("/api/hosts", {"name": "0C0003"})["result"]
    se.setup_se("0C0003")
    C = "/api/cpcs/0C0003"
    se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": ta.get(f"/api/hosts/{hid}/key")["key"]})
    assert until(lambda: se.api.get(C + "/tape-libraries")[0]["connected"], 15)
    se.api.put(C + "/images/GUEST/profile", {"archmode": archmode, "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                             "devices": ["0009 3215", *devices]})
    se.api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: next(i for i in se.api.get("/api/cpcs")[0]["images"] if i["name"] == "GUEST")["state"] == "active", 60)
    time.sleep(2)

    def run(ins):
        import re
        t = time.time()
        se.api.post(C + "/images/GUEST/actions/load", {"address": str(ins), "clear": True, "timeout": 60})

        def psw():
            ms = se.api.get(C + "/images/GUEST/messages")
            for m in ms if isinstance(ms, list) else ms.get("messages", []):
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ \S{4}(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(psw, 40)
    return tl, ta, se, C, hid, run


def _vol(ta, v):
    return next(x for x in ta.get("/api/state")["volumes"] if x["volser"] == v)


@pytest.mark.hercules
def test_vts_with_an_esa390_guest(consoles, tmp_path):
    """A 3494 VTS's last drive (VTD07F of 128): a scratch mount, the guest
    writes and reads it, the volume goes back written."""
    import subprocess
    import sys
    from tests.helpers import ROOT, until
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        subprocess.run([sys.executable, f"{ROOT}/examples/tape-library-test/mktapeprog.py", str(prog), mode, "0580"], check=True)
    tl, ta, se, C, hid, run = _guest_lab(consoles, "vts", ["0580 3490 tl:TL01/VTD07F"], "ESA/390")
    r = se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "scratch": "0002"})
    assert r["drive"] == "VTD07F"
    assert run(prog / "write.ins") == "600D"
    se.api.post(C + "/images/GUEST/actions/mount", {"devnum": "0580"})          # unload: back to the library
    assert until(lambda: _vol(ta, r["volser"])["written"] and not _vol(ta, r["volser"])["host"], 30)
    # the stopped guest has the unload's interrupt pending: Hercules loads no tape until a reset
    se.api.post(C + "/images/GUEST/actions/reset_normal", {})
    se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "volser": r["volser"]})
    assert run(prog / "read.ins") == "600D"
    se.api.post(C + "/images/GUEST/actions/deactivate", {})


@pytest.mark.hercules
def test_3480_with_an_s370_guest(consoles, tmp_path):
    """A manual 3480 subsystem and an S/370 partition: the SE's mount request
    waits for the operator; once mounted at the console the guest writes the
    cartridge; mounted again, a guest reads what was written."""
    import subprocess
    import sys
    from tests.helpers import ROOT, until
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        subprocess.run([sys.executable, f"{ROOT}/examples/tape-library-test/mk370tapeprog.py", str(prog), mode, "0480"], check=True)
    tl, ta, se, C, hid, run = _guest_lab(consoles, "3480", ["0480 3480 tl:TL01/VTD007"], "S/370")
    r = se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0480", "volser": "T00001"})
    assert r["pending"] and r["drive"] == "VTD007"
    assert [q["volser"] for q in ta.get("/api/state")["requests"]] == ["T00001"]
    assert run(prog / "read.ins") == "0BA4"                                     # no cartridge yet
    ta.post("/api/drives/07/mount", {"host": hid, "volser": "T00001"})          # the operator mounts it
    assert ta.get("/api/state")["requests"] == []
    assert until(lambda: any(m.get("volser") == "T00001" for m in se.config().get("tape_mounts", {}).values()
                             if not m.get("pending")), 20)
    import time
    time.sleep(2)
    assert run(prog / "write.ins") == "600D"
    se.api.post(C + "/images/GUEST/actions/mount", {"devnum": "0480"})          # unload: the cartridge goes back
    assert until(lambda: _vol(ta, "T00001")["written"] and not _vol(ta, "T00001")["host"], 30)
    ta.post("/api/drives/07/mount", {"host": hid, "volser": "T00001"})
    assert until(lambda: any(m.get("volser") == "T00001" for m in se.config().get("tape_mounts", {}).values()
                             if not m.get("pending")), 20)
    time.sleep(2)
    assert run(prog / "read.ins") == "600D"
    se.api.post(C + "/images/GUEST/actions/deactivate", {})
