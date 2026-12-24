"""The HMC's link to a Ferrite Support Element.

Ferrite is an S/370 emulator whose SE (`ferrite se`) has an API of its own
(/api/v1; docs/se-api/openapi.yaml in Ferrite).  FerriteSELink takes the HMC's
requests in HERC-SE's paths, gives the SE the matching operations, and turns
its answers and events into HERC-SE's.  A path that is not translated here is
refused; nothing is passed on as it is.

Where the two differ:
- A Ferrite CPC runs in basic mode: one image, named as the CPC.  Activate and
  Deactivate of the image are those of the CPC.
- Activate, Power-on Reset, Deactivate and Load are jobs of the SE; their
  outcomes become the "cpctask" and "load" events the interface waits for.
- The operating system's console is the CPC's integrated 3215: its lines are
  the Operating System Messages, and the Integrated ASCII Console.
- The SE takes its API token as HERC-SE's does (Ferrite's D248); an SE from
  before that has none, and the definition's token is left blank."""

import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import parse_qsl, quote, urlsplit

import aiohttp

from .console import TelnetConsole
from .media import device_class
from .ferrite_files import FerriteFiles, media_name
from .ferrite_ops import FerriteOperations
from .selink import Refused, SELink

try:
    import tomllib
except ImportError:         # Python 3.10: channel paths are shown without their type
    tomllib = None

V1 = "/api/v1"
TOPICS = ["status", "rate", "hardware-messages", "jobs", "console", "devices"]
IMAGE_STATUS = {"not-activated": "Not activated", "not-operating": "Not operating", "operating": "Operating",
                "stopped": "Not operating", "check-stopped": "Check stopped", "disabled-wait": "Disabled wait",
                "loading": "Loading"}
CPU_STATE = {"operating": "operating", "load": "operating", "stopped": "stopped", "check-stop": "stopped"}
CPC_TASK = {"activate": "activate", "deactivate": "deactivate", "power_on_reset": "power-on-reset"}
TASK_LABEL = {"activate": "Activate", "deactivate": "Deactivate", "power_on_reset": "Power-on reset"}
# image task -> (operation, takes a CPU, body)
ORDERS = {"start_all": ("start", False, {}), "stop_all": ("stop", False, {}),
          "start_cp": ("start", True, {}), "stop_cp": ("stop", True, {}),
          "psw_restart": ("restart", True, {}), "interrupt": ("interrupt", False, {}),
          "store_status": ("store-status", True, {}),
          "reset_normal": ("reset", False, {"type": "normal"}), "reset_clear": ("reset", False, {"type": "clear"})}
CHANNEL_TYPE = {"BY": "BYTE", "BL": "BLOCK"}


async def detect(http, url: str) -> bool:
    """Whether the Support Element at url is a Ferrite SE that serves v1."""
    try:
        async with http.get(url.rstrip("/") + "/api/version", timeout=aiohttp.ClientTimeout(total=5)) as r:
            v = await r.json(content_type=None)
    except Exception:
        return False
    return isinstance(v, dict) and "ferrite" in v and "v1" in v.get("versions", [])


# ------------------------------------------------------------- translation

def problem_text(data, status: int) -> str:
    """A problem's text: its detail, or each thing an invalid request has."""
    if not isinstance(data, dict):
        return f"HTTP {status}"
    text = data.get("detail") or "; ".join(
        ": ".join(x for x in (e.get("pointer") or e.get("parameter"), e.get("detail")) if x)
        for e in data.get("errors", [])) or data.get("title") or f"HTTP {status}"
    return f"{data['message_id']} {text}" if data.get("message_id") else text


def epoch(stamp: str) -> float:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return time.time()


def console_message(line: dict) -> dict:
    """A console line as an operating system message.  Event numbers begin
    again at 1 when the SE restarts, so the time leads the message's."""
    t = epoch(line.get("time"))
    return {"seq": int(t) * 100000 + line["sequence"] % 100000, "time": t, "text": line.get("text", ""),
            "echo": line.get("source") == "operator"}


def hardware_message(m: dict) -> dict:
    return {"seq": m.get("number", 0), "time": epoch(m.get("time")), "id": m["id"], "text": m["text"],
            "severity": m.get("severity", "I")}


def image_status(cpc_state: str, image: dict) -> str:
    if cpc_state in ("status-check", "incompatible"):
        return "Status check"       # the SE has lost its CPC process, or cannot speak to it
    status = IMAGE_STATUS.get(image["state"], image["state"])
    states = {c["state"] for c in image.get("cpus", [])}
    return "Stopped CPs" if status == "Operating" and "stopped" in states else status


def image_summary(cpc: dict, image: dict, mips: float, compare=None) -> dict:
    """An image as HERC-SE's status events have it."""
    cpus = image.get("cpus", [])
    first = cpus[0] if cpus else {}
    waits = [c.get("psw", "") for c in cpus if c.get("disabled_wait")]
    return {
        "name": image["name"],
        "state": "not_activated" if image["state"] == "not-activated" and cpc["state"] not in ("status-check", "incompatible")
                 else "active",
        "status": image_status(cpc["state"], image),
        # Ferrite tells no utilization
        "cpus": {f"CP{c['address']:02X}": {"state": CPU_STATE.get(c["state"], c["state"]), "util": None} for c in cpus},
        "psw": first.get("psw", ""), "target_cpu": f"{first['address']:02X}" if first else "",
        "run_numcpu": len(cpus), "run_maxcpu": len(cpus), "engines": ["CP"] * len(cpus),
        "mips": mips, "sios": 0, "disabled_wait": waits[0] if waits else None,
        "activated_at": epoch(cpc["last_reset"]["time"]) if cpc.get("last_reset", {}).get("time") else None,
        "address_match": compare, "removable_media": None,
    }


def channel_paths(devices: list, types: dict, active: bool) -> list:
    paths = {}
    for d in devices:
        for p in d.get("paths") or []:
            paths.setdefault(p, []).append(d["number"])
    return [{"id": p, "status": "Operating" if active else "Not activated", "devices": devs, "type": types.get(p, "")}
            for p, devs in sorted(paths.items())]


def device_row(d: dict) -> dict:
    name = media_name((d.get("medium") or {}).get("file") or {})
    state = "ready" if d.get("ready") else "not ready"
    if not d.get("attached"):
        state = "not attached" + (f": {d['not_attached']}" if d.get("not_attached") else "")
    info = " ".join(x for x in (d.get("backend"), state, d.get("session"), name) if x)
    return {"devnum": d["number"], "type": d["type"], "file": name, "info": info, "io": None,
            "chpid": (d.get("paths") or [""])[0], "class": device_class(d["type"]), "options": "ro" if (d.get("medium") or {}).get("read_only") else "",
            "media": name, "shared": False, "storage": "", "tape_library": "", "configured": ""}


def storage_lines(block: dict) -> list:
    data, at, out = bytes.fromhex(block["data"]), int(block["address"], 16), []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        text = "".join(c if c.isprintable() and ord(c) < 127 else "." for c in row.decode("cp037"))
        words = " ".join(row[j:j + 4].hex().upper() for j in range(0, len(row), 4))
        out.append(f"{block['space'][0].upper()}:{at + i:06X}  {words:<35}  {text}")
    return out


def register_lines(what: str, cpu: dict) -> list:
    if what == "psw":
        return [f"PSW={cpu.get('psw', '')}  CP{cpu['address']:02X} {cpu['state']}"]
    regs = cpu.get(what) or []
    names = [0, 2, 4, 6] if what == "fpr" else range(len(regs))
    cells = [f"{what[0].upper()}R{n:02d}={v}" for n, v in zip(names, regs)]
    return ["  ".join(cells[i:i + 4]) for i in range(0, len(cells), 4)]


def device_number(text, why="The load address is a device number of 3 or 4 hexadecimal digits") -> str:
    """A load address as Ferrite writes device numbers: 06A1 is 6A1."""
    n = str(text or "").strip().upper()
    if not re.match(r"^[0-9A-F]{1,4}$", n):
        raise Refused(400, why)
    return n.lstrip("0").zfill(3)


class _WebSocketStream:
    """The SE's TN3270 tunnel as the reader and writer of a TelnetConsole."""

    def __init__(self, ws):
        self.ws = ws
        self.out = bytearray()

    async def read(self, _n: int) -> bytes:
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.BINARY and msg.data:
                return msg.data
        return b""

    def write(self, data: bytes):
        self.out += data

    async def drain(self):
        if self.out:
            data, self.out = bytes(self.out), bytearray()
            await self.ws.send_bytes(data)


# -------------------------------------------------------------------- link

class FerriteSELink(FerriteOperations, FerriteFiles, SELink):
    """Connection to a Ferrite Support Element."""

    kind = "ferrite"
    V1 = V1
    epoch = staticmethod(epoch)
    device_number = staticmethod(device_number)
    problem_text = staticmethod(problem_text)
    storage_lines = staticmethod(storage_lines)
    TASK_LABEL = TASK_LABEL

    def __init__(self, hmc, definition: dict):
        super().__init__(hmc, definition)
        self.cpc: dict = {}             # the CPC as the SE gave it last
        self.config: dict = {}          # cpc.toml
        self.devices: list = []
        self.path_types: dict = {}      # channel path -> type
        self.units: dict = {}           # control unit -> type
        self.mips = 0.0
        self.version: dict = {}
        self.instance = None            # the SE's run and the last event seen of it
        self.seen = 0
        self.read_sequence = 0          # the event the last answer reflects
        self.read_at = 0                # the event the last read of the state reflects
        self.waits: dict[str, list] = {}    # job -> queues of those that follow it
        self._followers = set()
        self.iocp_messages: dict = {}   # slot -> the messages of its last build here
        self.compare = None             # the address compare of Stop on CP Address Match
        self._ops = None                # scheduled operations, Automatic Activation (ferrite_ops)

    async def run(self):
        scheduler = asyncio.create_task(self._scheduler())
        try:
            await super().run()
        finally:
            scheduler.cancel()

    # ------------------------------------------------------------ requests

    def headers(self, user: str = "") -> dict:
        h = {"Authorization": f"Bearer {self.d['token']}"} if self.d.get("token") else {}
        if user:
            h["Ferrite-Acting-User"] = self.acting_user(user)
        return h

    def _refused_token(self) -> Refused:
        # Not 401: to the browser that says its own logon to the HMC has ended.
        return Refused(502, "The Support Element refused the API token" if self.d.get("token") else
                       "The Support Element needs its API token (the file se.token in the CPC's directory)")

    @asynccontextmanager
    async def _socket(self, path: str, user: str = ""):
        """A WebSocket of the SE's API."""
        try:
            ws = await self.hmc.http.ws_connect(re.sub(r"^http", "ws", self.base) + V1 + path,
                                                headers=self.headers(user), heartbeat=30)
        except aiohttp.WSServerHandshakeError as e:
            if e.status == 401:
                raise self._refused_token()
            raise
        async with ws:
            yield ws

    async def refused(self, r, text=None):
        """Raise what an answer of the SE refuses."""
        if r.status == 401:
            raise self._refused_token()
        if r.status >= 300:
            try:
                data = json.loads(await r.text() if text is None else text)
            except ValueError:
                data = None
            raise Refused(r.status, problem_text(data, r.status))

    async def exchange(self, method: str, path: str, user: str = "", body=None, params=None, optional=False,
                       headers=None, data=None, text=False) -> tuple:
        """A request of the SE's API: its answer (as it is with text), and
        the answer's ETag.  With optional, None for what is not there."""
        async with self.hmc.http.request(method, self.base + V1 + path, headers={**self.headers(user), **(headers or {})},
                                         json=body, data=data, params=params, timeout=aiohttp.ClientTimeout(total=30)) as r:
            answer = await r.text()
        if r.status == 404 and optional:
            return None, ""
        await self.refused(r, answer)
        self.read_sequence = int(r.headers.get("Ferrite-Event-Sequence") or 0)
        if not text:
            try:
                answer = json.loads(answer) if answer else None
            except ValueError:
                pass
        return answer, r.headers.get("ETag", "")

    async def call(self, *args, **kw):
        return (await self.exchange(*args, **kw))[0]

    @property
    def _cpc(self) -> str:
        return "/cpcs/" + quote(self.cpc["name"], safe="")

    async def request(self, method: str, path: str, user: str = "", **kw):
        url = urlsplit(path)
        query = dict(parse_qsl(url.query), **(kw.get("params") or {}))
        body = kw.get("json") or {}
        m = re.match(r"^/api/cpcs/([^/]+)/(.+)$", url.path)
        try:
            if not m or not self.cpc or m[1] != self.cpc["name"]:
                raise Refused(404, "No such CPC on this Support Element")
            rest = m[2]
            im = re.match(r"^images/([^/]+)/(.+)$", rest)
            if im:
                if im[1] not in [i["name"] for i in self.cpc.get("images", [])]:
                    raise Refused(404, "No such image")
                return 200, await self._image(method, im[1], im[2], user, body, query)
            return 200, await self._whole_cpc(method, rest, user, body)
        except Refused as e:
            return e.status, {"error": str(e)}

    def _not_served(self):
        return Refused(501, "This task is not available for a CPC of a Ferrite Support Element")

    async def _whole_cpc(self, method, rest, user, body):
        if method == "POST" and rest.startswith("actions/") and rest[8:] in CPC_TASK:
            action = rest[8:]
            job = await self._start_cpc_task(action, user, body.get("profile"))
            self._follow(self._report_cpc_task(job["id"], TASK_LABEL[action]))
            return {"task": job["id"], "profile": body.get("profile") or self.cpc.get("activation_profile", "")}
        if (method, rest) == ("GET", "profiles"):
            return await self._profiles()
        if (method, rest) == ("POST", "profiles/assign"):
            await self.call("PATCH", self._cpc, user, {"activation_profile": str(body.get("name", ""))})
            return {"ok": True}
        m = re.match(r"^profiles/(reset|load)/([^/]+)$", rest)
        if m and method == "PUT":
            return await self._put_profile(m[1], m[2], body, user)
        if m and method == "DELETE":
            return await self._delete_profile(m[1], m[2], user)
        if rest.split("/")[0] == "profile_data":
            return await self._profile_data(method, rest.partition("/")[2], user, body)
        if (method, rest) == ("GET", "sysinfo"):
            return self._sysinfo()
        if rest.split("/")[0] == "iocds":
            return await self._iocds(method, rest, user, body)
        if rest.split("/")[0] == "schedule":
            return await self._schedule(method, rest, user, body)
        if rest == "auto_activation":
            return await self._auto_activation(method, user, body)
        raise self._not_served()

    async def _image(self, method, image, rest, user, body, query):
        path = f"{self._cpc}/images/{quote(image, safe='')}"
        if method == "POST" and rest.startswith("actions/"):
            return await self._action(path, rest[8:], user, body)
        if (method, rest) == ("GET", "messages"):
            after = int(query.get("after") or 0)
            msgs = await (self._os_messages() if query.get("kind") == "os" else self._hw_messages())
            return [x for x in msgs if x["seq"] > after][-1000:]
        if (method, rest) == ("POST", "messages/delete"):
            for seq in body.get("seq", []):
                await self.call("DELETE", f"{self._cpc}/hardware-messages/{int(seq)}", user, optional=True)
            return {"ok": True}
        if (method, rest) == ("GET", "devices"):
            self.devices = await self.call("GET", self._cpc + "/devices")
            return {"live": bool(self.devices), "devices": [device_row(d) for d in self.devices]}
        if (method, rest) == ("GET", "profile"):
            return await self._image_profile(image)
        if rest == "dumps":
            return await self._dumps(method, path, rest, user)
        raise self._not_served()

    async def _action(self, path, action, user, body):
        if action in ("activate", "deactivate"):
            # The image is the CPC.  The request ends with the job, as the
            # image tasks of HERC-SE do.
            job = await self._start_cpc_task(action, user)
            ok, text = await self._outcome(job["id"], TASK_LABEL[action])
            if not ok:
                raise Refused(409, text)
            return {"ok": True}
        if action in ORDERS:
            op, takes_cpu, order = ORDERS[action]
            order = dict(order)
            cpu = str(body.get("cpu") or "")
            if cpu and takes_cpu:
                order["cpu"] = self._cpu(cpu)
            elif action in ("start_cp", "stop_cp"):
                raise Refused(400, "Select a CP")
            await self.call("POST", f"{path}/{op}", user, order)
            return {"ok": True}
        if action == "mount":
            return await self._mount(body, user)
        if action == "load":
            return await self._load(path, user, body)
        if action == "os_command":
            if body.get("priority"):
                raise Refused(400, "The integrated console of a Ferrite CPC has no priority messages")
            device = await self._integrated_console()
            await self.call("POST", f"{self._cpc}/consoles/{device}/input", user, {"text": str(body.get("text", ""))})
            return {"ok": True}
        if action == "display":
            return await self._display(path, user, body)
        if action == "address_match":
            return await self._address_match(path, user, body)
        if action == "alter_storage":
            return await self._alter(path, user, body)
        raise self._not_served()

    @staticmethod
    def _cpu(text) -> int:
        if not re.match(r"^[0-9A-Fa-f]{1,2}$", str(text)):
            raise Refused(400, "CPU must be a hexadecimal CPU address")
        return int(text, 16)

    async def _start_cpc_task(self, action, user, profile=None) -> dict:
        # The console asked its user before it ended a running system, and
        # HERC-SE's tasks do not ask again: force.
        body = {} if action == "activate" else {"force": True}
        if profile and action != "deactivate":
            body["reset_profile"] = str(profile)
        return await self.call("POST", f"{self._cpc}/{CPC_TASK[action]}", user, body)

    async def _load(self, path, user, body):
        if str(body.get("loadparm") or "").strip() or str(body.get("parm") or "").strip():
            raise Refused(400, "An S/370 has no load parameter: leave Load parameter and Parameters blank")
        address = device_number(body.get("address"))
        order = {"type": "clear" if body.get("clear") else "normal"}
        if body.get("store_status") and not body.get("clear"):
            order["store_status"] = True
        name, profile = await self._load_profile()
        if body.get("save"):
            changes = {"address": address, "ldipl": None, "clear": bool(body.get("clear"))}
            await self._change_profile("load", name, user, changes)
            profile = {**profile, **changes}
        # The profile's own address is a load by the profile, with its script.
        if not profile.get("address") or device_number(profile["address"]) != address:
            order["address"] = address
        job = await self.call("POST", path + "/load", user, order)
        self._follow(self._report_load(job["id"], path.rsplit("/", 1)[-1], address))
        return {"ok": True, "load": job["id"]}

    async def _display(self, path, user, body):
        cpu = self._cpu(body.get("cpu") or "0")
        what = body.get("what", "psw")
        if what == "storage":
            address = str(body.get("address") or "0").strip()
            length = int(body.get("length") or 256)
            if not re.match(r"^[0-9A-Fa-f]{1,8}$", address) or not 1 <= length <= 4096:
                raise Refused(400, "Address must be hexadecimal; length 1-4096")
            block = await self.call("GET", path + "/storage", user, params={
                "space": "virtual" if body.get("virtual") else "real", "address": address, "length": str(length), "cpu": str(cpu)})
            return {"ok": True, "lines": storage_lines(block)}
        if what not in ("psw", "gpr", "cr", "fpr"):
            raise Refused(400, "An S/370 has no access registers" if what == "ar" else "Unknown display")
        return {"ok": True, "lines": register_lines(what, await self.call("GET", f"{path}/cpus/{cpu}", user))}

    # ------------------------------------------------------------ profiles

    async def _load_profile(self) -> tuple:
        """The load profile a load without a name takes: the last reset
        profile's, else default."""
        reset = self.cpc.get("last_reset", {}).get("reset_profile") or self.cpc.get("activation_profile") or "default"
        name = (await self.call("GET", f"{self._cpc}/profiles/reset/{quote(reset, safe='')}", optional=True) or {}).get("load")
        name = name if isinstance(name, str) and name else "default"
        return name, await self.call("GET", f"{self._cpc}/profiles/load/{quote(name, safe='')}", optional=True) or {}

    async def _image_profile(self, image) -> dict:
        _, load = await self._load_profile()
        n = int(self.config.get("cpus") or 1)
        return {"name": image, "description": self.cpc.get("description", ""), "archmode": "S/370", "mode": "S/370",
                "mainsize": self.config.get("storage", 0), "numcpu": n, "maxcpu": n, "processors": {"CP": [n, 0]},
                "cpumodel": self.cpc.get("model", ""), "lparnum": "", "ostailor": "", "statements": [], "auto_load": False,
                "devices": [f"{d['number']} {d['type']}" for d in self.devices], "ctc": [], "ctc_remote": [], "ctc_iocp": True,
                "generated_config": json.dumps(self.config, indent=2),
                "load": {"address": load.get("address", ""), "clear": bool(load.get("clear")), "loadparm": "", "parm": "",
                         "store_status": False, "timeout": 60}}

    # ------------------------------------------------------------ messages

    async def _integrated_console(self) -> str:
        rows = await self.call("GET", self._cpc + "/consoles")
        device = next((c["device"] for c in rows if c.get("backend") == "integrated"), None)
        if not device:
            raise Refused(409, "The CPC is not activated" if not rows else "The CPC has no integrated console")
        return device

    async def _os_messages(self) -> list:
        try:
            device = await self._integrated_console()
        except Refused:
            return []
        return [console_message(x) for x in await self.call("GET", f"{self._cpc}/consoles/{device}/output")]

    async def _hw_messages(self) -> list:
        return [hardware_message(x) for x in await self.call("GET", self._cpc + "/hardware-messages")]

    # ---------------------------------------------------------------- jobs

    def _follow(self, coro):
        task = asyncio.create_task(coro)
        self._followers.add(task)
        task.add_done_callback(self._followers.discard)

    async def _job(self, jid: str, limit: float = 3600):
        """Each state of a job as it changes, the last one ended: from the
        event stream, and read now and then in case the stream drops."""
        queue = asyncio.Queue()
        self.waits.setdefault(jid, []).append(queue)
        end = time.monotonic() + limit
        job = None          # read it first: it may have ended before anyone listened
        try:
            while time.monotonic() < end:
                if job is None:
                    try:
                        job = await self.call("GET", f"/jobs/{jid}")
                    except Refused as e:
                        yield {"state": "failed", "error": {"detail": f"The Support Element no longer knows the task: {e}"}}
                        return
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
                if job:
                    yield job
                    if job["state"] not in ("running", "cancelling"):
                        return
                try:
                    job = await asyncio.wait_for(queue.get(), 5)
                except asyncio.TimeoutError:
                    job = None
            yield {"state": "failed", "error": {"detail": "The Support Element did not report the outcome"}}
        finally:
            self.waits[jid].remove(queue)
            if not self.waits[jid]:
                del self.waits[jid]

    async def _outcome(self, jid, label, step=None) -> tuple:
        job, last = {}, None
        async for job in self._job(jid):
            if step and job.get("progress") and job["progress"] != last:
                last = job["progress"]
                await step(last[0].upper() + last[1:])
        if job.get("state") == "succeeded":
            return True, f"{label} of {self.cpc['name']} completed"
        if job.get("state") == "cancelled":
            return False, f"{label} of {self.cpc['name']} was cancelled"
        return False, problem_text(job.get("error"), 0)

    async def _publish(self, event: dict):
        await self.hmc.console.hub.publish(dict(event, se=self.d["id"], cpc=self.cpc["name"]))

    async def _report_cpc_task(self, jid, label):
        async def step(text):
            await self._publish({"type": "cpctask", "id": jid, "step": text})
        await asyncio.sleep(0.2)        # the answer to the request goes first
        ok, text = await self._outcome(jid, label, step)
        await self._publish({"type": "cpctask", "id": jid, "done": True, "ok": ok, "text": text})

    async def _report_load(self, jid, image, address):
        await asyncio.sleep(0.2)
        ok, text = await self._outcome(jid, f"Load from {address}")
        await self._publish({"type": "load", "image": image, "id": jid, "ok": ok, "text": text})

    # --------------------------------------------------------------- state

    def _cpc_info(self) -> dict:
        images = []
        n = int(self.config.get("cpus") or 1)
        for img in self.cpc.get("images", []):
            s = image_summary(self.cpc, img, self.mips, self.compare)
            s.update(description=self.cpc.get("description", ""), numcpu=n, maxcpu=n, processors={"CP": [n, 0]},
                     mode="S/370", archmode="S/370", mainsize=self.config.get("storage", 0), unread_hw=0,
                     chpids=channel_paths(self.devices, self.path_types, s["state"] == "active"))
            images.append(s)
        return {"id": self.cpc["name"], "name": self.cpc["name"], "type": self.cpc.get("model", ""), "model": "",
                "serial": self.cpc.get("serial") or str(self.config.get("cpu_id", ""))[2:8],
                "status": self._cpc_status(images), "activation_profile": self.cpc.get("activation_profile", ""),
                "last_reset_profile": self.cpc.get("last_reset", {}).get("reset_profile", ""),
                "iocds": self.cpc.get("last_reset", {}).get("iocds", ""), "auto_activation": bool(self.ops.get("auto_activation")),
                "se": {"name": self.d["name"], "reachable": True}, "images": images}

    @staticmethod
    def _cpc_status(images) -> str:
        st = {i["status"] for i in images}
        if st & {"Disabled wait", "Check stopped", "Status check"}:
            return "Exceptions"
        return "Operating" if "Operating" in st else "Not operating"

    def _sysinfo(self) -> dict:
        info = self.cpcs[0]
        v = self.version
        return {"cpc": {k: info[k] for k in ("name", "type", "model", "serial")},
                "se": {"name": self.d["name"], "version": f"Ferrite {v.get('ferrite', '')}"},
                "hercules": [f"Ferrite {v.get('ferrite', '')} (commit {v.get('commit', '-')})",
                             f"CPU identification {self.config.get('cpu_id', '-')}",
                             "Facilities: " + (", ".join(self.config.get("facilities") or []) or "standard")],
                "host": {"system": "-", "machine": "-", "processors": "-", "processor": "", "memory": 0, "memory_free": 0,
                         "load": [], "uptime": 0},
                "disk": {"total": 0, "free": 0, "path": ""},
                "images": [{"name": i["name"], "status": i["status"], "archmode": i["archmode"], "numcpu": i["numcpu"],
                            "mainsize": i["mainsize"], "processors": f"{i['numcpu']} CP", "mode": i["mode"],
                            "cpu_id": self.config.get("cpu_id", ""), "devices": len(self.devices),
                            "chpids": [c["id"] for c in i["chpids"]]} for i in info["images"]]}

    async def refresh(self):
        try:
            async with self.hmc.http.get(self.base + "/api/version", timeout=aiohttp.ClientTimeout(total=10)) as r:
                self.version = await r.json(content_type=None)
            rows = await self.call("GET", "/cpcs")
            if not rows:
                raise RuntimeError("The Support Element has no CPC")
            path = "/cpcs/" + quote(rows[0]["name"], safe="")
            cpc = await self.call("GET", path)
            self.read_at = self.read_sequence
            self.config = await self.call("GET", path + "/configuration")
            self.devices = await self.call("GET", path + "/devices")
            self.path_types = await self._read_path_types(path, cpc.get("last_reset", {}).get("iocds"))
            self.cpc = cpc
            self.cpcs = [self._cpc_info()]
            self.reachable = True
            self.last_error = ""
        except Exception as e:
            self.reachable = False
            self.last_error = str(e) or type(e).__name__

    async def _read_path_types(self, path, slot) -> dict:
        if not slot or not tomllib:
            return {}
        try:
            data = await self.call("GET", f"{path}/iocds/{slot}/data", optional=True)
            if isinstance(data, str):
                data = tomllib.loads(data)
        except (Refused, tomllib.TOMLDecodeError):
            return {}
        self.units = {f"{c['number']:03X}": c.get("unit", "") for c in (data or {}).get("control_units", [])
                      if isinstance(c.get("number"), int)}
        return {f"{p['chpid']:02X}": CHANNEL_TYPE.get(p.get("kind"), p.get("kind", ""))
                for p in (data or {}).get("paths", []) if isinstance(p.get("chpid"), int)}

    # -------------------------------------------------------------- events

    async def stream(self):
        async with self._socket("/events") as ws:
            sub = {"type": "subscribe", "topics": TOPICS}
            if self.instance:
                sub.update(instance=self.instance, since=self.seen)     # what was missed, or a gap
            await ws.send_json(sub)
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                ev = json.loads(msg.data)
                if ev["type"] == "error":
                    raise RuntimeError(problem_text(ev.get("problem"), 0))
                if ev["type"] == "subscribed":
                    if ev["instance"] != self.instance:
                        self.instance, self.seen = ev["instance"], ev["sequence"]
                    # the state is read after the subscription, so nothing falls between
                    await self.refresh()
                    if not self.reachable:
                        raise RuntimeError(self.last_error)
                    await self.connected()
                    await self._instance_seen(ev["instance"])
                    self._note_operating()
                    if self._activated():
                        await self._read_compares(f"{self._cpc}/images/{quote(self.cpc['images'][0]['name'], safe='')}")
                    continue
                self.seen = max(self.seen, ev.get("sequence", 0))
                await self._event(ev)

    async def _event(self, ev: dict):
        kind = ev["type"]
        if kind == "job":
            for queue in self.waits.get(ev["job"]["id"], []):
                queue.put_nowait(ev["job"])
        elif kind == "status":
            if ev["sequence"] > self.read_at:
                await self._status(ev["status"])
        elif kind == "rate":
            mips = round(sum(r.get("mips") or 0 for r in ev.get("rates", [])), 2)
            if mips != self.mips:
                self.mips = mips
                await self._publish_status()
        elif kind == "console":
            await self._to_images({"type": "osmsg", "msg": console_message(ev["console"])})
        elif kind == "hardware-message":
            added = ev["hardware_message"].get("added")
            if added:
                await self._to_images({"type": "hwmsg", "msg": hardware_message(added)})
        elif kind == "gap":
            await self.refresh()
            await self.hmc.publish_inventory()

    async def _status(self, cpc: dict):
        def shape(c):       # what the devices and the channel paths depend on
            return (c.get("last_reset"), c.get("activation_profile"), c.get("description"),
                    [(i["name"], i["state"] == "not-activated") for i in c.get("images", [])])
        changed = shape(cpc) != shape(self.cpc)
        self.cpc = cpc
        self._note_operating()
        if self.compare and any(c["state"] == "stopped" for i in cpc.get("images", []) for c in i.get("cpus", [])):
            await self._read_compares(f"{self._cpc}/images/{quote(cpc['images'][0]['name'], safe='')}")
        if not any(c["state"] == "operating" for i in cpc.get("images", []) for c in i.get("cpus", [])):
            self.mips = 0.0
        if changed:
            await self.refresh()
            await self.hmc.publish_inventory()
        await self._publish_status()

    async def _publish_status(self):
        self.cpcs = [self._cpc_info()]
        for img in self.cpc.get("images", []):
            await self._publish({"type": "status", "image": img["name"], "summary": image_summary(self.cpc, img, self.mips, self.compare)})

    async def _to_images(self, event: dict):
        for img in self.cpc.get("images", []):
            await self._publish(dict(event, image=img["name"]))

    # ------------------------------------------------------------ consoles

    async def console(self, ws, cpc, image, kind, user):
        try:
            await (self._console_3270 if kind == "3270" else self._console_line)(ws, user)
        except (Refused, aiohttp.ClientError, asyncio.TimeoutError) as e:
            if not ws.closed:
                await ws.send_json({"type": "error", "text": f"Could not open the console: {e}"})
        if not ws.closed:
            await ws.close()

    @staticmethod
    async def _both(*coros):
        """Run both directions until one ends."""
        tasks = [asyncio.create_task(c) for c in coros]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            for t in tasks:
                t.cancel()

    async def _console_3270(self, ws, user):
        """A session with the CPC's TN3270 server, through the SE: the session
        menu of the CPC, or the first free display."""
        if not self.cpc.get("tn3270"):
            raise Refused(409, "the CPC is not activated, or has no TN3270 server")
        async with self._socket(self._cpc + "/tn3270", user) as up:
            tel = TelnetConsole(0, "3270", "")
            tel.reader = tel.writer = _WebSocketStream(up)
            await ws.send_json({"type": "connected", "interface": "TN3270", "device": "of the CPC's choice"})

            async def to_browser():
                async for record in tel.read():
                    await ws.send_bytes(record)

            async def to_cpc():
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.BINARY:
                        await tel.send(msg.data)

            await self._both(to_browser(), to_cpc())

    async def _console_line(self, ws, user):
        """The integrated 3215: the lines it has printed, then each new one."""
        device = await self._integrated_console()
        async with self._socket("/events") as up:
            await up.send_json({"type": "subscribe", "topics": ["console"]})
            await asyncio.wait_for(up.receive(), 10)    # subscribed: what follows is not lost
            await ws.send_json({"type": "connected", "interface": "Integrated console", "device": device})

            async def show(line):
                await ws.send_bytes((line.get("text", "") + "\r\n").encode("latin-1", "replace"))

            last = 0
            for line in await self.call("GET", f"{self._cpc}/consoles/{device}/output"):
                last = line["sequence"]
                await show(line)

            async def to_browser():
                async for msg in up:
                    ev = json.loads(msg.data) if msg.type == aiohttp.WSMsgType.TEXT else {}
                    line = ev.get("console")
                    if line and line["device"] == device and line["sequence"] > last:
                        await show(line)

            async def to_cpc():
                typed = b""
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.BINARY:
                        continue
                    *lines, typed = (typed + msg.data).split(b"\n")
                    for line in lines:
                        try:
                            await self.call("POST", f"{self._cpc}/consoles/{device}/input", user,
                                            {"text": line.decode("utf-8", "replace").rstrip("\r")})
                        except Refused as e:
                            await ws.send_json({"type": "error", "text": str(e)})

            await self._both(to_browser(), to_cpc())
