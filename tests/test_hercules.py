"""Hercules tier: guest programs and Hercules clients on a real Hercules.

  * the tape library end to end with two CPCs (examples/tape-library-test/e2e.py)
  * the storage system's device servers: which host may open which volume
  * FlashCopy: a point-in-time copy of a volume while a host uses it
"""
import asyncio
import os
import re
import subprocess
import sys

import aiohttp
import pytest

from hmcse.common import ConfigFile
from hmcse.hercules import build_config
from hmcse.storage import dscli
from hmcse.storage.devices import DeviceServers
from hmcse.storage.flash import FlashCopy
from hmcse.storage.model import Storage
from tests.helpers import ROOT, Client, free_port, hercules_bin, until

pytestmark = pytest.mark.hercules


def test_tape_library_end_to_end(tmp_path):
    p = subprocess.run([sys.executable, os.path.join(ROOT, "examples", "tape-library-test", "e2e.py"), str(tmp_path / "e2e")],
                       capture_output=True, text=True, timeout=900, cwd=ROOT)
    assert p.returncode == 0 and "16 of 16 checks passed" in p.stdout, p.stdout[-3000:] + p.stderr[-2000:]


# ------------------------------------------------------------ guest programs

def mkprog(folder, mode, devnum, text):
    subprocess.run([sys.executable, os.path.join(ROOT, "examples", "shared-volume-test", "mkprog.py"), str(folder), mode, devnum, text],
                   check=True, capture_output=True)


async def guest(folder, devices, ins, hold=0.0):
    """A Hercules client that loads ins and ends in a disabled wait: the PSW's
    address (600D success, 0BA4 I/O error, 0BA5 data differs). hold: seconds
    it keeps the device after the program ended."""
    name = f"g{free_port()}"
    cnf = os.path.join(folder, name + ".cnf")
    with open(cnf, "w") as f:
        f.write("ARCHMODE ESA/390\nMAINSIZE 16\nNUMCPU 1\nCNSLPORT 0\n0009 3215\n" + "\n".join(devices) + "\n")
    p = await asyncio.create_subprocess_exec(hercules_bin(), "-f", cnf, stdin=asyncio.subprocess.PIPE,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=folder)
    await asyncio.sleep(2)
    p.stdin.write(f"ipl {ins}\n".encode())
    await p.stdin.drain()
    await asyncio.sleep(4 + hold)
    p.stdin.write(b"quit\n")
    await p.stdin.drain()
    try:
        out = (await asyncio.wait_for(p.communicate(), 60))[0].decode(errors="replace")
    except asyncio.TimeoutError:
        p.kill()
        out = (await p.communicate())[0].decode(errors="replace")
    m = re.search(r"disabled wait state \S+ 0000(\w{4})", out)
    return m.group(1) if m else "no wait PSW: " + out[-300:]


def test_flashcopy_point_in_time(tmp_path):
    """Write ONE on 8003; FlashCopy 8003 to 8002 while a host holds 8003;
    write TWO on 8003: 8003 has TWO, 8002 has ONE (and not TWO)."""
    prog = tmp_path / "prog"
    for mode, text in (("write:one", "RECORD ONE"), ("read:one", "RECORD ONE"), ("write:two", "RECORD TWO"), ("read:two", "RECORD TWO")):
        mkprog(prog, mode, "0B80", text)

    async def go():
        st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
        ds = DeviceServers(st)
        FlashCopy(st, ds)
        await ds.start()
        sess = dscli.Session("admin", ["admin"], st)
        run = lambda c: dscli.run_async(st, sess, c, confirmed=True)   # noqa: E731
        try:
            for c in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                      "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser FL 8002-8003"]:
                text, rc, _ = await run(c)
                assert rc == 0, (c, text)
            await asyncio.sleep(2)
            port = ds.port_of("8003")
            dev = lambda vol: [f"0B80 3390 127.0.0.1:{port}:{vol}"]  # noqa: E731
            folder = str(tmp_path)
            assert await guest(folder, dev("8003"), prog / "write-one.ins") == "600D"
            held = asyncio.create_task(guest(folder, dev("8003"), prog / "read-one.ins", hold=12))
            await asyncio.sleep(6)
            text, rc, _ = await run("mkflash -bnr off 8003:8002")
            assert rc == 0, text
            assert await held == "600D"                                  # the host kept working during the copy
            assert await guest(folder, dev("8003"), prog / "write-two.ins") == "600D"
            assert await guest(folder, dev("8003"), prog / "read-two.ins") == "600D"
            assert await guest(folder, dev("8002"), prog / "read-one.ins") == "600D"
            assert await guest(folder, dev("8002"), prog / "read-two.ins") == "0BA5"
            text, rc, _ = await run("mkflash 8003:8003")
            assert rc != 0
        finally:
            await ds.stop()

    asyncio.run(go())


# ---------------------------------------------- storage device servers

async def _tunnel_proxy(url, key, listen):
    """What an SE does for a storage volume: a loopback listener whose
    connections go through the console's attachment tunnel."""
    async def handle(r, w):
        async with aiohttp.ClientSession() as http:
            async with http.ws_connect(url.replace("http", "ws") + "/api/attach/tunnel",
                                       headers={"Authorization": f"Bearer {key}", "X-CPC": "TEST"}) as ws:
                async def up():
                    while True:
                        b = await r.read(65536)
                        if not b:
                            break
                        await ws.send_bytes(b)

                async def down():
                    async for m in ws:
                        if m.type != aiohttp.WSMsgType.BINARY:
                            break
                        w.write(m.data)
                        await w.drain()
                await asyncio.wait([asyncio.create_task(up()), asyncio.create_task(down())], return_when=asyncio.FIRST_COMPLETED)
        w.close()
    return await asyncio.start_server(handle, "127.0.0.1", listen)


def test_device_servers_check_the_host(consoles, tmp_path):
    """A FICON host gets its CKD volume, an FCP host the FB volume of its
    volume group, and not a CKD volume outside it."""
    c = consoles("storage")
    api = c.setup_admin()
    for line in ["mkarray -raidtype 5 -arsite S1", "mkarray -raidtype 5 -arsite S5", "mkextpool -rankgrp 0 -stgtype ckd ckd0",
                 "mkextpool -rankgrp 0 -stgtype fb fb0", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mkrank -array A1 -stgtype fb -extpool P2", "mklcu -qty 1 -id 80 -ss 8080",
                 "mkckdvol -extpool P0 -cap 3339 -volser TST 8000-8001", "mkfbvol -extpool P2 -cap 2 1000",
                 "mkvolgrp -type scsimask -volume 1000 fbgrp", 'mkhostconnect -profile "IBM System z - FICON" -host TEST cpc_ficon',
                 'mkhostconnect -wwname 5005076300C00001 -profile "IBM zSeries - zLinux" -volgrp V0 cpc_fcp']:
        assert api.post("/api/dscli", {"command": line})["rc"] == 0, line
    ficon, fcp = api.get("/api/hosts/0/key")["key"], api.get("/api/hosts/1/key")["key"]
    for key in (ficon, fcp):            # each LCU's and LSS's device server is up
        assert until(lambda: all(v["online"] for v in Client(c.url, key).get("/api/attach/info")["volumes"]), 30)
    assert until(lambda: all(x["running"] for x in api.get("/api/state")["servers"]), 30)

    async def go():
        p1, p2 = free_port(), free_port()
        s1, s2 = await _tunnel_proxy(c.url, ficon, p1), await _tunnel_proxy(c.url, fcp, p2)
        cfg = tmp_path / "client.cnf"
        cfg.write_text(build_config({"numcpu": 1, "mainsize": 16, "statements": [], "devices": [
            f"0A80 3390 127.0.0.1:{p1}:8000", f"0B00 9336 127.0.0.1:{p2}:1000", f"0B01 3390 127.0.0.1:{p2}:8001"]}))
        proc = await asyncio.create_subprocess_exec(hercules_bin(), "-f", str(cfg), "EXTERNALGUI", cwd=str(tmp_path),
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        await asyncio.sleep(4)
        proc.stdin.write(b"devlist\nquit\n")
        await proc.stdin.drain()
        out = (await asyncio.wait_for(proc.stdout.read(), 60)).decode(errors="replace")
        s1.close()
        s2.close()
        return out

    out = asyncio.run(go())
    lines = {m.group(1): m.group(0) for m in re.finditer(r"HHC02279I 0:(\w{4}) .*", out)}
    assert "0A80" in lines and "[3339 cyls]" in lines["0A80"], out[-2500:]
    assert "[0,4194304]" in lines["0B00"], out
    assert "[0 cyls]" in lines["0B01"], out                          # refused: not in the FCP host's volume group
    events = [e["text"] for e in api.get("/api/state")["events"]]
    assert any("cpc_fcp asked for volume 8001, which it may not use" in e for e in events), events[-5:]


def test_imported_image_keeps_its_data(tmp_path):
    """R13: a guest writes a record on a plain (uncompressed) 3390 image; the
    image is imported into the storage system (converted with ckd2cckd); a
    guest reads the record back through the storage system's device server."""
    import shutil
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        mkprog(prog, mode, "0B80", "WRITTEN BEFORE THE IMPORT")
    img = tmp_path / "old.ckd"
    subprocess.run([os.path.join(os.path.dirname(hercules_bin()), "dasdinit"), str(img), "3390", "OLD001", "30"],
                   check=True, capture_output=True)

    async def go():
        assert await guest(str(tmp_path), [f"0B80 3390 {img}"], prog / "write.ins") == "600D"
        st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
        ds = DeviceServers(st)
        await ds.start()
        sess = dscli.Session("admin", ["admin"], st)
        try:
            for c in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                      "mklcu -qty 1 -id 80 -ss 8080"]:
                text, rc, _ = await dscli.run_async(st, sess, c, confirmed=True)
                assert rc == 0, (c, text)
            os.makedirs(st.import_dir, exist_ok=True)
            shutil.copyfile(img, os.path.join(st.import_dir, "old.ckd"))
            text, rc, _ = await dscli.run_async(st, sess, "importvol -extpool P0 -file old.ckd -volser OLD001 8000", confirmed=True)
            assert rc == 0, text
            v = st.d["volumes"]["8000"]
            assert v["cyl"] == 30 and open(st.vol_file(v), "rb").read(8) == b"CKD_C370"      # stored compressed
            await asyncio.sleep(3)
            port = ds.port_of("8000")
            assert await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{port}:8000"], prog / "read.ins") == "600D"
        finally:
            await ds.stop()

    asyncio.run(go())


def test_release_space_of_a_live_thin_volume(tmp_path):
    """R11: a guest writes a space-efficient volume behind a device server;
    releasing its space erases it (the record is gone) and leaves it usable."""
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        mkprog(prog, mode, "0B80", "ON A THIN VOLUME")

    async def go():
        st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
        ds = DeviceServers(st)
        FlashCopy(st, ds)
        await ds.start()
        sess = dscli.Session("admin", ["admin"], st)
        run = lambda c: dscli.run_async(st, sess, c, confirmed=True)   # noqa: E731
        try:
            for c in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                      "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -sam ese -volser THIN01 8000"]:
                text, rc, _ = await run(c)
                assert rc == 0, (c, text)
            await asyncio.sleep(2)
            dev = lambda: [f"0B80 3390 127.0.0.1:{ds.port_of('8000')}:8000"]   # noqa: E731
            assert await guest(str(tmp_path), dev(), prog / "write.ins") == "600D"
            assert await guest(str(tmp_path), dev(), prog / "read.ins") == "600D"
            text, rc, _ = await run("initckdvol -action releasespace 8000")
            assert rc == 0, text
            await asyncio.sleep(2)
            assert await guest(str(tmp_path), dev(), prog / "read.ins") == "0BA4"      # erased: no record
            assert await guest(str(tmp_path), dev(), prog / "write.ins") == "600D"     # and usable
            assert await guest(str(tmp_path), dev(), prog / "read.ins") == "600D"
        finally:
            await ds.stop()

    asyncio.run(go())
