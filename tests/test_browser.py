"""The web interfaces in Chromium (browser tier): the tape library's
Management Interface, service console and physical library, and the SE's
and HMC's Tape Libraries and Storage Systems windows. Each test starts the
consoles and runs a Node.js check in tests/browser."""
import pytest

from tests.conftest import run_node
from tests.helpers import PASSWORD, until


def checked(out: str, at_least: int):
    """The script ran its checks: at least that many passed, none failed."""
    oks = sum(1 for line in out.splitlines() if line.startswith("ok  "))
    assert "FAIL" not in out and oks >= at_least, out
    print(out)

pytestmark = pytest.mark.browser


def test_tape_management_interface(consoles):
    c = consoles("tape")
    c.setup_admin()
    checked(run_node("tape_mi.js", env={"URL": c.url, "PASSWORD": PASSWORD}), 25)


def test_tape_service_console(consoles):
    c = consoles("tape")
    api = c.setup_admin()
    api.post("/api/volumes/insert", {"first": "V00000", "count": 3})
    api.post("/api/users", {"name": "ssr1", "password": "Start123x", "role": "service"})
    api.post("/api/users", {"name": "oper1", "password": "Start123x", "role": "operator"})
    checked(run_node("tssc.js", env={"URL": c.url, "PASSWORD": PASSWORD, "CACHE": f"{c.dir}/data/cache"}), 12)


def test_physical_library(consoles):
    c = consoles("tape")
    api = c.setup_admin()
    api.post("/api/volumes/insert", {"first": "V00000", "count": 4})
    key = api.get("/api/hosts/" + api.post("/api/hosts", {"name": "CPC1"})["result"] + "/key")["key"]
    checked(run_node("library.js", env={"URL": c.url, "PASSWORD": PASSWORD, "KEY": key}), 12)


def test_se_and_hmc_windows(consoles):
    se, hmc, tl = consoles("se"), consoles("hmc"), consoles("tape")
    se.setup_se("0C0003")
    hmc.setup_hmc()
    tapi = tl.setup_admin()
    tapi.post("/api/volumes/insert", {"first": "L00000", "count": 3, "category": "0002"})
    key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    se.api.put("/api/cpcs/0C0003/tape-libraries/TL01", {"url": tl.url, "key": key})
    se.api.put("/api/cpcs/0C0003/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                                         "devices": ["0009 3215", "0580 3490 tl:TL01/VTD000"]})
    hmc.logon("ACSADMIN").post("/api/se-definitions", {"url": se.url, "token": se.config()["api_token"], "name": "CPC3"})
    assert until(lambda: [c for c in hmc.api.get("/api/cpcs") if c["se"]["reachable"]], 30)
    checked(run_node("consoles.js", env={"SE": se.url, "HMC": hmc.url}), 8)


def test_ds_gui_import_volume(consoles):
    import os
    from tests.test_import import cckd
    from pathlib import Path
    st = consoles("storage")
    api = st.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkextpool -rankgrp 0 -stgtype fb fb0", "mkarray -arsite S1",
                 "mkarray -arsite S2", "mkrank -array A0 -stgtype ckd -extpool P0", "mkrank -array A1 -stgtype fb -extpool P2",
                 "mklcu -qty 1 -id 80 -ss 8080"]:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    imp = Path(st.dir) / "data" / "import"
    os.makedirs(imp)
    cckd(imp / "sysres.cckd", 0x90, 50)
    (imp / "broken.img").write_bytes(b"not a volume")
    checked(run_node("ds_import.js", env={"URL": st.url, "PASSWORD": PASSWORD}), 8)


def test_tape_console_as_a_3480_subsystem(consoles):
    from tests.helpers import Client
    c = consoles("tape", "--model", "3480")
    api = c.setup_admin()
    hid = api.post("/api/hosts", {"name": "CPC370"})["result"]
    api.post("/api/volumes/insert", {"first": "T00000", "count": 3})
    Client(c.url, api.get(f"/api/hosts/{hid}/key")["key"]).post("/api/attach/mount", {"drive": 2, "volser": "T00001"})
    checked(run_node("tape_models.js", env={"URL": c.url, "PASSWORD": PASSWORD}), 9)


def test_ess_and_ramac_consoles(consoles):
    urls = {}
    for model, ss, cyl in (("ess2105", "2100", 3339), ("ramac2", "0100", 3339)):
        c = consoles("storage", "--model", model)
        api = c.setup_admin()
        for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd_0", "mkarray -raidtype 5 -arsite S1",
                     "mkrank -array A0 -stgtype ckd -extpool P0", f"mklcu -qty 1 -id 00 -ss {ss}",
                     f"mkckdvol -extpool P0 -cap {cyl} -volser LB 0000-0001"]:
            r = api.post("/api/dscli", {"command": line, "confirmed": True})
            assert r["rc"] == 0, (model, line, r["output"])
        urls[model] = c.url
    checked(run_node("storage_models.js", env={"ESS_URL": urls["ess2105"], "RAMAC_URL": urls["ramac2"], "PASSWORD": PASSWORD}), 7)


def test_ds_gui_remote_mirror_path(consoles):
    c = consoles("storage")
    api = c.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080", "mklcu -qty 1 -id 82 -ss 8082"]:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    checked(run_node("ds_pprc.js", env={"URL": c.url, "PASSWORD": PASSWORD}), 6)
    out = api.post("/api/dscli", {"command": "showlcu 80", "confirmed": True})["output"]
    assert "pprcconsistgrp Enabled" in out, out


def test_hmc_windows_for_a_ferrite_cpc(consoles):
    import subprocess
    import sys
    from tests.helpers import ROOT, free_port, wait_port
    hmc = consoles("hmc")
    hmc.setup_hmc()
    port = free_port()
    fake = subprocess.Popen([sys.executable, "-m", "tests.ferrite_fake", "--port", str(port), "--token", "t" * 43], cwd=ROOT)
    try:
        wait_port(port, fake)
        hmc.logon("ACSADMIN").post("/api/se-definitions", {"url": f"http://127.0.0.1:{port}", "token": "t" * 43})
        c = until(lambda: [c for c in hmc.api.get("/api/cpcs") if c["se"]["reachable"]], 30)[0]
        hmc.api.post(f"/api/cpcs/{c['id']}/actions/activate", {})
        assert until(lambda: hmc.api.get("/api/cpcs")[0]["images"][0]["status"] == "Operating", 20)
        hmc.api.post(f"/api/cpcs/{c['id']}/images/FAKE/actions/stop_all", {})
        checked(run_node("ferrite.js", env={"HMC": hmc.url}), 9)
    finally:
        fake.kill()
        fake.wait(10)
