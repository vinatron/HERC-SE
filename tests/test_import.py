"""R13: an existing DASD image imported as a storage system volume
(importvol, lsimportfile): the image's header gives its type and size, the
storage system's rules apply, and the file lands compressed in the pool."""
import os
import struct

import pytest

from hmcse.common import ConfigFile
from hmcse.storage import dscli
from hmcse.storage.imagefile import describe
from hmcse.storage.model import Storage


def cckd(path, devtype=0x90, cyl=50):
    """A compressed CKD image header as dasdinit writes it (enough for describe)."""
    hdr = b"CKD_C370" + struct.pack("<II", 15, 56832) + bytes([devtype]) + bytes(512 - 17)
    cdev = bytes([0, 3, 1, 0x40]) + bytes(36) + struct.pack("<I", cyl) + bytes(64)
    path.write_bytes(hdr + cdev)


@pytest.fixture
def ds(tmp_path):
    st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    s = dscli.Session("admin", ["admin"], st)
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkextpool -rankgrp 0 -stgtype fb fb0", "mkarray -arsite S1",
                 "mkarray -arsite S2", "mkrank -array A0 -stgtype ckd -extpool P0", "mkrank -array A1 -stgtype fb -extpool P2",
                 "mklcu -qty 1 -id 80 -ss 8080"]:
        assert dscli.run(st, s, line, confirmed=True)[1] == 0, line
    os.makedirs(st.import_dir)
    return st, s


def run(ds, line):
    text, rc, _ = dscli.run(ds[0], ds[1], line, confirmed=True)
    return text, rc


def test_describe(tmp_path):
    cckd(tmp_path / "a.cckd", 0x80, 1770)
    assert describe(str(tmp_path / "a.cckd")) == {"kind": "ckd", "compressed": True, "devtype": "3380", "cyl": 1770,
                                                  "size": (tmp_path / "a.cckd").stat().st_size}
    (tmp_path / "f.fba").write_bytes(bytes(512 * 100))
    assert describe(str(tmp_path / "f.fba"))["blocks"] == 100
    (tmp_path / "x").write_bytes(b"not a volume")
    with pytest.raises(ValueError):
        describe(str(tmp_path / "x"))


def test_import_a_compressed_image(ds):
    st, _ = ds
    from pathlib import Path
    cckd(Path(st.import_dir) / "sysres.cckd", 0x90, 50)
    text, rc = run(ds, "lsimportfile")
    assert rc == 0 and "sysres.cckd" in text and "3390" in text and "50" in text
    text, rc = run(ds, "importvol -extpool P0 -file sysres.cckd -volser SYSRES 8000")
    assert rc == 0 and "successfully imported" in text, text
    v = st.d["volumes"]["8000"]
    assert (v["kind"], v["cyl"], v["datatype"], v["volser"], v["imported"]) == ("ckd", 50, "3390", "SYSRES", "sysres.cckd")
    assert os.path.exists(st.vol_file(v)) and os.path.exists(os.path.join(st.import_dir, "sysres.cckd"))   # copied
    text, rc = run(ds, "lsckdvol")
    assert "8000" in text


def test_import_refusals(ds):
    st, _ = ds
    from pathlib import Path
    imp = Path(st.import_dir)
    cckd(imp / "a.cckd", 0x90, 50)
    cckd(imp / "b3380.cckd", 0x80, 1000)          # not a 3380 size
    assert "no file" in run(ds, "importvol -extpool P0 -file none.cckd 8000")[0]
    assert "name of a file" in run(ds, "importvol -extpool P0 -file ../c.json 8000")[0]
    assert run(ds, "importvol -extpool P2 -file a.cckd 8000")[1] != 0             # an FB pool
    assert "3380 volume has" in run(ds, "importvol -extpool P0 -file b3380.cckd 8001")[0]
    assert "LCU 82 does not exist" in run(ds, "importvol -extpool P0 -file a.cckd 8200")[0]
    assert run(ds, "importvol -extpool P0 -file a.cckd 8000")[1] == 0
    assert "already exists" in run(ds, "importvol -extpool P0 -file a.cckd 8000")[0]
    mon = dscli.Session("watcher", ["monitor"], st)
    assert dscli.run(st, mon, "importvol -extpool P0 -file a.cckd 8002", confirmed=True)[1] != 0
