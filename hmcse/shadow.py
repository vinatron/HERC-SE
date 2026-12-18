"""DASD shadow files: a Hercules extension, with no task in the operations
guides.

Hercules can stack shadow files on a compressed DASD volume (CCKD or CFBA):
once a shadow file is added, the volume below it is only read, and every
write goes to the newest shadow file.  That makes a checkpoint: before a
risky change, add a shadow file; afterwards either back the change out
(remove the newest shadow file without merging it) or commit it (merge the
newest shadow file into the one below, and in the end into the volume).

The SE names the shadow files of each compressed DASD volume an image uses
when it activates the image (Hercules' sf= option): they are kept in the SE's
data directory, per image and device, as <volume>-<devnum>_<n>.<ext>, so
they are found again when the image is activated the next time.  Shared
devices (on the shared I/O controller or the HMC's Shared DASD Server) and
volumes that are not compressed get none.

Hercules commands: sf+ (add), sf- nomerge / merge (back out / commit),
sfc (compress), sfk (check) and sfd (display).
"""

import glob
import os
import re

from aiohttp import web

from .media import profile_devices

DASD = {"3390", "3380", "3375", "3350", "3340", "3330", "2311", "2314", "9345",
        "3370", "9332", "9335", "9336", "0671", "3310"}
CCKD_MAGIC = re.compile(rb"^(CKD|FBA)_C(370|064)$")
OPS = ("checkpoint", "backout", "commit", "compress", "check")


def _err(status, text):
    return web.json_response({"error": text}, status=status)


def compressed(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return bool(CCKD_MAGIC.match(f.read(8)))
    except OSError:
        return False


def parse_sfd(lines: list[str]) -> list[dict]:
    """sfd output -> [{n, size, mode}] for the volume (0) and each shadow file."""
    out = []
    for line in lines:
        m = re.search(r"HHC003(39|41)I \S+ \[(\d+)\]\s+\d+\s+(\d+)\s+\d+%\s+\d+\s*(rd|rw|ro)?", line)
        if m:
            out.append({"n": int(m.group(2)), "size": int(m.group(3)), "mode": m.group(4) or ""})
    return out


class ShadowFiles:
    def __init__(self, se):
        self.se = se

    def folder(self, image: str) -> str:
        return os.path.join(self.se.data_dir, "shadows", image)

    def pattern(self, image: str, devnum: str, path: str) -> str:
        stem, ext = os.path.splitext(os.path.basename(path))
        return os.path.join(self.folder(image), f"{stem}-{devnum.upper()}_*{ext or '.dsk'}")

    def files(self, image: str, devnum: str, path: str) -> list[str]:
        """The shadow files on disk, oldest first."""
        pat = self.pattern(image, devnum, path)
        num = lambda f: int(re.search(r"_(\d+)[^_]*$", f).group(1)) if re.search(r"_(\d+)[^_]*$", f) else 0
        return sorted(glob.glob(glob.escape(pat).replace(glob.escape("*"), "[0-9]*")), key=num)

    # ------------------------------------------------- at image activation
    def eligible(self, d: dict) -> str:
        """Why a device cannot have shadow files ("" if it can)."""
        if d["type"].upper() not in DASD:
            return "not a DASD device"
        if not d["file"]:
            if d.get("shared"):
                where = (d.get("options") or "").split(":")[1:2]
                hmc = any(where and str(c.get("port")) == where[0] for c in self.se.hmc_shared.cfg.values())
                return "shared through the HMC's Shared DASD Server" if hmc else "shared through the shared I/O controller"
            return "no volume file"
        if re.match(r"^127\.0\.0\.1:\d+:[0-9A-Fa-f]{1,4}$", d["file"]):
            return "a volume of a storage system (the storage system keeps its files)"
        if any(a.lower().startswith("sf=") for a in d["args"]):
            return "its device statement names its own shadow files"
        if not compressed(d["file"]):
            return "the volume is not compressed (CCKD or CFBA); shadow files need a compressed volume"
        return ""

    def add_sf(self, image: str, lines: list[str]) -> list[str]:
        """Device statements with sf= added for each compressed DASD volume
        of a single device number."""
        out = []
        for line in lines:
            devs = profile_devices([line])
            if len(devs) == 1 and not self.eligible(devs[0]):
                os.makedirs(self.folder(image), exist_ok=True)
                line = f"{line} sf={self.pattern(image, devs[0]['devnum'], devs[0]['file'])}"
            out.append(line)
        return out

    # ------------------------------------------------------------- routes
    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/images/{image}/shadow", self.get)
        r.add_post("/api/cpcs/{cpc}/images/{image}/shadow/{devnum}/{op}", self.op)

    def _devices(self, img) -> list[dict]:
        files = self.se.device_files(img.name) if img.running else {}
        out = []
        for d in self.se.image_devices(img.name):
            if d["type"].upper() not in DASD:
                continue
            path = files.get(d["devnum"]) or d["file"]
            why = self.eligible(dict(d, file=path))
            if img.running and d["devnum"] in img.mounted:
                why = why or "mounted with Mount Media since activation"
            out.append({"devnum": d["devnum"], "type": d["type"], "file": path, "shared": d.get("shared", False),
                        "eligible": not why, "reason": why,
                        "shadows": [{"n": i + 1, "file": os.path.basename(f), "size": os.path.getsize(f)}
                                    for i, f in enumerate(self.files(img.name, d["devnum"], path))] if path else []})
        return out

    async def get(self, request):
        self.se.console.require(request, "shadow_files")
        img = self.se.image(request)
        devs = self._devices(img)
        if img.running and img.state != "activating":
            for d in devs:
                if d["eligible"] and d["shadows"]:
                    try:
                        levels = {x["n"]: x for x in parse_sfd(await img.query(f"sfd {d['devnum']}", quiet=0.2, limit=2))}
                    except RuntimeError:
                        levels = {}
                    for s in d["shadows"]:
                        s["mode"] = levels.get(s["n"], {}).get("mode", "")
        return web.json_response({"image": img.name, "active": img.running, "devices": devs})

    async def op(self, request):
        user, _ = self.se.console.require(request, "shadow_files")
        img = self.se.image(request)
        devnum, op = request.match_info["devnum"].upper(), request.match_info["op"]
        if op not in OPS:
            return _err(404, f"Unknown shadow file operation {op}")
        dev = next((d for d in self._devices(img) if d["devnum"] == devnum), None)
        if not dev:
            return _err(404, f"Image {img.name} has no DASD device {devnum}")
        if not dev["eligible"]:
            return _err(400, f"Device {devnum} cannot have shadow files: {dev['reason']}")
        n = len(dev["shadows"])
        if op in ("backout", "commit") and not n:
            return _err(400, f"Device {devnum} has no shadow file")
        where = f"device {devnum} of image {img.name}"
        if not img.running:
            # With the image not active, only a back-out can be done: the
            # newest shadow file is deleted, as sf- nomerge would.
            if op != "backout":
                return _err(409, f"Image {img.name} is not active: activate it to {op} shadow files")
            newest = self.files(img.name, devnum, dev["file"])[-1]
            os.remove(newest)
            self.se.console.log_event(user, f"Backed out shadow file {os.path.basename(newest)} of {where}")
            return web.json_response({"ok": True, "text": f"Shadow file {n} of device {devnum} was deleted.", "output": []})
        cmd = {"checkpoint": f"sf+ {devnum}", "backout": f"sf- {devnum} nomerge", "commit": f"sf- {devnum} merge",
               "compress": f"sfc {devnum}", "check": f"sfk {devnum} 2"}[op]
        out = await img.query(cmd, quiet=0.5, limit=60 if op in ("commit", "compress", "check") else 10)
        errors = [l for l in out if re.search(r"HHC\d{5}E", l)]
        text = {"checkpoint": f"Shadow file {n + 1} was added: device {devnum} keeps every change from now on in it.",
                "backout": f"Shadow file {n} was removed without merging: the changes since checkpoint {n} are backed out.",
                "commit": f"Shadow file {n} was merged into {'shadow file ' + str(n - 1) if n > 1 else 'the volume'}.",
                "compress": f"Device {devnum}'s active file was compressed.",
                "check": f"Device {devnum}'s active shadow file was checked."}[op]
        verb = {"checkpoint": "Added a shadow file to", "backout": "Backed out the newest shadow file of",
                "commit": "Committed the newest shadow file of", "compress": "Compressed", "check": "Checked"}[op]
        self.se.console.log_event(user, f"{verb} {where}" + (" (failed)" if errors else ""))
        return web.json_response({"ok": not errors, "text": errors[0].split(" ", 2)[-1] if errors else text, "output": out},
                                 status=400 if errors else 200)
