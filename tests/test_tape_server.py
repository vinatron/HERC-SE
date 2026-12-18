"""The tape library console's API (hmcse/tape): logon and setup key, virtual
volumes, categories, constructs, hosts and attachment keys, mounts from two
hosts, roles, cluster state, LIBRARY REQUEST, the service console (TSSC) and
the physical library (TS7700T back end). Fast tier: the Hercules utilities
may be stand-ins."""
import os
import time

import pytest

from tests.helpers import PASSWORD, Client, setup_key, until


@pytest.fixture
def tl(consoles):
    """A tape library console set up with admin's password; volumes L00000-L00004
    (insert category) and S00100-S00102 (scratch 0002); hosts CPC1 and CPC2."""
    c = consoles("tape")
    api = c.setup_admin()
    api.post("/api/volumes/insert", {"first": "L00000", "count": 5})
    api.post("/api/volumes/insert", {"first": "S00100", "count": 3, "category": "0002"})
    c.h1 = api.post("/api/hosts", {"name": "CPC1"})["result"]
    c.h2 = api.post("/api/hosts", {"name": "CPC2"})["result"]
    c.k1 = api.get(f"/api/hosts/{c.h1}/key")["key"]
    c.k2 = api.get(f"/api/hosts/{c.h2}/key")["key"]
    c.cpc1, c.cpc2 = Client(c.url, c.k1), Client(c.url, c.k2)
    return c


def vols(api):
    return {v["volser"]: v for v in api.get("/api/state")["volumes"]}


def test_logon_needs_setup_key(consoles):
    c = consoles("tape")
    r = c.api.post("/api/login", {"user": "admin", "password": "admin"})
    assert r["must_change"] and r["needs_setup_key"]
    c.api.get("/api/state", ok=(403,))                           # change the password first
    c.api.post("/api/password", {"old": "admin", "new": PASSWORD}, ok=(400, 403))
    c.api.post("/api/password", {"old": "admin", "new": PASSWORD, "setup_key": setup_key(c.log)})
    assert c.api.get("/api/state")["system"]["mtm"] == "3957-VEC"
    Client(c.url).post("/api/login", {"user": "admin", "password": "admin"}, ok=(401,))


def test_volumes_categories_constructs(tl):
    api = tl.api
    assert api.post("/api/volumes/insert", {"first": "L00003", "last": "L00006"}, ok=(400,))["error"].startswith("TL0106E")
    assert api.post("/api/volumes/insert", {"first": "L00009", "last": "M00010"}, ok=(400,))["error"].startswith("TL0102E")
    api.post("/api/volumes/category", {"volsers": ["L00000", "L00001"], "category": "0002"})
    assert api.post("/api/volumes/category", {"volsers": ["L00002"], "category": "FF00"}, ok=(400,))["error"].startswith("TL0203E")
    api.put("/api/categories/0012", {"name": "scratch2", "scratch": True, "private": "001F"}, ok=(200, 400))
    api.put("/api/constructs/sg/SGTAPE", {"desc": "tape storage group"})
    api.post("/api/volumes/constructs", {"volsers": ["L00003"], "constructs": {"sg": "SGTAPE"}})
    assert api.delete("/api/constructs/sg/SGTAPE", ok=(400,))["error"].startswith("TL0302E")
    v = vols(api)
    assert v["L00000"]["category"] == "0002" and v["L00003"]["sg"] == "SGTAPE"
    # delete: insert and scratch volumes only
    assert api.post("/api/volumes/delete", {"volsers": ["L00002"]})["ok"]
    api.post("/api/volumes/category", {"volsers": ["L00004"], "category": "000F"})
    assert api.post("/api/volumes/delete", {"volsers": ["L00004"]}, ok=(400,))["error"].startswith("TL0112E")


def test_two_hosts_share_a_volume(tl):
    assert tl.cpc1.get("/api/attach/info")["host"]["name"] == "CPC1"
    Client(tl.url, "wrong").get("/api/attach/info", ok=(401, 403))
    tl.cpc1.post("/api/attach/mount", {"drive": 0, "volser": "L00003"})
    assert tl.cpc2.post("/api/attach/mount", {"drive": 16, "volser": "L00003"}, ok=(409,))["error"].startswith("TL0505E")
    assert tl.cpc2.post("/api/attach/mount", {"drive": 0, "volser": "L00004"}, ok=(409,))["error"].startswith("TL0502E")
    data = tl.cpc1.get("/api/attach/volume/L00003")
    assert isinstance(data, bytes) and data
    tl.cpc2.get("/api/attach/volume/L00003", ok=(409,))         # not its mount
    written = data + os.urandom(1000)
    tl.cpc1("PUT", "/api/attach/volume/L00003", raw=written)
    tl.cpc1.post("/api/attach/demount", {"drive": 0, "volser": "L00003"})
    tl.cpc2.post("/api/attach/mount", {"drive": 16, "volser": "L00003"})
    assert tl.cpc2.get("/api/attach/volume/L00003") == written
    # a scratch mount takes a scratch volume into the private category
    r = tl.cpc2.post("/api/attach/mount", {"drive": 17, "scratch": "0002"})
    assert r["volume"]["volser"].startswith("S001") and r["volume"]["category"] == "000F"
    assert tl.cpc2.post("/api/attach/mount", {"drive": 18, "scratch": "000F"}, ok=(400,))["error"].startswith("TL0503E")
    assert tl.api.post("/api/volumes/delete", {"volsers": ["L00003"]}, ok=(400,))["error"].startswith("TL0111E")
    assert tl.api.delete(f"/api/hosts/{tl.h2}", ok=(400,))["error"].startswith("TL0404E")
    assert sorted(tl.cpc2.post("/api/attach/release")["demounted"]) == sorted(["L00003", r["volume"]["volser"]])
    assert not [d for d in tl.api.get("/api/state")["drives"] if d["volume"]]


def test_operator_mount_and_forced_demount(tl):
    tl.api.post("/api/drives/0A/mount", {"host": tl.h1, "volser": "S00101"})
    st = tl.api.get("/api/state")
    assert [(d["name"], d["volume"]) for d in st["drives"] if d["volume"]] == [("VTD00A", "S00101")]
    tl.api.post("/api/drives/0A/demount", {})
    st = tl.api.get("/api/state")
    assert not [d for d in st["drives"] if d["volume"]]
    assert st["drives"][10]["previous"] == "S00101"
    assert any("by the library operator" in e["text"] for e in st["events"])


def test_roles(tl):
    tl.api.post("/api/users", {"name": "oper1", "password": "Start123x", "role": "operator"})
    op = Client(tl.url)
    op.post("/api/login", {"user": "oper1", "password": "Start123x"})
    op.post("/api/password", {"old": "Start123x", "new": "Start456y"})
    assert op.put("/api/categories/0020", {"name": "X", "scratch": False}, ok=(403,))["error"].startswith("TL0009E")
    op.post("/api/volumes/insert", {"first": "OP0000", "count": 1})
    op.get("/api/tssc/state", ok=(403,))                        # the service console: service permission
    tl.api.post("/api/users", {"name": "ssr1", "password": "Start123x", "role": "service"})
    ssr = Client(tl.url)
    ssr.post("/api/login", {"user": "ssr1", "password": "Start123x"})
    ssr.post("/api/password", {"old": "Start123x", "new": "Start456y"})
    assert ssr.get("/api/tssc/state")["me"]["role"] == "Service Representative"
    ssr.post("/api/volumes/insert", {"first": "SR0000", "count": 1}, ok=(403,))


def test_cluster_state_and_csv(tl):
    tl.api.put("/api/cluster/state", {"state": "service"})
    assert tl.cpc1.post("/api/attach/mount", {"drive": 0, "volser": "L00000"}, ok=(400, 409))["error"].startswith("TL0801E")
    csv = tl.api.get("/api/cluster/csv").decode()
    assert '"Cluster state","service"' in csv
    tl.api.put("/api/cluster/state", {"state": "online"})
    tl.cpc1.post("/api/attach/mount", {"drive": 0, "volser": "L00000"})


def test_library_request(tl):
    lib = tl.api.get("/api/state")["system"]["library_id"]
    lines = tl.api.post("/api/request", {"keywords": ["STATUS", "GRID"]})["lines"]
    assert "LIBRARY REQUEST STATUS,GRID" in lines[0] and lib in lines[0]
    assert any("CLUSTER STATE: ONLINE" in l for l in lines)
    assert any("VOLSER: S00100" in l for l in tl.api.post("/api/request", {"keywords": ["LVOL", "S00100"]})["lines"])
    assert any("NOT SUPPORTED" in l for l in tl.api.post("/api/request", {"keywords": ["BOGUS"]})["lines"])
    assert tl.api.post("/api/request", {"keywords": list("ABCDE")}, ok=(400,))["error"].startswith("TL0701E")
    # a host asks through its attachment
    assert tl.cpc1.post("/api/attach/request", {"keywords": ["CATS"]})["lines"]


def test_service_console(tl):
    s = tl.api.get("/api/tssc/state")
    assert s["system"]["open_problems"] == 0
    hc = tl.api.post("/api/tssc/health")["result"]
    assert hc["summary"] == "ok", hc["results"]
    os.remove(os.path.join(tl.dir, "data", "cache", "L00001.het"))
    hc = tl.api.post("/api/tssc/health")["result"]
    assert hc["summary"] == "fail"
    probs = tl.api.get("/api/tssc/state")["problems"]
    p = next(x for x in probs if x["ref"] == "TS0301")
    tl.api.post(f"/api/tssc/problems/{p['id']}", {"action": "close", "note": "restored"})
    assert next(x for x in tl.api.get("/api/tssc/state")["problems"] if x["id"] == p["id"])["status"] == "closed"
    # a mounted volume whose file is missing: an error event opens a service event
    tl.cpc1.post("/api/attach/mount", {"drive": 1, "volser": "L00000"})
    os.remove(os.path.join(tl.dir, "data", "cache", "L00000.het"))
    assert tl.cpc1.get("/api/attach/volume/L00000", ok=(409,))["error"].startswith("TL0512E")
    assert any(x["ref"] == "TS0512" for x in tl.api.get("/api/tssc/state")["problems"])
    # call home needs contact details; nothing is sent
    assert tl.api.put("/api/tssc/callhome", {"enabled": True}, ok=(400,))["error"].startswith("TL0912E")
    tl.api.put("/api/tssc/callhome", {"enabled": True, "company": "Lab", "contact": "Ops", "phone": "1", "country": "US"})
    assert "nothing was sent" in tl.api.post("/api/tssc/callhome/test")["result"]["result"]
    # data collection: no attachment keys, no password hashes
    blob = tl.api.get("/api/tssc/collect")
    import io
    import tarfile
    text = b"".join(t.extractfile(m).read() for t in [tarfile.open(fileobj=io.BytesIO(blob))] for m in t.getmembers())
    assert tl.k1.encode() not in text and b'"password"' not in text


def test_physical_library(tl):
    api = tl.api
    api.put("/api/library/settings", {"enabled": True, "partition_mib": 1, "capacity_mib": 2})
    # no cartridges yet: premigration waits, and a service event says why
    until(lambda: any(p["ref"] == "TS1009" for p in api.get("/api/tssc/state")["problems"]), 8)
    assert api.get("/api/library/state")["queue"] > 0
    assert api.post("/api/library/io/insert", {"first": "L00000"}, ok=(400,))["error"].startswith("TL1002E")
    api.post("/api/library/io/insert", {"first": "JE0001", "count": 3, "media": "JE"})
    assert api.post("/api/library/io/close")["result"]["added"] == ["JE0001", "JE0002", "JE0003"]
    assert until(lambda: api.get("/api/library/state")["queue"] == 0, 15)
    v = vols(api)
    assert all(x["state"] == "Premigrated" and x["pvol"] == "JE0001" for x in v.values())
    # a written volume loses its tape copy; two of 700 KiB overflow the 1 MiB partition
    blob = os.urandom(700 * 1024)
    for i, volser in enumerate(("S00100", "S00101")):
        tl.cpc1.post("/api/attach/mount", {"drive": i, "volser": volser})
        tl.cpc1("PUT", f"/api/attach/volume/{volser}", raw=blob)
        tl.cpc1.post("/api/attach/demount", {"drive": i, "volser": volser})
    assert until(lambda: any(x["state"] == "Migrated" for x in vols(api).values()), 15)
    api.post("/api/volumes/removecache", {"volsers": [x for x, r in vols(api).items() if r["state"] == "Premigrated"]})
    assert all(r["state"] == "Migrated" for r in vols(api).values())
    assert api.post("/api/volumes/removecache", {"volsers": ["S00100"]}, ok=(400,))["error"].startswith("TL1017E")
    # recall on mount gives back what was written
    tl.cpc1.post("/api/attach/mount", {"drive": 5, "volser": "S00101"})
    assert tl.cpc1.get("/api/attach/volume/S00101") == blob
    tl.cpc1.post("/api/attach/demount", {"drive": 5, "volser": "S00101"})
    assert "RECALLS SINCE INSTALL: 1" in " ".join(api.post("/api/request", {"keywords": ["RECALLQ"]})["lines"])
    # no drive online: a recall fails
    for i in range(4):
        api.put(f"/api/library/drives/{i}", {"state": "offline"})
    assert tl.cpc1.post("/api/attach/mount", {"drive": 6, "volser": "S00100"}, ok=(400, 409))["error"].startswith("TL1008E")
    for i in range(4):
        api.put(f"/api/library/drives/{i}", {"state": "online"})
    # eject needs an empty cartridge; reclaim empties one
    assert api.post("/api/library/eject", {"volsers": ["JE0001"]}, ok=(400,))["error"].startswith("TL1006E")
    moved = api.post("/api/library/cartridges/JE0001/reclaim")["result"]
    assert moved and all(r["pvol"] != "JE0001" for r in vols(api).values() if r["pvol"])
    api.post("/api/library/eject", {"volsers": ["JE0001"]})
    api.post("/api/library/io/remove")
    assert "JE0001" not in [c["volser"] for c in api.get("/api/library/state")["cartridges"]]
    assert api.put("/api/library/settings", {"enabled": False}, ok=(400,))["error"].startswith("TL1012E")
    # a storage class of partition CP0 stays in the cache
    api.put("/api/constructs/sc/RESIDENT", {"desc": "cache only", "partition": "CP0"})
    api.post("/api/volumes/insert", {"first": "R00000", "count": 1, "constructs": {"sc": "RESIDENT"}})
    time.sleep(3)
    assert vols(api)["R00000"]["state"] == "Resident" and not vols(api)["R00000"]["pvol"]
    assert api.post("/api/tssc/health")["result"]["summary"] == "ok"
