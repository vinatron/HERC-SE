"""HMC Web Services API (HMC 2.14.1, API version 2.37), for the HMC's CPCs
in classic (PR/SM) mode.

The API of the Hardware Management Console Web Services API reference
(SC27-2637-01): HTTPS on port 6794, JSON bodies, an API session per logon
(X-API-Session header), asynchronous operations as jobs (/api/jobs), and the
standard error body (http-status, reason, message, request-method,
request-uri).  It is served beside the HMC's own interface and is off until
the Access Administrator or system programmer turns it on in Customize API
Settings, which also lists the users who may use it (as the real task does)
and the client addresses allowed to connect.

What is provided:

* General: Query API Version, Logon, Logoff, Get Notification Topics (the
  topic names; there is no JMS message broker), Query Job Status, Delete
  Completed Job Status, Cancel Job (a job cannot be canceled).
* Console: Get Console Properties, List Permitted Logical Partitions, the
  console's hardware messages.
* CPC: List CPC Objects, Get CPC Properties, Activate CPC, Deactivate CPC,
  the reset, image and load activation profiles (list and get; a load
  profile is an image profile's load settings).
* Logical partition: List Logical Partitions of CPC, Get Logical Partition
  Properties, Activate, Deactivate, Load, Start, Stop, Reset Normal, Reset
  Clear, PSW Restart, Send OS Command, List OS Messages, Get hardware
  messages.

Object ids are UUIDs derived from the SE and CPC (and partition) names, so
they stay the same across restarts.  Each operation is checked against the
user's roles as the HMC's own tasks are, and is performed on the SE as that
user.
"""
import asyncio
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import time
import uuid

from aiohttp import web

from . import __version__
from .common import check_password, permits, user_roles

API_MAJOR, API_MINOR = 2, 37
HMC_VERSION = "2.14.1"
SE_VERSION = "2.14.1"
DEFAULT_PORT = 6794
NS = uuid.UUID("6b1c8f8e-5c5b-4c6e-9a77-2d3f6a0e9c11")
SESSION_IDLE = 24 * 3600
JOB_KEEP = 4 * 3600


class ApiError(Exception):
    def __init__(self, status: int, reason: int, message: str):
        super().__init__(message)
        self.status, self.reason, self.message = status, reason, message


def oid(kind: str, key: str) -> str:
    return str(uuid.uuid5(NS, f"{kind}:{key}"))


def ms(t: float | None = None) -> int:
    return int((time.time() if t is None else t) * 1000)


# Status values of the data model.
CPC_STATUS = {"Operating": "operating", "Not operating": "not-operating", "Exceptions": "exceptions",
              "No communication": "communications-not-active"}
LPAR_STATUS = {"Operating": "operating", "Not activated": "not-activated", "Activating": "not-activated",
               "Deactivating": "operating", "Loading": "operating", "Stopping": "operating",
               "Not operating": "not-operating", "Stopped CPs": "not-operating",
               "Disabled wait": "exceptions", "Check stopped": "exceptions"}
MODES = {"ESA/390": "esa390", "ESA/390 TPF": "esa390tpf", "Coupling facility": "coupling-facility",
         "Linux only": "linux", "z/VM": "zvm", "General": "general"}

# Logical partition operations: (task, SE action, asynchronous).
LPAR_OPS = {
    "activate": ("activate", "activate"), "deactivate": ("deactivate", "deactivate"),
    "load": ("load", "load"), "start": ("start_all", "start_all"), "stop": ("stop_all", "stop_all"),
    "reset-normal": ("reset_normal", "reset_normal"), "reset-clear": ("reset_clear", "reset_clear"),
    "psw-restart": ("psw_restart", "psw_restart"),
}
# Operations that, on an operating partition, need force (else the job fails, 500/263).
NEED_FORCE = {"deactivate", "load", "reset-normal", "reset-clear"}


class WebServicesAPI:
    def __init__(self, hmc):
        self.hmc = hmc
        self.sessions: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.runner = None
        self.port = DEFAULT_PORT
        self.host = "0.0.0.0"
        self.cert = self.key = None
        self.error = ""
        self._seq = 0
        self._waits: dict[tuple, asyncio.Future] = {}   # SE events a job waits for

    # ------------------------------------------------------------ settings
    @property
    def cfg(self) -> dict:
        c = self.hmc.config.data.setdefault("ws_api", {})
        c.setdefault("enabled", False)
        c.setdefault("users", [])
        c.setdefault("addresses", [])
        return c

    def settings(self) -> dict:
        return {"enabled": self.cfg["enabled"], "users": list(self.cfg["users"]), "addresses": list(self.cfg["addresses"]),
                "port": self.port, "running": self.runner is not None, "error": self.error,
                "sessions": [{"user": s["user"], "since": s["since"], "address": s["address"]} for s in self.sessions.values()]}

    def set_settings(self, body: dict) -> dict:
        users = self.hmc.config.data.get("users", {})
        names = [str(u).upper() for u in body.get("users", self.cfg["users"])]
        unknown = [u for u in names if u not in users]
        if unknown:
            raise ValueError(f"No such user ID: {unknown[0]}")
        addrs = [str(a).strip() for a in body.get("addresses", self.cfg["addresses"]) if str(a).strip()]
        for a in addrs:
            try:
                ipaddress.ip_network(a, strict=False)
            except ValueError:
                raise ValueError(f"Not an IP address or network: {a}")
        self.cfg.update(enabled=bool(body.get("enabled", self.cfg["enabled"])), users=sorted(set(names)), addresses=addrs)
        self.hmc.config.save()
        # sessions of users no longer allowed end at once
        for sid, s in list(self.sessions.items()):
            if s["user"] not in self.cfg["users"] or not self.cfg["enabled"]:
                self.sessions.pop(sid, None)
        return self.settings()

    # ------------------------------------------------------------ listener
    def _ssl(self) -> ssl.SSLContext:
        cert, key = self.cert, self.key
        if not cert:
            base = os.path.dirname(os.path.abspath(self.hmc.config.path))
            cert, key = os.path.join(base, "ws-api-cert.pem"), os.path.join(base, "ws-api-key.pem")
            if not (os.path.exists(cert) and os.path.exists(key)):
                # A self-signed certificate, as an HMC has until one is
                # assigned in Certificate Management.
                name = socket.gethostname()
                r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                                    "-subj", f"/CN={name}", "-addext", f"subjectAltName=DNS:{name},DNS:localhost,IP:127.0.0.1",
                                    "-keyout", key, "-out", cert], capture_output=True, text=True)
                if r.returncode:
                    raise RuntimeError("openssl could not make the API's certificate: " + (r.stderr.strip().splitlines() or ["?"])[-1])
                os.chmod(key, 0o600)
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        return ctx

    async def start(self):
        if self.runner or not self.cfg["enabled"]:
            return
        try:
            app = web.Application(middlewares=[self.middleware], client_max_size=64 * 1024)
            self.routes(app.router)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, self.host, self.port, ssl_context=self._ssl()).start()
            self.runner, self.error = runner, ""
            self.hub_listen(True)
        except Exception as e:      # noqa: BLE001 - reported in Customize API Settings
            self.error = str(e) or type(e).__name__
            await self.hmc.console.console_message("HMC0020E", f"The Web Services API did not start on port {self.port}: {self.error}")

    async def stop(self):
        if self.runner:
            self.hub_listen(False)
            await self.runner.cleanup()
            self.runner = None
        self.sessions.clear()

    async def apply(self):
        await self.stop()
        await self.start()

    def hub_listen(self, on: bool):
        (self.hmc.console.hub.listeners.add if on else self.hmc.console.hub.listeners.discard)(self._event)

    # ------------------------------------------------------- request frame
    @web.middleware
    async def middleware(self, request, handler):
        self._seq += 1
        rid = f"Sx{self._seq} Rx0"
        try:
            if self.cfg["addresses"] and not self._address_ok(request.remote):
                raise ApiError(403, 0, "Connections from this address are not allowed (Customize API Settings)")
            resp = await handler(request)
        except ApiError as e:
            resp = self._error(request, e.status, e.reason, e.message)
        except web.HTTPMethodNotAllowed:
            resp = self._error(request, 405, 0, f"The {request.method} method is not valid for this URI")
        except web.HTTPNotFound:
            resp = self._error(request, 404, 1, "The URI does not designate an extant resource")
        except json.JSONDecodeError:
            resp = self._error(request, 400, 9, "The request body is not a well-formed JSON document")
        except web.HTTPRequestEntityTooLarge:
            resp = self._error(request, 413, 0, "The request body is too large")
        except Exception as e:      # noqa: BLE001
            resp = self._error(request, 500, 0, f"Internal error: {e}")
        resp.headers["X-Request-Id"] = rid
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Server"] = f"HERC-SE HMC API web server / {__version__}"
        return resp

    def _address_ok(self, remote: str | None) -> bool:
        try:
            ip = ipaddress.ip_address((remote or "").split("%")[0])
        except ValueError:
            return False
        return any(ip in ipaddress.ip_network(a, strict=False) for a in self.cfg["addresses"])

    def _error(self, request, status: int, reason: int, message: str):
        body = {"http-status": status, "reason": reason, "message": message,
                "request-method": request.method, "request-uri": request.path_qs}
        s = self.sessions.get(request.headers.get("X-API-Session", ""))
        if s:
            body["request-authenticated-as"] = s["user"]
        return json_response(body, status)

    def session(self, request) -> dict:
        sid = request.headers.get("X-API-Session")
        if not sid:
            raise ApiError(403, 4, "The request requires an API session: no X-API-Session header")
        s = self.sessions.get(sid)
        now = time.time()
        if not s or now - s["last"] > SESSION_IDLE:
            self.sessions.pop(sid, None)
            raise ApiError(403, 5, "The X-API-Session header does not designate a valid API session")
        s["last"] = now
        return s

    def require(self, request, task: str | None = None) -> dict:
        s = self.session(request)
        if task and not permits(s["roles"], task):
            raise ApiError(403, 1, "The API user is not authorized to perform this operation")
        return s

    async def body(self, request, allowed: set, required: set = frozenset()) -> dict:
        if not request.can_read_body:
            if required:
                raise ApiError(400, 3, "A request body is required")
            return {}
        data = await request.json()
        if not isinstance(data, dict):
            raise ApiError(400, 9, "The request body must be a JSON object")
        extra = set(data) - set(allowed)
        if extra:
            raise ApiError(400, 6, f"Unrecognized field in the request body: {sorted(extra)[0]}")
        missing = set(required) - set(data)
        if missing:
            raise ApiError(400, 5, f"A required field is missing from the request body: {sorted(missing)[0]}")
        return data

    @staticmethod
    def query_props(request) -> set | None:
        p = request.query.get("properties")
        return {x.strip() for x in p.split(",") if x.strip()} if p else None

    @staticmethod
    def name_filter(request):
        pat = request.query.get("name")
        if pat is None:
            return lambda n: True
        try:
            rx = re.compile(pat)
        except re.error:
            raise ApiError(400, 14, "The name query parameter is not a valid regular expression")
        return lambda n: bool(rx.fullmatch(n or ""))

    # ------------------------------------------------------------- objects
    def cpcs(self) -> list[tuple[str, dict]]:
        return [(oid("cpc", c["id"]), c) for c in self.hmc.cpc_list()]

    def cpc(self, cpc_id: str) -> dict:
        for i, c in self.cpcs():
            if i == cpc_id:
                return c
        raise ApiError(404, 1, "The object ID in the URI does not designate an existing CPC object")

    def lpars(self, cpc: dict | None = None) -> list[tuple[str, dict, dict]]:
        out = []
        for c in [cpc] if cpc else [c for _, c in self.cpcs()]:
            for img in c.get("images", []):
                out.append((oid("lpar", f"{c['id']}/{img['name']}"), c, img))
        return out

    def lpar(self, lpar_id: str) -> tuple[dict, dict]:
        for i, c, img in self.lpars():
            if i == lpar_id:
                return c, img
        raise ApiError(404, 1, "The object ID in the URI does not designate an existing Logical Partition object")

    def cpc_uri(self, c) -> str:
        return "/api/cpcs/" + oid("cpc", c["id"])

    def lpar_uri(self, c, img) -> str:
        return "/api/logical-partitions/" + oid("lpar", f"{c['id']}/{img['name']}")

    def cpc_props(self, c: dict) -> dict:
        status = CPC_STATUS.get(c.get("status", ""), "not-operating")
        return {
            "object-uri": self.cpc_uri(c), "object-id": oid("cpc", c["id"]), "parent": "/api/console", "class": "cpc",
            "name": c["name"], "description": f"{c.get('type', '')}-{c.get('model', '')} (Hercules)".strip("-"),
            "status": status, "has-unacceptable-status": status != "operating", "acceptable-status": ["operating"],
            "is-locked": False, "dpm-enabled": False, "se-version": SE_VERSION, "iml-mode": "lpar",
            "machine-type": c.get("type", ""), "machine-model": c.get("model", ""),
            "machine-serial-number": c.get("serial", ""), "cpc-serial-number": c.get("serial", ""),
            "last-used-activation-profile": c.get("last_reset_profile", ""),
            "next-activation-profile-name": c.get("activation_profile", ""),
            "last-used-iocds": c.get("iocds", ""), "auto-start-list": [],
            "is-ensemble-member": False, "management-enablement-level": None,
            "processor-count-general-purpose": sum(int((i.get("processors") or {}).get("CP", [i.get("numcpu", 0), 0])[0] or 0)
                                                   for i in c.get("images", [])),
            "has-hardware-messages": False,
        }

    def lpar_props(self, c: dict, img: dict) -> dict:
        st = img.get("status", "Not activated")
        status = LPAR_STATUS.get(st, "not-operating")
        active = img.get("state", "not_activated") != "not_activated"
        procs = img.get("processors") or {}
        n = lambda t: int((procs.get(t) or [0, 0])[0] or 0)      # noqa: E731
        return {
            "object-uri": self.lpar_uri(c, img), "object-id": oid("lpar", f"{c['id']}/{img['name']}"),
            "parent": self.cpc_uri(c), "class": "logical-partition", "name": img["name"],
            "description": img.get("description", ""), "status": status,
            "has-unacceptable-status": status != "operating", "acceptable-status": ["operating"],
            "activation-mode": MODES.get(img.get("mode", ""), "general") if active else "not-set",
            "next-activation-profile-name": img["name"], "last-used-activation-profile": img["name"] if active else "",
            "os-name": "", "os-type": "", "os-level": "", "sysplex-name": None,
            "has-operating-system-messages": active,
            "partition-number": None, "partition-identifier": None,
            "initial-processing-weight": 10, "initial-processing-weight-capped": False,
            "workload-manager-enabled": False,
            "number-general-purpose-processors": n("CP") or int(img.get("numcpu") or 0),
            "number-ziip-processors": n("zIIP"), "number-aap-processors": n("zAAP"),
            "number-ifl-processors": n("IFL"), "number-icf-processors": n("ICF"),
            "initial-central-storage": int(img.get("mainsize") or 0),
            "current-central-storage": int(img.get("mainsize") or 0) if active else 0,
            "last-used-load-address": None, "last-used-load-parameter": None,
            "storage-element-type": "central",
        }

    @staticmethod
    def pick(props: dict, wanted: set | None) -> dict:
        if not wanted:
            return props
        return {k: v for k, v in props.items() if k in wanted}

    # --------------------------------------------------------------- jobs
    def new_job(self, s: dict, coro) -> str:
        jid = str(uuid.uuid4())
        job = {"status": "running", "user": s["user"], "created": time.time()}
        self.jobs[jid] = job

        async def run():
            try:
                code, reason, results = await coro
            except ApiError as e:
                code, reason, results = e.status, e.reason, {"message": e.message}
            except Exception as e:      # noqa: BLE001
                code, reason, results = 500, 263, {"message": str(e) or type(e).__name__}
            job.update(status="complete", code=code, reason=reason, results=results, ended=time.time())

        asyncio.create_task(run())
        # forget old jobs
        for k, j in list(self.jobs.items()):
            if j.get("ended") and time.time() - j["ended"] > JOB_KEEP:
                self.jobs.pop(k, None)
        return jid

    def job_response(self, jid: str):
        return json_response({"job-uri": f"/api/jobs/{jid}"}, 202)

    # The results of a load, and of a CPC's activation, arrive as events
    # from the SE (load, cpctask).
    def _event(self, event: dict):
        kind = event.get("type")
        if kind == "load":
            key = ("load", event.get("se"), event.get("cpc"), event.get("image"), event.get("id"))
        elif kind == "cpctask" and event.get("done"):
            key = ("cpctask", event.get("se"), event.get("cpc"), None, event.get("id"))
        else:
            return
        fut = self._waits.pop(key, None)
        if fut and not fut.done():
            fut.set_result(event)

    def wait_for(self, key: tuple) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._waits[key] = fut
        return fut

    async def se_action(self, s: dict, c: dict, img: dict | None, action: str, body: dict | None = None):
        link, cpc_name = self.link(c)
        path = f"/api/cpcs/{cpc_name}/images/{img['name']}/actions/{action}" if img else f"/api/cpcs/{cpc_name}/actions/{action}"
        status, data = await link.request("POST", path, user=s["user"], json=body or {})
        return status, data, link

    def link(self, c: dict):
        try:
            return self.hmc.link_for(c["id"])
        except web.HTTPException:
            raise ApiError(409, 1, f"The HMC is not communicating with the Support Element of CPC {c['name']}")

    async def lpar_job(self, s, c, img, op: str, body: dict):
        task, action = LPAR_OPS[op]
        st = LPAR_STATUS.get(img.get("status", ""), "not-operating")
        if op in NEED_FORCE and st == "operating" and not body.get("force"):
            return 500, 263, {"message": f"The logical partition {img['name']} is operating: the operation needs force"}
        if op != "activate" and img.get("state") == "not_activated":
            return 500, 263, {"message": f"The logical partition {img['name']} is not activated"}
        if op == "activate" and img.get("state") != "not_activated" and not body.get("force"):
            return 204, None, None      # already active: nothing to do
        se_body = {}
        if op == "load":
            addr = str(body.get("load-address") or "").upper()
            if not addr:
                return 500, 263, {"message": "No load address: give load-address (HERC-SE keeps no last-used load address)"}
            se_body = {"address": addr[-4:].rjust(4, "0"), "loadparm": body.get("load-parameter", ""),
                       "clear": body.get("clear-indicator", True), "store_status": body.get("store-status-indicator", False),
                       "timeout": body.get("timeout", 60)}
        status, data, link = await self.se_action(s, c, img, action, se_body)
        if status >= 300:
            return 500, 263, {"message": (data or {}).get("error", f"HTTP {status}") if isinstance(data, dict) else str(data)}
        if op == "load" and isinstance(data, dict) and data.get("load"):
            fut = self.wait_for(("load", link.d["id"], c["name"], img["name"], data["load"]))
            try:
                ev = await asyncio.wait_for(fut, int(se_body["timeout"]) + 30)
            except asyncio.TimeoutError:
                return 500, 263, {"message": "The load did not report its result"}
            if not ev.get("ok"):
                return 500, 263, {"message": ev.get("text", "The load failed")}
        self.hmc.console.log_event(s["user"], f"{op} {c['name']}.{img['name']} (Web Services API)")
        return 204, None, None

    async def cpc_job(self, s, c, op: str, body: dict):
        action = {"activate": "activate", "deactivate": "deactivate"}[op]
        if op == "deactivate" and CPC_STATUS.get(c.get("status", "")) == "operating" and not body.get("force"):
            return 500, 263, {"message": f"The CPC {c['name']} is operating: the operation needs force"}
        se_body = {}
        if op == "activate" and body.get("activation-profile-name"):
            se_body["profile"] = body["activation-profile-name"]
        status, data, link = await self.se_action(s, c, None, action, se_body)
        if status >= 300:
            return 500, 263, {"message": (data or {}).get("error", f"HTTP {status}") if isinstance(data, dict) else str(data)}
        if isinstance(data, dict) and data.get("task"):
            # the SE runs the CPC task on; its outcome is a cpctask event
            try:
                ev = await asyncio.wait_for(self.wait_for(("cpctask", link.d["id"], c["name"], None, data["task"])), 3600)
            except asyncio.TimeoutError:
                return 500, 263, {"message": f"{op} of the CPC did not report its result"}
            if not ev.get("ok"):
                return 500, 263, {"message": ev.get("text", f"{op} of the CPC failed")}
        self.hmc.console.log_event(s["user"], f"{op} CPC {c['name']} (Web Services API)")
        return 204, None, None

    # ------------------------------------------------------------- routes
    def routes(self, r):
        r.add_get("/api/version", self.version)
        r.add_post("/api/sessions", self.logon)
        r.add_delete("/api/sessions/this-session", self.logoff)
        r.add_get("/api/sessions/operations/get-notification-topics", self.topics)
        r.add_get("/api/jobs/{id}", self.job)
        r.add_delete("/api/jobs/{id}", self.delete_job)
        r.add_post("/api/jobs/{id}/operations/cancel", self.cancel_job)
        r.add_get("/api/console", self.console)
        r.add_get("/api/console/hardware-messages", self.console_hwmsgs)
        r.add_get("/api/console/operations/list-permitted-logical-partitions", self.permitted_lpars)
        r.add_get("/api/cpcs", self.list_cpcs)
        r.add_get("/api/cpcs/{id}", self.get_cpc)
        r.add_post("/api/cpcs/{id}/operations/{op}", self.cpc_op)
        r.add_get("/api/cpcs/{id}/logical-partitions", self.list_lpars)
        r.add_get("/api/cpcs/{id}/{kind:(reset|image|load)}-activation-profiles", self.list_profiles)
        r.add_get("/api/cpcs/{id}/{kind:(reset|image|load)}-activation-profiles/{name}", self.get_profile)
        r.add_get("/api/logical-partitions/{id}", self.get_lpar)
        r.add_post("/api/logical-partitions/{id}/operations/send-os-cmd", self.send_os_cmd)
        r.add_get("/api/logical-partitions/{id}/operations/list-os-messages", self.list_os_messages)
        r.add_get("/api/logical-partitions/{id}/hardware-messages", self.lpar_hwmsgs)
        r.add_post("/api/logical-partitions/{id}/operations/{op}", self.lpar_op)

    async def version(self, request):
        return json_response({
            "api-major-version": API_MAJOR, "api-minor-version": API_MINOR, "hmc-version": HMC_VERSION,
            "hmc-name": self.hmc.config.data.get("console_name", "HMC"), "hmc-time": ms(),
            "classification-text": (self.hmc.config.data.get("welcome_text") or {}).get("label", "")[:50], "vendor": "ibm"})

    async def logon(self, request):
        if request.headers.get("X-API-Session"):
            raise ApiError(400, 12, "Logon was requested with an X-API-Session header: the client is already logged on")
        body = await self.body(request, {"userid", "password", "new-password", "multi-factor-authentication-code", "client-tag"},
                               {"userid", "password"})
        name = str(body["userid"]).upper()
        u = self.hmc.config.data.get("users", {}).get(name)
        password = str(body["password"])
        if u and u.get("caseless"):
            password = password.upper()
        if not u or not check_password(password, u["password"]):
            self.hmc.console.log_security(name or "?", "logon_failed", "Web Services API logon failed", request)
            raise ApiError(403, 0, "User authentication failed")
        if "multi-factor-authentication-code" in body:
            raise ApiError(400, 48, "The user is not required to include a multi-factor authentication code")
        if "new-password" in body:
            raise ApiError(400, 43, "The password cannot be changed through the Web Services API here: use Change Password")
        if name not in self.cfg["users"]:
            self.hmc.console.log_security(name, "logon_failed", "Web Services API logon refused: the user may not use the API", request)
            raise ApiError(403, 41, "The user is not authorized to use the HMC Web Services interface (Customize API Settings)")
        roles = user_roles(u)
        if not roles:
            raise ApiError(403, 40, "The user has no user roles")
        from . import passwords
        if passwords.expired(self.hmc.config, name):
            raise ApiError(400, 45, "The user's password has expired")
        sid = secrets.token_urlsafe(36)[:50]
        tag = secrets.token_hex(3)
        now = time.time()
        self.sessions[sid] = {"user": name, "roles": roles, "since": now, "last": now, "address": request.remote or "",
                              "topic": f"{name}.{tag}", "credential": secrets.token_urlsafe(24)[:32]}
        self.hmc.console.log_security(name, "logon", "Logged on to the Web Services API", request)
        exp = passwords.expires(self.hmc.config, name)
        days = -1 if not exp else max(0, int((exp - now) // 86400))
        resp = json_response({
            "api-session": sid, "notification-topic": f"{name}.{tag}", "job-notification-topic": f"{name}.{tag}job",
            "api-major-version": API_MAJOR, "api-minor-version": API_MINOR, "password-expires": days,
            "session-credential": self.sessions[sid]["credential"]})
        resp.headers["X-API-Session"] = sid
        return resp

    async def logoff(self, request):
        s = self.session(request)
        self.sessions.pop(request.headers["X-API-Session"], None)
        self.hmc.console.log_security(s["user"], "logoff", "Logged off the Web Services API", request)
        return web.Response(status=204)

    async def topics(self, request):
        s = self.session(request)
        return json_response({"topics": [
            {"topic-type": "object-notification", "topic-name": s["topic"], "object-uri": None, "include-refresh-messages": False},
            {"topic-type": "job-notification", "topic-name": s["topic"] + "job", "object-uri": None, "include-refresh-messages": False}]})

    def _job(self, request, s) -> tuple[str, dict]:
        jid = request.match_info["id"]
        job = self.jobs.get(jid)
        if not job or job["user"] != s["user"]:
            raise ApiError(404, 1, "The URI does not designate a job of the API user")
        return jid, job

    async def job(self, request):
        s = self.session(request)
        _, job = self._job(request, s)
        out = {"status": job["status"]}
        if job["status"] in ("complete", "canceled"):
            out["job-status-code"] = job["code"]
            if job["code"] >= 300:
                out["job-reason-code"] = job["reason"]
            out["job-results"] = job["results"]
        return json_response(out)

    async def delete_job(self, request):
        s = self.session(request)
        jid, job = self._job(request, s)
        if job["status"] not in ("complete", "canceled"):
            raise ApiError(409, 40, "The job has not ended")
        self.jobs.pop(jid, None)
        return web.Response(status=204)

    async def cancel_job(self, request):
        s = self.session(request)
        self._job(request, s)
        raise ApiError(404, 4, "The job cannot be canceled")

    async def console(self, request):
        self.session(request)
        d = self.hmc.config.data
        return json_response({
            "object-uri": "/api/console", "object-id": oid("console", d.get("console_name", "HMC")), "class": "console",
            "parent": None, "name": d.get("console_name", "HMC"), "description": "Hardware Management Console (HERC-SE)",
            "version": HMC_VERSION, "machine-type": "", "machine-model": "", "machine-serial": "",
            "paired-hmc-uri": None, "is-primary-hmc": True})

    async def console_hwmsgs(self, request):
        self.require(request, "hwmsg")
        msgs = self.hmc.console.hw_messages
        return json_response({"hardware-messages": [
            {"element-uri": f"/api/console/hardware-messages/{m.get('seq', i)}", "timestamp": ms(m.get("time")),
             "text": f"{m.get('id', '')} {m.get('text', '')}".strip()} for i, m in enumerate(msgs)]})

    async def permitted_lpars(self, request):
        self.session(request)
        f = self.name_filter(request)
        return json_response({"logical-partitions": [
            {"object-uri": self.lpar_uri(c, img), "name": img["name"],
             "activation-mode": self.lpar_props(c, img)["activation-mode"],
             "status": self.lpar_props(c, img)["status"], "has-unacceptable-status": self.lpar_props(c, img)["has-unacceptable-status"],
             "cpc-name": c["name"], "cpc-object-uri": self.cpc_uri(c), "se-version": SE_VERSION}
            for _, c, img in self.lpars() if f(img["name"])]})

    async def list_cpcs(self, request):
        self.session(request)
        f = self.name_filter(request)
        out = []
        for _, c in self.cpcs():
            if f(c["name"]):
                p = self.cpc_props(c)
                out.append({k: p[k] for k in ("object-uri", "name", "status", "has-unacceptable-status", "dpm-enabled", "se-version")})
        return json_response({"cpcs": out})

    async def get_cpc(self, request):
        self.session(request)
        c = self.cpc(request.match_info["id"])
        return json_response(self.pick(self.cpc_props(c), self.query_props(request)))

    async def cpc_op(self, request):
        op = request.match_info["op"]
        if op not in ("activate", "deactivate"):
            raise ApiError(404, 1, f"The CPC operation {op} is not provided by this HMC (it applies to DPM or to features Hercules lacks)")
        s = self.require(request, op)
        c = self.cpc(request.match_info["id"])
        body = await self.body(request, {"activation-profile-name", "force"})
        return self.job_response(self.new_job(s, self.cpc_job(s, c, op, body)))

    async def list_lpars(self, request):
        self.session(request)
        c = self.cpc(request.match_info["id"])
        f = self.name_filter(request)
        want = request.query.getall("status", [])
        want = {x for v in want for x in v.split(",")}
        out = []
        for _, _, img in self.lpars(c):
            p = self.lpar_props(c, img)
            if f(img["name"]) and (not want or p["status"] in want):
                out.append({"object-uri": p["object-uri"], "name": p["name"], "status": p["status"]})
        return json_response({"logical-partitions": out})

    async def get_lpar(self, request):
        self.session(request)
        c, img = self.lpar(request.match_info["id"])
        return json_response(self.pick(self.lpar_props(c, img), self.query_props(request)))

    async def lpar_op(self, request):
        op = request.match_info["op"]
        if op not in LPAR_OPS:
            raise ApiError(404, 1, f"The logical partition operation {op} is not provided by this HMC")
        task = LPAR_OPS[op][0]
        s = self.require(request, task)
        c, img = self.lpar(request.match_info["id"])
        allowed = {"activate": {"activation-profile-name", "force"}, "deactivate": {"force"},
                   "load": {"load-address", "load-parameter", "clear-indicator", "store-status-indicator", "timeout", "force", "os-ipl-token"},
                   "reset-normal": {"force", "os-ipl-token"}, "reset-clear": {"force", "os-ipl-token"}}.get(op, set())
        body = await self.body(request, allowed)
        if op == "load":
            addr = str(body.get("load-address", ""))
            if addr and not re.fullmatch(r"[0-9A-Fa-f]{1,5}", addr):
                raise ApiError(400, 7, "load-address must be 1-5 hexadecimal digits")
            t = body.get("timeout", 60)
            if not isinstance(t, int) or not 60 <= t <= 600:
                raise ApiError(400, 7, "timeout must be 60-600 seconds")
        return self.job_response(self.new_job(s, self.lpar_job(s, c, img, op, body)))

    async def send_os_cmd(self, request):
        s = self.require(request, "osmsg")
        c, img = self.lpar(request.match_info["id"])
        body = await self.body(request, {"operating-system-command-text", "is-priority"}, {"operating-system-command-text"})
        text = body["operating-system-command-text"]
        if not isinstance(text, str) or not 1 <= len(text) <= 200:
            raise ApiError(400, 7, "operating-system-command-text must be 1-200 characters")
        if img.get("state") == "not_activated":
            raise ApiError(409, 1, f"The logical partition {img['name']} is not activated")
        status, data, _ = await self.se_action(s, c, img, "os_command", {"text": text, "priority": bool(body.get("is-priority"))})
        if status >= 300:
            raise ApiError(409, 1, (data or {}).get("error", f"HTTP {status}") if isinstance(data, dict) else str(data))
        return web.Response(status=204)

    async def _messages(self, s, c, img, kind: str) -> list:
        link, cpc_name = self.link(c)
        status, data = await link.request("GET", f"/api/cpcs/{cpc_name}/images/{img['name']}/messages",
                                          user=s["user"], params={"kind": kind})
        if status >= 300 or not isinstance(data, list):
            raise ApiError(409, 1, (data or {}).get("error", f"HTTP {status}") if isinstance(data, dict) else "Messages not available")
        return data

    async def list_os_messages(self, request):
        s = self.require(request, "osmsg")
        c, img = self.lpar(request.match_info["id"])
        if img.get("state") == "not_activated":
            raise ApiError(409, 1, f"The operating system messages of {img['name']} are not available: it is not activated")
        lo = request.query.get("begin-sequence-number")
        hi = request.query.get("end-sequence-number")
        try:
            lo = int(lo) if lo is not None else None
            hi = int(hi) if hi is not None else None
        except ValueError:
            raise ApiError(400, 14, "A sequence number is an integer")
        out = []
        for m in await self._messages(s, c, img, "os"):
            if m.get("echo"):
                continue
            n = int(m.get("seq", 0))
            if (lo is not None and n < lo) or (hi is not None and n > hi):
                continue
            out.append({"sequence-number": n, "message-text": m.get("text", ""), "message-id": str(n),
                        "timestamp": ms(m["time"]) if m.get("time") else -1, "sound-alarm": False,
                        "is-priority": False, "is-held": False, "prompt-text": None, "os-name": None})
        return json_response({"os-messages": out})

    async def lpar_hwmsgs(self, request):
        s = self.require(request, "hwmsg")
        c, img = self.lpar(request.match_info["id"])
        msgs = await self._messages(s, c, img, "hw")
        return json_response({"hardware-messages": [
            {"element-uri": f"{self.lpar_uri(c, img)}/hardware-messages/{m.get('seq')}", "timestamp": ms(m.get("time")),
             "text": f"{m.get('id', '')} {m.get('text', '')}".strip()} for m in msgs]})

    # ----------------------------------------------------------- profiles
    async def list_profiles(self, request):
        s = self.require(request, "profiles")
        c = self.cpc(request.match_info["id"])
        kind = request.match_info["kind"]
        f = self.name_filter(request)
        names = await self._profile_names(s, c, kind)
        base = f"{self.cpc_uri(c)}/{kind}-activation-profiles/"
        return json_response({f"{kind}-activation-profiles": [{"element-uri": base + n, "name": n} for n in names if f(n)]})

    async def _profile_names(self, s, c, kind: str) -> list:
        link, cpc_name = self.link(c)
        status, data = await link.request("GET", f"/api/cpcs/{cpc_name}/profiles", user=s["user"])
        if status >= 300 or not isinstance(data, dict):
            raise ApiError(409, 1, "The activation profiles are not available")
        if kind == "reset":
            return [p["name"] for p in data.get("reset", [])]
        return [p["name"] for p in data.get("images", [])]

    async def get_profile(self, request):
        s = self.require(request, "profiles")
        c = self.cpc(request.match_info["id"])
        kind, name = request.match_info["kind"], request.match_info["name"]
        link, cpc_name = self.link(c)
        uri = f"{self.cpc_uri(c)}/{kind}-activation-profiles/{name}"
        if kind == "reset":
            status, data = await link.request("GET", f"/api/cpcs/{cpc_name}/profiles", user=s["user"])
            p = next((x for x in (data or {}).get("reset", []) if x["name"] == name), None) if status < 300 else None
            if not p:
                raise ApiError(404, 1, "No such reset activation profile")
            return json_response({
                "element-uri": uri, "parent": self.cpc_uri(c), "class": "reset-activation-profile", "name": name,
                "description": p.get("description", ""), "iocds-name": p.get("iocds") or "",
                "partition-profile-names": list(p.get("partitions") or []),
                "load-delay": int(p.get("load_delay") or 0), "load-delay-units": "seconds"})
        status, p = await link.request("GET", f"/api/cpcs/{cpc_name}/images/{name}/profile", user=s["user"])
        if status >= 300 or not isinstance(p, dict):
            raise ApiError(404, 1, f"No such {kind} activation profile")
        ld = p.get("load") or {}
        if kind == "load":
            return json_response({
                "element-uri": uri, "parent": self.cpc_uri(c), "class": "load-activation-profile", "name": name,
                "description": p.get("description", ""), "load-type": "ipltype-standard",
                "load-address": (ld.get("address") or "").upper().rjust(5, "0") if ld.get("address") else "",
                "load-parameter": ld.get("loadparm", ""), "clear-indicator": bool(ld.get("clear", True)),
                "store-status-indicator": bool(ld.get("store_status")), "timeout": int(ld.get("timeout") or 60),
                "operating-system-specific-load-parameters": ld.get("parm", "")})
        procs = p.get("processors") or {}
        n = lambda t: int((procs.get(t) or [0, 0])[0] or 0)      # noqa: E731
        r = lambda t: int((procs.get(t) or [0, 0])[1] or 0)      # noqa: E731
        return json_response({
            "element-uri": uri, "parent": self.cpc_uri(c), "class": "image-activation-profile", "name": name,
            "description": p.get("description", ""), "operating-mode": MODES.get(p.get("mode", ""), "general"),
            "partition-identifier": str(p.get("lparnum", "")), "load-at-activation": bool(p.get("auto_load")),
            "load-address": (ld.get("address") or "").upper().rjust(5, "0") if ld.get("address") else "",
            "load-parameter": ld.get("loadparm", ""), "load-timeout": int(ld.get("timeout") or 60),
            "number-general-purpose-processors": n("CP") or int(p.get("numcpu") or 1),
            "number-reserved-general-purpose-processors": r("CP"),
            "number-ziip-processors": n("zIIP"), "number-reserved-ziip-processors": r("zIIP"),
            "number-aap-processors": n("zAAP"), "number-ifl-processors": n("IFL"), "number-icf-processors": n("ICF"),
            "central-storage": int(p.get("mainsize") or 0), "reserved-central-storage": 0})


def json_response(body, status: int = 200):
    return web.Response(status=status, body=json.dumps(body).encode(), content_type="application/json", charset="UTF-8")
