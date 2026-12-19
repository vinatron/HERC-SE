"""Metro Mirror and Global Copy between two storage consoles, with guests
(hercules tier): a write to a Metro Mirror primary is on its secondary when
the guest's I/O ends; a Global Copy secondary has it once the queue is sent;
a paused pair does not get later writes; failoverpprc makes the secondaries
usable by the secondary's own hosts."""
import asyncio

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
