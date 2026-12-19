"""R7: two tape library consoles as a TS7700 grid: joining, copies by the
management class's copy mode (RUN, DEFERRED, NOCOPY), ownership of volumes,
and Ownership Takeover Mode when the owning cluster is gone."""
import os

from tests.helpers import Client, until
from tests.test_tape_media import aws


def cache(c, v):
    p = os.path.join(c.dir, "data", "cache", f"{v}.het")
    return open(p, "rb").read() if os.path.exists(p) else None


def vols(api):
    return {v["volser"]: v for v in api.get("/api/state")["volumes"]}


def host(c, api, name):
    hid = api.post("/api/hosts", {"name": name})["result"]
    return Client(c.url, api.get(f"/api/hosts/{hid}/key")["key"])


def write(h, drive, v, blob):
    h.post("/api/attach/mount", {"drive": drive, "volser": v})
    h("PUT", f"/api/attach/volume/{v}", raw=blob)
    h.post("/api/attach/demount", {"drive": drive, "volser": v})


def test_grid(consoles, tmp_path):
    a, b = consoles("tape"), consoles("tape")
    aa, ba = a.setup_admin(), b.setup_admin()
    aa.put("/api/constructs/mc/RUNMC", {"desc": "copy at demount", "copy": "RUN"})
    aa.put("/api/constructs/mc/NOMC", {"desc": "no copy", "copy": "NOCOPY"})
    assert "TL0305E" in aa.put("/api/constructs/sg/X", {"copy": "RUN"}, ok=(400,))["error"]
    aa.post("/api/volumes/insert", {"first": "G00000", "count": 4, "category": "0002"})

    # B joins A's grid
    ba.post("/api/volumes/insert", {"first": "B00000", "count": 1})
    key = aa.get("/api/grid/mi/key")["key"]
    assert "TL0605E" in ba.post("/api/grid/mi/join", {"url": a.url, "key": key, "my_url": b.url}, ok=(409,))["error"]
    ba.post("/api/volumes/delete", {"volsers": ["B00000"], "force": True})
    assert "grid key" in str(ba.post("/api/grid/mi/join", {"url": a.url, "key": "wrong", "my_url": b.url}, ok=(409,)))
    ba.post("/api/grid/mi/join", {"url": a.url, "key": key, "my_url": b.url})
    sa, sb = aa.get("/api/state"), ba.get("/api/state")
    assert sb["system"]["composite_id"] == sa["system"]["composite_id"] and sb["grid"]["cluster_id"] == 1
    assert until(lambda: [c["cluster_id"] for c in aa.get("/api/state")["grid"]["clusters"]] == [0, 1], 10)
    # A's volumes, its definitions and their data reach B (deferred copies)
    assert until(lambda: len(vols(ba)) == 4 and all(cache(b, v) == cache(a, v) for v in vols(aa)), 20)
    assert "RUNMC" in [c["name"] for c in ba.get("/api/state")["constructs"]["mc"]]
    tok = Client(b.url)("POST", "/api/v1/token", {"username": "admin", "password": "Passw0rd1"})["data"][0]["token"]
    cl = Client(b.url, tok).get("/api/v1/clusters")["data"]
    assert [(x["id"], x["gridEnabled"]) for x in cl] == [(1, True), (0, True)] and cl[1]["state"] == "online"
    lines = ba.post("/api/request", {"keywords": ["STATUS", "GRID"]})["lines"]
    assert any("GRID: 2 CLUSTERS" in x for x in lines) and any(x.startswith("CLUSTER 0:") and "ONLINE" in x for x in lines), lines
    assert all(v["owner"] == 0 for v in vols(ba).values())

    ha, hb = host(a, aa, "CPCA"), host(b, ba, "CPCB")
    # DEFERRED: written on A, on B a moment later
    one = aws(tmp_path / "one.aws", [b"GRID DATA ONE" * 4])
    write(ha, 0, "G00000", one)
    assert until(lambda: cache(b, "G00000") == one, 15)
    # RUN: on B when the demount completes
    aa.post("/api/volumes/constructs", {"volsers": ["G00001"], "constructs": {"mc": "RUNMC"}})
    assert until(lambda: vols(ba)["G00001"]["mc"] == "RUNMC", 10)
    run = aws(tmp_path / "run.aws", [b"RUN COPY" * 4])
    ha.post("/api/attach/mount", {"drive": 1, "volser": "G00001"})
    ha("PUT", "/api/attach/volume/G00001", raw=run)
    assert cache(b, "G00001") == run
    ha.post("/api/attach/demount", {"drive": 1, "volser": "G00001"})

    # ownership: B mounts G00002, which A owns; A cannot mount it while B has it
    hb.post("/api/attach/mount", {"drive": 0, "volser": "G00002"})
    assert until(lambda: vols(aa)["G00002"]["owner"] == 1, 10)
    assert "TL0505E" in ha.post("/api/attach/mount", {"drive": 2, "volser": "G00002"}, ok=(409, 400))["error"]
    two = aws(tmp_path / "two.aws", [b"WRITTEN ON B" * 4])
    hb("PUT", "/api/attach/volume/G00002", raw=two)
    hb.post("/api/attach/demount", {"drive": 0, "volser": "G00002"})
    assert until(lambda: cache(a, "G00002") == two, 15)
    ha.post("/api/attach/mount", {"drive": 2, "volser": "G00002"})          # and back to A
    ha.post("/api/attach/demount", {"drive": 2, "volser": "G00002"})

    # NOCOPY: B keeps the metadata only, and fetches the data when it mounts the volume
    aa.post("/api/volumes/constructs", {"volsers": ["G00003"], "constructs": {"mc": "NOMC"}})
    assert until(lambda: vols(ba)["G00003"]["mc"] == "NOMC", 10)
    three = aws(tmp_path / "three.aws", [b"NOT COPIED" * 4])
    write(ha, 3, "G00003", three)
    assert until(lambda: vols(ba)["G00003"]["ver"] > vols(ba)["G00003"]["have"], 10)
    assert cache(b, "G00003") != three
    hb.post("/api/attach/mount", {"drive": 3, "volser": "G00003"})
    assert cache(b, "G00003") == three
    hb.post("/api/attach/demount", {"drive": 3, "volser": "G00003"})

    # A is gone: B may not take G00000 over until the operator says so
    assert until(lambda: vols(ba)["G00000"]["owner"] == 0 and vols(aa)["G00003"]["owner"] == 1, 10)
    a.kill()
    err = hb.post("/api/attach/mount", {"drive": 4, "volser": "G00000"}, ok=(400, 409))["error"]
    assert "TL0602E" in err and "Ownership Takeover Mode" in err
    peer_a = lambda: next(c for c in ba.get("/api/state")["grid"]["clusters"] if c["cluster_id"] == 0)   # noqa: E731
    assert not peer_a()["reachable"]
    ba.put("/api/grid/mi/takeover", {"cluster": "0", "on": True})
    hb.post("/api/attach/mount", {"drive": 4, "volser": "G00000"})
    assert cache(b, "G00000") == one
    events = [e["text"] for e in ba.get("/api/state")["events"]]
    assert any("taken over from cluster 0" in e for e in events) and any("Ownership Takeover Mode for cluster 0 enabled" in e for e in events)


def test_grid_over_https(consoles, tmp_path):
    """Two consoles with --tls: the joining cluster pins the other's
    certificate (and is pinned by it); copies and ownership go over https;
    a wrong fingerprint is refused."""
    a, b = consoles("tape", "--tls"), consoles("tape", "--tls")
    assert a.url.startswith("https://") and b.url.startswith("https://")
    aa, ba = a.setup_admin(), b.setup_admin()
    aa.post("/api/volumes/insert", {"first": "S00000", "count": 2, "category": "0002"})
    key = aa.get("/api/grid/mi/key")["key"]
    bad = "AA:" * 31 + "AA"
    err = ba.post("/api/grid/mi/join", {"url": a.url, "key": key, "my_url": b.url, "fingerprint": bad}, ok=(409,))["error"]
    assert "TL0609E" in err and "not " + bad in err
    ba.post("/api/grid/mi/join", {"url": a.url, "key": key, "my_url": b.url})
    assert until(lambda: len(vols(ba)) == 2 and all(cache(b, v) == cache(a, v) for v in vols(aa)), 20)
    assert until(lambda: all(c["reachable"] for c in aa.get("/api/state")["grid"]["clusters"]), 15)
    ha, hb = host(a, aa, "CPCA"), host(b, ba, "CPCB")
    data = aws(tmp_path / "s.aws", [b"OVER HTTPS" * 4])
    write(ha, 0, "S00000", data)
    assert until(lambda: cache(b, "S00000") == data, 15)
    hb.post("/api/attach/mount", {"drive": 0, "volser": "S00001"})          # ownership from A, over https
    assert until(lambda: vols(aa)["S00001"]["owner"] == 1, 10)
    hb.post("/api/attach/demount", {"drive": 0, "volser": "S00001"})
