"""R12: FlashCopy consistency groups across commands (mkflash -freeze,
unfreezeflash) and Global Mirror (sessions; consistency groups formed on the
secondaries' FlashCopy journals)."""
import asyncio
import glob
import os
import re

import pytest

from hmcse.common import ConfigFile
from hmcse.storage import dscli, flash
from hmcse.storage.devices import DeviceServers
from hmcse.storage.flash import FlashCopy
from hmcse.storage.gmir import GlobalMirror
from hmcse.storage.model import DSError, Storage
from hmcse.storage.pprc import Mirror, RemoteMirror
from tests.helpers import Client

SETUP = ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
         "mklcu -qty 1 -id 80 -ss 8080", "mklcu -qty 1 -id 82 -ss 8082", "mkckdvol -extpool P0 -cap 1113 8000-8003", "mkckdvol -extpool P0 -cap 1113 8200-8201"]


def lab(tmp_path):
    st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    ds = DeviceServers(st)
    FlashCopy(st, ds)
    RemoteMirror(st, ds)
    GlobalMirror(st, ds)
    sess = dscli.Session("admin", ["admin"], st)

    async def run(line):
        text, rc, _ = await dscli.run_async(st, sess, line, confirmed=True)
        return text, rc
    return st, ds, run


def events(st):
    return [e["text"] for e in st.d.get("events", [])]


def test_flashcopy_consistency_group_across_lsss(tmp_path, monkeypatch):
    async def go():
        st, ds, run = lab(tmp_path)
        for line in SETUP:
            assert (await run(line))[1] == 0, line
        text, rc = await run("mkflash -freeze 8000:8001")
        assert rc == 0, text
        assert (await run("mkflash -freeze 8200:8201"))[1] == 0
        assert ds.is_frozen("8000") and ds.is_frozen("8200") and not ds.is_frozen("8001")
        waiter = asyncio.create_task(ds.wait_thawed("8200"))           # a host's I/O to 8200 waits
        text, rc = await run("unfreezeflash 80")
        assert rc == 0 and "CMUC00172I" in text and "80" in text
        assert not ds.is_frozen("8000") and ds.is_frozen("8200")
        await asyncio.sleep(0.2)
        assert not waiter.done()
        assert (await run("unfreezeflash 82"))[1] == 0
        await asyncio.wait_for(waiter, 2)
        assert (await run("unfreezeflash 99"))[1] != 0
        # without unfreezeflash the hold ends with the LSS's timeout
        monkeypatch.setattr(flash, "FREEZE_TIMEOUT", 0.3)
        assert (await run("mkflash -freeze 8002:8003"))[1] == 0
        await asyncio.wait_for(ds.wait_thawed("8002"), 3)
        assert any("consistency group hold of volume(s) 8002 (flash) timed out" in t for t in events(st))
        # a mkflash without -freeze holds nothing after it
        assert (await run("mkflash 8003:8002"))[1] == 0
        assert not ds.held
    asyncio.run(go())


class FakeSession:
    def __init__(self, block=False):
        self.writes, self.block = [], block

    async def write(self, flag, payload):
        if self.block:
            await asyncio.sleep(3600)
        await asyncio.sleep(0.01)
        self.writes.append(payload)

    async def close(self):
        pass


def test_global_mirror(tmp_path):
    async def go():
        st, ds, run = lab(tmp_path)
        for line in SETUP:
            assert (await run(line))[1] == 0, line
        pp, gm = st.pprc, st.gmir
        dev = "IBM.2107-75REMOT"
        pp.paths[f"80:90:{dev}"] = {"url": "http://remote", "key": "k", "remotedev": dev, "srclss": "80", "tgtlss": "90",
                                    "wwnn": "x", "ports": ["I0000:I0100"]}
        for s, t, typ in (("8000", "9000", "gcp"), ("8001", "9001", "gcp"), ("8002", "9002", "mmir")):
            pp.pairs[f"{s}:{t}"] = {"remotedev": dev, "type": typ, "state": "Full Duplex", "reason": "-", "outofsync": 0}
        mirrors = {}
        for k in ("8000:9000", "8001:9001"):
            m = Mirror(pp, k, pp.pairs[k])
            m.session = FakeSession()
            m.live = True
            m.task = asyncio.create_task(m._drain())
            pp.mirrors[k] = mirrors[k] = m
        calls = []

        async def remote(url, key, method, path, **kw):
            # while the journals are refreshed: the hosts go on, Global Copy sends nothing
            calls.append((path, kw["json"], ds.is_frozen("8000"), [m.flowing.is_set() for m in mirrors.values()],
                          [len(m.session.writes) for m in mirrors.values()]))
            if int(calls[-1][1]["seq"]) >= 3:
                raise DSError("CMUN03201E", "The remote storage console answered: no journal")
            return {"ok": True}
        pp._remote = remote

        # sessions
        text, rc = await run("mksession -lss 80 -volume 8000 01")
        assert rc == 0 and "CMUC00145I" in text
        assert (await run("mksession -lss 80 -volume 8000 02"))[1] != 0                 # one session per volume
        assert (await run("mksession -lss 80 -volume 8200 03"))[1] != 0                 # not of this LSS
        assert (await run("chsession -lss 80 -action add -volume 8001-8002 01"))[1] == 0
        text, _ = await run("lssession 80")
        assert "8001" in text and "8002" in text
        text, rc = await run("mkgmir -lss 80 -session 01")
        assert rc != 0 and "8002" in text                                               # a Metro Mirror pair
        assert (await run("chsession -lss 80 -action remove -volume 8002 01"))[1] == 0
        text, rc = await run("mkgmir -lss 80 -session 01 -cginterval 3600 -drain 2")
        assert rc == 0 and "CMUC00162I" in text, text
        assert (await run("rmsession -lss 80 01"))[1] != 0                              # Global Mirror runs on it
        await asyncio.sleep(0.3)                                                          # its first consistency group
        assert len(calls) == 1 and calls[0][0] == "/api/pprc-cg" and calls[0][1] == {"volumes": ["9000", "9001"], "seq": "1"}

        # writes queued before the group are on the secondaries before the journals are taken
        for i in range(5):
            await mirrors["8000:9000"].write(0, b"w%d" % i)
        assert await gm.form("80/01")
        path, body, held, flowing, sent = calls[-1]
        assert not held and flowing == [False, False] and sent[0] == 5
        assert all(m.flowing.is_set() for m in mirrors.values())

        # the remote refuses: no consistency group, counted and logged once; Global Copy goes on
        assert not await gm.form("80/01")
        assert not await gm.form("80/01")
        assert sum("a consistency group was not formed" in t for t in events(st)) == 1
        assert all(m.flowing.is_set() for m in mirrors.values())
        text, _ = await run("showgmir 80")
        assert "Running" in text and "no journal" in text and "Successful CG Percentage" in text
        assert st.d["gmir"]["80/01"]["cgs"] == 2 and st.d["gmir"]["80/01"]["failed"] == 2

        # a secondary that does not take the writes within the drain time
        mirrors["8001:9001"].session.block = True
        await mirrors["8001:9001"].write(0, b"stuck")
        await asyncio.sleep(0.05)
        assert not await gm.form("80/01")
        assert "drain time" in st.d["gmir"]["80/01"]["last_error"] and not ds.held

        assert "CMUC00163I" in (await run("pausegmir -lss 80 -session 01"))[0]
        assert "Paused" in (await run("showgmir 80"))[0]
        assert "CMUC00164I" in (await run("resumegmir -lss 80 -session 01"))[0]
        assert "CMUC00165I" in (await run("rmgmir -lss 80 -session 01"))[0]
        assert (await run("rmsession -lss 80 01"))[1] == 0
        for m in mirrors.values():
            m.task.cancel()
        await gm.stop()
    asyncio.run(go())


def test_secondary_refreshes_its_journals(consoles):
    """The remote end: POST /api/pprc-cg from the primary's attachment key
    makes a consistency group on the secondaries' FlashCopy journals."""
    c = consoles("storage")
    api = c.setup_admin()
    for line in SETUP[:5] + ["mkckdvol -extpool P0 -cap 1113 8000-8001", 'mkhostconnect -profile "HERC-SE Remote Mirror" -host DS01 primary',
                             'mkhostconnect -profile "IBM System z - FICON" -host 0C0003 cpc1']:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    peer = Client(c.url, api.get("/api/hosts/0/key")["key"])
    cpc = Client(c.url, api.get("/api/hosts/1/key")["key"])
    assert "not a Remote Mirror" in peer("POST", "/api/pprc-cg", {"volumes": ["8000"]}, ok=(409,))["error"]   # not a target yet
    # the primary's initial copy: its volume's image file, here one as mkckdvol makes it (with a real
    # Hercules the device server must be able to attach it again, for the FlashCopy's sf+)
    image = open(glob.glob(os.path.join(c.dir, "data", "pools", "P0", "8000.*"))[0], "rb").read()
    peer("PUT", "/api/pprc/8000?primary=IBM.2107-75PRIME/8200&type=gcp", raw=image)
    assert "no FlashCopy journal" in peer("POST", "/api/pprc-cg", {"volumes": ["8000"]}, ok=(409,))["error"]
    assert api.post("/api/dscli", {"command": "mkflash -record -persist -nocp 8000:8001", "confirmed": True})["rc"] == 0
    r = peer("POST", "/api/pprc-cg", {"volumes": ["8000"], "seq": "7"})
    assert r["pairs"] == ["8000:8001"]
    assert "7" in api.post("/api/dscli", {"command": "lsflash -l 8000:8001", "confirmed": True})["output"]
    cpc("POST", "/api/pprc-cg", {"volumes": ["8000"]}, ok=(403,))                    # only a remote mirror host connection


@pytest.mark.hercules
def test_flash_of_a_volume_its_server_lost_fails_at_once(consoles):
    """A volume whose file its device server could not attach (an initial
    copy that is not a volume image): mkflash fails with Hercules' answer to
    sf+, not after waiting for one."""
    import time
    c = consoles("storage")
    api = c.setup_admin()
    for line in SETUP[:5] + ["mkckdvol -extpool P0 -cap 1113 8000-8001", 'mkhostconnect -profile "HERC-SE Remote Mirror" -host DS01 primary']:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    peer = Client(c.url, api.get("/api/hosts/0/key")["key"])
    peer("PUT", "/api/pprc/8000?primary=IBM.2107-75PRIME/8200&type=gcp", raw=b"\0" * 512)
    time.sleep(2)                                   # its device server tries to attach it again
    started = time.monotonic()
    r = api.post("/api/dscli", {"command": "mkflash -nocp 8000:8001", "confirmed": True})
    assert r["rc"] != 0 and "device not found" in r["output"], r["output"]
    assert time.monotonic() - started < 30


@pytest.mark.hercules
def test_global_mirror_end_to_end(consoles, tmp_path):
    """Two storage consoles: a guest writes to the primary A (Global Copy to B
    on the secondary); Global Mirror's consistency groups bring the write to
    B's journal C. With Global Mirror paused, a later write reaches B but not C."""
    from tests.helpers import until
    from tests.test_hercules import _tunnel_proxy, guest, mkprog
    from tests.helpers import free_port
    prim, sec = consoles("storage"), consoles("storage")
    pa, sa = prim.setup_admin(), sec.setup_admin()

    def ds(api, line):
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert r["rc"] == 0, (line, r["output"])
        return r["output"]
    for line in SETUP[:3] + ["mklcu -qty 1 -id 90 -ss 9090", "mkckdvol -extpool P0 -cap 1113 -volser GB 9000-9001",
                             'mkhostconnect -profile "HERC-SE Remote Mirror" -host PRIMARY primary',
                             'mkhostconnect -profile "IBM System z - FICON" -host DR dr']:
        ds(sa, line)
    for line in SETUP[:4] + ["mkckdvol -extpool P0 -cap 1113 -volser GA 8000",
                             'mkhostconnect -profile "IBM System z - FICON" -host PROD prod']:
        ds(pa, line)
    peer_key, dr_key, prod_key = sa.get("/api/hosts/0/key")["key"], sa.get("/api/hosts/1/key")["key"], pa.get("/api/hosts/0/key")["key"]
    for api, key in ((pa, prod_key), (sa, dr_key)):
        assert until(lambda: all(v["online"] for v in Client(api.base, key).get("/api/attach/info")["volumes"]), 30)
    system = sa.get("/api/state")["system"]
    remote = system["image_id"]
    ds(pa, f"mkpprcpath -remotedev {remote} -remotewwnn {system['wwnn']} -srclss 80 -tgtlss 90 -remoteurl {sec.url} "
           f"-remotekey {peer_key} I0000:I0100")
    ds(pa, f"mkpprc -remotedev {remote} -type gcp 8000:9000")
    ds(sa, "mkflash -record -persist -nocp 9000:9001")
    ds(pa, "mksession -lss 80 -volume 8000 01")
    ds(pa, "mkgmir -lss 80 -session 01 -cginterval 10")
    cgs = lambda: int(re.search(r"Successful CGs\s+(\d+)", ds(pa, "showgmir 80")).group(1))   # noqa: E731

    prog = tmp_path / "prog"
    for mode, text in (("write:one", "GM RECORD ONE"), ("read:one", "GM RECORD ONE"), ("write:two", "GM RECORD TWO"),
                       ("read:two", "GM RECORD TWO")):
        mkprog(prog, mode, "0B80", text)

    async def go():
        p1, p2 = free_port(), free_port()
        s1, s2 = await _tunnel_proxy(prim.url, prod_key, p1), await _tunnel_proxy(sec.url, dr_key, p2)
        try:
            a, c = [f"0B80 3390 127.0.0.1:{p1}:8000"], [f"0B80 3390 127.0.0.1:{p2}:9001"]
            assert await guest(str(tmp_path), a, prog / "write-one.ins") == "600D"
            n = cgs()
            # a group formed after the write (one in progress when it was written may not have it)
            assert await asyncio.get_running_loop().run_in_executor(None, lambda: until(lambda: cgs() > n + 1, 60))
            assert await guest(str(tmp_path), c, prog / "read-one.ins") == "600D"       # C has the consistency group
            ds(pa, "pausegmir -lss 80 -session 01")
            assert await guest(str(tmp_path), a, prog / "write-two.ins") == "600D"
            await asyncio.sleep(12)
            assert await guest(str(tmp_path), c, prog / "read-one.ins") == "600D"       # still the last group
            assert await guest(str(tmp_path), c, prog / "read-two.ins") == "0BA5"
        finally:
            s1.close()
            s2.close()
    asyncio.run(go())
    text = ds(pa, "showgmir 80")
    assert "Paused" in text, text
    ds(pa, "rmgmir -lss 80 -session 01")
    ds(pa, f"rmpprc -remotedev {remote} 8000:9000")
