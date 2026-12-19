"""The tape library console (Hercules extension): the Management Interface
(web/tape), its API, and the attachments of the CPCs' Support Elements.

  python3 -m hmcse.tape.server --port 9980 --config ~/.hmcse/tape_config.json \\
          --data ~/.hmcse/tape_data

Management Interface (logged-on users, cookie or Bearer token):
  /api/info  /api/login  /api/logout  /api/password  /api/state  /api/events
  /api/volumes/insert|category|constructs|delete   /api/categories/{cat}
  /api/constructs/{kind}/{name}   /api/hosts[/{id}[/key|/newkey]]
  /api/drives/{drive}/mount|demount   /api/users[/{name}]   /api/settings

TSSC service console (/tssc; roles with the service permission):
  /api/tssc/state  /api/tssc/problems/{id}  /api/tssc/health  /api/tssc/collect
  /api/tssc/callhome[/test]  /api/tssc/remote  /api/tssc/cluster

Physical library (/library; TS7700T back end):
  /api/library/state  /api/library/settings  /api/library/io/insert|close|remove
  /api/library/eject  /api/library/cartridges/{volser}/reclaim  /api/library/drives/{n}
  /api/volumes/removecache

Attachments (an SE, with a host's attachment key as Bearer token):
  GET  /api/attach/info            the host's view: drives it holds, categories
  GET  /api/attach/events          a websocket: the view again at each change
  POST /api/attach/mount           {drive, volser | scratch: category}
  GET  /api/attach/volume/{volser} the volume's file (only while mounted for it)
  PUT  /api/attach/volume/{volser} a written volume given back
  POST /api/attach/demount         {drive, volser}
  POST /api/attach/release         demount everything the host holds
"""

import argparse
import asyncio
import json
import os
import secrets
import sys
import tempfile
import time

from aiohttp import web

from .. import backup, common
from ..common import BrowserWebSocket, ConfigFile, Hub
from .model import CONSTRUCTS, MODELS, ROLE_CAN, ROLES, Library, TLError, drive_name
from .grid import Grid
from .restapi import RestAPI
from .service import Service

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "web")


def _err(e: TLError, status: int = 400):
    return web.json_response({"error": f"{e.code} {e.text}"}, status=status)


class TapeConsole:
    def __init__(self, config_path: str, data_dir: str, model: str | None = None):
        self.config = ConfigFile(config_path, {})
        os.makedirs(data_dir, exist_ok=True)
        self.lib = Library(self.config, data_dir, model)
        self.hub = Hub()
        self.sessions: dict[str, dict] = {}
        self.attach_streams: dict[str, set] = {}        # host ID -> websockets
        self.lib.listeners.append(self._changed)
        self.service = Service(self.lib)
        self.rest = RestAPI(self)
        self.grid = Grid(self.lib)
        self.lib.grid = self.grid                   # LIBRARY REQUEST STATUS,GRID

    @property
    def d(self) -> dict:
        return self.lib.d

    # -------------------------------------------------------------- sessions

    def _session(self, request):
        auth = request.headers.get("Authorization", "")
        sid = auth[7:].strip() if auth.startswith("Bearer ") else request.cookies.get("tlsession", "")
        s = self.sessions.get(sid or "")
        if not s:
            return None
        if time.time() - s["last"] > self.d.get("logout_minutes", 30) * 60:
            self.sessions.pop(sid, None)
            return None
        u = self.d["users"].get(s["user"])
        if not u or u["state"] == "locked":
            self.sessions.pop(sid, None)
            return None
        s["last"] = time.time()
        s["groups"] = u["groups"]
        return s

    def require(self, request, what: str | None = None, allow_must_change=False):
        """A logged-on user; what: the kind of change the user's role must allow."""
        s = self._session(request)
        if not s:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Not logged on"}), content_type="application/json")
        if s["must_change"] and not allow_must_change:
            raise web.HTTPForbidden(text=json.dumps({"error": "Change your password first", "must_change": True}),
                                    content_type="application/json")
        if what and not any(what in ROLE_CAN.get(g, set()) for g in s["groups"]):
            raise web.HTTPForbidden(text=json.dumps({"error": "TL0009E Your role does not allow this"}),
                                    content_type="application/json")
        return s

    def _factory_admin(self, user: str) -> bool:
        return user == "admin" and not self.d.get("admin_changed")

    async def login(self, request):
        body = await request.json()
        user, pw = str(body.get("user", "")).strip(), str(body.get("password", ""))
        u, err = self.lib.login(user, pw)
        if not u:
            self.lib.event("warning", f"Failed login for {user[:16]} from {request.remote}")
            self.lib.save()
            await asyncio.sleep(1)
            return web.json_response({"error": err}, status=401)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"user": user, "groups": u["groups"], "last": time.time(),
                              "must_change": bool(u.get("must_change"))}
        self.lib.event("info", f"User {user} logged in from {request.remote}", user)
        self.lib.save()
        resp = web.json_response({"ok": True, "token": sid, "must_change": bool(u.get("must_change")),
                                  "needs_setup_key": self._factory_admin(user), "user": user, "groups": u["groups"]})
        resp.set_cookie("tlsession", sid, httponly=True, samesite="Strict")
        return resp

    async def password(self, request):
        s = self.require(request, allow_must_change=True)
        body = await request.json()
        if self._factory_admin(s["user"]):
            common.check_setup_key(body)
        try:
            self.lib.chpass_self(s["user"], str(body.get("old", "")), str(body.get("new", "")))
        except TLError as e:
            return _err(e)
        if s["user"] == "admin":
            self.d["admin_changed"] = True
        s["must_change"] = False
        self.lib.event("info", f"User {s['user']} changed the password", s["user"])
        self.lib.save()
        return web.json_response({"ok": True})

    async def logout(self, request):
        s = self._session(request)
        if s:
            for k, v in list(self.sessions.items()):
                if v is s:
                    del self.sessions[k]
        resp = web.json_response({"ok": True})
        resp.del_cookie("tlsession")
        return resp

    async def info(self, request):
        s = self._session(request)
        m = self.lib.m
        return web.json_response({"name": self.d["name"], "mtm": m["mtm"], "serial": self.d["serial"],
                                  "model": self.lib.model, "label": m["label"], "product": m["product"],
                                  "features": sorted(m["features"]),
                                  "library_id": self.d["library_id"], "login_message": self.d.get("login_message", ""),
                                  "setup_key_needed": not self.d.get("admin_changed"),
                                  "session": {"user": s["user"], "groups": s["groups"], "must_change": s["must_change"]}
                                  if s else None})

    # ----------------------------------------------------------------- state

    async def state(self, request):
        s = self.require(request)
        lib, d = self.lib, self.d
        admin = "admin" in s["groups"]
        hosts = []
        for hid, h in sorted(d["hosts"].items(), key=lambda x: int(x[0])):
            hosts.append({"id": hid, "name": h["name"], "desc": h.get("desc", ""), "created": h.get("created"),
                          "mounted": sum(1 for r in d["drives"].values() if r.get("host") == hid),
                          "attached": len(self.attach_streams.get(hid, ()))})
        return web.json_response({
            "system": {"name": d["name"], "desc": d.get("desc", ""), "serial": d["serial"], "mtm": lib.m["mtm"],
                       "model": lib.model, "label": lib.m["label"], "product": lib.m["product"], "device": lib.m["device"],
                       "automated": lib.m["automated"], "features": sorted(lib.m["features"]),
                       "library_id": d["library_id"], "composite_id": d["composite_id"], "installed": d.get("installed"),
                       "cache": lib.cache_dir, "drives": lib.drives, "login_message": d.get("login_message", ""),
                       "logout_minutes": d.get("logout_minutes", 30), "state": d.get("cluster_state", "online"),
                       "refreshed": time.time()},
            "summary": lib.summary(),
            "back": {"enabled": lib.back.on, "name": lib.back.d["name"], "cartridges": len(lib.back.d["cartridges"]),
                     "drives": len(lib.back.d["drives"]), "recalls": lib.back.d.get("recalls", 0),
                     "partition_mib": lib.back.d["settings"]["partition_mib"]},
            "volumes": [lib.vol_row(v) for v in sorted(d["volumes"])],
            "drives": lib.drive_rows(),
            "requests": lib.request_rows(),
            "grid": self.grid.view() if lib.has("grid") else None,
            "categories": [{"id": c, **x, "volumes": lib.summary()["by_category"].get(c, 0)} for c, x in sorted(d["categories"].items())],
            "constructs": {k: [{"name": n, **x} for n, x in sorted(d["constructs"][k].items())] for k in CONSTRUCTS},
            "construct_names": CONSTRUCTS,
            "hosts": hosts,
            "users": [{"name": n, "groups": u["groups"], "state": u["state"], "last_login": u.get("last_login")}
                      for n, u in sorted(d["users"].items())] if admin else [],
            "roles": [{"id": k, "name": v} for k, v in ROLES.items()],
            "events": d.get("events", [])[-300:],
            "me": {"user": s["user"], "groups": s["groups"],
                   "can": sorted(set().union(*(ROLE_CAN.get(g, set()) for g in s["groups"])))},
        })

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

    # ------------------------------------------------------- MI operations

    async def _op(self, request, what: str, fn):
        s = self.require(request, what)
        body = await request.json() if request.can_read_body else {}
        try:
            out = fn(s, body)
        except TLError as e:
            return _err(e)
        except (KeyError, TypeError, ValueError) as e:
            return web.json_response({"error": f"TL0010E Incomplete request: {e}"}, status=400)
        return web.json_response({"ok": True, "result": out})

    async def vol_insert(self, request):
        return await self._op(request, "volumes", lambda s, b: self.lib.insert(
            str(b.get("first", "")), str(b.get("last", "") or ""), int(b.get("count") or 0),
            str(b.get("category") or "FF00"), b.get("constructs") or {}, s["user"]))

    async def vol_category(self, request):
        return await self._op(request, "volumes", lambda s, b: self.lib.set_category(b["volsers"], str(b["category"]), s["user"]))

    async def vol_constructs(self, request):
        return await self._op(request, "volumes", lambda s, b: self.lib.set_constructs(b["volsers"], b["constructs"], s["user"]))

    async def vol_delete(self, request):
        return await self._op(request, "volumes", lambda s, b: self.lib.delete(b["volsers"], s["user"], bool(b.get("force"))))

    async def cat_put(self, request):
        cat = request.match_info["cat"]
        return await self._op(request, "categories", lambda s, b: self.lib.set_category_def(
            cat, str(b.get("name", "")), bool(b.get("scratch")), str(b.get("private", "") or ""),
            b.get("expire_hours") or 0, bool(b.get("expire_hold"))))

    async def cat_delete(self, request):
        cat = request.match_info["cat"]
        return await self._op(request, "categories", lambda s, b: self.lib.rm_category(cat))

    async def con_put(self, request):
        kind, name = request.match_info["kind"], request.match_info["name"]
        return await self._op(request, "constructs", lambda s, b: self.lib.set_construct(
            kind, name, str(b.get("desc", "")), str(b.get("partition", "") or ""), bool(b.get("worm")),
            str(b.get("copy", "") or "")))

    async def con_delete(self, request):
        kind, name = request.match_info["kind"], request.match_info["name"]
        return await self._op(request, "constructs", lambda s, b: self.lib.rm_construct(kind, name))

    async def host_add(self, request):
        def add(s, b):
            hid = self.lib.mkhost(str(b.get("name", "")).strip(), str(b.get("desc", "")))
            self.lib.event("info", f"Host {self.d['hosts'][hid]['name']} defined", s["user"])
            return hid
        return await self._op(request, "hosts", add)

    async def host_delete(self, request):
        hid = request.match_info["id"]
        r = await self._op(request, "hosts", lambda s, b: self.lib.rmhost(hid))
        for ws in list(self.attach_streams.pop(hid, ())):
            await ws.close(code=4401)
        return r

    async def host_key(self, request):
        self.require(request, "hosts")
        h = self.d["hosts"].get(request.match_info["id"])
        if not h:
            return web.json_response({"error": "TL0403E There is no such host"}, status=404)
        return web.json_response({"key": h["key"]})

    async def host_newkey(self, request):
        hid = request.match_info["id"]
        r = await self._op(request, "hosts", lambda s, b: self.lib.newkey(hid))
        for ws in list(self.attach_streams.pop(hid, ())):
            await ws.close(code=4401)
        return r

    async def drive_mount(self, request):
        """A mount at the library's console, for a host (TS7700: none; HERC-SE:
        for operating systems that cannot ask for one)."""
        drive = request.match_info["drive"]
        s = self.require(request, "drives")
        b = await request.json()
        try:
            await self.grid.prepare_mount(str(b.get("volser", "") or ""), str(b.get("scratch", "") or ""))
            out = self.lib.mount(str(b["host"]), drive, str(b.get("volser", "") or ""), str(b.get("scratch", "") or ""), s["user"])
        except TLError as e:
            return _err(e)
        except (KeyError, TypeError, ValueError) as e:
            return web.json_response({"error": f"TL0010E Incomplete request: {e}"}, status=400)
        return web.json_response({"ok": True, "result": out})

    # ------------------------------------------------------------------ grid

    def _grid_peer(self, request):
        import hmac
        auth = request.headers.get("Authorization", "")
        if not self.lib.has("grid") or not hmac.compare_digest(auth[7:].strip() if auth.startswith("Bearer ") else "",
                                                               self.grid.g["key"]):
            raise web.HTTPUnauthorized(text=json.dumps({"error": "The grid key is not correct"}), content_type="application/json")

    async def grid_hello(self, request):
        self._grid_peer(request)
        return web.json_response({"cluster_id": self.grid.me, "name": self.d["name"], "library_id": self.d["library_id"],
                                  "composite_id": self.d["composite_id"], "state": self.d.get("cluster_state", "online")})

    async def grid_join(self, request):
        self._grid_peer(request)
        try:
            return web.json_response(await self.grid.accept(await request.json(), f"{request.scheme}://{request.host}"))
        except TLError as e:
            return _err(e, 409)

    async def grid_peers(self, request):
        self._grid_peer(request)
        self.grid.set_peers((await request.json()).get("clusters") or [])
        return web.json_response({"ok": True})

    async def grid_defs(self, request):
        self._grid_peer(request)
        self.grid.apply_defs(await request.json(), request.headers.get("X-Grid-From"))
        self.lib.notify("construct", "")
        return web.json_response({"ok": True})

    async def grid_volume_put(self, request):
        self._grid_peer(request)
        v = request.match_info["volser"].upper()
        meta = json.loads(request.headers.get("X-Grid-Meta") or "{}")
        tmp = None
        if request.headers.get("X-Grid-Data") == "1":
            fd, tmp = tempfile.mkstemp(dir=self.lib.cache_dir, prefix=".grid.", suffix=".in")
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.content.iter_chunked(1 << 20):
                    f.write(chunk)
        try:
            self.grid.apply(v, meta, tmp, request.headers.get("X-Grid-From"))
        finally:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        self.lib.notify("volume", v)
        return web.json_response({"ok": True})

    async def grid_volume_get(self, request):
        self._grid_peer(request)
        v = request.match_info["volser"].upper()
        r = self.d["volumes"].get(v)
        if not r or not os.path.exists(self.lib.vol_file(v)):
            return web.json_response({"error": f"No copy of {v} here"}, status=404)
        self.grid.mark_versions()
        return web.FileResponse(self.lib.vol_file(v), headers={"X-Grid-Have": str(r.get("have", 0)),
                                                                "Content-Type": "application/octet-stream"})

    async def grid_takeover(self, request):
        self._grid_peer(request)
        b = await request.json()
        try:
            m = self.grid.give(str(b.get("volser", "")).upper(), int(b.get("cluster")))
        except TLError as e:
            return _err(e, 409)
        self.lib.event("info", f"Grid: ownership of {b.get('volser')} given to cluster {b.get('cluster')}")
        self.lib.notify("volume", str(b.get("volser", "")).upper())
        return web.json_response(m)

    async def grid_mi_join(self, request):
        s = self.require(request, "settings")
        b = await request.json()
        try:
            self.lib.need("grid")
            await self.grid.join(str(b.get("url", "")), str(b.get("key", "")), str(b.get("my_url", "")),
                                 str(b.get("fingerprint", "") or ""))
        except TLError as e:
            return _err(e, 409)
        self.lib.event("info", f"Grid joined by {s['user']}", s["user"])
        self.lib.notify("cluster", "grid")
        return web.json_response({"ok": True, "grid": self.grid.view()})

    async def grid_mi_key(self, request):
        self.require(request, "settings")
        return web.json_response({"key": self.grid.g["key"], "cluster_id": self.grid.me})

    async def grid_mi_takeover(self, request):
        return await self._op(request, "settings", lambda s, b: self.grid.set_takeover(str(b.get("cluster")), bool(b.get("on")),
                                                                                      s["user"]) or self.grid.view())

    async def request_cancel(self, request):
        """A manual subsystem: the operator cancels a host's mount request."""
        rid = request.match_info["id"]
        return await self._op(request, "drives", lambda s, b: self.lib.cancel_request(rid, s["user"]))

    async def drive_demount(self, request):
        """Force a demount (the host's copy is not taken back)."""
        drive = request.match_info["drive"]
        return await self._op(request, "drives", lambda s, b: self.lib.demount(None, drive, user=s["user"], forced=True))

    async def drive_assign(self, request):
        return await self._op(request, "drives", lambda s, b: self.lib.assign_devnums(b["drives"], str(b.get("devnum", ""))))

    async def cluster_state(self, request):
        return await self._op(request, "settings", lambda s, b: self.lib.set_cluster_state(str(b.get("state", "")), s["user"]))

    async def copy_export(self, request):
        """Copy Export of virtual volumes: an archive to take to another library."""
        s = self.require(request, "volumes")
        body = await request.json()
        try:
            name, blob = self.lib.copy_export(body.get("volsers") or [], s["user"])
        except TLError as e:
            return _err(e)
        return web.Response(body=blob, content_type="application/gzip",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def copy_import(self, request):
        """The volumes of a Copy Export archive (the request's body)."""
        s = self.require(request, "volumes")
        blob = await request.content.read(1 << 34)
        try:
            out = self.lib.copy_import(blob, s["user"])
        except TLError as e:
            return _err(e)
        return web.json_response({"ok": True, **out})

    async def backup(self, request):
        """The console's configuration as a backup (users, hosts and their
        keys, categories, constructs, volume definitions, the physical
        library; not the volumes' contents): restored with
        tape.sh --restore FILE while the console is stopped."""
        s = self.require(request, "settings")
        blob, _ = backup.make("tape", self.config.data, None, {"by": s["user"], "console_name": self.d["name"]})
        self.lib.event("info", f"Configuration backed up by {s['user']}", s["user"])
        self.lib.save()
        return web.Response(body=blob, content_type="application/gzip", headers={
            "Content-Disposition": f'attachment; filename="{self.d["name"]}-{time.strftime("%Y%m%d-%H%M%S")}.tar.gz"'})

    async def cluster_csv(self, request):
        """Cluster Summary: the cluster's information as a CSV file."""
        self.require(request)
        d, sm = self.d, self.lib.summary()
        rows = [("Distributed library", d["library_id"]), ("Composite library", d["composite_id"]), ("Cluster name", d["name"]),
                ("Description", d.get("desc", "")), ("Machine type-model", self.lib.m["mtm"]), ("Serial number", d["serial"]),
                ("Cluster state", d.get("cluster_state", "online")), ("Virtual drives", self.lib.drives),
                ("Virtual volumes", sm["volumes"]), ("Cache used (bytes)", sm["cache_used"]), ("Cache size (bytes)", sm["cache_size"]),
                ("Host attachments", sm["hosts"])]
        text = "\n".join(",".join('"' + str(x).replace('"', '""') + '"' for x in r) for r in rows) + "\n"
        return web.Response(text=text, content_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{d["name"]}-cluster.csv"'})

    async def user_add(self, request):
        return await self._op(request, "users", lambda s, b: self.lib.mkuser(
            str(b.get("name", "")).strip(), str(b.get("password", "")), str(b.get("role", ""))))

    async def user_change(self, request):
        name = request.match_info["name"]
        return await self._op(request, "users", lambda s, b: self.lib.chuser(
            name, str(b.get("password", "") or ""), str(b.get("role", "") or ""), b.get("lock"), s["user"]))

    async def user_delete(self, request):
        name = request.match_info["name"]
        return await self._op(request, "users", lambda s, b: self.lib.rmuser(name, s["user"]))

    async def settings(self, request):
        def put(s, b):
            if "login_message" in b:
                self.d["login_message"] = str(b["login_message"])[:2000]
            if "logout_minutes" in b:
                m = int(b["logout_minutes"])
                if not 5 <= m <= 1440:
                    raise TLError("TL0011E", "The logout time is 5-1440 minutes.")
                self.d["logout_minutes"] = m
            if b.get("name"):
                self.d["name"] = str(b["name"])[:32]
            if "desc" in b:
                self.d["desc"] = str(b["desc"])[:256]
            if "cache_gib" in b:
                self.d["cache_gib"] = max(1, int(b["cache_gib"]))
            self.lib.event("info", "Changed the cluster settings", s["user"])
            self.lib.save()
            self.lib.notify("settings")
        return await self._op(request, "settings", put)

    # ------------------------------------------------------------ attachment

    def _host(self, request):
        auth = request.headers.get("Authorization", "")
        hid, h = self.lib.host_by_key(auth[7:].strip() if auth.startswith("Bearer ") else "")
        if not h:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "TL0601E The attachment key is not correct"}),
                                       content_type="application/json")
        return hid, h

    async def attach_info(self, request):
        hid, _ = self._host(request)
        return web.json_response(self.lib.host_view(hid))

    async def attach_events(self, request):
        hid, h = self._host(request)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self.attach_streams.setdefault(hid, set()).add(ws)
        self.lib.event("info", f"Host {h['name']} ({request.headers.get('X-CPC', 'a Support Element')}) attached")
        self.lib.save()
        self.lib.notify("host", hid)
        try:
            await ws.send_json({"type": "library", **self.lib.host_view(hid)})
            async for _ in ws:
                pass
        finally:
            self.attach_streams.get(hid, set()).discard(ws)
            self.lib.notify("host", hid)
        return ws

    async def _push_attach(self):
        for hid, streams in list(self.attach_streams.items()):
            if hid not in self.d["hosts"]:
                continue
            view = {"type": "library", **self.lib.host_view(hid)}
            for ws in list(streams):
                try:
                    await ws.send_json(view)
                except Exception:       # noqa: BLE001 - the SE reconnects
                    streams.discard(ws)

    def _request_reply(self, keywords, who: str):
        try:
            self.lib.need("lireq")
            lines = self.lib.request(keywords)
        except TLError as e:
            return _err(e)
        self.lib.event("info", f"Library request {','.join(str(k).upper() for k in keywords)} from {who}")
        self.lib.save()
        return web.json_response({"ok": True, "lines": lines})

    async def attach_request(self, request):
        """LIBRARY REQUEST from a host's operating system: {keywords: [...]}."""
        hid, h = self._host(request)
        body = await request.json()
        return self._request_reply(body.get("keywords") or [], h["name"])

    async def mi_request(self, request):
        """MI: issue a library request as though from a host."""
        s = self.require(request)
        body = await request.json()
        return self._request_reply(body.get("keywords") or [], f"the MI ({s['user']})")

    async def attach_volumes(self, request):
        """The volumes a host may mount: all but damaged ones; a volume mounted
        for another host is listed as in use."""
        hid, _ = self._host(request)
        cat = request.query.get("category", "").upper()
        out = []
        for v in sorted(self.d["volumes"]):
            r = self.d["volumes"][v]
            if r["category"] == "FF20" or (cat and r["category"] != cat):
                continue
            out.append({"volser": v, "category": r["category"], "category_name": self.lib.category_name(r["category"]),
                        "mounted": bool(r.get("host")), "mine": r.get("host") == hid,
                        "drive": drive_name(r["drive"]) if r.get("drive") is not None else None})
            if len(out) >= 5000:
                break
        return web.json_response({"volumes": out, "categories": self.lib.host_view(hid)["categories"]})

    async def attach_mount(self, request):
        hid, _ = self._host(request)
        b = await request.json()
        try:
            if not self.lib.m["automated"]:     # a manual subsystem: the operator mounts it
                return web.json_response({"ok": True, **self.lib.mount_request(hid, b.get("drive"), str(b.get("volser", "") or ""))})
            await self.grid.prepare_mount(str(b.get("volser", "") or ""), str(b.get("scratch", "") or ""))
            row = self.lib.mount(hid, b.get("drive"), str(b.get("volser", "") or ""), str(b.get("scratch", "") or ""))
        except TLError as e:
            return _err(e, 409 if e.code in ("TL0502E", "TL0505E") else 400)
        return web.json_response({"ok": True, "volume": row})

    async def attach_volume_get(self, request):
        hid, h = self._host(request)
        volser = request.match_info["volser"].upper()
        r = self.d["volumes"].get(volser)
        if not r or r.get("host") != hid:
            return web.json_response({"error": f"TL0509E Volume {volser} is not mounted for this host"}, status=409)
        if not os.path.exists(self.lib.vol_file(volser)):
            self.lib.event("error", f"TL0512E Volume {volser} has no file in the tape volume cache (mount for {h['name']})")
            self.lib.save()
            return web.json_response({"error": f"TL0512E Volume {volser} has no file in the tape volume cache"}, status=409)
        return web.FileResponse(self.lib.vol_file(volser), headers={"Content-Type": "application/octet-stream"})

    async def attach_volume_put(self, request):
        hid, h = self._host(request)
        volser = request.match_info["volser"].upper()
        r = self.d["volumes"].get(volser)
        if not r or r.get("host") != hid:
            return web.json_response({"error": f"TL0509E Volume {volser} is not mounted for this host"}, status=409)
        fd, tmp = tempfile.mkstemp(dir=self.lib.cache_dir, prefix=f".{volser}.", suffix=".in")
        size = 0
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.content.iter_chunked(1 << 20):
                    f.write(chunk)
                    size += len(chunk)
            kept = self.lib.written(hid, volser, tmp)
        except TLError as e:
            os.path.exists(tmp) and os.remove(tmp)
            return _err(e, 409)
        except Exception:
            os.path.exists(tmp) and os.remove(tmp)
            raise
        if kept is False:
            # logical WORM refused the write; the SE gives the volume back all the same
            self.lib.notify("volume", volser)
            return web.json_response({"ok": True, "bytes": size, "worm_refused": True})
        self.lib.event("info", f"Volume {volser} written by {h['name']} ({size} bytes)")
        self.lib.save()
        self.lib.notify("volume", volser)
        await self.grid.run_copies(volser)          # a RUN copy mode: on the other clusters before the demount
        return web.json_response({"ok": True, "bytes": size})

    async def attach_import(self, request):
        """A host gives the library a tape file (from its Media Library) as a
        new virtual volume: ?volser= (else its VOL1 label) &category="""
        hid, h = self._host(request)
        q = request.query
        fd, tmp = tempfile.mkstemp(dir=self.lib.cache_dir, prefix=".import.", suffix=".in")
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.content.iter_chunked(1 << 20):
                    f.write(chunk)
            v = self.lib.import_volume(tmp, q.get("volser", ""), q.get("category", "") or "FF00", user=h["name"],
                                       source=q.get("source", "")[:100])
        except TLError as e:
            return _err(e, 400)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return web.json_response({"ok": True, "volume": self.lib.vol_row(v)})

    async def attach_export(self, request):
        """A copy of a virtual volume, for a host's Media Library."""
        hid, _ = self._host(request)
        try:
            path = self.lib.export_file(request.match_info["volser"], hid)
        except TLError as e:
            return _err(e, 409 if e.code == "TL0505E" else 400)
        return web.FileResponse(path, headers={"Content-Type": "application/octet-stream"})

    async def attach_demount(self, request):
        hid, _ = self._host(request)
        b = await request.json()
        try:
            v = self.lib.demount(hid, b.get("drive"), str(b.get("volser", "") or ""))
        except TLError as e:
            return _err(e, 409)
        return web.json_response({"ok": True, "volser": v})

    async def attach_release(self, request):
        hid, h = self._host(request)
        out = self.lib.release_host(hid, user=h["name"])
        return web.json_response({"ok": True, "demounted": out})

    # ---------------------------------------------- physical library (TS4500)

    async def library_page(self, request):
        page = os.path.join(WEB, "tape", "library.html")
        if not os.path.exists(page):
            return web.Response(text="The physical library's GUI is not installed.", status=503)
        return web.FileResponse(page)

    async def library_state(self, request):
        s = self.require(request)
        out = self.lib.back.rows()
        out["me"] = {"user": s["user"], "groups": s["groups"],
                     "can": sorted(set().union(*(ROLE_CAN.get(g, set()) for g in s["groups"])))}
        out["cluster"] = {"name": self.d["name"], "library_id": self.d["library_id"]}
        out["events"] = [e for e in self.d.get("events", [])[-400:]
                         if any(w in e["text"] for w in ("artridge", "hysical", "recall", "migrat", "I/O station", "TS4500"))][-200:]
        return web.json_response(out)

    async def library_settings(self, request):
        return await self._op(request, "settings", lambda s, b: self.lib.back.set_settings(b, s["user"]))

    async def library_insert(self, request):
        return await self._op(request, "library", lambda s, b: self.lib.back.io_insert(
            str(b.get("first", "")), str(b.get("last", "") or ""), int(b.get("count") or 0), str(b.get("media", "JE")), s["user"]))

    async def library_close(self, request):
        return await self._op(request, "library", lambda s, b: self.lib.back.io_close(s["user"]))

    async def library_remove(self, request):
        return await self._op(request, "library", lambda s, b: self.lib.back.io_remove(s["user"]))

    async def library_eject(self, request):
        return await self._op(request, "library", lambda s, b: self.lib.back.eject(b.get("volsers") or [], s["user"]))

    async def library_reclaim(self, request):
        c = request.match_info["volser"].upper()
        return await self._op(request, "library", lambda s, b: self.lib.back.reclaim(c, s["user"]))

    async def library_drive(self, request):
        i = request.match_info["drive"]
        return await self._op(request, "library", lambda s, b: self.lib.back.set_drive(i, str(b.get("state", "")), s["user"]))

    async def vol_removecache(self, request):
        return await self._op(request, "volumes", lambda s, b: self.lib.back.remove_from_cache(b.get("volsers") or [], s["user"]))

    async def _clock(self):
        """The back end's work every 2 seconds (premigration, migration,
        reclamation, idle drives)."""
        while True:
            await asyncio.sleep(2)
            try:
                self.lib.back.tick()
                self.lib.expire_tick()
            except Exception as e:      # noqa: BLE001 - the clock keeps going
                print(f"tape back end: {e}", flush=True)

    # ------------------------------------------------------- TSSC (service)

    async def tssc_page(self, request):
        page = os.path.join(WEB, "tape", "tssc.html")
        if not os.path.exists(page):
            return web.Response(text="The service console is not installed.", status=503)
        return web.FileResponse(page)

    async def tssc_state(self, request):
        s = self.require(request, "service")
        out = self.service.state()
        out["me"] = {"user": s["user"], "groups": s["groups"],
                     "role": ROLES.get(s["groups"][0], s["groups"][0]) if s["groups"] else ""}
        return web.json_response(out)

    async def tssc_problem(self, request):
        pid = request.match_info["id"]
        return await self._op(request, "service", lambda s, b: self.service.problem(
            pid, str(b.get("action", "")), str(b.get("note", "") or ""), s["user"]))

    async def tssc_health(self, request):
        return await self._op(request, "service", lambda s, b: self.service.health_check(s["user"]))

    async def tssc_collect(self, request):
        s = self.require(request, "service")
        name, blob = await asyncio.get_event_loop().run_in_executor(None, self.service.collect, s["user"])
        return web.Response(body=blob, content_type="application/gzip",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def tssc_callhome(self, request):
        return await self._op(request, "service", lambda s, b: self.service.set_callhome(b, s["user"]))

    async def tssc_callhome_test(self, request):
        return await self._op(request, "service", lambda s, b: self.service.test_callhome(s["user"]))

    async def tssc_remote(self, request):
        return await self._op(request, "service", lambda s, b: self.service.set_remote(bool(b.get("allowed")), s["user"]))

    async def tssc_cluster(self, request):
        return await self._op(request, "service", lambda s, b: self.lib.set_cluster_state(str(b.get("state", "")), s["user"]))

    # ---------------------------------------------------------------- app

    async def index(self, request):
        page = os.path.join(WEB, "tape", "index.html")
        if not os.path.exists(page):
            return web.Response(text="The tape library's Management Interface is not installed.", status=503)
        return web.FileResponse(page)

    async def startup(self, app):
        self.clock = asyncio.get_event_loop().create_task(self._clock())
        await self.grid.start()
        if not self.d.get("admin_changed"):
            print(f"\n  {self.lib.m['label']} tape library console: log on as admin (password admin) and enter setup key "
                  f"{common.SETUP_KEY}\n", flush=True)

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[common.error_middleware], client_max_size=1 << 20)
        r = app.router
        r.add_get("/", self.index)
        if os.path.isdir(os.path.join(WEB, "tape")):
            r.add_static("/tape/", os.path.join(WEB, "tape"))
        r.add_get("/library", self.library_page)
        r.add_get("/api/library/state", self.library_state)
        r.add_put("/api/library/settings", self.library_settings)
        r.add_post("/api/library/io/insert", self.library_insert)
        r.add_post("/api/library/io/close", self.library_close)
        r.add_post("/api/library/io/remove", self.library_remove)
        r.add_post("/api/library/eject", self.library_eject)
        r.add_post("/api/library/cartridges/{volser}/reclaim", self.library_reclaim)
        r.add_put("/api/library/drives/{drive}", self.library_drive)
        r.add_post("/api/volumes/removecache", self.vol_removecache)
        r.add_get("/tssc", self.tssc_page)
        r.add_get("/api/tssc/state", self.tssc_state)
        r.add_post("/api/tssc/problems/{id}", self.tssc_problem)
        r.add_post("/api/tssc/health", self.tssc_health)
        r.add_get("/api/tssc/collect", self.tssc_collect)
        r.add_put("/api/tssc/callhome", self.tssc_callhome)
        r.add_post("/api/tssc/callhome/test", self.tssc_callhome_test)
        r.add_put("/api/tssc/remote", self.tssc_remote)
        r.add_put("/api/tssc/cluster", self.tssc_cluster)
        r.add_get("/api/info", self.info)
        r.add_post("/api/login", self.login)
        r.add_post("/api/logout", self.logout)
        r.add_post("/api/password", self.password)
        r.add_get("/api/state", self.state)
        r.add_get("/api/events", self.events_ws)
        r.add_post("/api/volumes/insert", self.vol_insert)
        r.add_post("/api/volumes/category", self.vol_category)
        r.add_post("/api/volumes/constructs", self.vol_constructs)
        r.add_post("/api/volumes/delete", self.vol_delete)
        r.add_put("/api/categories/{cat}", self.cat_put)
        r.add_delete("/api/categories/{cat}", self.cat_delete)
        r.add_put("/api/constructs/{kind}/{name}", self.con_put)
        r.add_delete("/api/constructs/{kind}/{name}", self.con_delete)
        r.add_post("/api/hosts", self.host_add)
        r.add_delete("/api/hosts/{id}", self.host_delete)
        r.add_get("/api/hosts/{id}/key", self.host_key)
        r.add_post("/api/hosts/{id}/newkey", self.host_newkey)
        r.add_post("/api/drives/assign", self.drive_assign)
        r.add_put("/api/cluster/state", self.cluster_state)
        r.add_get("/api/cluster/csv", self.cluster_csv)
        r.add_get("/api/backup", self.backup)
        r.add_post("/api/copyexport", self.copy_export)
        r.add_post("/api/copyexport/import", self.copy_import)
        if self.lib.has("rest"):
            self.rest.add_routes(r)
        r.add_delete("/api/requests/{id}", self.request_cancel)
        if self.lib.has("grid"):
            r.add_get("/api/grid/hello", self.grid_hello)
            r.add_post("/api/grid/join", self.grid_join)
            r.add_post("/api/grid/peers", self.grid_peers)
            r.add_post("/api/grid/defs", self.grid_defs)
            r.add_put("/api/grid/volume/{volser}", self.grid_volume_put)
            r.add_get("/api/grid/volume/{volser}", self.grid_volume_get)
            r.add_post("/api/grid/takeover", self.grid_takeover)
            r.add_post("/api/grid/mi/join", self.grid_mi_join)
            r.add_get("/api/grid/mi/key", self.grid_mi_key)
            r.add_put("/api/grid/mi/takeover", self.grid_mi_takeover)
        r.add_post("/api/drives/{drive}/mount", self.drive_mount)
        r.add_post("/api/drives/{drive}/demount", self.drive_demount)
        r.add_post("/api/users", self.user_add)
        r.add_put("/api/users/{name}", self.user_change)
        r.add_delete("/api/users/{name}", self.user_delete)
        r.add_put("/api/settings", self.settings)
        r.add_get("/api/attach/info", self.attach_info)
        r.add_get("/api/attach/events", self.attach_events)
        r.add_get("/api/attach/volumes", self.attach_volumes)
        r.add_post("/api/attach/request", self.attach_request)
        r.add_post("/api/request", self.mi_request)
        r.add_post("/api/attach/mount", self.attach_mount)
        r.add_get("/api/attach/volume/{volser}", self.attach_volume_get)
        r.add_put("/api/attach/volume/{volser}", self.attach_volume_put)
        r.add_post("/api/attach/demount", self.attach_demount)
        r.add_put("/api/attach/import", self.attach_import)
        r.add_get("/api/attach/export/{volser}", self.attach_export)
        r.add_post("/api/attach/release", self.attach_release)
        app.on_startup.append(self.startup)

        async def cleanup(app):
            if getattr(self, "clock", None):
                self.clock.cancel()
            await self.grid.stop()
        app.on_cleanup.append(cleanup)
        return app


def main():
    ap = argparse.ArgumentParser(description="Virtual tape library console for HERC-SE (TS7760, 3494 VTS or 3480)")
    ap.add_argument("--config", default=os.path.expanduser("~/.hmcse/tape_config.json"))
    ap.add_argument("--data", default=os.path.expanduser("~/.hmcse/tape_data"),
                    help="the library's data directory (the tape volume cache is <data>/cache)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9980)
    ap.add_argument("--model", choices=sorted(MODELS), help="ts7760 (default), vts (IBM 3494 with a Virtual Tape Server "
                    "B20, S/390 era) or 3480 (a manual IBM 3480 tape subsystem, S/370 era); kept once chosen")
    common.add_tls_args(ap)
    ap.add_argument("--restore", metavar="FILE", help="restore a backup of the console's configuration (Cluster "
                    "Settings > Backup) and exit; then start it as usual")
    args = ap.parse_args()
    if args.restore:
        sys.exit(backup.restore_cli(args.restore, "tape", args.config, None))
    try:
        tc = TapeConsole(args.config, args.data, args.model)
    except ValueError as e:
        sys.exit(str(e))
    common.run(tc.build_app(), args.host, args.port, common.tls_from_args(args, args.data, "Tape library console"))


if __name__ == "__main__":
    main()
