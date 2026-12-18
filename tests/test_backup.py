"""R5: Backup / Restore Critical Data with the storage systems and tape
libraries of an SE, and the backups of the tape library and storage
consoles themselves."""
import io
import json
import os
import subprocess
import sys
import tarfile

from hmcse import backup
from tests.helpers import ROOT, Client, env, until

C = "/api/cpcs/0C0003"


def members(blob: bytes) -> dict:
    with tarfile.open(fileobj=io.BytesIO(blob)) as t:
        return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


def test_runtime_state_not_in_a_backup(tmp_path):
    cfg = {"cpc": {"name": "X"}, "tape_libraries": {"TL01": {"url": "u", "key": "k"}},
           "tape_mounts": {"TL01/0": {"volser": "L00000"}}}
    blob, manifest = backup.make("se", cfg, None, {"by": "t"})
    saved = json.loads(members(blob)["config.json"])
    assert "tape_libraries" in saved and "tape_mounts" not in saved
    # an offline restore keeps the mounts the SE holds now
    path, conf = tmp_path / "b.tgz", tmp_path / "c.json"
    path.write_bytes(blob)
    conf.write_text(json.dumps({"tape_mounts": {"TL01/3": {"volser": "L00009"}}}))
    backup.restore_offline(str(path), "se", str(conf), None)
    after = json.loads(conf.read_text())
    assert after["tape_libraries"] == cfg["tape_libraries"] and after["tape_mounts"] == {"TL01/3": {"volser": "L00009"}}


def test_se_restore_brings_back_storage_and_tape_definitions(consoles):
    se, tl = consoles("se"), consoles("tape")
    se.setup_se("0C0003")
    tapi = tl.setup_admin()
    key = tapi.get("/api/hosts/" + tapi.post("/api/hosts", {"name": "0C0003"})["result"] + "/key")["key"]
    se.api.put(C + "/tape-libraries/TL01", {"url": tl.url, "key": key})
    assert until(lambda: [x for x in se.api.get(C + "/tape-libraries") if x["connected"]], 15)
    bid = se.api.post(C + "/backups")["id"]
    blob = se.api.get(f"{C}/backups/{bid}")
    saved = json.loads(members(blob)["config.json"])
    assert saved["tape_libraries"]["TL01"]["url"] == tl.url
    se.api.delete(C + "/tape-libraries/TL01")
    assert se.api.get(C + "/tape-libraries") == []
    service = se.logon("SERVICE", "SERVMODE")
    service.post(f"{C}/restore?id={bid}", {})
    # restored, and connected again without restarting the SE
    lst = until(lambda: [x for x in se.api.get(C + "/tape-libraries") if x["connected"]], 15)
    assert lst and lst[0]["name"] == "TL01"
    assert "0C0003" in [h["name"] for h in tapi.get("/api/state")["hosts"] if h["attached"]]


def restore(kind, console, path):
    module = {"tape": "hmcse.tape.server", "storage": "hmcse.storage.server"}[kind]
    return subprocess.run([sys.executable, "-m", module, "--restore", str(path), "--config", os.path.join(console.dir, "c.json"),
                           "--data", os.path.join(console.dir, "data")], cwd=ROOT, env=env(), capture_output=True, text=True)


def test_tape_console_backup_and_restore(consoles, tmp_path):
    tl = consoles("tape")
    api = tl.setup_admin()
    api.post("/api/volumes/insert", {"first": "L00000", "count": 3})
    api.post("/api/hosts", {"name": "CPC1"})
    api.post("/api/users", {"name": "oper1", "password": "Start123x", "role": "operator"})
    op = Client(tl.url)
    op.post("/api/login", {"user": "oper1", "password": "Start123x"})
    op.post("/api/password", {"old": "Start123x", "new": "Start456y"})
    op.get("/api/backup", ok=(403,))                            # the administrator's
    blob = api.get("/api/backup")
    files = members(blob)
    assert json.loads(files["manifest.json"])["kind"] == "tape"
    assert "CPC1" in files["config.json"].decode()
    (tmp_path / "tape.tgz").write_bytes(blob)
    # changes after the backup are undone by the restore
    api.post("/api/volumes/insert", {"first": "N00000", "count": 1})
    api.delete("/api/hosts/0")
    tl.stop()
    p = restore("tape", tl, tmp_path / "tape.tgz")
    assert p.returncode == 0, p.stderr
    tl.restart()
    api = Client(tl.url)
    api.post("/api/login", {"user": "admin", "password": "Passw0rd1"})
    st = api.get("/api/state")
    assert sorted(v["volser"] for v in st["volumes"]) == ["L00000", "L00001", "L00002"]
    assert [h["name"] for h in st["hosts"]] == ["CPC1"]
    # a backup of another kind of console is refused
    (tmp_path / "x.tgz").write_bytes(backup.make("storage", {}, None, {})[0])
    p = restore("tape", tl, tmp_path / "x.tgz")
    assert p.returncode == 1 and "storage console, not of a tape library console" in p.stderr


def test_storage_console_backup_and_restore(consoles, tmp_path):
    st = consoles("storage")
    api = st.setup_admin()
    for line in ["mkextpool -rankgrp 0 -stgtype ckd ckd0", "mkarray -arsite S1", "mkrank -array A0 -stgtype ckd -extpool P0",
                 "mklcu -qty 1 -id 80 -ss 8080", "mkckdvol -extpool P0 -cap 1113 -volser SY 8000-8001",
                 'mkhostconnect -profile "IBM System z - FICON" -host CPC1 cpc1']:
        assert api.post("/api/dscli", {"command": line, "confirmed": True})["rc"] == 0, line
    blob = api.get("/api/backup")
    assert json.loads(members(blob)["manifest.json"])["kind"] == "storage"
    (tmp_path / "ds.tgz").write_bytes(blob)
    api.post("/api/dscli", {"command": "mkckdvol -extpool P0 -cap 1113 8002", "confirmed": True})
    st.stop()
    p = restore("storage", st, tmp_path / "ds.tgz")
    assert p.returncode == 0, p.stderr
    st.restart()
    api = Client(st.url)
    api.post("/api/login", {"user": "admin", "password": "Passw0rd1"})
    out = api.post("/api/dscli", {"command": "lsckdvol"})["output"]
    assert "8000" in out and "8001" in out and "8002" not in out
