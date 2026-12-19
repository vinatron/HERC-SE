"""R10: logical WORM (a data class attribute), expire time and expire hold of
scratch categories, and Copy Export / import between two libraries."""
import os
import pathlib
import time

import pytest

from hmcse.common import ConfigFile
from hmcse.tape.model import Library, TLError
from tests.test_tape_media import aws


@pytest.fixture
def lib(tmp_path):
    lb = Library(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    lb.hid = lb.mkhost("CPC1")
    return lb


def write(lib, tmp_path, volser, blob):
    p = tmp_path / f"{volser}.in"
    p.write_bytes(blob)
    return lib.written(lib.hid, volser, str(p))


def test_logical_worm(lib, tmp_path):
    lib.set_construct("dc", "WORMDC", "write once", worm=True)
    lib.insert("W00000", count=1, category="0002", constructs={"dc": "WORMDC"})
    v = lib.mount(lib.hid, 0, scratch="0002")["volser"]
    assert lib.d["volumes"][v]["worm"] and lib.d["volumes"][v]["worm_id"]
    first = aws(tmp_path / "a.aws", [b"RECORD ONE" * 8])
    assert write(lib, tmp_path, v, first) is not False                   # the first write
    lib.demount(lib.hid, 0)
    lib.mount(lib.hid, 0, volser=v)
    other = aws(tmp_path / "b.aws", [b"OVERWRITTEN" * 8])
    assert write(lib, tmp_path, v, other) is False                       # over its data: refused
    assert open(lib.vol_file(v), "rb").read() == first
    assert any("TL0130E" in e["text"] for e in lib.d["events"])
    import struct
    appended = first + struct.pack("<HHBB", 20, 0, 0xA0, 0) + b"APPENDED RECORD....." + struct.pack("<HHBB", 0, 20, 0x40, 0)
    assert write(lib, tmp_path, v, appended) is not False                # after its data: allowed
    assert open(lib.vol_file(v), "rb").read() == appended
    with pytest.raises(TLError):
        lib.set_construct("sg", "X", worm=True)                          # only data classes


def test_expire_hold(lib, tmp_path):
    lib.set_category_def("0012", "HELD", True, "001F", expire_hours=1, expire_hold=True)
    with pytest.raises(TLError):
        lib.set_category_def("0013", "BAD", False, expire_hours=5)        # not a scratch category
    lib.insert("H00000", count=2, category="000F")
    lib.set_category(["H00000"], "0012")
    r = lib.d["volumes"]["H00000"]
    assert lib.held(r) > time.time()
    with pytest.raises(TLError, match="no scratch volume"):
        lib.mount(lib.hid, 0, scratch="0012")                            # held: not a scratch volume yet
    with pytest.raises(TLError, match="held until"):
        lib.delete(["H00000"])
    with pytest.raises(TLError, match="held until"):
        lib.set_category(["H00000"], "000F")
    # the expire time passes: the data is deleted and the volume is free
    before = open(lib.vol_file("H00000"), "rb").read()
    open(lib.vol_file("H00000"), "ab").write(b"OLD DATA")
    r["scratched"] = time.time() - 2 * 3600
    assert lib.expire_tick() == ["H00000"]
    assert r["expired"] and not lib.held(r)
    assert open(lib.vol_file("H00000"), "rb").read() == before            # a new, empty volume
    assert lib.mount(lib.hid, 0, scratch="0012")["volser"] == "H00000"
    assert lib.expire_tick() == []


def test_copy_export_between_libraries(consoles):
    a, b = consoles("tape"), consoles("tape")
    aa, ba = a.setup_admin(), b.setup_admin()
    aa.put("/api/constructs/sg/SGPAY", {"desc": "payroll"})
    ba.put("/api/constructs/sg/SGPAY", {"desc": "payroll"})
    aa.post("/api/volumes/insert", {"first": "E00000", "count": 3, "category": "000F", "constructs": {"sg": "SGPAY"}})
    aa.put("/api/constructs/mc/ONLYA", {"desc": "not in b"})
    aa.post("/api/volumes/constructs", {"volsers": ["E00001"], "constructs": {"mc": "ONLYA"}})
    for i, v in enumerate(("E00000", "E00001")):       # real tapes (the stub hetinit writes none)
        aws(pathlib.Path(a.dir, "data", "cache", f"{v}.het"), [b"VOLUME %d " % i * 10])
    blob = aa.post("/api/copyexport", {"volsers": ["E00000", "E00001"]})
    assert isinstance(blob, bytes) and blob[:2] == b"\x1f\x8b"
    r = ba("POST", "/api/copyexport/import", raw=blob)
    assert sorted(r["imported"]) == ["E00000", "E00001"] and r["skipped"] == []
    vols = {v["volser"]: v for v in ba.get("/api/state")["volumes"]}
    assert vols["E00000"]["category"] == "000F" and vols["E00000"]["sg"] == "SGPAY" and vols["E00001"]["mc"] == ""
    for v in ("E00000", "E00001"):
        assert open(os.path.join(b.dir, "data", "cache", f"{v}.het"), "rb").read() == \
            open(os.path.join(a.dir, "data", "cache", f"{v}.het"), "rb").read()
    assert ba("POST", "/api/copyexport/import", raw=blob)["skipped"] == ["E00000", "E00001"]
    assert "TL0140E" in ba("POST", "/api/copyexport/import", raw=b"junk", ok=(400,))["error"]
