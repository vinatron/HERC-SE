"""The Support Element's side of a storage system attachment (Hercules
extension): the Storage Systems task. The storage console is a DS8884, an
ESS 2105 or a RAMAC 2 Array (its model); the SE treats them alike.

A storage system is defined on the SE with a name (DS01), the storage
console's address, a host connection's attachment key, and the FICON
CHPIDs cabled to it.  For each, the SE

  * keeps an event stream open to the storage console
    (/api/attach/events): the volumes the host connection may use, again
    each time they change;
  * listens on a loopback port of its own: Hercules partitions are given
    client statements for that port (devnum 3390 127.0.0.1:port:LLVV), and
    each connection Hercules makes is carried to the storage console in a
    tunnel (/api/attach/tunnel), which passes it to the LCU's device server.

Partitions are given storage system volumes in two ways:

  IOCP Mode   a DASD device on a CNTLUNIT UNIT=2107 control unit, reached
              over a CHPID the storage system is cabled to (or any CHPID when
              none are listed), is volume CUADD + UNITADD: CNTLUNIT CUADD=80
              with IODEVICE UNITADD=05 is volume 8005.  No device map entry
              is needed.
  any mode    a device whose file (in an image profile, or the device map)
              is ds8k:NAME/LLVV, for example  0A80 3390 ds8k:DS01/8005.
              FB volumes are 9336 devices: 0B00 9336 ds8k:DS01/1000.

A device whose volume does not exist (yet), or whose storage system cannot
be reached when the partition is activated, is left out, with a warning.
"""

import asyncio
import re
import secrets
import time

import aiohttp
from aiohttp import web

from .. import tls

STORAGE_CUS = {"2107", "2105", "1750"}          # DS8000, ESS, DS6000 control unit types
# control unit types that are a storage system's only when it says so (a
# RAMAC 2 Array's 3990 LCUs and 6310 for its 9336 volumes); other devices on
# them are ordinary DASD
OLD_CUS = {"3990", "3880", "6310"}
NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,7}$")
FILE_RE = re.compile(r"^ds8k:([A-Za-z0-9][A-Za-z0-9_-]{0,7})/([0-9A-Fa-f]{4})$")
CKD_TYPES = {"3390", "3380"}


def _closed(w):
    try:
        w.close()
    except Exception:       # noqa: BLE001
        pass


class StorageSystems:
    def __init__(self, se):
        self.se = se
        self.state: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.servers: dict[str, asyncio.AbstractServer] = {}
        self.http = None
        self.listeners = []         # fn(name, old_volumes, new_volumes): dynamic I/O

    @property
    def cfg(self) -> dict:
        return self.se.config.data.setdefault("storage_systems", {})

    # ------------------------------------------------------------ lifecycle

    async def start(self):
        self.http = aiohttp.ClientSession()
        for name in list(self.cfg):
            await self._start_one(name)

    async def stop(self):
        for t in self.tasks.values():
            t.cancel()
        for s in self.servers.values():
            s.close()
        self.tasks.clear()
        self.servers.clear()
        if self.http:
            await self.http.close()

    async def _start_one(self, name: str):
        st = self.state.setdefault(name, {"connected": False, "info": None, "error": "", "tunnels": 0, "since": None})
        await self._listen(name)
        old = self.tasks.pop(name, None)
        if old:
            old.cancel()
        self.tasks[name] = asyncio.create_task(self._run(name))
        return st

    async def reload(self):
        """After the definitions were replaced (Restore Critical Data): the
        connections follow them."""
        for name in list(self.tasks):
            if name not in self.cfg:
                await self._stop_one(name)
        for name in list(self.cfg):
            await self._start_one(name)
        await self.se._emit({"type": "storage_systems"})

    async def _stop_one(self, name: str):
        t = self.tasks.pop(name, None)
        if t:
            t.cancel()
        s = self.servers.pop(name, None)
        if s:
            s.close()
        self.state.pop(name, None)

    def _headers(self, c: dict) -> dict:
        return {"Authorization": f"Bearer {c['key']}", "X-CPC": self.se.cpc.get("name", "")}

    @staticmethod
    def _ws(url: str) -> str:
        return re.sub(r"^http", "ws", url.rstrip("/"))

    async def _run(self, name: str):
        """Keep the event stream to the storage console open."""
        delay = 2
        while name in self.cfg:
            c = self.cfg[name]
            st = self.state[name]
            try:
                async with self.http.ws_connect(self._ws(c["url"]) + "/api/attach/events", headers=self._headers(c),
                                                heartbeat=30, ssl=tls.client_ssl(c)) as ws:
                    delay = 2
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            break
                        data = msg.json()
                        if data.get("type") != "volumes":
                            continue
                        old = (st["info"] or {}).get("volumes", [])
                        first = not st["connected"]
                        st.update(connected=True, info=data, error="", since=st["since"] or time.time())
                        cus = sorted(set(data.get("cu_types") or []) | set(data.get("fb_cu_types") or []))
                        if c.get("cu_types") != cus:
                            c["cu_types"] = cus             # known while the console cannot be reached
                            self.se.config.save()
                        if first:
                            self.se.console.log_event("SE", f"Storage system {name} ({data.get('image_id')}) attached: "
                                                            f"{len(data.get('volumes', []))} volumes")
                        await self._changed(name, old, data.get("volumes", []))
                    if ws.close_code == 4401:
                        st["error"] = "The storage system removed this host connection"
            except asyncio.CancelledError:
                raise
            except aiohttp.WSServerHandshakeError as e:
                st["error"] = ("The storage system refused the attachment key" if e.status == 401
                               else f"HTTP {e.status}")
            except Exception as e:      # noqa: BLE001 - not reachable: try again
                st["error"] = str(e) or type(e).__name__
            if st["connected"]:
                self.se.console.log_event("SE", f"Storage system {name} is not reachable: {st['error'] or 'connection closed'}")
            st.update(connected=False, since=None)
            await self.se._emit({"type": "storage_systems"})
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def _changed(self, name: str, old: list, new: list):
        await self.se._emit({"type": "storage_systems"})
        for fn in list(self.listeners):
            try:
                await fn(name, old, new)
            except Exception:       # noqa: BLE001 - dynamic I/O must not stop the stream
                pass

    # ---------------------------------------------------------------- tunnel

    async def _listen(self, name: str):
        if name in self.servers:
            return
        c = self.cfg[name]

        async def accept(reader, writer):
            await self._tunnel(name, reader, writer)

        srv = None
        for port in ([c["port"]] if c.get("port") else []) + [0]:
            try:
                srv = await asyncio.start_server(accept, "127.0.0.1", port)
                break
            except OSError:
                continue
        c["port"] = srv.sockets[0].getsockname()[1]
        self.se.config.save()
        self.servers[name] = srv

    async def _tunnel(self, name, reader, writer):
        c = self.cfg.get(name)
        st = self.state.get(name)
        if not c or not st:
            _closed(writer)
            return
        st["tunnels"] += 1
        try:
            async with self.http.ws_connect(self._ws(c["url"]) + "/api/attach/tunnel", headers=self._headers(c),
                                            heartbeat=30, max_msg_size=1 << 22, ssl=tls.client_ssl(c)) as ws:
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
        except Exception:       # noqa: BLE001 - Hercules' client tries again
            pass
        finally:
            st["tunnels"] -= 1
            _closed(writer)

    # ------------------------------------------------------- device statements

    def label(self, options: str) -> str:
        """ds8k:NAME/LLVV for a client statement's 127.0.0.1:port:LLVV."""
        m = re.match(r"^127\.0\.0\.1:(\d+):([0-9A-Fa-f]{4})$", (options or "").split(" ")[0])
        if not m:
            return ""
        name = next((n for n, c in self.cfg.items() if str(c.get("port")) == m.group(1)), None)
        return f"ds8k:{name}/{m.group(2).upper()}" if name else ""

    def volume(self, name: str, vid: str):
        st = self.state.get(name)
        if not st or not st["info"]:
            return None
        return next((v for v in st["info"].get("volumes", []) if v["id"] == vid), None)

    def client(self, name: str, devnum: str, devtype: str, vid: str):
        """(statement, problem) for a device that is a storage system volume."""
        c = self.cfg.get(name)
        if not c:
            return None, f"Device {devnum}: there is no storage system {name} (Storage Systems task)"
        st = self.state.get(name, {})
        if not st.get("connected"):
            return None, (f"Device {devnum}: storage system {name} is not reachable"
                          + (f" ({st['error']})" if st.get("error") else "") + "; the device is not defined")
        v = self.volume(name, vid)
        if not v:
            return None, (f"Device {devnum}: storage system {name} has no volume {vid} this CPC may use; "
                          "the device is not defined")
        want_ckd = devtype in CKD_TYPES
        if want_ckd != (v["kind"] == "ckd") or (want_ckd and v["devtype"] != devtype):
            return None, (f"Device {devnum}: volume {vid} of {name} is a {v['devtype']} "
                          f"{'CKD' if v['kind'] == 'ckd' else 'FB'} volume, not a {devtype}; the device is not defined")
        if not v.get("online"):
            return None, f"Device {devnum}: volume {vid} of {name} is not online; the device is not defined"
        cu = f" cu={v['cu']}" if v.get("cu") and want_ckd else ""
        return f"{devnum} {devtype} 127.0.0.1:{c['port']}:{vid}{cu}", None

    def resolve_lines(self, lines: list) -> tuple[list, list, set]:
        """Replace profile / device map statements whose file is
        ds8k:NAME/LLVV: (lines, problems, device numbers of storage volumes)."""
        out, problems, devs = [], [], set()
        for line in lines:
            parts = line.split()
            m = FILE_RE.match(parts[2]) if len(parts) >= 3 else None
            if not m:
                out.append(line)
                continue
            devnum = parts[0].upper()
            stmt, problem = self.client(m.group(1).upper(), devnum, parts[1].upper(), m.group(2).upper())
            devs.add(devnum.split(".")[0].zfill(4))
            if problem:
                problems.append(problem)
            if stmt:
                out.append(stmt)
        return out, problems, devs

    def for_chpid(self, chpid: str):
        """The storage system cabled to a CHPID: one that lists it, else the
        only one that lists no CHPIDs."""
        chpid = chpid.upper()
        listed = [n for n, c in sorted(self.cfg.items()) if chpid in c.get("chpids", [])]
        if listed:
            return listed[0]
        anyc = [n for n, c in sorted(self.cfg.items()) if not c.get("chpids")]
        return anyc[0] if len(anyc) == 1 else None

    def iocp_resolver(self, cfg: dict, image: str):
        """For iocp.partition_devices: a DASD device on a storage control unit."""
        def resolve(d, devtype):
            cu = cfg["cus"].get(d["cus"][0], {})
            unit = cu.get("unit")
            if unit not in STORAGE_CUS and unit not in OLD_CUS:
                return None
            name = None
            for key in cu["paths"]:
                name = self.for_chpid(key.split(".")[-1])
                if name:
                    break
            if unit in OLD_CUS and (not name or unit not in self.cfg[name].get("cu_types", [])):
                return None         # an ordinary 3990 / 6310 device (device map)
            if not name:
                return None, (f"Device {d['devnum']}: control unit {d['cus'][0]} (UNIT={cu.get('unit')}) is not on a "
                              f"CHPID of a storage system (Storage Systems task); the device is not defined")
            known = self.cfg[name].get("cu_types")
            if known and unit not in known:
                return None, (f"Device {d['devnum']}: control unit {d['cus'][0]} is UNIT={unit}, but storage system "
                              f"{name} is reached as UNIT={'/'.join(known)}; the device is not defined")
            vid = (cu.get("cuadd") or "00") + d["unitadd"]
            return self.client(name, d["devnum"], devtype, vid)
        return resolve

    # ------------------------------------------------------------------ API

    def info(self) -> list:
        out = []
        for name, c in sorted(self.cfg.items()):
            st = self.state.get(name, {})
            i = st.get("info") or {}
            out.append({"name": name, "url": c["url"], "fingerprint": c.get("fingerprint", ""), "chpids": c.get("chpids", []), "port": c.get("port"),
                        "connected": bool(st.get("connected")), "error": st.get("error", ""),
                        "since": st.get("since"), "tunnels": st.get("tunnels", 0),
                        "image_id": i.get("image_id"), "system_name": i.get("name"), "host": i.get("host"),
                        "model": i.get("model") or ("ds8884" if i else None), "label": i.get("label") or (
                            "DS8884" if i else None), "mtm": i.get("mtm"),
                        "cu_types": c.get("cu_types") or (["2107"] if i else []),
                        "lcus": i.get("lcus", []), "volumes": i.get("volumes", []), "aliases": i.get("aliases", []),
                        "key_set": bool(c.get("key"))})
        return out

    def _check(self, request, task):
        user, _ = self.se.console.require(request, task)
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        return user

    async def get(self, request):
        self._check(request, "storage_systems")
        return web.json_response(self.info())

    async def put(self, request):
        user = self._check(request, "storage_systems_change")
        name = request.match_info["name"].upper()
        if not NAME_RE.match(name):
            return web.json_response({"error": "A storage system's name is 1-8 letters, digits, - and _"}, status=400)
        body = await request.json()
        old = self.cfg.get(name, {})
        url = str(body.get("url") or old.get("url") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^\s/]+(:\d+)?$", url):
            return web.json_response({"error": "Give the storage console's address as http://host:port "
                                               "or https://host:port"}, status=400)
        key = str(body.get("key") or "").strip() or old.get("key", "")
        if not key:
            return web.json_response({"error": "Give the host connection's attachment key"}, status=400)
        chpids = []
        for ch in str(body.get("chpids", "")).replace(",", " ").split() if isinstance(body.get("chpids"), str) \
                else body.get("chpids") or []:
            ch = str(ch).strip().upper()
            if not re.match(r"^[0-9A-F]{1,2}$", ch):
                return web.json_response({"error": f"{ch} is not a CHPID (two hexadecimal digits)"}, status=400)
            chpids.append(ch.zfill(2))
        # check the address and key before saving them; an https:// console's
        # certificate is pinned: given, kept, or seen now
        try:
            fp = await tls.pin(url, str(body.get("fingerprint") or ""), old)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except (OSError, asyncio.TimeoutError) as e:
            return web.json_response({"error": f"Could not reach the storage console at {url}: {e or type(e).__name__}"},
                                     status=400)
        try:
            async with self.http.get(url + "/api/attach/info", headers={"Authorization": f"Bearer {key}"},
                                     ssl=tls.client_ssl({"url": url, "fingerprint": fp}),
                                     timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 401:
                    return web.json_response({"error": "The storage system refused the attachment key"}, status=400)
                if r.status != 200:
                    return web.json_response({"error": f"The storage console answered HTTP {r.status}"}, status=400)
                info = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            return web.json_response({"error": f"Could not reach the storage console at {url}: {e or type(e).__name__}"},
                                     status=400)
        for other, c in self.cfg.items():
            if other != name and set(chpids) & set(c.get("chpids", [])):
                return web.json_response({"error": f"CHPID {sorted(set(chpids) & set(c.get('chpids', [])))[0]} is "
                                                   f"already cabled to storage system {other}"}, status=400)
        self.cfg[name] = {"url": url, "key": key, "chpids": sorted(set(chpids)), "port": old.get("port"),
                          **({"fingerprint": fp} if fp else {})}
        self.se.config.save()
        await self._start_one(name)
        self.se.console.log_event(user, f"{'Changed' if old else 'Defined'} storage system {name} "
                                        f"({info.get('image_id')}, {url})")
        await self.se._emit({"type": "storage_systems"})
        return web.json_response({"ok": True, "image_id": info.get("image_id"), "volumes": len(info.get("volumes", [])),
                                  **({"fingerprint": fp} if fp else {})})

    async def delete(self, request):
        user = self._check(request, "storage_systems_change")
        name = request.match_info["name"].upper()
        if name not in self.cfg:
            return web.json_response({"error": f"There is no storage system {name}"}, status=404)
        del self.cfg[name]
        self.se.config.save()
        await self._stop_one(name)
        self.se.console.log_event(user, f"Removed storage system {name}; active partitions keep their devices "
                                        "until they are deactivated")
        await self.se._emit({"type": "storage_systems"})
        return web.json_response({"ok": True})

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/storage-systems", self.get)
        r.add_put("/api/cpcs/{cpc}/storage-systems/{name}", self.put)
        r.add_delete("/api/cpcs/{cpc}/storage-systems/{name}", self.delete)
