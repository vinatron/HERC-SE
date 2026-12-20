"""A stand-in for a Ferrite Support Element, for the fast tests of the HMC's
tasks for a Ferrite CPC (CI has no Ferrite: its repository is private).

It serves the part of Ferrite's SE API (/api/v1, docs/se-api/openapi.yaml in
Ferrite) that those tests use, with the answers' shapes the real SE gives
(0.9.0-beta.3): the CPC and its status, activate and deactivate as jobs, the
event stream, the reset profiles, the IOCDS slots (source, build and check as
jobs, write protection, erase, the IOCDS), the address compares, storage and
dumps.  examples/ferrite-test/e2e.py tests the same tasks against a real one.

A test drives what the real CPC would do through /fake/...:
  POST /fake/match        the compare matches: hits + 1, every CPU stops
  POST /fake/power-loss   the SE and its CPC end: a new run of the SE, the
                          CPC without power, the event streams closed

    python3 -m tests.ferrite_fake --port N --token T
"""
import argparse
import asyncio
import itertools
import json
import secrets
import time

from aiohttp import web

CPC = "FAKE"
BAD = "TYPE=XX"             # a source with this has an error at its line
SOURCE = """         ID    MSG1='FAKE CPC'
         CHPID PATH=((00,0,0)),TYPE=BY
         CHPID PATH=((01,1,0)),TYPE=BL
         CNTLUNIT CUNUMBR=000,PATH=00,SHARED=N,UNIT=2821,UNITADD=((0C,3))
         CNTLUNIT CUNUMBR=010,PATH=01,SHARED=N,UNIT=3880,UNITADD=((50,2))
         IODEVICE ADDRESS=00C,UNIT=3505,CUNUMBR=000
         IODEVICE ADDRESS=(150,2),UNIT=3350,CUNUMBR=010
"""
IOCDS = """# IOCDS {slot}, built by ferrite iocp from {slot}.iocp.
name = "FAKE CPC"
[[paths]]
chpid = 0
kind = "BY"
[[paths]]
chpid = 1
kind = "BL"
[[control_units]]
number = 0
paths = [0]
unit = "2821"
[[control_units]]
number = 16
paths = [1]
unit = "3880"
[[devices]]
number = 12
unit = "3505"
control_units = [0]
[[devices]]
number = 336
unit = "3350"
control_units = [16]
[[devices]]
number = 337
unit = "3350"
control_units = [16]
"""


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def j(fn):
    """A request handler from a function of the request."""
    async def handler(request):
        return fn(request)
    return handler


def problem(status, detail, kind="invalid"):
    return web.json_response({"type": f"urn:ferrite:problem:{kind}", "status": status, "detail": detail}, status=status,
                             content_type="application/problem+json")


class Fake:
    def __init__(self, token, image=CPC):
        self.token = token
        self.image = image              # named by its system (MVS1) on a CPC made from a template and a system
        self.instance = secrets.token_hex(8)
        self.seq = 0
        self.jobs, self.job_ids = {}, itertools.count(1)
        self.sockets = set()
        self.state = "no-power"
        self.cpus = []
        self.last_reset = {}
        self.activations = []           # who activated the CPC (the acting user)
        self.storage = bytearray(64 * 1024)
        self.compares, self.dumps = [], []
        self.slots = {s: {"protected": False, "source": None, "built": None, "version": 1} for s in ("A0", "A1", "A2", "A3")}
        self.slots["A0"].update(source=SOURCE, built=now())

    # ------------------------------------------------------------ state

    def cpc(self) -> dict:
        image = {"name": self.image, "mode": "s370", "state": "not-activated" if self.state == "no-power" else
                 "operating" if any(c["state"] == "operating" for c in self.cpus) else "not-operating", "cpus": self.cpus}
        c = {"name": CPC, "model": "3033", "serial": "FA0001", "state": self.state, "lockout_disruptive_tasks": False,
             "activation_profile": "default", "images": [image]}
        if self.last_reset:
            c["last_reset"] = self.last_reset
        return c

    async def event(self, kind, **data):
        self.seq += 1
        ev = {"type": kind, "sequence": self.seq, **data}
        for ws in list(self.sockets):
            try:
                await ws.send_json(ev)
            except ConnectionError:
                self.sockets.discard(ws)

    async def status(self):
        await self.event("status", status=self.cpc())

    async def job(self, operation, target, run, user=""):
        """A job that does run() at once: its result, or a (problem, messages)."""
        jid = str(next(self.job_ids))
        job = {"id": jid, "operation": operation, "target": target, "state": "running", "created": now()}
        if user:
            job["acting_user"] = user
        self.jobs[jid] = job
        out = run()
        if isinstance(out, tuple):
            job.update(state="failed", error=out[0], messages=out[1], result=out[2])
        else:
            job.update(state="succeeded", result=out or {})
        job["ended"] = now()
        asyncio.get_running_loop().call_later(0.05, lambda: asyncio.ensure_future(self.event("job", job=job)))
        return web.json_response({k: v for k, v in job.items() if k in ("id", "operation", "target", "created")} | {"state": "running"},
                                 status=202)

    def etag(self, slot) -> str:
        s = self.slots[slot]
        return '"%s-%d"' % (slot, s["version"])

    def slot_row(self, slot) -> dict:
        s = self.slots[slot]
        row = {"slot": slot, "active": self.last_reset.get("iocds") == slot and self.state != "no-power",
               "write_protected": s["protected"]}
        if s["built"]:
            row.update(name="FAKE CPC", built=s["built"], source_checksum="crc32:0", current=True)
        return row

    # ---------------------------------------------------------- the API

    def routes(self, app):
        r = app.router
        V = "/api/v1"
        C = V + "/cpcs/{cpc}"
        I = C + "/images/{image}"
        r.add_get("/api/version", self.version)
        r.add_get(V + "/cpcs", j(lambda q: web.json_response([{"name": CPC, "state": self.state, "hardware_messages": 0}])))
        r.add_get(C, j(lambda q: web.json_response(self.cpc())))
        r.add_get(C + "/configuration", j(lambda q: web.json_response({"name": CPC, "model": "3033", "storage": 1, "cpus": 2})))
        r.add_get(C + "/devices", j(lambda q: web.json_response([])))
        r.add_get(C + "/consoles", j(lambda q: web.json_response([])))
        r.add_get(C + "/hardware-messages", j(lambda q: web.json_response([])))
        r.add_get(C + "/profiles/reset", j(lambda q: web.json_response([{"name": "default", "kind": "reset", "in_use": True}])))
        r.add_get(C + "/profiles/load", j(lambda q: web.json_response([{"name": "default", "kind": "load", "in_use": True}])))
        r.add_get(C + "/profiles/reset/{name}", j(lambda q: web.json_response({"iocds": "A0", "load": "default"})))
        r.add_get(C + "/profiles/load/{name}", j(lambda q: web.json_response({"address": "150"})))
        r.add_post(C + "/activate", self.activate)
        r.add_post(C + "/deactivate", self.deactivate)
        r.add_get(V + "/jobs/{job}", j(lambda q: web.json_response(self.jobs[q.match_info["job"]]) if q.match_info["job"] in self.jobs
                  else problem(404, "no such job", "not-found")))
        r.add_get(V + "/events", self.events)
        r.add_get(C + "/iocds", j(lambda q: web.json_response([self.slot_row(s) for s in self.slots])))
        r.add_get(C + "/iocds/{slot}", self.get_slot)
        r.add_patch(C + "/iocds/{slot}", self.patch_slot)
        r.add_delete(C + "/iocds/{slot}", self.erase)
        r.add_get(C + "/iocds/{slot}/source", self.get_source)
        r.add_put(C + "/iocds/{slot}/source", self.put_source)
        r.add_post(C + "/iocds/{slot}/build", self.build)
        r.add_get(C + "/iocds/{slot}/data", self.get_data)
        r.add_get(I + "/compares", j(lambda q: web.json_response(self.compares)))
        r.add_post(I + "/compares", self.set_compare)
        r.add_delete(I + "/compares", self.clear_compares)
        r.add_delete(I + "/compares/{number}", self.clear_compare)
        r.add_get(I + "/storage", self.get_storage)
        r.add_put(I + "/storage", self.put_storage)
        r.add_post(I + "/stop", self.stop)
        r.add_post(I + "/start", self.start)
        r.add_get(I + "/dumps", j(lambda q: web.json_response(self.dumps)))
        r.add_post(I + "/dumps", self.dump)
        r.add_get(I + "/dumps/{dump}/{part}", self.dump_part)
        r.add_post("/fake/match", self.match)
        r.add_post("/fake/power-loss", self.power_loss)

    @web.middleware
    async def auth(self, request, handler):
        if request.path.startswith("/api/v1") and request.headers.get("Authorization") != f"Bearer {self.token}":
            return problem(401, "a request to this SE presents its token", "unauthenticated")
        resp = await handler(request)
        resp.headers["Ferrite-Event-Sequence"] = str(self.seq)
        return resp

    async def version(self, request):
        return web.json_response({"versions": ["v1"], "ferrite": "0.9.0-fake", "commit": "fake", "instance": self.instance})

    async def events(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if json.loads(msg.data).get("type") == "subscribe":
                await ws.send_json({"type": "subscribed", "instance": self.instance, "sequence": self.seq})
                self.sockets.add(ws)
        self.sockets.discard(ws)
        return ws

    # CPC tasks

    async def activate(self, request):
        user = request.headers.get("Ferrite-Acting-User", "")

        def run():
            self.state = "operating"
            self.cpus = [{"address": n, "state": "operating", "psw": "070E000000000000"} for n in (0, 1)]
            self.last_reset = {"time": now(), "reset_profile": "default", "iocds": "A0"}
            self.activations.append(user)
        resp = await self.job("activate", f"/api/v1/cpcs/{CPC}", run, user)
        await self.status()
        return resp

    async def deactivate(self, request):
        def run():
            self.state, self.cpus = "no-power", []
        resp = await self.job("deactivate", f"/api/v1/cpcs/{CPC}", run)
        await self.status()
        return resp

    async def stop(self, request):
        for c in self.cpus:
            c["state"] = "stopped"
        await self.status()
        return web.json_response({})

    async def start(self, request):
        for c in self.cpus:
            c["state"] = "operating"
        await self.status()
        return web.json_response({})

    # IOCDS

    def _slot(self, request):
        slot = request.match_info["slot"]
        return slot if slot in self.slots else None

    async def get_slot(self, request):
        slot = self._slot(request)
        if not slot:
            return problem(404, "no such slot", "not-found")
        return web.json_response(self.slot_row(slot), headers={"ETag": self.etag(slot)})

    async def patch_slot(self, request):
        slot = self._slot(request)
        if request.headers.get("If-Match") != self.etag(slot):
            return problem(412, "the slot has changed", "precondition-failed")
        self.slots[slot]["protected"] = bool((await request.json()).get("write_protected"))
        self.slots[slot]["version"] += 1
        return web.json_response(self.slot_row(slot), headers={"ETag": self.etag(slot)})

    async def erase(self, request):
        slot = self._slot(request)
        if request.headers.get("If-Match") != self.etag(slot):
            return problem(412, "the slot has changed", "precondition-failed")
        if self.slot_row(slot)["active"]:
            return problem(409, f"IOCDS {slot} is the active IOCDS", "wrong-state")
        if self.slots[slot]["protected"]:
            return problem(409, f"IOCDS {slot} is write-protected", "write-protected")
        if not self.slots[slot]["built"]:
            return problem(404, f"IOCDS {slot} has no IOCDS", "not-found")
        self.slots[slot]["built"] = None
        self.slots[slot]["version"] += 1
        return web.Response(status=204)

    async def get_source(self, request):
        slot = self._slot(request)
        if not slot or self.slots[slot]["source"] is None:
            return problem(404, f"no file iocds/{request.match_info['slot']}.iocp", "not-found")
        return web.Response(text=self.slots[slot]["source"], headers={"ETag": '"src-%d"' % self.slots[slot]["version"]})

    async def put_source(self, request):
        slot = self._slot(request)
        s = self.slots[slot]
        exists = s["source"] is not None
        if exists and request.headers.get("If-Match") != '"src-%d"' % s["version"]:
            return problem(428 if "If-Match" not in request.headers else 412, "give the source's ETag", "precondition-failed")
        if not exists and request.headers.get("If-None-Match") != "*":
            return problem(428, "If-None-Match: * for a new file", "precondition-required")
        s["source"] = await request.text()
        s["version"] += 1
        return web.json_response({}, status=200 if exists else 201)

    async def build(self, request):
        slot = self._slot(request)
        s = self.slots[slot]
        check = bool((await request.json()).get("check")) if request.can_read_body else False
        if s["source"] is None:
            return problem(404, f"no file iocds/{slot}.iocp", "not-found")
        if s["protected"] and not check:
            return problem(409, f"IOCDS {slot} is write-protected", "write-protected")

        def run():
            lines = s["source"].splitlines()
            bad = [n for n, line in enumerate(lines, 1) if BAD in line]
            if bad:
                return ({"title": f"The build of IOCDS {slot} failed", "detail": f"IOCDS {slot} has errors: it was not built",
                         "message_id": "FE0815E"},
                        [{"id": "FE0815E", "severity": "E", "text": f"ICP128I line {n}: error: TYPE=XX is not BL or BY", "line": n, "time": now()}
                         for n in bad], {"return_code": 8})
            if check:
                return {"return_code": 0, "report": "STATEMENT LISTING"}
            s["built"] = now()
            s["version"] += 1
            return {"return_code": 0}
        return await self.job("buildIocds", f"/api/v1/cpcs/{CPC}/iocds/{slot}", run)

    async def get_data(self, request):
        slot = self._slot(request)
        if not slot or not self.slots[slot]["built"]:
            return problem(404, "no IOCDS", "not-found")
        return web.Response(text=IOCDS.format(slot=slot), content_type="application/toml")

    # the machine

    async def set_compare(self, request):
        body = await request.json()
        if len(self.compares) >= 8:
            return problem(409, "eight compares are set", "full")
        used = {c["number"] for c in self.compares}
        c = {"number": next(n for n in range(1, 9) if n not in used), "hits": 0, **body}     # the first number free
        self.compares.append(c)
        return web.json_response(c, status=201)

    async def clear_compares(self, request):
        self.compares = []
        return web.Response(status=204)

    async def clear_compare(self, request):
        n = int(request.match_info["number"])
        if not any(c["number"] == n for c in self.compares):
            return problem(404, f"no compare {n} is set", "not-found")
        self.compares = [c for c in self.compares if c["number"] != n]
        return web.Response(status=204)

    async def match(self, request):
        for c in self.compares:
            if c.get("action") == "stop-all":
                c["hits"] += 1
        for c in self.cpus:
            c["state"] = "stopped"
        await self.status()
        return web.json_response({})

    async def get_storage(self, request):
        a, n = int(request.query["address"], 16), int(request.query.get("length", 256))
        if a >= len(self.storage):
            return problem(422, "the address is beyond storage")
        data = self.storage[a:a + n]
        return web.json_response({"space": request.query.get("space", "real"), "address": f"{a:X}", "data": data.hex().upper()})

    async def put_storage(self, request):
        if any(c["state"] == "operating" for c in self.cpus):
            return problem(409, "every CPU is stopped before storage is altered", "not-stopped")
        body = await request.json()
        a, data = int(body["address"], 16), bytes.fromhex(body["data"])
        if a + len(data) > len(self.storage):
            return problem(422, "the address is beyond storage")
        self.storage[a:a + len(data)] = data
        return web.Response(status=204)

    async def dump(self, request):
        if self.state == "no-power":
            return problem(409, "the CPC does not serve", "wrong-state")
        name = f"dump-{len(self.dumps) + 1:03d}"

        def run():
            self.dumps.append({"id": name, "time": now(), "reason": "operator", "size": len(self.storage)})
            return {"dump": name}
        return await self.job("dump", f"/api/v1/cpcs/{CPC}/images/{CPC}", run)

    async def dump_part(self, request):
        if not any(d["id"] == request.match_info["dump"] for d in self.dumps):
            return problem(404, "no such dump", "not-found")
        part = request.match_info["part"]
        if part == "storage":
            return web.Response(body=bytes(self.storage), content_type="application/octet-stream")
        if part == "keys":
            return web.Response(body=bytes(len(self.storage) // 2048), content_type="application/octet-stream")
        if part == "cpus":
            return web.Response(text="CPU 0 PSW 070E0000 00000000\n", content_type="text/plain")
        return problem(404, "no trace", "not-found")

    async def power_loss(self, request):
        self.instance = secrets.token_hex(8)
        self.state, self.cpus = "no-power", []
        self.seq = 0
        for ws in list(self.sockets):
            await ws.close()
        self.sockets.clear()
        return web.json_response({})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--token", required=True)
    args = ap.parse_args()
    fake = Fake(args.token)
    app = web.Application(middlewares=[fake.auth])
    fake.routes(app)
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
