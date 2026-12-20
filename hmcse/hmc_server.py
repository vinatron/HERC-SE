"""Hardware Management Console: manages several CPCs through their Support
Elements.  Each SE is defined once ("Add Object Definition") with its address
and API token; the HMC then forwards tasks to it and relays its events."""

import argparse
import asyncio
import json
import os
import sys
import re
import time
import uuid

import aiohttp
from aiohttp import web

from . import backup, common, ferrite, netdiag
from .common import ACTION_TASK, Console, ConfigFile
from .console import TelnetConsole
from .hmc_shared import SharedDasdServer
from .ctc import HmcCtc
from .ferrite import FerriteSELink
from .selink import HercSELink, SELink
from .hercules import end_orphans
from .wsapi import WebServicesAPI

HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


def make_link(hmc: "HMC", definition: dict) -> SELink:
    """The link for an object definition; one without a kind is a HERC-SE SE."""
    return (FerriteSELink if definition.get("kind") == "ferrite" else HercSELink)(hmc, definition)


class HMC:
    def __init__(self, config_path: str, background: str = "auto"):
        self.config = ConfigFile(config_path, {})
        self.config.data.setdefault("se_definitions", [])
        self.console = Console(self.config, "hmc", background)
        self.backup = backup.ConsoleBackup(self)
        self.links: dict[str, SELink] = {}
        self.http: aiohttp.ClientSession | None = None
        self.shared = SharedDasdServer(self)
        self.ctc = HmcCtc(self)
        self.wsapi = WebServicesAPI(self)      # HMC Web Services API (Customize API Settings)

    def cpc_list(self) -> list[dict]:
        out = []
        for link in self.links.values():
            if link.reachable and link.cpcs:
                for cpc in link.cpcs:
                    c = dict(cpc)
                    c["id"] = f"{link.d['id']}:{cpc['name']}"
                    c["se"] = {"id": link.d["id"], "name": link.d["name"], "url": link.d["url"], "kind": link.kind, "reachable": True}
                    out.append(c)
            else:
                out.append({
                    "id": f"{link.d['id']}:{link.d.get('cpc_name') or link.d['name']}",
                    "name": link.d.get("cpc_name") or link.d["name"],
                    "type": "", "model": "", "serial": "",
                    "status": "No communication",
                    "se": {"id": link.d["id"], "name": link.d["name"], "url": link.d["url"],
                           "kind": link.kind, "reachable": False, "error": link.last_error},
                    "images": [],
                })
        return sorted(out, key=lambda c: c["name"])

    async def publish_inventory(self):
        await self.console.hub.publish({"type": "inventory"})

    def link_for(self, cpc_id: str) -> tuple[SELink, str]:
        se_id, _, name = cpc_id.partition(":")
        link = self.links.get(se_id)
        if not link:
            raise web.HTTPNotFound(text='{"error":"No such CPC"}', content_type="application/json")
        if not link.reachable:
            raise web.HTTPServiceUnavailable(text=json.dumps({"error": f"No communication with the Support Element for {name}: {link.last_error}"}),
                                             content_type="application/json")
        return link, name

    def start_link(self, d: dict):
        link = make_link(self, d)
        self.links[d["id"]] = link
        link.task = asyncio.create_task(link.run())

    # ---------------------------------------------------------------- routes

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[common.error_middleware])
        self.console.add_routes(app)
        r = app.router
        r.add_post("/api/setup", self.setup)
        r.add_get("/api/cpcs", self.list_cpcs)
        r.add_get("/api/cpcs/{cpc}/images/{image}/console/{kind}", self.console_ws)
        r.add_route("*", "/api/cpcs/{cpc}/images/{image}/{rest:.*}", self.forward)
        r.add_get("/api/cpcs/{cpc}/sysinfo", self.sysinfo)
        r.add_get("/api/console-info", self.console_info)
        netdiag.routes_for(self.console, r)
        r.add_get("/api/cpcs/{cpc}/sioc", self.sioc)
        r.add_route("*", "/api/cpcs/{cpc}/profiles{rest:(/.*)?}", self.cpc_forward)
        r.add_post("/api/cpcs/{cpc}/actions/{action}", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/auto_activation", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/iocds{rest:(/.*)?}", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/schedule{rest:(/.*)?}", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/profile_data{rest:(/.*)?}", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/activity_profiles{rest:(/.*)?}", self.cpc_forward)
        r.add_get("/api/cpcs/{cpc}/maxrates", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/storage-systems{rest:(/.*)?}", self.cpc_forward)
        r.add_get("/api/io-overview", self.io_overview)
        r.add_route("*", "/api/cpcs/{cpc}/tape-libraries{rest:(/.*)?}", self.cpc_forward)
        r.add_post("/api/cpcs/{cpc}/tape-libraries-mount", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/tape-automount", self.cpc_forward)
        r.add_route("*", "/api/cpcs/{cpc}/backups{rest:(/.*)?}", self.cpc_backup)
        r.add_post("/api/cpcs/{cpc}/restore", self.cpc_backup)
        self.backup.routes(r)
        self.shared.routes(r)
        self.ctc.routes(r)
        r.add_route("*", "/api/cpcs/{cpc}/media", self.media)
        r.add_route("*", "/api/cpcs/{cpc}/media/{name}", self.media)
        r.add_get("/api/cpcs/{cpc}/media/{name}/ins", self.media_ins)
        r.add_get("/soo/{se}", self.soo_redirect)
        r.add_route("*", "/soo/{se}/{path:.*}", self.soo)
        r.add_get("/api/se-definitions", self.list_defs)
        r.add_post("/api/se-definitions", self.add_def)
        r.add_delete("/api/se-definitions/{id}", self.remove_def)
        r.add_put("/api/se-definitions/{id}", self.change_def)
        r.add_get("/api/emulators", self.get_emulators)
        r.add_put("/api/emulators", self.put_emulators)
        r.add_get("/api/emulators/{index}/session", self.emulator_ws)
        r.add_get("/api/ws-api-settings", self.get_ws_api)
        r.add_put("/api/ws-api-settings", self.put_ws_api)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(self.cleanup)
        return app

    async def startup(self, app):
        self.http = aiohttp.ClientSession()
        for pid, _ in end_orphans(self.shared.dir):
            self.console.log_event("HMC", f"The Shared DASD Server's Hercules process (pid {pid}) was still running from an "
                                          "HMC that stopped without shutting down; it was ended")
        for d in self.config.data["se_definitions"]:
            self.start_link(d)
        if self.shared.cfg["autostart"] and self.shared.cfg["devices"]:
            try:
                await self.shared.start()
            except RuntimeError as e:
                await self.console.console_message("HMC0012E", f"The Shared DASD Server did not start: {e}")
        await self.wsapi.start()

    async def shutdown(self, app):
        """First, before the server waits for open connections to end: the
        Shared DASD Server's Hercules must not outlive the HMC."""
        await self.shared.stop()

    async def cleanup(self, app):
        await self.wsapi.stop()
        for link in self.links.values():
            link.task.cancel()
        await self.shared.stop()
        await self.http.close()

    async def get_ws_api(self, request):
        """Customize API Settings: the Web Services API."""
        self.console.require(request, "api_settings")
        return web.json_response(dict(self.wsapi.settings(), all_users=sorted(self.config.data.get("users", {}))))

    async def put_ws_api(self, request):
        user, _ = self.console.require(request, "api_settings")
        try:
            out = self.wsapi.set_settings(await request.json())
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        await self.wsapi.apply()
        self.console.log_security(user, "setting", f"Web Services API {'enabled' if out['enabled'] else 'disabled'}; "
                                  f"users {', '.join(out['users']) or 'none'}; addresses {', '.join(out['addresses']) or 'any'}", request)
        return web.json_response(dict(self.wsapi.settings(), all_users=sorted(self.config.data.get("users", {}))))

    async def setup(self, request):
        if self.console.configured:
            return web.json_response({"error": "This console is already set up"}, status=409)
        body = await request.json()
        common.check_setup_key(body)
        common.default_users(self.config, body.get("password", ""))
        self.config.data["console_name"] = str(body.get("console_name") or "HMC1").upper()[:16]
        self.config.save()
        self.console.log_event("SETUP", "Hardware Management Console set up")
        return web.json_response({"ok": True})

    async def list_cpcs(self, request):
        self.console.require(request)
        return web.json_response(self.cpc_list())

    async def forward(self, request):
        """Forward an image task to the SE that owns the CPC, after checking
        the HMC user's own roles."""
        rest = request.match_info["rest"]
        if rest.startswith("actions/"):
            task = ACTION_TASK.get(rest[8:])
            if not task:
                return web.json_response({"error": f"Unknown task {rest[8:]}"}, status=404)
        elif rest == "profile":
            task = "profiles" if request.method == "GET" else "customize_profiles"
        elif rest.startswith("osa/"):
            task = "osa_facilities"
        elif rest == "shadow" or rest.startswith("shadow/"):
            task = "shadow_files"
        elif rest == "hao":
            task = "osmsg" if request.method == "GET" else "automatic_operator"
        elif rest.startswith("messages"):
            task = "osmsg" if request.query.get("kind") == "os" else "hwmsg"
        elif rest == "dumps" or rest.startswith("dumps/"):
            task = "dumps"
        else:
            task = "details"
        user, _ = self.console.require(request, task)
        link, cpc_name = self.link_for(request.match_info["cpc"])
        dump = re.match(r"^dumps/([^/]+)/([^/]+)$", rest)
        if dump and request.method == "GET":
            self._ferrite_only(link)
            return await link.dump_part(request, request.match_info["image"], dump[1], dump[2], user)
        path = f"/api/cpcs/{cpc_name}/images/{request.match_info['image']}/{rest}"
        kw = {"params": dict(request.query)}
        if request.can_read_body:
            kw["json"] = await request.json()
        status, data = await link.request(request.method, path, user=user, **kw)
        if request.method != "GET" and status < 300:
            self.console.log_event(user, f"{request.method} {rest} on {cpc_name}.{request.match_info['image']}")
        return web.json_response(data, status=status)

    async def console_ws(self, request):
        """Integrated 3270 / ASCII console: the browser talks to this HMC, which
        relays to the SE that owns the image, which relays to Hercules."""
        kind = request.match_info["kind"]
        if kind not in ("3270", "ascii"):
            raise web.HTTPNotFound()
        user, _ = self.console.require(request, "console3270" if kind == "3270" else "consoleAscii")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        image = request.match_info["image"]
        ws = common.BrowserWebSocket(heartbeat=30, max_msg_size=1 << 20)
        await ws.prepare(request)
        await link.console(ws, cpc_name, image, kind, user)
        return ws

    # --------------------------------------------- configure 3270 emulators
    # The HMC Operations Guide: "This task configures the Hardware Management
    # Console to automatically start one or more 3270 emulator sessions when
    # the Hardware Management Console application starts.  ... When
    # configuring a 3270 emulator, you must specify the TCP/IP address of the
    # target system."  The HMC is the TN3270 client; the browser shows the
    # screen, as for the integrated 3270 console.  Only the configured host
    # addresses can be reached.

    def emulators(self) -> list:
        return self.config.data.setdefault("emulators", [])

    async def get_emulators(self, request):
        self.console.require(request, "emulators")
        return web.json_response({"emulators": self.emulators()})

    async def put_emulators(self, request):
        user, _ = self.console.require(request, "emulators")
        body = await request.json()
        out = []
        for e in body.get("emulators") or []:
            host = str(e.get("host", "")).strip()
            if not HOST_RE.match(host):
                return web.json_response({"error": f"{host or '(blank)'} is not a TCP/IP address or host name"}, status=400)
            try:
                port = int(e.get("port") or 23)
            except (TypeError, ValueError):
                port = 0
            if not 1 <= port <= 65535:
                return web.json_response({"error": f"The TCP port of {host} must be 1 to 65535"}, status=400)
            if any(x["host"].lower() == host.lower() and x["port"] == port for x in out):
                return web.json_response({"error": f"{host} port {port} is already in the list"}, status=400)
            out.append({"host": host, "port": port, "auto": bool(e.get("auto"))})
        if len(out) > 32:
            return web.json_response({"error": "At most 32 host addresses can be configured"}, status=400)
        self.config.data["emulators"] = out
        self.config.save()
        self.console.log_event(user, f"Configure 3270 Emulators: {len(out)} host address(es) saved")
        return web.json_response({"ok": True})

    async def emulator_ws(self, request):
        user, _ = self.console.require(request, "emulators")
        try:
            e = self.emulators()[int(request.match_info["index"])]
        except (ValueError, IndexError):
            raise web.HTTPNotFound(text='{"error":"No such 3270 emulator host"}', content_type="application/json")
        ws = common.BrowserWebSocket(heartbeat=30, max_msg_size=1 << 20)
        await ws.prepare(request)
        tel = TelnetConsole(e["port"], "3270", "", host=e["host"])
        try:
            await tel.connect()
        except Exception as ex:
            await ws.send_json({"type": "error", "text": f"Could not connect to {e['host']} port {e['port']}: {ex}"})
            await ws.close()
            return ws
        self.console.log_event(user, f"3270 emulator session started to {e['host']} port {e['port']}")
        await ws.send_json({"type": "connected", "host": e["host"], "port": e["port"]})

        async def from_host():
            try:
                async for data in tel.read():
                    await ws.send_bytes(data)
            except (ConnectionError, OSError):
                pass
            if not ws.closed:
                await ws.send_json({"type": "closed", "text": f"The host {e['host']} ended the session."})
                await ws.close()

        pump = asyncio.create_task(from_host())
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    await tel.send(msg.data)
        except (ConnectionError, OSError):
            pass
        finally:
            pump.cancel()
            tel.close()
        return ws

    # ------------------------------------------------ single object operations

    async def soo_redirect(self, request):
        raise web.HTTPFound(f"/soo/{request.match_info['se']}/")

    async def soo(self, request):
        """Single Object Operations: the HMC relays a Support Element's own
        workplace to its logged-on user.  The SE sees the HMC's API token and
        treats the session as that HMC user, with the user's HMC role; the
        browser talks only to the HMC, and no SE password is needed."""
        user, roles = self.console.identify(request)
        if not user:
            raise web.HTTPUnauthorized(text="Log on to the Hardware Management Console first.")
        if not common.permits(roles, "single_object"):
            raise web.HTTPForbidden(text="Your user ID is not authorized for Single Object Operations.")
        link = self.links.get(request.match_info["se"])
        if not link:
            raise web.HTTPNotFound(text="No such Support Element.")
        if not link.reachable:
            raise web.HTTPServiceUnavailable(text=f"No communication with the Support Element {link.d['name']}: {link.last_error}")
        self._herc_only(link)
        path = "/" + request.match_info["path"]
        headers = link.headers(user)
        headers["X-SOO-Role"] = ",".join(roles)
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self._soo_ws(request, link, path, headers)
        if path == "/":
            self.console.log_event(user, f"Single Object Operations started on {link.d.get('cpc_name') or link.d['name']}")
        # The HMC's own cookies are not passed on to the SE.
        return await self._relay(request, link, path, user, headers)

    @staticmethod
    def _herc_only(link):
        """Tasks that pass on HERC-SE's own requests as they are."""
        if link.kind != "hercules":
            raise web.HTTPNotImplemented(
                text=json.dumps({"error": f"This task is not available for {link.d.get('cpc_name') or link.d['name']}: "
                                          "its Support Element is a Ferrite SE"}), content_type="application/json")

    @staticmethod
    def _ferrite_only(link):
        if link.kind != "ferrite":
            raise web.HTTPNotImplemented(
                text=json.dumps({"error": f"This task is not available for {link.d.get('cpc_name') or link.d['name']}: "
                                          "it is a task of a Ferrite Support Element"}), content_type="application/json")

    async def _relay(self, request, link, path, user, headers=None):
        """Pass a request to an SE and its answer back, streaming both ways so
        that large media files are not held in memory."""
        if link.kind == "ferrite":
            return await link.relay(request, path, user)
        url, headers = link.base + path, headers or link.headers(user)
        if request.content_type and request.can_read_body:
            headers["Content-Type"] = request.content_type
        if request.content_length is not None:
            headers["Content-Length"] = str(request.content_length)
        body = request.content if request.can_read_body else None
        async with self.http.request(request.method, url, params=dict(request.query), headers=headers,
                                     data=body, allow_redirects=False,
                                     timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600)) as resp:
            out = web.StreamResponse(status=resp.status)
            for h in ("Content-Type", "Content-Length", "Content-Disposition", "Cache-Control", "Last-Modified", "ETag"):
                if h in resp.headers:
                    out.headers[h] = resp.headers[h]
            await out.prepare(request)
            async for chunk in resp.content.iter_chunked(1 << 20):
                await out.write(chunk)
            await out.write_eof()
            return out

    async def console_info(self, request):
        """View Console Information: this HMC's code level, and the Support
        Elements it manages with theirs."""
        self.console.require(request, "console_info")
        info = common.console_info(self.console)

        async def se(d):
            link = self.links.get(d["id"])
            row = {"name": d["name"], "cpc": d.get("cpc_name", ""), "url": d["url"],
                   "communicating": bool(link and link.reachable), "version": ""}
            if row["communicating"] and link.kind == "ferrite":
                row["version"] = f"Ferrite {link.version.get('ferrite', '')}"
            elif row["communicating"]:
                try:
                    async with self.http.get(link.base + "/api/session", timeout=aiohttp.ClientTimeout(total=3)) as r:
                        version = (await r.json()).get("version", "")
                        row["version"] = f"HERC-SE {version}" if version else ""
                except Exception:
                    pass
            return row
        info["support_elements"] = list(await asyncio.gather(*(se(d) for d in self.config.data["se_definitions"])))
        return web.json_response(info)

    async def sysinfo(self, request):
        """System Information for a CPC, from its SE."""
        user, _ = self.console.require(request, "system_info")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        if link.kind == "ferrite":
            status, data = await link.request("GET", f"/api/cpcs/{cpc_name}/sysinfo", user=user)
            return web.json_response(data, status=status)
        return await self._relay(request, link, f"/api/cpcs/{cpc_name}/sysinfo", user)

    async def cpc_forward(self, request):
        """CPC tasks on the SE that owns the CPC: reset profiles, the CPC's
        activation profile, Activate, Deactivate and Power-on reset of the
        CPC, its Automatic Activation setting, its scheduled operations,
        Export/Import Profile Data, its system activity profiles and the
        partitions' peak rates, and its storage systems and tape libraries
        (Hercules extensions)."""
        if "action" in request.match_info:
            action = request.match_info["action"]
            task = {"activate": "activate", "deactivate": "deactivate", "power_on_reset": "power_on_reset"}.get(action)
            if not task:
                return web.json_response({"error": f"Unknown task {action}"}, status=404)
            rest = "actions/" + action
        elif request.path.endswith("/auto_activation"):
            task, rest = "auto_activation", "auto_activation"
        elif re.match(r"^/api/cpcs/[^/]+/schedule(/|$)", request.path):
            task, rest = "scheduled_operations", "schedule" + request.match_info.get("rest", "")
        elif re.match(r"^/api/cpcs/[^/]+/iocds(/|$)", request.path):
            task, rest = "io_config", "iocds" + request.match_info.get("rest", "")
        elif re.match(r"^/api/cpcs/[^/]+/profile_data(/|$)", request.path):
            task, rest = "profile_data", "profile_data" + request.match_info.get("rest", "")
        elif re.match(r"^/api/cpcs/[^/]+/activity_profiles(/|$)", request.path):
            task = "activity" if request.method == "GET" else "customize_profiles"
            rest = "activity_profiles" + request.match_info.get("rest", "")
        elif request.path.endswith("/maxrates"):
            task, rest = "activity", "maxrates"
        elif re.match(r"^/api/cpcs/[^/]+/storage-systems(/|$)", request.path):
            task = "storage_systems" if request.method == "GET" else "storage_systems_change"
            rest = "storage-systems" + request.match_info.get("rest", "")
        elif request.path.endswith("/tape-libraries-mount"):
            task, rest = "mount_media", "tape-libraries-mount"
        elif request.path.endswith("/tape-automount"):
            task = "tape_libraries" if request.method == "GET" else "tape_libraries_change"
            rest = "tape-automount"
        elif re.match(r"^/api/cpcs/[^/]+/tape-libraries(/|$)", request.path):
            # the SE checks the same tasks: a library's volumes are for Mount Media,
            # a library request for viewers, the rest changes the definitions
            rest = "tape-libraries" + request.match_info.get("rest", "")
            task = ("mount_media" if rest.endswith("/volumes") else "tape_libraries" if request.method == "GET"
                    or rest.endswith("/request") else "tape_libraries_change")
        else:
            task = "profiles" if request.method == "GET" else "customize_profiles"
            rest = "profiles" + request.match_info.get("rest", "")
        user, _ = self.console.require(request, task)
        link, cpc_name = self.link_for(request.match_info["cpc"])
        kw = {}
        if request.can_read_body:
            kw["json"] = await request.json()
        status, data = await link.request(request.method, f"/api/cpcs/{cpc_name}/{rest}", user=user, **kw)
        if request.method != "GET" and status < 300:
            self.console.log_event(user, f"{request.method} {rest} on {cpc_name}")
        return web.json_response(data, status=status)

    async def io_overview(self, request):
        """I/O Subsystems (Hercules extension): the storage systems and tape
        libraries of every CPC, from their SEs, one row per subsystem (by its
        console's address) with the CPCs attached to it."""
        user, roles = self.console.require(request)
        if not (common.permits(roles, "storage_systems") or common.permits(roles, "tape_libraries")):
            raise web.HTTPForbidden(text='{"error":"Your user ID is not authorized for this task"}', content_type="application/json")
        jobs, notes = [], []
        for link in self.links.values():
            if not link.reachable:
                notes.append(f"{link.d['name']}: no communication with its Support Element")
                continue
            if link.kind != "hercules":
                notes.append(f"{link.d['name']}: a Ferrite Support Element has no storage systems or tape libraries")
                continue
            for cpc in link.cpcs:
                for what in ("storage-systems", "tape-libraries"):
                    jobs.append((cpc["name"], what, link.request("GET", f"/api/cpcs/{cpc['name']}/{what}", user=user)))
        results = await asyncio.gather(*(j[2] for j in jobs), return_exceptions=True)
        storage, tape = {}, {}
        for (cpc, what, _), r in zip(jobs, results):
            if isinstance(r, Exception) or r[0] != 200 or not isinstance(r[1], list):
                if not isinstance(r, Exception) and r[0] == 403:
                    continue
                notes.append(f"{cpc}: its {what.replace('-', ' ')} could not be read")
                continue
            for x in r[1]:
                if what == "storage-systems":
                    row = storage.setdefault(x["url"], {"url": x["url"], "image_id": x.get("image_id"), "label": x.get("label"),
                                                        "system_name": x.get("system_name"), "attached": []})
                    row["image_id"] = row["image_id"] or x.get("image_id")
                    row["attached"].append({"cpc": cpc, "name": x["name"], "connected": x["connected"], "error": x.get("error", ""),
                                            "volumes": len(x.get("volumes") or []), "tunnels": x.get("tunnels", 0)})
                else:
                    row = tape.setdefault(x["url"], {"url": x["url"], "library": x.get("library"), "library_id": x.get("library_id"),
                                                     "attached": [], "scratch": None, "volumes": x.get("volumes")})
                    row["library"] = row["library"] or x.get("library")
                    cats = x.get("categories") or {}
                    if cats:
                        row["scratch"] = sum(c.get("free", 0) for c in cats.values() if c.get("scratch"))
                    row["attached"].append({"cpc": cpc, "name": x["name"], "connected": x["connected"], "error": x.get("error", ""),
                                            "mounted": len(x.get("mounted") or [])})
        return web.json_response({"storage": sorted(storage.values(), key=lambda r: r["url"]),
                                  "tape": sorted(tape.values(), key=lambda r: r["url"]), "notes": notes})

    async def cpc_backup(self, request):
        """Backup Critical Data and Restore Critical Data of a CPC: the SE
        keeps the backups; downloads and uploads are streamed through."""
        restore = request.path.endswith("/restore")
        user, _ = self.console.require(request, "restore_critical" if restore else "backup_critical")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        path = f"/api/cpcs/{cpc_name}/" + ("restore" if restore else "backups" + request.match_info.get("rest", ""))
        if request.method != "GET":
            self.console.log_event(user, f"{request.method} {path.split('/', 4)[-1]} on {cpc_name}")
        return await self._relay(request, link, path, user)

    async def sioc(self, request):
        """System Input/Output Configuration Analyzer data for a CPC, from its SE."""
        user, _ = self.console.require(request, "sioc")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        return await self._relay(request, link, f"/api/cpcs/{cpc_name}/sioc", user)

    async def media(self, request):
        """A CPC's media library, kept on its SE: list, upload, download,
        create and delete files there."""
        if request.method == "GET" and "name" not in request.match_info:
            user, roles = self.console.require(request)
            if not (common.permits(roles, "media_library") or common.permits(roles, "mount_media")):
                raise web.HTTPForbidden(text='{"error":"Your user ID is not authorized for the media library"}',
                                        content_type="application/json")
        else:
            user, _ = self.console.require(request, "media_library")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        path = f"/api/cpcs/{cpc_name}/media"
        if "name" in request.match_info:
            path += "/" + request.match_info["name"]
        if request.method in ("PUT", "POST", "DELETE"):
            self.console.log_event(user, f"{request.method} media {request.match_info.get('name', '')} on {cpc_name}")
        return await self._relay(request, link, path, user)

    async def media_ins(self, request):
        """The software (.ins files) on a media library file, for Load from
        Removable Media or Server."""
        user, _ = self.console.require(request, "load_media")
        link, cpc_name = self.link_for(request.match_info["cpc"])
        path = f"/api/cpcs/{cpc_name}/media/{request.match_info['name']}/ins"
        return await self._relay(request, link, path, user)

    async def _soo_ws(self, request, link, path, headers):
        ws = common.BrowserWebSocket(heartbeat=30)
        await ws.prepare(request)
        url = re.sub(r"^http", "ws", link.base) + path
        try:
            async with self.http.ws_connect(url, headers=headers, params=dict(request.query), heartbeat=30) as up:
                async def relay(src, dst):
                    async for m in src:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            await dst.send_str(m.data)
                        elif m.type == aiohttp.WSMsgType.BINARY:
                            await dst.send_bytes(m.data)
                        else:
                            break
                tasks = [asyncio.create_task(relay(ws, up)), asyncio.create_task(relay(up, ws))]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in tasks:
                    t.cancel()
        except aiohttp.ClientError:
            pass
        await ws.close()
        return ws

    async def list_defs(self, request):
        self.console.require(request)
        return web.json_response([
            {"id": d["id"], "name": d["name"], "url": d["url"], "cpc_name": d.get("cpc_name", ""),
             "kind": d.get("kind", "hercules"), "reachable": self.links[d["id"]].reachable if d["id"] in self.links else False,
             "error": self.links[d["id"]].last_error if d["id"] in self.links else ""}
            for d in self.config.data["se_definitions"]])

    async def add_def(self, request):
        user, _ = self.console.require(request, "add_object")
        body = await request.json()
        url = str(body.get("url", "")).strip().rstrip("/")
        token = str(body.get("token", "")).strip()
        if not re.match(r"^https?://[^\s/]+(:\d+)?$", url):
            return web.json_response({"error": "Give the SE address as http://host:port"}, status=400)
        kind = "ferrite" if await ferrite.detect(self.http, url) else "hercules"
        if kind == "hercules" and not token:
            return web.json_response({"error": "Give the API token of the Support Element, or check its address: "
                                               "no Ferrite SE answered there"}, status=400)
        # Check the definition before saving it.
        probe = make_link(self, {"id": "probe", "name": "", "url": url, "token": token, "kind": kind})
        await probe.refresh()
        if not probe.reachable:
            return web.json_response({"error": f"Could not reach the Support Element at {url}: "
                                                   + ("it refused the API token" if probe.last_error == "Not logged on" else probe.last_error)}, status=400)
        cpc_name = probe.cpcs[0]["name"] if probe.cpcs else ""
        for d in self.config.data["se_definitions"]:
            if d["url"] == url:
                return web.json_response({"error": "That Support Element is already defined"}, status=409)
        d = {"id": uuid.uuid4().hex[:8], "name": str(body.get("name") or cpc_name or url)[:16].upper(),
             "url": url, "token": token, "kind": kind, "cpc_name": cpc_name, "added": time.time()}
        self.config.data["se_definitions"].append(d)
        self.config.save()
        self.start_link(d)
        self.console.log_event(user, f"Added object definition for CPC {cpc_name} ({url})")
        await asyncio.sleep(0.5)
        await self.publish_inventory()
        return web.json_response({"ok": True, "cpc": cpc_name})

    async def change_def(self, request):
        """Change Object Definition: a defined CPC's Support Element address,
        API token (blank keeps it) or name.  The new address must reach the
        same CPC: another CPC is a new definition (Add Object Definition).
        The definition keeps its id, so groups and selections stay."""
        user, _ = self.console.require(request, "change_object")
        d = next((x for x in self.config.data["se_definitions"] if x["id"] == request.match_info["id"]), None)
        if not d:
            return web.json_response({"error": "No such object definition"}, status=404)
        body = await request.json()
        url = str(body.get("url") or d["url"]).strip().rstrip("/")
        token = str(body.get("token") or "").strip() or d["token"]
        name = str(body.get("name") or d["name"]).strip()[:16].upper()
        if not re.match(r"^https?://[^\s/]+(:\d+)?$", url):
            return web.json_response({"error": "Give the SE address as http://host:port"}, status=400)
        if any(x["url"] == url and x is not d for x in self.config.data["se_definitions"]):
            return web.json_response({"error": "Another definition has that Support Element address"}, status=409)
        kind = d.get("kind", "hercules")
        if url != d["url"] or token != d["token"]:
            kind = "ferrite" if await ferrite.detect(self.http, url) else "hercules"
            probe = make_link(self, {"id": "probe", "name": "", "url": url, "token": token, "kind": kind})
            await probe.refresh()
            if not probe.reachable:
                return web.json_response({"error": f"Could not reach the Support Element at {url}: "
                                                   + ("it refused the API token" if probe.last_error == "Not logged on" else probe.last_error)}, status=400)
            cpc_name = probe.cpcs[0]["name"] if probe.cpcs else ""
            if d.get("cpc_name") and cpc_name != d["cpc_name"]:
                return web.json_response({"error": f"The Support Element at {url} manages CPC {cpc_name or '?'}, not "
                                                   f"{d['cpc_name']}. Use Add Object Definition for another CPC."}, status=409)
        changes = [w for w, old, new in (("address", d["url"], url), ("API token", d["token"], token), ("name", d["name"], name)) if old != new]
        if not changes:
            return web.json_response({"ok": True, "changed": []})
        d.update(url=url, token=token, name=name, kind=kind)
        self.config.save()
        link = self.links.pop(d["id"], None)
        if link and link.task:
            link.task.cancel()
        self.start_link(d)
        self.console.log_event(user, f"Changed the object definition of CPC {d.get('cpc_name')}: {', '.join(changes)}"
                                     + (f" (now {url})" if "address" in changes else ""))
        await asyncio.sleep(0.5)
        await self.publish_inventory()
        return web.json_response({"ok": True, "changed": changes})

    async def remove_def(self, request):
        user, _ = self.console.require(request, "remove_object")
        id_ = request.match_info["id"]
        defs = self.config.data["se_definitions"]
        self.config.data["se_definitions"] = [d for d in defs if d["id"] != id_]
        self.config.save()
        link = self.links.pop(id_, None)
        if link:
            link.task.cancel()
            await self.shared.withdraw(link)
            await self.ctc.withdraw(link)
        self.console.log_event(user, f"Removed object definition {id_}")
        await self.publish_inventory()
        return web.json_response({"ok": True})


def main():
    ap = argparse.ArgumentParser(description="Hardware Management Console for Hercules Support Elements")
    ap.add_argument("--config", default=os.path.expanduser("~/.hmcse/hmc_config.json"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9960)
    ap.add_argument("--ws-api-port", type=int, default=6794, help="port of the Web Services API (HTTPS), when it is "
                    "enabled in Customize API Settings (default 6794, as on a real HMC)")
    ap.add_argument("--ws-api-cert", help="certificate (PEM) of the Web Services API; default: a self-signed one "
                    "made next to the configuration file")
    ap.add_argument("--ws-api-key", help="private key (PEM) of --ws-api-cert")
    ap.add_argument("--restore", metavar="FILE", help="restore a Backup Critical Console Data archive "
                    "and exit, as after the HMC's disk was replaced; then start it as usual")
    args = ap.parse_args()
    if args.restore:
        sys.exit(backup.restore_cli(args.restore, "hmc", args.config, None))
    hmc = HMC(args.config, "none")
    hmc.wsapi.port, hmc.wsapi.host = args.ws_api_port, args.host
    hmc.wsapi.cert, hmc.wsapi.key = args.ws_api_cert, args.ws_api_key or args.ws_api_cert
    common.announce_setup(hmc.console)
    common.run(hmc.build_app(), args.host, args.port)


if __name__ == "__main__":
    main()
