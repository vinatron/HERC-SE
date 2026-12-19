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
