"""CTC connections between partitions (hercules tier): two partitions of a
CPC connected by their CTC devices (an image profile's CTC page, Hercules
CTCE); a guest in one sends a block, a guest in the other receives it."""
import re
import subprocess
import sys
import time

import pytest

from tests.helpers import ROOT, until

pytestmark = pytest.mark.hercules


def test_ctc_between_partitions(consoles, tmp_path):
    se = consoles("se")
    se.setup_se("0C0003")
    C, api = "/api/cpcs/0C0003", se.api
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        subprocess.run([sys.executable, f"{ROOT}/examples/ctc-test/mkctcprog.py", str(prog), mode, "0E40"], check=True)
    base = {"archmode": "ESA/390", "mainsize": 16, "numcpu": 1, "devices": ["0009 3215"]}
    api.put(C + "/images/B/profile", {**base, "lparnum": "02"})
    api.put(C + "/images/A/profile", {**base, "lparnum": "01",
                                      "ctc": [{"devnum": "0E40", "partner": "B", "partner_devnum": "0E40", "ficon": False}]})
    assert [r["partner"] for r in api.get(C + "/images/B/profile")["ctc"]] == ["A"]      # shown at both ends
    img = lambda n: next(i for i in api.get("/api/cpcs")[0]["images"] if i["name"] == n)   # noqa: E731
    for n in ("A", "B"):
        api.post(f"{C}/images/{n}/actions/activate", {})
        assert until(lambda: img(n)["state"] == "active", 60)
    time.sleep(4)                       # the CTCE ends connect to each other

    def load(n, ins):
        api.post(f"{C}/images/{n}/actions/load", {"address": str(ins), "clear": True, "timeout": 60})
        return time.time()

    def psw(n, t):
        def f():
            ms = api.get(f"{C}/images/{n}/messages")
            for m in ms if isinstance(ms, list) else ms.get("messages", []):
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ \S{4}(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(f, 40)
    ta = load("A", prog / "write.ins")   # it writes about 3 seconds later
    tb = load("B", prog / "read.ins")
    assert psw("A", ta) == "600D"
    assert psw("B", tb) == "600D"       # B received what A sent
    for n in ("A", "B"):
        api.post(f"{C}/images/{n}/actions/deactivate", {})


def test_ctc_between_cpcs_through_the_hmc(consoles, tmp_path):
    """The HMC's CTC Connections: partition A of one CPC and B of another,
    joined through the SEs' links to the HMC; a block sent by A's guest is
    received by B's."""
    hmc, se1, se2 = consoles("hmc"), consoles("se"), consoles("se")
    hmc.setup_hmc()
    for se, serial in ((se1, "0C0003"), (se2, "0C0004")):
        se.setup_se(serial)
        hmc.logon("ACSADMIN").post("/api/se-definitions", {"url": se.url, "token": se.config()["api_token"], "name": serial})
    sp = hmc.logon("SYSPROG")
    assert until(lambda: len([c for c in sp.get("/api/cpcs") if c["se"]["reachable"]]) == 2, 30)
    prog = tmp_path / "prog"
    for mode in ("write", "read"):
        subprocess.run([sys.executable, f"{ROOT}/examples/ctc-test/mkctcprog.py", str(prog), mode, "0E40"], check=True)
    base = {"archmode": "ESA/390", "mainsize": 16, "numcpu": 1, "devices": ["0009 3215"], "lparnum": "01"}
    se1.api.put("/api/cpcs/0C0003/images/A/profile", base)
    se2.api.put("/api/cpcs/0C0004/images/B/profile", base)
    sp.put("/api/ctc", {"pairs": [{"a": "0C0003.A.0E40", "b": "0C0004.B.0E40", "ficon": False, "description": "test"}]})
    ends = []
    for se, serial, n in ((se1, "0C0003", "A"), (se2, "0C0004", "B")):
        C = f"/api/cpcs/{serial}"
        assert until(lambda: [r for r in se.api.get(f"{C}/images/{n}/profile").get("ctc_remote", [])], 20), "no end pushed"
        se.api.post(f"{C}/images/{n}/actions/activate", {})
        assert until(lambda: next(i for i in se.api.get("/api/cpcs")[0]["images"] if i["name"] == n)["state"] == "active", 60)
        ends.append((se, C, n))
    assert until(lambda: len(sp.get("/api/ctc")["pairs"][0]["active"]) == 2, 30)
    time.sleep(4)

    def load(se, C, n, ins):
        se.api.post(f"{C}/images/{n}/actions/load", {"address": str(ins), "clear": True, "timeout": 60})
        return time.time()

    def psw(se, C, n, t):
        def f():
            ms = se.api.get(f"{C}/images/{n}/messages")
            for m in ms if isinstance(ms, list) else ms.get("messages", []):
                g = m.get("time", 0) >= t and re.search(r"disabled wait state \S+ \S{4}(\w{4})", m["text"])
                if g:
                    return g.group(1)
        return until(f, 40)
    (sa, ca, na), (sb, cb, nb) = ends
    ta = load(sa, ca, na, prog / "write.ins")
    tb = load(sb, cb, nb, prog / "read.ins")
    assert psw(sa, ca, na, ta) == "600D"
    assert psw(sb, cb, nb, tb) == "600D"            # across CPCs, through the HMC
    for se, C, n in ends:
        se.api.post(f"{C}/images/{n}/actions/deactivate", {})
