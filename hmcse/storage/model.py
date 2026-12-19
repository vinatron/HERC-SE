"""The DS8884 storage image: its physical and logical configuration.

Physical (fixed when the console is set up, as delivered by IBM):
  array sites S1-S8 of eight 1.2 TB drives on device adapter pairs 0 and 2;
  sixteen host adapter ports I0000-I0133.
Logical (configured with the DS GUI or the DSCLI):
  arrays (A0..) on array sites, ranks (R0..) on arrays, extent pools
  (P0..: even rank group 0 / server 0, odd 1), LCUs (CKD) and LSSs (FB) in
  address groups 0-F, CKD base and alias volumes, FB volumes, volume groups
  (V0..; V10 is FICON/ESCON All), host connections, users.

Each extent pool is a directory on the storage server: its volumes are DASD
image files there (compressed CCKD for CKD volumes, CFBA for FB volumes;
<volume ID>.cckd / .cfba).  A pool's directory is <data>/pools/P<n> unless
another, existing directory is given when it is created (a disk mounted on
the storage server, for example).

The ranks give the extent pools their capacity, as on the real system: a
volume takes extents of its pool (CKD: 1113 cylinders; FB: 1 GiB), so it can
only be created when the pool has the extents.  The files themselves only
hold the tracks written.

Every change goes through Storage methods, which check it as the DS8000 does
and raise DSError with a DSCLI-style message; the DSCLI (dscli.py) and the
DS GUI (through the DSCLI) both use them.
"""

import hashlib
import math
import os
import re
import secrets
import shutil
import subprocess
import time

from ..common import check_password, hash_password
from ..media import utility

MTM = "2834-984"            # DS8884, 4-year warranty machine type, base frame model 984
DS_MODEL = "984"
CKD_EXTENT_CYL = 1113
CKD_CYL_BYTES = 15 * 56664          # 3390 cylinder
CKD_EXTENT_BYTES = CKD_EXTENT_CYL * CKD_CYL_BYTES
FB_EXTENT_BYTES = 1 << 30
GIB = 1 << 30
MAX_CYL = 65520             # Hercules CKD images: 65520 cylinders (3390-9 x 6, a "mod 54")
DKCAP = 1200                # drive capacity, 10^9 B
DRIVE_RPM = 10000
RAID_TYPES = {"5": ("5(6+P+S)", "5(7+P)", 6, 7), "6": ("6(5+P+Q+S)", "6(6+P+Q)", 5, 6),
              "10": ("10(3x2+2S)", "10(4x2)", 3, 4)}
LCU_TYPES = ("3990-3", "3990-tpf", "3990-6", "bs2000")
# The storage system models a console can be (storage.sh --model).  One back
# end; each model has its own machine type, control unit type, rules and
# console look (gui: the web/ directory of its interface).
MODELS = {
    "ds8884": {
        "label": "DS8884", "product": "IBM DS8884", "mtm": "2834-984", "machine": "2107", "model": "984",
        "cu": "2107", "iocp_cus": ("2107",), "fb_cus": (), "serial": "75", "wwnn": "5005076303FF",
        "lcu_types": LCU_TYPES, "max_lcu": 0xFE, "ckd_types": ("3390", "3390-A", "3380"), "max_cyl": 65520, "cyl3380": (2226, 3339),
        "fb": True, "fb_max_blocks": None, "copy": True, "raid": ("5", "6", "10"), "dkcap": 1200, "rpm": 10000,
        "profiles": "ds", "gui": "ds", "era": "IBM Z (2016)", "nvs": "8.0 GB", "cache": "120.5 GB"},
    "ess2105": {
        "label": "ESS 2105-F20", "product": "IBM Enterprise Storage Server", "mtm": "2105-F20", "machine": "2105",
        "model": "F20", "cu": "2105", "iocp_cus": ("2105",), "fb_cus": (), "serial": "FC", "wwnn": "5005076300C0",
        "lcu_types": ("3990-3", "3990-tpf", "3990-6"), "max_lcu": 0x0F, "ckd_types": ("3390", "3380"),
        "max_cyl": 10017, "cyl3380": (2226, 3339), "fb": True, "fb_max_blocks": None, "copy": True, "raid": ("5",), "dkcap": 36.4,
        "rpm": 10000, "profiles": "ess", "gui": "ess", "era": "S/390 (2000)", "nvs": "384 MB", "cache": "16.0 GB"},
    "ramac2": {
        "label": "RAMAC 2 Array", "product": "IBM RAMAC 2 Array Subsystem", "mtm": "9394", "machine": "9394",
        "model": "", "cu": None, "iocp_cus": ("3990",), "fb_cus": ("6310",), "serial": "02", "wwnn": "",
        "lcu_types": ("3990-3", "3990-6"), "max_lcu": 0x0F, "ckd_types": ("3390", "3380"), "max_cyl": 3339,
        "cyl3380": (885, 1770, 2655),           # 3380 models J, E and K
        # 9336 model 20: 1,672,881 blocks of 512 bytes
        "fb": True, "fb_max_blocks": 1672881, "copy": False, "raid": ("5",), "dkcap": 4.5, "rpm": 5400,
        "profiles": "ramac", "gui": "ramac", "era": "S/370, S/390 (1995)", "nvs": "8 MB", "cache": "1.0 GB"},
}
# host profiles that are mainframe channels (all CKD volumes, no WWPN)
MAINFRAME = ("FICON", "ESCON", "S370")
VOLGRP_TYPES = {"scsimask": "SCSI Mask", "scsimap256": "SCSI Map 256", "os400mask": "OS400 Mask",
                "os400map": "OS400 Map 256"}
FICON_ALL = "V10"
# mkhostconnect -profile names, and the host types (-hosttype) that choose them
PROFILES = {
    "IBM pSeries - AIX": "pSeries",
    "IBM pSeries - pLinux": "pLinux",
    "IBM zSeries - zLinux": "zLinux",
    "Intel - Linux RHEL": "LinuxRHEL",
    "Intel - Linux SUSE": "LinuxSuse",
    "Intel - Windows 2012": "Win2012",
    "VMWare - VMWare": "VMWare",
    "IBM System z - FICON": "FICON",
    "HERC-SE Remote Mirror": "PPRC",          # another storage console mirroring volumes to this one
    "IBM S/390 - ESCON": "ESCON",             # ESS 2105
    "IBM S/370 - Channel": "S370",            # RAMAC 2 (block multiplexer channels)
}
# the profiles each model offers
MODEL_PROFILES = {
    "ds": [p for p, t in PROFILES.items() if t not in ("ESCON", "S370")],
    "ess": ["IBM S/390 - ESCON", "IBM System z - FICON", "IBM pSeries - AIX", "IBM zSeries - zLinux",
            "Intel - Linux RHEL", "Intel - Windows 2012", "HERC-SE Remote Mirror"],
    "ramac": ["IBM S/370 - Channel"],
}
HOSTTYPES = {v.lower(): k for k, v in PROFILES.items()}
GROUPS = ("admin", "op_storage", "op_volume", "op_copy_services", "service", "monitor", "secadmin", "no_access")
GROUP_NAMES = {"admin": "Administrator", "op_storage": "Physical operator", "op_volume": "Logical operator",
               "op_copy_services": "Copy services operator", "service": "Service", "monitor": "Monitor",
               "secadmin": "Security administrator", "no_access": "No access"}
IOPORTS = [f"I0{e}{c}{p}" for e, c in (("0", "0"), ("0", "3"), ("1", "0"), ("1", "3")) for p in "0123"]
TOPOLOGIES = {"ficon": "FICON", "scsifcp": "SCSI-FCP", "fcal": "FC-AL"}
VOLID_RE = re.compile(r"^[0-9A-Fa-f]{4}$")
NAME_RE = re.compile(r"^[\x21-\x7e][\x20-\x7e]{0,15}$")
WWPN_RE = re.compile(r"^[0-9A-Fa-f]{16}$")
USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.@-]{0,15}$")


class DSError(Exception):
    """A DSCLI error: code (CMUNnnnnnE) and text."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code
        self.text = text


def _h(text: str, n: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:n].upper()


def volid(v: str, what: str = "volume ID") -> str:
    v = str(v).strip().upper()
    if not VOLID_RE.match(v):
        raise DSError("CMUN00012E", f"Invalid {what} {v}: give four hexadecimal digits LLVV.")
    if v[:2] == "FF":
        raise DSError("CMUN00012E", f"Invalid {what} {v}: LSS FF is reserved.")
    return v


def id_list(args, prefix: str = "", what: str = "ID", width: int = 4) -> list:
    """IDs from command arguments: single IDs, ranges (0100-010F, A0-A3)
    and blank- or comma-separated lists.  Volume IDs (no prefix) are four
    hexadecimal digits; others (P1, V2, R3) a prefix and a decimal number."""
    out = []
    for arg in args:
        for part in str(arg).replace(",", " ").split():
            part = part.upper().split("/")[-1]          # IBM.2107-75XXXXX/P1
            if "-" in part:
                a, b = part.split("-", 1)
            else:
                a = b = part
            if prefix:
                m1, m2 = re.match(rf"^{prefix}(\d+)$", a), re.match(rf"^{prefix}?(\d+)$", b)
                if not m1 or not m2 or int(m2.group(1)) < int(m1.group(1)):
                    raise DSError("CMUN00012E", f"Invalid {what} {part}.")
                out += [f"{prefix}{i}" for i in range(int(m1.group(1)), int(m2.group(1)) + 1)]
            else:
                if not re.match(rf"^[0-9A-F]{{{width}}}$", a) or not re.match(rf"^[0-9A-F]{{{width}}}$", b):
                    raise DSError("CMUN00012E", f"Invalid {what} {part}: give {width} hexadecimal digits.")
                lo, hi = int(a, 16), int(b, 16)
                if hi < lo or hi - lo > 0xFFFF:
                    raise DSError("CMUN00012E", f"Invalid {what} range {part}.")
                out += [f"{i:0{width}X}" for i in range(lo, hi + 1)]
    return out


class Storage:
    """The storage image, kept in the console's configuration ("ds")."""

    def __init__(self, config, data_dir: str, model: str | None = None):
        self.config = config
        self.data_dir = data_dir
        self.listeners = []         # fn(kind, ident) after volumes, LSSs and pools change
        self.copy = None            # the copy services (flash.FlashCopy), when the device servers run
        self.pprc = None            # remote mirror and copy (pprc.RemoteMirror)
        self.gmir = None            # Global Mirror (gmir.GlobalMirror)
        d = config.data.setdefault("ds", {})
        model = (model or "").lower() or None
        if model and model not in MODELS:
            raise DSError("CMUN00013E", f"There is no storage system model {model}: {', '.join(MODELS)}.")
        if d.get("serial") and model and d.get("product", "ds8884") != model:
            if d["arrays"] or d["lcus"] or d["volumes"] or d["lss_fb"]:
                raise DSError("CMUN00014E", f"This storage system ({MODELS[d.get('product', 'ds8884')]['label']}) "
                                            "has a configuration; its model cannot be changed.")
            users = d.get("users")
            d.clear()
            self._factory(d, model)
            if users:
                d["users"] = users
                self.config.save()
        if not d.get("serial"):
            self._factory(d, model or "ds8884")

    # ------------------------------------------------------------ factory

    def _factory(self, d: dict, model: str = "ds8884"):
        m = MODELS[model]
        serial = m["serial"] + "".join(secrets.choice("0123456789ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(5))
        name = {"ds8884": f"DS8884-{serial[2:]}", "ess2105": f"ESS-{serial[2:]}", "ramac2": f"RAMAC-{serial[2:]}"}[model]
        d.update({
            "product": model,
            "serial": serial, "name": name, "desc": "", "signature": "-".join(
                _h(serial + str(i), 4) for i in range(4)),
            "wwnn": (m["wwnn"] + _h(serial, 4)) if m["wwnn"] else "", "installed": time.time(),
            "arraysites": {f"S{i}": {"da": "0" if i <= 4 else "2", "spare": i in (1, 2, 5, 6)} for i in range(1, 9)},
            "arrays": {}, "ranks": {}, "pools": {}, "lcus": {}, "lss_fb": {}, "volumes": {},
            "volgrps": {FICON_ALL: {"name": "FICON/ESCON All", "type": "ficonall", "vols": []}},
            "hosts": {}, "ioports": {p: {"topo": "FICON" if p[2] == "0" else "SCSI-FCP", "state": "Online"}
                                     for p in IOPORTS},
            "users": {"admin": {"password": hash_password("admin"), "groups": ["admin"], "state": "active",
                                "must_change": True, "failed": 0}},
            "policy": {"min_length": 8, "max_failures": 15, "expire_days": 365},
            "licensed": {"ds8884": ["Operating environment", "Base function", "z-synergy services", "Copy services"],
                         "ess2105": ["ESS base function", "Parallel Access Volumes", "FlashCopy",
                                     "Peer-to-Peer Remote Copy (PPRC)", "PPRC Extended Distance"],
                         "ramac2": ["RAMAC 2 Array base function", "9336 FBA attachment (6310)"]}[model],
            "events": [], "setup_done": False, "login_message": "",
        })
        self.config.save()

    @property
    def d(self) -> dict:
        return self.config.data["ds"]

    @property
    def model(self) -> str:
        return self.d.get("product", "ds8884")

    @property
    def m(self) -> dict:
        return MODELS[self.model]

    @property
    def image_id(self) -> str:
        return f"IBM.{self.m['machine']}-{self.d['serial']}"

    def profiles(self) -> list:
        return MODEL_PROFILES[self.m["profiles"]]

    def cu_option(self, v: dict) -> str:
        """The Hercules control unit (cu=) of a volume's device statement."""
        if v["kind"] != "ckd":
            return ""
        cu = self.m["cu"] or self.d["lcus"].get(v["id"][:2], {}).get("type", "3990-6")
        return cu if cu in ("2107", "2105", "3990-3", "3990-6") else "3990-6"

    def need_copy(self, cmd: str):
        if not self.m["copy"]:
            raise DSError("CMUN00015E", f"{cmd}: the {self.m['label']} has no copy services.")

    def save(self):
        self.config.save()

    def notify(self, kind: str, ident: str):
        for fn in list(self.listeners):
            try:
                fn(kind, ident)
            except Exception:       # noqa: BLE001 - a listener must not undo a change
                pass

    def event(self, severity: str, text: str, user: str = ""):
        ev = self.d.setdefault("events", [])
        ev.append({"time": time.time(), "severity": severity, "text": text, "user": user,
                   "id": f"{len(ev) + 1:08d}"})
        del ev[:-500]

    # ---------------------------------------------------------- physical

    def wwpn(self, port: str) -> str:
        return "500507630" + {"0": "0", "1": "4"}[port[2]] + port[3:5] + _h(self.d["serial"] + port, 4)

    def arraysite_rows(self) -> list:
        arrays = {a["site"]: k for k, a in self.d["arrays"].items()}
        return [{"id": s, "da": v["da"], "dkcap": self.m["dkcap"], "rpm": self.m["rpm"], "array": arrays.get(s),
                 "state": "Assigned" if s in arrays else "Unassigned", "spare": v["spare"]}
                for s, v in sorted(self.d["arraysites"].items(), key=lambda x: int(x[0][1:]))]

    def raid_label(self, a: dict) -> str:
        spare = self.d["arraysites"][a["site"]]["spare"]
        return RAID_TYPES[a["raidtype"]][0 if spare else 1]

    def data_drives(self, a: dict) -> int:
        spare = self.d["arraysites"][a["site"]]["spare"]
        return RAID_TYPES[a["raidtype"]][2 if spare else 3]

    def rank_extents(self, rank: dict) -> int:
        a = self.d["arrays"][rank["array"]]
        usable = self.data_drives(a) * self.m["dkcap"] * 10 ** 9 * 0.985
        return int(usable // (CKD_EXTENT_BYTES if rank["stgtype"] == "ckd" else FB_EXTENT_BYTES))

    def mkarray(self, raidtype: str, sites: list) -> list:
        raidtype = str(raidtype or "5").strip()
        if raidtype not in RAID_TYPES or raidtype not in self.m["raid"]:
            raise DSError("CMUN00013E", f"mkarray: RAID type {raidtype} is not supported: give "
                                        f"{' or '.join(self.m['raid'])}.")
        msgs = []
        for s in sites:
            s = s.upper()
            if s not in self.d["arraysites"]:
                raise DSError("CMUN03024E", f"mkarray: Array site {s} does not exist.")
            if any(a["site"] == s for a in self.d["arrays"].values()):
                raise DSError("CMUN03025E", f"mkarray: Array site {s} is already assigned to an array.")
            aid = self._next("A", self.d["arrays"], start=0)
            self.d["arrays"][aid] = {"site": s, "raidtype": raidtype}
            msgs.append(f"CMUC00004I mkarray: Array {aid} successfully created.")
        self.save()
        return msgs

    def rmarray(self, ids: list) -> list:
        msgs = []
        for a in ids:
            if a not in self.d["arrays"]:
                raise DSError("CMUN03026E", f"rmarray: Array {a} does not exist.")
            if any(r["array"] == a for r in self.d["ranks"].values()):
                raise DSError("CMUN03027E", f"rmarray: Array {a} is assigned to a rank; remove the rank first.")
            del self.d["arrays"][a]
            msgs.append(f"CMUC00005I rmarray: Array {a} successfully deleted.")
        self.save()
        return msgs

    def mkrank(self, array: str, stgtype: str, extpool: str | None = None) -> list:
        array = array.upper()
        stgtype = (stgtype or "").lower()
        if stgtype not in ("fb", "ckd"):
            raise DSError("CMUN00013E", "mkrank: give -stgtype fb or ckd.")
        if array not in self.d["arrays"]:
            raise DSError("CMUN03026E", f"mkrank: Array {array} does not exist.")
        if any(r["array"] == array for r in self.d["ranks"].values()):
            raise DSError("CMUN03028E", f"mkrank: Array {array} is already assigned to a rank.")
        if extpool:
            self._pool(extpool, stgtype, "mkrank")
        rid = self._next("R", self.d["ranks"], start=0)
        self.d["ranks"][rid] = {"array": array, "stgtype": stgtype, "pool": extpool.upper() if extpool else None}
        self.save()
        return [f"CMUC00007I mkrank: Rank {rid} successfully created."]

    def chrank(self, ids: list, extpool: str | None, unassign: bool) -> list:
        msgs = []
        for r in ids:
            rank = self.d["ranks"].get(r)
            if not rank:
                raise DSError("CMUN03029E", f"chrank: Rank {r} does not exist.")
            if unassign:
                if rank["pool"] and self.pool_used(rank["pool"]) > self.pool_extents(rank["pool"]) - self.rank_extents(rank):
                    raise DSError("CMUN03030E", f"chrank: Rank {r} holds extents of volumes in {rank['pool']}; "
                                                "delete volumes first.")
                rank["pool"] = None
            elif extpool:
                self._pool(extpool, rank["stgtype"], "chrank")
                if rank["pool"] and rank["pool"] != extpool.upper():
                    raise DSError("CMUN03031E", f"chrank: Rank {r} is assigned to {rank['pool']}; unassign it first.")
                rank["pool"] = extpool.upper()
            msgs.append(f"CMUC00008I chrank: Rank {r} successfully modified.")
        self.save()
        return msgs

    def rmrank(self, ids: list) -> list:
        msgs = []
        for r in ids:
            rank = self.d["ranks"].get(r)
            if not rank:
                raise DSError("CMUN03029E", f"rmrank: Rank {r} does not exist.")
            if rank["pool"]:
                raise DSError("CMUN03032E", f"rmrank: Rank {r} is assigned to extent pool {rank['pool']}; "
                                            "unassign it first.")
            del self.d["ranks"][r]
            msgs.append(f"CMUC00009I rmrank: Rank {r} successfully deleted.")
        self.save()
        return msgs

    # ------------------------------------------------------------- pools

    def pool_dir(self, pid: str) -> str:
        p = self.d["pools"][pid]
        return p.get("path") or os.path.join(self.data_dir, "pools", pid)

    def pool_extents(self, pid: str) -> int:
        return sum(self.rank_extents(r) for r in self.d["ranks"].values() if r["pool"] == pid)

    def pool_used(self, pid: str) -> int:
        return sum(self.vol_extents(v) for v in self.d["volumes"].values() if v.get("pool") == pid)

    def pool_ranks(self, pid: str) -> list:
        return sorted((k for k, r in self.d["ranks"].items() if r["pool"] == pid), key=lambda k: int(k[1:]))

    def pool_row(self, pid: str) -> dict:
        p = self.d["pools"][pid]
        ext, used = self.pool_extents(pid), self.pool_used(pid)
        size = CKD_EXTENT_BYTES if p["stgtype"] == "ckd" else FB_EXTENT_BYTES
        pct = int(round(100 * used / ext)) if ext else 0
        path = self.pool_dir(pid)
        try:
            fs = shutil.disk_usage(path)
            fs_free, fs_total = fs.free, fs.total
        except OSError:
            fs_free = fs_total = 0
        files = 0
        for v in self.d["volumes"].values():
            if v.get("pool") == pid:
                try:
                    files += os.path.getsize(self.vol_file(v))
                except OSError:
                    pass
        return {"id": pid, "name": p["name"], "stgtype": p["stgtype"], "rankgrp": p["rankgrp"],
                "extents": ext, "used": used, "avail": ext - used, "pct": pct,
                "capgib": ext * size / GIB, "availgib": (ext - used) * size / GIB,
                "status": "exceeded" if pct >= 100 - p.get("threshold", 15) else "below",
                "threshold": p.get("threshold", 15), "numvols": sum(1 for v in self.d["volumes"].values()
                                                                    if v.get("pool") == pid),
                "numranks": len(self.pool_ranks(pid)), "ranks": self.pool_ranks(pid), "path": path,
                "custom_path": bool(p.get("path")), "fs_free": fs_free, "fs_total": fs_total, "file_bytes": files}

    def _pool(self, pid: str, stgtype: str | None, cmd: str) -> dict:
        pid = str(pid).upper().split("/")[-1]
        p = self.d["pools"].get(pid)
        if not p:
            raise DSError("CMUN02005E", f"{cmd}: Extent pool {pid} does not exist.")
        if stgtype and p["stgtype"] != stgtype:
            raise DSError("CMUN02006E", f"{cmd}: Extent pool {pid} is a {p['stgtype'].upper()} extent pool, "
                                        f"not {stgtype.upper()}.")
        return p

    def mkextpool(self, name: str, rankgrp, stgtype: str, path: str = "", pid: str = "") -> list:
        stgtype = (stgtype or "").lower()
        if stgtype not in ("fb", "ckd"):
            raise DSError("CMUN00013E", "mkextpool: give -stgtype fb or ckd.")
        if str(rankgrp) not in ("0", "1"):
            raise DSError("CMUN00013E", "mkextpool: give -rankgrp 0 or 1.")
        if not name or not NAME_RE.match(name):
            raise DSError("CMUN00012E", "mkextpool: an extent pool name is 1-16 printable characters.")
        if any(p["name"] == name for p in self.d["pools"].values()):
            raise DSError("CMUN02007E", f"mkextpool: There is already an extent pool named {name}.")
        rg = int(rankgrp)
        if pid:
            pid = pid.upper()
            if not re.match(r"^P\d{1,3}$", pid) or int(pid[1:]) % 2 != rg:
                raise DSError("CMUN00012E", f"mkextpool: {pid}: rank group {rg} pools have "
                                            f"{'even' if rg == 0 else 'odd'} numbers.")
            if pid in self.d["pools"]:
                raise DSError("CMUN02007E", f"mkextpool: Extent pool {pid} already exists.")
        else:
            n = rg
            while f"P{n}" in self.d["pools"]:
                n += 2
            pid = f"P{n}"
        if path:
            path = os.path.abspath(os.path.expanduser(path))
            if not os.path.isdir(path):
                raise DSError("CMUN02008E", f"mkextpool: The directory {path} does not exist on the storage server.")
            if not os.access(path, os.W_OK):
                raise DSError("CMUN02008E", f"mkextpool: The storage server cannot write in {path}.")
            if any(self.pool_dir(k) == path for k in self.d["pools"]):
                raise DSError("CMUN02008E", f"mkextpool: {path} is already the directory of another extent pool.")
        self.d["pools"][pid] = {"name": name, "stgtype": stgtype, "rankgrp": rg, "threshold": 15, "path": path}
        os.makedirs(self.pool_dir(pid), exist_ok=True)
        self.save()
        self.notify("pool", pid)
        return [f"CMUC00000I mkextpool: Extent pool {pid} successfully created."]

    def chextpool(self, pid: str, name: str | None, threshold) -> list:
        p = self._pool(pid, None, "chextpool")
        pid = pid.upper().split("/")[-1]
        if name:
            if not NAME_RE.match(name):
                raise DSError("CMUN00012E", "chextpool: an extent pool name is 1-16 printable characters.")
            p["name"] = name
        if threshold is not None:
            try:
                t = int(threshold)
                assert 0 <= t <= 100
            except (ValueError, AssertionError):
                raise DSError("CMUN00012E", "chextpool: -threshold is 0-100.")
            p["threshold"] = t
        self.save()
        return [f"CMUC00001I chextpool: Extent pool {pid} successfully modified."]

    def rmextpool(self, ids: list) -> list:
        msgs = []
        for pid in ids:
            self._pool(pid, None, "rmextpool")
            if any(v.get("pool") == pid for v in self.d["volumes"].values()):
                raise DSError("CMUN02009E", f"rmextpool: Extent pool {pid} has volumes; delete them first.")
            for r in self.d["ranks"].values():
                if r["pool"] == pid:
                    r["pool"] = None
            path = self.pool_dir(pid)
            custom = bool(self.d["pools"][pid].get("path"))
            del self.d["pools"][pid]
            if not custom:
                try:
                    os.rmdir(path)
                except OSError:
                    pass
            msgs.append(f"CMUC00002I rmextpool: Extent pool {pid} successfully deleted.")
            self.notify("pool", pid)
        self.save()
        return msgs

    def mkpoolpair(self, stgtype: str, name0: str, name1: str, sites: list, raidtype: str = "5",
                   path0: str = "", path1: str = "") -> list:
        """The DS GUI's Create Pool Pair: two extent pools (rank groups 0 and
        1) and the arrays and ranks of the given array sites, alternately."""
        msgs = []
        msgs += self.mkextpool(name0, 0, stgtype, path0)
        p0 = msgs[-1].split()[4]
        msgs += self.mkextpool(name1, 1, stgtype, path1)
        p1 = msgs[-1].split()[4]
        for i, s in enumerate(sites):
            m = self.mkarray(raidtype, [s])
            msgs += m
            msgs += self.mkrank(m[-1].split()[3], stgtype, p0 if i % 2 == 0 else p1)
        return msgs

    # ------------------------------------------------------ LSSs and LCUs

    def addrgrp_type(self, g: str) -> str | None:
        for lss in self.d["lcus"]:
            if lss[0] == g:
                return "ckd"
        for lss in self.d["lss_fb"]:
            if lss[0] == g:
                return "fb"
        return None

    def lss_of(self, vid: str) -> str:
        return vid[:2]

    def mklcu(self, qty, first: str, ss: str, lcutype: str = "3990-6") -> list:
        try:
            qty = int(qty)
            assert 1 <= qty <= 255
        except (ValueError, AssertionError, TypeError):
            raise DSError("CMUN00012E", "mklcu: -qty is a number of LCUs, 1-255.")
        first = str(first).upper()
        if not re.match(r"^[0-9A-F]{2}$", first) or first == "FF":
            raise DSError("CMUN00012E", "mklcu: -id is an LCU number, 00-FE.")
        ss = str(ss).upper()
        if not re.match(r"^[0-9A-F]{1,4}$", ss):
            raise DSError("CMUN00012E", "mklcu: -ss is a subsystem identifier, 4 hexadecimal digits.")
        lcutype = (lcutype or "3990-6").lower()
        if lcutype not in self.m["lcu_types"]:
            raise DSError("CMUN00013E", f"mklcu: -lcutype is {', '.join(self.m['lcu_types'])}.")
        msgs, ids = [], [f"{int(first, 16) + i:02X}" for i in range(qty)]
        used_ss = {l["ss"] for l in self.d["lcus"].values()}
        for i, lcu in enumerate(ids):
            if int(lcu, 16) > self.m["max_lcu"]:
                raise DSError("CMUN00012E", f"mklcu: the {self.m['label']} has LCUs 00-{self.m['max_lcu']:02X}.")
            if lcu in self.d["lcus"]:
                raise DSError("CMUN02101E", f"mklcu: LCU {lcu} already exists.")
            if lcu in self.d["lss_fb"]:
                raise DSError("CMUN02102E", f"mklcu: LSS {lcu} has FB volumes.")
            t = self.addrgrp_type(lcu[0])
            if t == "fb":
                raise DSError("CMUN02103E", f"mklcu: Address group {lcu[0]} holds FB LSSs; CKD LCUs need "
                                            "another address group.")
            sid = f"{int(ss, 16) + i:04X}"
            if sid in used_ss:
                raise DSError("CMUN02104E", f"mklcu: Subsystem identifier {sid} is already used.")
        for i, lcu in enumerate(ids):
            sid = f"{int(ss, 16) + i:04X}"
            self.d["lcus"][lcu] = {"ss": sid, "type": lcutype}
            msgs.append(f"CMUC00017I mklcu: LCU {lcu} successfully created.")
        self.save()
        for lcu in ids:
            self.notify("lss", lcu)
        return msgs

    def chlcu(self, ids: list, ss: str | None, lcutype: str | None) -> list:
        msgs = []
        for lcu in ids:
            l = self.d["lcus"].get(lcu)
            if not l:
                raise DSError("CMUN02105E", f"chlcu: LCU {lcu} does not exist.")
            if ss:
                ss = ss.upper()
                if not re.match(r"^[0-9A-F]{1,4}$", ss):
                    raise DSError("CMUN00012E", "chlcu: -ss is 4 hexadecimal digits.")
                if any(o["ss"] == ss.zfill(4) and k != lcu for k, o in self.d["lcus"].items()):
                    raise DSError("CMUN02104E", f"chlcu: Subsystem identifier {ss} is already used.")
                l["ss"] = ss.zfill(4)
            if lcutype:
                if lcutype.lower() not in self.m["lcu_types"]:
                    raise DSError("CMUN00013E", f"chlcu: -lcutype is {', '.join(self.m['lcu_types'])}.")
                l["type"] = lcutype.lower()
            msgs.append(f"CMUC00018I chlcu: LCU {lcu} successfully modified.")
        self.save()
        return msgs

    def rmlcu(self, ids: list) -> list:
        msgs = []
        for lcu in ids:
            if lcu not in self.d["lcus"]:
                raise DSError("CMUN02105E", f"rmlcu: LCU {lcu} does not exist.")
            if any(v[:2] == lcu for v in self.d["volumes"]):
                raise DSError("CMUN02106E", f"rmlcu: LCU {lcu} has volumes; delete them first.")
        for lcu in ids:
            del self.d["lcus"][lcu]
            msgs.append(f"CMUC00019I rmlcu: LCU {lcu} successfully deleted.")
            self.notify("lss", lcu)
        self.save()
        return msgs

    # ----------------------------------------------------------- volumes

    def vol_file(self, v: dict) -> str:
        base = self.d["volumes"].get(v.get("base") or "", v)
        return os.path.join(self.pool_dir(base["pool"]), f"{v['id']}.{'cckd' if v['kind'] == 'ckd' else 'cfba'}")

    def vol_extents(self, v: dict) -> int:
        """The extents a volume takes from its pool: all of its size for a
        standard volume; for a space-efficient (ESE) one, what its image
        file holds now (thin provisioning), up to its size."""
        if v["kind"] == "alias":
            return 0
        full = math.ceil(v["cyl"] / CKD_EXTENT_CYL) if v["kind"] == "ckd" else math.ceil(v["blocks"] * 512 / FB_EXTENT_BYTES)
        if v.get("sam") == "ese":
            try:
                size = os.path.getsize(self.vol_file(v))
            except OSError:
                size = 0
            return min(full, math.ceil(size / (CKD_EXTENT_BYTES if v["kind"] == "ckd" else FB_EXTENT_BYTES)))
        return full

    def vol_capacity_extents(self, v: dict) -> int:
        """The extents a volume would take fully allocated."""
        if v["kind"] == "alias":
            return 0
        return math.ceil(v["cyl"] / CKD_EXTENT_CYL) if v["kind"] == "ckd" else math.ceil(v["blocks"] * 512 / FB_EXTENT_BYTES)

    def vol_row(self, v: dict) -> dict:
        r = dict(v)
        if v["kind"] == "ckd":
            r["gib"] = v["cyl"] * CKD_CYL_BYTES / GIB
            r["gb"] = v["cyl"] * CKD_CYL_BYTES / 1e9
            r["mod1"] = v["cyl"] / 1113
            r["mtm"] = f"{v['datatype'].split('-')[0]}-{self.ckd_model(v)}"
        elif v["kind"] == "fb":
            r["gib"] = v["blocks"] * 512 / GIB
            r["gb"] = v["blocks"] * 512 / 1e9
            r["mtm"] = {"ds8884": "2107-900", "ess2105": "2105-F20"}.get(
                self.model, "9336-20" if v["blocks"] > 920115 else "9336-10")
        else:
            b = self.d["volumes"].get(v["base"], {})
            r["mtm"] = f"{b.get('datatype', '3390').split('-')[0]}-{self.ckd_model(b) if b else '3'}"
        r["extents"] = self.vol_extents(v)
        r["volgrps"] = [g for g, vg in self.d["volgrps"].items() if v["id"] in self.volgrp_vols(g)]
        if v["kind"] != "alias":
            try:
                r["file_bytes"] = os.path.getsize(self.vol_file(v))
            except OSError:
                r["file_bytes"] = 0
            r["file"] = self.vol_file(v)
        return r

    @staticmethod
    def ckd_model(v: dict) -> str:
        if v.get("datatype") == "3390-A":
            return "A"
        if v.get("datatype") == "3380":
            return {2226: "2", 3339: "3", 885: "J", 1770: "E", 2655: "K"}.get(v["cyl"], "3")
        return {1113: "1", 2226: "2", 3339: "3", 10017: "9", 30051: "27", 32760: "27", 60102: "54",
                65520: "54"}.get(v["cyl"], "9" if v["cyl"] > 3339 else "3")

    def _check_new_volume(self, vid: str, kind: str, pool: dict, pid: str, cmd: str):
        if vid in self.d["volumes"]:
            raise DSError("CMUN02201E", f"{cmd}: Volume {vid} already exists.")
        lss = vid[:2]
        if kind == "ckd":
            if lss not in self.d["lcus"]:
                raise DSError("CMUN02202E", f"{cmd}: LCU {lss} does not exist; create it with mklcu first.")
        else:
            if lss in self.d["lcus"]:
                raise DSError("CMUN02203E", f"{cmd}: LSS {lss} is a CKD LCU.")
            if self.addrgrp_type(lss[0]) == "ckd":
                raise DSError("CMUN02204E", f"{cmd}: Address group {lss[0]} holds CKD LCUs.")
        if pool is not None and int(lss, 16) % 2 != pool["rankgrp"]:
            raise DSError("CMUN02205E", f"{cmd}: Volume {vid} is in an {'even' if int(lss, 16) % 2 == 0 else 'odd'}"
                                        f" LSS, so it needs a rank group {int(lss, 16) % 2} extent pool; {pid} is "
                                        f"rank group {pool['rankgrp']}.")

    def _make_file(self, v: dict, cmd: str):
        path = self.vol_file(v)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            os.remove(path)
        if v["kind"] == "ckd":
            args = ["-z", path, v["datatype"].split("-")[0], v.get("volser") or "", str(v["cyl"])]
            if not v.get("volser"):
                args = ["-z", "-r", path, v["datatype"].split("-")[0], str(v["cyl"])]
        else:
            args = ["-z", path, "9336", v.get("volser") or "FB" + v["id"], str(v["blocks"])]
        tool = "dasdinit64" if v["kind"] == "fb" and v["blocks"] > (1 << 31) - 1 else "dasdinit"
        try:
            cmdline = [utility(tool)] + args
        except RuntimeError:
            raise DSError("CMUN02206E", f"{cmd}: The Hercules utility {tool} is not installed on the storage server.")
        p = subprocess.run(cmdline, capture_output=True, text=True, cwd=os.path.dirname(path), timeout=300)
        if p.returncode != 0 or not os.path.exists(path):
            msgs = [l for l in (p.stdout + p.stderr).splitlines() if re.search(r"HHC\d{5}[EWS]", l)]
            raise DSError("CMUN02207E", f"{cmd}: Volume {v['id']} could not be created in {os.path.dirname(path)}: "
                                        + (" ".join(msgs[-2:]) or f"dasdinit ended with {p.returncode}"))

    def mkckdvol(self, ids: list, extpool: str, cap, datatype: str = "3390", name: str = "", volser: str = "",
                 sam: str = "standard") -> list:
        datatype = (datatype or "3390").upper()
        if datatype not in self.m["ckd_types"]:
            raise DSError("CMUN00013E", f"mkckdvol: -datatype is {', '.join(self.m['ckd_types'])}.")
        try:
            cyl = int(str(cap).strip())
        except (ValueError, TypeError):
            if str(cap).lower().startswith("mod"):
                cyl = int(str(cap)[3:] or 0) * 1113
            else:
                raise DSError("CMUN00012E", "mkckdvol: -cap is a number of cylinders.")
        c3380 = self.m["cyl3380"]
        if datatype == "3380" and cyl not in c3380:
            raise DSError("CMUN02208E", f"mkckdvol: a 3380 volume has {', '.join(map(str, c3380[:-1]))} or "
                                        f"{c3380[-1]} cylinders.")
        max_cyl = self.m["max_cyl"]
        if not 1 <= cyl <= max_cyl:
            raise DSError("CMUN02209E", f"mkckdvol: -cap is 1-{max_cyl} cylinders" + (
                f" (Hercules CKD images hold at most {MAX_CYL} cylinders, so 3390-A volumes are limited to that too)."
                if max_cyl == MAX_CYL else f" on the {self.m['label']}."))
        if volser and not re.match(r"^[A-Z0-9#@$]{1,6}$", volser.upper()):
            raise DSError("CMUN00012E", "mkckdvol: -volser is 1-6 letters or digits.")
        pid = extpool.upper().split("/")[-1] if extpool else ""
        pool = self._pool(pid, "ckd", "mkckdvol")
        ids = [volid(i) for i in id_list(ids)]
        # a space-efficient (ESE) volume takes extents as it is written, not now
        need = 0 if (sam or "standard").lower() == "ese" else math.ceil(cyl / CKD_EXTENT_CYL) * len(ids)
        avail = self.pool_extents(pid) - self.pool_used(pid)
        if need > avail:
            raise DSError("CMUN02210E", f"mkckdvol: Extent pool {pid} has {avail} available extents; "
                                        f"{len(ids)} volume(s) of {cyl} cylinders need {need}.")
        for vid in ids:
            self._check_new_volume(vid, "ckd", pool, pid, "mkckdvol")
        msgs = []
        for n, vid in enumerate(ids):
            v = {"id": vid, "kind": "ckd", "pool": pid, "cyl": cyl, "datatype": datatype,
                 "name": self._name(name, vid, n), "volser": volser.upper() if volser else "",
                 "sam": (sam or "standard").lower(), "created": time.time()}
            if volser and (len(ids) > 1 or len(volser) <= 2):
                # a prefix: its first two characters and the volume ID (SY8000)
                v["volser"] = (volser.upper()[:2] + vid)[:6]
            self._make_file(v, "mkckdvol")
            self.d["volumes"][vid] = v
            self.save()
            msgs.append(f"CMUC00021I mkckdvol: CKD volume {vid} successfully created.")
            self.notify("volume", vid)
        self.check_pools()
        return msgs

    # ------------------------------------------------- importing images (HERC-SE)

    @property
    def import_dir(self) -> str:
        """Where DASD images to import are put (copied there by the
        administrator): importvol takes files from here only."""
        return os.path.join(self.data_dir, "import")

    def import_files(self) -> list:
        """The files in the import directory, with what each holds (or why it
        cannot be imported)."""
        from .imagefile import describe
        out = []
        d = self.import_dir
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            path = os.path.join(d, f)
            if not os.path.isfile(path) or f.startswith("."):
                continue
            try:
                out.append(dict(describe(path), file=f, error=""))
            except (ValueError, OSError) as e:
                out.append({"file": f, "size": os.path.getsize(path), "error": str(e)})
        return out

    def importvol(self, vid: str, extpool: str, file: str, volser: str = "", name: str = "", move: bool = False) -> list:
        """A volume made of an existing DASD image in the import directory:
        CKD (3390, 3380) or FBA (9336), compressed or not. Its size and type
        come from the image; it is checked as mkckdvol and mkfbvol check, and
        stored compressed in the extent pool (converted with ckd2cckd or
        fba2cfba, or copied; moved with move)."""
        from .imagefile import describe
        if not file or os.path.basename(file) != file or file.startswith("."):
            raise DSError("CMUN00012E", "importvol: -file is the name of a file in the import directory.")
        src = os.path.join(self.import_dir, file)
        if not os.path.isfile(src):
            raise DSError("CMUN02250E", f"importvol: There is no file {file} in the import directory ({self.import_dir}).")
        try:
            img = describe(src)
        except (ValueError, OSError) as e:
            raise DSError("CMUN02251E", f"importvol: {file}: {e}.")
        vid = volid(vid)
        pid = extpool.upper().split("/")[-1] if extpool else ""
        pool = self._pool(pid, img["kind"], "importvol")
        if volser and not re.match(r"^[A-Z0-9#@$]{1,6}$", volser.upper()):
            raise DSError("CMUN00012E", "importvol: -volser is 1-6 letters or digits.")
        if img["kind"] == "ckd":
            if img["devtype"] not in self.m["ckd_types"]:
                raise DSError("CMUN02252E", f"importvol: {file} is a {img['devtype']} image; the {self.m['label']} has "
                                            f"{', '.join(self.m['ckd_types'])} volumes.")
            if img["devtype"] == "3380" and img["cyl"] not in self.m["cyl3380"]:
                raise DSError("CMUN02208E", f"importvol: a 3380 volume has {', '.join(map(str, self.m['cyl3380']))} "
                                            f"cylinders; {file} has {img['cyl']}.")
            if img["cyl"] > self.m["max_cyl"]:
                raise DSError("CMUN02209E", f"importvol: {file} has {img['cyl']} cylinders; volumes have at most "
                                            f"{self.m['max_cyl']}.")
            need = math.ceil(img["cyl"] / CKD_EXTENT_CYL)
            v = {"id": vid, "kind": "ckd", "pool": pid, "cyl": img["cyl"], "datatype": img["devtype"],
                 "name": self._name(name, vid, 0), "volser": volser.upper(), "sam": "standard"}
        else:
            if self.m["fb_max_blocks"] and img["blocks"] > self.m["fb_max_blocks"]:
                raise DSError("CMUN02213E", f"importvol: {file} has {img['blocks']} blocks; FB volumes have at most "
                                            f"{self.m['fb_max_blocks']}.")
            need = math.ceil(img["blocks"] * 512 / FB_EXTENT_BYTES)
            v = {"id": vid, "kind": "fb", "pool": pid, "blocks": img["blocks"], "captype": "blocks",
                 "name": self._name(name, vid, 0), "sam": "standard"}
        avail = self.pool_extents(pid) - self.pool_used(pid)
        if need > avail:
            raise DSError("CMUN02210E", f"importvol: Extent pool {pid} has {avail} available extents; {file} needs {need}.")
        self._check_new_volume(vid, img["kind"], pool, pid, "importvol")
        dst = self.vol_file(v)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".import"
        try:
            if img["compressed"]:
                if move:
                    os.replace(src, tmp)
                else:
                    shutil.copyfile(src, tmp)
            else:
                tool = ("ckd2cckd" if img["kind"] == "ckd" else "fba2cfba") + ("64" if img["size"] > (4 << 30) - 1 else "")
                try:
                    cmd = [utility(tool), "-q", src, tmp]
                except RuntimeError:
                    raise DSError("CMUN02206E", f"importvol: The Hercules utility {tool} is not installed on the storage server.")
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, cwd=os.path.dirname(dst))
                if p.returncode != 0 or not os.path.exists(tmp):
                    msgs = [l for l in (p.stdout + p.stderr).splitlines() if re.search(r"HHC\d{5}[EWS]", l)]
                    raise DSError("CMUN02253E", f"importvol: {file} could not be converted: " + (" ".join(msgs[-2:]) or f"{tool} ended with {p.returncode}"))
                if move:
                    os.remove(src)
            os.replace(tmp, dst)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        v.update(created=time.time(), imported=file)
        if img["kind"] == "fb":
            new_lss = vid[:2] not in self.d["lss_fb"]
            self.d["lss_fb"].setdefault(vid[:2], {"ss": f"FF{vid[:2]}"})
        self.d["volumes"][vid] = v
        self.save()
        if img["kind"] == "fb" and new_lss:
            self.notify("lss", vid[:2])
        self.notify("volume", vid)
        what = f"{img['devtype']}, {img['cyl']} cylinders" if img["kind"] == "ckd" else f"9336, {img['blocks']} blocks"
        return [f"CMUC00260I importvol: {'CKD' if img['kind'] == 'ckd' else 'FB'} volume {vid} successfully imported "
                f"from {file} ({what})."]

    @staticmethod
    def _name(pattern: str, vid: str, n: int) -> str:
        if not pattern:
            return ""
        out = pattern.replace("#h", vid).replace("#d", str(int(vid, 16)))
        return out[:16]

    def mkaliasvol(self, base_args: list, start: str, qty=1, order: str = "decrement") -> list:
        bases = [volid(b) for b in id_list(base_args)]
        try:
            qty = int(qty or 1)
            assert 1 <= qty <= 255
        except (ValueError, AssertionError):
            raise DSError("CMUN00012E", "mkaliasvol: -qty is 1-255.")
        order = (order or "decrement").lower()
        start = volid(start, "alias volume ID")
        lss = start[:2]
        n = int(start[2:], 16)
        step = 1 if order == "increment" else -1
        plan = []
        for b in bases:
            bv = self.d["volumes"].get(b)
            if not bv or bv["kind"] != "ckd":
                raise DSError("CMUN02211E", f"mkaliasvol: {b} is not a CKD base volume.")
            if b[:2] != lss:
                raise DSError("CMUN02212E", f"mkaliasvol: base volume {b} and alias {start} are in different LCUs.")
            for _ in range(qty):
                if not 0 <= n <= 255:
                    raise DSError("CMUN02213E", "mkaliasvol: the alias volume IDs go past the end of the LCU.")
                a = f"{lss}{n:02X}"
                if a in self.d["volumes"] or a in [p[0] for p in plan]:
                    raise DSError("CMUN02201E", f"mkaliasvol: Volume {a} already exists.")
                plan.append((a, b))
                n += step
        msgs = []
        for a, b in plan:
            self.d["volumes"][a] = {"id": a, "kind": "alias", "base": b, "name": "", "created": time.time()}
            msgs.append(f"CMUC00022I mkaliasvol: CKD volume {a} successfully created.")
        self.save()
        return msgs

    def chckdvol(self, ids: list, name: str | None = None, cap=None, volser: str | None = None) -> list:
        msgs = []
        for vid in [volid(i) for i in id_list(ids)]:
            v = self.d["volumes"].get(vid)
            if not v or v["kind"] not in ("ckd", "alias"):
                raise DSError("CMUN02214E", f"chckdvol: CKD volume {vid} does not exist.")
            if name is not None:
                v["name"] = name[:16]
            if cap is not None:
                if v["kind"] != "ckd":
                    raise DSError("CMUN02215E", f"chckdvol: {vid} is an alias volume.")
                try:
                    cyl = int(cap)
                except ValueError:
                    raise DSError("CMUN00012E", "chckdvol: -cap is a number of cylinders.")
                if cyl < v["cyl"]:
                    raise DSError("CMUN02216E", f"chckdvol: Volume {vid} cannot be made smaller ({v['cyl']} cylinders).")
                if cyl > self.m["max_cyl"]:
                    raise DSError("CMUN02209E", f"chckdvol: -cap is at most {self.m['max_cyl']} cylinders.")
                if v["datatype"] == "3380" and cyl not in self.m["cyl3380"]:
                    raise DSError("CMUN02208E", f"chckdvol: a 3380 volume has "
                                                f"{' or '.join(map(str, self.m['cyl3380']))} cylinders.")
                more = math.ceil(cyl / CKD_EXTENT_CYL) - self.vol_extents(v)
                if more > self.pool_extents(v["pool"]) - self.pool_used(v["pool"]):
                    raise DSError("CMUN02210E", f"chckdvol: Extent pool {v['pool']} does not have {more} more extents.")
                if cyl > v["cyl"]:
                    self.notify("volume-offline", vid)
                    self._grow(v, ["-cyls", str(cyl)], "chckdvol")
                    v["cyl"] = cyl
                    self.notify("volume", vid)
            msgs.append(f"CMUC00026I chckdvol: CKD volume {vid} successfully modified.")
        self.save()
        return msgs

    def _grow(self, v: dict, size_args: list, cmd: str):
        path = self.vol_file(v)
        tmp = path + ".new"
        try:
            tool = utility("dasdcopy64" if v["kind"] == "fb" else "dasdcopy")
        except RuntimeError:
            raise DSError("CMUN02206E", f"{cmd}: The Hercules utility dasdcopy is not installed on the storage server.")
        p = subprocess.run([tool, "-q", "-r", "-z", *size_args, path, tmp], capture_output=True, text=True,
                           timeout=1800)
        if p.returncode != 0 or not os.path.exists(tmp):
            if os.path.exists(tmp):
                os.remove(tmp)
            raise DSError("CMUN02217E", f"{cmd}: Volume {v['id']} could not be expanded: dasdcopy ended with "
                                        f"{p.returncode}.")
        os.replace(tmp, path)

    def flash_pairs_of(self, vid: str) -> list:
        return [k for k in self.d.get("flash", {}) if vid in k.split(":")]

    def write_inhibited(self, vid: str) -> bool:
        return any(k.split(":")[1] == vid and r.get("tgtinhibit") for k, r in self.d.get("flash", {}).items())

    def copy_volume_file(self, src: dict, tgt: dict):
        """FlashCopy: the source's file (its base file, frozen by a shadow
        file while it is in use) copied over the target's, at the target's
        size.  Runs in a thread."""
        path, dest = self.vol_file(src), self.vol_file(tgt)
        tmp = dest + ".new"
        size = ["-cyls", str(tgt["cyl"])] if tgt["kind"] == "ckd" else ["-blks", str(tgt["blocks"])]
        try:
            tool = utility("dasdcopy64" if tgt["kind"] == "fb" else "dasdcopy")
        except RuntimeError:
            raise DSError("CMUN02206E", "The Hercules utility dasdcopy is not installed on the storage server.")
        p = subprocess.run([tool, "-q", "-r", "-z", *size, path, tmp], capture_output=True, text=True, timeout=3600)
        if p.returncode != 0 or not os.path.exists(tmp):
            if os.path.exists(tmp):
                os.remove(tmp)
            raise DSError("CMUN03113E", f"Volume {src['id']} could not be copied to {tgt['id']}: dasdcopy ended "
                                        f"with {p.returncode}.")
        os.replace(tmp, dest)
        if tgt["kind"] == "ckd":
            tgt["volser"] = src.get("volser", "")       # the copy has the source's label
        self.save()

    def releasespace(self, ids: list, kind: str, cmd: str) -> list:
        """initckdvol / initfbvol -action releasespace: a space-efficient
        volume gives its extents back to the pool. As on a DS8000, its data
        is erased: the volume is empty afterwards (a new image file; a CKD
        volume keeps its volume serial)."""
        ids = [volid(i) for i in id_list(ids)]
        for vid in ids:
            v = self.d["volumes"].get(vid)
            if not v or (kind == "ckd" and v["kind"] != "ckd") or (kind == "fb" and v["kind"] != "fb"):
                raise DSError("CMUN02214E", f"{cmd}: {'CKD' if kind == 'ckd' else 'FB'} volume {vid} does not exist.")
            if v.get("sam") != "ese":
                raise DSError("CMUN02260E", f"{cmd}: Volume {vid} is a standard volume: only the space of an "
                                            "extent space-efficient (ESE) volume can be released.")
            if self.flash_pairs_of(vid) or any(vid in k.split(":") for k in self.d.get("pprc", {})) \
                    or vid in self.d.get("pprc_secondary", {}):
                raise DSError("CMUN02261E", f"{cmd}: Volume {vid} is in a copy services relationship.")
        msgs = []
        for vid in ids:
            v = self.d["volumes"][vid]
            before = self.vol_extents(v)
            self.notify("volume-offline", vid)        # detached, so Hercules closes the file first
            self._make_file(v, cmd)
            self.notify("volume", vid)
            self.event("info", f"{cmd}: space of volume {vid} released ({before} extent(s) back to pool {v['pool']})")
            msgs.append(f"CMUC00340I {cmd}: Space of volume {vid} successfully released.")
        self.save()
        self.check_pools()
        return msgs

    def check_pools(self):
        """The pools' alerts: an event when a pool's use crosses its
        threshold (the pool's %threshold of free extents) and when it is full
        (space-efficient volumes cannot get more extents). Called after
        changes and by the device servers' sampler (written ESE volumes)."""
        for pid, p in self.d["pools"].items():
            ext, used = self.pool_extents(pid), self.pool_used(pid)
            if not ext:
                continue
            pct = 100 * used / ext
            level = "full" if used >= ext else "threshold" if pct >= 100 - p.get("threshold", 15) else ""
            if level == p.get("alert", ""):
                continue
            p["alert"] = level
            if level == "full":
                self.event("error", f"CMUN02263E Extent pool {pid} ({p['name']}) is full: {used} of {ext} extents are "
                                    "allocated; space-efficient volumes cannot get more extents.")
            elif level == "threshold":
                self.event("warning", f"CMUN02262W Extent pool {pid} ({p['name']}) is {pct:.0f}% allocated: less than its "
                                      f"threshold of {p.get('threshold', 15)}% of its extents is free.")
            else:
                self.event("info", f"Extent pool {pid} ({p['name']}) is {pct:.0f}% allocated, below its threshold again.")
            self.save()

    def rmvol(self, ids: list, kind: str, cmd: str) -> list:
        ids = [volid(i) for i in id_list(ids)]
        for vid in ids:
            if any(vid in k.split(":") for k in self.d.get("pprc", {})) or vid in self.d.get("pprc_secondary", {}):
                raise DSError("CMUN02220E", f"{cmd}: Volume {vid} is in a Remote Mirror and Copy relationship; "
                                            "remove it with rmpprc first.")
            if self.flash_pairs_of(vid):
                raise DSError("CMUN02221E", f"{cmd}: Volume {vid} is in FlashCopy relationship "
                                            f"{', '.join(self.flash_pairs_of(vid))}; remove it with rmflash first.")
            v = self.d["volumes"].get(vid)
            if not v or (kind == "ckd" and v["kind"] == "fb") or (kind == "fb" and v["kind"] != "fb"):
                raise DSError("CMUN02214E", f"{cmd}: {'CKD' if kind == 'ckd' else 'FB'} volume {vid} does not exist.")
            if v["kind"] == "ckd":
                aliases = [a for a, x in self.d["volumes"].items() if x.get("base") == vid and a not in ids]
                if aliases:
                    raise DSError("CMUN02218E", f"{cmd}: Volume {vid} has alias volumes {', '.join(aliases)}; "
                                                "delete them first.")
        msgs = []
        for vid in ids:
            v = self.d["volumes"].pop(vid)
            for g in self.d["volgrps"].values():
                if vid in g["vols"]:
                    g["vols"].remove(vid)
            if v["kind"] != "alias":
                self.notify("volume-gone", vid)
                path = self.vol_file(dict(v, base=None)) if v.get("pool") else ""
                try:
                    os.remove(path)
                except OSError:
                    pass
                shadow = os.path.join(os.path.dirname(path), ".shadow")      # copy services' shadow files
                for f in (os.listdir(shadow) if path and os.path.isdir(shadow) else []):
                    if f.startswith(vid + "_"):
                        try:
                            os.remove(os.path.join(shadow, f))
                        except OSError:
                            pass
            msgs.append(f"CMUC000{28 if kind == 'fb' else 24}I {cmd}: {'FB' if kind == 'fb' else 'CKD'} volume "
                        f"{vid} successfully deleted.")
        self.save()
        return msgs

    def mkfbvol(self, ids: list, extpool: str, cap, captype: str = "ds", name: str = "", volgrp: str = "",
                sam: str = "standard") -> list:
        captype = (captype or "ds").lower()
        try:
            c = float(cap)
            assert c > 0
        except (ValueError, TypeError, AssertionError):
            raise DSError("CMUN00012E", "mkfbvol: -cap is the volume size.")
        if captype == "ds":
            blocks = int(round(c * GIB / 512))
        elif captype == "ess":
            blocks = int(round(c * 1e9 / 512))
        elif captype == "blocks":
            blocks = int(c)
        else:
            raise DSError("CMUN00013E", "mkfbvol: -type is ds, ess or blocks.")
        if not self.m["fb"]:
            raise DSError("CMUN00015E", f"mkfbvol: the {self.m['label']} has no FB volumes.")
        if blocks < 1 or blocks * 512 > 16 * (1 << 40):
            raise DSError("CMUN02219E", "mkfbvol: an FB volume is up to 16 TiB.")
        if self.m["fb_max_blocks"] and blocks > self.m["fb_max_blocks"]:
            raise DSError("CMUN02219E", f"mkfbvol: a 9336 volume of the {self.m['label']} is up to "
                                        f"{self.m['fb_max_blocks']} blocks (9336 model 20).")
        pid = extpool.upper().split("/")[-1] if extpool else ""
        pool = self._pool(pid, "fb", "mkfbvol")
        ids = [volid(i) for i in id_list(ids)]
        need = 0 if (sam or "standard").lower() == "ese" else math.ceil(blocks * 512 / FB_EXTENT_BYTES) * len(ids)
        avail = self.pool_extents(pid) - self.pool_used(pid)
        if need > avail:
            raise DSError("CMUN02210E", f"mkfbvol: Extent pool {pid} has {avail} available extents; "
                                        f"{len(ids)} volume(s) need {need}.")
        if volgrp:
            self._volgrp(volgrp, "mkfbvol")
        for vid in ids:
            self._check_new_volume(vid, "fb", pool, pid, "mkfbvol")
        msgs = []
        for n, vid in enumerate(ids):
            v = {"id": vid, "kind": "fb", "pool": pid, "blocks": blocks, "captype": captype,
                 "name": self._name(name, vid, n), "sam": (sam or "standard").lower(), "created": time.time()}
            self._make_file(v, "mkfbvol")
            new_lss = vid[:2] not in self.d["lss_fb"]
            self.d["lss_fb"].setdefault(vid[:2], {"ss": f"FF{vid[:2]}"})
            self.d["volumes"][vid] = v
            if volgrp:
                self.d["volgrps"][volgrp.upper()]["vols"].append(vid)
            self.save()
            if new_lss:
                self.notify("lss", vid[:2])
            msgs.append(f"CMUC00025I mkfbvol: FB volume {vid} successfully created.")
            self.notify("volume", vid)
        self.check_pools()
        return msgs

    def chfbvol(self, ids: list, name: str | None = None, cap=None) -> list:
        msgs = []
        for vid in [volid(i) for i in id_list(ids)]:
            v = self.d["volumes"].get(vid)
            if not v or v["kind"] != "fb":
                raise DSError("CMUN02214E", f"chfbvol: FB volume {vid} does not exist.")
            if name is not None:
                v["name"] = name[:16]
            if cap is not None:
                try:
                    c = float(cap)
                except ValueError:
                    raise DSError("CMUN00012E", "chfbvol: -cap is the new size.")
                blocks = int(c) if v["captype"] == "blocks" else int(round(c * (GIB if v["captype"] == "ds" else 1e9) / 512))
                if blocks < v["blocks"]:
                    raise DSError("CMUN02216E", f"chfbvol: Volume {vid} cannot be made smaller.")
                more = math.ceil(blocks * 512 / FB_EXTENT_BYTES) - self.vol_extents(v)
                if more > self.pool_extents(v["pool"]) - self.pool_used(v["pool"]):
                    raise DSError("CMUN02210E", f"chfbvol: Extent pool {v['pool']} does not have {more} more extents.")
                if blocks > v["blocks"]:
                    self.notify("volume-offline", vid)
                    self._grow(v, ["-blks", str(blocks)], "chfbvol")
                    v["blocks"] = blocks
                    self.notify("volume", vid)
            msgs.append(f"CMUC00026I chfbvol: FB volume {vid} successfully modified.")
        self.save()
        return msgs

    def lss_rows(self, kind: str) -> list:
        src = self.d["lcus"] if kind == "ckd" else self.d["lss_fb"]
        out = []
        for lss, l in sorted(src.items()):
            vols = [v for v in self.d["volumes"] if v[:2] == lss]
            out.append({"id": lss, "group": int(lss, 16) % 2, "addrgrp": lss[0], "confgvols": len(vols),
                        "ss": l["ss"], "type": l.get("type", "-")})
        return out

    def addrgrp_rows(self) -> list:
        out = []
        for g in "0123456789ABCDEF":
            t = self.addrgrp_type(g)
            if not t:
                continue
            lsss = {x for x in list(self.d["lcus"]) + list(self.d["lss_fb"]) if x[0] == g}
            out.append({"id": g, "stgtype": t, "basevolnum": f"{g}000", "vols": 4096, "lsss": len(lsss),
                        "confgvols": sum(1 for v in self.d["volumes"] if v[0] == g)})
        return out

    # ------------------------------------------------------ volume groups

    def volgrp_vols(self, g: str) -> list:
        vg = self.d["volgrps"][g]
        if vg["type"] == "ficonall":
            kinds = ("ckd", "alias", "fb") if self.model == "ramac2" else ("ckd", "alias")
            return sorted(k for k, v in self.d["volumes"].items() if v["kind"] in kinds)
        return list(vg["vols"])

    def _volgrp(self, g: str, cmd: str) -> dict:
        g = g.upper().split("/")[-1]
        vg = self.d["volgrps"].get(g)
        if not vg:
            raise DSError("CMUN02301E", f"{cmd}: Volume group {g} does not exist.")
        return vg

    def _fb_vols(self, args: list, cmd: str) -> list:
        vols = [volid(v) for v in id_list(args)]
        for v in vols:
            x = self.d["volumes"].get(v)
            if not x:
                raise DSError("CMUN02214E", f"{cmd}: Volume {v} does not exist.")
            if x["kind"] != "fb":
                raise DSError("CMUN02302E", f"{cmd}: Volume {v} is a CKD volume; SCSI volume groups hold FB volumes.")
        return vols

    def mkvolgrp(self, name: str, vgtype: str = "scsimask", vols: list | None = None) -> list:
        vgtype = (vgtype or "scsimask").lower()
        if vgtype not in VOLGRP_TYPES:
            raise DSError("CMUN00013E", f"mkvolgrp: -type is {', '.join(VOLGRP_TYPES)}.")
        if not name or not NAME_RE.match(name):
            raise DSError("CMUN00012E", "mkvolgrp: a volume group name is 1-16 printable characters.")
        if any(g["name"] == name for g in self.d["volgrps"].values()):
            raise DSError("CMUN02303E", f"mkvolgrp: There is already a volume group named {name}.")
        ids = self._fb_vols(vols or [], "mkvolgrp")
        if len(ids) > (256 if "map" in vgtype else 1024):
            raise DSError("CMUN02304E", "mkvolgrp: too many volumes for the volume group type.")
        n = 0
        while f"V{n}" in self.d["volgrps"]:
            n += 1
        self.d["volgrps"][f"V{n}"] = {"name": name, "type": vgtype, "vols": ids}
        self.save()
        self.notify("volgrp", f"V{n}")
        return [f"CMUC00030I mkvolgrp: Volume group V{n} successfully created."]

    def chvolgrp(self, g: str, action: str | None, vols: list | None, name: str | None) -> list:
        vg = self._volgrp(g, "chvolgrp")
        g = g.upper().split("/")[-1]
        if vg["type"] == "ficonall":
            raise DSError("CMUN02305E", f"chvolgrp: Volume group {g} ({vg['name']}) cannot be changed.")
        if name:
            vg["name"] = name[:16]
        if action:
            ids = self._fb_vols(vols or [], "chvolgrp")
            if action == "add":
                vg["vols"] += [v for v in ids if v not in vg["vols"]]
            elif action == "remove":
                vg["vols"] = [v for v in vg["vols"] if v not in ids]
            elif action == "replace":
                vg["vols"] = ids
            else:
                raise DSError("CMUN00013E", "chvolgrp: -action is add, remove or replace.")
        self.save()
        self.notify("volgrp", g)
        return [f"CMUC00031I chvolgrp: Volume group {g} successfully modified."]

    def rmvolgrp(self, ids: list) -> list:
        msgs = []
        for g in ids:
            vg = self._volgrp(g, "rmvolgrp")
            if vg["type"] == "ficonall":
                raise DSError("CMUN02305E", f"rmvolgrp: Volume group {g} ({vg['name']}) cannot be deleted.")
            users = [h for h, x in self.d["hosts"].items() if x.get("volgrp") == g]
            if users:
                raise DSError("CMUN02306E", f"rmvolgrp: Volume group {g} is used by host connection(s) "
                                            f"{', '.join(users)}.")
            del self.d["volgrps"][g]
            msgs.append(f"CMUC00032I rmvolgrp: Volume group {g} successfully deleted.")
        self.save()
        return msgs

    # --------------------------------------------------- host connections

    def mkhostconnect(self, name: str, wwpn: str = "", profile: str = "", hosttype: str = "", volgrp: str = "",
                      ioports: str = "all", host: str = "") -> list:
        if not name or not NAME_RE.match(name):
            raise DSError("CMUN00012E", "mkhostconnect: a host connection name is 1-16 printable characters.")
        if hosttype:
            profile = HOSTTYPES.get(hosttype.lower(), "")
            if not profile:
                raise DSError("CMUN00013E", f"mkhostconnect: unknown -hosttype {hosttype} (see lshosttype).")
        if profile not in PROFILES or profile not in self.profiles():
            raise DSError("CMUN00013E", f"mkhostconnect: unknown -profile {profile or '(none)'} (see lsportprof).")
        ficon = PROFILES[profile] in MAINFRAME + ("PPRC",)
        if ficon:
            wwpn = wwpn or ("C05076" + _h(name + str(time.time()), 10))
            volgrp = FICON_ALL
        if not WWPN_RE.match(wwpn or ""):
            raise DSError("CMUN00012E", "mkhostconnect: -wwname is the host port's WWPN, 16 hexadecimal digits.")
        wwpn = wwpn.upper()
        if any(h["wwpn"] == wwpn for h in self.d["hosts"].values()):
            raise DSError("CMUN02401E", f"mkhostconnect: WWPN {wwpn} already has a host connection.")
        if volgrp:
            vg = self._volgrp(volgrp, "mkhostconnect")
            if (vg["type"] == "ficonall") != ficon:
                raise DSError("CMUN02402E", "mkhostconnect: FICON hosts use the FICON/ESCON All volume group; "
                                            "SCSI hosts use a SCSI volume group.")
        ports = self._ports(ioports, "mkhostconnect")
        n = 0
        while str(n) in self.d["hosts"]:
            n += 1
        self.d["hosts"][str(n)] = {"name": name, "wwpn": wwpn, "profile": profile, "volgrp": volgrp.upper() or None,
                                   "ioports": ports, "host": host or name, "key": secrets.token_urlsafe(24),
                                   "created": time.time()}
        self.save()
        self.notify("host", str(n))
        return [f"CMUC00012I mkhostconnect: Host connection {n} successfully created."]

    def _ports(self, ioports: str, cmd: str):
        if not ioports or str(ioports).lower() == "all":
            return "all"
        out = []
        for p in str(ioports).replace(",", " ").split():
            p = p.upper()
            if p not in IOPORTS:
                raise DSError("CMUN02403E", f"{cmd}: I/O port {p} does not exist.")
            out.append(p)
        return out

    def chhostconnect(self, hid: str, name: str | None = None, volgrp: str | None = None, ioports: str | None = None,
                      profile: str | None = None, newkey: bool = False) -> list:
        hid = str(hid).split("/")[-1]
        h = self.d["hosts"].get(hid)
        if not h:
            raise DSError("CMUN02404E", f"chhostconnect: Host connection {hid} does not exist.")
        if name:
            h["name"] = name[:16]
        if volgrp is not None:
            if volgrp in ("", "none"):
                h["volgrp"] = None
            else:
                vg = self._volgrp(volgrp, "chhostconnect")
                if (vg["type"] == "ficonall") != (PROFILES[h["profile"]] in MAINFRAME):
                    raise DSError("CMUN02402E", "chhostconnect: the volume group type does not suit the host.")
                h["volgrp"] = volgrp.upper()
        if ioports is not None:
            h["ioports"] = self._ports(ioports, "chhostconnect")
        if profile:
            if profile not in self.profiles() or (PROFILES[profile] in MAINFRAME) != (PROFILES[h["profile"]] in MAINFRAME):
                raise DSError("CMUN00013E", f"chhostconnect: -profile {profile} does not suit the host.")
            h["profile"] = profile
        if newkey:
            h["key"] = secrets.token_urlsafe(24)
        self.save()
        self.notify("host", hid)
        return [f"CMUC00013I chhostconnect: Host connection {hid} successfully modified."]

    def rmhostconnect(self, ids: list) -> list:
        msgs = []
        for hid in ids:
            hid = str(hid).split("/")[-1]
            if hid not in self.d["hosts"]:
                raise DSError("CMUN02404E", f"rmhostconnect: Host connection {hid} does not exist.")
            del self.d["hosts"][hid]
            self.notify("host", hid)
            msgs.append(f"CMUC00014I rmhostconnect: Host connection {hid} successfully deleted.")
        self.save()
        return msgs

    def host_volumes(self, hid: str) -> list:
        """The volumes a host connection may reach (base CKD and FB volumes).
        A remote mirror peer reaches the volumes that are remote mirror
        targets (not one made usable by failoverpprc: the primary's writes
        to it are refused, and its pair is suspended); other hosts do not
        reach a volume while it is a target."""
        h = self.d["hosts"].get(hid)
        prot = self.pprc.protected if self.pprc else (lambda v: False)
        if h and PROFILES.get(h["profile"]) == "PPRC":
            return sorted(k for k, v in self.d["volumes"].items() if v["kind"] in ("ckd", "fb") and prot(k))
        return [v for v in self._host_volumes(hid) if not prot(v)]

    def _host_volumes(self, hid: str) -> list:
        h = self.d["hosts"].get(hid)
        if not h or not h.get("volgrp") or h["volgrp"] not in self.d["volgrps"]:
            return []
        return [v for v in self.volgrp_vols(h["volgrp"]) if self.d["volumes"].get(v, {}).get("kind") in ("ckd", "fb")]

    def host_by_key(self, key: str):
        for k, h in self.d["hosts"].items():
            if key and secrets.compare_digest(h.get("key", ""), key):
                return k, h
        return None, None

    def setioport(self, ids: list, topology: str | None) -> list:
        msgs = []
        topo = None
        if topology:
            topo = TOPOLOGIES.get(topology.lower().replace("-", ""))
            if not topo:
                raise DSError("CMUN00013E", "setioport: -topology is ficon, scsi-fcp or fc-al.")
        for p in ids:
            p = p.upper().split("/")[-1]
            if p not in self.d["ioports"]:
                raise DSError("CMUN02403E", f"setioport: I/O port {p} does not exist.")
            if topo:
                self.d["ioports"][p]["topo"] = topo
            msgs.append(f"CMUC00011I setioport: I/O Port {p} successfully configured.")
        self.save()
        return msgs

    # ------------------------------------------------------------- users

    def login(self, user: str, password: str):
        u = self.d["users"].get(user)
        if not u:
            return None, "CMUN00018E The user name or password is not valid."
        if u["state"] == "locked":
            return None, "CMUN00019E The user account is locked; an administrator can unlock it."
        if not check_password(password, u["password"]):
            u["failed"] = u.get("failed", 0) + 1
            if u["failed"] >= self.d["policy"]["max_failures"]:
                u["state"] = "locked"
                self.event("warning", f"User {user} locked after {u['failed']} failed logins")
            self.save()
            return None, "CMUN00018E The user name or password is not valid."
        u["failed"] = 0
        u["last_login"] = time.time()
        self.save()
        return u, ""

    def check_new_password(self, pw: str, user: str):
        if len(pw) < self.d["policy"]["min_length"] or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
            raise DSError("CMUN00020E", f"A password has at least {self.d['policy']['min_length']} characters, "
                                        "with letters and at least one digit.")
        if pw == user:
            raise DSError("CMUN00020E", "A password cannot be the user name.")

    def mkuser(self, name: str, pw: str, groups: str) -> list:
        if not USER_RE.match(name or ""):
            raise DSError("CMUN00012E", "mkuser: a user name is 1-16 letters, digits, and _ . @ -, starting with a letter.")
        if name in self.d["users"]:
            raise DSError("CMUN00021E", f"mkuser: User {name} already exists.")
        gl = self._groups(groups, "mkuser")
        self.check_new_password(pw or "", name)
        self.d["users"][name] = {"password": hash_password(pw), "groups": gl, "state": "active",
                                 "must_change": True, "failed": 0}
        self.save()
        return [f"CMUC00133I mkuser: User {name} successfully created."]

    def _groups(self, groups: str, cmd: str) -> list:
        gl = [g.strip().lower() for g in str(groups or "").split(",") if g.strip()]
        if not gl or any(g not in GROUPS for g in gl):
            raise DSError("CMUN00013E", f"{cmd}: -group is one or more of {', '.join(GROUPS)}.")
        return gl

    def chuser(self, name: str, pw: str | None, groups: str | None, lock: bool, unlock: bool, by: str) -> list:
        u = self.d["users"].get(name)
        if not u:
            raise DSError("CMUN00022E", f"chuser: User {name} does not exist.")
        if groups:
            gl = self._groups(groups, "chuser")
            if name == by and "admin" in u["groups"] and "admin" not in gl:
                raise DSError("CMUN00023E", "chuser: you cannot take the admin group away from yourself.")
            u["groups"] = gl
        if pw:
            self.check_new_password(pw, name)
            u["password"] = hash_password(pw)
            u["must_change"] = name != by
        if lock:
            if name == by:
                raise DSError("CMUN00023E", "chuser: you cannot lock yourself.")
            u["state"] = "locked"
        if unlock:
            u["state"] = "active"
            u["failed"] = 0
        self.save()
        return [f"CMUC00134I chuser: User {name} successfully modified."]

    def rmuser(self, name: str, by: str) -> list:
        if name not in self.d["users"]:
            raise DSError("CMUN00022E", f"rmuser: User {name} does not exist.")
        if name == by:
            raise DSError("CMUN00023E", "rmuser: you cannot delete yourself.")
        if "admin" in self.d["users"][name]["groups"] and sum(
                1 for u in self.d["users"].values() if "admin" in u["groups"]) == 1:
            raise DSError("CMUN00023E", "rmuser: the last administrator cannot be deleted.")
        del self.d["users"][name]
        self.save()
        return [f"CMUC00135I rmuser: User {name} successfully deleted."]

    def chpass_self(self, name: str, old: str, new: str):
        u = self.d["users"].get(name)
        if not u or not check_password(old, u["password"]):
            raise DSError("CMUN00018E", "The current password is not correct.")
        if new == old:
            raise DSError("CMUN00020E", "The new password must differ from the current one.")
        self.check_new_password(new, name)
        u["password"] = hash_password(new)
        u["must_change"] = False
        self.save()

    def chsi(self, name: str | None, desc: str | None) -> list:
        if name is not None:
            if not NAME_RE.match(name):
                raise DSError("CMUN00012E", "chsi: a storage image name is 1-16 printable characters.")
            self.d["name"] = name
        if desc is not None:
            self.d["desc"] = desc[:256]
        self.save()
        return [f"CMUC00042I chsi: Storage image {self.image_id} successfully modified."]

    # ----------------------------------------------------------- helpers

    @staticmethod
    def _next(prefix: str, coll: dict, start: int = 0) -> str:
        n = start
        while f"{prefix}{n}" in coll:
            n += 1
        return f"{prefix}{n}"

    def summary(self) -> dict:
        """Capacity totals for the System page."""
        tot = used = 0
        for pid in self.d["pools"]:
            r = self.pool_row(pid)
            tot += r["capgib"]
            used += r["capgib"] - r["availgib"]
        raw = len(self.d["arraysites"]) * 8 * self.m["dkcap"] * 1e9 / GIB
        return {"raw_gib": raw, "pool_gib": tot, "used_gib": used,
                "unassigned_gib": sum(8 * self.m["dkcap"] * 1e9 / GIB for s in self.arraysite_rows() if not s["array"]),
                "volumes": len(self.d["volumes"]), "hosts": len(self.d["hosts"]), "pools": len(self.d["pools"])}
