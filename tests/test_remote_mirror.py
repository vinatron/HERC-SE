"""Metro Mirror and Global Copy between two storage consoles, with guests
(hercules tier): a write to a Metro Mirror primary is on its secondary when
the guest's I/O ends; a Global Copy secondary has it once the queue is sent;
a paused pair does not get later writes; failoverpprc makes the secondaries
usable by the secondary's own hosts."""
import asyncio
import time

import pytest

from tests.helpers import Client, free_port, until
from tests.test_consistency import SETUP
from tests.test_hercules import _tunnel_proxy, guest, mkprog

pytestmark = pytest.mark.hercules


def test_metro_mirror_and_global_copy(consoles, tmp_path):
    prim, sec = consoles("storage"), consoles("storage")
    pa, sa = prim.setup_admin(), sec.setup_admin()

    def ds(api, line):
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert r["rc"] == 0, (line, r["output"])
        return r["output"]
    for line in SETUP[:3] + ["mklcu -qty 1 -id 90 -ss 9090", "mkckdvol -extpool P0 -cap 1113 -volser SB 9000-9001",
                             'mkhostconnect -profile "HERC-SE Remote Mirror" -host PRIMARY primary',
                             'mkhostconnect -profile "IBM System z - FICON" -host DR dr']:
        ds(sa, line)
    for line in SETUP[:4] + ["mkckdvol -extpool P0 -cap 1113 -volser PA 8000-8001",
                             'mkhostconnect -profile "IBM System z - FICON" -host PROD prod']:
        ds(pa, line)
    peer, dr, prod = (sa.get("/api/hosts/0/key")["key"], sa.get("/api/hosts/1/key")["key"],
                      pa.get("/api/hosts/0/key")["key"])
    assert until(lambda: all(v["online"] for v in Client(prim.url, prod).get("/api/attach/info")["volumes"]), 30)
    system = sa.get("/api/state")["system"]
    remote = system["image_id"]
    primary_id = pa.get("/api/state")["system"]["image_id"]
    ds(pa, f"mkpprcpath -remotedev {remote} -remotewwnn {system['wwnn']} -srclss 80 -tgtlss 90 -remoteurl {sec.url} "
           f"-remotekey {peer} I0000:I0100")
    ds(pa, f"mkpprc -remotedev {remote} -type mmir 8000:9000")
    ds(pa, f"mkpprc -remotedev {remote} -type gcp 8001:9001")

    def pair(key):
        row = next(x for x in ds(pa, "lspprc -l").splitlines() if x.startswith(key))
        return row, int(row.split()[-2])            # the row, its writes not yet sent (OutOfSync)

    prog = tmp_path / "prog"
    for dev in ("0B80", "0B81"):
        for mode, text in (("write:one", "MIRROR ONE"), ("read:one", "MIRROR ONE"), ("write:two", "MIRROR TWO"),
                           ("read:two", "MIRROR TWO")):
            mkprog(prog / dev, mode, dev, text)

    async def go():
        p1 = free_port()
        s1 = await _tunnel_proxy(prim.url, prod, p1)
        try:
            a = [f"0B80 3390 127.0.0.1:{p1}:8000", f"0B81 3390 127.0.0.1:{p1}:8001"]
            assert await guest(str(tmp_path), a, prog / "0B80" / "write-one.ins") == "600D"
            assert await guest(str(tmp_path), a, prog / "0B81" / "write-one.ins") == "600D"
            assert await asyncio.get_running_loop().run_in_executor(None, lambda: until(lambda: pair("8001:9001")[1] == 0, 30))
            assert "Full Duplex" in pair("8000:9000")[0] and "Metro Mirror" in pair("8000:9000")[0]
            ds(pa, f"pausepprc -remotedev {remote} 8001:9001")
            assert "Suspended" in pair("8001:9001")[0]
            assert await guest(str(tmp_path), a, prog / "0B81" / "write-two.ins") == "600D"     # not mirrored
        finally:
            s1.close()
        # the secondary: its volumes are targets until failoverpprc
        assert "Target Full Duplex" in ds(sa, "lspprc")
        ds(sa, f"failoverpprc -remotedev {primary_id} -type mmir 9000:8000 9001:8001")
        assert until(lambda: all(v["online"] for v in Client(sec.url, dr).get("/api/attach/info")["volumes"]), 30)
        p2 = free_port()
        s2 = await _tunnel_proxy(sec.url, dr, p2)
        try:
            b = [f"0B80 3390 127.0.0.1:{p2}:9000", f"0B81 3390 127.0.0.1:{p2}:9001"]
            assert await guest(str(tmp_path), b, prog / "0B80" / "read-one.ins") == "600D"     # Metro Mirror
            assert await guest(str(tmp_path), b, prog / "0B81" / "read-one.ins") == "600D"     # Global Copy, sent
            assert await guest(str(tmp_path), b, prog / "0B81" / "read-two.ins") == "0BA5"     # written while paused
        finally:
            s2.close()
    asyncio.run(go())
    ds(pa, f"rmpprc -remotedev {remote} 8000:9000 8001:9001")


def test_metro_mirror_within_one_storage_system(consoles, tmp_path):
    """A pair between two LSSs of one storage system: the path names the
    storage system itself."""
    st = consoles("storage")
    api = st.setup_admin()

    def ds(line):
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert r["rc"] == 0, (line, r["output"])
        return r["output"]
    for line in SETUP[:4] + ["mklcu -qty 1 -id 82 -ss 8082", "mkckdvol -extpool P0 -cap 1113 -volser LA 8000",
                             "mkckdvol -extpool P0 -cap 1113 -volser LB 8200",
                             'mkhostconnect -profile "IBM System z - FICON" -host PROD prod']:
        ds(line)
    me = api.get("/api/state")["system"]["image_id"]
    out = ds(f"mkpprcpath -remotedev {me} -srclss 80 -tgtlss 82 I0000:I0001")
    assert "CMUC00149I" in out
    ds(f"mkpprc -remotedev {me} -type mmir 8000:8200")
    prod = api.get("/api/hosts/0/key")["key"]
    assert until(lambda: all(v["online"] for v in Client(st.url, prod).get("/api/attach/info")["volumes"]), 30)
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        mkprog(prog, f"{mode}:l", "0B80", "WITHIN ONE STORAGE SYSTEM")

    async def go():
        p = free_port()
        s = await _tunnel_proxy(st.url, prod, p)
        try:
            assert await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{p}:8000"], prog / "write-l.ins") == "600D"
            assert "Full Duplex" in ds("lspprc")
            ds(f"failoverpprc -remotedev {me} -type mmir 8200:8000")
            assert await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{p}:8200"], prog / "read-l.ins") == "600D"
        finally:
            s.close()
    asyncio.run(go())


def test_metro_mirror_to_an_https_storage_console(consoles, tmp_path):
    """The path pins the secondary's certificate (a wrong fingerprint is
    refused); the pair's copy and mirror session go over https."""
    prim, sec = consoles("storage", "--tls"), consoles("storage", "--tls")
    pa, sa = prim.setup_admin(), sec.setup_admin()

    def ds(api, line, rc=0):
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert (r["rc"] == 0) == (rc == 0), (line, r["output"])
        return r["output"]
    for line in SETUP[:3] + ["mklcu -qty 1 -id 90 -ss 9090", "mkckdvol -extpool P0 -cap 1113 -volser SB 9000",
                             'mkhostconnect -profile "HERC-SE Remote Mirror" -host PRIMARY primary',
                             'mkhostconnect -profile "IBM System z - FICON" -host DR dr']:
        ds(sa, line)
    for line in SETUP[:4] + ["mkckdvol -extpool P0 -cap 1113 -volser PA 8000",
                             'mkhostconnect -profile "IBM System z - FICON" -host PROD prod']:
        ds(pa, line)
    peer, dr, prod = sa.get("/api/hosts/0/key")["key"], sa.get("/api/hosts/1/key")["key"], pa.get("/api/hosts/0/key")["key"]
    system = sa.get("/api/state")["system"]
    path = f"mkpprcpath -remotedev {system['image_id']} -srclss 80 -tgtlss 90 -remoteurl {sec.url} -remotekey {peer}"
    assert "CMUN03222E" in ds(pa, path + " -remotefingerprint " + "AB:" * 31 + "AB I0000:I0100", rc=1)
    ds(pa, path + " I0000:I0100")
    ds(pa, f"mkpprc -remotedev {system['image_id']} -type mmir 8000:9000")
    assert until(lambda: all(v["online"] for v in Client(prim.url, prod).get("/api/attach/info")["volumes"]), 30)
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        mkprog(prog, f"{mode}:t", "0B80", "MIRRORED OVER HTTPS")

    async def go():
        p1 = free_port()
        # what an SE's tunnel does, over wss (the consoles' certificates are self-signed)
        import aiohttp
        import ssl as _ssl
        ctx = _ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, _ssl.CERT_NONE

        async def proxy(url, key, port):
            async def handle(r, w):
                async with aiohttp.ClientSession() as http:
                    async with http.ws_connect(url.replace("https", "wss") + "/api/attach/tunnel", ssl=ctx,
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
                        await asyncio.wait([asyncio.create_task(up()), asyncio.create_task(down())],
                                           return_when=asyncio.FIRST_COMPLETED)
                w.close()
            return await asyncio.start_server(handle, "127.0.0.1", port)
        s1 = await proxy(prim.url, prod, p1)
        try:
            assert await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{p1}:8000"], prog / "write-t.ins") == "600D"
        finally:
            s1.close()
        assert "Full Duplex" in ds(pa, "lspprc")
        ds(sa, f"failoverpprc -remotedev {pa.get('/api/state')['system']['image_id']} -type mmir 9000:8000")
        assert until(lambda: all(v["online"] for v in Client(sec.url, dr).get("/api/attach/info")["volumes"]), 30)
        p2 = free_port()
        s2 = await proxy(sec.url, dr, p2)
        try:
            assert await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{p2}:9000"], prog / "read-t.ins") == "600D"
        finally:
            s2.close()
    asyncio.run(go())


async def _timed_guest(folder, devices, ins):
    """Like test_hercules.guest, with the time the program ended: (code, time)."""
    import re as _re
    from tests.helpers import hercules_bin
    cnf = folder / f"t{free_port()}.cnf"
    cnf.write_text("ARCHMODE ESA/390\nMAINSIZE 16\nNUMCPU 1\nCNSLPORT 0\n0009 3215\n" + "\n".join(devices) + "\n")
    p = await asyncio.create_subprocess_exec(hercules_bin(), "-f", str(cnf), stdin=asyncio.subprocess.PIPE,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=str(folder))
    await asyncio.sleep(2)
    p.stdin.write(f"ipl {ins}\n".encode())
    await p.stdin.drain()
    code, t = None, None
    try:
        while True:
            line = await asyncio.wait_for(p.stdout.readline(), 90)
            if not line:
                break
            m = _re.search(r"disabled wait state \S+ 0000(\w{4})", line.decode(errors="replace"))
            if m:
                code, t = m.group(1), time.time()
                break
    finally:
        p.stdin.write(b"quit\n")
        await p.stdin.drain()
        try:
            await asyncio.wait_for(p.communicate(), 30)
        except asyncio.TimeoutError:
            p.kill()
    return code, t


def _two_consoles(consoles):
    prim, sec = consoles("storage"), consoles("storage")
    pa, sa = prim.setup_admin(), sec.setup_admin()

    def ds(api, line, rc=0):
        r = api.post("/api/dscli", {"command": line, "confirmed": True})
        assert (r["rc"] == 0) == (rc == 0), (line, r["output"])
        return r["output"]
    for line in SETUP[:3] + ["mklcu -qty 1 -id 90 -ss 9090", "mkckdvol -extpool P0 -cap 1113 -volser SB 9000-9001",
                             'mkhostconnect -profile "HERC-SE Remote Mirror" -host PRIMARY primary',
                             'mkhostconnect -profile "IBM System z - FICON" -host DR dr']:
        ds(sa, line)
    for line in SETUP[:4] + ["mkckdvol -extpool P0 -cap 1113 -volser PA 8000-8001",
                             'mkhostconnect -profile "IBM System z - FICON" -host PROD prod',
                             'mkhostconnect -profile "HERC-SE Remote Mirror" -host SECONDARY secondary']:
        ds(pa, line)
    k = {"a_peer": pa.get("/api/hosts/1/key")["key"], "a_prod": pa.get("/api/hosts/0/key")["key"],
         "b_peer": sa.get("/api/hosts/0/key")["key"], "b_dr": sa.get("/api/hosts/1/key")["key"]}
    A, B = pa.get("/api/state")["system"], sa.get("/api/state")["system"]
    for api, key, url in ((pa, k["a_prod"], prim.url), (sa, k["b_dr"], sec.url)):
        assert until(lambda: all(v["online"] for v in Client(url, key).get("/api/attach/info")["volumes"]), 30)
    return prim, sec, pa, sa, ds, k, A["image_id"], B["image_id"]


def test_failover_and_failback(consoles, tmp_path):
    """A to B; failover at B, B's host writes; failbackpprc at B copies B to A
    (A's old pair suspended); failover and failback at A give the first
    direction back."""
    prim, sec, pa, sa, ds, k, a_id, b_id = _two_consoles(consoles)
    ds(pa, f"mkpprcpath -remotedev {b_id} -srclss 80 -tgtlss 90 -remoteurl {sec.url} -remotekey {k['b_peer']} I0000:I0100")
    ds(pa, f"mkpprc -remotedev {b_id} -type mmir 8000:9000")
    prog = tmp_path / "prog"
    for mode, text in (("write:one", "SITE ONE"), ("read:one", "SITE ONE"), ("write:two", "SITE TWO"), ("read:two", "SITE TWO"),
                       ("write:three", "SITE THREE"), ("read:three", "SITE THREE")):
        mkprog(prog, mode, "0B80", text)

    async def run(url, key, vol, ins):
        p = free_port()
        s = await _tunnel_proxy(url, key, p)
        try:
            return await guest(str(tmp_path), [f"0B80 3390 127.0.0.1:{p}:{vol}"], prog / ins)
        finally:
            s.close()

    async def go():
        assert await run(prim.url, k["a_prod"], "8000", "write-one.ins") == "600D"
        ds(sa, f"failoverpprc -remotedev {a_id} -type mmir 9000:8000")
        assert until(lambda: all(v["online"] for v in Client(sec.url, k["b_dr"]).get("/api/attach/info")["volumes"]), 30)
        assert await run(sec.url, k["b_dr"], "9000", "read-one.ins") == "600D"
        assert await run(sec.url, k["b_dr"], "9000", "write-two.ins") == "600D"        # production at site B
        ds(sa, f"mkpprcpath -remotedev {a_id} -srclss 90 -tgtlss 80 -remoteurl {prim.url} -remotekey {k['a_peer']} I0100:I0000")
        out = ds(sa, f"failbackpprc -remotedev {a_id} -type mmir 9000:8000")
        assert "CMUC00197I" in out
        assert "9000:8000" in ds(sa, "lspprc") and "Full Duplex" in ds(sa, "lspprc")
        a_pairs = ds(pa, "lspprc")
        assert "Suspended" in a_pairs and "Target Full Duplex" in a_pairs, a_pairs     # A's old pair; 8000 is B's target
        # back to site A
        ds(pa, f"failoverpprc -remotedev {b_id} -type mmir 8000:9000")
        assert until(lambda: all(v["online"] for v in Client(prim.url, k["a_prod"]).get("/api/attach/info")["volumes"]), 30)
        assert await run(prim.url, k["a_prod"], "8000", "read-two.ins") == "600D"     # site B's write is at site A
        ds(pa, f"failbackpprc -remotedev {b_id} -type mmir 8000:9000")
        assert await run(prim.url, k["a_prod"], "8000", "write-three.ins") == "600D"
        assert "the other storage system failed back" in ds(sa, "lspprc -l") or "Suspended" in ds(sa, "lspprc")
        ds(sa, f"failoverpprc -remotedev {a_id} -type mmir 9000:8000")
        assert until(lambda: all(v["online"] for v in Client(sec.url, k["b_dr"]).get("/api/attach/info")["volumes"]), 30)
        assert await run(sec.url, k["b_dr"], "9000", "read-three.ins") == "600D"      # mirrored A to B again
    asyncio.run(go())


def test_freeze_and_unfreeze(consoles, tmp_path):
    """freezepprc suspends the LSS pair's pairs and holds the primaries' host
    I/O: a guest's write waits; after unfreezepprc writes go on, not mirrored."""
    prim, sec, pa, sa, ds, k, a_id, b_id = _two_consoles(consoles)
    ds(pa, f"mkpprcpath -remotedev {b_id} -srclss 80 -tgtlss 90 -remoteurl {sec.url} -remotekey {k['b_peer']} I0000:I0100")
    ds(pa, f"mkpprc -remotedev {b_id} -type mmir 8000:9000 8001:9001")
    prog = tmp_path / "prog"
    for mode, text in (("write:one", "BEFORE FREEZE"), ("read:one", "BEFORE FREEZE"), ("write:two", "AFTER FREEZE"),
                       ("read:two", "AFTER FREEZE")):
        mkprog(prog, mode, "0B80", text)

    async def go():
        p = free_port()
        s = await _tunnel_proxy(prim.url, k["a_prod"], p)
        try:
            a = [f"0B80 3390 127.0.0.1:{p}:8000"]
            assert await guest(str(tmp_path), a, prog / "write-one.ins") == "600D"
            assert "CMUC00161W" in ds(pa, f"freezepprc -remotedev {b_id} 80:90")
            rows = [x for x in ds(pa, "lspprc -l").splitlines() if x.startswith(("8000:", "8001:"))]
            assert len(rows) == 2 and all("Suspended" in x and "Freeze" in x for x in rows), rows
            # the guest's write waits while frozen; it ends once unfreezepprc is given
            run = asyncio.create_task(_timed_guest(tmp_path, a, prog / "write-two.ins"))
            await asyncio.sleep(8)
            assert not run.done()
            t_unfreeze = time.time()
            assert "CMUC00198I" in ds(pa, f"unfreezepprc -remotedev {b_id} 80:90")
            code, t_end = await run
            assert code == "600D" and t_end >= t_unfreeze, (code, t_end - t_unfreeze)
            assert not any("timed out" in e["text"] for e in pa.get("/api/state")["events"])
        finally:
            s.close()
        ds(sa, f"failoverpprc -remotedev {a_id} -type mmir 9000:8000")
        assert until(lambda: all(v["online"] for v in Client(sec.url, k["b_dr"]).get("/api/attach/info")["volumes"]), 30)
        p2 = free_port()
        s2 = await _tunnel_proxy(sec.url, k["b_dr"], p2)
        try:
            b = [f"0B80 3390 127.0.0.1:{p2}:9000"]
            assert await guest(str(tmp_path), b, prog / "read-one.ins") == "600D"         # the consistency group
            assert await guest(str(tmp_path), b, prog / "read-two.ins") in ("0BA4", "0BA5")   # after it: not mirrored
        finally:
            s2.close()
    asyncio.run(go())
