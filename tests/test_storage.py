"""The storage console (hmcse/storage): the DSCLI on the storage model, the
storage system models (DS8884, ESS 2105, RAMAC 2), roles, and the console's
API with a CPC's attachment. Fast tier: dasdinit may be a stand-in."""
import os

import pytest

from hmcse.common import ConfigFile
from hmcse.storage import dscli
from hmcse.storage.model import DSError, Storage
from tests.helpers import Client

DS8884 = ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
          "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser SY 8000-8001",
          'mkhostconnect -profile "IBM System z - FICON" -host CPC1 cpc1']
ESS = ["mkarray -raidtype 5 -arsite S1", "mkrank -array A0 -stgtype ckd", "mkextpool -rankgrp 0 -stgtype ckd p",
       "chrank -extpool P0 R0", "mklcu -qty 1 -id 00 -ss 0100", "mkckdvol -extpool P0 -cap 1113 0000",
       "mkckdvol -extpool P0 -cap 2226 -datatype 3380 0001", 'mkhostconnect -profile "IBM S/390 - ESCON" CPC1']


def storage(tmp_path, model=None):
    st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"), model)
    return st, dscli.Session("admin", ["admin"], st)


def run(st, sess, line):
    text, rc, _ = dscli.run(st, sess, line, confirmed=True)
    return text, rc


@pytest.mark.parametrize("model,script,vols", [("ds8884", DS8884, ["8000", "8001"]), ("ess2105", ESS, ["0000", "0001"])])
def test_configure_by_dscli(tmp_path, model, script, vols):
    st, s = storage(tmp_path, model)
    for line in script:
        text, rc = run(st, s, line)
        assert rc == 0, (line, text)
    assert sorted(st.d["volumes"]) == vols
    for v in vols:
        assert os.path.exists(st.vol_file(st.d["volumes"][v]))
    text, rc = run(st, s, "lsckdvol")
    assert rc == 0 and all(v in text for v in vols)
    assert len(st.d["hosts"]) == 1


def test_model_cannot_change_once_configured(tmp_path):
    st, s = storage(tmp_path, "ess2105")
    for line in ESS:
        run(st, s, line)
    with pytest.raises(DSError):
        Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"), "ds8884")


def test_ramac2_model(tmp_path):
    st, _ = storage(tmp_path, "ramac2")
    assert "RAMAC" in st.m.get("label", "").upper() or st.m.get("name", "").lower().startswith("ramac")


def test_errors_and_roles(tmp_path):
    st, s = storage(tmp_path)
    for line in DS8884:
        run(st, s, line)
    text, rc = run(st, s, "showckdvol 8099")
    assert rc != 0 and "CMUN" in text
    text, rc = run(st, s, "mkckdvol -extpool P0 -cap 1113 8000")       # exists
    assert rc != 0
    mon = dscli.Session("watcher", ["monitor"], st)
    text, rc = run(st, mon, "mkckdvol -extpool P0 -cap 1113 8002")
    assert rc != 0 and "8002" not in st.d["volumes"]
    text, rc = run(st, mon, "lsckdvol")
    assert rc == 0                                                    # monitors may look
    assert "********" in dscli.redacted("mkuser -pw secret1x -group op u1") and "secret1x" not in dscli.redacted("mkuser -pw secret1x -group op u1")


def test_ioport_topology_spellings(tmp_path):
    st, s = storage(tmp_path)
    for spelling, shown in (("scsi-fcp", "SCSI-FCP"), ("fc-al", "FC-AL"), ("scsifcp", "SCSI-FCP"), ("ficon", "FICON")):
        text, rc = run(st, s, f"setioport -topology {spelling} I0001")
        assert rc == 0, text
        assert st.d["ioports"]["I0001"]["topo"] == shown
    text, rc = run(st, s, "setioport -topology bogus I0001")
    assert rc != 0 and "scsi-fcp" in text


def test_console_api_and_attachment(consoles):
    c = consoles("storage")
    api = c.setup_admin()
    for line in DS8884:
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert r["rc"] == 0, (line, r)
    key = api.get("/api/hosts/0/key")["key"]
    info = Client(c.url, key).get("/api/attach/info")
    assert sorted(v["id"] for v in info["volumes"]) == ["8000", "8001"]
    Client(c.url, "wrong").get("/api/attach/info", ok=(401, 403))
    api.post("/api/dscli", {"command": "mkckdvol -extpool P0 -cap 1113 8002", "confirmed": True})
    assert "8002" in [v["id"] for v in Client(c.url, key).get("/api/attach/info")["volumes"]]
