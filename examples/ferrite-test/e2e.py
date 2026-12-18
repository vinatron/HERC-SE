#!/usr/bin/env python3
"""End-to-end test of the HMC with a Ferrite Support Element.

    python3 examples/ferrite-test/e2e.py http://127.0.0.1:19950

It starts an HMC of its own (a temporary configuration, a free port), defines
the SE at the address, and operates the CPC through the HMC's API: activate,
messages, console command, display, stop and start, load, power-on reset, the
integrated consoles, the media library and a mount, the profiles and their
export, backup and restore, deactivate.  Its files and profiles are named E2E
and deleted again.  Use a CPC made for tests: the CPC must not be
activated, and the test loads its operating system and ends it again.

FERRITE_SE_TOKEN in the environment is the SE's API token, if it has one."""

import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import aiohttp                                  # noqa: E402
from aiohttp import web                         # noqa: E402

from hmcse import common                        # noqa: E402
from hmcse.hmc_server import HMC                # noqa: E402

failed = 0


def check(what, ok, got=""):
    global failed
    failed += not ok
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f": {got!r}"[:600]), flush=True)


class User:
    def __init__(self, base):
        self.base = base
        self.s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))

    async def call(self, method, path, body=None):
        async with self.s.request(method, self.base + path, json=body) as r:
            return r.status, await r.json(content_type=None)


async def until(fn, seconds=20):
    for _ in range(int(seconds * 10)):
        x = fn()
        if asyncio.iscoroutine(x):
            x = await x
        if x:
            return x
        await asyncio.sleep(0.1)
    return None


async def main(url):
    with tempfile.TemporaryDirectory() as tmp:
        hmc = HMC(os.path.join(tmp, "hmc.json"), "none")
        common.default_users(hmc.config, "")
        hmc.config.data["console_name"] = "HMCTEST"
        hmc.config.save()
        runner = web.AppRunner(hmc.build_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]
        admin, ops = User(base), User(base)
        try:
            await admin.call("POST", "/api/logon", {"user": "ACSADMIN", "password": "PASSWORD"})
            await ops.call("POST", "/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
            await run(url, admin, ops)
        finally:
            await admin.s.close()
            await ops.s.close()
            await runner.cleanup()


async def run(url, admin, ops):
    st, r = await admin.call("POST", "/api/se-definitions", {"url": "http://127.0.0.1:1", "token": ""})
    check("no SE and no token: refused", st == 400, r)
    token = os.environ.get("FERRITE_SE_TOKEN", "")
    if token:
        for what, bad in (("no token", ""), ("a wrong token", "0" * 64)):
            st, r = await admin.call("POST", "/api/se-definitions", {"url": url, "token": bad})
            check(f"{what}: refused, with the reason", st == 400 and "API token" in r["error"], (st, r))
    st, r = await admin.call("POST", "/api/se-definitions", {"url": url, "token": token})
    check("Add Object Definition", st == 200 and r.get("cpc"), r)
    if st != 200:
        return
    name = r["cpc"]

    async def cpc():
        rows = (await ops.call("GET", "/api/cpcs"))[1]
        return rows[0] if rows and rows[0]["se"]["reachable"] else None

    c = await until(cpc)
    check("CPC in the inventory", bool(c) and c["se"]["kind"] == "ferrite", c)
    if c["images"][0]["state"] != "not_activated":
        check("the CPC must not be activated before the test", False, c["images"][0]["status"])
        return
    P = f"/api/cpcs/{c['id']}"
    I = f"{P}/images/{name}"
    events = []
    ws = await ops.s.ws_connect(ops.base + "/api/events")

    async def listen():
        async for m in ws:
            events.append(m.json())
    listener = asyncio.create_task(listen())

    async def status():
        return (await cpc())["images"][0]["status"]

    async def task(action, body=None):
        st, r = await ops.call("POST", f"{P}/actions/{action}", body or {})
        if st != 200:
            return {"ok": False, "text": r}
        return await until(lambda: next((e for e in events if e.get("type") == "cpctask" and e["id"] == r["task"] and e.get("done")), None), 60)

    async def load(body):
        st, r = await ops.call("POST", f"{I}/actions/load", body)
        if st != 200:
            return {"ok": None, "text": r}
        return await until(lambda: next((e for e in events if e["type"] == "load" and e["id"] == r["load"]), None), 60)

    # CPC tasks
    ev = await task("activate")
    check("Activate the CPC", ev and ev["ok"], ev)
    check("image operating", await until(lambda: _is(status(), "Operating")), await status())
    c = await cpc()
    img = c["images"][0]
    check("CP, storage, channel paths", img["cpus"] and img["mainsize"] and img["chpids"] and img["chpids"][0]["type"], img)
    check("status events", any(e["type"] == "status" and e["summary"]["state"] == "active" for e in events))
    st, r = await ops.call("POST", f"{I}/actions/activate")
    check("Activate with a system up is refused", st == 409 and "error" in r, r)

    # messages
    await asyncio.sleep(4)
    st, msgs = await ops.call("GET", f"{I}/messages?kind=os")
    live = {e["msg"]["seq"] for e in events if e["type"] == "osmsg"}
    # the SE also keeps the lines of earlier activations
    check("operating system messages, the same read and as events", st == 200 and live and live <= {m["seq"] for m in msgs}, (len(msgs), len(live)))
    n = len(live)
    st, r = await ops.call("POST", f"{I}/actions/os_command", {"text": "cold"})
    check("operating system command", st == 200, r)
    check("its answer arrives", await until(lambda: any(not e["msg"]["echo"] for e in [e for e in events if e["type"] == "osmsg"][n:])),
          [e["msg"]["text"] for e in events if e["type"] == "osmsg"][n:])
    st, r = await ops.call("GET", f"{I}/messages?kind=hw")
    check("hardware messages", st == 200 and isinstance(r, list), r)

    # display
    for what in ("psw", "gpr", "cr", "fpr", "storage"):
        st, r = await ops.call("POST", f"{I}/actions/display", {"cpu": "00", "what": what, "address": "0", "length": 64})
        check(f"display {what}", st == 200 and r["lines"], r)
        if what in ("gpr", "storage") and st == 200:
            print("      " + "\n      ".join(r["lines"][:2]))
    st, r = await ops.call("GET", f"{I}/devices")
    check("devices", st == 200 and r["live"] and r["devices"], r)
    for path in (f"{P}/sysinfo", f"{P}/profiles", f"{I}/profile"):
        st, r = await ops.call("GET", path)
        check("GET ..." + path[len(P):], st == 200, r)
    st, r = await ops.call("GET", "/api/console-info")
    check("console information names Ferrite", r["support_elements"][0]["version"].startswith("Ferrite "), r)

    await files(P, I, admin, ops)

    # consoles
    async with ops.s.ws_connect(f"{ops.base}{I}/console/ascii") as con:
        first = await asyncio.wait_for(con.receive_json(), 5)
        check("Integrated ASCII Console opens", first.get("type") == "connected", first)
        line = b"query users"
        await con.send_bytes(line + b"\r\n")
        seen = b""
        while line not in seen.lower():
            m = await asyncio.wait_for(con.receive(), 10)
            if m.type != aiohttp.WSMsgType.BINARY:
                break
            seen += m.data
        check("a line typed there reaches the console", line in seen.lower(), seen[-300:])
    async with ops.s.ws_connect(f"{ops.base}{I}/console/3270") as con:
        first = await asyncio.wait_for(con.receive_json(), 5)
        m = await asyncio.wait_for(con.receive(), 8)
        check("Integrated 3270 Console shows a screen", first.get("type") == "connected" and m.type == aiohttp.WSMsgType.BINARY
              and m.data[0] in (0xF5, 0x05, 0x7E, 0x0D, 0xF1, 0x01, 0x11, 0xF3), (first, m))

    # CPU orders
    for action, want in (("stop_all", "Not operating"), ("start_all", "Operating")):
        st, r = await ops.call("POST", f"{I}/actions/{action}")
        check(action, st == 200 and await until(lambda: _is(status(), want)), (r, await status()))
    st, r = await ops.call("POST", f"{I}/actions/stop_cp", {"cpu": "00"})
    check("stop_cp 00", st == 200 and await until(lambda: _is(status(), "Not operating")), r)
    for action in ("store_status", "interrupt", "reset_normal"):
        st, r = await ops.call("POST", f"{I}/actions/{action}")
        check(action, st == 200, r)

    # loads
    st, prof = await ops.call("GET", f"{I}/profile")
    ev = await load({"address": "FFF", "clear": True})
    check("a load from a device that is not there fails, with the reason", ev and ev["ok"] is False and "FFF" in str(ev["text"]), ev)
    ev = await load({"address": prof["load"]["address"], "clear": True, "loadparm": "X"})
    check("a load parameter is refused", ev["ok"] is None, ev)
    ev = await load({"address": "FFF", "clear": True, "save": True})
    st, r = await ops.call("GET", f"{I}/profile")
    check("Save these values", r["load"]["address"] == "FFF" and r["load"]["clear"], r["load"])
    ev = await load({"address": prof["load"]["address"], "clear": prof["load"]["clear"], "save": True, "timeout": 60})
    st, r = await ops.call("GET", f"{I}/profile")
    check("and the values of before", r["load"] == prof["load"] and ev["ok"], (r["load"], ev))
    ev = await load({"address": prof["load"]["address"].zfill(4), "clear": True, "timeout": 60})
    check("Load", ev and ev["ok"], ev)

    # power-on reset, what is not served, deactivate
    ev = await task("power_on_reset", {"profile": "default"})
    check("Power-on reset with a system up", ev and ev["ok"], ev)
    check("the CPC is not operating after it", await until(lambda: _is(status(), "Not operating")), await status())
    for method, path in (("GET", f"{P}/iocds"), ("GET", f"{P}/media/x/ins"), ("GET", f"{P}/schedule"), ("GET", f"{I}/osa/00/config"),
                         ("POST", f"{I}/actions/hercules_command")):
        st, r = await ops.call(method, path, {} if method == "POST" else None)
        check(f"not served: {path[len(P):]}", st == 501 and "error" in r, (st, r))
    st, r = await ops.call("POST", f"{I}/actions/deactivate")
    check("Deactivate the image", st == 200 and await until(lambda: _is(status(), "Not activated")), (r, await status()))
    st, r = await ops.call("GET", f"{I}/messages?kind=os")
    check("no messages of an inactive CPC, and no error", st == 200, r)
    st, r = await ops.call("POST", f"{I}/actions/os_command", {"text": "x"})
    check("a command to an inactive CPC is refused", st == 409, (st, r))
    service = User(ops.base)
    await service.call("POST", "/api/logon", {"user": "SERVICE", "password": "SERVMODE"})
    try:
        await backups(P, ops, service)
    finally:
        await service.s.close()
    listener.cancel()


async def files(P, I, admin, ops):
    """Media library, mount, profiles, profile data, analyzer."""
    M = f"{P}/media"

    async def lib():
        st, r = await ops.call("GET", M)
        return {f["name"]: f for f in r["files"]} if st == 200 else r

    async def send(method, path, data=None):
        async with ops.s.request(method, ops.base + path, data=data) as r:
            return r.status, await r.read()
    have = await lib()
    check("media library, with what is in use", any(f["kind"] == "dasd" and f["in_use"] for f in have.values()), have)
    disk = next(n for n, f in have.items() if f["kind"] == "dasd" and f["in_use"])
    st, r = await send("DELETE", f"{M}/{disk.replace('/', '%2F')}")
    check("a disk in use is not deleted", st == 409, r)
    deck, big = "E2E%2Fdeck.jcl", os.urandom(3_000_000)
    st, r = await send("PUT", f"{M}/{deck}", big)
    check("upload into a directory", st == 200, r)
    st, r = await send("GET", f"{M}/{deck}")
    check("download gives the same bytes", st == 200 and r == big, (st, len(r)))
    st, r = await send("PUT", f"{M}/{deck}", b"x")
    check("a file that is there is not replaced unasked", st == 409, r)
    st, r = await send("PUT", f"{M}/{deck}?replace=1", b"//E2E JOB\n")
    check("replace", st == 200 and (await lib())["E2E/deck.jcl"]["size"] == 10, r)
    for body in ({"type": "tape", "name": "E2E/lab.aws", "volser": "E2E001", "labels": True},
                 {"type": "tape", "name": "E2E/nl.aws", "labels": False},
                 {"type": "dasd", "name": "E2E/new.cckd", "volser": "E2E002", "devtype": "3350", "model": "(standard)"},
                 {"type": "dasd", "name": "E2E/fba.cfba", "volser": "E2E003", "devtype": "3370", "model": "A1"}):
        st, r = await ops.call("POST", M, body)
        check(f"create {body['name']}", st == 200 and body["name"] in await lib(), r)
    st, r = await ops.call("POST", M, {"type": "tape", "name": "../x.aws"})
    check("a name outside the library is refused", st in (403, 422), (st, r))

    async def device(n):
        return next(d for d in (await ops.call("GET", f"{I}/devices"))[1]["devices"] if d["devnum"] == n)
    rows = (await ops.call("GET", f"{I}/devices"))[1]["devices"]
    tape = next((d["devnum"] for d in rows if d["class"] == "tape"), None)
    for name, options in (("E2E/lab.aws", "ro"), ("E2E/nl.aws", "")):
        st, r = await ops.call("POST", f"{I}/actions/mount", {"devnum": tape, "media": name, "options": options})
        d = await device(tape)
        check(f"mount {name}", st == 200 and d["media"] == name and d["options"] == options, (r, d))
        check("the library shows the drive", tape in (await lib())[name]["in_use"], await lib())
        st, r = await ops.call("POST", f"{I}/actions/mount", {"devnum": tape})
        check("unload", st == 200 and not (await device(tape))["media"], r)
    st, r = await ops.call("POST", f"{I}/actions/mount", {"devnum": tape, "media": "E2E/lab.aws", "options": "x=1"})
    check("an unknown option is refused", st == 400, r)
    dasd = next(d["devnum"] for d in rows if d["class"] == "dasd")
    st, r = await ops.call("POST", f"{I}/actions/mount", {"devnum": dasd, "media": "E2E/new.cckd"})
    check("a disk is not mounted, with the reason", st == 400 and "device map" in r["error"], r)

    # profiles
    st, was = await ops.call("GET", f"{P}/profiles")
    st, r = await ops.call("PUT", f"{P}/profiles/load/e2e", {"address": "0FFF", "clear": True, "description": "a test"})
    check("a new load profile", st == 200, r)
    st, r = await ops.call("PUT", f"{P}/profiles/reset/e2e", {"iocds": "A0", "load": "e2e", "description": "a test"})
    check("a new reset profile", st == 200, r)
    st, r = await ops.call("GET", f"{P}/profiles")
    check("both are listed", {"e2e"} == {p["name"] for p in r["load"] if p["address"] == "FFF" and p["clear"]}
          and any(p["load"] == "e2e" and p["description"] == "a test" for p in r["reset"]), r)
    st, r = await ops.call("DELETE", f"{P}/profiles/load/e2e")
    check("a load profile in use is not deleted", st == 409, r)
    st, r = await ops.call("PUT", f"{P}/profiles/reset/e2e", {"iocds": "A0", "load": ""})
    check("a reset profile without a load", st == 200 and not next(
        p for p in (await ops.call("GET", f"{P}/profiles"))[1]["reset"] if p["name"] == "e2e")["load"], r)

    # Export/Import Profile Data
    D = f"{P}/profile_data"
    st, media = await ops.call("POST", f"{D}/export", {"target": "media"})
    check("export to removable media", st == 200 and "e2e" in media["data"]["load_profiles"], media)
    st, r = await ops.call("POST", f"{D}/export", {"target": "disk"})
    check("export to the hard drive", st == 200, r)
    for kind in ("reset", "load"):
        st, _ = await ops.call("DELETE", f"{P}/profiles/{kind}/e2e")
        check(f"delete the {kind} profile", st == 200, _)
    st, r = await ops.call("POST", f"{D}/import", {"source": "disk", "id": r["id"], "assign": True})
    st2, now = await ops.call("GET", f"{P}/profiles")
    check("import brings them back", st == 200 and {p["name"] for p in now["load"]} >= {"e2e"}
          and {p["name"] for p in now["reset"]} >= {"e2e"}, (r, now))
    st, r = await ops.call("POST", f"{D}/import", {"source": "media", "data": {"format": "x"}})
    check("other data is not imported", st == 400, r)
    saved = (await ops.call("GET", D))[1]["saved"]
    st, r = await ops.call("DELETE", f"{D}/{saved[0]['id']}")
    check("delete the saved copy", st == 200, r)
    for kind in ("reset", "load"):
        await ops.call("DELETE", f"{P}/profiles/{kind}/e2e")
    check("the profiles are as they were", (await ops.call("GET", f"{P}/profiles"))[1] == was)

    st, r = await ops.call("GET", f"{P}/sioc")
    check("I/O configuration analyzer", st == 200 and all(x["cu_type"] and x["chpid_type"] for x in r["rows"]) and r["rows"], r)
    for name in [n for n in await lib() if n.startswith("E2E/")]:
        st, r = await send("DELETE", f"{M}/{name.replace('/', '%2F')}")
        check(f"delete {name}", st == 200, r)


async def backups(P, ops, service):
    """Backup and Restore Critical Data of the CPC, which is deactivated."""
    st, r = await ops.call("POST", f"{P}/backups")
    check("Backup Critical Data", st == 200, r)
    if st != 200:
        return
    bid = r["id"]
    async with ops.s.get(f"{ops.base}{P}/backups/{bid}") as d:
        blob = await d.read()
    was = (await ops.call("GET", f"{P}/profiles"))[1]
    first = was["reset"][0]["name"]
    await ops.call("PUT", f"{P}/profiles/reset/{first}", {"iocds": "A0", "load": "", "description": "changed"})
    check("a profile is changed", (await ops.call("GET", f"{P}/profiles"))[1] != was)
    for what, kw in (("from the hard drive", {"params": {"id": bid}}), ("from removable media", {"data": blob})):
        async with service.s.post(f"{service.base}{P}/restore", **kw) as d:
            r = await d.json()
            check(f"Restore Critical Data {what}", d.status == 200, r)
        print("      " + json.dumps(r))
    check("the profile is as it was", (await ops.call("GET", f"{P}/profiles"))[1] == was)
    async with service.s.post(f"{service.base}{P}/restore", data=b"x") as d:
        check("what is no backup is refused", d.status == 400)
    st, r = await ops.call("DELETE", f"{P}/backups/{bid}")
    check("delete the backup", st == 200, r)


async def _is(coro, want):
    return await coro == want


if len(sys.argv) != 2:
    sys.exit(__doc__)
asyncio.run(main(sys.argv[1].rstrip("/")))
print("FAILED: %d" % failed if failed else "all passed")
sys.exit(bool(failed))
