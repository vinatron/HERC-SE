"""R11: space-efficient (ESE) volumes take extents as they are written,
initckdvol / initfbvol -action releasespace gives them back, and the pools
alert when their use crosses the threshold and when they are full."""
import os

import pytest

from hmcse.common import ConfigFile
from hmcse.storage import dscli
from hmcse.storage.model import CKD_EXTENT_BYTES, Storage


@pytest.fixture
def ds(tmp_path):
    st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    s = dscli.Session("admin", ["admin"], st)
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080"]:
        assert dscli.run(st, s, line, confirmed=True)[1] == 0, line
    return st, s


def run(ds, line, confirmed=True):
    return dscli.run(ds[0], ds[1], line, confirmed=confirmed)


def grow(st, vid, extents):
    """What a guest's writes do to a space-efficient volume's image file."""
    with open(st.vol_file(st.d["volumes"][vid]), "r+b") as f:
        f.truncate(extents * CKD_EXTENT_BYTES)


def events(st):
    return [e["text"] for e in st.d.get("events", [])]


def small_pool(st, monkeypatch, extents):
    """The pool as if its ranks gave it this many extents."""
    monkeypatch.setattr(st, "pool_extents", lambda pid: extents)


def test_ese_volumes_take_extents_as_written(ds, monkeypatch):
    st, _ = ds
    small_pool(st, monkeypatch, 50)
    # ESE volumes larger than the pool together: allowed (thin provisioning)
    for vid in ("8000", "8001"):
        text, rc, _ = run(ds, f"mkckdvol -extpool P0 -cap 65520 -sam ese {vid}")
        assert rc == 0, text
    assert st.pool_used("P0") <= 2
    text, rc, _ = run(ds, "mkckdvol -extpool P0 -cap 65520 8002")        # a standard one needs its 59 extents now
    assert rc != 0 and "available extents" in text
    grow(st, "8000", 5)
    assert st.vol_extents(st.d["volumes"]["8000"]) == 5
    grow(st, "8000", 100)                                                # never more than its size
    assert st.vol_extents(st.d["volumes"]["8000"]) == 59


def test_release_space(ds):
    st, _ = ds
    run(ds, "mkckdvol -extpool P0 -cap 10017 -sam ese -volser THIN01 8000")
    run(ds, "mkckdvol -extpool P0 -cap 1113 8001")
    grow(st, "8000", 4)
    assert st.pool_used("P0") == 5
    text, rc, question = run(ds, "initckdvol -action releasespace 8000", confirmed=False)
    assert question and "data is erased" in question and st.pool_used("P0") == 5     # asked first
    text, rc, _ = run(ds, "initckdvol -action releasespace 8000")
    assert rc == 0 and "successfully released" in text, text
    assert st.pool_used("P0") <= 2 and st.d["volumes"]["8000"]["volser"] == "THIN01"
    text, rc, _ = run(ds, "initckdvol -action releasespace 8001")
    assert rc != 0 and "standard volume" in text
    assert run(ds, "initckdvol -action bogus 8000")[1] != 0


def test_pool_alerts(ds, monkeypatch):
    st, _ = ds
    total = 40
    small_pool(st, monkeypatch, total)
    run(ds, "chextpool -threshold 20 P0")
    run(ds, "mkckdvol -extpool P0 -cap 65520 -sam ese 8000")
    grow(st, "8000", 34)
    st.check_pools()
    assert any("CMUN02262W" in e and "P0" in e for e in events(st)), events(st)[-3:]
    n = len(events(st))
    st.check_pools()
    assert len(events(st)) == n                                     # said once
    grow(st, "8000", total + 5)
    st.check_pools()
    assert any("CMUN02263E" in e for e in events(st)), events(st)[-3:]
    run(ds, "initckdvol -action releasespace 8000")
    assert any("below its threshold again" in e for e in events(st)), events(st)[-3:]
