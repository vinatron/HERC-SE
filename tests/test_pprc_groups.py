"""Remote mirror consistency groups (fast tier): on a path made with
-consistgrp, a pair suspended by an error freezes the path's other pairs
and holds their primaries' host I/O; a pause does not; a path without
-consistgrp does not freeze."""
import asyncio

from hmcse.common import ConfigFile
from hmcse.storage.devices import DeviceServers
from hmcse.storage.flash import FlashCopy
from hmcse.storage.model import Storage
from hmcse.storage.pprc import RemoteMirror


def lab(tmp_path):
    st = Storage(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    ds = DeviceServers(st)
    FlashCopy(st, ds)
    pp = RemoteMirror(st, ds)
    for src, tgt, cg in (("80", "90", True), ("81", "91", False)):
        pp.paths[f"{src}:{tgt}:IBM.X"] = {"srclss": src, "tgtlss": tgt, "remotedev": "IBM.X", "url": "u", "key": "k",
                                         "consistgrp": cg}
    for k in ("8000:9000", "8001:9001", "8100:9100", "8101:9101"):
        pp.pairs[k] = {"remotedev": "IBM.X", "type": "mmir", "state": "Full Duplex", "reason": "-"}
    return st, ds, pp


def test_an_error_freezes_a_consistency_group(tmp_path):
    async def go():
        st, ds, pp = lab(tmp_path)
        await pp.suspend("8000:9000", "the secondary could not be written (connection reset)")
        assert pp.pairs["8001:9001"]["state"] == "Suspended" and pp.pairs["8001:9001"]["reason"] == "Freeze"
        assert ds.is_frozen("8000") and ds.is_frozen("8001") and ds.held["8001"][0] == "pprc"
        assert any("consistency group 80:90 frozen" in e["text"] for e in st.d["events"])
        pp.unfreezepprc("IBM.X", [("80", "90")])
        assert not ds.held
        # no -consistgrp: only that pair; a pause never freezes
        await pp.suspend("8100:9100", "the secondary could not be written (timeout)")
        assert pp.pairs["8101:9101"]["state"] == "Full Duplex" and not ds.held
        st2, ds2, pp2 = lab(tmp_path / "b")
        await pp2.pausepprc([("8000", "9000")])
        assert pp2.pairs["8001:9001"]["state"] == "Full Duplex" and not ds2.held
    asyncio.run(go())
