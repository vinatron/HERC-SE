"""The DS8884 storage console: the Storage Management GUI (web/ds), the
DSCLI (embedded in the GUI, and for the dscli program), the device servers
of the LCUs, and the attachments of the Support Elements.

    python3 -m hmcse.storage.server [--port 9970] [--config ...] [--data ...]

Users log on with the DS8000's user IDs; the factory user admin (password
admin) must choose a new password at the first logon, which also needs the
setup key printed where the console was started (so whoever reaches the port
first cannot claim the storage system).

Attachments: a Support Element is given a host connection's attachment key
and the console's address (its Storage Systems task).  With the key it reads
what the host may use (GET /api/attach/info), keeps an event stream open
(/api/attach/events: the volumes again whenever they change), and opens a
tunnel for each device Hercules connects to (/api/attach/tunnel).  The
console reads the Hercules shared device protocol on the tunnel: the first
request names the volume, which decides the LCU's device server; every
request must be for that volume, and the volume must be one the host
connection may use, or the tunnel is closed.
"""

import argparse
import asyncio
import hmac
import json
import os
import re
import secrets
import struct
import sys
import time

import aiohttp
from aiohttp import web

from .. import backup, common
from ..hercules import end_orphans
from ..common import BrowserWebSocket, ConfigFile, Hub
from . import dscli
from .devices import SHRD_READ, SHRD_START, SHRD_WRITE, DeviceServers
from .flash import FlashCopy
from .gmir import GlobalMirror
from .pprc import RemoteMirror
from .model import GROUP_NAMES, IOPORTS, MAINFRAME, MODELS, PROFILES, VOLGRP_TYPES, DSError, Storage

CS_COMMANDS = {"mkflash", "rmflash", "resyncflash", "reverseflash", "mkpprcpath", "rmpprcpath", "mkpprc",
               "pausepprc", "resumepprc", "rmpprc", "failoverpprc", "unfreezeflash", "mksession", "chsession",
               "rmsession", "mkgmir", "pausegmir", "resumegmir", "rmgmir", "freezepprc", "unfreezepprc", "failbackpprc"}

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "web")
SESSION_IDLE = 30 * 60
TUNNEL_HDR = struct.Struct(">BBHHH")


class StorageConsole:
    def __init__(self, config_path: str, data_dir: str, model: str | None = None):
        self.config = ConfigFile(config_path, {})
        os.makedirs(data_dir, exist_ok=True)
        self.storage = Storage(self.config, data_dir, model)
        self.devices = DeviceServers(self.storage)
        FlashCopy(self.storage, self.devices)          # copy services (storage.copy)
        RemoteMirror(self.storage, self.devices)       # remote mirror and copy (storage.pprc)
        GlobalMirror(self.storage, self.devices)       # Global Mirror (storage.gmir)
        self.hub = Hub()
        self.sessions: dict[str, dict] = {}
        self.attach_streams: dict[str, set] = {}        # host connection ID -> websockets
        self.storage.listeners.append(self._changed)

    @property
    def d(self) -> dict:
        return self.storage.d

    # -------------------------------------------------------------- sessions

    def _session(self, request):
        auth = request.headers.get("Authorization", "")
        sid = auth[7:].strip() if auth.startswith("Bearer ") else request.cookies.get("dssession", "")
        s = self.sessions.get(sid or "")
        if not s:
            return None
        idle = self.d.get("logout_minutes", 30) * 60
        if time.time() - s["last"] > idle:
            self.sessions.pop(sid, None)
            return None
        u = self.d["users"].get(s["user"])
        if not u or u["state"] == "locked":
            self.sessions.pop(sid, None)
            return None
        s["last"] = time.time()
        s["groups"] = u["groups"]
        s["dscli"].groups = u["groups"]
        return s

    def require(self, request, groups=None, allow_must_change=False):
        s = self._session(request)
        if not s:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Not logged on"}), content_type="application/json")
        if s["must_change"] and not allow_must_change:
            raise web.HTTPForbidden(text=json.dumps({"error": "Change your password first", "must_change": True}),
                                    content_type="application/json")
        if groups and not set(s["groups"]) & set(groups):
            raise web.HTTPForbidden(text=json.dumps({"error": "Your role does not allow this"}),
                                    content_type="application/json")
        return s

    async def login(self, request):
        body = await request.json()
        user, pw = str(body.get("user", "")).strip(), str(body.get("password", ""))
        u, err = self.storage.login(user, pw)
        if not u:
            self.storage.event("warning", f"Failed login for {user[:16]} from {request.remote}")
            self.storage.save()
            await asyncio.sleep(1)
            return web.json_response({"error": err}, status=401)
        if "no_access" in u["groups"] and len(u["groups"]) == 1:
            return web.json_response({"error": "CMUN00018E Your user ID has no access."}, status=403)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"user": user, "groups": u["groups"], "last": time.time(),
                              "must_change": bool(u.get("must_change")),
                              "client": str(body.get("client", "gui"))[:8],
                              "dscli": dscli.Session(user, u["groups"], self.storage)}
        self.storage.event("info", f"User {user} logged in ({'DSCLI' if body.get('client') == 'dscli' else 'GUI'}) "
                                   f"from {request.remote}", user)
        self.storage.save()
        resp = web.json_response({"ok": True, "token": sid, "must_change": bool(u.get("must_change")),
                                  "needs_setup_key": self._factory_admin(user),
                                  "user": user, "groups": u["groups"]})
        resp.set_cookie("dssession", sid, httponly=True, samesite="Strict")
        return resp

    def _factory_admin(self, user: str) -> bool:
        return user == "admin" and not self.d.get("admin_changed")

    async def password(self, request):
        s = self.require(request, allow_must_change=True)
        body = await request.json()
        if self._factory_admin(s["user"]):
            common.check_setup_key(body)
        try:
            self.storage.chpass_self(s["user"], str(body.get("old", "")), str(body.get("new", "")))
        except DSError as e:
            return web.json_response({"error": f"{e.code} {e.text}"}, status=400)
        if s["user"] == "admin":
            self.d["admin_changed"] = True
        s["must_change"] = False
        self.storage.event("info", f"User {s['user']} changed the password", s["user"])
        self.storage.save()
        return web.json_response({"ok": True})

    async def logout(self, request):
        s = self._session(request)
        if s:
            for k, v in list(self.sessions.items()):
                if v is s:
                    del self.sessions[k]
        resp = web.json_response({"ok": True})
        resp.del_cookie("dssession")
        return resp

    async def info(self, request):
        """What the logon page shows, before logging on."""
        s = self._session(request)
        return web.json_response({"name": self.d["name"], "image_id": self.storage.image_id, "mtm": self.storage.m["mtm"],
                                  "model": self.storage.model, "label": self.storage.m["label"],
                                  "login_message": self.d.get("login_message", ""),
                                  "setup_key_needed": not self.d.get("admin_changed"),
                                  "session": {"user": s["user"], "groups": s["groups"], "must_change": s["must_change"]}
                                  if s else None})

    # ----------------------------------------------------------------- DSCLI

    async def run_dscli(self, request):
        s = self.require(request)
        body = await request.json()
        line = str(body.get("command", ""))[:4000]
        # in the event loop: the model tells the device servers and the
        # attachments about each change as it is made
        text, rc, confirm = await dscli.run_async(self.storage, s["dscli"], line, bool(body.get("confirmed")))
        return web.json_response({"output": text, "rc": rc, "confirm": confirm})

    # ----------------------------------------------------------------- state

    async def state(self, request):
        s = self.require(request)
        st = self.storage
        d = self.d
        admin = bool(set(s["groups"]) & {"admin", "secadmin", "monitor"})
        vols = [st.vol_row(v) for _, v in sorted(d["volumes"].items())]
        hosts = []
        for hid, h in sorted(d["hosts"].items(), key=lambda x: int(x[0])):
            hosts.append({"id": hid, "name": h["name"], "wwpn": h["wwpn"], "profile": h["profile"],
                          "hosttype": PROFILES[h["profile"]], "volgrp": h.get("volgrp"), "ioports": h["ioports"],
                          "host": h.get("host"), "volumes": len(st.host_volumes(hid)),
                          "attached": len(self.attach_streams.get(hid, ())),
                          "tunnels": sum(1 for c in self.devices.connections.values() if c["host"] == hid)})
        return web.json_response({
            "system": {"name": d["name"], "desc": d["desc"], "image_id": st.image_id, "serial": d["serial"],
                       "mtm": st.m["mtm"], "model": st.model, "label": st.m["label"], "product": st.m["product"],
                       "rules": {k: st.m[k] for k in ("lcu_types", "max_lcu", "ckd_types", "max_cyl", "fb",
                                                      "fb_max_blocks", "copy", "raid", "era")},
                       "wwnn": d["wwnn"], "signature": d["signature"], "lmc": dscli.LMC,
                       "bundle": dscli.BUNDLE, "dscli": dscli.VERSION, "licensed": d["licensed"],
                       "installed": d.get("installed"), "login_message": d.get("login_message", ""),
                       "logout_minutes": d.get("logout_minutes", 30), "setup_done": d.get("setup_done", False)},
            "summary": st.summary(),
            "arraysites": st.arraysite_rows(),
            "arrays": [{"id": k, "site": a["site"], "raid": st.raid_label(a), "rank": next(
                (r for r, x in d["ranks"].items() if x["array"] == k), None)} for k, a in sorted(
                d["arrays"].items(), key=lambda x: int(x[0][1:]))],
            "ranks": [{"id": k, "array": r["array"], "stgtype": r["stgtype"], "pool": r["pool"],
                       "extents": st.rank_extents(r)} for k, r in sorted(d["ranks"].items(), key=lambda x: int(x[0][1:]))],
            "pools": [st.pool_row(p) for p in sorted(d["pools"], key=lambda k: int(k[1:]))],
            "lcus": st.lss_rows("ckd"), "lss_fb": st.lss_rows("fb"),
            "volumes": vols,
            "volgrps": [{"id": g, "name": v["name"], "type": v["type"],
                         "type_name": VOLGRP_TYPES.get(v["type"], "FICON/ESCON All"), "vols": st.volgrp_vols(g)}
                        for g, v in sorted(d["volgrps"].items(), key=lambda x: int(x[0][1:]))],
            "hosts": hosts, "profiles": st.profiles(),
            "ioports": [{"id": p, "wwpn": st.wwpn(p), **d["ioports"][p]} for p in IOPORTS],
            "users": [{"name": n, "groups": u["groups"], "state": u["state"], "last_login": u.get("last_login")}
                      for n, u in sorted(d["users"].items())] if admin else [],
            "roles": [{"id": g, "name": n} for g, n in GROUP_NAMES.items()],
            "pprc": [dict(r, id=k, source=k.split(":")[0], target=k.split(":")[1]) for k, r in sorted(d.get("pprc", {}).items())],
            "pprc_secondary": [dict(r, id=k) for k, r in sorted(d.get("pprc_secondary", {}).items())],
            "pprc_paths": [{k: v for k, v in dict(r, id=k2).items() if k != "key"} for k2, r in sorted(d.get("pprc_paths", {}).items())],
            "flash": [dict(r, id=k, source=k.split(":")[0], target=k.split(":")[1])
                      for k, r in sorted(d.get("flash", {}).items())],
            "events": d.get("events", [])[-200:],
            "servers": self.devices.status(),
            "performance": list(self.devices.samples),
            "me": {"user": s["user"], "groups": s["groups"]},
        })

    async def host_key(self, request):
        self.require(request, {"admin", "op_storage", "op_volume"})
        h = self.d["hosts"].get(request.match_info["id"])
        if not h:
            return web.json_response({"error": "No such host connection"}, status=404)
        return web.json_response({"key": h["key"]})

    # ------------------------------------------- copy services tasks (ESS)
    #
    # The ESS Copy Services panels save what they would do as a named task;
    # the ESS Copy Services CLI (rsExecuteTask.sh) runs saved tasks.  A task
    # is DSCLI copy services command lines, or a group of other tasks.

    def _cs_tasks(self) -> dict:
        return self.d.setdefault("cs_tasks", {})

    def _task_lines(self, name: str, seen=()) -> list:
        t = self._cs_tasks().get(name)
        if not t:
            raise web.HTTPNotFound(text=json.dumps({"error": f"There is no task {name}"}), content_type="application/json")
        if t.get("group"):
            out = []
            for sub in t["group"]:
                if sub in seen:
                    continue
                out += self._task_lines(sub, seen + (name,))
            return out
        return list(t["commands"])

    async def cs_tasks(self, request):
        self.require(request)
        return web.json_response([{"name": k, "desc": t.get("desc", ""), "group": t.get("group"),
                                   "commands": [dscli.redacted(c) for c in t.get("commands", [])],
                                   "created": t.get("created"), "last_run": t.get("last_run"),
                                   "last_rc": t.get("last_rc")} for k, t in sorted(self._cs_tasks().items())])

    async def cs_task_put(self, request):
        s = self.require(request, {"admin", "op_copy_services"})
        name = request.match_info["name"]
        if not re.match(r"^[A-Za-z0-9_.#@$-]{1,16}$", name):
            return web.json_response({"error": "A task name is 1-16 letters, digits and _ . - # @ $"}, status=400)
        body = await request.json()
        group = body.get("group")
        if group:
            if not isinstance(group, list) or not all(g in self._cs_tasks() and g != name for g in group):
                return web.json_response({"error": "A group task holds other saved tasks"}, status=400)
            rec = {"group": [str(g) for g in group]}
        else:
            cmds = [str(c).strip() for c in body.get("commands") or [] if str(c).strip()]
            if not cmds:
                return web.json_response({"error": "A task holds at least one copy services command"}, status=400)
            for c in cmds:
                if c.split()[0].lower() not in CS_COMMANDS:
                    return web.json_response({"error": f"{c.split()[0]} is not a copy services command"}, status=400)
            rec = {"commands": cmds}
        rec.update(desc=str(body.get("desc", ""))[:64], created=time.time())
        self._cs_tasks()[name] = rec
        self.storage.event("info", f"Copy services task {name} saved", s["user"])
        self.storage.save()
        self.storage.notify("task", name)
        return web.json_response({"ok": True})

    async def cs_task_delete(self, request):
        s = self.require(request, {"admin", "op_copy_services"})
        name = request.match_info["name"]
        if self._cs_tasks().pop(name, None) is None:
            return web.json_response({"error": f"There is no task {name}"}, status=404)
        for t in self._cs_tasks().values():
            if t.get("group") and name in t["group"]:
                t["group"].remove(name)
        self.storage.event("info", f"Copy services task {name} removed", s["user"])
        self.storage.save()
        self.storage.notify("task", name)
        return web.json_response({"ok": True})

    async def cs_task_run(self, request):
        s = self.require(request, {"admin", "op_copy_services"})
        name = request.match_info["name"]
        lines = self._task_lines(name)
        out, rc = [], 0
        for line in lines:
            text, rc, _ = await dscli.run_async(self.storage, s["dscli"], line, True)
            out.append({"command": dscli.redacted(line), "output": text, "rc": rc})
            if rc:
                break
        t = self._cs_tasks().get(name)
        if t:
            t.update(last_run=time.time(), last_rc=rc)
        self.storage.event("info" if not rc else "warning",
                           f"Copy services task {name} {'completed' if not rc else 'failed'}", s["user"])
        self.storage.save()
        return web.json_response({"ok": not rc, "rc": rc, "results": out})

    async def import_files(self, request):
        """The DASD images in the import directory (importvol), for the GUI."""
        self.require(request, {"admin", "op_storage", "op_volume"})
        return web.json_response({"folder": self.storage.import_dir, "files": self.storage.import_files()})

    async def backup(self, request):
        """The console's configuration as a backup (users, hosts and their
        keys, pools, volume definitions; not the volumes' contents):
        restored with storage.sh --restore FILE while the console is stopped."""
        s = self.require(request, {"admin"})
        blob, _ = backup.make("storage", self.storage.config.data, None, {
            "by": s["user"], "console_name": self.storage.image_id})
        self.storage.event("info", f"Configuration backed up by {s['user']}", s["user"])
        name = f"{self.storage.m['label'].split()[0]}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        return web.Response(body=blob, content_type="application/gzip",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def settings(self, request):
        s = self.require(request, {"admin"})
        body = await request.json()
        if "login_message" in body:
            self.d["login_message"] = str(body["login_message"])[:2000]
        if "logout_minutes" in body:
            try:
                m = int(body["logout_minutes"])
                assert 5 <= m <= 24 * 60
            except (ValueError, TypeError, AssertionError):
                return web.json_response({"error": "The logout time is 5-1440 minutes"}, status=400)
            self.d["logout_minutes"] = m
        if "setup_done" in body:
            self.d["setup_done"] = bool(body["setup_done"])
        self.storage.event("info", "Changed the GUI settings", s["user"])
        self.storage.save()
        await self.hub.publish({"type": "changed"})
        return web.json_response({"ok": True})

    async def events_ws(self, request):
        self.require(request)
        ws = BrowserWebSocket(heartbeat=30)
        await ws.prepare(request)
        self.hub.clients.add(ws)
        try:
            async for _ in ws:
                pass
        finally:
            self.hub.clients.discard(ws)
        return ws

    def _changed(self, kind: str, ident: str):
        loop = asyncio.get_event_loop()
        loop.create_task(self.hub.publish({"type": "changed", "what": kind, "id": ident}))
        loop.create_task(self._push_attach())

    # ------------------------------------------------------------- attachment

    def _host(self, request):
        auth = request.headers.get("Authorization", "")
        hid, h = self.storage.host_by_key(auth[7:].strip() if auth.startswith("Bearer ") else "")
        if not h:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "The attachment key is not correct"}),
                                       content_type="application/json")
        return hid, h

    def attach_info(self, hid: str) -> dict:
        st = self.storage
        h = self.d["hosts"][hid]
        out = []
        # a remote mirror peer sees every volume (mkpprc checks its target here);
        # its tunnel reaches only the volumes that are its targets (host_volumes)
        listed = (sorted(k for k, v in self.d["volumes"].items() if v["kind"] in ("ckd", "fb"))
                  if PROFILES.get(h["profile"]) == "PPRC" else st.host_volumes(hid))
        for vid in listed:
            v = self.d["volumes"][vid]
            rec = {"id": vid, "kind": v["kind"], "name": v.get("name", ""), "volser": v.get("volser", ""),
                   "online": self.devices.port_of(vid) is not None}
            if v["kind"] == "ckd":
                rec.update(devtype=v["datatype"].split("-")[0], cyl=v["cyl"], ss=self.d["lcus"][vid[:2]]["ss"])
                # the client must name the server's control unit (Hercules
                # refuses a shared CKD device whose CU type differs)
                rec["cu"] = st.cu_option(v)
            else:
                rec.update(devtype="9336", blocks=v["blocks"])
            out.append(rec)
        aliases = sorted(k for k, v in self.d["volumes"].items() if v["kind"] == "alias"
                         and v["base"] in {r["id"] for r in out})
        return {"image_id": st.image_id, "name": self.d["name"], "mtm": st.m["mtm"], "wwnn": self.d["wwnn"],
                "model": st.model, "label": st.m["label"], "cu_types": list(st.m["iocp_cus"]),
                "fb_cu_types": list(st.m["fb_cus"]),
                "host": {"id": hid, "name": h["name"], "profile": h["profile"], "ficon": PROFILES[h["profile"]] in MAINFRAME},
                "lcus": [{"id": l, "ss": x["ss"], "type": x["type"]} for l, x in sorted(self.d["lcus"].items())],
                "volumes": out, "aliases": aliases}

    async def attach_get(self, request):
        hid, _ = self._host(request)
        return web.json_response(self.attach_info(hid))

    async def attach_events(self, request):
        hid, h = self._host(request)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self.attach_streams.setdefault(hid, set()).add(ws)
        self.storage.event("info", f"Host {h['name']} ({request.headers.get('X-CPC', 'a Support Element')}) attached")
        self.storage.save()
        await self.hub.publish({"type": "changed", "what": "attach"})
        try:
            await ws.send_str(json.dumps({"type": "volumes", **self.attach_info(hid)}))
            async for _ in ws:
                pass
        finally:
            self.attach_streams.get(hid, set()).discard(ws)
            await self.hub.publish({"type": "changed", "what": "attach"})
        return ws

    async def _push_attach(self):
        await asyncio.sleep(0.3)        # after the device servers attached the volumes
        for hid, conns in list(self.attach_streams.items()):
            if hid not in self.d["hosts"]:
                for ws in list(conns):
                    await ws.close(code=4401, message=b"host connection removed")
                continue
            data = json.dumps({"type": "volumes", **self.attach_info(hid)})
            for ws in list(conns):
                try:
                    await ws.send_str(data)
                except Exception:       # noqa: BLE001 - the SE reconnects
                    conns.discard(ws)

    # ------------------------------------------------------ remote mirror

    def _peer(self, request):
        hid, h = self._host(request)
        if PROFILES.get(h["profile"]) != "PPRC":
            raise web.HTTPForbidden(text=json.dumps({"error": "Not a remote mirror host connection"}),
                                    content_type="application/json")
        vid = request.match_info["vid"].upper()
        v = self.d["volumes"].get(vid)
        if not v or v["kind"] == "alias":
            raise web.HTTPNotFound(text=json.dumps({"error": f"There is no volume {vid}"}), content_type="application/json")
        return h, vid, v

    async def pprc_put(self, request):
        """The primary's initial copy of a volume: it becomes a target."""
        h, vid, v = self._peer(request)
        data = await request.read()
        await self.storage.pprc.became_target(vid)
        server = self.devices.servers.get(vid[:2])
        if server:
            await server.detach(vid)
        path = self.storage.vol_file(v)
        with open(path + ".new", "wb") as f:
            f.write(data)
        os.replace(path + ".new", path)
        self.d.setdefault("pprc_secondary", {})[vid] = {
            "primary": request.query.get("primary", "?"), "type": request.query.get("type", "mmir"),
            "state": "Target Full Duplex", "protected": True, "since": time.time(), "peer": h["name"]}
        self.storage.event("info", f"Volume {vid} is the Remote Mirror and Copy target of {request.query.get('primary')}")
        self.storage.save()
        self.storage.notify("volume", vid)
        return web.json_response({"ok": True})

    async def pprc_delete(self, request):
        _, vid, _ = self._peer(request)
        self.d.setdefault("pprc_secondary", {}).pop(vid, None)
        self.storage.save()
        self.storage.notify("volume", vid)
        return web.json_response({"ok": True})

    async def pprc_cg(self, request):
        """Global Mirror (from the primary): the secondaries' FlashCopy
        journals take a consistency group (resyncflash of each B:C)."""
        hid, h = self._host(request)
        if PROFILES.get(h["profile"]) != "PPRC":
            raise web.HTTPForbidden(text=json.dumps({"error": "Not a remote mirror host connection"}),
                                    content_type="application/json")
        body = await request.json()
        rel = self.d.get("flash", {})
        pairs = []
        for b in [str(x).upper() for x in body.get("volumes") or []]:
            if b not in self.d.get("pprc_secondary", {}):
                return web.json_response({"error": f"Volume {b} is not a Remote Mirror and Copy target"}, status=409)
            c = [k.split(":")[1] for k, r in rel.items() if k.split(":")[0] == b and r.get("record")]
            if not c:
                return web.json_response({"error": f"Volume {b} has no FlashCopy journal (mkflash -record B:C on this "
                                                   "storage system)"}, status=409)
            pairs.append((b, c[0]))
        if not pairs or self.storage.copy is None:
            return web.json_response({"error": "No volumes, or no copy services"}, status=409)
        try:
            await self.storage.copy.resyncflash(pairs, str(body.get("seq") or ""))
        except DSError as e:
            return web.json_response({"error": e.text}, status=409)
        for b, _ in pairs:
            self.d["pprc_secondary"][b]["last_cg"] = time.time()
        self.storage.save()
        return web.json_response({"ok": True, "pairs": [f"{b}:{c}" for b, c in pairs]})

    async def attach_tunnel(self, request):
        hid, h = self._host(request)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 22)
        await ws.prepare(request)
        conn_id = secrets.token_hex(8)
        buf = bytearray()
        vid = None
        writer = None
        reader = None
        stats = None
        rec = {"host": hid, "cpc": request.headers.get("X-CPC", ""), "since": time.time(), "volume": None}

        async def down():
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                stats["bytes_out"] += len(data)
                await ws.send_bytes(data)

        task = None
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.BINARY:
                    break
                buf += msg.data
                out = bytearray()
                while len(buf) >= 8:
                    cmd, code, devnum, ln, ident = TUNNEL_HDR.unpack_from(buf)
                    if len(buf) < 8 + ln:
                        break
                    dev = f"{devnum:04X}"
                    if vid is None:
                        if dev not in self.storage.host_volumes(hid):
                            self.storage.event("warning", f"Host {h['name']} asked for volume {dev}, which it may not "
                                                          "use; the connection was closed")
                            return ws
                        port = self.devices.port_of(dev)
                        if not port:
                            return ws
                        reader, writer = await asyncio.open_connection("127.0.0.1", port)
                        vid = dev
                        rec["volume"] = vid
                        stats = self.devices.stats[vid]
                        self.devices.connections[conn_id] = rec
                        task = asyncio.create_task(down())
                    elif dev != vid or vid not in self.storage.host_volumes(hid):
                        return ws
                    if self.devices.is_frozen(vid):
                        # a copy service is freezing the volume: send what is
                        # held so far, and the rest once it is thawed
                        if out:
                            stats["bytes_in"] += len(out)
                            writer.write(out)
                            await writer.drain()
                            out = bytearray()
                        await self.devices.wait_thawed(vid)
                    if cmd == SHRD_WRITE and self.storage.pprc.mirrored(vid):
                        # remote mirror: the secondary gets the host's write
                        # (Metro Mirror: before the primary does)
                        if out:
                            stats["bytes_in"] += len(out)
                            writer.write(out)
                            await writer.drain()
                            out = bytearray()
                        await self.storage.pprc.on_write(vid, code, bytes(buf[8:8 + ln]))
                    if cmd == SHRD_WRITE and self.storage.write_inhibited(vid):
                        self.storage.event("warning", f"Host {h['name']} wrote to volume {vid}, a FlashCopy target "
                                                      "with writes inhibited; the connection was closed")
                        return ws
                    if cmd in (SHRD_READ, SHRD_WRITE, SHRD_START):
                        stats["ops"] += 1
                        stats["read" if cmd != SHRD_WRITE else "write"] += 1
                    out += buf[:8 + ln]
                    del buf[:8 + ln]
                if out:
                    stats["bytes_in"] += len(out)
                    writer.write(out)
                    await writer.drain()
                if task and task.done():
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            if task:
                task.cancel()
            if writer:
                writer.close()
            self.devices.connections.pop(conn_id, None)
            await ws.close()
        return ws

    # ---------------------------------------------------------------- app

    async def index(self, request):
        # each model has its own console (web/ds, web/ess, web/ramac); the
        # DS8000 Storage Management GUI stays at /ds/ for every model
        gui = self.storage.m["gui"]
        if request.query.get("gui") == "ds":
            gui = "ds"
        return web.FileResponse(os.path.join(WEB, gui, "index.html"))

    async def startup(self, app):
        for pid, cfg in end_orphans(os.path.join(self.storage.data_dir, "servers")):
            self.storage.event("warning", f"The device server {os.path.basename(os.path.dirname(cfg))} (pid {pid}) was still "
                                          "running from a storage console that stopped without shutting down; it was ended")
        await self.devices.start()
        await self.storage.pprc.start()
        await self.storage.gmir.start()
        if not self.d.get("admin_changed"):
            print(f"\n  {self.storage.m['label']} storage console: log on as admin (password admin) and enter setup key "
                  f"{common.SETUP_KEY}\n", flush=True)

    async def shutdown(self, app):
        """First, before the server waits for open connections to end: the
        device servers must not outlive the console."""
        await self.storage.gmir.stop()
        await self.storage.pprc.stop()
        await self.devices.stop()

    async def cleanup(self, app):
        await self.storage.gmir.stop()
        await self.storage.pprc.stop()
        await self.devices.stop()

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[common.error_middleware], client_max_size=1 << 20)
        r = app.router
        r.add_get("/", self.index)
        for gui in sorted({m["gui"] for m in MODELS.values()}):
            if os.path.isdir(os.path.join(WEB, gui)):
                r.add_static(f"/{gui}/", os.path.join(WEB, gui))
        r.add_get("/api/info", self.info)
        r.add_post("/api/login", self.login)
        r.add_post("/api/logout", self.logout)
        r.add_post("/api/password", self.password)
        r.add_get("/api/state", self.state)
        r.add_post("/api/dscli", self.run_dscli)
        r.add_get("/api/events", self.events_ws)
        r.add_put("/api/settings", self.settings)
        r.add_get("/api/backup", self.backup)
        r.add_get("/api/import", self.import_files)
        r.add_get("/api/hosts/{id}/key", self.host_key)
        r.add_get("/api/attach/info", self.attach_get)
        r.add_get("/api/attach/events", self.attach_events)
        r.add_get("/api/attach/tunnel", self.attach_tunnel)
        r.add_get("/api/cs/tasks", self.cs_tasks)
        r.add_put("/api/cs/tasks/{name}", self.cs_task_put)
        r.add_delete("/api/cs/tasks/{name}", self.cs_task_delete)
        r.add_post("/api/cs/tasks/{name}/run", self.cs_task_run)
        r.add_put("/api/pprc/{vid}", self.pprc_put)
        r.add_delete("/api/pprc/{vid}", self.pprc_delete)
        r.add_post("/api/pprc-cg", self.pprc_cg)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(self.cleanup)
        return app


def main():
    ap = argparse.ArgumentParser(description="Storage console for HERC-SE (DS8884, ESS 2105, RAMAC 2)")
    ap.add_argument("--config", default=os.path.expanduser("~/.hmcse/storage_config.json"))
    ap.add_argument("--data", default=os.path.expanduser("~/.hmcse/storage_data"),
                    help="the storage system's data directory (default extent pool directories, device servers)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9970)
    ap.add_argument("--model", choices=sorted(MODELS), default=None,
                    help="the storage system model, chosen when it is set up (default ds8884); a configured "
                         "storage system keeps its model")
    common.add_tls_args(ap)
    ap.add_argument("--restore", metavar="FILE", help="restore a backup of the console's configuration (GET /api/backup, "
                    "Settings > Backup) and exit; then start it as usual")
    args = ap.parse_args()
    if args.restore:
        sys.exit(backup.restore_cli(args.restore, "storage", args.config, None))
    try:
        sc = StorageConsole(args.config, args.data, args.model)
    except DSError as e:
        raise SystemExit(f"{e.code} {e.text}")
    ctx = common.tls_from_args(args, args.data, "Storage console")
    # its own address, for remote mirror and copy between two of its LSSs
    sc.storage.self_url = f"{'https' if ctx else 'http'}://127.0.0.1:{args.port}"
    common.run(sc.build_app(), args.host, args.port, ctx)


if __name__ == "__main__":
    main()
