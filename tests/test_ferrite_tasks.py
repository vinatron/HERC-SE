"""The HMC's tasks for a Ferrite CPC that the HMC gives in its own way: the
I/O configuration (IOCDS slots), Stop on CP Address Match, Alter/Display,
dumps, Customize Scheduled Operations and Automatic Activation; against the
stand-in Ferrite SE of tests/ferrite_fake.py, with the HMC in this process.
examples/ferrite-test/e2e.py tests the same against a real Ferrite SE."""
import asyncio
import datetime as dt
import os
import time

import aiohttp
from aiohttp import web

from hmcse import common
from hmcse.ferrite_ops import iocds_summary, iocp_message
from hmcse.hmc_server import HMC
from tests.ferrite_fake import Fake

TOKEN = "t" * 43


class Env:
    """An HMC and a stand-in Ferrite SE, each on a port of the loopback; the
    HMC's user SYSPROG is logged on."""

    async def __aenter__(self):
        self.fake = Fake(TOKEN, self.image_name)
        app = web.Application(middlewares=[self.fake.auth])
        self.fake.routes(app)
        self.runners = []
        self.se_url = await self._serve(app)
        self.hmc = HMC(os.path.join(self.tmp, "hmc.json"), "none")
        common.default_users(self.hmc.config, "")
        self.hmc.config.save()
        self.base = await self._serve(self.hmc.build_app())
        self.s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        await self.call("POST", "/api/logon", {"user": "ACSADMIN", "password": "PASSWORD"})
        st, r = await self.call("POST", "/api/se-definitions", {"url": self.se_url, "token": TOKEN})
        assert st == 200, r
        await self.call("POST", "/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
        c = await until(self.cpc)
        assert c, "the CPC is not in the HMC's inventory"
        self.P = f"/api/cpcs/{c['id']}"
        self.I = f"{self.P}/images/{c['images'][0]['name']}"
        self.link = next(iter(self.hmc.links.values()))
        return self

    def __init__(self, tmp, image="FAKE"):
        self.tmp = str(tmp)
        self.image_name = image

    async def _serve(self, app) -> str:
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.runners.append(runner)
        return "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

    async def __aexit__(self, *exc):
        await self.s.close()
        for r in reversed(self.runners):
            await r.cleanup()

    async def call(self, method, path, body=None):
        async with self.s.request(method, self.base + path, json=body) as r:
            return r.status, await r.json(content_type=None)

    async def cpc(self):
        rows = (await self.call("GET", "/api/cpcs"))[1]
        return rows[0] if rows and rows[0]["se"]["reachable"] else None

    async def image(self):
        return (await self.cpc())["images"][0]

    async def activate(self):
        st, r = await self.call("POST", f"{self.P}/actions/activate")
        assert st == 200, r
        assert await until(lambda: self._status("Operating"))

    async def _status(self, want):
        c = await self.cpc()
        return c and c["images"][0]["status"] == want


async def until(fn, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        x = fn()
        if asyncio.iscoroutine(x):
            x = await x
        if x:
            return x
        await asyncio.sleep(0.05)
    return None


def run(tmp_path, scenario, **kw):
    async def go():
        async with Env(tmp_path, **kw) as env:
            await scenario(env)
    asyncio.run(go())


# ------------------------------------------------------------- IOCDS

def test_iocds_slots_build_check_protect_copy_erase(tmp_path):
    async def scenario(e):
        st, r = await e.call("GET", f"{e.P}/iocds")
        assert st == 200 and [s["slot"] for s in r["slots"]] == ["A0", "A1", "A2", "A3"]
        a0 = r["slots"][0]
        assert a0["status"] == "Valid" and a0["type"] == "Basic" and a0["source"] and r["images"] == ["FAKE"]
        assert r["slots"][1]["status"] == "Blank" and not r["slots"][1]["source"]
        st, r = await e.call("GET", f"{e.P}/iocds/A0")
        assert "IODEVICE" in r["text"] and r["messages"] == []
        sm = r["summary"]
        assert [c["id"] for c in sm["chpids"]] == ["00", "01"] and sm["chpids"][1]["type"] == "BLOCK"
        assert [d["devnum"] for d in sm["devices"]] == ["00C", "150", "151"]
        assert sm["devices"][1]["class"] == "dasd" and sm["devices"][1]["chpid_type"] == "BLOCK"
        assert sm["partitions"] == [{"name": "FAKE", "css": 0, "mif": "-", "devices": 3}]

        # a source with an error: not written, the message at its line
        S = f"{e.P}/iocds/A3"
        bad = "         ID    MSG1='X'\n         CHPID PATH=((00,0,0)),TYPE=XX\n"
        st, r = await e.call("PUT", f"{S}/source", {"source": bad})
        assert st == 200 and r["source"] and r["status"] == "Blank"
        st, r = await e.call("POST", f"{S}/build")
        assert st == 200 and not r["ok"] and not r["written"]
        assert r["messages"] == [{"line": 2, "severity": "E", "text": "ICP128I TYPE=XX is not BL or BY"}]
        st, r = await e.call("GET", S)
        assert r["messages"][0]["line"] == 2        # kept for View, Build Messages
        # Check takes the saved source only
        st, r = await e.call("POST", f"{S}/check", {"source": "something else"})
        assert st == 409 and "save the statements" in r["error"]
        st, r = await e.call("POST", f"{S}/check", {"source": bad})
        assert st == 200 and not r["ok"] and r["messages"][0]["line"] == 2
        # the good source replaces it (with the source's ETag) and builds
        good = (await e.call("GET", f"{e.P}/iocds/A0"))[1]["text"]
        st, r = await e.call("PUT", f"{S}/source", {"source": good})
        assert st == 200
        st, r = await e.call("POST", f"{S}/check", {"source": good})
        assert st == 200 and r["ok"] and r["messages"] == []
        st, r = await e.call("POST", f"{S}/build")
        assert r["ok"] and r["written"] and r["row"]["status"] == "Valid"
        # write protection
        st, r = await e.call("POST", f"{S}/protect", {"on": True})
        assert st == 200 and r["write_protected"]
        st, r = await e.call("POST", f"{S}/build")
        assert not r["written"] and "write-protected" in r["messages"][0]["text"]
        st, r = await e.call("POST", f"{S}/erase")
        assert st == 409 and "write-protected" in r["error"]
        st, r = await e.call("POST", f"{S}/copy", {"to": "A3"})
        assert st == 400
        st, r = await e.call("POST", f"{S}/protect", {"on": False})
        assert not r["write_protected"]
        # Copy Configuration, Erase Data Set
        st, r = await e.call("POST", f"{S}/copy", {"to": "A1"})
        assert st == 200 and r["slot"] == "A1" and r["status"] == "Valid"
        assert e.fake.slots["A1"]["source"] == good
        st, r = await e.call("POST", f"{e.P}/iocds/A1/erase")
        assert st == 200 and r["status"] == "Blank" and r["source"]
        st, r = await e.call("POST", f"{e.P}/iocds/A2/copy", {"to": "A1"})
        assert st == 409 and "no source" in r["error"]
        # the active IOCDS
        await e.activate()
        st, r = await e.call("GET", f"{e.P}/iocds")
        assert r["active"] == "A0" and r["slots"][0]["active"]
        st, r = await e.call("POST", f"{e.P}/iocds/A0/erase")
        assert st == 409 and "active" in r["error"]
        st, r = await e.call("POST", f"{e.P}/iocds/A0/copy", {"to": "A0"})
        assert st == 400
        # what a basic-mode S/370 has not
        for method, rest in (("POST", "images"), ("GET", "dynamic"), ("DELETE", "source")):
            st, r = await e.call(method, f"{e.P}/iocds/A0/{rest}", {} if method == "POST" else None)
            assert st == 501 and r["error"], (rest, st, r)
        # the task's role: an operator does not see the I/O configuration
        op = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        async with op.post(e.base + "/api/logon", json={"user": "OPERATOR", "password": "PASSWORD"}):
            pass
        async with op.get(e.base + f"{e.P}/iocds") as r:
            assert r.status == 403
        await op.close()
    run(tmp_path, scenario)


def test_iocp_messages_and_views():
    assert iocp_message({"id": "FE0815W", "severity": "W", "text": "ICP051I line 12: warning: a thing"}) == \
        {"line": 12, "severity": "W", "text": "ICP051I a thing"}
    # the SE's own line (API 1.0.0-draft.13) is taken before the text's
    assert iocp_message({"id": "FE0815E", "severity": "E", "text": "ICP128I line 3: error: x", "line": 4})["line"] == 4
    assert iocp_message({"id": "FE0815E", "severity": "E", "text": "ICP300I a check after all input", "line": 9}) == \
        {"line": 9, "severity": "E", "text": "FE0815E ICP300I a check after all input"}
    assert iocp_message({"id": "FE0824E", "severity": "E", "text": "the tool failed"}) == \
        {"line": 0, "severity": "E", "text": "FE0824E the tool failed"}
    sm = iocds_summary({"paths": [{"chpid": 2, "kind": "BL"}], "control_units": [{"number": 1, "paths": [2], "unit": "3803"}],
                        "devices": [{"number": 0x480, "unit": "3420", "control_units": [1, 9]}]}, "CPC1")
    assert sm["devices"] == [{"devnum": "480", "unit": "3420", "class": "tape", "cus": ["001"], "chpid_type": "BLOCK",
                              "partitions": ["CPC1"]}]


# ---------------------------------------------- the machine: compares, storage, dumps

def test_address_match_alter_storage_and_dumps(tmp_path):
    async def scenario(e):
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "1000"})
        assert st == 409 and "not activated" in r["error"]
        await e.activate()
        # Stop on CP Address Match: one address, a compare that stops every CPU
        for body, why in (({"address": "100", "to": "200"}, "one address"), ({"address": "101"}, "even"),
                          ({"address": "100", "kind": "io"}, "reference"), ({"address": "G"}, "hexadecimal")):
            st, r = await e.call("POST", f"{e.I}/actions/address_match", body)
            assert st == 400 and why in r["error"], (body, r)
        # a compare set at the CPC's console (ferritectl do FAKE compare ...): not the HMC's
        theirs = {"number": 1, "hits": 0, "kind": "fetch", "address": "100", "space": "real", "action": "trace"}
        e.fake.compares.append(dict(theirs))
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "01000", "to": "1000", "kind": "store"})
        assert st == 200 and r["address_match"]["from"] == "1000" and r["address_match"]["set_by"] == "SYSPROG"
        assert r["address_match"]["number"] == 2
        assert e.fake.compares == [theirs, {"number": 2, "hits": 0, "kind": "store", "address": "01000", "space": "logical",
                                            "action": "stop-all"}]
        assert (await e.image())["address_match"]["kind"] == "store"
        # a second one replaces the HMC's own only
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "2000"})
        assert [(c["number"], c["kind"]) for c in e.fake.compares] == [(1, "fetch"), (2, "instruction")]
        # the CPC matches it: every CPU stops, and the match is shown
        async with e.s.post(e.se_url + "/fake/match"):
            pass

        async def hit():
            im = await e.image()
            return im["status"] == "Not operating" and (im["address_match"] or {}).get("hit")
        h = await until(hit)
        assert h and h["cpu"] == "CP00" and "2000" in h["instruction"]
        # read again after the HMC's restart, by the number it kept
        e.link.compare, e.link._ops = None, None
        await e.link._read_compares(f"{e.link._cpc}/images/FAKE")
        assert e.link.compare["from"] == "2000" and e.link.compare["set_by"] == "SYSPROG" and e.link.compare["number"] == 2
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"reset": True})
        assert st == 200 and r["address_match"] is None and e.fake.compares == [theirs]
        assert (await e.image())["address_match"] is None
        # Reset again, with none of its own set: the console's compare stays
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"reset": True})
        assert st == 200 and e.fake.compares == [theirs]
        # the HMC's compare deleted at the CPC's console: no longer shown
        await e.call("POST", f"{e.I}/actions/address_match", {"address": "3000"})
        e.fake.compares = [theirs]
        await e.link._read_compares(f"{e.link._cpc}/images/FAKE")
        assert e.link.compare is None and "compare" not in e.link.ops
        # a stop-all compare that is not the HMC's is never taken for its own
        e.fake.compares.append({"number": 5, "hits": 0, "kind": "any", "address": "200", "space": "real", "action": "stop-all"})
        await e.link._read_compares(f"{e.link._cpc}/images/FAKE")
        assert e.link.compare is None
        e.fake.compares = [theirs]
        # nor one set at the console with the number of the HMC's, after the HMC's was deleted there
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "4000"})
        n = r["address_match"]["number"]
        other = {"number": n, "hits": 0, "kind": "store", "address": "4000", "space": "real", "action": "stop-all"}
        e.fake.compares = [theirs, dict(other)]
        e.link.compare = None                       # as after the HMC's restart
        await e.link._read_compares(f"{e.link._cpc}/images/FAKE")
        assert e.link.compare is None
        e.link.ops["compare"] = {"number": n, "from": "4000", "kind": "instruction", "set_by": "SYSPROG", "set_at": 0}
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"reset": True})
        assert st == 200 and e.fake.compares == [theirs, other]
        e.fake.compares = []

        # Alter/Display: every CPU stopped
        st, r = await e.call("POST", f"{e.I}/actions/start_all")
        assert await until(lambda: e._status("Operating"))
        st, r = await e.call("POST", f"{e.I}/actions/alter_storage", {"address": "200", "data": "47F0 C010"})
        assert st == 409 and "stopped" in r["error"]
        await e.call("POST", f"{e.I}/actions/stop_all")
        assert await until(lambda: e._status("Not operating"))
        st, r = await e.call("POST", f"{e.I}/actions/alter_storage", {"address": "200", "data": "47F0 C010"})
        assert st == 200 and r["lines"][0].startswith("R:000200  47F0C010"), r
        assert e.fake.storage[0x200:0x204] == bytes.fromhex("47F0C010")
        for body in ({"address": "200", "data": "ABC"}, {"address": "200", "data": ""}, {"address": "XYZ", "data": "00"}):
            st, r = await e.call("POST", f"{e.I}/actions/alter_storage", body)
            assert st == 400, (body, r)
        st, r = await e.call("POST", f"{e.I}/actions/alter_storage", {"address": "FFFFFF", "data": "0000"})
        assert st == 422

        # dumps: taken as a job, listed, their parts downloaded
        st, r = await e.call("POST", f"{e.I}/dumps")
        assert st == 200 and r == {"ok": True, "dump": "dump-001"}
        st, r = await e.call("GET", f"{e.I}/dumps")
        assert [d["id"] for d in r["dumps"]] == ["dump-001"] and r["dumps"][0]["time"] > 0 and r["parts"][0] == "storage"
        async with e.s.get(f"{e.base}{e.I}/dumps/dump-001/storage") as d:
            body = await d.read()
            assert d.status == 200 and len(body) == 65536 and body[0x200:0x204] == bytes.fromhex("47F0C010")
            assert d.headers["Content-Disposition"] == 'attachment; filename="FAKE-dump-001.bin"'
        async with e.s.get(f"{e.base}{e.I}/dumps/dump-001/cpus") as d:
            assert d.status == 200 and "PSW" in await d.text()
        for part, status in (("dump-001/trace", 404), ("dump-001/nosuch", 404), ("dump-009/storage", 404)):
            async with e.s.get(f"{e.base}{e.I}/dumps/{part}") as d:
                assert d.status == status, part
        # deactivated: no dump, no address match
        await e.call("POST", f"{e.I}/actions/deactivate")
        st, r = await e.call("POST", f"{e.I}/dumps")
        assert st == 409
    run(tmp_path, scenario)


# ------------------------------------------- scheduled operations, Automatic Activation

def test_scheduled_operations_run_by_the_hmc(tmp_path):
    async def scenario(e):
        st, r = await e.call("GET", f"{e.P}/schedule")
        assert st == 200 and r["scheduled"] == [] and r["profiles"] == ["default"] and r["assigned"] == "default"
        utc = dt.datetime.now(dt.timezone.utc)

        def at(delta):
            t = utc + delta
            return {"date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), "tz": "UTC"}
        st, r = await e.call("POST", f"{e.P}/schedule", {"operation": "activate", **at(dt.timedelta(minutes=-5))})
        assert st == 400 and "future" in r["error"]
        st, r = await e.call("POST", f"{e.P}/schedule", {"operation": "activate", "profile": "nosuch", **at(dt.timedelta(hours=1))})
        assert st == 400 and "NOSUCH" in r["error"]
        st, act = await e.call("POST", f"{e.P}/schedule", {"operation": "activate", "profile": "DEFAULT", **at(dt.timedelta(hours=1))})
        assert st == 200 and act["profile"] == "default" and act["object"] == "FAKE" and act["remaining"] == 1
        st, bk = await e.call("POST", f"{e.P}/schedule", {"operation": "backup", **at(dt.timedelta(hours=2)),
                                                          "repeat": {"interval": 1, "unit": "days", "count": 3}})
        assert st == 200 and bk["repeat_text"] == "Every day; 3 times"
        st, old = await e.call("POST", f"{e.P}/schedule", {"operation": "deactivate", **at(dt.timedelta(hours=3))})
        st, r = await e.call("GET", f"{e.P}/schedule")
        assert [x["operation"] for x in r["scheduled"]] == ["activate", "backup", "deactivate"]
        # kept by the HMC beside its configuration
        assert os.path.isfile(os.path.join(e.tmp, "ferrite", e.link.d["id"], "operations.json"))

        # the HMC runs them when they are due: activate, then the backup
        await e.link._check_schedule(act["at"] + 5)
        assert await until(lambda: e._status("Operating"))
        assert e.fake.activations == [f"{e.hmc.config.data.get('console_name', 'HMC')}/SCHEDULE"]
        assert await until(lambda: any(m["id"] == "HMC0040I" and "Activate" in m["text"] for m in e.hmc.console.hw_messages))
        await e.link._check_schedule(bk["at"] + 5)
        st, r = await e.call("GET", f"{e.P}/backups")
        assert len(r["backups"]) == 1
        st, r = await e.call("GET", f"{e.P}/schedule")
        rows = {x["operation"]: x for x in r["scheduled"]}
        assert set(rows) == {"backup", "deactivate"} and rows["backup"]["remaining"] == 2 and rows["backup"]["at"] == bk["at"] + 86400
        # one missed (the HMC was down): said, and not run
        await e.link._check_schedule(old["at"] + 3600)
        assert any(m["id"] == "HMC0042W" for m in e.hmc.console.hw_messages)
        assert await e._status("Operating")
        st, r = await e.call("DELETE", f"{e.P}/schedule/{bk['id']}")
        assert st == 200 and (await e.call("GET", f"{e.P}/schedule"))[1]["scheduled"] == []
        st, r = await e.call("DELETE", f"{e.P}/schedule/{bk['id']}")
        assert st == 404
    run(tmp_path, scenario)


def test_automatic_activation_when_power_is_restored(tmp_path):
    async def scenario(e):
        st, r = await e.call("GET", f"{e.P}/auto_activation")
        assert st == 200 and r == {"name": "FAKE", "enabled": False, "operating": False, "profile": "default", "last": ""}
        st, r = await e.call("PUT", f"{e.P}/auto_activation", {"enabled": "yes"})
        assert st == 400
        st, r = await e.call("PUT", f"{e.P}/auto_activation", {"enabled": True})
        assert st == 200 and r["enabled"] and (await e.cpc())["auto_activation"]

        async def power_loss():
            n = len([m for m in e.hmc.console.hw_messages if m["id"] == "HMC0002I"])
            async with e.s.post(e.se_url + "/fake/power-loss"):
                pass
            # the HMC reconnects to the new run of the SE
            assert await until(lambda: len([m for m in e.hmc.console.hw_messages if m["id"] == "HMC0002I"]) > n, 20)

        # the CPC was not operating: it stays so
        await power_loss()
        await asyncio.sleep(0.3)
        assert e.fake.activations == [] and await e._status("Not activated")
        # operating when power was lost: activated again by the HMC
        await e.activate()
        await power_loss()
        assert await until(lambda: e._status("Operating"))
        assert any(m["id"] == "HMC0043I" for m in e.hmc.console.hw_messages)
        assert e.fake.activations[-1].endswith("/AUTO")
        st, r = await e.call("GET", f"{e.P}/auto_activation")
        assert r["last"] and r["operating"]
        # disabled: nothing is done
        await e.call("PUT", f"{e.P}/auto_activation", {"enabled": False})
        n = len(e.fake.activations)
        await power_loss()
        await asyncio.sleep(0.3)
        assert len(e.fake.activations) == n and not (await e.cpc())["auto_activation"]
    run(tmp_path, scenario)


def test_an_image_named_by_its_system(tmp_path):
    """A CPC made from a template and a system has an image named by the
    system (MVS1 on CPC FAKE): the HMC's texts name the image, not the CPC."""
    async def scenario(e):
        assert e.I.endswith("/images/MVS1")
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "1000"})
        assert st == 409 and r["error"] == "Image MVS1 is not activated"
        st, r = await e.call("GET", f"{e.P}/iocds")
        assert r["images"] == ["MVS1"] and r["slots"][0]["partitions"] == ["MVS1"]
        st, r = await e.call("GET", f"{e.P}/iocds/A0")
        assert r["summary"]["partitions"][0]["name"] == "MVS1" and r["summary"]["devices"][0]["partitions"] == ["MVS1"]
        assert r["summary"]["chpids"][0]["access"] == ["MVS1"]
        await e.activate()
        st, r = await e.call("POST", f"{e.I}/actions/address_match", {"address": "1000"})
        assert st == 200
        st, r = await e.call("POST", f"{e.I}/dumps")
        assert st == 200
        async with e.s.get(f"{e.base}{e.I}/dumps/{r['dump']}/cpus") as d:
            assert d.status == 200
    run(tmp_path, scenario, image="MVS1")
