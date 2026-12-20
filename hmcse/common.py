"""Pieces shared by the SE and HMC servers: configuration file, users and
logon sessions, role checks, the console event log and the event hub."""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque

from aiohttp import web

from . import __version__

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

# User roles, after the predefined default user IDs of the HMC and SE operations
# guides (Appendix A, "Tasks and default user IDs").  A user may hold several.
ROLES = ["operator", "advanced", "sysprog", "acsadmin", "service"]
ROLE_NAMES = {
    "operator": "Operator", "advanced": "Advanced Operator", "sysprog": "System Programmer",
    "acsadmin": "Access Administrator", "service": "Service Representative",
}

# The default user IDs created at first-run setup, with the guides' passwords.
# Letter case is not significant for these until the password is changed.
DEFAULT_USERS = {
    "OPERATOR": ("PASSWORD", "operator"),
    "ADVANCED": ("PASSWORD", "advanced"),
    "SYSPROG": ("PASSWORD", "sysprog"),
    "ACSADMIN": ("PASSWORD", "acsadmin"),
    "SERVICE": ("SERVMODE", "service"),
}

_O, _A, _S, _AC, _SV = ROLES
_ALL = set(ROLES)
_OPS = {_O, _A, _S, _SV}           # operating the hardware
_ADV = {_A, _S, _SV}
_SYS = {_S, _SV}

# Which roles may perform each task (Tables 2 and 3 of Appendix A).  The access
# administrator manages users and object definitions; it does not operate
# the hardware.
TASK_ROLES = {
    # Object tasks
    "hwmsg": _ALL, "osmsg": _ALL, "details": _ALL, "activity": _ALL, "monitors_dashboard": _ALL, "single_object": _ALL,
    "activate": _OPS, "deactivate": _OPS, "reset_normal": _OPS, "reset_clear": _OPS, "load": _OPS,
    "console3270": _OPS, "consoleAscii": _OPS,
    "start_all": _ADV, "stop_all": _ADV, "psw_restart": _ADV, "interrupt": _ADV,
    "start_cp": _ADV, "stop_cp": _ADV,
    "store_status": _SYS, "display": _SYS, "hercules": _SYS,
    "dumps": _SYS,                          # Dumps (Ferrite CPCs): storage, keys and CPUs, kept by the SE
    "lp_add": _SYS,                         # Logical Processor Add
    "load_media": _SYS,                     # Load from Removable Media or Server
    "change_media": _SYS,                   # Change Removable Media: swap the media assigned for the OS (sclproot)
    "sioc": _SYS,                           # System Input/Output Configuration Analyzer
    "power_on_reset": _SYS,                 # Power-on reset (CPC Recovery)
    "auto_activation": _SYS,                # Automatic Activation (CPC Operational Customization)
    "scheduled_operations": _SYS,           # Customize Scheduled Operations
    "profile_data": _SYS,                   # Export/Import Profile Data
    "address_match": {_S},                  # Stop on CP Address Match (CP Toolbox; system programmer)
    "backup_critical": _SYS,                # Backup Critical Data (of a CPC's SE)
    "restore_critical": {_SV},              # Restore Critical Data
    "backup_console": _SYS,                 # Backup Critical Console Data (HMC)
    "profiles": _OPS,                       # View Activation Profiles
    "customize_profiles": {_S},             # Customize/Delete Activation Profiles
    "grouping": {_S, _AC},
    "configure_chpid": {_A, _S},           # Configure Channel Path On/Off
    "chpid_pd": _ALL,                       # Channel Problem Determination (view)
    "system_info": _ALL,                    # System Information
    "password_profiles": {_AC},             # Password Profiles (console action)
    "global_osa": _SYS,                     # Global OSA Status (SE, Service)
    "io_config": _SYS,                      # Input/Output (I/O) Configuration: IOCDS (SE, CPC Configuration)
    "shared_dasd": _SYS,                    # HMC Shared DASD Server (Hercules extension): view
    "shared_dasd_change": {_S},             # ... and change, start, stop
    "ctc_connections": _SYS,                # HMC CTC Connections between CPCs (Hercules extension): view
    "ctc_connections_change": {_S},         # ... and change
    "shared_io": _OPS,                      # Shared I/O device controller (SE, CPC Configuration)
    "storage_systems": _SYS,                # DS8884 storage systems (Hercules extension): view
    "storage_systems_change": {_S},         # ... define, change, remove
    "tape_libraries": _SYS,                 # tape libraries (Hercules extension): view
    "tape_libraries_change": {_S},          # ... define, change, remove
    "storage_info": _OPS,                   # Storage Information (SE, CPC Configuration)
    "osa_facilities": _SYS,                 # OSA Advanced Facilities
    "media_library": _SYS,                  # Access Removable Media: upload, create, delete
    "mount_media": _OPS,                    # mount and unload media on an image's devices
    "shadow_files": _SYS,                   # DASD Shadow Files (Hercules extension)
    "automatic_operator": _SYS,             # Automatic Operator rules (Hercules extension)
    "users_tasks": _ALL,                    # Users and Tasks (console action)
    "welcome_text": {_AC},                  # Create Welcome Text (console action)
    "messenger": _ALL,                      # Console Messenger (console action)
    "console_info": _ALL,                   # View Console Information (console action)
    "network_diag": _ALL,                   # Network Diagnostic Information (console action)
    "security_log": {_S, _AC, _SV},         # View Security Logs (console action)
    "whats_new": _ALL,                      # What's New, Tip of the Day (console actions)
    "add_object": {_AC, _SV}, "change_object": {_AC, _SV}, "remove_object": {_AC},
    # Console tasks
    "console_events": _ALL, "user_settings": _ALL, "change_password": _ALL,
    "object_locking": {_A, _S, _AC, _SV},
    "console_defaults": {_AC},              # Console Default User Settings (UI style)
    "user_profiles": {_AC},                 # User Profiles, Customize User Controls
    "api_settings": {_S, _AC},              # Customize API Settings (the SE API token)
    "emulators": {_S},                      # Configure 3270 Emulators (HMC)
}

# Image actions and the task each belongs to.
ACTION_TASK = {
    "activate": "activate", "deactivate": "deactivate", "load": "load",
    "start_all": "start_all", "stop_all": "stop_all",
    "reset_normal": "reset_normal", "reset_clear": "reset_clear",
    "psw_restart": "psw_restart", "interrupt": "interrupt", "store_status": "store_status",
    "os_command": "osmsg", "hercules_command": "hercules", "display": "display", "alter_storage": "display",
    "start_cp": "start_cp", "stop_cp": "stop_cp",
    "mount": "mount_media",
    "lp_add": "lp_add",
    "load_media": "load_media",
    "change_media": "change_media",
    "configure_chpid": "configure_chpid",
    "osa_trace": "osa_facilities", "osa_mac": "osa_facilities",
    "osa_read_trace": "osa_facilities", "osa_port": "osa_facilities", "osa_diag": "osa_facilities",
    "osa_mode": "osa_facilities", "osa_activate": "osa_facilities", "osa_reset": "osa_facilities",
    "osa_shared": "osa_facilities",
    "osc_drop": "osa_facilities", "osc_logo": "osa_facilities", "osc_ping": "osa_facilities",
    "osc_query": "osa_facilities",
    "address_match": "address_match",
}

# An HMC talking to an SE with the SE's API token ("machine") has already
# checked its own user's roles; it may do everything but these.
_NOT_FOR_MACHINE = {"user_profiles", "api_settings"}


def permits(roles, task: str | None) -> bool:
    """Whether a user holding these roles may perform the task (None: any
    logged-on user)."""
    if task is None:
        return True
    if "machine" in roles:
        return task not in _NOT_FOR_MACHINE
    return bool(TASK_ROLES.get(task, set()) & set(roles))


# Console Default User Settings, I/O Menus page: menus a console can hide.
# The central storage subsystems (a storage console's storage systems, a tape
# library) and the original, distributed ways (each CPC's media library, the
# Shared I/O controller and the HMC's Shared DASD Server). Hiding a menu only
# hides it: what is defined keeps working.
IO_MENUS = {
    "storage_systems": ("storage_systems",),
    "tape_libraries": ("tape_libraries",),
    "media_library": ("media_library",),
    "shared_dasd": ("shared_io", "shared_dasd"),
}


def tasks_for(roles) -> list:
    return sorted(t for t in TASK_ROLES if permits(roles, t))


def user_roles(entry: dict) -> list:
    """A user's roles; profiles from before the default user IDs had one role."""
    if "roles" in entry:
        return [r for r in entry["roles"] if r in ROLES]
    return {"admin": ["acsadmin"], "sysprog": ["sysprog"], "operator": ["operator"]}.get(entry.get("role"), [])


def parse_roles(value) -> list:
    if isinstance(value, str):
        value = value.split(",")
    return [r for r in ROLES if r in {str(v).strip().lower() for v in (value or [])}]


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


class ConfigFile:
    def __init__(self, path: str, default: dict):
        self.path = path
        if os.path.exists(path):
            with open(path) as f:
                self.data = json.load(f)
        else:
            self.data = default

    def save(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


STARTED = time.time()


def whats_new(path: str | None = None) -> list[dict]:
    """What's New: CHANGES.md as [{version, groups: [{title, items}]}],
    newest first."""
    path = path or os.path.join(os.path.dirname(WEB_DIR), "CHANGES.md")
    out: list[dict] = []
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        if line.startswith("## "):
            out.append({"version": line[3:].strip(), "groups": []})
        elif line.startswith("### ") and out:
            out[-1]["groups"].append({"title": line[4:].strip(), "items": []})
        elif line.startswith("- ") and out:
            if not out[-1]["groups"]:
                out[-1]["groups"].append({"title": "", "items": []})
            out[-1]["groups"][-1]["items"].append(line[2:].strip())
    return out


def console_info(console) -> dict:
    """View Console Information: what is common to the SE and the HMC."""
    import platform
    import socket
    import sys
    import aiohttp
    return {
        "console_name": console.config.data.get("console_name", ""),
        "console_type": "Support Element" if console.mode == "se" else "Hardware Management Console",
        "version": __version__, "python": sys.version.split()[0], "aiohttp": aiohttp.__version__,
        "host": socket.gethostname(), "system": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(), "started": STARTED,
    }


class BrowserWebSocket(web.WebSocketResponse):
    """A WebSocket to a browser, pinged every second while it is open.

    Relays in front of the console may close a connection that carries
    nothing for a short while: GNS3's HTTP console (a Docker node's console
    port) relays each connection through docker exec and closes it after 2
    seconds without data, and lets 4 run at once.  The pings keep the
    console's event stream, the integrated consoles and Single Object
    Operations open through it; browsers answer them by themselves."""

    PING = 1.0

    async def prepare(self, request):
        writer = await super().prepare(request)
        if not getattr(self, "_pinger", None):
            self._pinger = asyncio.create_task(self._ping())
        return writer

    async def _ping(self):
        try:
            while not self.closed:
                await asyncio.sleep(self.PING)
                if self.closed:
                    break
                await self.ping()
        except Exception:       # noqa: BLE001 - the connection ended
            pass


class Hub:
    """Fans events out to the browser sessions that are connected."""

    def __init__(self):
        self.clients: set[web.WebSocketResponse] = set()
        self.listeners: set = set()      # functions called with each event (Web Services API jobs)

    async def publish(self, event: dict, users: set | None = None):
        """Send an event to every connected browser, or only to those of the
        given users (Console Messenger chats)."""
        if users is None:
            for fn in list(self.listeners):
                try:
                    fn(event)
                except Exception:       # noqa: BLE001 - a listener must not stop the events
                    pass
        dead = []
        data = json.dumps(event)
        for ws in list(self.clients):
            if users is not None and getattr(ws, "hmcse_user", None) not in users:
                continue
            try:
                await ws.send_str(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


class _ProfileSettings:
    """Mapping view of the settings kept in user profiles."""

    def __init__(self, users: dict):
        self.users = users

    def get(self, user, default=None):
        return self.users[user].get("settings", default)

    def __setitem__(self, user, value):
        self.users[user]["settings"] = value


class Console:
    """Users, sessions and console event log for one console (SE or HMC)."""

    def __init__(self, config: ConfigFile, mode: str, background: str = "auto"):
        self.config = config
        self.mode = mode
        self.background = background
        self.sessions: dict[str, dict] = {}
        self.events = deque(maxlen=1000)
        self.hub = Hub()
        # Hardware messages about the console itself (for example a lost link
        # to a Support Element).  Like the real message log, it keeps 500.
        self.hw_messages = deque(maxlen=500)
        self._msg_seq = 0
        # View Security Logs: logons, failed logons and security changes,
        # kept in a file beside the configuration so they outlive a restart.
        self.security_path = os.path.splitext(config.path)[0] + "-security.log"
        self.security = deque(maxlen=5000)
        self._refused_tokens: dict[str, float] = {}
        for path in (self.security_path + ".1", self.security_path):
            try:
                with open(path) as f:
                    for line in f:
                        try:
                            self.security.append(json.loads(line))
                        except ValueError:
                            pass
            except OSError:
                pass

    @property
    def configured(self) -> bool:
        return bool(self.config.data.get("users"))

    def log_event(self, user: str, text: str):
        self.events.append({"time": time.time(), "user": user, "text": text})

    def log_security(self, user: str, kind: str, text: str, request: web.Request | None = None, event: bool = True):
        """Record a security event (and, with event, a console event too).
        kind: logon, logon_failed, logoff, user, password, authorization, setting."""
        rec = {"time": time.time(), "user": user, "kind": kind, "text": text,
               "address": (request.remote or "") if request is not None else ""}
        self.security.append(rec)
        if event:
            self.log_event(user, text)
        try:
            if os.path.exists(self.security_path) and os.path.getsize(self.security_path) > 1 << 20:
                os.replace(self.security_path, self.security_path + ".1")
            fd = os.open(self.security_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            pass

    async def console_message(self, msgid: str, text: str):
        """Log a hardware message for this console and tell the browsers."""
        self._msg_seq += 1
        msg = {"seq": self._msg_seq, "time": time.time(), "id": msgid, "text": text,
               "severity": msgid[-1] if msgid else "I"}
        self.hw_messages.append(msg)
        await self.hub.publish({"type": "conmsg", "msg": msg})

    # -------------------------------------------------------------- requests

    def identify(self, request: web.Request):
        """Return (user, roles) for the request, or (None, None)."""
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and self.mode == "se":
            token = self.config.data.get("api_token", "")
            if not (token and hmac.compare_digest(auth[7:].strip(), token)):
                # An HMC or script with a wrong token: once a minute for each address
                addr = request.remote or ""
                if time.time() - self._refused_tokens.get(addr, 0) > 60:
                    self._refused_tokens[addr] = time.time()
                    self.log_security("API", "authorization", "API request refused: the API token is not correct", request)
            else:
                hmc = request.headers.get("X-HMC-User", "hmc")
                # Single Object Operations: an HMC user working on this SE's
                # workplace, with the roles that user has on the HMC.
                if "X-SOO-Role" in request.headers:
                    return f"{hmc}"[:64], parse_roles(request.headers["X-SOO-Role"])
                return f"HMC:{hmc}"[:64], ["machine"]
        sid = request.cookies.get("session")
        s = self.sessions.get(sid or "")
        if s and s["expires"] > time.time():
            s["expires"] = time.time() + 8 * 3600
            s["last"] = time.time()
            return s["user"], s["roles"]
        return None, None

    def require(self, request: web.Request, task: str | None = None):
        """The user and roles of a request that may perform the task."""
        user, roles = self.identify(request)
        if not user:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Not logged on"}),
                                       content_type="application/json")
        if not permits(roles, task):
            if "machine" not in roles:
                self.log_security(user, "authorization", f"Not authorized for the task {task}", request, event=False)
            who = ", ".join(ROLE_NAMES[r] for r in ROLES if r in TASK_ROLES.get(task, ()))
            raise web.HTTPForbidden(text=json.dumps({"error": f"Your user ID is not authorized for this task. It is performed by: {who}."}),
                                    content_type="application/json")
        return user, roles

    def io_menus(self) -> dict:
        """Console Default User Settings, I/O Menus page: which menus are shown."""
        d = self.config.data.get("io_menus") or {}
        return {k: d.get(k, True) is not False for k in IO_MENUS}

    def hidden_tasks(self) -> list:
        m = self.io_menus()
        return sorted(t for k, ts in IO_MENUS.items() if not m[k] for t in ts)

    def ui_style(self) -> dict:
        """Console Default User Settings, UI Style page."""
        d = self.config.data.get("ui_style") or {}
        return {"default": "tree" if d.get("default") == "tree" else "classic", "allow": d.get("allow", True) is not False}

    def _settings_store(self, user: str) -> dict:
        """Where a user's workplace settings are kept: {user: settings}.  Users
        of this console keep them in their profile; HMC users working here
        through Single Object Operations keep them under their HMC name."""
        users = self.config.data.get("users", {})
        if user in users:
            return _ProfileSettings(users)
        return self.config.data.setdefault("remote_user_settings", {})

    # ----------------------------------------------------------------- routes

    def add_routes(self, app: web.Application, extra_session_info=None):
        async def session_info(request):
            user, roles = self.identify(request)
            roles = roles or []
            info = {
                "mode": self.mode,
                "configured": self.configured,
                "console_name": self.config.data.get("console_name", ""),
                "user": user, "roles": roles,
                "role": ", ".join(ROLE_NAMES.get(r, r) for r in roles),
                "tasks": tasks_for(roles) if user else [],
                "background": self.background,
                "version": __version__,
                "books": bool(hercules_docs()),
                "soo": bool(user) and self.mode == "se" and bool(request.headers.get("X-SOO-Role")),
                # Create Welcome Text: shown before logon, so to anyone.
                "welcome": self.config.data.get("welcome_text") or {},
                # Console Default User Settings: the default UI style, and
                # whether users may change it in User Settings.
                "ui_style": self.ui_style(),
                # Console Default User Settings: the I/O menus hidden here
                "io_menus": self.io_menus(), "hidden_tasks": self.hidden_tasks(),
            }
            if extra_session_info:
                info.update(extra_session_info())
            return web.json_response(info)

        async def logon(request):
            body = await request.json()
            name = str(body.get("user", "")).upper()
            u = self.config.data.get("users", {}).get(name)
            password = str(body.get("password", ""))
            if u and u.get("caseless"):
                password = password.upper()
            if not u or not check_password(password, u["password"]):
                self.log_security(name or "?", "logon_failed",
                                  "Logon failed: " + ("the password is not correct" if u else "the user ID is not defined"), request)
                return web.json_response({"error": "The user ID or password is not correct"}, status=401)
            sid = secrets.token_urlsafe(32)
            roles = user_roles(u)
            if not roles:
                self.log_security(name, "logon_failed", "Logon failed: the user ID has no roles", request)
                return web.json_response({"error": "This user ID has no user roles. Ask the access administrator."}, status=403)
            from . import passwords
            if passwords.expired(self.config, name):
                self.log_security(name, "logon_failed", "Logon refused: the password has expired", request)
                return web.json_response({"error": "Your password has expired. Change it to log on.", "expired": True}, status=403)
            now = time.time()
            self.sessions[sid] = {"user": name, "roles": roles, "expires": now + 8 * 3600,
                                  "id": secrets.token_hex(4), "since": now, "last": now,
                                  "address": request.remote or "", "tasks": []}
            self.log_security(name, "logon", "Logged on", request)
            resp = web.json_response({"user": name, "roles": roles})
            resp.set_cookie("session", sid, httponly=True, samesite="Strict")
            return resp

        async def logoff(request):
            sid = request.cookies.get("session")
            s = self.sessions.pop(sid or "", None)
            if s:
                self.log_security(s["user"], "logoff", "Logged off", request)
            resp = web.json_response({"ok": True})
            resp.del_cookie("session")
            return resp

        async def list_users(request):
            self.require(request, "user_profiles")
            from . import passwords
            return web.json_response({
                "roles": [{"id": r, "name": ROLE_NAMES[r]} for r in ROLES],
                "users": [{"user": k, "roles": user_roles(v),
                           "password_rule": None if passwords.exempt(k) else (v.get("password_rule") or passwords.DEFAULT_RULE),
                           "expires": passwords.expires(self.config, k)}
                          for k, v in sorted(self.config.data.get("users", {}).items())],
                "password_rules": sorted(passwords.rules(self.config))})

        async def put_user(request):
            admin, _ = self.require(request, "user_profiles")
            body = await request.json()
            name = str(body.get("user", "")).upper().strip()
            roles = parse_roles(body.get("roles", body.get("role", "")))
            if not name or len(name) > 16 or not name.replace("_", "").isalnum():
                return web.json_response({"error": "A user ID is 1-16 letters or digits"}, status=400)
            if not roles:
                return web.json_response({"error": "Select at least one user role"}, status=400)
            if name == admin and "acsadmin" not in roles:
                return web.json_response({"error": "You cannot remove the Access Administrator role from the user you are logged on as"}, status=400)
            users = self.config.data.setdefault("users", {})
            old_users = set(users)
            entry = users.get(name, {})
            from . import passwords
            rule = str(body.get("password_rule") or "").strip().lower()
            prev_rule = entry.get("password_rule")
            if rule and not passwords.exempt(name):
                if rule not in passwords.rules(self.config):
                    return web.json_response({"error": f"No password rule {rule}"}, status=400)
                entry["password_rule"] = rule
            elif not passwords.exempt(name):
                entry.setdefault("password_rule", passwords.DEFAULT_RULE)
            users[name] = entry
            if body.get("password"):
                why = passwords.check_new(self.config, name, str(body["password"]), False)
                if why:
                    if name not in old_users:
                        del users[name]
                    elif prev_rule is None:
                        entry.pop("password_rule", None)
                    else:
                        entry["password_rule"] = prev_rule
                    return web.json_response({"error": why}, status=400)
                passwords.set_password(self.config, name, str(body["password"]))
            elif name not in old_users:
                del users[name]
                return web.json_response({"error": "A password is needed for a new user"}, status=400)
            entry.setdefault("password_changed", time.time())
            entry.pop("role", None)
            entry["roles"] = roles
            users[name] = entry
            self.config.save()
            for s in self.sessions.values():
                if s["user"] == name:
                    s["roles"] = roles
            self.log_security(admin, "user", f"User {name} {'changed' if name in old_users else 'defined'}: roles "
                              f"{', '.join(ROLE_NAMES[r] for r in roles)}" + (f", password rule {entry['password_rule']}" if entry.get("password_rule") else "")
                              + (", password set" if body.get("password") else ""), request)
            return web.json_response({"ok": True})

        async def change_password(request):
            """Change Password: any user, for their own user ID."""
            user, _ = self.require(request, "change_password")
            body = await request.json()
            u = self.config.data.get("users", {}).get(user)
            if not u:
                return web.json_response({"error": "Change the password of this user ID on the console that defines it"}, status=400)
            old = str(body.get("old", ""))
            if not check_password(old.upper() if u.get("caseless") else old, u["password"]):
                self.log_security(user, "password", "Password not changed: the current password is not correct", request)
                return web.json_response({"error": "The current password is not correct"}, status=400)
            new = str(body.get("new", ""))
            from . import passwords
            why = passwords.check_new(self.config, user, new, True)
            if why:
                return web.json_response({"error": why}, status=400)
            passwords.set_password(self.config, user, new)
            self.config.save()
            self.log_security(user, "password", "Password changed", request)
            return web.json_response({"ok": True})

        async def delete_user(request):
            admin, _ = self.require(request, "user_profiles")
            name = request.match_info["user"].upper()
            users = self.config.data.get("users", {})
            if name == admin:
                return web.json_response({"error": "You cannot remove the user you are logged on as"}, status=400)
            users.pop(name, None)
            self.config.save()
            for sid in [k for k, v in self.sessions.items() if v["user"] == name]:
                del self.sessions[sid]
            self.log_security(admin, "user", f"User {name} removed", request)
            return web.json_response({"ok": True})

        async def users_tasks(request):
            """Users and Tasks: who is logged on to this console, since when,
            from where, and the task windows each has open."""
            self.require(request, "users_tasks")
            mine = request.cookies.get("session")
            now = time.time()
            rows = [{"id": s.get("id", ""), "user": s["user"], "role": ", ".join(ROLE_NAMES.get(r, r) for r in s["roles"]),
                     "since": s.get("since", 0), "last": s.get("last", 0), "address": s.get("address", ""),
                     "tasks": s.get("tasks", []), "current": sid == mine}
                    for sid, s in self.sessions.items() if s["expires"] > now]
            return web.json_response({"sessions": sorted(rows, key=lambda r: r["since"])})

        async def session_tasks(request):
            """The browser's open task windows, for Users and Tasks."""
            self.require(request)
            s = self.sessions.get(request.cookies.get("session") or "")
            if s:
                body = await request.json()
                s["tasks"] = [str(t)[:80] for t in (body.get("tasks") or [])[:30] if str(t).strip()]
            return web.json_response({"ok": True})

        async def end_session(request):
            """Log off a session from Users and Tasks: the user's own, or any
            for the access administrator."""
            user, roles = self.require(request, "users_tasks")
            sid = next((k for k, v in self.sessions.items() if v.get("id") == request.match_info["id"]), None)
            if not sid:
                return web.json_response({"error": "That session has ended"}, status=404)
            target = self.sessions[sid]["user"]
            if target != user and "acsadmin" not in roles:
                return web.json_response({"error": "You can log off only your own sessions"}, status=403)
            del self.sessions[sid]
            self.log_security(user, "logoff", f"Logged off a session of {target} (Users and Tasks)", request)
            return web.json_response({"ok": True, "self": sid == request.cookies.get("session")})

        async def put_welcome(request):
            """Create Welcome Text: a message and a classification label shown
            on the logon window."""
            user, _ = self.require(request, "welcome_text")
            body = await request.json()
            text, label = str(body.get("text") or ""), str(body.get("label") or "").strip()
            if len(text) > 4000 or len(label) > 60 or "\n" in label:
                return web.json_response({"error": "The message is at most 4000 characters and the label one line of at most 60"}, status=400)
            if any(ord(ch) < 32 and ch not in "\n\t" for ch in text + label):
                return web.json_response({"error": "The text holds control characters"}, status=400)
            self.config.data["welcome_text"] = {"text": text.strip("\n"), "label": label} if (text.strip() or label) else {}
            self.config.save()
            self.log_security(user, "setting", "Changed the welcome text" if (text.strip() or label) else "Removed the welcome text", request)
            return web.json_response({"ok": True})

        async def messenger(request):
            """Console Messenger: a message broadcast to every user logged on
            to this console (to "*"), or a chat message to one user.  Messages
            are delivered to the browsers that are connected and not kept."""
            user, _ = self.require(request, "messenger")
            body = await request.json()
            to, text = str(body.get("to") or "").upper(), str(body.get("text") or "").strip()
            if not text or len(text) > 2000:
                return web.json_response({"error": "A message is 1 to 2000 characters"}, status=400)
            if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
                return web.json_response({"error": "The message holds control characters"}, status=400)
            online = {s["user"] for s in self.sessions.values() if s["expires"] > time.time()}
            event = {"type": "messenger", "from": user, "to": to, "text": text, "time": time.time()}
            if to == "*":
                await self.hub.publish(event, users=online | {user})
                self.log_event(user, "Broadcast a console message")
            else:
                if to not in online:
                    return web.json_response({"error": f"{to} is not logged on to this console"}, status=409)
                await self.hub.publish(event, users={to, user})
            return web.json_response({"ok": True})

        async def get_acceptable(request):
            self.require(request)
            return web.json_response(self.config.data.get("acceptable_status", {}))

        async def put_acceptable(request):
            """Acceptable status settings, per object key, kept by this console."""
            user, _ = self.require(request)
            body = await request.json()
            key = str(body.get("object", ""))[:200]
            statuses = [str(s)[:40] for s in body.get("statuses", [])][:20]
            if not key:
                return web.json_response({"error": "No object"}, status=400)
            store = self.config.data.setdefault("acceptable_status", {})
            if statuses == ["Operating"]:
                store.pop(key, None)          # the default
            else:
                store[key] = statuses
            self.config.save()
            self.log_event(user, f"Acceptable status of {body.get('name', key)} set to {', '.join(statuses) or 'none'}")
            return web.json_response({"ok": True})

        async def get_user_settings(request):
            """Each user's own workplace settings (selection, hover help, colours,
            object locks), as the classic workplace keeps them per user."""
            user, _ = self.require(request)
            return web.json_response(self._settings_store(user).get(user, {}))

        async def put_user_settings(request):
            user, _ = self.require(request)
            body = await request.json()
            if not isinstance(body, dict) or len(json.dumps(body)) > 64000:
                return web.json_response({"error": "Settings are not valid"}, status=400)
            self._settings_store(user)[user] = body
            self.config.save()
            return web.json_response({"ok": True})

        async def put_ui_style(request):
            """Console Default User Settings (Access Administrator): the
            console's default UI style and whether users may change theirs."""
            user, _ = self.require(request, "console_defaults")
            body = await request.json()
            new = {"default": "tree" if body.get("default") == "tree" else "classic", "allow": bool(body.get("allow", True))}
            self.config.data["ui_style"] = new
            self.config.save()
            self.log_event(user, f"Console default UI style set to {new['default']}; users "
                                 f"{'may' if new['allow'] else 'may not'} change the UI style")
            await self.hub.publish({"type": "ui_style", "ui_style": new})
            return web.json_response(new)

        async def put_io_menus(request):
            """Console Default User Settings (Access Administrator), I/O Menus:
            show or hide the central storage subsystems' menus and the
            original, distributed ones."""
            user, _ = self.require(request, "console_defaults")
            body = await request.json()
            new = {k: bool(body.get(k, True)) for k in IO_MENUS}
            if not (new["storage_systems"] or new["media_library"] or new["shared_dasd"]):
                return web.json_response({"error": "Keep at least one way of giving partitions DASD in the menus: "
                                                   "Storage Systems, the Media Library, or Shared I/O / Shared DASD Server"},
                                         status=400)
            self.config.data["io_menus"] = new
            self.config.save()
            shown = [k for k, v in new.items() if v]
            self.log_event(user, "I/O menus shown: " + (", ".join(shown) or "none"))
            out = {"io_menus": new, "hidden_tasks": self.hidden_tasks()}
            await self.hub.publish({"type": "io_menus", **out})
            return web.json_response(out)

        async def get_groups(request):
            self.require(request)
            return web.json_response(self.config.data.get("groups", {}))

        async def put_groups(request):
            """User-defined groups (Grouping task): name -> object keys."""
            user, _ = self.require(request, "grouping")
            body = await request.json()
            groups = {}
            for name, keys in (body or {}).items():
                name = str(name).strip()[:32]
                if name and isinstance(keys, list):
                    groups[name] = [str(k)[:200] for k in keys][:500]
            self.config.data["groups"] = groups
            self.config.save()
            self.log_event(user, "Groups changed: " + (", ".join(sorted(groups)) or "none"))
            await self.hub.publish({"type": "groups"})
            return web.json_response({"ok": True})

        async def get_console_messages(request):
            self.require(request)
            return web.json_response(list(self.hw_messages))

        async def delete_console_messages(request):
            user, _ = self.require(request)
            seqs = set((await request.json()).get("seq", []))
            keep = [m for m in self.hw_messages if m["seq"] not in seqs]
            self.hw_messages.clear()
            self.hw_messages.extend(keep)
            return web.json_response({"ok": True})

        async def security_log(request):
            """View Security Logs."""
            self.require(request, "security_log")
            return web.json_response(list(self.security))

        async def get_whats_new(request):
            self.require(request, "whats_new")
            return web.json_response({"version": __version__, "releases": whats_new()})

        async def console_events(request):
            self.require(request)
            return web.json_response(list(self.events))

        async def events_ws(request):
            user, _ = self.require(request)
            ws = BrowserWebSocket(heartbeat=30)
            await ws.prepare(request)
            ws.hmcse_user = user
            self.hub.clients.add(ws)
            try:
                async for _ in ws:
                    pass
            finally:
                self.hub.clients.discard(ws)
            return ws

        async def index(request):
            return web.FileResponse(os.path.join(WEB_DIR, "index.html"))

        app.router.add_get("/api/session", session_info)
        app.router.add_post("/api/logon", logon)
        app.router.add_post("/api/logoff", logoff)
        app.router.add_get("/api/users", list_users)
        app.router.add_post("/api/users", put_user)
        app.router.add_delete("/api/users/{user}", delete_user)
        app.router.add_post("/api/password", change_password)
        app.router.add_get("/api/console-events", console_events)
        app.router.add_get("/api/security-log", security_log)
        app.router.add_get("/api/whats-new", get_whats_new)
        from . import passwords
        passwords.routes_for(self, app.router)
        app.router.add_get("/api/users-tasks", users_tasks)
        app.router.add_put("/api/welcome-text", put_welcome)
        app.router.add_post("/api/messenger", messenger)
        app.router.add_post("/api/users-tasks/mine", session_tasks)
        app.router.add_delete("/api/users-tasks/{id}", end_session)
        app.router.add_get("/api/acceptable-status", get_acceptable)
        app.router.add_put("/api/acceptable-status", put_acceptable)
        app.router.add_get("/api/user-settings", get_user_settings)
        app.router.add_put("/api/ui-style", put_ui_style)
        app.router.add_put("/api/io-menus", put_io_menus)
        app.router.add_put("/api/user-settings", put_user_settings)
        app.router.add_get("/api/groups", get_groups)
        app.router.add_put("/api/groups", put_groups)
        app.router.add_get("/api/console/messages", get_console_messages)
        app.router.add_post("/api/console/messages/delete", delete_console_messages)
        app.router.add_get("/api/events", events_ws)
        app.router.add_get("/", index)
        async def console_guide(request):
            readme = os.path.join(os.path.dirname(WEB_DIR), "README.md")
            return web.FileResponse(readme, headers={"Content-Type": "text/plain; charset=utf-8"})

        app.router.add_get("/books/console-guide", console_guide)
        docs = hercules_docs()
        if docs:
            app.router.add_static("/books/hercules/", docs)
        app.router.add_static("/static/", WEB_DIR)


def hercules_docs() -> str:
    """The Hercules HTML manuals installed with Hercules, shown in the Books view."""
    for d in (os.environ.get("HERCULES_DOCS", ""), "/opt/hercules/share/hercules",
              "/usr/local/share/hercules", "/usr/share/hercules"):
        if d and os.path.isfile(os.path.join(d, "hercconf.html")):
            return d
    return ""


SETUP_KEY = secrets.token_hex(4).upper()


def check_setup_key(body: dict):
    """First-run setup needs the key printed on the server's terminal, so
    whoever reaches the port first cannot claim the console."""
    if str(body.get("setup_key", "")).strip().upper() != SETUP_KEY:
        raise web.HTTPForbidden(text=json.dumps({"error": "The setup key is not correct; it is shown where the server was started"}),
                                content_type="application/json")


def announce_setup(console: "Console"):
    if not console.configured:
        print(f"\n  First-run setup: open the console in a browser and enter setup key  {SETUP_KEY}\n", flush=True)


def default_users(config: ConfigFile, password: str = ""):
    """Create the predefined default user IDs.  With no password given they
    get the guides' passwords (PASSWORD, and SERVMODE for SERVICE), in which
    letter case is not significant; a password given is used for all five."""
    password = str(password or "")
    if password and len(password) < 6:
        raise web.HTTPBadRequest(text=json.dumps({"error": "Use a password of at least 6 characters"}),
                                 content_type="application/json")
    users = {}
    for name, (default, role) in DEFAULT_USERS.items():
        if password:
            users[name] = {"password": hash_password(password), "roles": [role]}
        else:
            users[name] = {"password": hash_password(default), "roles": [role], "caseless": True}
    config.data["users"] = users


@web.middleware
async def error_middleware(request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except (RuntimeError, ValueError, KeyError) as e:
        return web.json_response({"error": str(e)}, status=400)


BACKGROUNDS = ["auto", "zseries", "s390", "s370", "none"]


def add_background_arg(ap):
    ap.add_argument("--background", choices=BACKGROUNDS, default="auto",
                    help="work area watermark: auto follows the images' architecture mode")


def run(app: web.Application, host: str, port: int, ssl_context=None):
    web.run_app(app, host=host, port=port, access_log=None, ssl_context=ssl_context)


def add_tls_args(ap):
    """--tls, --tls-cert, --tls-key: serve HTTPS (storage and tape consoles)."""
    ap.add_argument("--tls", action="store_true", help="serve HTTPS, with a self-signed certificate made in the data "
                    "directory unless --tls-cert and --tls-key name one")
    ap.add_argument("--tls-cert", metavar="FILE", help="the HTTPS certificate (PEM; implies --tls)")
    ap.add_argument("--tls-key", metavar="FILE", help="its private key (PEM)")


def tls_from_args(args, data_dir: str, label: str):
    """The SSL context the arguments ask for (None: plain HTTP); prints the
    certificate's fingerprint for the Support Elements that attach."""
    if not (args.tls or args.tls_cert):
        return None
    from . import tls
    if args.tls_cert:
        if not args.tls_key:
            raise SystemExit("--tls-cert needs --tls-key")
        cert, key = args.tls_cert, args.tls_key
    else:
        cert, key = tls.self_signed(data_dir, "https")
    ctx = tls.server_context(cert, key)
    print(f"\n  {label}: HTTPS, certificate fingerprint (SHA-256)\n  {tls.fingerprint_of_file(cert)}\n", flush=True)
    return ctx


async def wait_forever():
    await asyncio.Event().wait()
