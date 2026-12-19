"""R4: HTTPS for the tape library and storage consoles (--tls), and the SE's
pinning of their certificates: a definition at an https:// address keeps the
certificate's SHA-256 fingerprint and refuses another certificate."""
import glob
import http.client
import os
import re

import pytest

from tests.helpers import Client, until

C = "/api/cpcs/0C0003"


def printed_fingerprint(console) -> str:
    return re.findall(r"certificate fingerprint \(SHA-256\)\s+([0-9A-F:]{95})", open(console.log).read())[-1]


def tape_lab(consoles):
    tl, se = consoles("tape", "--tls"), consoles("se")
    assert tl.url.startswith("https://")
    tapi = tl.setup_admin()
    tapi.post("/api/volumes/insert", {"first": "L00000", "count": 2, "category": "0002"})
    key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    se.setup_se("0C0003")
    return tl, se, key


def test_plain_http_is_refused_by_an_https_console(consoles):
    tl = consoles("tape", "--tls")
    with pytest.raises((http.client.RemoteDisconnected, ConnectionError, OSError)):
        Client(tl.url.replace("https://", "http://")).get("/api/info", ok=None)
    assert Client(tl.url).get("/api/info")["mtm"] == "3957-VEC"


def test_se_pins_the_tape_library_certificate(consoles):
    tl, se, key = tape_lab(consoles)
    fp = printed_fingerprint(tl)
    bad = "AA:" * 31 + "AA"
    assert "not " + bad in se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key, "fingerprint": bad}, ok=(400,))["error"]
    assert "hexadecimal" in se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key, "fingerprint": "xyz"}, ok=(400,))["error"]
    r = se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key})       # trust on first use
    assert r["fingerprint"] == fp
    lst = until(lambda: [x for x in se.api.get(C + "/tape-libraries") if x["connected"]], 15)
    assert lst and lst[0]["fingerprint"] == fp
    # requests over HTTPS: a library request goes through the pinned connection
    lines = se.api.post(C + "/tape-libraries/TL01/request", {"keywords": ["STATUS"]})["lines"]
    assert lines[0].startswith("LIBRARY REQUEST STATUS")
    # another certificate (the console's key and certificate replaced) is refused
    tl.stop()
    for f in glob.glob(os.path.join(tl.dir, "data", "https-*.pem")):
        os.remove(f)
    tl.restart()
    new = printed_fingerprint(tl)
    assert new != fp
    assert until(lambda: not se.api.get(C + "/tape-libraries")[0]["connected"], 15)
    lst = until(lambda: se.api.get(C + "/tape-libraries")[0]["error"], 30)
    assert lst, "the SE should say why it cannot connect"
    err = se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key}, ok=(400,))["error"]
    assert "certificate changed" in err and new in err
    assert se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key, "fingerprint": new.replace(":", "").lower()})["fingerprint"] == new
    assert until(lambda: se.api.get(C + "/tape-libraries")[0]["connected"], 15)


def test_se_attaches_to_an_https_storage_console(consoles):
    st, se = consoles("storage", "--tls"), consoles("se")
    api = st.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser SY 8000-8001",
                 'mkhostconnect -profile "IBM System z - FICON" -host 0C0003 cpc1']:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    key = api.get("/api/hosts/0/key")["key"]
    se.setup_se("0C0003")
    r = se.api.put(C + "/storage-systems/DS01", {"url": st.url, "key": key})
    assert r["fingerprint"] == printed_fingerprint(st) and r["volumes"] == 2
    lst = until(lambda: [x for x in se.api.get(C + "/storage-systems") if x["connected"]], 15)
    assert [v["id"] for v in lst[0]["volumes"]] == ["8000", "8001"]
    # a volume made now reaches the SE over the pinned event stream
    api.post("/api/dscli", {"command": "mkckdvol -extpool P0 -cap 1113 8002", "confirmed": True})
    assert until(lambda: "8002" in [v["id"] for v in se.api.get(C + "/storage-systems")[0]["volumes"]], 15)


def test_dscli_pins_the_storage_console_certificate(consoles, capsys):
    """dscli to an https:// console: refused without -fingerprint (it says
    which one the console shows), runs with the right one, refuses another."""
    from hmcse.storage import dscli_client
    st = consoles("storage", "--tls")
    st.setup_admin()
    fp = printed_fingerprint(st)
    args = ["-hmc1", st.url, "-user", "admin", "-passwd", "Passw0rd1"]
    assert dscli_client.main(args + ["lssi"]) == dscli_client.RC_CONN
    assert f"CMUN00036E" in capsys.readouterr().err and fp in open(st.log).read()
    assert dscli_client.main(args + ["-fingerprint", fp, "lssi"]) == 0
    assert "IBM.2107" in capsys.readouterr().out
    wrong = fp[:-2] + ("00" if not fp.endswith("00") else "11")
    assert dscli_client.main(args + ["-fingerprint", wrong, "lssi"]) == dscli_client.RC_CONN
    assert "not " + wrong in capsys.readouterr().err


@pytest.mark.hercules
def test_guest_dasd_io_through_an_https_storage_console(consoles, tmp_path):
    """A partition writes and reads a storage system volume: its I/O goes
    through the SE's tunnel to the console over wss://, the certificate pinned."""
    import subprocess
    import sys
    import time
    from tests.helpers import ROOT
    st, se = consoles("storage", "--tls"), consoles("se")
    api = st.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser SY 8000",
                 'mkhostconnect -profile "IBM System z - FICON" -host 0C0003 cpc1']:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    se.setup_se("0C0003")
    se.api.put(C + "/storage-systems/DS01", {"url": st.url, "key": api.get("/api/hosts/0/key")["key"]})
    assert until(lambda: [x for x in se.api.get(C + "/storage-systems") if x["connected"]], 15)
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        subprocess.run([sys.executable, os.path.join(ROOT, "examples", "shared-volume-test", "mkprog.py"), str(prog), mode, "0B80"],
                       check=True, capture_output=True)
    se.api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                            "devices": ["0009 3215", "0B80 3390 ds8k:DS01/8000"]})
    se.api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: se.api.get(C + "/images/GUEST/devices", ok=None).get("devices"), 40)

    def run(ins):
        t = time.time()
        se.api.post(C + "/images/GUEST/actions/load", {"address": str(ins), "clear": True, "timeout": 60})

        def psw():
            ms = se.api.get(C + "/images/GUEST/messages")
            ms = ms if isinstance(ms, list) else ms.get("messages", [])
            for m in ms:
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ 0000(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(psw, 40)
    assert run(prog / "write.ins") == "600D"
    assert run(prog / "read.ins") == "600D"
