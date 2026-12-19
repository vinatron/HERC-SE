"""R6: tapes between an SE's Media Library and the tape library: a tape file
(AWS or HET) imported as a virtual volume, and a virtual volume copied out."""
import os
import struct

import pytest

from hmcse.tape.tapefile import describe
from tests.helpers import Client, until

C = "/api/cpcs/0C0003"


def aws(path, records, label=None):
    """An AWS tape: optionally a VOL1 label, the records, a tapemark."""
    blocks = ([("VOL1" + label).encode("cp037").ljust(80, b"\x40")] if label else []) + records
    out, prev = b"", 0
    for b in blocks:
        out += struct.pack("<HHBB", len(b), prev, 0xA0, 0) + b
        prev = len(b)
    out += struct.pack("<HHBB", 0, prev, 0x40, 0)
    path.write_bytes(out)
    return out


def lab(consoles):
    tl, se = consoles("tape"), consoles("se")
    tapi = tl.setup_admin()
    tapi.post("/api/volumes/insert", {"first": "L00000", "count": 2, "category": "0002"})
    key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    tl.other = Client(tl.url, tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "OTHER"})["result"] + "/key")["key"])
    se.setup_se("0C0003")
    se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key})
    assert until(lambda: [x for x in se.api.get(C + "/tape-libraries") if x["connected"]], 15)
    return tl, se


def test_describe(tmp_path):
    aws(tmp_path / "a.aws", [b"DATA" * 20], label="AB1234")
    assert describe(str(tmp_path / "a.aws"))["volser"] == "AB1234"
    (tmp_path / "x").write_bytes(b"\x00" * 100)
    try:
        describe(str(tmp_path / "x"))
        assert False, "not a tape"
    except ValueError:
        pass


def test_import_from_the_media_library(consoles):
    tl, se = lab(consoles)
    media = os.path.join(se.dir, "data", "media")
    from pathlib import Path
    data = aws(Path(media) / "MED001.aws", [b"PAYROLL RECORD %d" % i for i in range(5)], label="MED001")
    r = se.api.post(C + "/tape-libraries/TL01/import", {"file": "MED001.aws", "category": "000F"})
    assert (r["volser"], r["category"]) == ("MED001", "000F")
    vol = {v["volser"]: v for v in tl.api.get("/api/state")["volumes"]}["MED001"]
    assert vol["category"] == "000F" and vol["size"] == len(data)
    assert open(os.path.join(tl.dir, "data", "cache", "MED001.het"), "rb").read() == data
    assert os.path.exists(os.path.join(media, "MED001.aws"))           # copied, not moved
    # refusals
    assert "TL0106E" in se.api.post(C + "/tape-libraries/TL01/import", {"file": "MED001.aws"}, ok=(400,))["error"]
    (Path(media) / "junk.bin").write_bytes(b"\x01" * 50)
    assert "TL0120E" in se.api.post(C + "/tape-libraries/TL01/import", {"file": "junk.bin"}, ok=(400,))["error"]
    aws(Path(media) / "nolabel.aws", [b"X" * 80])
    assert "TL0121E" in se.api.post(C + "/tape-libraries/TL01/import", {"file": "nolabel.aws"}, ok=(400,))["error"]
    assert se.api.post(C + "/tape-libraries/TL01/import", {"file": "nolabel.aws", "volser": "NL0001"})["volser"] == "NL0001"
    aws(Path(media) / "lab.aws", [b"Y" * 80], label="LAB001")
    assert "TL0122E" in se.api.post(C + "/tape-libraries/TL01/import", {"file": "lab.aws", "volser": "OTHER1"}, ok=(400,))["error"]
    se.api.post(C + "/tape-libraries/TL01/import", {"file": "none.aws"}, ok=(404,))
    se.api.post(C + "/tape-libraries/TL01/import", {"file": "../c.json"}, ok=(400, 404))
    # only System Programmers
    op = se.logon("OPERATOR")
    op.post(C + "/tape-libraries/TL01/import", {"file": "lab.aws"}, ok=(403,))


def test_export_to_the_media_library(consoles):
    tl, se = lab(consoles)
    media = os.path.join(se.dir, "data", "media")
    r = se.api.post(C + "/tape-libraries/TL01/export", {"volser": "L00000"})
    assert r["file"] == "L00000.het"
    assert open(os.path.join(media, "L00000.het"), "rb").read() == open(os.path.join(tl.dir, "data", "cache", "L00000.het"), "rb").read()
    assert se.api.post(C + "/tape-libraries/TL01/export", {"volser": "L00000"}, ok=(409,))["error"].startswith("The Media Library has")
    assert "L00000.het" in [f["name"] for f in se.api.get(C + "/media")["files"]]
    # not while another host has it mounted
    tl.other.post("/api/attach/mount", {"drive": 16, "volser": "L00001"})
    assert "TL0505E" in se.api.post(C + "/tape-libraries/TL01/export", {"volser": "L00001", "file": "copy.het"}, ok=(409,))["error"]
    assert not os.path.exists(os.path.join(media, "copy.het"))
    assert "TL0107E" in se.api.post(C + "/tape-libraries/TL01/export", {"volser": "NOSUCH"}, ok=(400,))["error"]


@pytest.mark.hercules
def test_exported_and_imported_tapes_are_readable(consoles, tmp_path):
    """Hercules tier: a guest writes a library volume; its copy in the Media
    Library is read by a guest on an ordinary tape drive; imported again as a
    new volume, it is read through the library."""
    import re
    import subprocess
    import sys
    import time
    from tests.helpers import ROOT
    tl, se = lab(consoles)
    prog = tmp_path / "prog"
    for args in (["write", "0580"], ["read", "0580"], ["read:m", "0590"]):
        subprocess.run([sys.executable, os.path.join(ROOT, "examples", "tape-library-test", "mktapeprog.py"), str(prog), *args],
                       check=True, capture_output=True)
    se.api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                            "devices": ["0009 3215", "0580 3490 tl:TL01/VTD000", "0590 3490"]})
    se.api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: any(d["devnum"] == "0580" and d.get("tape_library")
                             for d in se.api.get(C + "/images/GUEST/devices", ok=None).get("devices", [])), 40)

    def run(ins):
        t = time.time()
        se.api.post(C + "/images/GUEST/actions/load", {"address": str(ins), "clear": True, "timeout": 60})

        def psw():
            ms = se.api.get(C + "/images/GUEST/messages")
            for m in ms if isinstance(ms, list) else ms.get("messages", []):
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ 0000(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(psw, 40)

    def drives():
        return {d["name"]: d["volume"] for d in tl.api.get("/api/state")["drives"] if d["volume"]}
    se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "volser": "L00000"})
    assert run(prog / "write.ins") == "600D"
    se.api.post(C + "/images/GUEST/actions/mount", {"devnum": "0580"})             # unload: given back
    assert until(lambda: not drives(), 30)
    se.api.post(C + "/tape-libraries/TL01/export", {"volser": "L00000", "file": "EXP.het"})
    se.api.post(C + "/images/GUEST/actions/mount", {"devnum": "0590", "media": "EXP.het"})
    assert run(prog / "read-m.ins") == "600D"                                      # the copy is the tape
    se.api.post(C + "/images/GUEST/actions/mount", {"devnum": "0590"})
    se.api.post(C + "/images/GUEST/actions/reset_normal", {})                      # the unloads' interrupts
    # the write overwrote the labels: the import needs a VOLSER
    assert se.api.post(C + "/tape-libraries/TL01/import", {"file": "EXP.het", "volser": "IMP001"})["volser"] == "IMP001"
    se.api.post(C + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "volser": "IMP001"})
    assert run(prog / "read.ins") == "600D"
