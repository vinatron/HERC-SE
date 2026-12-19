"""The Support Element's side of a tape library attachment (Hercules
extension): the Tape Libraries task.

A tape library is defined on the SE with a name (TL01), the tape library
console's address, a host attachment's key, and the CHPIDs cabled to it.
Partitions get its virtual drives in two ways:

  IOCP Mode   a tape device on a CNTLUNIT UNIT=3490 control unit reached over
              a CHPID the library is cabled to (or any CHPID when none are
              listed) is virtual drive CUADD * 16 + UNITADD: CUADD=1 with
              UNITADD=03 is VTD013.
  any mode    a device whose file (image profile or device map) is
              tl:NAME/VTDnnn, for example  0580 3490 tl:TL01/VTD000.

A drive is attached with no tape. A **mount** asks the library for a volume
(a VOLSER, or a scratch volume of a category) on that drive for this CPC;
the SE downloads the volume into its own cache (<data>/tapecache/NAME) and
loads it (devinit). Hercules cannot share a tape file between processes, so
this copy is the only one in use. The SE watches the drive: when the tape is
unloaded (Mount Media, the operating system's rewind and unload) or the
partition is deactivated, it gives the volume back (uploads it when it was
written) and demounts it at the library. A mount made at the library's
console for this CPC (Stand-alone Mount) is loaded the same way when a
partition has that drive; an Unmount at the library unloads the drive here.
"""

import asyncio
import hashlib
import os
import re
import time

import aiohttp
from aiohttp import web

from .. import tls


NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,7}$")
FILE_RE = re.compile(r"^tl:([A-Za-z0-9][A-Za-z0-9_-]{0,7})/(?:VTD)?([0-9A-Fa-f]{1,3})$")
TAPE_TYPES = {"3490", "3480", "3590"}
BUSY_MSG = re.compile(r"^HHC02231E \d+:([0-9A-Fa-f]{4}) busy or interrupt pending")
# operating system mount requests: z/OS IEF233A / IEF233D (allocation) and
# IEC501A / IEC501E (open), "M devnum,volser,..."; SCRTCH and PRIVAT ask for
# a scratch volume
MOUNT_MSG = re.compile(r"\b(IEF233A|IEF233D|IEC501A|IEC501E)\s+M\s+([0-9A-Fa-f]{3,4}),([A-Za-z0-9#@$]{1,6})")
# the LIBRARY REQUEST (LI REQ) host console command, as the console echoes it
LIREQ_MSG = re.compile(r"\b(?:LIBRARY|LI)\s+(?:REQUEST|REQ),([A-Za-z0-9#@$_-]{1,8}),([A-Za-z0-9#@$,]+)", re.I)
TAPE_MSG = re.compile(r"^HHC00(?:224|201)I \d+:([0-9A-Fa-f]{4}) Tape file (\S+?),? type \w+:?( tape closed)?", re.I)
POLL = 3.0


class LoadRefused(RuntimeError):
    """Hercules would not load the tape (the reason is logged already)."""


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def vtd(i: int) -> str:
    return f"VTD{i:03X}"


class TapeLibraries:
    def __init__(self, se):
        self.se = se
        self.state: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.http = None
        self.watcher = None
        self.lock = asyncio.Lock()
        self.bindings: dict[str, dict] = {}     # image -> devnum -> (library, drive)
        self.wake = asyncio.Event()
        self.refused: dict = {}                 # (image, devnum) -> time Hercules refused a devinit
        self.pending: set = set()               # (image, devnum) automatic mounts in progress

    @property
    def cfg(self) -> dict:
        return self.se.config.data.setdefault("tape_libraries", {})

    @property
    def mounts(self) -> dict:
        """"NAME/drive" -> {volser, path, image, devnum, sha, since}: the volumes this SE holds."""
        return self.se.config.data.setdefault("tape_mounts", {})

    def cache_dir(self, name: str) -> str:
        d = os.path.join(self.se.data_dir, "tapecache", name)
        os.makedirs(d, exist_ok=True)
        return d

    # ------------------------------------------------------------ lifecycle

    async def start(self):
        self.http = aiohttp.ClientSession()
        self._recover()
        for name in list(self.cfg):
            self._start_one(name)
        self.watcher = asyncio.create_task(self._watch())

    def _recover(self):
        """At start: what the last run held is given back. Its records are
        marked; the watcher gives each back once its library is reachable
        (uploaded when it was written). A partition running now was started
        after that run ended, so it does not have the volume loaded. Copies
        of volumes that no record names (an interrupted download) go."""
        for m in self.mounts.values():
            m["recover"] = True
        if self.mounts:
            self.se.config.save()
            self.se.console.log_event("SE", f"Tape libraries: {len(self.mounts)} volume(s) were mounted when the Support "
                                            "Element stopped; they are given back to their libraries")
        kept = {m.get("path") for m in self.mounts.values()}
        root = os.path.join(self.se.data_dir, "tapecache")
        for lib in (os.listdir(root) if os.path.isdir(root) else []):
            for f in os.listdir(os.path.join(root, lib)):
                path = os.path.join(root, lib, f)
                if path not in kept and os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass

    async def stop(self):
        """After the images are deactivated: give back every volume held."""
        if self.watcher:
            self.watcher.cancel()
        try:
            await asyncio.wait_for(self._sweep(final=True), 60)
        except Exception:       # noqa: BLE001 - shutting down
            pass
        for t in self.tasks.values():
            t.cancel()
        self.tasks.clear()
        if self.http:
            await self.http.close()

    def reload(self):
        """After the definitions were replaced (Restore Critical Data): the
        connections follow them."""
        for name in list(self.tasks):
            if name not in self.cfg:
                self.tasks.pop(name).cancel()
                self.state.pop(name, None)
        for name in list(self.cfg):
            self._start_one(name)

    def _start_one(self, name: str):
        self.state.setdefault(name, {"connected": False, "info": None, "error": "", "since": None})
        old = self.tasks.pop(name, None)
        if old:
            old.cancel()
        self.tasks[name] = asyncio.create_task(self._run(name))

    def _headers(self, c: dict) -> dict:
        return {"Authorization": f"Bearer {c['key']}", "X-CPC": self.se.cpc.get("name", "")}

    async def _run(self, name: str):
        """Keep the event stream to the library open."""
        delay = 2
        while name in self.cfg:
            c, st = self.cfg[name], self.state[name]
            try:
                url = re.sub(r"^http", "ws", c["url"].rstrip("/")) + "/api/attach/events"
                async with self.http.ws_connect(url, headers=self._headers(c), heartbeat=30, ssl=tls.client_ssl(c)) as ws:
                    delay = 2
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            break
                        data = msg.json()
                        if data.get("type") != "library":
                            continue
                        first = not st["connected"]
                        st.update(connected=True, info=data, error="", since=st["since"] or time.time())
                        if first:
                            self.se.console.log_event("SE", f"Tape library {name} ({data.get('library')}, library ID "
                                                            f"{data.get('library_id')}) attached")
                        await self.se._emit({"type": "tape_libraries"})
                        asyncio.create_task(self._reconcile(name))
                    if ws.close_code == 4401:
                        st["error"] = "The tape library removed this host attachment"
            except asyncio.CancelledError:
                raise
            except aiohttp.WSServerHandshakeError as e:
                st["error"] = "The tape library refused the attachment key" if e.status == 401 else f"HTTP {e.status}"
            except Exception as e:      # noqa: BLE001 - not reachable: try again
                st["error"] = str(e) or type(e).__name__
            if st["connected"]:
                self.se.console.log_event("SE", f"Tape library {name} is not reachable: {st['error'] or 'connection closed'}")
            st.update(connected=False, since=None)
            await self.se._emit({"type": "tape_libraries"})
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def _call(self, name: str, method: str, path: str, **kw):
        c = self.cfg[name]
        async with self.http.request(method, c["url"].rstrip("/") + path, headers=self._headers(c), ssl=tls.client_ssl(c),
                                     timeout=aiohttp.ClientTimeout(total=600), **kw) as r:
            if r.content_type == "application/json":
                body = await r.json()
            else:
                body = await r.read()
            if r.status >= 400:
                raise RuntimeError(body.get("error", f"HTTP {r.status}") if isinstance(body, dict) else f"HTTP {r.status}")
            return body

    # -------------------------------------------------------------- drives

    def bound(self, image: str) -> dict:
        return self.bindings.get(image, {})

    def _statement(self, image: str, devnum: str, devtype: str, name: str, drive: int) -> str:
        m = self.mounts.get(f"{name}/{drive}")
        path = m["path"] if m and os.path.isfile(m["path"]) and m.get("image") in (None, image) else "*"
        return f"{devnum} {devtype} {path}"

    def reset(self, image: str):
        """Before an image's device statements are made again."""
        self.bindings[image] = {}

    def resolve_lines(self, image: str, lines: list) -> tuple[list, list]:
        """Replace profile / device map statements whose file is tl:NAME/VTDnnn."""
        out, problems = [], []
        binds = {d: b for d, b in self.bindings.get(image, {}).items() if b[2] == "iocp"}
        for line in lines:
            parts = line.split()
            m = FILE_RE.match(parts[2]) if len(parts) >= 3 else None
            if not m:
                out.append(line)
                continue
            devnum, devtype, name, drive = parts[0].upper(), parts[1].upper(), m.group(1).upper(), int(m.group(2), 16)
            if name not in self.cfg:
                problems.append(f"Device {devnum}: there is no tape library {name} (Tape Libraries task); the device is not defined")
                continue
            dev, drives = self.drive_type(name)
            if devtype not in TAPE_TYPES or (dev and devtype != dev) or drive >= drives:
                problems.append(f"Device {devnum}: a drive of tape library {name} is a {dev or '3490'} device, "
                                f"{vtd(0)}-{vtd(drives - 1)}; the device is not defined")
                continue
            binds[devnum.zfill(4)] = (name, drive, "file")
            if not self.state.get(name, {}).get("connected"):
                problems.append(f"Device {devnum}: tape library {name} is not reachable now; the drive is attached "
                                "with no tape, and mounts wait for the library")
            out.append(self._statement(image, devnum, devtype, name, drive))
        self.bindings[image] = binds
        return out, problems

    def for_chpid(self, chpid: str):
        chpid = chpid.upper()
        listed = [n for n, c in sorted(self.cfg.items()) if chpid in c.get("chpids", [])]
        if listed:
            return listed[0]
        anyc = [n for n, c in sorted(self.cfg.items()) if not c.get("chpids")]
        return anyc[0] if len(anyc) == 1 else None

    def drive_type(self, name: str) -> tuple:
        """A library's drive device type (3490, or 3480 for a 3480 subsystem)
        and number of drives, as its console says (none known yet: any
        tape type, 256 drives)."""
        i = self.state.get(name, {}).get("info") or {}
        return i.get("device"), int(i.get("drives") or 256)

    def iocp_resolver(self, cfg: dict, image: str):
        """For iocp.partition_devices: a tape device on a 3490 (or 3480) control unit of a tape library."""
        self.bindings.setdefault(image, {})

        def resolve(d, devtype):
            cu = cfg["cus"].get(d["cus"][0], {})
            if cu.get("unit") not in ("3490", "3480"):
                return None
            name = None
            for key in cu["paths"]:
                name = self.for_chpid(key.split(".")[-1])
                if name:
                    break
            if not name:
                return None         # an ordinary 3490 drive (device map file, or no tape)
            dev, drives = self.drive_type(name)
            if dev and cu.get("unit") != dev:
                return None, (f"Device {d['devnum']}: tape library {name} has {dev} drives, not {cu.get('unit')}; "
                              "the device is not defined")
            try:
                drive = int(cu.get("cuadd") or "0", 16) * 16 + int(d["unitadd"], 16)
            except ValueError:
                return None, f"Device {d['devnum']}: CUADD/UNITADD do not name a virtual drive"
            if drive >= drives:
                return None, (f"Device {d['devnum']}: CUADD {cu.get('cuadd')} UNITADD {d['unitadd']} is past "
                              f"{vtd(drives - 1)}, the last drive of tape library {name}; the device is not defined")
            self.bindings[image][d["devnum"]] = (name, drive, "iocp")
            return self._statement(image, d["devnum"], devtype, name, drive), None
        return resolve

    def label(self, image: str, devnum: str) -> str:
        b = self.bindings.get(image, {}).get(devnum)
        return f"tl:{b[0]}/{vtd(b[1])}" if b else ""

    # ------------------------------------------------------- mount / demount

    async def mount(self, img, devnum: str, volser: str = "", scratch: str = "", user: str = "") -> dict:
        devnum = devnum.upper().zfill(4)
        b = self.bindings.get(img.name, {}).get(devnum)
        if not b:
            raise RuntimeError(f"Device {devnum} of {img.name} is not a tape library drive")
        name, drive = b[0], b[1]
        if not self.state.get(name, {}).get("connected"):
            raise RuntimeError(f"Tape library {name} is not reachable: {self.state.get(name, {}).get('error') or 'not attached'}")
        async with self.lock:
            key = f"{name}/{drive}"
            if key in self.mounts:
                raise RuntimeError(f"{vtd(drive)} of {name} has {self.mounts[key]['volser']} mounted; unload it first")
            # recorded before the library mounts it: a Support Element that stops
            # now gives it back when it starts again (_recover)
            self.mounts[key] = {"pending": True, "volser": volser.upper() or None, "image": img.name, "devnum": devnum,
                                "since": time.time()}
            self.se.config.save()
            try:
                r = await self._call(name, "POST", "/api/attach/mount",
                                     json={"drive": drive, **({"volser": volser.upper()} if volser else {"scratch": scratch or "0002"})})
                if r.get("pending"):
                    # a manual tape subsystem: the request waits for its operator;
                    # the mount made at its console is loaded then (_on_event)
                    self.mounts.pop(key, None)
                    self.se.config.save()
                    return {"pending": True, "volser": r.get("volser") or volser.upper() or "SCRTCH", "drive": vtd(drive),
                            "library": name}
                v = r["volume"]["volser"]
                self.mounts[key]["volser"] = v
                await self._load(img, devnum, name, drive, v, user, scratch=bool(not volser))
            except BaseException:
                if self.mounts.get(key, {}).get("pending"):
                    self.mounts.pop(key, None)
                    self.se.config.save()
                raise
            return {"volser": v, "drive": vtd(drive), "library": name}

    async def _load(self, img, devnum, name, drive, volser, user, scratch=False):
        """Download a volume mounted for this CPC and load it on the device."""
        path = os.path.join(self.cache_dir(name), f"{volser}.het")
        tmp = path + ".part"
        try:
            data = await self._call(name, "GET", f"/api/attach/volume/{volser}")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            await self._call(name, "POST", "/api/attach/demount", json={"drive": drive, "volser": volser})
            raise
        rec = {"volser": volser, "path": path, "image": img.name, "devnum": devnum, "sha": _sha(path),
               "since": time.time(), "confirmed": False}
        self.mounts[f"{name}/{drive}"] = rec
        self.se.config.save()
        self.refused.pop((img.name, devnum), None)
        await img.command(f"devinit {devnum} {path}")
        # Hercules says when it opens the file (on_line): wait for that a little
        for _ in range(40):
            if rec["confirmed"] or (img.name, devnum) in self.refused:
                break
            await asyncio.sleep(0.25)
        if (img.name, devnum) in self.refused and not rec["confirmed"]:
            # an unload left an interrupt the operating system has not taken
            # (it is not running, or its I/O interrupts are disabled):
            # Hercules does not load a tape on the drive until it does
            self.mounts.pop(f"{name}/{drive}", None)
            self.se.config.save()
            try:
                os.remove(path)
            except OSError:
                pass
            await self._call(name, "POST", "/api/attach/demount", json={"drive": drive, "volser": volser})
            msg = (f"Device {devnum} of {img.name} has an interrupt pending that the operating system has not taken "
                   "(for example the one the last unload gave); Hercules does not load a tape until it is taken. "
                   f"Volume {volser} was given back to tape library {name}: mount it again once the operating "
                   "system runs, or after a system reset.")
            self.se.console.log_event(user or "SE", f"Tape library {name}: {msg}")
            raise LoadRefused(msg)
        img.mounted[devnum] = path
        self.se.config.save()
        self.se.console.log_event(user or "SE", f"Tape library {name}: volume {volser} mounted on {vtd(drive)} "
                                                f"({self.se.cpc.get('name')}.{img.name} {devnum})" + (" (scratch)" if scratch else ""))
        await self.se._emit({"type": "media"})
        await self.se._emit({"type": "tape_libraries"})

    async def _give_back(self, key: str, why: str):
        """Upload a volume if it was written, demount it at the library, drop the copy."""
        m = self.mounts.get(key)
        if not m:
            return
        name, drive = key.split("/")[0], int(key.split("/")[1])
        if name not in self.cfg:
            self.mounts.pop(key, None)
            self.se.config.save()
            return
        if not self.state.get(name, {}).get("connected"):
            return          # try again when the library is back
        if m.get("pending") and not m.get("volser"):
            # a scratch mount the library may have made: the volume its drive has for this CPC
            there = {x["drive"]: x["volume"] for x in (self.state[name].get("info") or {}).get("mounted", [])}
            m["volser"] = there.get(drive)
            if not m["volser"]:
                self.mounts.pop(key, None)
                self.se.config.save()
                return
        refused = False
        try:
            written = bool(m.get("path")) and os.path.isfile(m["path"]) and _sha(m["path"]) != m.get("sha")
            if written:
                with open(m["path"], "rb") as f:
                    r = await self._call(name, "PUT", f"/api/attach/volume/{m['volser']}", data=f.read())
                refused = isinstance(r, dict) and bool(r.get("worm_refused"))
            await self._call(name, "POST", "/api/attach/demount", json={"drive": drive, "volser": m["volser"]})
        except Exception as e:      # noqa: BLE001 - try again at the next sweep
            self.se.console.log_event("SE", f"Tape library {name}: volume {m['volser']} could not be given back yet: {e}")
            return
        self.mounts.pop(key, None)
        self.se.config.save()
        try:
            os.remove(m.get("path") or "")
        except OSError:
            pass
        self.se.console.log_event("SE", f"Tape library {name}: volume {m['volser']} demounted from {vtd(drive)} ({why}"
                                        + (", written" if written else "") + ")")
        if refused:
            self.se.console.log_event("SE", f"Tape library {name}: volume {m['volser']} is a WORM volume: the library refused "
                                            "what was written over its data (TL0130E) and kept the volume as it was")
        await self.se._emit({"type": "tape_libraries"})

    @property
    def automount(self) -> dict:
        """Tape Libraries, Automatic Mounts: answer the operating system's
        mount requests on library drives, and the scratch category used for
        SCRTCH / PRIVAT requests."""
        d = self.se.config.data.get("tape_automount") or {}
        return {"enabled": d.get("enabled", True) is not False, "scratch": d.get("scratch") or "0002"}

    def library_named(self, name: str):
        """A library by the name the host uses (1-8 characters): the SE's name
        for it (TL01), or its distributed or composite library ID."""
        name = name.upper()
        for n in self.cfg:
            i = self.state.get(n, {}).get("info") or {}
            if name in (n, str(i.get("library_id", "")).upper(), str(i.get("composite_id", "")).upper()):
                return n
        return None

    async def request(self, name: str, keywords: list) -> list:
        if not self.state.get(name, {}).get("connected"):
            raise RuntimeError(f"Tape library {name} is not reachable")
        r = await self._call(name, "POST", "/api/attach/request", json={"keywords": keywords})
        return r["lines"]

    async def _host_request(self, image: str, lib: str, keywords: list):
        img = self.se.images.get(image)
        if not img:
            return
        name = self.library_named(lib)
        try:
            if not name:
                raise RuntimeError(f"no tape library {lib.upper()} is attached to this CPC")
            lines = await self.request(name, keywords)
        except Exception as e:      # noqa: BLE001 - answered on the console
            lines = [f"LIBRARY REQUEST {','.join(keywords).upper()} FAILED: {e}"]
        # the answer, a multiline CBR1280I message, in the partition's
        # Operating System Messages
        self.answering = True           # our own lines are not requests
        try:
            for i, line in enumerate(lines):
                await img._os(("CBR1280I " if i == 0 else "         ") + line)
        finally:
            self.answering = False

    def on_os(self, image: str, text: str):
        """An operating system message of an image: a mount request for a
        library drive is answered by mounting the volume (Automatic Mounts);
        a LIBRARY REQUEST command is passed to the library and its answer
        shown on the partition's console messages."""
        if getattr(self, "answering", False):
            return
        q = LIREQ_MSG.search(text)
        if q:
            kws = [k for k in q.group(2).split(",") if k][:4]
            asyncio.get_event_loop().create_task(self._host_request(image, q.group(1), kws))
            return
        m = MOUNT_MSG.search(text)
        if not m or not self.automount["enabled"]:
            return
        devnum, volser = m.group(2).upper().zfill(4), m.group(3).upper()
        b = self.bindings.get(image, {}).get(devnum)
        if not b or (image, devnum) in self.pending or f"{b[0]}/{b[1]}" in self.mounts:
            return
        self.pending.add((image, devnum))
        asyncio.get_event_loop().create_task(self._automount(image, devnum, volser, m.group(1)))

    async def _automount(self, image: str, devnum: str, volser: str, msgid: str):
        img = self.se.images.get(image)
        try:
            if not img or not img.running:
                return
            scratch = volser in ("SCRTCH", "PRIVAT")
            try:
                r = await self.mount(img, devnum, "" if scratch else volser, self.automount["scratch"] if scratch else "",
                                     "Automatic mount")
                if r.get("pending"):
                    await img._hw("SE0092I", f"Tape library {r['library']}: the {msgid} mount request for {r['volser']} on "
                                             f"{devnum} ({r['drive']}) waits for the operator at the library's console")
                    return
                await img._hw("SE0090I", f"Tape library {r['library']}: volume {r['volser']} mounted on {devnum} "
                                         f"({r['drive']}) for the operating system's {msgid} request"
                                         + (f" (scratch, category {self.automount['scratch']})" if scratch else ""))
            except Exception as e:      # noqa: BLE001 - tell the operator
                await img._hw("SE0091W", f"The {msgid} mount request for {'a scratch volume' if scratch else volser} on "
                                         f"{devnum} was not answered: {e}")
        finally:
            self.pending.discard((image, devnum))

    def on_line(self, image: str, line: str):
        """A Hercules message of an image: "HHC00224I 0:0580 Tape file PATH, type
        HET: display ..." when a drive opens a tape file, "HHC00201I 0:0580 Tape
        file PATH, type het: tape closed" when it closes it (rewind and unload,
        Mount Media's Unload, another devinit). The drives are followed from
        these, not by asking Hercules: a query takes the image's other
        messages (a disabled wait, for one) while it waits for its answer."""
        b = BUSY_MSG.match(line)
        if b:
            self.refused[(image, b.group(1).upper().zfill(4))] = time.time()
            return
        m = TAPE_MSG.match(line)
        if not m:
            return
        devnum, path, closed = m.group(1).upper().zfill(4), m.group(2), bool(m.group(3))
        for key, rec in list(self.mounts.items()):
            if rec.get("image") != image or rec.get("devnum") != devnum:
                continue
            same = os.path.basename(path) == os.path.basename(rec["path"])
            if same and not closed:
                rec["confirmed"] = True
            elif rec.get("confirmed") and (closed and same or not closed and not same):
                rec["closed"] = True            # the watcher gives it back
                asyncio.get_event_loop().call_soon(lambda: self.wake.set())

    async def _sweep(self, final: bool = False):
        """Give back the volumes whose drive was unloaded or whose partition ended."""
        for key, m in list(self.mounts.items()):
            img = self.se.images.get(m.get("image") or "")
            if m.get("recover"):
                await self._give_back(key, "mounted when the Support Element stopped")
            elif m.get("pending"):
                continue                        # a mount in progress
            elif final or not img or not img.running or img.state == "deactivating":
                await self._give_back(key, "partition deactivated" if not final else "Support Element stopping")
            elif m.get("closed"):
                await self._give_back(key, "unloaded")
            elif not m.get("confirmed") and time.time() - m.get("since", 0) > 120:
                await self._give_back(key, "never loaded on the drive")

    async def _watch(self):
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), POLL)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                await self._sweep()
            except asyncio.CancelledError:
                raise
            except Exception:       # noqa: BLE001 - keep watching
                pass

    async def _reconcile(self, name: str):
        """Follow the library: a Stand-alone Mount for this CPC is loaded on the
        partition device bound to that drive; an Unmount there unloads it here."""
        view = self.state[name].get("info") or {}
        there = {m["drive"]: m["volume"] for m in view.get("mounted", [])}
        async with self.lock:
            for key, m in list(self.mounts.items()):
                if key.split("/")[0] != name or m.get("recover") or m.get("pending"):
                    continue            # given back by the watcher, or a mount in progress
                drive = int(key.split("/")[1])
                if there.get(drive) != m["volser"]:
                    # unmounted at the library: unload the drive and drop the copy
                    img = self.se.images.get(m.get("image") or "")
                    if img and img.running:
                        try:
                            await img.command(f"devinit {m['devnum']} *")
                            img.mounted[m["devnum"]] = ""
                        except Exception:       # noqa: BLE001
                            pass
                    self.mounts.pop(key, None)
                    self.se.config.save()
                    try:
                        os.remove(m.get("path") or "")
                    except OSError:
                        pass
                    self.se.console.log_event("SE", f"Tape library {name}: volume {m['volser']} was unmounted at the "
                                                    f"library; {vtd(drive)} unloaded")
            for drive, volser in there.items():
                if f"{name}/{drive}" in self.mounts:
                    continue
                target = next(((img, dv) for img in self.se.images.values() if img.running
                               for dv, b in self.bindings.get(img.name, {}).items() if b[0] == name and b[1] == drive), None)
                if target:
                    try:
                        await self._load(target[0], target[1], name, drive, volser, "SE")
                    except LoadRefused:
                        pass
                    except Exception as e:      # noqa: BLE001
                        self.se.console.log_event("SE", f"Tape library {name}: volume {volser} could not be loaded: {e}")

    # ------------------------------------------------------------------ API

    def info(self) -> list:
        out = []
        for name, c in sorted(self.cfg.items()):
            st = self.state.get(name, {})
            i = st.get("info") or {}
            mine = [dict(drive=vtd(int(k.split("/")[1])), **{x: m[x] for x in ("volser", "image", "devnum", "since")})
                    for k, m in sorted(self.mounts.items()) if k.split("/")[0] == name]
            drives = sorted({(img, dv, vtd(b[1])) for img, bs in self.bindings.items() for dv, b in bs.items() if b[0] == name})
            out.append({"automount": self.automount, "name": name, "url": c["url"], "fingerprint": c.get("fingerprint", ""),
                        "chpids": c.get("chpids", []), "connected": bool(st.get("connected")),
                        "error": st.get("error", ""), "since": st.get("since"), "library": i.get("library"),
                        "library_id": i.get("library_id"), "mtm": i.get("mtm"), "host": i.get("host"),
                        "categories": i.get("categories", {}), "volumes": i.get("volumes"), "mounted": mine,
                        "library_mounts": i.get("mounted", []),
                        "drives": [{"image": a, "devnum": b, "drive": d} for a, b, d in drives]})
        return out

    def _check(self, request, task):
        user, _ = self.se.console.require(request, task)
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        return user

    async def get(self, request):
        self._check(request, "tape_libraries")
        for name in list(self.se.images):       # the drives every partition defines (bindings)
            try:
                self.se.device_lines(name)
            except Exception:       # noqa: BLE001 - a profile with a problem shows no drives
                pass
        return web.json_response(self.info())

    async def put(self, request):
        user = self._check(request, "tape_libraries_change")
        name = request.match_info["name"].upper()
        if not NAME_RE.match(name):
            return web.json_response({"error": "A tape library's name is 1-8 letters, digits, - and _"}, status=400)
        body = await request.json()
        old = self.cfg.get(name, {})
        url = str(body.get("url") or old.get("url") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^\s/]+(:\d+)?$", url):
            return web.json_response({"error": "Give the tape library console's address as http://host:port "
                                               "or https://host:port"}, status=400)
        key = str(body.get("key") or "").strip() or old.get("key", "")
        if not key:
            return web.json_response({"error": "Give the host attachment's key"}, status=400)
        raw = body.get("chpids", "")
        chpids = []
        for ch in (raw.replace(",", " ").split() if isinstance(raw, str) else raw or []):
            ch = str(ch).strip().upper()
            if not re.match(r"^[0-9A-F]{1,2}$", ch):
                return web.json_response({"error": f"{ch} is not a CHPID (two hexadecimal digits)"}, status=400)
            chpids.append(ch.zfill(2))
        try:
            # an https:// console's certificate is pinned: given, kept, or seen now
            fp = await tls.pin(url, str(body.get("fingerprint") or ""), old)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except (OSError, asyncio.TimeoutError) as e:
            return web.json_response({"error": f"Could not reach the tape library console at {url}: {e or type(e).__name__}"},
                                     status=400)
        try:
            async with self.http.get(url + "/api/attach/info", headers={"Authorization": f"Bearer {key}"},
                                     ssl=tls.client_ssl({"url": url, "fingerprint": fp}),
                                     timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 401:
                    return web.json_response({"error": "The tape library refused the attachment key"}, status=400)
                if r.status != 200:
                    return web.json_response({"error": f"The tape library console answered HTTP {r.status}"}, status=400)
                info = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            return web.json_response({"error": f"Could not reach the tape library console at {url}: {e or type(e).__name__}"},
                                     status=400)
        for other, c in self.cfg.items():
            if other != name and set(chpids) & set(c.get("chpids", [])):
                return web.json_response({"error": f"CHPID {sorted(set(chpids) & set(c.get('chpids', [])))[0]} is "
                                                   f"already cabled to tape library {other}"}, status=400)
        self.cfg[name] = {"url": url, "key": key, "chpids": sorted(set(chpids)), **({"fingerprint": fp} if fp else {})}
        self.se.config.save()
        self._start_one(name)
        self.se.console.log_event(user, f"{'Changed' if old else 'Defined'} tape library {name} ({info.get('library')}, {url})")
        await self.se._emit({"type": "tape_libraries"})
        return web.json_response({"ok": True, "library": info.get("library"), "library_id": info.get("library_id"),
                                  **({"fingerprint": fp} if fp else {})})

    async def delete(self, request):
        user = self._check(request, "tape_libraries_change")
        name = request.match_info["name"].upper()
        if name not in self.cfg:
            return web.json_response({"error": f"There is no tape library {name}"}, status=404)
        held = [m["volser"] for k, m in self.mounts.items() if k.split("/")[0] == name]
        if held:
            return web.json_response({"error": f"Volume {held[0]} of {name} is mounted here; unload it first"}, status=409)
        del self.cfg[name]
        self.se.config.save()
        t = self.tasks.pop(name, None)
        if t:
            t.cancel()
        self.state.pop(name, None)
        self.se.console.log_event(user, f"Removed tape library {name}")
        await self.se._emit({"type": "tape_libraries"})
        return web.json_response({"ok": True})

    async def mount_api(self, request):
        """Mount a library volume on an active image's library drive:
        {image, devnum, volser | scratch}."""
        user = self._check(request, "mount_media")
        body = await request.json()
        img = self.se.images.get(str(body.get("image", "")))
        if not img or not img.running:
            return web.json_response({"error": "The image is not active"}, status=409)
        try:
            r = await self.mount(img, str(body.get("devnum", "")), str(body.get("volser", "") or ""),
                                 str(body.get("scratch", "") or ""), user)
        except RuntimeError as e:
            return web.json_response({"error": str(e)}, status=409)
        return web.json_response({"ok": True, **r})

    async def volumes_api(self, request):
        """The volumes of a library this CPC may mount (Mount Media's list)."""
        self._check(request, "mount_media")
        name = request.match_info["name"].upper()
        if name not in self.cfg:
            return web.json_response({"error": f"There is no tape library {name}"}, status=404)
        try:
            body = await self._call(name, "GET", "/api/attach/volumes")
        except Exception as e:      # noqa: BLE001
            return web.json_response({"error": f"Tape library {name}: {e}"}, status=502)
        return web.json_response({**body, "automount": self.automount})

    async def request_api(self, request):
        """Tape Libraries, Library Request: {keywords} for a library."""
        self._check(request, "tape_libraries")
        name = request.match_info["name"].upper()
        if name not in self.cfg:
            return web.json_response({"error": f"There is no tape library {name}"}, status=404)
        body = await request.json()
        kws = [str(k).strip().upper() for k in (body.get("keywords") or []) if str(k).strip()]
        try:
            lines = await self.request(name, kws)
        except Exception as e:      # noqa: BLE001
            return web.json_response({"error": str(e)}, status=409)
        return web.json_response({"lines": lines})

    async def import_api(self, request):
        """Tape Libraries > Import: a tape file of the CPC's Media Library
        becomes a virtual volume of the library (copied; its VOLSER the one
        given or its VOL1 label's)."""
        user = self._check(request, "tape_libraries_change")
        name = request.match_info["name"].upper()
        if name not in self.cfg or not self.state.get(name, {}).get("connected"):
            return web.json_response({"error": f"Tape library {name} is not reachable"}, status=409)
        body = await request.json()
        file = str(body.get("file", ""))
        path = self.se.media.path(file)
        if not os.path.isfile(path):
            return web.json_response({"error": f"There is no file {file} in the Media Library"}, status=404)
        q = {"volser": str(body.get("volser", "")).strip().upper(), "category": str(body.get("category", "")).strip().upper(),
             "source": f"{self.se.cpc.get('name')} Media Library {file}"}
        try:
            with open(path, "rb") as f:
                r = await self._call(name, "PUT", "/api/attach/import", params=q, data=f)
        except RuntimeError as e:
            return web.json_response({"error": str(e)}, status=400)
        v = r["volume"]
        self.se.console.log_event(user, f"Tape library {name}: Media Library file {file} imported as volume {v['volser']} "
                                        f"(category {v['category']})")
        await self.se._emit({"type": "tape_libraries"})
        return web.json_response({"ok": True, "volser": v["volser"], "category": v["category"]})

    async def export_api(self, request):
        """Tape Libraries > Export: a copy of a virtual volume in the CPC's
        Media Library (a new file; the volume stays in the library)."""
        user = self._check(request, "tape_libraries_change")
        name = request.match_info["name"].upper()
        if name not in self.cfg or not self.state.get(name, {}).get("connected"):
            return web.json_response({"error": f"Tape library {name} is not reachable"}, status=409)
        body = await request.json()
        volser = str(body.get("volser", "")).strip().upper()
        file = str(body.get("file") or f"{volser}.het")
        path = self.se.media.path(file)
        if os.path.exists(path):
            return web.json_response({"error": f"The Media Library has a file {file} already"}, status=409)
        tmp = path + ".part"
        try:
            c = self.cfg[name]
            async with self.http.get(c["url"].rstrip("/") + f"/api/attach/export/{volser}", headers=self._headers(c),
                                     ssl=tls.client_ssl(c), timeout=aiohttp.ClientTimeout(total=3600)) as r:
                if r.status >= 400:
                    body = await r.json(content_type=None)
                    return web.json_response({"error": body.get("error", f"HTTP {r.status}")}, status=r.status)
                with open(tmp, "wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 20):
                        f.write(chunk)
            os.replace(tmp, path)
        except (aiohttp.ClientError, OSError) as e:
            return web.json_response({"error": f"Volume {volser} could not be copied: {e}"}, status=502)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self.se.console.log_event(user, f"Tape library {name}: volume {volser} copied to the Media Library as {file}")
        await self.se._emit({"type": "media"})
        return web.json_response({"ok": True, "file": file, "size": os.path.getsize(path)})

    async def automount_get(self, request):
        self._check(request, "tape_libraries")
        return web.json_response(self.automount)

    async def automount_put(self, request):
        user = self._check(request, "tape_libraries_change")
        body = await request.json()
        scratch = str(body.get("scratch") or "0002").upper()
        if not re.match(r"^[0-9A-F]{4}$", scratch):
            return web.json_response({"error": "The scratch category is four hexadecimal digits"}, status=400)
        self.se.config.data["tape_automount"] = {"enabled": bool(body.get("enabled", True)), "scratch": scratch}
        self.se.config.save()
        self.se.console.log_event(user, f"Tape library automatic mounts {'on' if body.get('enabled', True) else 'off'}, "
                                        f"scratch category {scratch}")
        await self.se._emit({"type": "tape_libraries"})
        return web.json_response(self.automount)

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/tape-libraries", self.get)
        r.add_put("/api/cpcs/{cpc}/tape-libraries/{name}", self.put)
        r.add_delete("/api/cpcs/{cpc}/tape-libraries/{name}", self.delete)
        r.add_post("/api/cpcs/{cpc}/tape-libraries-mount", self.mount_api)
        r.add_get("/api/cpcs/{cpc}/tape-libraries/{name}/volumes", self.volumes_api)
        r.add_post("/api/cpcs/{cpc}/tape-libraries/{name}/request", self.request_api)
        r.add_post("/api/cpcs/{cpc}/tape-libraries/{name}/import", self.import_api)
        r.add_post("/api/cpcs/{cpc}/tape-libraries/{name}/export", self.export_api)
        r.add_get("/api/cpcs/{cpc}/tape-automount", self.automount_get)
        r.add_put("/api/cpcs/{cpc}/tape-automount", self.automount_put)
