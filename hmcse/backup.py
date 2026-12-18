"""Backup Critical Data, Backup Critical Console Data and Restore Critical Data.

After the HMC Operations Guide (SC28-6919): Backup Critical Data "transfers
critical CPC data that is stored on its Support Element to the Hardware
Management Console and copies it to removable media"; Backup Critical
Console Data backs up "the data that is stored on your Hardware Management
Console hard disk and is critical to support Hardware Management Console
operations"; Restore Critical Data restores a Support Element's critical
data from that media.  Roles, from the guide's task tables: System
Programmer and Service Representative back up; only the Service
Representative restores.

Here a backup is one gzip-compressed tar archive:

  manifest.json   what it is: an SE's or an HMC's, of which console and CPC,
                  when and by whom, and the files it holds
  config.json     the console's configuration file: users, profiles, reset
                  profiles, schedules and settings (SE); Support Element
                  definitions, users, groups and emulators (HMC)
  data/...        an SE's OSA/SF and OSA-ICC configurations and its saved
                  profile data

The configuration includes an SE's storage system and tape library
definitions (addresses, attachment keys, CHPIDs); the tape volumes its
partitions hold now are left out, and kept by a restore. The tape library
and storage consoles back up their configuration the same way (kind "tape"
and "storage", downloaded by their administrator, restored with --restore):
users, hosts and their attachment keys, categories, constructs, pools and
the volume definitions, not the volumes' contents.

Media Library volumes, OSA traces and the generated hercules.cnf files are
not critical data and are left out.  Each backup is kept on the console's
own disk (the newest KEEP), and can be downloaded: the download is the
"removable media".  An archive holds password hashes and API tokens, so it
should be kept as safely as the console itself.

Restore replaces the configuration and the data files with the backup's.
On a running SE every image must be deactivated first, the backup must be
of the same CPC, and the SE keeps its current API token, so that the HMCs
that use it stay connected.  A console that is being installed again is
restored with --restore FILE, before it is started (its API token is then
the backup's).
"""

import fnmatch
import io
import json
import os
import re
import sys
import tarfile
import time

from aiohttp import web

from . import __version__

FORMAT = "HERC-SE critical data"
VERSION = 1
KEEP = 10
MAX_FILE = 16 << 20
MAX_ARCHIVE = 64 << 20
ID_RE = re.compile(r"^(se|hmc|ferrite)-\d{8}-\d{6}$")
# Data files of an SE that are critical data, relative to its data directory.
SE_DATA = ["oat/*.json", "oat/*.oat", "osc/*.json", "profile_data/*.json"]
# Configuration keys that are the console's state now, not critical data: not
# backed up, and kept as they are by a restore (an SE's tape mounts: the
# volumes its partitions hold, which it must still give back).
RUNTIME_KEYS = ("tape_mounts",)
KINDS = {"se": "a Support Element", "hmc": "a Hardware Management Console", "ferrite": "a Ferrite CPC",
         "tape": "a tape library console", "storage": "a storage console"}


def _error(status, text):
    return web.json_response({"error": text}, status=status)


def make(kind: str, config: dict, data_dir: str | None, meta: dict) -> tuple[bytes, dict]:
    """A backup archive and its manifest."""
    files = {}
    if data_dir:
        for pattern in SE_DATA:
            folder, mask = pattern.split("/")
            path = os.path.join(data_dir, folder)
            if os.path.isdir(path):
                for name in sorted(os.listdir(path)):
                    full = os.path.join(path, name)
                    if fnmatch.fnmatch(name, mask) and os.path.isfile(full) and not os.path.islink(full) \
                            and os.path.getsize(full) <= MAX_FILE:
                        with open(full, "rb") as f:
                            files[f"{folder}/{name}"] = f.read()
    config = {k: v for k, v in config.items() if k not in RUNTIME_KEYS}
    manifest = dict(meta, format=FORMAT, version=VERSION, kind=kind, created=time.time(),
                    program=f"HERC-SE {__version__}", files=sorted(files))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, blob):
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(blob), int(manifest["created"]), 0o600
            tar.addfile(info, io.BytesIO(blob))
        add("manifest.json", json.dumps(manifest, indent=1).encode())
        add("config.json", json.dumps(config, indent=1).encode())
        for name, blob in files.items():
            add("data/" + name, blob)
    return buf.getvalue(), manifest


def read(blob: bytes, kind: str) -> tuple[dict, dict, dict]:
    """(manifest, config, data files) of a backup archive; ValueError says
    what is wrong with it.  Only the members a backup holds are read."""
    if len(blob) > MAX_ARCHIVE:
        raise ValueError("The file is too large to be a backup")
    try:
        tar = tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError):
        raise ValueError("The file is not a HERC-SE backup")
    members, files = {}, {}
    with tar:
        for m in tar.getmembers():
            if not m.isfile() or m.size > MAX_FILE:
                continue
            members[m.name] = m
        def get(name):
            f = tar.extractfile(members[name])
            return f.read()
        try:
            manifest = json.loads(get("manifest.json"))
            config = json.loads(get("config.json"))
        except (KeyError, ValueError):
            raise ValueError("The file is not a HERC-SE backup")
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise ValueError("The file is not a HERC-SE backup")
        if int(manifest.get("version") or 0) > VERSION:
            raise ValueError("The backup was made by a newer version of HERC-SE")
        if manifest.get("kind") != kind:
            raise ValueError(f"This is a backup of {KINDS.get(manifest.get('kind'), 'another console')}, "
                             f"not of {KINDS[kind]}")
        if not isinstance(config, dict):
            raise ValueError("The backup's configuration is not readable")
        if kind == "se":
            for name in manifest.get("files") or []:
                if not any(fnmatch.fnmatch(name, p) for p in SE_DATA) or "/" in name.split("/", 1)[1] \
                        or ".." in name or "data/" + name not in members:
                    raise ValueError(f"The backup holds a file that is not critical data: {name}")
                files[name] = get("data/" + name)
    return manifest, config, files


def put_files(data_dir: str, files: dict):
    """Replace an SE's critical data files with a backup's."""
    for pattern in SE_DATA:
        folder, mask = pattern.split("/")
        path = os.path.join(data_dir, folder)
        if os.path.isdir(path):
            for name in os.listdir(path):
                if fnmatch.fnmatch(name, mask):
                    os.remove(os.path.join(path, name))
    for name, blob in files.items():
        folder, base = name.split("/")
        os.makedirs(os.path.join(data_dir, folder), exist_ok=True)
        with open(os.path.join(data_dir, folder, base), "wb") as f:
            f.write(blob)


def restore_cli(path: str, kind: str, config_path: str, data_dir: str | None) -> int:
    """--restore FILE: restore, then exit (0, or 1 with the reason)."""
    try:
        restore_offline(path, kind, config_path, data_dir)
    except (OSError, ValueError) as e:
        print(f"Not restored: {e}", file=sys.stderr)
        return 1
    return 0


def restore_offline(path: str, kind: str, config_path: str, data_dir: str | None):
    """--restore: put a backup in place before the console starts."""
    with open(path, "rb") as f:
        manifest, config, files = read(f.read(), kind)
    try:
        with open(config_path) as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    config.update({k: old[k] for k in RUNTIME_KEYS if k in old})
    os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
    tmp = config_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(config, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, config_path)
    if data_dir:
        put_files(data_dir, files)
    print(f"Restored the critical data of {manifest.get('console_name', '?')} "
          f"from {time.strftime('%Y-%m-%d %H:%M', time.localtime(manifest.get('created', 0)))}")


class Store:
    """The backups kept on a console's disk."""

    def __init__(self, folder: str, kind: str):
        self.folder, self.kind = folder, kind

    def list(self) -> list:
        out = []
        if os.path.isdir(self.folder):
            for f in sorted(os.listdir(self.folder), reverse=True):
                if f.endswith(".tgz") and ID_RE.match(f[:-4]):
                    meta = os.path.join(self.folder, f[:-4] + ".json")
                    try:
                        with open(meta) as fh:
                            m = json.load(fh)
                    except (OSError, ValueError):
                        m = {}
                    out.append({"id": f[:-4], "created": m.get("created", 0), "by": m.get("by", ""),
                                "console_name": m.get("console_name", ""), "cpc": m.get("cpc", ""),
                                "size": os.path.getsize(os.path.join(self.folder, f)),
                                "files": len(m.get("files") or [])})
        return out

    def save(self, blob: bytes, manifest: dict) -> str:
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        t = manifest["created"]
        bid = f"{self.kind}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t))}"
        while os.path.exists(os.path.join(self.folder, bid + ".tgz")):
            t += 1
            bid = f"{self.kind}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t))}"
        for ext, data in ((".tgz", blob), (".json", json.dumps(manifest).encode())):
            tmp = os.path.join(self.folder, bid + ext + ".tmp")
            with open(tmp, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, os.path.join(self.folder, bid + ext))
        for old in self.list()[KEEP:]:
            self.delete(old["id"])
        return bid

    def path(self, bid: str) -> str | None:
        p = os.path.join(self.folder, bid + ".tgz")
        return p if ID_RE.match(bid) and os.path.exists(p) else None

    def delete(self, bid: str) -> bool:
        p = self.path(bid)
        if not p:
            return False
        os.remove(p)
        if os.path.exists(p[:-4] + ".json"):
            os.remove(p[:-4] + ".json")
        return True


async def read_body(request) -> bytes:
    """An uploaded archive, read up to MAX_ARCHIVE."""
    blob = bytearray()
    async for chunk in request.content.iter_chunked(1 << 20):
        blob += chunk
        if len(blob) > MAX_ARCHIVE:
            raise ValueError("The file is too large to be a backup")
    return bytes(blob)


def download(request, store: Store, bid: str, name: str):
    p = store.path(bid)
    if not p:
        return _error(404, "There is no such backup")
    return web.FileResponse(p, headers={"Content-Type": "application/gzip",
                                        "Content-Disposition": f'attachment; filename="{name}-{bid}.tgz"'})


class SEBackup:
    """Backup Critical Data and Restore Critical Data of the SE's CPC."""

    def __init__(self, se):
        self.se = se
        self.store = Store(os.path.join(se.data_dir, "backups"), "se")

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/backups", self.list)
        r.add_post("/api/cpcs/{cpc}/backups", self.backup)
        r.add_get("/api/cpcs/{cpc}/backups/{id}", self.get)
        r.add_delete("/api/cpcs/{cpc}/backups/{id}", self.delete)
        r.add_post("/api/cpcs/{cpc}/restore", self.restore)

    def _cpc(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")

    def make(self, user: str) -> tuple[str, dict]:
        cfg = self.se.config.data
        blob, manifest = make("se", cfg, self.se.data_dir, {
            "by": user, "console_name": cfg.get("console_name", ""), "cpc": self.se.cpc.get("name", ""),
            "machine": self.se.cpc.get("type", "")})
        bid = self.store.save(blob, manifest)
        self.se.console.log_event(user, f"Backed up the critical data of CPC {self.se.cpc.get('name')} ({bid})")
        return bid, manifest

    async def list(self, request):
        self.se.console.require(request, "backup_critical")
        self._cpc(request)
        return web.json_response({"backups": self.store.list(), "cpc": self.se.cpc.get("name", ""),
                                  "operating": any(i.running for i in self.se.images.values())})

    async def backup(self, request):
        user, _ = self.se.console.require(request, "backup_critical")
        self._cpc(request)
        bid, manifest = self.make(user)
        return web.json_response({"id": bid, "created": manifest["created"], "files": len(manifest["files"])})

    async def get(self, request):
        self.se.console.require(request, "backup_critical")
        self._cpc(request)
        return download(request, self.store, request.match_info["id"], self.se.cpc.get("name", "SE"))

    async def delete(self, request):
        user, _ = self.se.console.require(request, "backup_critical")
        self._cpc(request)
        if not self.store.delete(request.match_info["id"]):
            return _error(404, "There is no such backup")
        self.se.console.log_event(user, f"Deleted backup {request.match_info['id']}")
        return web.json_response({"ok": True})

    async def restore(self, request):
        user, _ = self.se.console.require(request, "restore_critical")
        self._cpc(request)
        bid = request.query.get("id", "")
        try:
            if bid:
                p = self.store.path(bid)
                if not p:
                    return _error(404, "There is no such backup")
                with open(p, "rb") as f:
                    blob = f.read()
            else:
                blob = await read_body(request)
            manifest, config, files = read(blob, "se")
        except ValueError as e:
            return _error(400, str(e))
        name = self.se.cpc.get("name")
        if (config.get("cpc") or {}).get("name") != name:
            return _error(409, f"This is a backup of CPC {(config.get('cpc') or {}).get('name', '?')}, not of {name}")
        if any(i.running for i in self.se.images.values()) or self.se.reset.busy:
            return _error(409, "Deactivate the CPC before restoring its critical data")
        token = self.se.config.data.get("api_token")
        keep = {k: self.se.config.data[k] for k in RUNTIME_KEYS if k in self.se.config.data}
        self.se.config.data.clear()
        self.se.config.data.update(config)
        self.se.config.data.update(keep)
        if token:
            self.se.config.data["api_token"] = token
        self.se.config.save()
        put_files(self.se.data_dir, files)
        self.se.reload_images()
        await self.se.storage.reload()      # the restored storage systems and tape libraries
        self.se.tape.reload()
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(manifest.get("created", 0)))
        text = f"Restored the critical data of CPC {name} from the backup of {when}"
        self.se.console.log_event(user, text)
        await self.se._emit({"type": "inventory"})
        await self.se._emit({"type": "schedule"})
        return web.json_response({"ok": True, "text": text})


class ConsoleBackup:
    """Backup Critical Console Data of the HMC."""

    def __init__(self, hmc):
        self.hmc = hmc
        folder = os.path.join(os.path.dirname(os.path.abspath(hmc.config.path)), "hmc_backups")
        self.store = Store(folder, "hmc")

    def routes(self, r):
        r.add_get("/api/console/backups", self.list)
        r.add_post("/api/console/backups", self.backup)
        r.add_get("/api/console/backups/{id}", self.get)
        r.add_delete("/api/console/backups/{id}", self.delete)

    async def list(self, request):
        self.hmc.console.require(request, "backup_console")
        return web.json_response({"backups": self.store.list()})

    async def backup(self, request):
        user, _ = self.hmc.console.require(request, "backup_console")
        cfg = self.hmc.config.data
        blob, manifest = make("hmc", cfg, None, {"by": user, "console_name": cfg.get("console_name", "")})
        bid = self.store.save(blob, manifest)
        self.hmc.console.log_event(user, f"Backed up the critical console data ({bid})")
        return web.json_response({"id": bid, "created": manifest["created"]})

    async def get(self, request):
        self.hmc.console.require(request, "backup_console")
        return download(request, self.store, request.match_info["id"], self.hmc.config.data.get("console_name", "HMC"))

    async def delete(self, request):
        user, _ = self.hmc.console.require(request, "backup_console")
        if not self.store.delete(request.match_info["id"]):
            return _error(404, "There is no such backup")
        self.hmc.console.log_event(user, f"Deleted backup {request.match_info['id']}")
        return web.json_response({"ok": True})
