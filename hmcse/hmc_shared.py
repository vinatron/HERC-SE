"""Shared DASD Server: DASD shared by partitions of several CPCs, hosted by
the HMC.  A Hercules extension, with no task in the operations guides (a
real installation cables the DASD control unit to each CPC).

The HMC runs a device controller, as an SE does for its own Shared I/O: a
Hercules process with no CPs that owns the volume files (kept in the HMC's
shared-dasd folder) and runs Hercules' Shared Device Server on a loopback
port.  Each volume has a candidate list of CPC.IMAGE names (or every
partition of every CPC).

The partitions reach it through the Support Elements, so no new port is
opened on any host and nothing is reachable without an SE's API token:

  1. The HMC gives each SE the devices its partitions may use
     (PUT /api/cpcs/{cpc}/hmc-shared/{hmc_id}, with the SE's API token).
  2. The SE listens on a loopback port for that HMC, and a partition in a
     device's candidate list is activated with a client statement
     (devnum type 127.0.0.1:port:devnum: TCP, as Hercules takes "localhost"
     for its own Unix socket).
  3. When Hercules connects, the SE tells the HMC on its event stream
     (hmc_shared_tunnel, sent only to the HMC's API connections); the HMC
     opens a websocket back to the SE (GET .../hmc-shared/tunnel/{conn},
     API token) and joins it to its controller's port.

A changed candidate list takes effect when a partition is next activated,
as with the IOCDS.  If the HMC or its controller is down, Hercules' client
retries until the volume can be reached again.
"""

import asyncio
import collections
import os
import re
import secrets
import signal
import socket
import time
import uuid

import aiohttp
from aiohttp import web

from .hercules import HERCULES_BIN, build_config
from .media import DASD_MODELS, DASD_TYPES, utility
from .shared_io import CLIENT_OPTS, DEVNUM_RE, listen_addresses

DEFAULT_PORT = 3995
MAX_DEVICES = 64
CLAIM_TIMEOUT = 15          # seconds an SE holds a connection for the HMC
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
IMAGE_RE = re.compile(r"^[A-Z0-9][A-Z0-9#@$_-]{0,15}\.[A-Z0-9#@$]{1,8}$")


def _devices(devs, for_se: bool) -> list:
    """Check a device list: the HMC's (file, partitions CPC.IMAGE) or the
    part an SE is given (partitions IMAGE).  ValueError says what is wrong."""
    if not isinstance(devs, list):
        raise ValueError("The shared devices must be a list")
    if len(devs) > MAX_DEVICES:
        raise ValueError(f"At most {MAX_DEVICES} shared devices")
    out, seen = [], set()
    for d in devs:
        if not isinstance(d, dict):
            raise ValueError("A shared device is a set of values")
        devnum = str(d.get("devnum", "")).strip()
        if not DEVNUM_RE.match(devnum):
            raise ValueError(f"Device number {devnum!r}: give 1-4 hexadecimal digits")
        devnum = devnum.upper().zfill(4)
        if devnum in seen:
            raise ValueError(f"Shared device {devnum} is listed twice")
        seen.add(devnum)
        devtype = str(d.get("type", "")).upper()
        if devtype not in DASD_TYPES:
            raise ValueError(f"Shared device {devnum}: only DASD can be shared (the type {devtype or '?'} is not a DASD)")
        opts = str(d.get("options", "")).split()
        bad = [o for o in opts if not CLIENT_OPTS.match(o)]
        if bad:
            raise ValueError(f"Shared device {devnum}: the only option is cu= (not {bad[0]})")
        cands = d.get("partitions")
        if cands is not None:
            if not isinstance(cands, list) or not cands:
                raise ValueError(f"Shared device {devnum}: choose the partitions that may use it")
            cands = sorted({str(p).strip().upper() for p in cands})
            for p in cands:
                if not (re.match(r"^[A-Z0-9#@$]{1,8}$", p) if for_se else IMAGE_RE.match(p)):
                    raise ValueError(f"Shared device {devnum}: {p!r} is not a partition"
                                     + ("" if for_se else " (give CPC.IMAGE)"))
        rec = {"devnum": devnum, "type": devtype, "options": " ".join(opts), "partitions": cands}
        if not for_se:
            name = str(d.get("file", "")).strip()
            if not FILE_RE.match(name):
                raise ValueError(f"Shared device {devnum}: choose a volume of the Shared DASD Server")
            rec["file"] = name
            rec["description"] = str(d.get("description", ""))[:64]
        out.append(rec)
    return out


def _closed(writer):
    try:
        writer.close()
    except Exception:
        pass


# ======================================================================
# Support Element side
# ======================================================================

class SEEndpoint:
    """The SE's part: the devices each HMC gives its partitions, a loopback
    listener for each such HMC, and the tunnels the HMC opens back."""

    def __init__(self, se):
        self.se = se
        self.servers: dict[str, asyncio.AbstractServer] = {}
        self.pending: dict[str, dict] = {}
        self.tunnels: dict[str, dict] = {}

    @property
    def cfg(self) -> dict:
        return self.se.config.data.setdefault("hmc_shared", {})

    def usable(self, c: dict) -> bool:
        return bool(c.get("running")) and self.hmc_connected()

    def client_lines(self, image: str, usable_only: bool = False) -> list[str]:
        """Client statements for an image; with usable_only, only of HMCs
        that can serve them now: Hercules gives a device whose server cannot
        be reached when it starts no geometry, so it would never work."""
        out = []
        for hmc_id, c in sorted(self.cfg.items()):
            if not c.get("port") or (usable_only and not self.usable(c)):
                continue
            for d in c.get("devices", []):
                if d["partitions"] is None or image in d["partitions"]:
                    out.append(" ".join([d["devnum"], d["type"], f"127.0.0.1:{c['port']}:{d['devnum']}"]
                                        + d["options"].split()))
        return out

    async def start(self):
        for hmc_id in list(self.cfg):
            await self._listen(hmc_id)

    async def stop(self):
        for srv in self.servers.values():
            srv.close()
        self.servers.clear()

    async def _listen(self, hmc_id: str):
        if hmc_id in self.servers:
            return
        c = self.cfg[hmc_id]

        async def accept(reader, writer):
            await self._accept(hmc_id, reader, writer)

        for port in ([c["port"]] if c.get("port") else []) + [0]:
            try:
                srv = await asyncio.start_server(accept, "127.0.0.1", port)
                break
            except OSError:
                continue
        port = srv.sockets[0].getsockname()[1]
        if c.get("port") and port != c["port"]:
            await self.se.console.console_message(
                "SE0071W", f"Shared DASD Server of {c.get('name') or 'an HMC'}: port {c['port']} is in use, so the "
                           f"partitions activated from now on use port {port}; active partitions must be reactivated")
        c["port"] = port
        self.se.config.save()
        self.servers[hmc_id] = srv

    async def _accept(self, hmc_id, reader, writer):
        conn = secrets.token_hex(12)
        entry = {"hmc_id": hmc_id, "reader": reader, "writer": writer,
                 "claimed": asyncio.get_running_loop().create_future(),
                 "done": asyncio.get_running_loop().create_future()}
        self.pending[conn] = entry
        await self.se.console.hub.publish(
            {"type": "hmc_shared_tunnel", "hmc_id": hmc_id, "conn": conn, "cpc": self.se.cpc.get("name")},
            users={"HMC:hmc"})
        try:
            await asyncio.wait_for(asyncio.shield(entry["claimed"]), CLAIM_TIMEOUT)
        except asyncio.TimeoutError:
            self.pending.pop(conn, None)
            _closed(writer)
            return
        await entry["done"]

    def _machine(self, request):
        user, roles = self.se.console.identify(request)
        if not user or "machine" not in (roles or []):
            raise web.HTTPForbidden(text='{"error":"Only an HMC (with the API token) gives shared DASD"}',
                                    content_type="application/json")
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        return user

    async def put(self, request):
        user = self._machine(request)
        hmc_id = request.match_info["hmc"]
        if not re.match(r"^[0-9a-f]{8,40}$", hmc_id):
            return web.json_response({"error": "Not an HMC identifier"}, status=400)
        body = await request.json()
        try:
            devs = _devices(body.get("devices") or [], True)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        name = str(body.get("name", ""))[:16]
        if not devs:
            if self.cfg.pop(hmc_id, None) is not None:
                self.se.config.save()
                srv = self.servers.pop(hmc_id, None)
                if srv:
                    srv.close()
                self.se.console.log_event(user, f"The Shared DASD Server of {name or 'an HMC'} gives this CPC no devices")
            return web.json_response({"ok": True})
        c = self.cfg.setdefault(hmc_id, {})
        changed = c.get("devices") != devs
        c.update(name=name, devices=devs, running=bool(body.get("running")))
        self.se.config.save()
        await self._listen(hmc_id)
        if changed:
            self.se.console.log_event(user, f"The Shared DASD Server of {name or 'an HMC'} gives this CPC "
                                            f"{len(devs)} device{'s' if len(devs) != 1 else ''}")
            await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True, "port": c["port"]})

    async def tunnel(self, request):
        self._machine(request)
        conn = request.match_info["conn"]
        entry = self.pending.pop(conn, None)
        if not entry or entry["hmc_id"] != request.query.get("hmc_id"):
            return web.json_response({"error": "No such connection"}, status=404)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 22)
        await ws.prepare(request)
        entry["claimed"].set_result(True)
        reader, writer = entry["reader"], entry["writer"]
        self.tunnels[conn] = {"hmc_id": entry["hmc_id"], "since": time.time()}

        async def up():
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                await ws.send_bytes(data)

        async def down():
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.BINARY:
                    break
                writer.write(msg.data)
                await writer.drain()

        tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            _closed(writer)
            await ws.close()
            self.tunnels.pop(conn, None)
            if not entry["done"].done():
                entry["done"].set_result(True)
        return ws

    def hmc_connected(self) -> bool:
        return any(getattr(ws, "hmcse_user", None) == "HMC:hmc" for ws in self.se.console.hub.clients)

    def problems(self, image: str) -> list:
        """Warnings for an activation: devices whose HMC cannot serve them now."""
        out = []
        for c in self.cfg.values():
            devs = [d["devnum"] for d in c.get("devices", []) if d["partitions"] is None or image in d["partitions"]]
            if devs and not self.usable(c):
                out.append(f"The Shared DASD Server of {c.get('name') or 'the HMC'} is not "
                           f"{'running' if self.hmc_connected() else 'connected'}, so {image} is activated without "
                           f"device{'s' if len(devs) > 1 else ''} {', '.join(devs)}; reactivate it when the server is running")
        return out

    def info(self) -> list:
        return [{"hmc_id": k, "name": c.get("name", ""), "port": c.get("port"), "devices": c.get("devices", []),
                 "running": bool(c.get("running")),
                 "connections": sum(1 for t in self.tunnels.values() if t["hmc_id"] == k)}
                for k, c in sorted(self.cfg.items())]

    async def get(self, request):
        self.se.console.require(request, "shared_io")
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            return web.json_response({"error": "No such CPC on this Support Element"}, status=404)
        return web.json_response(self.info())

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/hmc-shared", self.get)
        r.add_put("/api/cpcs/{cpc}/hmc-shared/{hmc}", self.put)
        r.add_get("/api/cpcs/{cpc}/hmc-shared/tunnel/{conn}", self.tunnel)


# ======================================================================
# HMC side
# ======================================================================

class SharedDasdServer:
    """The HMC's device controller and the volumes it serves."""

    def __init__(self, hmc):
        self.hmc = hmc
        self.dir = os.path.join(os.path.dirname(os.path.abspath(hmc.config.path)), "shared-dasd")
        self.proc = None
        self.started_at = None
        self.running_cfg = None
        self.exposed = []
        self.log = collections.deque(maxlen=300)
        self.conns: dict[str, dict] = {}
        self._stopping = False
        self._lock = asyncio.Lock()
        self._tasks = []
        cfg = self.cfg
        if not cfg.get("hmc_id"):
            cfg["hmc_id"] = uuid.uuid4().hex
            hmc.config.save()

    @property
    def cfg(self) -> dict:
        c = self.hmc.config.data.setdefault("shared_dasd", {})
        c.setdefault("port", DEFAULT_PORT)
        c.setdefault("autostart", True)
        c.setdefault("devices", [])
        return c

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    # ------------------------------------------------------------ volumes

    def volumes(self) -> list:
        out = []
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(self.dir, n)
            if FILE_RE.match(n) and os.path.isfile(p):
                st = os.stat(p)
                out.append({"name": n, "size": st.st_size, "modified": st.st_mtime,
                            "devices": [d["devnum"] for d in self.cfg["devices"] if d["file"] == n]})
        return out

    async def create_volume(self, body) -> str:
        name = str(body.get("name", "")).strip()
        if not FILE_RE.match(name) or "." not in name:
            raise ValueError("A volume file name is letters, digits, dots, dashes and underscores, with an extension (for example vol001.cckd)")
        path = os.path.join(self.dir, name)
        if os.path.exists(path):
            raise ValueError(f"There is already a volume {name}")
        devtype = str(body.get("devtype", "3390"))
        model = str(body.get("model", "3")).upper()
        if model not in DASD_MODELS.get(devtype, []):
            raise ValueError(f"Choose a {devtype} model: {', '.join(DASD_MODELS.get(devtype, []))}")
        volser = str(body.get("volser", "")).strip().upper() or "SHR001"
        if not re.match(r"^[A-Z0-9#@$]{1,6}$", volser):
            raise ValueError("A volume serial is 1-6 letters or digits")
        os.makedirs(self.dir, exist_ok=True)
        args = ["-z" if body.get("compressed", True) else "-lfs"]
        try:
            cmd = [utility("dasdinit"), *args, path, f"{devtype}-{model}", volser]
        except RuntimeError:
            raise ValueError("The Hercules utility dasdinit is not installed on the HMC")
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, cwd=self.dir)
        out, _ = await proc.communicate()
        if proc.returncode != 0 or not os.path.exists(path):
            if os.path.exists(path):
                os.remove(path)
            msgs = [l for l in out.decode(errors="replace").splitlines() if re.search(r"HHC\d{5}[EW]", l)]
            raise ValueError("Could not create the volume: " + (" ".join(msgs[-2:]) or f"exit code {proc.returncode}"))
        return f"{devtype}-{model} volume {volser} ({name})"

    # ---------------------------------------------------------- controller

    async def start(self):
        async with self._lock:
            if self.running:
                return
            cfg = self.cfg
            if not cfg["devices"]:
                raise RuntimeError("The Shared DASD Server has no devices")
            port = cfg["port"]
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind(("127.0.0.1", port))
                except OSError:
                    raise RuntimeError(f"The Shared DASD Server port {port} is in use")
            for d in cfg["devices"]:
                if not os.path.isfile(os.path.join(self.dir, d["file"])):
                    raise RuntimeError(f"Shared device {d['devnum']}: there is no volume {d['file']}")
            from .se_server import free_port
            os.makedirs(self.dir, exist_ok=True)
            work = os.path.join(self.dir, ".controller")
            os.makedirs(work, exist_ok=True)
            cfg_path = os.path.join(work, "hercules.cnf")
            with open(cfg_path, "w") as f:
                f.write(build_config({
                    "archmode": "z/Arch", "mainsize": 2, "numcpu": 0, "maxcpu": 0,
                    "cpumodel": "3906", "cpuserial": "000000", "lparname": "HMCSHRD", "lparnum": "FE",
                    "cnslport": free_port(), "statements": [f"SHRDPORT  {port}"],
                    "devices": [" ".join([d["devnum"], d["type"], os.path.join(self.dir, d["file"])] + d["options"].split())
                                for d in cfg["devices"]],
                }))
            self.log.clear()
            self._stopping = False
            self.proc = await asyncio.create_subprocess_exec(
                HERCULES_BIN, "-f", cfg_path, "EXTERNALGUI", cwd=work,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True)
            self.started_at = time.time()
            self.running_cfg = [dict(d) for d in cfg["devices"]]
            self._tasks = [asyncio.create_task(self._read(self.proc.stdout, True)),
                           asyncio.create_task(self._read(self.proc.stderr, False))]
            asyncio.create_task(self._watch(self.proc))
            addrs = []
            for _ in range(100):
                if not self.running:
                    break
                addrs = listen_addresses(port)
                if addrs:
                    break
                await asyncio.sleep(0.1)
            if not self.running or not addrs:
                tail = [l for l in self.log if re.match(r"HHC\d+[ES]", l)][-3:]
                await self._stop()
                raise RuntimeError(f"The Shared DASD Server did not start on port {port}" + (": " + " ".join(tail) if tail else ""))
            self.exposed = [a for a in addrs if a not in ("127.0.0.1", "::1")]
        n = len(self.running_cfg)
        await self.hmc.console.console_message(
            "HMC0010I", f"Shared DASD Server started: {n} device{'s' if n != 1 else ''}, port {port}")
        if self.exposed:
            await self.hmc.console.console_message(
                "HMC0013W", f"The Shared DASD Server listens on {', '.join(self.exposed)} port {port}, so any host that "
                            "reaches this one can read and write the shared DASD without a password. Build Hercules with "
                            "build-hercules.sh, which patches it to listen on 127.0.0.1 only.")
        await self.hmc.console.hub.publish({"type": "shared_dasd"})
        await self.push()

    async def stop(self):
        async with self._lock:
            await self._stop()

    async def _stop(self):
        if not self.running:
            return
        self._stopping = True
        try:
            self.proc.stdin.write(b"quit\n")
            await self.proc.stdin.drain()
            await asyncio.wait_for(self.proc.wait(), 20)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            self.proc.kill()
            await self.proc.wait()
        await asyncio.sleep(0.3)

    async def _read(self, stream, log: bool):
        while True:
            line = await stream.readline()
            if not line:
                return
            if log:
                text = line.decode(errors="replace").rstrip()
                if text:
                    self.log.append(text)

    async def _watch(self, proc):
        rc = await proc.wait()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await asyncio.sleep(0.2)
        for t in self._tasks:
            t.cancel()
        if proc is not self.proc:
            return
        self.started_at = None
        self.running_cfg = None
        if self._stopping:
            await self.hmc.console.console_message("HMC0011I", "Shared DASD Server ended")
        else:
            await self.hmc.console.console_message(
                "HMC0012E", f"The Shared DASD Server ended unexpectedly (rc={rc}); partitions using its devices "
                            "cannot reach them until it is restarted")
        await self.hmc.console.hub.publish({"type": "shared_dasd"})
        await self.push()

    # ----------------------------------------------------- SE configuration

    def for_cpc(self, cpc_name: str) -> list:
        """The devices a CPC's partitions may use, as the SE is given them."""
        out = []
        for d in self.cfg["devices"]:
            if d["partitions"] is None:
                cands = None
            else:
                cands = [p.split(".", 1)[1] for p in d["partitions"] if p.split(".", 1)[0] == cpc_name.upper()]
                if not cands:
                    continue
            out.append({"devnum": d["devnum"], "type": d["type"], "options": d["options"], "partitions": cands})
        return out

    async def push(self, link=None):
        """Give each SE (or one) the devices its CPCs' partitions may use."""
        results = {}
        for lk in ([link] if link else list(self.hmc.links.values())):
            if not lk.reachable or lk.kind != "hercules":    # a Ferrite SE has no such function
                continue
            for cpc in lk.cpcs:
                body = {"name": self.hmc.config.data.get("console_name", "HMC"), "devices": self.for_cpc(cpc["name"]),
                        "running": self.running}
                try:
                    status, data = await lk.request("PUT", f"/api/cpcs/{cpc['name']}/hmc-shared/{self.cfg['hmc_id']}", json=body)
                    results[cpc["name"]] = "" if status == 200 else data.get("error", f"HTTP {status}")
                except Exception as e:
                    results[cpc["name"]] = str(e) or type(e).__name__
        return results

    async def withdraw(self, link):
        """An SE's definition is removed: give its CPCs no more devices."""
        for cpc in link.cpcs if link.reachable and link.kind == "hercules" else []:
            try:
                await link.request("PUT", f"/api/cpcs/{cpc['name']}/hmc-shared/{self.cfg['hmc_id']}", json={"devices": []})
            except Exception:
                pass

    # -------------------------------------------------------------- tunnel

    async def tunnel(self, link, event: dict):
        if event.get("hmc_id") != self.cfg["hmc_id"] or not self.running:
            return
        conn = str(event.get("conn", ""))
        if not re.match(r"^[0-9a-f]{8,64}$", conn):
            return
        url = re.sub(r"^http", "ws", link.base) + f"/api/cpcs/{event.get('cpc')}/hmc-shared/tunnel/{conn}"
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", self.cfg["port"])
        except OSError:
            return
        rec = {"cpc": event.get("cpc"), "se": link.d["name"], "since": time.time(), "to_cpc": 0, "from_cpc": 0}
        try:
            async with self.hmc.http.ws_connect(url, headers=link.headers(), params={"hmc_id": self.cfg["hmc_id"]},
                                                heartbeat=30, max_msg_size=1 << 22) as ws:
                self.conns[conn] = rec

                async def to_cpc():
                    while True:
                        data = await reader.read(65536)
                        if not data:
                            break
                        rec["to_cpc"] += len(data)
                        await ws.send_bytes(data)

                async def from_cpc():
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.BINARY:
                            break
                        rec["from_cpc"] += len(msg.data)
                        writer.write(msg.data)
                        await writer.drain()

                tasks = [asyncio.create_task(to_cpc()), asyncio.create_task(from_cpc())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in tasks:
                        t.cancel()
        except Exception:
            pass
        finally:
            _closed(writer)
            self.conns.pop(conn, None)

    # ----------------------------------------------------------------- API

    def status(self) -> dict:
        cfg = self.cfg
        cpcs = {c["name"]: c for c in self.hmc.cpc_list()}
        devs = []
        for d in cfg["devices"]:
            if d["partitions"] is None:
                cands = [f"{c}.{i['name']}" for c, cc in cpcs.items() for i in cc.get("images", [])]
            else:
                cands = d["partitions"]
            using = []
            for p in cands:
                c, _, i = p.partition(".")
                img = next((x for x in cpcs.get(c, {}).get("images", []) if x["name"] == i), None)
                if img and img.get("state") not in (None, "not_activated"):
                    using.append(p)
            devs.append(dict(d, using=using))
        conns = collections.Counter(c["cpc"] for c in self.conns.values())
        return {"running": self.running, "started": self.started_at, "port": cfg["port"], "autostart": cfg["autostart"],
                "pending": bool(self.running and self.running_cfg != cfg["devices"]),
                "exposed": self.exposed if self.running else [], "devices": devs, "volumes": self.volumes(),
                "connections": [{"cpc": c, "count": n} for c, n in sorted(conns.items())],
                "cpcs": [{"name": n, "images": [i["name"] for i in c.get("images", [])],
                          "reachable": c["se"]["reachable"]} for n, c in sorted(cpcs.items())
                         if c["se"].get("kind", "hercules") == "hercules"],      # not a Ferrite CPC
                "folder": self.dir, "log": list(self.log)[-100:]}

    def routes(self, r):
        r.add_get("/api/shared-dasd", self.get)
        r.add_put("/api/shared-dasd", self.put)
        r.add_post("/api/shared-dasd/volumes", self.post_volume)
        r.add_delete("/api/shared-dasd/volumes/{name}", self.delete_volume)
        r.add_post("/api/shared-dasd/{action:start|stop}", self.action)

    async def get(self, request):
        self.hmc.console.require(request, "shared_dasd")
        return web.json_response(self.status())

    async def put(self, request):
        user, _ = self.hmc.console.require(request, "shared_dasd_change")
        body = await request.json()
        cfg = self.cfg
        try:
            devs = _devices(body.get("devices", cfg["devices"]), False)
            port = int(body.get("port", cfg["port"]))
            if not 1024 <= port <= 65535:
                raise ValueError("The Shared DASD Server port is 1024-65535")
        except (TypeError, ValueError) as e:
            return web.json_response({"error": str(e) if isinstance(e, ValueError) and str(e) else "The port is a number"}, status=400)
        if self.running and port != cfg["port"]:
            return web.json_response({"error": "Stop the Shared DASD Server to change its port"}, status=409)
        cfg.update(devices=devs, port=port, autostart=bool(body.get("autostart", cfg["autostart"])))
        self.hmc.config.save()
        self.hmc.console.log_event(user, f"Changed the Shared DASD Server ({len(devs)} devices)")
        problems = {k: v for k, v in (await self.push()).items() if v}
        await self.hmc.console.hub.publish({"type": "shared_dasd"})
        return web.json_response(dict(self.status(), problems=problems))

    async def action(self, request):
        user, _ = self.hmc.console.require(request, "shared_dasd_change")
        what = request.match_info["action"]
        try:
            if what == "start":
                await self.start()
            else:
                await self.stop()
        except RuntimeError as e:
            return web.json_response({"error": str(e)}, status=409)
        self.hmc.console.log_event(user, f"Shared DASD Server: {what}")
        return web.json_response(self.status())

    async def post_volume(self, request):
        user, _ = self.hmc.console.require(request, "shared_dasd_change")
        try:
            label = await self.create_volume(await request.json())
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        self.hmc.console.log_event(user, f"Created the shared {label}")
        await self.hmc.console.hub.publish({"type": "shared_dasd"})
        return web.json_response(self.status())

    async def delete_volume(self, request):
        user, _ = self.hmc.console.require(request, "shared_dasd_change")
        name = request.match_info["name"]
        path = os.path.join(self.dir, name)
        if not FILE_RE.match(name) or not os.path.isfile(path):
            return web.json_response({"error": f"There is no volume {name}"}, status=404)
        used = [d["devnum"] for d in self.cfg["devices"] if d["file"] == name]
        if used:
            return web.json_response({"error": f"{name} is device {', '.join(used)}; remove the device first"}, status=409)
        os.remove(path)
        self.hmc.console.log_event(user, f"Deleted the shared volume {name}")
        await self.hmc.console.hub.publish({"type": "shared_dasd"})
        return web.json_response(self.status())
