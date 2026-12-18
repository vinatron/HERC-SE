"""The HMC with a HERC-SE Support Element: object definitions, a storage
system and a tape library defined and used through the HMC, the task checks
of the HMC's roles; and the links to Ferrite SEs left out of the Shared DASD
Server and CTC Connections. Fast tier: no partition is activated."""
import asyncio

import pytest

from tests.helpers import until


@pytest.fixture
def lab(consoles):
    """An SE (CPC 0C0003) defined on an HMC, a storage console with two volumes
    and a host for the CPC, a tape library with three scratch volumes and a host."""
    se, hmc, st, tl = consoles("se"), consoles("hmc"), consoles("storage"), consoles("tape")
    se.setup_se("0C0003")
    hmc.setup_hmc()
    sapi = st.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser SY 8000-8001",
                 'mkhostconnect -profile "IBM System z - FICON" -host 0C0003 cpc1']:
        assert sapi.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    st.key = sapi.get("/api/hosts/0/key")["key"]
    tapi = tl.setup_admin()
    tapi.post("/api/volumes/insert", {"first": "L00000", "count": 3, "category": "0002"})
    tl.key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    ac = hmc.logon("ACSADMIN")
    ac.post("/api/se-definitions", {"url": se.url, "token": se.config()["api_token"], "name": "CPC3"})
    cpcs = until(lambda: [c for c in hmc.api.get("/api/cpcs") if c["se"]["reachable"]], 30)
    assert cpcs, "the HMC did not reach the SE"
    return {"se": se, "hmc": hmc, "st": st, "tl": tl, "C": f"/api/cpcs/{cpcs[0]['id']}", "cpc": cpcs[0]}


def test_se_definition(lab):
    cpc = lab["cpc"]
    assert cpc["name"] == "0C0003" and cpc["se"]["kind"] == "hercules"
    ac = lab["hmc"].logon("ACSADMIN")
    assert ac.post("/api/se-definitions", {"url": lab["se"].url, "token": "x"}, ok=(400, 409))
    assert lab["hmc"].api.get("/api/se-definitions")[0]["kind"] == "hercules"


def test_storage_system_through_the_hmc(lab):
    hmc, C = lab["hmc"].api, lab["C"]
    r = hmc.put(C + "/storage-systems/DS01", {"url": lab["st"].url, "key": lab["st"].key})
    assert r["volumes"] == 2
    lst = until(lambda: [x for x in hmc.get(C + "/storage-systems") if x["connected"]], 15)
    assert [v["id"] for v in lst[0]["volumes"]] == ["8000", "8001"]
    op = lab["hmc"].logon("OPERATOR")
    op.get(C + "/storage-systems", ok=(403,))


def test_tape_library_through_the_hmc(lab):
    hmc, C = lab["hmc"].api, lab["C"]
    assert "refused" in hmc.put(C + "/tape-libraries/TL01", {"url": lab["tl"].url, "key": "x"}, ok=(400, 502))["error"]
    hmc.put(C + "/tape-libraries/TL01", {"url": lab["tl"].url, "key": lab["tl"].key})
    lst = until(lambda: [x for x in hmc.get(C + "/tape-libraries") if x["connected"]], 15)
    assert lst and lst[0]["name"] == "TL01"
    assert hmc.put(C + "/tape-automount", {"enabled": True, "scratch": "0002"})["enabled"]
    lines = hmc.post(C + "/tape-libraries/TL01/request", {"keywords": ["STATUS"]})["lines"]
    assert lines[0].startswith("LIBRARY REQUEST STATUS")
    vols = hmc.get(C + "/tape-libraries/TL01/volumes")
    vols = vols if isinstance(vols, list) else vols.get("volumes", [])
    assert [v["volser"] for v in vols if v.get("volser")][:3] == ["L00000", "L00001", "L00002"]
    op = lab["hmc"].logon("OPERATOR")
    op.get(C + "/tape-libraries", ok=(403,))
    op.put(C + "/tape-libraries/TL02", {"url": "http://x", "key": "y"}, ok=(403,))
    op.get(C + "/tape-libraries/TL01/volumes")                       # Mount Media's list: operators too
    events = [e["text"] for e in hmc.get("/api/console-events")]
    assert any("tape-libraries/TL01" in t for t in events)


# ---------------------------------------------------------------- Ferrite links

class _Link:
    def __init__(self, kind, cpc):
        self.kind, self.reachable = kind, True
        self.cpcs = [{"name": cpc, "images": [{"name": "IMG1"}]}]
        self.d = {"id": cpc, "name": cpc, "url": "http://x"}
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path))
        return 200, {}


class _HMC:
    def __init__(self, links):
        self.links = {lk.d["id"]: lk for lk in links}
        self.config = type("C", (), {"data": {"console_name": "HMC1", "shared_dasd": {"hmc_id": "h1", "devices": []},
                                              "ctc": {"pairs": []}}})()

    def cpc_list(self):
        return [dict(c, se={"reachable": True, "kind": lk.kind}) for lk in self.links.values() for c in lk.cpcs]


def test_ferrite_links_left_out_of_shared_dasd_and_ctc():
    from hmcse.ctc import HmcCtc
    from hmcse.hmc_shared import SharedDasdServer
    herc, fer = _Link("hercules", "HERC1"), _Link("ferrite", "FER1")
    hmc = _HMC([herc, fer])
    shared = SharedDasdServer.__new__(SharedDasdServer)
    shared.hmc, shared.proc = hmc, None
    shared.for_cpc = lambda name: []
    hmc.shared = shared
    ctc = HmcCtc.__new__(HmcCtc)
    ctc.hmc, ctc.sent, ctc.conns = hmc, {}, {}

    async def go():
        assert await shared.push() == {"HERC1": ""}
        await shared.withdraw(fer)
        assert await ctc.push(force=True) == {"HERC1": ""}
    asyncio.run(go())
    assert fer.calls == [] and len(herc.calls) == 2
    assert [c["name"] for c in ctc.status()["cpcs"]] == ["HERC1"]


def test_io_overview_groups_subsystems_by_console(lab, consoles):
    """I/O Subsystems: one row per storage system and tape library, with every
    CPC attached to it; a second CPC attached to the same consoles joins the rows."""
    hmc, st, tl = lab["hmc"], lab["st"], lab["tl"]
    C = lab["C"]
    hmc.api.put(C + "/storage-systems/DS01", {"url": st.url, "key": st.key})
    hmc.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": tl.key})
    se2 = consoles("se")
    se2.setup_se("0D0004", "2828", "H06")
    sapi, tapi = st.api, tl.api
    assert sapi.post("/api/dscli", {"command": 'mkhostconnect -profile "IBM System z - FICON" -host 0D0004 cpc2',
                                    "confirmed": True})["rc"] == 0
    hosts = {h["name"]: h for h in sapi.get("/api/state")["hosts"]}
    skey = sapi.get(f"/api/hosts/{hosts['cpc2']['id']}/key")["key"]
    tkey = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0D0004"})["result"] + "/key")["key"]
    se2.api.put("/api/cpcs/0D0004/storage-systems/DS02", {"url": st.url, "key": skey})
    se2.api.put("/api/cpcs/0D0004/tape-libraries/TLX", {"url": tl.url, "key": tkey})
    hmc.logon("ACSADMIN").post("/api/se-definitions", {"url": se2.url, "token": se2.config()["api_token"], "name": "CPC4"})
    assert until(lambda: len([c for c in hmc.api.get("/api/cpcs") if c["se"]["reachable"]]) == 2, 30)

    def overview():
        r = hmc.api.get("/api/io-overview")
        ok = r["storage"] and r["tape"] and len(r["storage"][0]["attached"]) == 2 and len(r["tape"][0]["attached"]) == 2 \
            and all(a["connected"] for x in r["storage"] + r["tape"] for a in x["attached"])
        return r if ok else None
    r = until(overview, 30)
    assert r, hmc.api.get("/api/io-overview")
    assert len(r["storage"]) == 1 and len(r["tape"]) == 1
    s, t = r["storage"][0], r["tape"][0]
    assert sorted((a["cpc"], a["name"]) for a in s["attached"]) == [("0C0003", "DS01"), ("0D0004", "DS02")]
    assert sorted((a["cpc"], a["name"]) for a in t["attached"]) == [("0C0003", "TL01"), ("0D0004", "TLX")]
    assert s["image_id"].startswith("IBM.2107") and t["scratch"] == 3
    hmc.logon("OPERATOR").get("/api/io-overview", ok=(403,))
