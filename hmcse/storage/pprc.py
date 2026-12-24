"""Remote mirror and copy (PPRC): Metro Mirror and Global Copy from this
storage system's volumes (primaries) to volumes of another storage console
(secondaries).

Paths (mkpprcpath) say how to reach the secondary storage system: its
storage image ID and WWNN, as on a DS8000, and (a HERC-SE addition) its
console's address and the attachment key of a "HERC-SE Remote Mirror" host
connection made there for this primary.

A pair (mkpprc) is established like a FlashCopy whose target is far away:

  1. The source is frozen (its hosts' requests held in the tunnels), its
     device server adds a shadow file (sf+), which freezes its base file,
     and from then on every write of a host to the source is queued for the
     secondary.  The hosts go on.
  2. The frozen base file is sent to the secondary storage console, which
     puts it in place of the target volume's file.
  3. The queued writes are replayed to the target over a mirror session (a
     Hercules shared device client of the secondary's LCU device server,
     through its attachment tunnel); then each new write is sent as it
     comes.  The source's shadow file is merged back (sf- merge).

The writes are the hosts' own shared-device WRITE requests (a track or
block number, an offset and the data), so the secondary gets exactly what
the primary does.  Metro Mirror (-type mmir) holds each host write until the
secondary has written it (synchronous); Global Copy (-type gcp) sends writes
in the background.  If the secondary cannot be reached, the pair is
suspended and the hosts carry on; resumepprc copies the volume again.

On the secondary, a volume that is a target is not available to its hosts
until failoverpprc (issued there) makes it so.  failbackpprc, issued where
the failover was made, makes that volume the primary of a pair to the other
storage system and copies it there; the other storage system's old pair is
suspended (its volume is now the target).  The two together, issued again
at the first site, give the pairs their first direction back.

Consistency groups: freezepprc suspends the Metro Mirror pairs of an LSS
pair and holds their primaries' host I/O (extended long busy) until
unfreezepprc or the 60-second timeout, so that what the secondaries hold is
of one instant.  A path made with -consistgrp freezes its pairs that way
when one of them is suspended by an error.
"""

import asyncio
import os
import re
import struct
import time

import aiohttp

from .. import tls
from .model import DSError, volid

HDR = struct.Struct(">BBHHH")
CONNECT, DISCONNECT, START, END, WRITE = 0xE0, 0xE1, 0xE2, 0xE3, 0xE9
VERSION_FLAG = (0 << 4) | 3                 # shared device protocol v0.3
PPRC_PROFILE = "HERC-SE Remote Mirror"
FREEZE_SECONDS = 60                         # the extended long busy timeout of a frozen consistency group


class MirrorSession:
    """A Hercules shared device client session to one secondary volume."""

    def __init__(self, http, url: str, key: str, vid: str, fingerprint: str = ""):
        self.http, self.url, self.key, self.vid = http, url, key, vid
        self.ssl = tls.client_ssl({"url": url, "fingerprint": fingerprint})
        self.ws = None
        self.id = 0
        self.buf = bytearray()
        self.lock = asyncio.Lock()

    async def open(self):
        self.ws = await self.http.ws_connect(re.sub(r"^http", "ws", self.url) + "/api/attach/tunnel",
                                             headers={"Authorization": f"Bearer {self.key}", "X-CPC": "PPRC"},
                                             heartbeat=30, max_msg_size=1 << 22, ssl=self.ssl)
        code, data = await self._request(CONNECT, VERSION_FLAG, b"")
        self.id = struct.unpack(">H", data[:2])[0]

    async def _recv(self):
        while True:
            if len(self.buf) >= 8:
                code, flag, dev, ln, ident = HDR.unpack_from(self.buf)
                if len(self.buf) >= 8 + ln:
                    data = bytes(self.buf[8:8 + ln])
                    del self.buf[:8 + ln]
                    return code, flag, data
            msg = await self.ws.receive()
            if msg.type != aiohttp.WSMsgType.BINARY:
                raise ConnectionError("the secondary storage system closed the mirror session")
            self.buf += msg.data

    async def _request(self, cmd: int, flag: int, data: bytes):
        await self.ws.send_bytes(HDR.pack(cmd, flag, int(self.vid, 16), len(data), self.id) + data)
        code, rflag, rdata = await self._recv()
        if code & 0xC0:                             # SHRD_ERROR, SHRD_IOERR
            raise ConnectionError(f"the secondary refused a request (code {code:02X} {rflag:02X})")
        return code, rdata

    async def write(self, flag: int, payload: bytes):
        async with self.lock:
            await self._request(START, 0, b"")
            try:
                await self._request(WRITE, flag, payload)
            finally:
                await self._request(END, 0, b"")

    async def close(self):
        if self.ws is not None:
            try:
                await self._request(DISCONNECT, 0, b"")
            except Exception:       # noqa: BLE001 - closing anyway
                pass
            await self.ws.close()
            self.ws = None


class Mirror:
    """One active pair on the primary: its queue and its session."""

    def __init__(self, mgr, key: str, rec: dict):
        self.mgr, self.key, self.rec = mgr, key, rec
        self.src, self.tgt = key.split(":")
        self.queue: list = []           # writes held while the volume is copied
        self.live = False
        self.session = None
        self.pending = asyncio.Queue()  # Global Copy: writes to send
        self.flowing = asyncio.Event()  # cleared while Global Mirror forms a consistency group
        self.flowing.set()
        self.task = None

    async def start_live(self, path: dict):
        self.session = MirrorSession(self.mgr.http, path["url"], path["key"], self.tgt, path.get("fingerprint", ""))
        await self.session.open()
        for flag, payload in self.queue:
            await self.session.write(flag, payload)
        self.queue = []
        self.live = True
        if self.rec["type"] == "gcp":
            self.task = asyncio.create_task(self._drain())

    async def _drain(self):
        while True:
            flag, payload = await self.pending.get()
            try:
                await self.flowing.wait()
                await self.session.write(flag, payload)
            except Exception as e:      # noqa: BLE001
                await self.mgr.suspend(self.key, f"the secondary could not be written ({e})")
                return
            finally:
                self.pending.task_done()
                self.rec["outofsync"] = self.pending.qsize()

    async def drained(self):
        """Until every write queued so far is on the secondary."""
        await self.pending.join()

    async def write(self, flag: int, payload: bytes):
        if not self.live:
            self.queue.append((flag, payload))
        elif self.rec["type"] == "gcp":
            self.pending.put_nowait((flag, payload))
            self.rec["outofsync"] = self.pending.qsize()
        else:
            try:
                await self.session.write(flag, payload)
            except Exception as e:      # noqa: BLE001
                await self.mgr.suspend(self.key, f"the secondary could not be written ({e})")

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.session:
            await self.session.close()


class RemoteMirror:
    def __init__(self, storage, devices):
        self.storage = storage
        self.devices = devices
        self.mirrors: dict[str, Mirror] = {}
        self.http = None
        self.lock = asyncio.Lock()
        storage.pprc = self

    @property
    def d(self):
        return self.storage.d

    @property
    def paths(self) -> dict:
        return self.d.setdefault("pprc_paths", {})

    @property
    def pairs(self) -> dict:
        return self.d.setdefault("pprc", {})

    @property
    def secondaries(self) -> dict:
        return self.d.setdefault("pprc_secondary", {})

    async def start(self):
        self.http = aiohttp.ClientSession()
        for key, rec in list(self.pairs.items()):
            if rec["state"] in ("Full Duplex", "Copy Pending"):
                rec.update(state="Suspended", reason="Storage console restarted; resume the pair")
        self.storage.save()

    async def stop(self):
        for m in list(self.mirrors.values()):
            await m.stop()
        if self.http:
            await self.http.close()

    # -------------------------------------------------------------- paths

    async def _remote(self, url: str, key: str, method: str, path: str, fingerprint: str | None = None, **kw):
        """A request to a secondary storage console; an https:// one must show
        the certificate its path pinned."""
        url = url.rstrip("/")
        if fingerprint is None:
            fingerprint = next((p.get("fingerprint", "") for p in self.paths.values() if p["url"] == url), "")
        async with self.http.request(method, url + path, headers={"Authorization": f"Bearer {key}"},
                                     ssl=tls.client_ssl({"url": url, "fingerprint": fingerprint}),
                                     timeout=aiohttp.ClientTimeout(total=3600), **kw) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:       # noqa: BLE001
                data = {"error": (await r.text())[:200]}
            if r.status != 200:
                raise DSError("CMUN03201E", f"The remote storage console answered: {data.get('error', r.status)}")
            return data

    def _local_key(self) -> str:
        """The key of this storage system's own remote mirror host connection
        (made when first needed): a path between two of its LSSs uses it."""
        st = self.storage
        for h in st.d["hosts"].values():
            if h.get("profile") == PPRC_PROFILE and h.get("name") == "pprc_local":
                return h["key"]
        st.mkhostconnect("pprc_local", profile=PPRC_PROFILE, host=st.image_id)
        return next(h["key"] for h in st.d["hosts"].values() if h.get("name") == "pprc_local")

    async def mkpprcpath(self, remotedev: str, wwnn: str, srclss: str, tgtlss: str, ports: list,
                         url: str, key: str, fingerprint: str = "", consistgrp: bool = False) -> list:
        self.storage.need_copy("mkpprcpath")
        srclss, tgtlss = srclss.upper(), tgtlss.upper()
        for l in (srclss, tgtlss):
            if not re.match(r"^[0-9A-F]{2}$", l):
                raise DSError("CMUN00012E", f"mkpprcpath: {l} is not an LSS ID.")
        if srclss not in self.d["lcus"] and srclss not in self.d["lss_fb"]:
            raise DSError("CMUN03202E", f"mkpprcpath: LSS {srclss} does not exist.")
        if remotedev.upper() == self.storage.image_id and not url and not key:
            # between two LSSs of this storage system: through its own console
            url, key = getattr(self.storage, "self_url", ""), self._local_key()
            if not url:
                raise DSError("CMUN03221E", "mkpprcpath: this storage console does not know its own address.")
        if not url or not key:
            raise DSError("CMUN00011E", "mkpprcpath: give -remoteurl (the remote storage console's address) and "
                                        "-remotekey (the attachment key of its HERC-SE Remote Mirror host connection).")
        old = next((p for p in self.paths.values() if p["url"] == url.rstrip("/")), None)
        try:
            fp = await tls.pin(url.rstrip("/"), fingerprint, old)
        except ValueError as e:
            raise DSError("CMUN03222E", f"mkpprcpath: {e}.")
        except (OSError, asyncio.TimeoutError) as e:
            raise DSError("CMUN03203E", f"mkpprcpath: The remote storage console {url} cannot be reached: {e}")
        try:
            info = await self._remote(url, key, "GET", "/api/attach/info", fingerprint=fp)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            raise DSError("CMUN03203E", f"mkpprcpath: The remote storage console {url} cannot be reached: {e}")
        if info.get("image_id", "").upper() != remotedev.upper():
            raise DSError("CMUN03204E", f"mkpprcpath: {url} is storage image {info.get('image_id')}, not {remotedev}.")
        if wwnn and info.get("wwnn") and wwnn.upper() != info["wwnn"].upper():
            raise DSError("CMUN03205E", f"mkpprcpath: The remote WWNN is {info['wwnn']}, not {wwnn}.")
        if info.get("host", {}).get("profile") != PPRC_PROFILE:
            raise DSError("CMUN03206E", f"mkpprcpath: The key is not of a '{PPRC_PROFILE}' host connection.")
        k = f"{srclss}:{tgtlss}:{remotedev.upper()}"
        self.paths[k] = {"srclss": srclss, "tgtlss": tgtlss, "remotedev": remotedev.upper(),
                         "wwnn": info.get("wwnn", wwnn), "ports": ports or ["I0100:I0100"], "url": url.rstrip("/"),
                         "key": key, "fingerprint": fp, "consistgrp": bool(consistgrp), "created": time.time()}
        self.storage.save()
        return [f"CMUC00149I mkpprcpath: Remote Mirror and Copy path {srclss}:{tgtlss} successfully established."]

    def rmpprcpath(self, remotedev: str, pairs: list) -> list:
        msgs = []
        for srclss, tgtlss in pairs:
            k = f"{srclss}:{tgtlss}:{remotedev.upper()}"
            if k not in self.paths:
                raise DSError("CMUN03207E", f"rmpprcpath: There is no path {srclss}:{tgtlss} to {remotedev}.")
            if any(p.split(":")[0][:2] == srclss and r["remotedev"] == remotedev.upper() for p, r in self.pairs.items()):
                raise DSError("CMUN03208E", f"rmpprcpath: Path {srclss}:{tgtlss} has Remote Mirror and Copy pairs.")
            del self.paths[k]
            msgs.append(f"CMUC00150I rmpprcpath: Remote Mirror and Copy path {srclss}:{tgtlss} successfully removed.")
        self.storage.save()
        return msgs

    def _path(self, src: str, tgt: str, remotedev: str) -> dict:
        p = self.paths.get(f"{src[:2]}:{tgt[:2]}:{remotedev.upper()}")
        if not p:
            raise DSError("CMUN03209E", f"mkpprc: There is no path from LSS {src[:2]} to LSS {tgt[:2]} of {remotedev}; "
                                        "make one with mkpprcpath.")
        return p

    # -------------------------------------------------------------- pairs

    async def mkpprc(self, remotedev: str, ptype: str, pairs: list) -> list:
        self.storage.need_copy("mkpprc")
        ptype = (ptype or "mmir").lower()
        if ptype not in ("mmir", "gcp"):
            raise DSError("CMUN00013E", "mkpprc: -type is mmir (Metro Mirror) or gcp (Global Copy).")
        msgs = []
        for src, tgt in pairs:
            v = self.d["volumes"].get(src)
            if not v or v["kind"] == "alias":
                raise DSError("CMUN03210E", f"mkpprc: Volume {src} does not exist or is an alias.")
            if f"{src}:{tgt}" in self.pairs or any(k.split(":")[0] == src for k in self.pairs):
                raise DSError("CMUN03211E", f"mkpprc: Volume {src} is already a Remote Mirror and Copy source.")
            if src in self.secondaries and self.secondaries[src].get("protected", True):
                raise DSError("CMUN03212E", f"mkpprc: Volume {src} is a Remote Mirror and Copy target.")
            path = self._path(src, tgt, remotedev)
            info = await self._remote(path["url"], path["key"], "GET", "/api/attach/info")
            t = next((x for x in info.get("volumes", []) if x["id"] == tgt), None)
            if not t:
                raise DSError("CMUN03213E", f"mkpprc: The remote storage system has no volume {tgt}.")
            if t["kind"] != v["kind"] or (v["kind"] == "ckd" and t["devtype"] != v["datatype"].split("-")[0]):
                raise DSError("CMUN03214E", f"mkpprc: Volumes {src} and {tgt} are not of the same type.")
            if (t.get("cyl") or t.get("blocks") or 0) < (v.get("cyl") or v.get("blocks")):
                raise DSError("CMUN03215E", f"mkpprc: Target volume {tgt} is smaller than {src}.")
        for src, tgt in pairs:
            key = f"{src}:{tgt}"
            self.pairs[key] = {"remotedev": remotedev.upper(), "type": ptype, "state": "Copy Pending", "reason": "-",
                               "created": time.time(), "outofsync": 0}
            self.storage.save()
            await self._establish(key)
            msgs.append(f"CMUC00153I mkpprc: Remote Mirror and Copy volume pair relationship {key} successfully created.")
        return msgs

    async def _establish(self, key: str):
        """Copy the source to the target and start mirroring its writes."""
        rec = self.pairs[key]
        src, tgt = key.split(":")
        path = self._path(src, tgt, rec["remotedev"])
        async with self.lock:
            m = Mirror(self, key, rec)
            server = self.devices.server_of(src)
            self.devices.freeze([src])
            try:
                if server:
                    ok, why = await server.command_wait(f"sf+ {src}", r"HHC00320I", r"HHC003(18|19)E|HHC00469E|HHC02200E")
                    if not ok:
                        rec.update(state="Suspended", reason=f"the volume could not be frozen: {why}")
                        raise DSError("CMUN03216E", f"mkpprc: Volume {src} could not be frozen: {why}")
                self.mirrors[key] = m           # its writes are queued from now on
            finally:
                self.devices.thaw()
            try:
                v = self.d["volumes"][src]
                with open(self.storage.vol_file(v), "rb") as f:
                    image = f.read()
                await self._remote(path["url"], path["key"], "PUT", f"/api/pprc/{tgt}",
                                   params={"primary": f"{self.storage.image_id}/{src}", "type": rec["type"]}, data=image)
                await m.start_live(path)
                rec.update(state="Full Duplex", reason="-", synced=time.time())
            except (DSError, aiohttp.ClientError, asyncio.TimeoutError, OSError, ConnectionError) as e:
                self.mirrors.pop(key, None)
                await m.stop()
                rec.update(state="Suspended", reason=f"the initial copy failed: {getattr(e, 'text', e)}")
                raise DSError("CMUN03217E", f"mkpprc: The initial copy of {key} failed: {getattr(e, 'text', e)}")
            finally:
                if server:
                    await server.command_wait(f"sf- {src} merge", r"HHC00325I", r"HHC003(22|23|24|26|27)[EW]")
                self.storage.save()

    async def on_write(self, vid: str, flag: int, payload: bytes):
        """A host's write to vid (from an attachment tunnel)."""
        for key, m in list(self.mirrors.items()):
            if m.src == vid:
                await m.write(flag, payload)

    def mirrored(self, vid: str) -> bool:
        return any(m.src == vid for m in self.mirrors.values())

    async def suspend(self, key: str, reason: str, group: bool = True):
        m = self.mirrors.pop(key, None)
        if m:
            await m.stop()
        if key in self.pairs:
            self.pairs[key].update(state="Suspended", reason=reason)
            self.storage.event("warning", f"Remote Mirror and Copy pair {key} suspended: {reason}")
            self.storage.save()
            # an error on a path with -consistgrp: its other pairs are frozen too
            p = self._path_of(key)
            if group and p and p.get("consistgrp") and not reason.startswith(("Host Source", "Freeze", "the other")):
                await self.freeze(p["srclss"], p["tgtlss"], p["remotedev"], f"pair {key}: {reason}")

    def _path_of(self, key: str):
        src, tgt = key.split(":")
        rec = self.pairs.get(key) or {}
        return self.paths.get(f"{src[:2]}:{tgt[:2]}:{rec.get('remotedev', '')}")

    def _group(self, srclss: str, tgtlss: str, remotedev: str) -> list:
        return sorted(k for k, r in self.pairs.items()
                      if k[:2] == srclss and k.split(":")[1][:2] == tgtlss and r["remotedev"] == remotedev.upper())

    async def freeze(self, srclss: str, tgtlss: str, remotedev: str, why: str = "freezepprc") -> list:
        """Suspend the pairs of an LSS pair and hold their primaries' host I/O."""
        keys = self._group(srclss, tgtlss, remotedev)
        for k in keys:
            if k in self.mirrors or self.pairs[k]["state"] != "Suspended":
                await self.suspend(k, "Freeze", group=False)
        self.devices.hold([k.split(":")[0] for k in keys], "pprc", FREEZE_SECONDS)
        self.storage.event("warning", f"Remote Mirror and Copy consistency group {srclss}:{tgtlss} frozen ({why}): "
                                      f"{len(keys)} pair(s) suspended, their hosts' I/O held until unfreezepprc or "
                                      f"{FREEZE_SECONDS} seconds")
        return keys

    async def freezepprc(self, remotedev: str, lss_pairs: list) -> list:
        self.storage.need_copy("freezepprc")
        msgs = []
        for src, tgt in lss_pairs:
            if f"{src}:{tgt}:{remotedev.upper()}" not in self.paths:
                raise DSError("CMUN03223E", f"freezepprc: There is no path {src}:{tgt} to {remotedev}.")
        for src, tgt in lss_pairs:
            await self.freeze(src, tgt, remotedev)
            msgs.append(f"CMUC00161W freezepprc: Remote Mirror and Copy consistency group {src}:{tgt} successfully created.")
        return msgs

    def unfreezepprc(self, remotedev: str, lss_pairs: list) -> list:
        msgs = []
        for src, tgt in lss_pairs:
            if f"{src}:{tgt}:{remotedev.upper()}" not in self.paths:
                raise DSError("CMUN03223E", f"unfreezepprc: There is no path {src}:{tgt} to {remotedev}.")
            self.devices.release([k.split(":")[0] for k in self._group(src, tgt, remotedev)], "pprc")
            msgs.append(f"CMUC00198I unfreezepprc: Remote Mirror and Copy pair {src}:{tgt} successfully thawed.")
        return msgs

    async def failbackpprc(self, remotedev: str, ptype: str, pairs: list) -> list:
        """Where a failover was made: each volume (given first) becomes the
        primary of a pair to the other storage system's volume, which gets
        a copy of it; resumepprc-like, the whole volume is copied."""
        self.storage.need_copy("failbackpprc")
        ptype = (ptype or "mmir").lower()
        if ptype not in ("mmir", "gcp"):
            raise DSError("CMUN00013E", "failbackpprc: -type is mmir (Metro Mirror) or gcp (Global Copy).")
        for v, w in pairs:
            if v not in self.d["volumes"]:
                raise DSError("CMUN03210E", f"failbackpprc: Volume {v} does not exist.")
            sec = self.secondaries.get(v)
            if sec and sec.get("protected", True):
                raise DSError("CMUN03224E", f"failbackpprc: Volume {v} is a Remote Mirror and Copy target: "
                                            "failoverpprc it first.")
            other = [k for k in self.pairs if k.split(":")[0] == v and k != f"{v}:{w}"]
            if other:
                raise DSError("CMUN03211E", f"failbackpprc: Volume {v} is already the source of {other[0]}.")
            self._path(v, w, remotedev)
        msgs = []
        for v, w in pairs:
            key = f"{v}:{w}"
            m = self.mirrors.pop(key, None)
            if m:
                await m.stop()
            self.secondaries.pop(v, None)
            rec = self.pairs.setdefault(key, {"created": time.time(), "outofsync": 0})
            rec.update(remotedev=remotedev.upper(), type=ptype, state="Copy Pending", reason="-")
            self.storage.save()
            await self._establish(key)
            self.storage.event("info", f"Remote Mirror and Copy pair {key} failed back: {v} is the primary")
            msgs.append(f"CMUC00197I failbackpprc: Remote Mirror and Copy pair {key} successfully failed back.")
        return msgs

    async def became_target(self, vid: str):
        """The other storage system failed back onto vid: a pair of which vid
        is the primary is suspended (vid is now the other's target)."""
        for k in [k for k in self.pairs if k.split(":")[0] == vid]:
            await self.suspend(k, "the other storage system failed back: this volume is now its target", group=False)

    def _pairs_exist(self, pairs: list, cmd: str):
        for s, t in pairs:
            if f"{s}:{t}" not in self.pairs:
                raise DSError("CMUN03218E", f"{cmd}: There is no Remote Mirror and Copy pair {s}:{t}.")

    async def pausepprc(self, pairs: list) -> list:
        self._pairs_exist(pairs, "pausepprc")
        for s, t in pairs:
            await self.suspend(f"{s}:{t}", "Host Source (paused)")
        return [f"CMUC00157I pausepprc: Remote Mirror and Copy volume pair {s}:{t} relationship successfully paused."
                for s, t in pairs]

    async def resumepprc(self, pairs: list, ptype: str = "") -> list:
        self._pairs_exist(pairs, "resumepprc")
        msgs = []
        for s, t in pairs:
            key = f"{s}:{t}"
            if key in self.mirrors:
                raise DSError("CMUN03219E", f"resumepprc: Pair {key} is not suspended.")
            if ptype:
                self.pairs[key]["type"] = ptype.lower()
            self.pairs[key].update(state="Copy Pending", reason="-")
            await self._establish(key)
            msgs.append(f"CMUC00158I resumepprc: Remote Mirror and Copy volume pair {key} relationship successfully resumed.")
        return msgs

    async def rmpprc(self, pairs: list) -> list:
        self._pairs_exist(pairs, "rmpprc")
        msgs = []
        for s, t in pairs:
            key = f"{s}:{t}"
            m = self.mirrors.pop(key, None)
            if m:
                await m.stop()
            rec = self.pairs.pop(key)
            path = self.paths.get(f"{s[:2]}:{t[:2]}:{rec['remotedev']}")
            if path:
                try:
                    await self._remote(path["url"], path["key"], "DELETE", f"/api/pprc/{t}")
                except Exception:       # noqa: BLE001 - the secondary may be gone
                    pass
            msgs.append(f"CMUC00155I rmpprc: Remote Mirror and Copy volume pair {key} relationship successfully withdrawn.")
        self.storage.save()
        return msgs

    # ---------------------------------------------------- secondary side

    def protected(self, vid: str) -> bool:
        """A secondary volume: not available to hosts (but to the primary)."""
        s = self.secondaries.get(vid)
        return bool(s and s.get("protected", True))

    def failoverpprc(self, pairs: list) -> list:
        """Issued on the secondary: its volume becomes usable by its hosts
        (pairs are given as secondary:primary, as on a DS8000)."""
        msgs = []
        for t, s in pairs:
            rec = self.secondaries.get(t)
            if not rec:
                raise DSError("CMUN03220E", f"failoverpprc: Volume {t} is not a Remote Mirror and Copy target.")
            rec.update(protected=False, state="Suspended (Host Source)", failover=time.time())
            self.storage.notify("volume", t)
            msgs.append(f"CMUC00196I failoverpprc: Remote Mirror and Copy pair {t}:{s} successfully reversed.")
        self.storage.save()
        return msgs
