"""What the HMC does with the files of a Ferrite CPC: the media libraries and
mounts, the reset and load profiles, Export/Import Profile Data, Backup and
Restore Critical Data, and the I/O configuration for the analyzer.

A Ferrite SE keeps no exported profile data and no backups of its own: the
HMC reads the files through the API and keeps the copies itself, in the
directory ferrite/<object definition> beside its configuration."""

import json
import os
import re
import time
from urllib.parse import quote

import aiohttp
from aiohttp import web

from . import backup
from .media import device_class
from .selink import Refused

SHARED = "shared:"          # leads the names of the shared library's files
KINDS = {"cards": "card"}   # Ferrite's kind of a file -> HERC-SE's, where they differ
PLAIN = "(standard)"        # a device type without a model
DASD_MODELS = {
    "2314": [PLAIN], "3310": [PLAIN], "3330": [PLAIN, "11"], "3340": ["35", "70"], "3350": [PLAIN],
    "3370": ["A1", "A2", "B1", "B2"], "3375": [PLAIN], "3380": [PLAIN, "D", "E", "J", "K"],
    "3390": [PLAIN, "2", "3", "9"], "0671": [PLAIN, "04", "08"], "9332": ["400", "600"], "9335": [PLAIN],
    "9336": ["10", "20", "25"]}
FBA = {"3310", "3370", "0671", "9332", "9335", "9336"}
PROFILE_FORMAT = "HERC-SE Ferrite profile data"
PROFILE_ID = re.compile(r"^\d{8}-\d{6}$")
KEEP = 20
TOML = {"Accept": "application/toml"}


def media_ref(name: str) -> dict:
    if name.startswith(SHARED):
        return {"library": "shared", "path": name[len(SHARED):]}
    return {"library": "cpc", "path": name}


def media_name(ref: dict) -> str:
    return (SHARED if ref.get("library") == "shared" else "") + (ref.get("path") or "")


def labelled_tape(volser: str) -> bytes:
    """An AWSTAPE image as IEHINITT initializes a tape: VOL1, a dummy HDR1
    and a tape mark."""
    blocks = [f"VOL1{volser:<6}".ljust(80).encode("cp037"), ("HDR1" + "0" * 76).encode("cp037"), b""]
    out, before = b"", 0
    for b in blocks:
        out += len(b).to_bytes(2, "little") + before.to_bytes(2, "little") + (b"\xA0\x00" if b else b"\x40\x00") + b
        before = len(b)
    return out


class FerriteFiles:
    """The part of FerriteSELink that works on the CPC's files."""

    # ------------------------------------------------- requests that stream

    async def relay(self, request, path: str, user: str):
        """A request of the HMC that HERC-SE's SE would get as it is: its body
        or its answer can be a large file."""
        rest = path.split("/", 4)[4]
        name = request.match_info.get("name")
        try:
            if not self.cpc or path.split("/")[3] != self.cpc["name"]:
                raise Refused(404, "No such CPC on this Support Element")
            if rest == "media" and request.method == "GET":
                return web.json_response(await self._media_list())
            if rest == "media" and request.method == "POST":
                return web.json_response(await self._media_create(await request.json(), user))
            if name and rest == "media/" + name:
                if request.method == "GET":
                    return await self._media_download(request, name, user)
                if request.method == "PUT":
                    return web.json_response(await self._media_upload(request, name, user))
                if request.method == "DELETE":
                    return web.json_response(await self._media_delete(name, user))
            if rest == "sioc":
                return web.json_response({"cpc": self.cpc["name"], "rows": self._sioc()})
            if rest == "restore" or rest.split("/")[0] == "backups":
                return await self._backups(request, rest, user)
            raise self._not_served()
        except Refused as e:
            return web.json_response({"error": str(e)}, status=e.status)

    # --------------------------------------------------------------- media

    async def _media_files(self) -> list:
        try:
            return await self.call("GET", self._cpc + "/media")
        except Refused as e:
            if e.status == 500 and "os error 2" in str(e):
                raise Refused(502, "The Support Element cannot list its media library. If it was started as "
                                   "'ferrite se .', start it with the full path of the CPC's directory.")
            raise

    async def _media_list(self) -> dict:
        files, drives = [], {}
        # a tape mounted on the running CPC can be told as locked only: the
        # devices say which drive has it
        for d in await self.call("GET", self._cpc + "/devices"):
            if d.get("medium"):
                drives.setdefault(media_name(d["medium"].get("file") or {}), []).append(d["number"])
        for f in await self._media_files():
            use = sorted({x.get("device") or "" for x in f.get("in_use_by") or []} | set(drives.get(media_name(f), [])))
            if f.get("locked") and not use:
                use.append("another program")
            kind = f.get("kind", "other")
            files.append({"name": media_name(f), "path": media_name(f), "kind": KINDS.get(kind, kind),
                          "size": f.get("size", 0), "modified": self.epoch(f.get("modified")), "in_use": use})
        return {"dir": "", "free": None, "files": files, "dasd_models": DASD_MODELS, "dasd_default": "3350"}

    async def _media_etag(self, name: str) -> str:
        """The version of a library's file, "" if there is none."""
        return next((f.get("etag", "") for f in await self._media_files() if media_name(f) == name), "")

    def _media_request(self, method, name, user, headers=None, data=None):
        return self.hmc.http.request(
            method, self.base + self.V1 + self._cpc + "/media/files", params=media_ref(name), data=data,
            headers={**self.headers(user), **(headers or {})}, allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600))

    async def _media_put(self, name, user, data, replace=False, length=None) -> None:
        headers = {"Content-Type": "application/octet-stream"}
        etag = await self._media_etag(name)
        if etag and not replace:
            raise Refused(409, f"{name} is already in the media library")
        headers.update({"If-Match": etag} if etag else {"If-None-Match": "*"})
        if length is not None:
            headers["Content-Length"] = str(length)
        async with self._media_request("PUT", name, user, headers, data) as r:
            await self.refused(r)

    async def _media_upload(self, request, name, user) -> dict:
        await self._media_put(name, user, request.content, request.query.get("replace") == "1", request.content_length)
        return {"ok": True, "name": name, "size": request.content_length}

    async def _media_download(self, request, name, user):
        async with self._media_request("GET", name, user) as r:
            await self.refused(r)
            file = re.sub(r'[^\x20-\x7e]|["\\]', "_", name.rsplit("/", 1)[-1])
            out = web.StreamResponse(headers={"Content-Type": "application/octet-stream",
                                              "Content-Disposition": f'attachment; filename="{file}"'})
            if r.content_length is not None:
                out.content_length = r.content_length
            await out.prepare(request)
            async for chunk in r.content.iter_chunked(1 << 18):
                await out.write(chunk)
            await out.write_eof()
            return out

    async def _media_delete(self, name, user) -> dict:
        etag = await self._media_etag(name)
        if not etag:
            raise Refused(404, "No such file")
        async with self._media_request("DELETE", name, user, {"If-Match": etag}) as r:
            await self.refused(r)
        return {"ok": True}

    async def _media_create(self, body, user) -> dict:
        name = str(body.get("name", "")).strip()
        volser = str(body.get("volser", "")).strip().upper()
        if volser and not re.match(r"^[A-Z0-9#@$]{1,6}$", volser):
            raise Refused(400, "A volume serial is 1-6 letters or digits")
        if body.get("type") == "tape":
            if not name.lower().endswith((".aws", ".het")):
                raise Refused(400, "The name of a tape file ends in .aws or .het")
            await self._media_put(name, user, labelled_tape(volser or "SCRTCH") if body.get("labels", True) else b"")
            return {"ok": True}
        if body.get("type") != "dasd":
            raise Refused(400, "Create a dasd or tape file")
        devtype, model = str(body.get("devtype", "")), str(body.get("model", "")) or PLAIN
        if model not in DASD_MODELS.get(devtype, []):
            raise Refused(400, f"Choose a {devtype} model: {', '.join(DASD_MODELS.get(devtype, []))}")
        if body.get("linux"):
            raise Refused(400, "Ferrite does not format volumes for Linux")
        fmt = "fba" if devtype in FBA else "ckd"
        if body.get("compressed", True):
            fmt = {"fba": "cfba", "ckd": "cckd"}[fmt]
        job = await self.call("POST", self._cpc + "/dasd/init", user, {
            "file": media_ref(name), "type": devtype if model == PLAIN else f"{devtype}-{model}",
            "format": fmt, "volser": volser or "VOL001"})
        ok, text = await self._outcome(job["id"], "New DASD volume")
        if not ok:
            raise Refused(400, text)
        return {"ok": True}

    async def _mount(self, body, user) -> dict:
        number = self.device_number(body.get("devnum"), "Give a device number")
        device = next((d for d in self.devices if d["number"] == number), None)
        if not device:
            raise Refused(400, f"Device {number} is not in the CPC's I/O configuration")
        cls = device_class(device["type"])
        if cls not in ("tape", "card"):
            raise Refused(400, f"On a running Ferrite CPC only tapes and card decks are mounted. The file of device "
                               f"{number} ({device['type']}) is in the CPC's device map (emio.toml), read at a power-on reset.")
        path = f"{self._cpc}/devices/{number}/medium"
        name = str(body.get("media") or "").strip()
        if not name:
            if body.get("configured"):
                raise Refused(400, "Select a file of the media library")
            await self.call("DELETE", path, user)
            return {"ok": True}
        medium = {"file": media_ref(name)}
        known = {"tape": {"ro": ("read_only", True), "rw": ("read_only", False)},
                 "card": {"binary": ("binary", True), "ebcdic": ("binary", True), "ascii": ("binary", False),
                          "eof": ("eof", True), "noeof": ("eof", False)}}[cls]
        for option in str(body.get("options") or "").lower().split():
            if option not in known:
                raise Refused(400, f"Option {option} is not one of {', '.join(known)}")
            key, value = known[option]
            medium[key] = value
        await self.call("PUT", path, user, medium)
        return {"ok": True}

    # ------------------------------------------------------------ profiles

    def _profile_path(self, kind, name) -> str:
        return f"{self._cpc}/profiles/{kind}/{quote(name, safe='')}"

    async def _store(self, path, user, body, etag, **kw):
        """Replace a file whose version is etag, or make a new one."""
        await self.call("PUT", path, user, body, headers={
            **({"If-Match": etag} if etag else {"If-None-Match": "*"}), **kw.pop("headers", {})}, **kw)

    async def _change_profile(self, kind, name, user, changes: dict):
        """Set the keys of a profile, new or not; None removes one.  The keys
        this console does not know stay as they are."""
        path = self._profile_path(kind, name)
        profile, etag = await self.exchange("GET", path, optional=True)
        profile = {k: v for k, v in {**(profile or {}), **changes}.items() if v is not None}
        await self._store(path, user, profile, etag)

    async def _profiles(self) -> dict:
        names = [i["name"] for i in self.cpc.get("images", [])]
        reset, load = [], []
        for p in await self.call("GET", self._cpc + "/profiles/reset"):
            d = await self.call("GET", self._profile_path("reset", p["name"]), optional=True) or {}
            during = d.get("load", True)        # absent is as true: the default load profile
            reset.append({"name": p["name"], "description": d.get("description", ""), "partitions": names,
                          "load_delay": 0, "shared_io": None, "iocds": d.get("iocds", "A0"),
                          "load": "default" if during is True else during or ""})
        for p in await self.call("GET", self._cpc + "/profiles/load"):
            d = await self.call("GET", self._profile_path("load", p["name"]), optional=True) or {}
            load.append({"name": p["name"], "description": d.get("description", ""), "address": d.get("address", ""),
                         "ldipl": d.get("ldipl", ""), "clear": bool(d.get("clear")), "stop": bool(d.get("stop")),
                         "script": d.get("script", "")})
        slots = [{"slot": s["slot"], "name": s.get("name", "")} for s in await self.call("GET", self._cpc + "/iocds")]
        return {"assigned": self.cpc.get("activation_profile", "default"),
                "last_reset": self.cpc.get("last_reset", {}).get("reset_profile", ""),
                "reset": reset, "load": load, "images": [], "slots": slots}

    async def _put_profile(self, kind, name, body, user) -> dict:
        text = lambda key: str(body.get(key) or "").strip() or None             # noqa: E731
        changes = {"description": text("description")}
        if kind == "reset":
            changes.update(iocds=text("iocds"), load=text("load") or False)
        else:
            address = text("address")
            changes.update(address=address and self.device_number(address), ldipl=None if address else text("ldipl"),
                           clear=bool(body.get("clear")), stop=bool(body.get("stop")), script=text("script"))
        await self._change_profile(kind, name, user, changes)
        return {"ok": True}

    async def _delete_profile(self, kind, name, user) -> dict:
        path = self._profile_path(kind, name)
        _, etag = await self.exchange("GET", path)
        await self.call("DELETE", path, user, headers={"If-Match": etag})
        return {"ok": True}

    # -------------------------------------------- Export/Import Profile Data

    def _folder(self, name: str) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(self.hmc.config.path)), "ferrite", self.d["id"], name)

    @staticmethod
    def _summary(d: dict) -> dict:
        return {"exported": d.get("exported", 0), "exported_by": d.get("exported_by", ""),
                "cpc": (d.get("cpc") or {}).get("name", ""), "machine": (d.get("cpc") or {}).get("type", ""),
                "reset": sorted(d.get("reset_profiles") or {}), "load": sorted(d.get("load_profiles") or {}),
                "images": [], "activity": [], "activation_profile": d.get("activation_profile", "")}

    async def _profile_data(self, method, rest, user, body) -> dict:
        folder = self._folder("profile_data")
        saved = []
        if os.path.isdir(folder):
            for f in sorted(os.listdir(folder), reverse=True):
                if f.endswith(".json") and PROFILE_ID.match(f[:-5]):
                    try:
                        with open(os.path.join(folder, f)) as fh:
                            saved.append(dict(self._summary(json.load(fh)), id=f[:-5]))
                    except (OSError, ValueError):
                        continue
        if (method, rest) == ("GET", ""):
            return {"saved": saved, "current": self._summary(await self._profile_files(""))}
        if (method, rest) == ("POST", "export"):
            d = await self._profile_files(user)
            stamp = lambda: time.strftime("%Y%m%d-%H%M%S", time.localtime(d["exported"]))       # noqa: E731
            if body.get("target") == "media":
                return {"filename": f"{self.cpc['name']}-profiles-{stamp()}.json", "data": d}
            os.makedirs(folder, mode=0o700, exist_ok=True)
            while os.path.exists(os.path.join(folder, stamp() + ".json")):
                d["exported"] += 1
            with open(os.path.join(folder, stamp() + ".tmp"), "w") as f:
                json.dump(d, f, indent=1)
            os.replace(os.path.join(folder, stamp() + ".tmp"), os.path.join(folder, stamp() + ".json"))
            for old in saved[KEEP - 1:]:
                os.remove(os.path.join(folder, old["id"] + ".json"))
            return {"id": stamp(), **self._summary(d)}
        if (method, rest) == ("POST", "import"):
            d = body.get("data")
            if body.get("source") == "disk":
                d = self._read_saved(folder, str(body.get("id", "")))
            return await self._import(d, bool(body.get("assign", True)), user)
        if method == "DELETE" and rest in [x["id"] for x in saved]:
            os.remove(os.path.join(folder, rest + ".json"))
            return {"ok": True}
        raise Refused(404, "There is no such saved copy")

    @staticmethod
    def _read_saved(folder, pid):
        try:
            if PROFILE_ID.match(pid):
                with open(os.path.join(folder, pid + ".json")) as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
        raise Refused(404, "There is no such saved copy")

    async def _profile_files(self, user) -> dict:
        d = {"format": PROFILE_FORMAT, "version": 1, "exported": time.time(), "exported_by": user,
             "cpc": {k: self.cpcs[0][k] for k in ("name", "type", "model", "serial")},
             "activation_profile": self.cpc.get("activation_profile", "")}
        for kind in ("reset", "load"):
            d[kind + "_profiles"] = {
                p["name"]: await self.call("GET", self._profile_path(kind, p["name"]), optional=True) or {}
                for p in await self.call("GET", f"{self._cpc}/profiles/{kind}")}
        return d

    async def _import(self, d, assign, user) -> dict:
        if not isinstance(d, dict) or d.get("format") != PROFILE_FORMAT:
            raise Refused(400, "This is not profile data of a Ferrite CPC")
        done = []
        # the load profiles first: a reset profile names one
        for kind in ("load", "reset"):
            profiles = d.get(kind + "_profiles") or {}
            if not isinstance(profiles, dict) or not all(isinstance(p, dict) for p in profiles.values()):
                raise Refused(400, "The file's profiles are not readable")
            for name, profile in profiles.items():
                path = self._profile_path(kind, name)
                try:
                    now, etag = await self.exchange("GET", path, optional=True)
                    if now != profile:
                        await self._store(path, user, profile, etag)
                except Refused as e:
                    raise Refused(e.status, f"The {kind} profile {name} was not imported: {e}. "
                                            f"Imported before it: {', '.join(done) or 'none'}")
                done.append(f"{kind} {name}")
        text = f"Imported {len(d.get('reset_profiles') or {})} reset and {len(d.get('load_profiles') or {})} load profile(s)"
        if assign and d.get("activation_profile"):
            await self.call("PATCH", self._cpc, user, {"activation_profile": d["activation_profile"]})
            text += f"; activation profile {d['activation_profile']}"
        return {"ok": True, "text": text, "reset": sorted(d.get("reset_profiles") or {}), "images": []}

    # ------------------------------------- Backup and Restore Critical Data

    async def _backups(self, request, rest, user):
        store = backup.Store(self._folder("backups"), "ferrite")
        bid = rest.partition("/")[2]
        if rest == "backups" and request.method == "GET":
            return web.json_response({"backups": store.list(), "cpc": self.cpc["name"], "operating": self._activated()})
        if rest == "backups" and request.method == "POST":
            blob, manifest = backup.make("ferrite", await self._critical_data(), None, {
                "by": user, "console_name": self.hmc.config.data.get("console_name", "HMC"), "cpc": self.cpc["name"],
                "machine": self.cpc.get("model", "")})
            return web.json_response({"id": store.save(blob, manifest), "created": manifest["created"]})
        if bid and request.method == "GET":
            return backup.download(request, store, bid, self.cpc["name"])
        if bid and request.method == "DELETE":
            if not store.delete(bid):
                raise Refused(404, "There is no such backup")
            return web.json_response({"ok": True})
        if rest == "restore" and request.method == "POST":
            try:
                if request.query.get("id"):
                    p = store.path(request.query["id"])
                    if not p:
                        raise Refused(404, "There is no such backup")
                    with open(p, "rb") as f:
                        blob = f.read()
                else:
                    blob = await backup.read_body(request)
                manifest, data, _ = backup.read(blob, "ferrite")
            except ValueError as e:
                raise Refused(400, str(e))
            return web.json_response(await self._restore(manifest, data, user))
        raise self._not_served()

    def _activated(self) -> bool:
        return any(i["state"] != "not-activated" for i in self.cpc.get("images", []))

    async def _critical_data(self) -> dict:
        """The CPC's files as they are stored, comments included, by their
        paths in the API, in the order they are restored in."""
        files = {}

        async def keep(path, headers=TOML):
            text = await self.call("GET", f"{self._cpc}/{path}", optional=True, headers=headers, text=True)
            if text is not None:
                files[path] = text
        await keep("configuration")
        slots = await self.call("GET", self._cpc + "/iocds")
        for s in slots:
            await keep(f"iocds/{s['slot']}/source", {})
        await keep("device-map")
        for kind in ("load", "reset"):
            for p in await self.call("GET", f"{self._cpc}/profiles/{kind}"):
                await keep(f"profiles/{kind}/{quote(p['name'], safe='')}")
        return {"cpc": self.cpc["name"], "files": files, "settings": {
            k: self.cpc[k] for k in ("description", "lockout_disruptive_tasks", "activation_profile") if k in self.cpc}}

    async def _restore(self, manifest, data, user) -> dict:
        if data.get("cpc") != self.cpc["name"]:
            raise Refused(409, f"This is a backup of CPC {data.get('cpc', '?')}, not of {self.cpc['name']}")
        if self._activated():
            raise Refused(409, "Deactivate the CPC before restoring its critical data")
        files = data.get("files") or {}
        allowed = re.compile(r"^(configuration|device-map|iocds/[A-Za-z0-9]+/source|profiles/(load|reset)/[^/?#]+)$")
        if not all(allowed.match(p) and "/.." not in p for p in files):
            raise Refused(400, "The backup holds a file that is not critical data")
        changed = []
        for path, text in files.items():
            kind = {} if path.startswith("iocds/") else TOML
            try:
                now, etag = await self.exchange("GET", f"{self._cpc}/{path}", optional=True, headers=kind, text=True)
                if now is not None and now.strip() == text.strip():
                    continue
                await self._store(f"{self._cpc}/{path}", user, None, etag,
                                  # a profile without a file reads as empty, and an empty body is refused
                                  data=(text.strip() and text or "\n").encode(),
                                  headers={"Content-Type": "application/toml" if kind else "text/plain; charset=utf-8"})
            except Refused as e:
                raise Refused(e.status, f"{path} was not restored: {e}. Restored before it: {', '.join(changed) or 'none'}")
            changed.append(path)
        if data.get("settings"):
            await self.call("PATCH", self._cpc, user, data["settings"])
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(manifest.get("created", 0)))
        return {"ok": True, "text": f"Restored the critical data of CPC {self.cpc['name']} from the backup of {when}: "
                                    f"{len(changed)} of {len(files)} files had changed"}

    # ------------------------------------------------------ I/O configuration

    def _sioc(self) -> list:
        """The I/O configuration as rows of channel path and control unit.  An
        S/370 has no physical channel numbers: the channel path stands for them."""
        status = "Operating" if self._activated() else "Not activated"
        groups = {}
        for d in self.devices:
            for p in d.get("paths") or []:
                for cu in d.get("control_units") or [""]:
                    groups.setdefault((p, cu), []).append(d)
        rows = []
        for (p, cu), devices in sorted(groups.items()):
            numbers, ranges = sorted(int(d["number"], 16) for d in devices), []
            for n in numbers:
                if ranges and n == ranges[-1][1] + 1:
                    ranges[-1][1] = n
                else:
                    ranges.append([n, n])
            rows.append({"pchid": p, "css_chpid": p, "chpid": p, "chpid_type": self.path_types.get(p, ""),
                         "partition": self.cpc["name"], "lparnum": "-", "status": status, "cu": cu,
                         "cu_type": self.units.get(cu, ""), "devtypes": sorted({d["type"] for d in devices}),
                         "devices": ", ".join(f"{a:03X}" if a == b else f"{a:03X}-{b:03X}" for a, b in ranges),
                         "count": len(devices)})
        return rows
