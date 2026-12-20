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


SE = {}        # the SE's address and token, for what the test does at the SE itself


async def se(method, path, body=None):
    """A request of the SE's own API, as ferritectl makes it."""
    h = {"Authorization": f"Bearer {SE['token']}"} if SE.get("token") else {}
    async with aiohttp.ClientSession() as s:
        async with s.request(method, SE["url"] + "/api/v1" + path, json=body, headers=h) as r:
            return r.status, await r.json(content_type=None) if r.content_length != 0 else None


async def run(url, admin, ops):
    SE.update(url=url, token=os.environ.get("FERRITE_SE_TOKEN", ""))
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
    one = "Not operating" if len(img["cpus"]) == 1 else "Stopped CPs"     # the others still run
    check("stop_cp 00", st == 200 and await until(lambda: _is(status(), one)), (r, await status()))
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
    await machine(I, ops, status, cpc)

    # power-on reset, what is not served, deactivate
    ev = await task("power_on_reset", {"profile": "default"})
    check("Power-on reset with a system up", ev and ev["ok"], ev)
    check("the CPC is not operating after it", await until(lambda: _is(status(), "Not operating")), await status())
    for method, path in (("GET", f"{P}/media/x/ins"), ("GET", f"{I}/osa/00/config"), ("POST", f"{P}/iocds/A0/dynamic"),
                         ("POST", f"{I}/actions/hercules_command")):
        st, r = await ops.call(method, path, {} if method == "POST" else None)
        check(f"not served: {path[len(P):]}", st == 501 and "error" in r, (st, r))
    await iocds(P, ops)
    await operations(P, ops, cpc)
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


async def machine(I, ops, status, cpc):
    """Alter/Display, dumps and Stop on CP Address Match on the running system."""
    async def storage(address, length=8):
        st, r = await ops.call("POST", f"{I}/actions/display", {"cpu": "00", "what": "storage", "address": address, "length": length})
        return "".join(r["lines"][0].split()[1:1 + length // 4]) if st == 200 and r["lines"] else ""

    async def stopped(want=True):
        await ops.call("POST", f"{I}/actions/{'stop_all' if want else 'start_all'}")
        return await until(lambda: _is(status(), "Not operating" if want else "Operating"), 30)

    # Alter/Display: the bytes of before, stored again
    data = await storage("200")
    st, r = await ops.call("POST", f"{I}/actions/alter_storage", {"address": "200", "data": data})
    check("altering storage with the CPs running is refused, with the reason", st == 409 and "stopped" in r["error"], (st, r))
    check("Stop All", await stopped())
    st, r = await ops.call("POST", f"{I}/actions/alter_storage", {"address": "200", "data": data})
    check("alter storage", st == 200 and "".join(r["lines"][0].split()[1:3]) == data, (st, r, data))
    st, r = await ops.call("POST", f"{I}/actions/alter_storage", {"address": "200", "data": "XYZ"})
    check("data that is not hexadecimal is refused", st == 400, (st, r))
    check("Start All", await stopped(False))

    # dumps
    st, r = await ops.call("POST", f"{I}/dumps")
    check("Dump", st == 200 and r.get("dump"), (st, r))
    st, lst = await ops.call("GET", f"{I}/dumps")
    dump = next((d for d in lst.get("dumps", []) if d["id"] == r.get("dump")), None) if st == 200 else None
    check("the dump is listed", dump and dump["reason"] == "operator" and dump["size"] > 0, lst)
    if dump:
        for part, ok in (("cpus", lambda b: b and b"PSW" in b.upper()), ("storage", lambda b: len(b) == dump["size"]),
                         ("keys", lambda b: len(b) == dump["size"] // 2048)):
            async with ops.s.get(f"{ops.base}{I}/dumps/{dump['id']}/{part}") as d:
                body = await d.read()
                check(f"download the dump's {part}", d.status == 200 and ok(body), (d.status, len(body), body[:200]))
        async with ops.s.get(f"{ops.base}{I}/dumps/{dump['id']}/x") as d:
            check("no such part", d.status == 404, d.status)

    # Stop on CP Address Match: the I/O interruption's new PSW, which a line
    # typed at the console of the system that waits for its operator takes
    st, r = await ops.call("POST", f"{I}/actions/address_match", {"address": "100", "to": "200"})
    check("a range is refused, with the reason", st == 400 and "one address" in r["error"], r)
    # a compare set at the CPC's console (ferritectl do CPC compare ...), which the HMC leaves alone
    name = I.rsplit("/", 1)[1]
    C = f"/cpcs/{name}/images/{name}/compares"
    st, theirs = await se("POST", C, {"kind": "fetch", "address": "7F000", "space": "real", "action": "trace"})
    check("a compare set at the SE itself", st == 201, (st, theirs))
    psw = await storage("78")
    target = f"{int(psw[8:16] or '0', 16) & 0xFFFFFF:X}"
    st, r = await ops.call("POST", f"{I}/actions/address_match", {"address": target, "kind": "instruction"})
    check(f"Stop on CP Address Match at {target}", st == 200 and r["address_match"]["from"] == target, r)
    st, r = await ops.call("POST", f"{I}/actions/address_match", {"address": target, "kind": "instruction"})
    mine = r.get("address_match", {}).get("number")
    st, rows = await se("GET", C)
    check("set again, it replaces the HMC's own compare only", sorted(c["number"] for c in rows) == sorted([theirs["number"], mine]), rows)
    await ops.call("POST", f"{I}/actions/os_command", {"text": ""})

    async def hit():
        img = (await cpc())["images"][0]
        return img["status"] == "Not operating" and (img.get("address_match") or {}).get("hit")
    check("the CPs stop at the address, and the match is shown", await until(hit, 60), (await cpc())["images"][0])
    st, r = await ops.call("POST", f"{I}/actions/address_match", {"reset": True})
    check("Reset the address match", st == 200 and r["address_match"] is None, r)
    st, rows = await se("GET", C)
    check("the compare set at the SE is still set", [c["number"] for c in rows] == [theirs["number"]], rows)
    st, _ = await se("DELETE", f"{C}/{theirs['number']}")
    check("and is deleted there", st == 204, st)
    check("and Start All", await stopped(False))


async def iocds(P, ops):
    """The I/O configuration: the IOCDS slots, a source built and checked,
    write protection, copy and erase."""
    st, r = await ops.call("GET", f"{P}/iocds")
    check("the IOCDS slots", st == 200 and [s["slot"] for s in r["slots"]][:4] == ["A0", "A1", "A2", "A3"], r)
    if st != 200:
        return
    built = next((s for s in r["slots"] if s["status"] == "Valid"), None)
    check("one is built", built and built["source"] and built["built"], r["slots"])
    if not built:
        return
    st, a = await ops.call("GET", f"{P}/iocds/{built['slot']}")
    check("its source and views", st == 200 and a["text"] and a["summary"]["chpids"] and a["summary"]["devices"]
          and a["summary"]["partitions"][0]["devices"] == len(a["summary"]["devices"]), (st, {k: a.get(k) for k in ("slot", "summary")}))
    S = f"{P}/iocds/A3"
    bad = "         ID    MSG1='E2E'\n         CHPID PATH=((00,0,0)),TYPE=XX\n"
    st, r = await ops.call("PUT", f"{S}/source", {"source": bad})
    check("a source saved", st == 200 and r["source"], r)
    st, r = await ops.call("POST", f"{S}/build")
    check("a build with errors: not written, the messages with their lines", st == 200 and not r["written"]
          and any(m["line"] == 2 and m["severity"] == "E" and m["text"].startswith("ICP") for m in r["messages"]), r)
    st, r = await ops.call("POST", f"{S}/check", {"source": a["text"]})
    check("Check of statements that are not saved is refused, with the reason", st == 409 and "save" in r["error"], r)
    st, r = await ops.call("PUT", f"{S}/source", {"source": a["text"]})
    st, r = await ops.call("POST", f"{S}/check", {"source": a["text"]})
    check("Check", st == 200 and r["ok"], r)
    st, r = await ops.call("POST", f"{S}/build")
    check("Build Data Set", st == 200 and r["written"] and r["row"]["status"] == "Valid" and not r["row"]["source_newer"], r)
    st, r = await ops.call("GET", S)
    check("the build's messages are kept", st == 200 and r["messages"] == [] and r["summary"], r.get("messages"))
    st, r = await ops.call("POST", f"{S}/protect", {"on": True})
    check("Enable Write Protection", st == 200 and r["write_protected"], r)
    st, r = await ops.call("POST", f"{S}/build")
    check("a write-protected IOCDS is not built", st == 200 and not r["written"], r)
    st, r = await ops.call("POST", f"{S}/erase")
    check("nor erased", st == 409, (st, r))
    st, r = await ops.call("POST", f"{S}/protect", {"on": False})
    check("Disable Write Protection", st == 200 and not r["write_protected"], r)
    st, r = await ops.call("POST", f"{S}/copy", {"to": "A2"})
    check("Copy Configuration to A2, built there", st == 200 and r["slot"] == "A2" and r["status"] == "Valid", r)
    for slot in ("A2", "A3"):
        st, r = await ops.call("POST", f"{P}/iocds/{slot}/erase")
        check(f"Erase Data Set {slot}", st == 200 and r["status"] == "Blank", r)
    st, r = await ops.call("GET", f"{P}/iocds")
    active = r.get("active")
    if active:
        st, r = await ops.call("POST", f"{P}/iocds/{active}/erase")
        check("the active IOCDS is not erased", st == 409, (st, r))


async def operations(P, ops, cpc):
    """Customize Scheduled Operations and Automatic Activation, which the HMC
    keeps and runs for a Ferrite CPC."""
    import datetime as dt
    st, r = await ops.call("GET", f"{P}/schedule")
    check("scheduled operations", st == 200 and r["scheduled"] == [] and r["profiles"], r)
    if st != 200:
        return
    now = dt.datetime.now(dt.timezone.utc)
    when = lambda t: {"date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "tz": "UTC"}  # noqa: E731
    st, r = await ops.call("POST", f"{P}/schedule", {"operation": "backup", **when(now - dt.timedelta(minutes=5))})
    check("a time past is refused", st == 400, r)
    st, r = await ops.call("POST", f"{P}/schedule", {"operation": "activate", "profile": "nosuch", **when(now + dt.timedelta(days=1))})
    check("a reset profile that is not there is refused", st == 400, r)
    st, r = await ops.call("POST", f"{P}/schedule", {"operation": "activate", **when(now + dt.timedelta(days=1)),
                                                     "repeat": {"weekdays": [0, 2], "interval": 1, "count": 5}})
    check("schedule an activation that repeats", st == 200 and r["remaining"] == 5 and "Monday" in r["repeat_text"], r)
    st, r2 = await ops.call("DELETE", f"{P}/schedule/{r.get('id')}")
    check("and delete it", st == 200 and (await ops.call("GET", f"{P}/schedule"))[1]["scheduled"] == [], r2)
    before = len((await ops.call("GET", f"{P}/backups"))[1]["backups"])
    at = (now + dt.timedelta(minutes=1)).replace(second=0)
    st, r = await ops.call("POST", f"{P}/schedule", {"operation": "backup", **when(at)})
    check("schedule Backup Critical Data in a minute", st == 200, r)

    async def made():
        b = (await ops.call("GET", f"{P}/backups"))[1]["backups"]
        return b if len(b) > before else None
    b = await until(made, 150)
    check("the HMC runs it", b and not (await ops.call("GET", f"{P}/schedule"))[1]["scheduled"], b)
    for x in (b or [])[before:]:
        await ops.call("DELETE", f"{P}/backups/{x['id']}")

    st, r = await ops.call("GET", f"{P}/auto_activation")
    check("Automatic Activation", st == 200 and r["enabled"] is False, r)
    st, r = await ops.call("PUT", f"{P}/auto_activation", {"enabled": True})
    check("enable it", st == 200 and r["enabled"] and (await cpc())["auto_activation"], r)
    st, r = await ops.call("PUT", f"{P}/auto_activation", {"enabled": "yes"})
    check("what is not true or false is refused", st == 400, r)
    st, r = await ops.call("PUT", f"{P}/auto_activation", {"enabled": False})
    check("disable it", st == 200 and not r["enabled"] and not (await cpc())["auto_activation"], r)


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
