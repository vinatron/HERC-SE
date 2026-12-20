"""Support Element: runs on the Linux server that hosts Hercules.

It owns one CPC.  Each image (LPAR) of the CPC is a Hercules process started
from the image's activation profile.  The SE serves its own console and an
API that a Hardware Management Console reaches with the SE's API token.
"""

import argparse
import json
import asyncio
import os
import sys
import platform
import re
import secrets
import shutil
import socket
import time

from aiohttp import web

from . import common, netdiag
from . import __version__
from .common import ACTION_TASK, Console, ConfigFile
from .console import TelnetConsole, console_devices
from .osc import is_hercules_logo
from .hercules import HERCULES_BIN, HerculesImage, build_config, end_orphans
from .media import MediaLibrary, chpid_type, device_class, option, parse_devlist, profile_devices, OPTION_RE
from .osa import OsaFacilities
from .reset import ResetProfiles
from .shared_io import SharedIO
from .hmc_shared import SEEndpoint
from .storage.attach import StorageSystems
from .tape.attach import TapeLibraries
from .dynio import DynamicIO, key_of
from .ctc import CtcSE
from .osaport import OsaPorts
from .tapelock import TapeLock
from . import iocp
from .schedule import Scheduler
from .profile_data import ProfileData
from .activity import ActivityProfiles
from .shadow import ShadowFiles
from .hao import AutomaticOperator, check_rules
from . import backup
from . import processors as ptypes

NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]{0,7}$")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

DEFAULT_PROFILE = {
    "description": "",
    "archmode": "z/Arch",
    "mainsize": 1024,
    "mode": ptypes.DEFAULT_MODE,
    "numcpu": 1,
    "maxcpu": 0,
    "cpumodel": "3906",
    "lparnum": "01",
    "ostailor": "LINUX",
    "pgmprdos": "RESTRICTED",
    "devices": [],
    "statements": [],
    "load": {"address": "", "loadparm": "", "parm": "", "clear": True, "store_status": False, "timeout": 60},
    "auto_load": False,
    "console3270": "",
    "console_ascii": "",
    "osc3215": [],
    "time_offset": None,
}


def time_offset(v) -> dict | None:
    """The Logical partition time offset of an image profile (SE Operations
    Guide, image profile General page and Time Offset window): the partition's
    clock is set ahead of or behind the CPC's time by hours and quarter hours.
    Hercules has no offset in days (TZOFFSET is at most 23:59, YROFFSET whole
    years), so whole years stand in for the guide's days (a Hercules
    extension; a multiple of 4, as Hercules sets other year offsets wrongly).
    None when not used."""
    if not v:
        return None
    if not isinstance(v, dict):
        raise ValueError("The time offset is a set of values")
    try:
        hours, minutes, years = int(v.get("hours") or 0), int(v.get("minutes") or 0), int(v.get("years") or 0)
    except (TypeError, ValueError):
        raise ValueError("The time offset's years, hours and minutes are numbers")
    if not 0 <= hours <= 23:
        raise ValueError("The time offset's hours are 0-23")
    if minutes not in (0, 15, 30, 45):
        raise ValueError("The time offset's minutes are 0, 15, 30 or 45")
    if not 0 <= years <= 96:
        raise ValueError("The time offset's years are 0-96")
    if v.get("direction", "ahead") not in ("ahead", "behind"):
        raise ValueError("The time offset sets the clock ahead or behind")
    if years % 4:
        # Hercules 4.x sets a wrong date for a YROFFSET that is not a whole
        # number of leap-year cycles: months off ahead, a day off behind.
        raise ValueError("The time offset's years must be a multiple of 4 (Hercules sets other year offsets wrongly)")
    if not (hours or minutes or years):
        raise ValueError("Enter a time offset, or clear Logical partition time offset")
    return {"direction": v.get("direction", "ahead"), "years": years, "hours": hours, "minutes": minutes}


def clean(value, field, maxlen=200):
    value = str(value or "")
    if CONTROL_CHARS.search(value) or len(value) > maxlen:
        raise ValueError(f"{field} contains characters that are not allowed or is too long")
    return value.strip()


# Control unit types, as an IOCP names them, for Hercules device types.
CU_TYPES = {
    **dict.fromkeys(["3390", "3380", "3375", "3350", "3340", "3330", "2314", "2311", "2305", "9345"], "3990"),
    **dict.fromkeys(["3370", "9332", "9335", "9336", "0671", "3310", "9313"], "6310"),
    **dict.fromkeys(["3480", "3490"], "3490"), "3590": "3590",
    **dict.fromkeys(["3410", "3411", "3420", "3422", "3430", "8809", "9347", "9348"], "3803"),
    **dict.fromkeys(["2501", "3505", "3525", "1442", "1403", "3203", "3211"], "2821"),
    **dict.fromkeys(["3270", "3287"], "OSC"), "3215/40": "OSC",
    **dict.fromkeys(["QETH", "OSA", "OSD", "LCS"], "OSA"),
    **dict.fromkeys(["CTCI", "CTCE", "CTCT", "3088", "PTP"], "FCTC"),
    **dict.fromkeys(["3215", "1052"], "3215"),
}


def cu_type(devtype: str) -> str:
    t = devtype.upper()
    return CU_TYPES.get(t) or CU_TYPES.get(t.split("-")[0]) or t.split("-")[0]


def load_values(ld: dict) -> dict:
    """The load settings of a Load window or a load profile.  Store status
    applies to a Normal load only; the time-out is 60 to 600 seconds, as in
    the Support Element's load profile."""
    try:
        timeout = int(ld.get("timeout") or 60)
    except (TypeError, ValueError):
        raise ValueError("The time-out value is a number of seconds")
    if not 60 <= timeout <= 600:
        raise ValueError("The time-out value is 60 to 600 seconds")
    clear = bool(ld.get("clear", True))
    return {
        "address": clean(ld.get("address", ""), "Load address"),
        "loadparm": clean(ld.get("loadparm", ""), "Load parameter", 8),
        "parm": clean(ld.get("parm", ""), "Operating system parameter", 64),
        "clear": clear,
        "store_status": bool(ld.get("store_status")) and not clear,
        "timeout": timeout,
    }


class SupportElement:
    def __init__(self, config_path: str, data_dir: str, background: str = "auto"):
        self.config = ConfigFile(config_path, {})
        self.data_dir = data_dir
        self.console = Console(self.config, "se", background)
        self.images: dict[str, HerculesImage] = {}
        for name in self.config.data.get("images", {}):
            self._make_image(name)
        self.media = MediaLibrary(self)
        self.osa = OsaFacilities(self)
        self.osaport = OsaPorts(self)
        self.tapelock = TapeLock(self)
        self.reset = ResetProfiles(self)
        self.shared_io = SharedIO(self)
        self.hmc_shared = SEEndpoint(self)
        self.storage = StorageSystems(self)     # DS8884 storage systems (Hercules extension)
        self.tape = TapeLibraries(self)         # TS7700-style tape libraries (Hercules extension)
        self.dynio = DynamicIO(self)            # dynamic I/O (Hercules extension)
        self.ctc = CtcSE(self)
        self.io_config = iocp.IOConfig(self)
        self.schedule = Scheduler(self)
        self.profile_data = ProfileData(self)
        self.activity = ActivityProfiles(self)
        self.shadow = ShadowFiles(self)
        self.hao = AutomaticOperator(self)
        self.backup = backup.SEBackup(self)
        self._load_watch: dict = {}

    @property
    def cpc(self) -> dict:
        return self.config.data.get("cpc", {})

    def reload_images(self):
        """Images for the image profiles, after the profiles were replaced
        (Restore Critical Data); only while no image is active."""
        names = set(self.config.data.get("images", {}))
        for name in list(self.images):
            if name not in names:
                del self.images[name]
        for name in sorted(names - set(self.images)):
            self._make_image(name)

    def _make_image(self, name: str) -> HerculesImage:
        img = HerculesImage(name, os.path.join(self.data_dir, "images", name), self._emit)
        # tape libraries follow their drives from Hercules' messages (a query
        # would take the partition's other messages while it waits)
        img.line_hooks.append(lambda line, n=name: self.tape.on_line(n, line) if hasattr(self, "tape") else None)
        img.os_hooks.append(lambda text, n=name: self.tape.on_os(n, text) if hasattr(self, "tape") else None)
        self.images[name] = img
        return img

    async def _emit(self, event: dict):
        event["cpc"] = self.cpc.get("name", "")
        if event.get("type") == "status" and event.get("image") in self.images and "summary" in event:
            event["summary"]["chpids"] = self.chpids(event["image"])
        await self.console.hub.publish(event)

    def cpc_status(self) -> str:
        statuses = [i.status_text() for i in self.images.values()]
        if any(s in ("Disabled wait", "Check stopped") for s in statuses):
            return "Exceptions"
        if any(s == "Operating" for s in statuses):
            return "Operating"
        return "Not operating"

    def cpc_info(self) -> dict:
        images = []
        for name, img in sorted(self.images.items()):
            prof = self.config.data["images"].get(name, {})
            s = img.summary()
            s["description"] = prof.get("description", "")
            s["numcpu"] = prof.get("numcpu", 1)
            s["maxcpu"] = max(int(prof.get("maxcpu") or 0), s["numcpu"])
            s["processors"] = ptypes.of_profile(prof)
            s["mode"] = prof.get("mode", ptypes.DEFAULT_MODE)
            s["mainsize"] = prof.get("mainsize", 0)
            s["archmode"] = prof.get("archmode", "z/Arch")
            s["unread_hw"] = 0
            s["chpids"] = self.chpids(name)
            images.append(s)
        return {
            "id": self.cpc.get("name", ""),
            "name": self.cpc.get("name", ""),
            "type": self.cpc.get("type", ""),
            "model": self.cpc.get("model", ""),
            "serial": self.cpc.get("serial", ""),
            "status": self.cpc_status(),
            "activation_profile": self.reset.assigned,
            "last_reset_profile": self.cpc.get("last_reset_profile", ""),
            "iocds": self.cpc.get("iocds_active") or "",
            "auto_activation": bool(self.cpc.get("auto_activation")),
            "se": {"name": self.config.data.get("console_name", ""), "reachable": True},
            "images": images,
        }

    def chpids(self, name: str) -> list:
        """An image's channel paths.  Hercules puts each device on the channel
        path of its device number's high byte (device 0580: CHPID 05)."""
        img = self.images[name]
        paths, types = {}, {}
        for d in self.image_devices(name):
            paths.setdefault(d["chpid"], []).append(d["devnum"])
            types.setdefault(d["chpid"], []).append("3215/40" if d["osc3215"] else d["type"])
        out = []
        for chpid, devs in sorted(paths.items()):
            if not img.running or img.state == "activating":
                status = "Not activated"
            elif chpid in img.offline_chpids:
                status = "Stopped"
            else:
                status = "Operating"
            ctype = chpid_type(types[chpid])
            cfg = self.io_config.active()
            if cfg is not None and name in cfg["partitions"]:
                ctype = cfg["chpids"].get(f"{cfg['partitions'][name]['css']}.{chpid}", {}).get("type", ctype)
            out.append({"id": chpid, "status": status, "devices": devs, "type": ctype})
        return out

    def device_lines(self, name: str, choose_ports: bool = False) -> tuple[list, list]:
        """The device statements an image is activated with, and any problems:
        its image profile's I/O page, or in IOCP Mode the active IOCDS's
        devices for the partition (with the device map's files; the SYSG
        integrated console stays in the profile, as IOCP does not define it),
        then the shared I/O devices it is in the candidate list of."""
        prof = self.config.data["images"].get(name, {})
        cfg = self.io_config.active()
        problems = []
        self.tape.reset(name)
        if cfg is None:
            lines = list(prof.get("devices", []))
        elif name not in cfg["partitions"]:
            lines = []
            problems.append(f"Partition {name} is not defined in the active IOCDS {self.cpc.get('iocds_active')}")
        else:
            devs, problems = iocp.partition_devices(cfg, name, self.io_config.devmap,
                                                    storage=self.storage.iocp_resolver(cfg, name),
                                                    tape=self.tape.iocp_resolver(cfg, name))
            lines = self.osaport.member_lines(name, [d["statement"] for d in devs if d["statement"]])
            lines += [l for l in prof.get("devices", []) if len(l.split()) > 1 and l.split()[1].upper() == "SYSG"]
        lines, more, _ = self.storage.resolve_lines(lines)      # ds8k:NAME/LLVV files: storage system volumes
        problems = problems + more
        lines, more = self.tape.resolve_lines(name, lines)      # tl:NAME/VTDnnn files: tape library drives
        problems = problems + more
        own = {d["devnum"] for d in profile_devices(lines)}
        lines += [l for l in self.shared_io.client_lines(name) if l.split()[0] not in own]
        own |= {l.split()[0] for l in self.shared_io.client_lines(name)}
        for l in self.hmc_shared.client_lines(name, usable_only=True):
            if l.split()[0] in own:
                problems.append(f"Device {l.split()[0]} of the HMC's Shared DASD Server is not given to {name}: "
                                "the partition defines that device number itself")
            else:
                own.add(l.split()[0])
                lines.append(l)
        problems += self.hmc_shared.problems(name)
        ctc, more = self.ctc.lines(name, own, choose=choose_ports)    # CTC connections (CTCE)
        return lines + ctc, problems + more

    def image_devices(self, name: str) -> list:
        """An image's devices (profile_devices entries), with the channel path
        the IOCDS gives each in IOCP Mode, and shared ones marked."""
        prof = self.config.data["images"].get(name, {})
        lines, _ = self.device_lines(name)
        shared = {l.split()[0].upper() for l in self.shared_io.client_lines(name) + self.hmc_shared.client_lines(name)}
        devs = profile_devices(lines, prof.get("osc3215", []))
        cfg = self.io_config.active()
        if cfg is not None and name in cfg["partitions"]:
            chpids = {d["devnum"]: d["partitions"][name] for d in cfg["devices"] if name in d["partitions"]}
            devs = [dict(d, chpid=chpids.get(d["devnum"], d["chpid"])) for d in devs]
        return [dict(d, shared=d["devnum"] in shared, storage=self.storage.label(d["options"]),
                     tape_library=self.tape.label(name, d["devnum"])) for d in devs]

    def device_files(self, name: str) -> dict:
        """devnum -> file for an image's devices: its profile, as changed by
        Mount Media since it was activated."""
        files = {d["devnum"]: d["file"] for d in self.image_devices(name)}
        files.update(self.images[name].mounted)
        return files

    def image(self, request) -> HerculesImage:
        if request.match_info["cpc"] != self.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}',
                                   content_type="application/json")
        name = request.match_info["image"]
        if name not in self.images:
            raise web.HTTPNotFound(text='{"error":"No such image"}', content_type="application/json")
        return self.images[name]

    # ---------------------------------------------------------------- routes

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[common.error_middleware])
        self.console.add_routes(app)
        self.media.add_routes(app)
        r = app.router
        r.add_post("/api/setup", self.setup)
        r.add_get("/api/cpcs", self.list_cpcs)
        r.add_get("/api/cpcs/{cpc}/images/{image}/messages", self.messages)
        r.add_post("/api/cpcs/{cpc}/images/{image}/messages/delete", self.delete_messages)
        r.add_post("/api/cpcs/{cpc}/images/{image}/actions/{action}", self.action)
        r.add_get("/api/cpcs/{cpc}/images/{image}/devices", self.devices)
        r.add_get("/api/cpcs/{cpc}/sysinfo", self.sysinfo)
        r.add_get("/api/cpcs/{cpc}/storage", self.storage_info)
        r.add_get("/api/console-info", self.console_info)
        netdiag.routes_for(self.console, r)
        r.add_get("/api/cpcs/{cpc}/sioc", self.sioc)
        self.osa.routes(r)
        self.reset.routes(r)
        self.shared_io.routes(r)
        self.hmc_shared.routes(r)
        self.storage.routes(r)
        self.tape.routes(r)
        self.dynio.routes(r)
        self.ctc.routes(r)
        self.io_config.routes(r)
        self.schedule.routes(r)
        self.profile_data.routes(r)
        self.activity.routes(r)
        self.shadow.routes(r)
        self.hao.routes(r)
        self.backup.routes(r)
        r.add_get("/api/cpcs/{cpc}/images/{image}/profile", self.get_profile)
        r.add_put("/api/cpcs/{cpc}/images/{image}/profile", self.put_profile)
        r.add_delete("/api/cpcs/{cpc}/images/{image}/profile", self.delete_profile)
        r.add_get("/api/cpcs/{cpc}/images/{image}/console/{kind}", self.console_ws)
        r.add_get("/api/se/token", self.get_token)
        r.add_post("/api/se/token", self.new_token)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        return app

    async def setup(self, request):
        if self.console.configured:
            return web.json_response({"error": "This Support Element is already set up"}, status=409)
        body = await request.json()
        common.check_setup_key(body)
        cpc = body.get("cpc", {})
        serial = clean(cpc.get("serial", ""), "Serial", 6).upper() or secrets.token_hex(3).upper()
        if not re.match(r"^[0-9A-F]{6}$", serial):
            return web.json_response({"error": "Serial number must be 6 hexadecimal digits"}, status=400)
        # The CPC name defaults to the serial number (Hercules' CPUSERIAL).
        name = clean(cpc.get("name", ""), "CPC name", 8).upper() or serial
        if not NAME_RE.match(name):
            return web.json_response({"error": "CPC name must be 1-8 letters or digits"}, status=400)
        common.default_users(self.config, body.get("password", ""))
        self.config.data.update({
            "console_name": clean(body.get("console_name", "") or name + "SE", "Console name", 16).upper(),
            "api_token": secrets.token_urlsafe(32),
            "cpc": {"name": name, "type": clean(cpc.get("type", "3906"), "Type", 8),
                    "model": clean(cpc.get("model", "M01"), "Model", 8), "serial": serial},
            "images": {},
        })
        self.config.save()
        self.console.log_event("SETUP", f"Support Element set up for CPC {name}")
        return web.json_response({"ok": True, "api_token": self.config.data["api_token"]})

    async def list_cpcs(self, request):
        self.console.require(request)
        return web.json_response([self.cpc_info()] if self.cpc else [])

    async def messages(self, request):
        kind = request.query.get("kind", "hw")
        self.console.require(request, "hwmsg" if kind == "hw" else "osmsg")
        img = self.image(request)
        after = int(request.query.get("after", "0"))
        src = img.hw_messages if kind == "hw" else img.os_messages
        return web.json_response([m for m in src if m["seq"] > after][-1000:])

    async def delete_messages(self, request):
        """Delete hardware messages from an image's message log."""
        user, _ = self.console.require(request, "hwmsg")
        img = self.image(request)
        seqs = set((await request.json()).get("seq", []))
        keep = [m for m in img.hw_messages if m["seq"] not in seqs]
        img.hw_messages.clear()
        img.hw_messages.extend(keep)
        return web.json_response({"ok": True})

    async def action(self, request):
        action = request.match_info["action"]
        task = ACTION_TASK.get(action)
        if not task:
            return web.json_response({"error": f"Unknown task {action}"}, status=404)
        user, _ = self.console.require(request, task)
        img = self.image(request)
        body = await request.json() if request.can_read_body else {}
        profile = self.config.data["images"][img.name]
        result = {"ok": True}

        if action == "activate":
            lid = await self.activate_image(img, user)
            if lid:
                result["load"] = lid
        elif action == "deactivate":
            await self.deactivate_image(img)
        elif action == "mount":
            # Mount Media: put a media library file on a device, or unload it.
            devnum = str(body.get("devnum", "")).upper().strip()
            if not re.match(r"^[0-9A-F]{3,4}$", devnum):
                return web.json_response({"error": "Give a device number"}, status=400)
            devnum = devnum.zfill(4)
            devs = {d["devnum"]: d for d in self.image_devices(img.name) if not d["shared"]}
            if devnum not in devs:
                if any(d["devnum"] == devnum for d in self.image_devices(img.name)):
                    return web.json_response({"error": f"Device {devnum} is a shared device: its image file is set by the shared I/O configuration (the reset profile's Shared I/O page, or the IOCDS's device map)"}, status=409)
                return web.json_response({"error": f"Device {devnum} is not in the image's I/O configuration"}, status=400)
            if devs[devnum]["chpid"] in img.offline_chpids:
                return web.json_response({"error": f"Channel path {devs[devnum]['chpid']} of device {devnum} is configured off. Configure it on first."}, status=409)
            cls = device_class(devs[devnum]["type"])
            if cls not in ("tape", "dasd", "card", "print"):
                return web.json_response({"error": f"Media cannot be mounted on device {devnum} ({devs[devnum]['type']})"}, status=400)
            options = str(body.get("options", "")).split()
            bad = [o for o in options if not OPTION_RE.match(o)]
            if bad:
                return web.json_response({"error": f"Option not allowed: {bad[0]}"}, status=400)
            name = str(body.get("media", "")).strip()
            if name or body.get("configured"):
                if name:
                    path = self.media.path(name)
                    if not os.path.isfile(path):
                        return web.json_response({"error": f"{name} is not in the media library"}, status=400)
                else:
                    # the device's own file (image profile, or the IOCDS's device map)
                    path = devs[devnum]["file"]
                    if not path:
                        return web.json_response({"error": f"Device {devnum} has no file in its configuration"}, status=400)
                    if not os.path.isfile(path):
                        return web.json_response({"error": f"{path} does not exist"}, status=400)
                    name = os.path.basename(path)
                async with self.tapelock.lock:
                    if cls == "tape":
                        h = await self.tapelock.holder(path, img.name, devnum)
                        if h and h[0] == img.name:
                            return web.json_response({"error": f"{name} is already mounted on device {h[1]} of this "
                                                      "partition. Unload it there first."}, status=409)
                        if h:
                            return web.json_response({"error": f"{name} is mounted on {h[0]} {h[1]}. A tape file is used by one "
                                                      f"partition at a time: unload it on {h[0]} first (Mount Media, or "
                                                      "the operating system's rewind and unload)."}, status=409)
                    await img.command(" ".join(["devinit", devnum, path, *options]))
                    img.mounted[devnum] = path
                    if cls == "tape":
                        await img.query(f"devlist {devnum}", limit=1.5)
                self.console.log_event(user, f"Mounted {name} on {self.cpc['name']}.{img.name} {devnum}")
            else:
                if cls != "tape":
                    return web.json_response({"error": "Only a tape can be unloaded; mount another file instead"}, status=400)
                await img.command(f"devinit {devnum} *")
                img.mounted[devnum] = ""
                self.console.log_event(user, f"Unloaded the tape on {self.cpc['name']}.{img.name} {devnum}")
            await self._emit({"type": "media"})
        elif action == "configure_chpid":
            # Configure Channel Path On/Off: Hercules has no channel path
            # command, so the devices on the path are detached, and attached
            # again from the profile (with any media mounted since).  The
            # guest is told of both, as for a real channel path.
            chpid = str(body.get("chpid", "")).upper().zfill(2)
            online = bool(body.get("online"))
            devs = [d for d in self.image_devices(img.name) if d["chpid"] == chpid]
            if not re.match(r"^[0-9A-F]{2}$", chpid) or not devs:
                return web.json_response({"error": f"The image has no channel path {chpid}"}, status=400)
            if online == (chpid not in img.offline_chpids):
                return web.json_response({"ok": True, "unchanged": True})
            async with self.tapelock.lock:     # serially shared tape
                await self._configure(img, chpid, devs, online)
            await img._hw("SE0020I", f"Channel path {chpid} configured {'on' if online else 'off'} ({len(devs)} device(s))")
            self.console.log_event(user, f"Configured channel path {chpid} of {self.cpc['name']}.{img.name} {'on' if online else 'off'}")
            await self._emit({"type": "inventory"})
        elif action.startswith(("osa_", "osc_")):
            r = await self.osa.action(user, img, profile, action, body)
            if isinstance(r, web.Response):
                return r
            result.update(r)
        elif action == "load_media":
            # Load from Removable Media or Server: a list-directed (.ins)
            # load of software in the media library.  Assigned for operating
            # system use, the guest can read the whole media through SCLP
            # disk I/O (Linux hmcdrv); otherwise that is turned off.
            name = clean(body.get("media", ""), "Media", 100)
            dest = await self.media.software_dir(name)
            ins = str(body.get("ins", ""))
            if ins not in self.media.ins_files(dest):
                return web.json_response({"error": f"Select the software to load from {name}"}, status=400)
            path = os.path.join(dest, ins)
            if re.search(r"\s", path):
                return web.json_response({"error": "The path of the software contains blanks, which Hercules cannot load"}, status=400)
            ld = {"address": path, "loadparm": "", "parm": "", "clear": True, "timeout": 600}
            result["load"] = await self._start_load(img, ld, user, after=[f"sclproot {dest}" if body.get("assign") else "sclproot NONE"],
                                                    label=f"{name} ({ins})")
            result["assigned"] = bool(body.get("assign"))
            img.removable = name if body.get("assign") else None
            await img._emit_status(force=True)
        elif action == "change_media":
            # Change Removable Media: put other software of the media library
            # in the virtual DVD drive of a running image (sclproot), as an
            # operator changes the disc when the operating system asks for
            # the next one (the z/VM RSU after the base product), or take
            # it out.  No load: the guest reads the new media next time.
            if not img.running or img.state == "activating":
                return web.json_response({"error": f"Image {img.name} is not active"}, status=409)
            name = clean(body.get("media", ""), "Media", 100)
            old = img.removable
            if not name:
                await img.command("sclproot NONE")
                img.removable = None
                text = f"Removable media {old} removed" if old else "No removable media assigned"
            else:
                try:
                    dest = await self.media.software_dir(name)
                except ValueError as e:
                    return web.json_response({"error": str(e)}, status=400)
                if re.search(r"\s", dest):
                    return web.json_response({"error": "The path of the media contains blanks, which Hercules cannot use"}, status=400)
                await img.command(f"sclproot {dest}")
                img.removable = name
                text = f"Removable media changed to {name}" + (f" (was {old})" if old and old != name else "")
            await img._hw("SE0080I", text)
            self.console.log_event(user, f"{text} for {self.cpc['name']}.{img.name}")
            await img._emit_status(force=True)
            result["media"] = img.removable
        elif action == "lp_add":
            r = await self._lp_add(img, profile, body)
            if isinstance(r, web.Response):
                return r
            result.update(r)
        elif action == "load":
            ld = load_values(body)
            if not ld["address"]:
                return web.json_response({"error": "A load address is needed"}, status=400)
            if body.get("save"):
                profile["load"] = ld
                self.config.save()
            # The load runs on: its outcome comes as a "load" event, since a
            # load can take up to the time-out (600 s), longer than a request
            # forwarded by the HMC may wait.
            result["load"] = await self._start_load(img, ld, user)
        elif action in ("start_all", "stop_all", "reset_normal", "reset_clear",
                        "psw_restart", "interrupt", "store_status", "start_cp", "stop_cp"):
            cmd = {"start_all": "startall", "stop_all": "stopall", "reset_normal": "sysreset",
                   "reset_clear": "sysclear", "psw_restart": "restart", "interrupt": "ext",
                   "store_status": "store", "start_cp": "start", "stop_cp": "stop"}[action]
            # CP Toolbox tasks can name one CP: make it the target CPU first.
            cpu = clean(body.get("cpu", ""), "CPU", 4)
            if action in ("start_cp", "stop_cp") and not cpu:
                return web.json_response({"error": "Select a CP"}, status=400)
            if cpu and action in ("psw_restart", "store_status", "start_cp", "stop_cp"):
                if not re.match(r"^[0-9A-Fa-f]{1,2}$", cpu):
                    return web.json_response({"error": "CPU must be a hexadecimal CPU address"}, status=400)
                await img.command(f"cpu {cpu}")
            await img.command(cmd)
        elif action == "address_match":
            # Stop on CP Address Match: set (address, optionally a last
            # address) or reset (reset: true).
            if not img.running or img.state != "active":
                return web.json_response({"error": f"Image {img.name} is not activated"}, status=409)
            if body.get("reset"):
                await img.reset_address_match()
                self.console.log_event(user, f"Reset stop on CP address match of {img.name}")
            else:
                vals = []
                for key in ("address", "to"):
                    v = clean(body.get(key, ""), "Address", 16).upper()
                    if v and not re.match(r"^[0-9A-F]{1,16}$", v):
                        return web.json_response({"error": "An address is hexadecimal, at most 16 digits"}, status=400)
                    vals.append(int(v, 16) if v else None)
                start, end = vals
                if start is None:
                    return web.json_response({"error": "Enter the address to match"}, status=400)
                end = start if end is None else end
                if end < start:
                    return web.json_response({"error": "The last address is lower than the address"}, status=400)
                await img.set_address_match(start, end, user)
                self.console.log_event(user, f"Set stop on CP address match of {img.name}: {start:X}"
                                             + (f"-{end:X}" if end != start else ""))
            result["address_match"] = img.addr_match
        elif action == "os_command":
            text = clean(body.get("text", ""), "Command", 200)
            await img.os_command(text, bool(body.get("priority")))
        elif action == "hercules_command":
            cmd = clean(body.get("command", ""), "Command", 200)
            if not cmd:
                return web.json_response({"error": "No command"}, status=400)
            if cmd.split()[0].lower() in ("quit", "exit", "sh", "exec", "script", "rexx", "ldmod", "rmmod", "cd"):
                return web.json_response({"error": f"'{cmd.split()[0]}' is not allowed from the console; use Deactivate"}, status=403)
            await img.command(cmd)
        elif action == "alter_storage":
            # Alter/Display: store bytes at a real (or virtual) address with
            # Hercules' r (v) command, and show them as they are now.
            if not img.running or img.state != "active":
                return web.json_response({"error": f"Image {img.name} is not activated"}, status=409)
            addr = clean(body.get("address", ""), "Address", 16).upper()
            data = re.sub(r"\s", "", str(body.get("data", ""))).upper()
            if not re.match(r"^[0-9A-F]{1,16}$", addr):
                return web.json_response({"error": "The address is hexadecimal, at most 16 digits"}, status=400)
            if not re.match(r"^([0-9A-F]{2}){1,256}$", data):
                return web.json_response({"error": "The data is pairs of hexadecimal digits, 1 to 256 bytes"}, status=400)
            cpu = clean(body.get("cpu", ""), "CPU", 4)
            if cpu:
                if not re.match(r"^[0-9A-Fa-f]{1,2}$", cpu):
                    return web.json_response({"error": "CPU must be a hexadecimal CPU address"}, status=400)
                await img.query(f"cpu {cpu}", quiet=0.2, limit=1)
            kind = "v" if body.get("virtual") else "r"
            await img.query(f"{kind} {addr}={data}", quiet=0.2, limit=1)
            end = int(addr, 16) + len(data) // 2 - 1
            result["lines"] = await img.query(f"{kind} {addr}-{end:X}")
            self.console.log_event(user, f"Altered storage of {self.cpc['name']}.{img.name} at {kind.upper()}:{addr} "
                                         f"({len(data) // 2} bytes)")
            return web.json_response(result)
        elif action == "display":
            what = body.get("what", "psw")
            cpu = clean(body.get("cpu", ""), "CPU", 4)
            if cpu:
                if not re.match(r"^[0-9A-Fa-f]{1,2}$", cpu):
                    return web.json_response({"error": "CPU must be a hexadecimal CPU address"}, status=400)
                await img.query(f"cpu {cpu}", quiet=0.2, limit=1)
            if what in ("psw", "gpr", "cr", "ar", "fpr"):
                lines = await img.query(what)
            elif what == "storage":
                addr = clean(body.get("address", "0"), "Address", 16)
                length = int(body.get("length", 256))
                if not re.match(r"^[0-9A-Fa-f]{1,16}$", addr) or not 1 <= length <= 4096:
                    return web.json_response({"error": "Address must be hexadecimal; length 1-4096"}, status=400)
                end = int(addr, 16) + length - 1
                kind = "v" if body.get("virtual") else "r"
                lines = await img.query(f"{kind} {addr}-{end:X}")
            else:
                return web.json_response({"error": "Unknown display"}, status=400)
            result["lines"] = lines
            return web.json_response(result)

        cp = f" CP {body.get('cpu')}" if body.get("cpu") else ""
        self.console.log_event(user, f"{action.replace('_', ' ').title()} {self.cpc['name']}.{img.name}{cp}")
        return web.json_response(result)

    async def activate_image(self, img, user, load=True):
        """Activate an image from its image profile; with load, also start
        the load the profile asks for during activation (its id)."""
        if img.running:
            raise RuntimeError(f"Image {img.name} is already activated")
        profile = self.config.data["images"][img.name]
        prof = dict(profile)
        prof["cpuserial"] = self.cpc.get("serial", "000001")
        prof["cpumodel"] = profile.get("cpumodel") or self.cpc.get("type", "3906")
        prof["lparname"] = img.name
        prof["cnslport"] = free_port()
        cfg = self.io_config.active()
        if cfg is not None and img.name not in cfg["partitions"]:
            raise RuntimeError(f"Partition {img.name} is not defined in the active IOCDS {self.cpc.get('iocds_active')}")
        lines, problems = self.device_lines(img.name, choose_ports=True)
        img.dyn_lines = {key_of(l): l for l in lines if l.strip()}     # what dynamic I/O changes from
        if self.shared_io.client_lines(img.name):
            await self.shared_io.ensure(img.name)
        img.removable = None
        img.offline_chpids = set()
        img.osa_debug = set()
        img.osa_disabled = set()
        await self.osa.osc.stop(img)      # cards left from an image that ended on its own
        async with self.tapelock.lock:    # serially shared tape: one image per tape file
            lines, busy, empty = await self.tapelock.activation_lines(img.name, lines)
            prof["devices"] = self.shadow.add_sf(img.name, lines)     # DASD shadow files (Hercules extension)
            img.mounted = dict(empty)
            await img.activate(prof)
            await img.query("devlist 0000", limit=1.5)    # the configuration is read before the lock goes
        for text in problems:
            await img._hw("SE0064W", f"I/O configuration: {text}")
        for text in busy:
            await img._hw("SE0084W", text)
        if self.hao.rules(img.name):
            await self.hao.apply(img)                              # Automatic Operator (Hercules extension)
        await self.osa.osc.start(img)
        self.osaport.poke()
        asyncio.create_task(self.ctc.check_exposed(img, lines))
        ld = profile.get("load", {})
        if load and profile.get("auto_load") and ld.get("address"):
            await asyncio.sleep(1.5)
            return await self._start_load(img, ld, user)
        return None

    async def deactivate_image(self, img):
        img.dyn_lines = None
        await self.osa.osc.stop(img)
        await img.deactivate()
        img.removable = None
        self.osaport.poke()

    async def load_result(self, lid) -> tuple:
        """Wait for a load started by _start_load: (ok, text)."""
        task = self._load_watch.get(lid)
        if not task:
            return False, "The load is not known"
        return await asyncio.shield(task)

    async def _lp_add(self, img, profile: dict, body: dict):
        """Logical Processor Add: raise the image's initial (online) and
        reserved processors of each type on the running system, in the image
        profile, or both.  Values can only go up: this task adds processors.
        On the running system a reserved address is configured online with
        Hercules' cf command (Hercules gives it the type first, with
        ENGINES); more reserved processors raise MAXCPU, which Hercules
        allows only while the image's CPs are stopped."""
        def bad(text):
            return web.json_response({"error": text}, status=400)
        try:
            new = {t: [int(v) for v in (body.get("processors", {}).get(t) or [0, 0])][:2] for t in ptypes.TYPE_NAMES}
        except (TypeError, ValueError, AttributeError):
            return bad("Give the initial and reserved number of each processor type")
        how = body.get("mode")
        if how not in ("change", "save", "both"):
            return bad("Choose Change Running System, Save to Profiles, or Save and Change")
        mode = profile.get("mode", ptypes.DEFAULT_MODE)
        err = ptypes.check(mode, new, self.cpc.get("type", ""))
        if err:
            return bad(err)
        targets = []
        online = {int(k[2:], 16) for k in img.cpus}
        if how in ("change", "both"):
            if not img.running or img.state != "active" or not img.run_maxcpu:
                return bad("The image is not active: use Save to Profiles")
            targets.append(("running system", ptypes.running(img.engines, online, img.run_maxcpu)))
        if how in ("save", "both"):
            targets.append(("profile", ptypes.of_profile(profile)))
        for where, cur in targets:
            for t in ptypes.TYPE_NAMES:
                if new[t][0] < cur[t][0] or new[t][1] < cur[t][1]:
                    return bad(f"Logical Processor Add only adds processors: the {where} has {cur[t][0]} initial "
                               f"and {cur[t][1]} reserved {t}s")
        if all(new == cur for _, cur in targets):
            return bad("No change: raise the initial or reserved processors")
        if how in ("change", "both"):
            total, codes, turn_on = ptypes.plan_add(img.engines, online, img.run_maxcpu, new)
            if total > img.run_maxcpu:
                await img._hw("SE0010I", f"Command: maxcpu {total}")
                lines = await img.query(f"maxcpu {total}", quiet=0.3, limit=2.0)
                if any("HHC02389E" in l for l in lines):
                    return bad("Hercules adds reserved processors (MAXCPU) only while all the image's CPs are "
                               "stopped. Stop All, then try again, or use Save to Profiles.")
            await img.command("engines " + ptypes.engines_text(codes))
            for a in turn_on:
                await img.command(f"cpu {a:02X} cf on")
            await img.send("qproc")
        if how in ("save", "both"):
            profile["processors"] = new
            profile["numcpu"], profile["maxcpu"] = ptypes.totals(new)
            self.config.save()
            await self._emit({"type": "inventory"})
        return {"processors": new}

    async def _start_load(self, img, ld: dict, user, after=(), label="") -> int:
        """Start a load and watch it: store status first for a Normal load
        if the profile says so, then ipl.  The load is complete once a CP
        has run past the IPL PSW; it fails on an ipl error, a disabled wait,
        a check-stop, or when the time-out passes first."""
        self._load_seq = getattr(self, "_load_seq", 0) + 1
        lid = self._load_seq
        if ld.get("store_status") and not ld.get("clear"):
            await img.command("store")
        sent = time.monotonic()
        await img.command(self._load_cmd(ld))
        for cmd in after:
            await img.command(cmd)
        timeout = ld.get("timeout") or 60
        where = f"{self.cpc['name']}.{img.name}"

        async def watch():
            ok, text = False, f"The load did not complete within the time-out value ({timeout} seconds)"
            deadline = sent + timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(0.25)
                if not img.running:
                    text = "The image was deactivated during the load"
                    break
                if not img.ipl_at or img.ipl_at < sent:
                    continue        # Hercules has not taken the command yet
                if img.ipl_error:
                    text = f"The load failed: {img.ipl_error}"
                    break
                if img.disabled_wait:
                    text = f"The image entered a disabled wait state (PSW {img.disabled_wait}) during the load"
                    break
                if img.checkstop:
                    text = "The image check-stopped during the load"
                    break
                if img.ipl_ran:
                    ok, text = True, f"Load of {where} from {label or ld['address']} completed"
                    break
            if img.running:
                await img._hw("SE0030I" if ok else "SE0031E", text)
            await self._emit({"type": "load", "image": img.name, "id": lid, "ok": ok, "text": text})
            return ok, text

        task = asyncio.create_task(watch())
        self._load_watch[lid] = task
        task.add_done_callback(lambda t: asyncio.get_running_loop().call_later(3600, self._load_watch.pop, lid, None))
        return lid

    @staticmethod
    def _load_cmd(ld: dict) -> str:
        cmd = ("iplc " if ld.get("clear") else "ipl ") + ld["address"]
        if ld.get("loadparm"):
            cmd += " loadparm " + ld["loadparm"].upper()
        if ld.get("parm"):
            cmd += " parm " + ld["parm"]
        return cmd

    async def devices(self, request):
        """An image's devices and the media on them: Hercules' own device
        list while the image is active, else its activation profile."""
        self.console.require(request)
        img = self.image(request)
        prof = self.config.data["images"].get(img.name, {})
        configured = {d["devnum"]: d for d in self.image_devices(img.name)}
        if img.running and img.state != "activating":
            devs = parse_devlist(await img.query("devlist"))
            live = True
            # Devices on a channel path that is configured off are detached.
            seen = {d["devnum"] for d in devs}
            devs += [dict(d, info="", io=None, offline=True) for n, d in configured.items()
                     if n not in seen and d["chpid"] in img.offline_chpids]
        else:
            devs = [dict(d, info="", io=None) for d in configured.values()]
            live = False
        for d in devs:
            d.pop("args", None)
            d["chpid"] = configured.get(d["devnum"], {}).get("chpid") or d["devnum"][:2]
            d["class"] = device_class(d["type"])
            d["options"] = configured.get(d["devnum"], {}).get("options", "")
            d["media"] = os.path.basename(d["file"]) if d["file"].startswith(self.media.dir + os.sep) else ""
            d["shared"] = bool(configured.get(d["devnum"], {}).get("shared"))
            d["storage"] = configured.get(d["devnum"], {}).get("storage", "")     # ds8k:NAME/LLVV
            d["tape_library"] = configured.get(d["devnum"], {}).get("tape_library", "")    # tl:NAME/VTDnnn
            d["configured"] = configured.get(d["devnum"], {}).get("file", "")
        if live and request.query.get("holders"):
            # serially shared tape: which other image holds a drive's configured file
            held = await self.tapelock.held(skip=img.name)
            for d in devs:
                h = held.get(os.path.realpath(d["configured"])) if d["class"] == "tape" and d["configured"] else None
                if h:
                    d["held_by"] = f"{h[0]} {h[1]}"
        return web.json_response({"live": live, "devices": sorted(devs, key=lambda d: d["devnum"])})

    async def _configure(self, img, chpid, devs, online, track=True):
        """Configure a channel path's devices off (detach) or on (attach from
        the profile, with any media mounted since)."""
        held = await self.tapelock.held(skip=img.name) if online and any(
            device_class(d["type"]) == "tape" for d in devs) else {}
        for d in devs:
            if online:
                args = list(d["args"])
                if d["devnum"] in img.mounted:
                    m = img.mounted[d["devnum"]] or "*"
                    args = [m] + (args[1:] if args and (args[0].startswith("/") or args[0] == "*") else args)
                if device_class(d["type"]) == "tape" and args and args[0].startswith("/") \
                        and os.path.realpath(args[0]) in held:
                    other, odev = held[os.path.realpath(args[0])]
                    await img._hw("SE0084W", f"Tape device {d['devnum']}: {os.path.basename(args[0])} is mounted on "
                                             f"{other} {odev}; the device is attached with no tape")
                    args = ["*"] + args[1:]
                    img.mounted[d["devnum"]] = ""
                await img.command(" ".join(["attach", d["devnum"], d["type"], *args]))
            elif parse_devlist(await img.query(f"devlist {d['devnum']}")):
                # detaching one device of a group can take its partners with it
                await img.command(f"detach {d['devnum']}")
            if not online:
                img.ifaces.pop(d["devnum"], None)
        self.osaport.poke()
        if not track:
            return
        img.osa_disabled.discard(chpid)
        if online:
            img.offline_chpids.discard(chpid)
            await self.osa.osc.start(img, chpid)
        else:
            img.offline_chpids.add(chpid)
            await self.osa.osc.stop(img, chpid)

    async def _load_hercules_version(self):
        try:
            proc = await asyncio.create_subprocess_exec(HERCULES_BIN, "--version", stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
            self._hercules_version = [re.sub(r"^HHC\d{5}I\s*", "", l) for l in out.decode(errors="replace").splitlines() if l.strip()][:6]
        except (OSError, asyncio.TimeoutError) as e:
            self._hercules_version = [f"Not available: {e}"]

    async def sioc(self, request):
        """System Input/Output Configuration Analyzer: the CPC's I/O
        configuration as rows of channel path, partition and control unit.
        Hercules has no physical channels: a channel path's PCHID is
        numbered here from the partition number and the CHPID (partition
        01's CHPID 0D is PCHID 010D).  Control units are the runs of
        consecutive devices of one control unit type on a channel path."""
        self.console.require(request, "sioc")
        if request.match_info["cpc"] != self.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        rows = []
        for name, img in sorted(self.images.items()):
            prof = self.config.data["images"].get(name, {})
            try:
                lpar = int(str(prof.get("lparnum", "01")), 16)
            except ValueError:
                lpar = 1
            status = {c["id"]: (c["status"], c["type"]) for c in self.chpids(name)}
            groups = []
            for d in sorted(self.image_devices(name), key=lambda d: (d["chpid"], d["devnum"])):
                cu = cu_type("3215/40" if d["osc3215"] else d["type"])
                g = groups[-1] if groups else None
                if (g and g["chpid"] == d["chpid"] and g["cu_type"] == cu
                        and int(d["devnum"], 16) == int(g["last"], 16) + 1 and g["count"] < 256):
                    g["last"] = d["devnum"]
                    g["count"] += 1
                    g["devtypes"].add(d["type"].upper())
                else:
                    groups.append({"chpid": d["chpid"], "cu_type": cu, "first": d["devnum"], "last": d["devnum"],
                                   "count": 1, "devtypes": {d["type"].upper()}})
            for g in groups:
                st, ctype = status.get(g["chpid"], ("Not activated", ""))
                rows.append({
                    "pchid": f"{lpar & 0xFF:02X}{g['chpid']}", "css_chpid": f"0.{g['chpid']}", "chpid": g["chpid"],
                    "chpid_type": ctype, "partition": name, "lparnum": f"{lpar:02X}", "status": st,
                    "cu": g["first"], "cu_type": g["cu_type"], "devtypes": sorted(g["devtypes"]),
                    "devices": g["first"] if g["first"] == g["last"] else f"{g['first']}-{g['last']}", "count": g["count"],
                })
        return web.json_response({"cpc": self.cpc.get("name"), "rows": rows})

    async def console_info(self, request):
        """View Console Information: this SE's code level, its CPC's machine
        type, model and serial number, and the Hercules build."""
        self.console.require(request, "console_info")
        if not hasattr(self, "_hercules_version"):
            await self._load_hercules_version()
        info = common.console_info(self.console)
        info["cpc"] = {k: self.cpc.get(k, "") for k in ("name", "type", "model", "serial")}
        info["hercules"] = self._hercules_version
        return web.json_response(info)

    async def storage_info(self, request):
        """Storage Information: the storage installed (the host's memory) and
        what each partition has, from its profile and, while it is active,
        from Hercules (qstor) and the size of its Hercules process."""
        self.console.require(request, "storage_info")
        if request.match_info["cpc"] != self.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        mem = {}
        try:
            mem = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo") if len(l.split()) >= 2}
        except OSError:
            pass
        mb = 1 << 20

        def size(text: str) -> int | None:
            m = re.match(r"^(\d+)([KMGTE]?)$", text.strip().upper())
            if not m:
                return None
            return int(m.group(1)) * {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40, "E": 1 << 60}[m.group(2)] // mb

        parts = []
        for name, img in sorted(self.images.items()):
            prof = self.config.data["images"].get(name, {})
            row = {"name": name, "status": img.status_text(), "initial": int(prof.get("mainsize", 0)),
                   "main": None, "expanded": None, "locked": None, "host_memory": None}
            if img.running and img.state != "activating":
                try:
                    for line in await img.query("qstor", quiet=0.2, limit=2):
                        m = re.search(r"HHC17003I\s+(MAIN|EXPANDED|XPND)\s+storage is (\S+) .*storage is (not )?locked", line)
                        if m:
                            row["main" if m.group(1) == "MAIN" else "expanded"] = size(m.group(2))
                            if m.group(1) == "MAIN":
                                row["locked"] = not m.group(3)
                    for line in open(f"/proc/{img.proc.pid}/status"):
                        if line.startswith("VmRSS:"):
                            row["host_memory"] = int(line.split()[1]) * 1024 // mb
                except (OSError, RuntimeError, AttributeError):
                    pass
            parts.append(row)
        active = [p for p in parts if p["main"] is not None]
        return web.json_response({
            "installed": mem.get("MemTotal", 0) // mb, "available": mem.get("MemAvailable", 0) // mb,
            "defined": sum(p["initial"] for p in parts),
            "allocated": sum((p["main"] or 0) + (p["expanded"] or 0) for p in active),
            "partitions": parts})

    async def sysinfo(self, request):
        """System Information: the CPC, the Hercules build that emulates it,
        and the host machine whose processors and storage it uses."""
        self.console.require(request, "system_info")
        if request.match_info["cpc"] != self.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        if not hasattr(self, "_hercules_version"):
            await self._load_hercules_version()
        host = {"system": f"{platform.system()} {platform.release()}", "machine": platform.machine(),
                "processors": os.cpu_count() or 0, "processor": "", "memory": 0, "memory_free": 0,
                "load": list(os.getloadavg()) if hasattr(os, "getloadavg") else [], "uptime": 0}
        try:
            for line in open("/proc/cpuinfo"):
                if line.lower().startswith(("model name", "cpu model", "hardware")) and not host["processor"]:
                    host["processor"] = line.split(":", 1)[1].strip()
            mem = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo") if len(l.split()) >= 2}
            host["memory"], host["memory_free"] = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
            host["uptime"] = float(open("/proc/uptime").read().split()[0])
        except OSError:
            pass
        disk = shutil.disk_usage(self.data_dir)
        images = []
        for name, img in sorted(self.images.items()):
            prof = self.config.data["images"].get(name, {})
            images.append({"name": name, "status": img.status_text(), "archmode": prof.get("archmode", ""),
                           "numcpu": prof.get("numcpu", 1), "mainsize": prof.get("mainsize", 0),
                           "processors": ptypes.describe(ptypes.of_profile(prof)), "mode": prof.get("mode", ptypes.DEFAULT_MODE),
                           "cpu_id": f"{prof.get('lparnum', '01')}{self.cpc.get('serial', '')[-4:]} {prof.get('cpumodel') or self.cpc.get('type', '')}",
                           "devices": len(self.image_devices(name)),
                           "chpids": [c["id"] for c in self.chpids(name)]})
        return web.json_response({
            "cpc": dict(self.cpc), "se": {"name": self.config.data.get("console_name", ""), "version": __version__},
            "hercules": self._hercules_version, "host": host,
            "disk": {"total": disk.total, "free": disk.free, "path": self.data_dir},
            "images": images})

    async def get_profile(self, request):
        self.console.require(request, "profiles")
        name = request.match_info["image"]
        prof = self.config.data.get("images", {}).get(name)
        if prof is None:
            raise web.HTTPNotFound(text='{"error":"No such profile"}', content_type="application/json")
        out = dict(prof, name=name)
        out["mode"] = prof.get("mode", ptypes.DEFAULT_MODE)
        out["processors"] = ptypes.of_profile(prof)
        out["processor_types"] = {m: ptypes.allowed(m, self.cpc.get("type", "")) for m in ptypes.MODES}
        out["generated_config"] = build_config(dict(prof, cpuserial=self.cpc.get("serial"), lparname=name))
        out["ctc"] = self.ctc.rows(name)
        out["ctc_remote"] = self.ctc.remote_rows(name)
        out["ctc_iocp"] = self.io_config.active() is not None
        return web.json_response(out)

    def build_profile(self, body: dict, base: dict) -> dict:
        """An image profile from base changed by body, as Customize Activation
        Profiles saves it; ValueError says what is wrong."""
        if not isinstance(body, dict):
            raise ValueError("A profile is a set of values")
        prof = dict(DEFAULT_PROFILE)
        prof.update(base)
        if "hao" in body:
            prof["hao"] = check_rules(body["hao"])
        prof["description"] = clean(body.get("description", prof["description"]), "Description", 64)
        if body.get("archmode", prof["archmode"]) not in ("z/Arch", "ESA/390", "S/370"):
            raise ValueError("Architecture mode must be z/Arch, ESA/390 or S/370")
        prof["archmode"] = body.get("archmode", prof["archmode"])
        prof["mainsize"] = int(body.get("mainsize", prof["mainsize"]))
        if not 16 <= prof["mainsize"] <= 65536:
            raise ValueError("Storage must be 16-65536 MB")
        mode = str(body.get("mode", prof.get("mode") or ptypes.DEFAULT_MODE))
        if "processors" in body:
            try:
                procs = {t: [int(v) for v in (body["processors"].get(t) or [0, 0])][:2] for t in ptypes.TYPE_NAMES}
            except (TypeError, ValueError, AttributeError):
                raise ValueError("Give the initial and reserved number of each processor type")
            if any(len(v) != 2 for v in procs.values()):
                raise ValueError("Give the initial and reserved number of each processor type")
        elif "numcpu" in body or "maxcpu" in body:
            n = int(body.get("numcpu", prof["numcpu"]))
            procs = ptypes.of_profile({"numcpu": n, "maxcpu": int(body.get("maxcpu", 0) or 0)})
        else:
            procs = ptypes.of_profile(prof)
        err = ptypes.check(mode, procs, self.cpc.get("type", ""))
        if err:
            raise ValueError(err)
        prof["mode"] = mode
        prof["processors"] = procs
        prof["numcpu"], prof["maxcpu"] = ptypes.totals(procs)
        prof["cpumodel"] = clean(body.get("cpumodel", prof["cpumodel"]), "CPU model", 4)
        prof["lparnum"] = clean(body.get("lparnum", prof["lparnum"]), "Partition number", 2)
        prof["ostailor"] = clean(body.get("ostailor", prof["ostailor"]), "OS tailor", 8)
        if "pgmprdos" in body:
            if body["pgmprdos"] not in ("LICENSED", "RESTRICTED"):
                raise ValueError("Licensed mode is LICENSED or RESTRICTED")
            prof["pgmprdos"] = body["pgmprdos"]
        for key in ("devices", "statements"):
            if key in body:
                lines = [clean(l, "Statement") for l in body[key] if str(l).strip()]
                bad = [l for l in lines if l.split()[0].lower() in ("sh", "exec", "script", "rexx", "ldmod", "httproot", "http", "include")]
                if bad:
                    raise ValueError(f"Statement not allowed in a profile: {bad[0]}")
                prof[key] = lines
        if "load" in body:
            prof["load"] = load_values(body["load"])
        prof["auto_load"] = bool(body.get("auto_load", prof["auto_load"]))
        if "osc3215" in body:
            chans = body["osc3215"] if isinstance(body["osc3215"], list) else str(body["osc3215"]).replace(",", " ").split()
            out = []
            for c in chans:
                c = str(c).strip().upper()
                if not re.match(r"^[0-9A-F]{1,2}$", c):
                    raise ValueError("OSA-ICC 3215 channels are channel path IDs (two hexadecimal digits)")
                if c.zfill(2) not in out:
                    out.append(c.zfill(2))
            prof["osc3215"] = out
        for key in ("console_ascii",):
            if key in body:
                v = clean(body[key], "Console device", 4).upper()
                if v and not re.match(r"^[0-9A-F]{1,4}$", v):
                    raise ValueError("A console device must be a hexadecimal device number")
                prof[key] = v.zfill(4) if v else ""
        if "time_offset" in body:
            prof["time_offset"] = time_offset(body["time_offset"])
        return prof

    async def put_profile(self, request):
        user, _ = self.console.require(request, "customize_profiles")
        if request.match_info["cpc"] != self.cpc.get("name"):
            raise web.HTTPNotFound()
        name = request.match_info["image"].upper()
        if not NAME_RE.match(name):
            return web.json_response({"error": "Image name must be 1-8 letters or digits"}, status=400)
        if name in self.reset.profiles():
            return web.json_response({"error": f"{name} is the name of a reset profile. Activation profiles must have unique names."}, status=409)
        body = await request.json()
        try:
            prof = self.build_profile(body, self.config.data["images"].get(name, {}))
            pairs = self.ctc.check_rows(name, body["ctc"], prof.get("devices", [])) if "ctc" in body else None
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        new = name not in self.config.data["images"]
        self.config.data["images"][name] = prof
        if pairs is not None:
            self.ctc.set_pairs(pairs)
        self.config.save()
        if name not in self.images:
            self._make_image(name)
        self.console.log_event(user, f"{'Created' if new else 'Changed'} image profile {name}")
        await self._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    async def delete_profile(self, request):
        user, _ = self.console.require(request, "customize_profiles")
        img = self.image(request)
        if img.running:
            return web.json_response({"error": "Deactivate the image before deleting its profile"}, status=409)
        del self.config.data["images"][img.name]
        del self.images[img.name]
        self.reset.image_deleted(img.name)
        self.config.save()
        self.console.log_event(user, f"Deleted image profile {img.name}")
        await self._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    async def console_ws(self, request):
        """Relay an integrated console between the HMC and Hercules' console
        port.  Only an HMC (with this SE's API token) may open one, and only
        one session per console of each image."""
        user, roles = self.console.require(request, "console3270" if request.match_info["kind"] == "3270" else "consoleAscii")
        if "machine" not in roles:
            raise web.HTTPForbidden(text='{"error":"Integrated consoles are opened from the Hardware Management Console"}',
                                    content_type="application/json")
        img = self.image(request)
        kind = request.match_info["kind"]
        if kind not in ("3270", "ascii"):
            raise web.HTTPNotFound()
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 20)
        await ws.prepare(request)

        async def fail(text):
            await ws.send_json({"type": "error", "text": text})
            await ws.close()
            return ws

        if not img.running or not img.cnslport:
            return await fail("The image is not activated. Activate it, then Load the operating system.")
        prof = self.config.data["images"].get(img.name, {})
        devs = console_devices(self.device_lines(img.name)[0])
        substitute = False
        if kind == "3270":
            # the SCLP 3270 interface: Hercules' SYSG device (one per image)
            devnum = devs["3270"][0] if devs["3270"] else ""
            if not devnum:
                return await fail("The image has no integrated 3270 console interface (SYSG). Add a SYSG device on the I/O page "
                                  "of the activation profile (for example 0FFF SYSG), then activate the image again.")
        else:
            # the SCLP ASCII interface (SYSC); Hercules has none yet, so a
            # 3215 or 1052 line-mode console stands in for it
            live = {d["devnum"]: d["type"].upper() for d in parse_devlist(await img.query("devlist"))}
            sysc = [d for d in devs["ascii"] if live.get(d) == "SYSC"]
            wanted = prof.get("console_ascii", "")
            on_osc = {d["devnum"] for d in self.image_devices(img.name) if d["osc3215"]}
            subs = [d for d in devs["substitute"] if d not in on_osc]
            devnum = sysc[0] if sysc else (wanted if wanted in subs else (subs[0] if subs else ""))
            substitute = not sysc
            if not devnum:
                return await fail("The image has no integrated ASCII console interface (SYSC), which this Hercules build does not "
                                  "provide, and no 3215 or 1052 device (not -C) to use in its place. Add one on the I/O page of "
                                  "the activation profile (for example 0009 3215), then activate the image again.")
        holder = img.console_sessions.get(kind)
        if holder:
            return await fail(f"The console is in use by {holder}. One console session is allowed for each image.")
        tel = TelnetConsole(img.cnslport, kind, devnum)
        try:
            await tel.connect()
        except Exception as e:
            return await fail(f"Could not reach the image's console port: {e}")
        img.console_sessions[kind] = user
        self.console.log_event(user, f"Opened integrated {kind.upper()} console on {self.cpc['name']}.{img.name} ({devnum}"
                                     + (", substitute for SYSC)" if substitute else ")"))
        await ws.send_json({"type": "connected", "device": devnum, "kind": kind,
                            "interface": "SYSG" if kind == "3270" else ("3215/1052 (substitute for SYSC)" if substitute else "SYSC")})

        started = time.monotonic()

        async def from_host():
            async for data in tel.read():
                # "If the host system is not running or does not support the
                # Integrated 3270 Console, then the Integrated 3270 Console
                # window will remain blank": Hercules' own logo screen, sent
                # when the device connects, is not the host's.
                if kind == "3270" and time.monotonic() - started < 3 and is_hercules_logo(data):
                    continue
                if kind == "ascii" and time.monotonic() - started < 3:
                    # likewise Hercules' greeting lines (HHC...) on a line-mode console
                    data = b"".join(ln for ln in data.splitlines(keepends=True) if not ln.lstrip().startswith(b"HHC"))
                    if not data:
                        continue
                await ws.send_bytes(data)
            if not ws.closed:
                await ws.send_json({"type": "closed", "text": "The image ended the console session."})
                await ws.close()

        pump = asyncio.create_task(from_host())
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    await tel.send(msg.data)
        finally:
            pump.cancel()
            tel.close()
            img.console_sessions.pop(kind, None)
            self.console.log_event(user, f"Closed integrated {kind.upper()} console on {self.cpc['name']}.{img.name}")
        return ws

    async def get_token(self, request):
        self.console.require(request, "api_settings")
        return web.json_response({"api_token": self.config.data.get("api_token")})

    async def new_token(self, request):
        user, _ = self.console.require(request, "api_settings")
        self.config.data["api_token"] = secrets.token_urlsafe(32)
        self.config.save()
        self.console.log_security(user, "setting", "Generated a new SE API token", request)
        return web.json_response({"api_token": self.config.data["api_token"]})

    async def startup(self, app):
        """The SE starting is the CPC's power being restored."""
        for pid, cfg in end_orphans(os.path.join(self.data_dir, "images")):
            image = os.path.basename(os.path.dirname(cfg))
            self.console.log_event("SE", f"The Hercules process of {image} (pid {pid}) was still running from a Support "
                                         "Element that stopped without shutting down; it was ended")
        if self.console.configured:
            await self.reset.power_restored()
        await self.hmc_shared.start()
        await self.storage.start()
        await self.tape.start()
        self.ctc.start()
        self.osaport.start()
        self.schedule.start()

    async def shutdown(self, app):
        await self.schedule.stop()
        try:
            await self.osaport.stop()        # the shared OSA ports' bridges
        except Exception:
            pass
        for img in self.images.values():
            if img.running:
                try:
                    await img.deactivate()
                except Exception:
                    pass
        await self.tape.stop()           # after the images: give back the volumes they held
        await self.shared_io.stop()
        await self.hmc_shared.stop()
        await self.storage.stop()
        await self.ctc.stop()


def free_port() -> int:
    """A free TCP port on the loopback interface for an image's console port."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    ap = argparse.ArgumentParser(description="Support Element for a Hercules CPC")
    ap.add_argument("--config", default=os.path.expanduser("~/.hmcse/se_config.json"))
    ap.add_argument("--data", default=os.path.expanduser("~/.hmcse/se_data"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9950)
    common.add_background_arg(ap)
    ap.add_argument("--restore", metavar="FILE", help="restore the critical data of a backup (Backup Critical "
                    "Data) and exit, as after the SE's disk was replaced; then start it as usual")
    args = ap.parse_args()
    if args.restore:
        sys.exit(backup.restore_cli(args.restore, "se", args.config, args.data))
    se = SupportElement(args.config, args.data, args.background)
    common.announce_setup(se.console)
    common.run(se.build_app(), args.host, args.port)


if __name__ == "__main__":
    main()
