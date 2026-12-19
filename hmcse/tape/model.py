"""The virtual tape library: its virtual volumes, categories, constructs,
virtual drives, host attachments, users and events (Hercules extension).

Modelled on an IBM TS7700 (TS7760) cluster: virtual volumes are kept in the
tape volume cache, here a directory of Hercules HET files (one per VOLSER);
256 virtual 3490E drives in 16 virtual control units; volumes belong to
categories (0001-EFFF user, FF00 insert, FF20 damaged), which the hosts use
for scratch and private volumes.

Older models (tape.sh --model, kept once chosen): an IBM 3494 Tape Library
with a Virtual Tape Server B20 (S/390 era: 128 virtual 3490E drives in 8
control units, categories and constructs, no LIBRARY REQUEST, logical WORM,
expire hold, Copy Export or RESTful API), and a manual IBM 3480 Magnetic
Tape Subsystem (S/370 era: 8 drives, no library: a host's mount request
waits for the operator, who mounts the cartridge at the console).

A volume is mounted on one drive of one host (CPC) at a time. The host's
Support Element takes a copy into its own cache at mount and gives it back at
demount (only when it was written), because Hercules cannot share a tape
file between processes.
"""

import hashlib
import os
import re
import secrets
import struct
import subprocess
import time

from ..common import check_password, hash_password
from ..media import utility

MTM = "3957-VEC"                # TS7760 cluster
DRIVES = 256                    # 16 virtual control units x 16 virtual 3490E drives
# What only a TS7700 has: LIBRARY REQUEST, the RESTful API, logical WORM,
# expire time and hold, Copy Export
TS7700_ONLY = {"lireq", "rest", "worm", "expire", "copyexport", "grid"}
MODELS = {
    "ts7760": {"label": "TS7760", "product": "IBM TS7760", "mtm": MTM, "prefix": "TS7760", "drives": 256,
               "device": "3490", "media": "ECCST", "automated": True,
               "features": TS7700_ONLY | {"categories", "constructs", "physical"}},
    "vts": {"label": "3494 VTS B20", "product": "IBM TotalStorage Virtual Tape Server", "mtm": "3494-B20", "prefix": "VTS",
            "drives": 128, "device": "3490", "media": "ECCST", "automated": True,
            "features": {"categories", "constructs", "physical"}},     # Advanced Policy Management: constructs
    "3480": {"label": "3480 Tape Subsystem", "product": "IBM 3480 Magnetic Tape Subsystem", "mtm": "3480-A22",
             "prefix": "3480", "drives": 8, "device": "3480", "media": "CST", "automated": False, "features": set()},
}
FEATURE_NAMES = {"lireq": "LIBRARY REQUEST", "rest": "RESTful API", "worm": "logical WORM", "expire": "expire time or hold",
                 "copyexport": "Copy Export", "categories": "user categories", "constructs": "constructs",
                 "physical": "back-end physical library", "grid": "grid"}
VOLSER_RE = re.compile(r"^[A-Z0-9]{6}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.@#$-]{1,8}$")      # construct names (host: 1-8 characters)
HOST_RE = re.compile(r"^[\x21-\x7e][\x20-\x7e]{0,15}$")
USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.@-]{0,15}$")
CAT_RE = re.compile(r"^[0-9A-F]{4}$")
INSERT, DAMAGED = "FF00", "FF20"
SYSTEM_CATEGORIES = {INSERT: "Insert", DAMAGED: "Damaged"}
CONSTRUCTS = {"sg": "Storage Group", "mc": "Management Class", "sc": "Storage Class", "dc": "Data Class"}
# MI roles (TS7700 predefined roles, simplified)
ROLES = {"admin": "Administrator", "lead": "Lead Operator", "operator": "Operator", "monitor": "Read Only",
         "service": "Service Representative"}
ROLE_CAN = {                     # what each role may change
    "admin": {"volumes", "categories", "constructs", "hosts", "drives", "users", "settings", "service", "library"},
    "lead": {"volumes", "categories", "constructs", "hosts", "drives", "library"},
    "operator": {"volumes", "drives", "library"},      # library: the physical library's cartridges and drives
    "monitor": set(),
    "service": {"service"},      # the TSSC service console (/tssc)
}


class TLError(Exception):
    """A refused request: code (TLnnnnE) and text."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code
        self.text = text


def _h(text: str, n: int) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:n].upper()


def drive_name(i: int) -> str:
    """Drive 0x00-0xFF as the MI shows it: VTD000-VTD0FF (VTD000-VTD00F are
    the drives of virtual control unit CUADD=0, VTD010-VTD01F of CUADD=1...)."""
    return f"VTD{i:03X}"


def volser_range(first: str, last: str = "", count: int = 0) -> list:
    """VOLSERs from first to last (or count of them): the trailing digits count up."""
    first = first.upper()
    if not VOLSER_RE.match(first):
        raise TLError("TL0101E", f"{first} is not a VOLSER (six letters or digits).")
    m = re.match(r"^(.*?)(\d+)$", first)
    if not m:
        if last or count > 1:
            raise TLError("TL0102E", f"A range of volumes needs a VOLSER that ends in digits, not {first}.")
        return [first]
    prefix, digits = m.group(1), m.group(2)
    start = int(digits)
    if last:
        last = last.upper()
        m2 = re.match(r"^(.*?)(\d+)$", last)
        if not VOLSER_RE.match(last) or not m2 or m2.group(1) != prefix or len(m2.group(2)) != len(digits):
            raise TLError("TL0102E", f"{first}-{last} is not a range: both must have the same prefix and number of digits.")
        end = int(m2.group(2))
    else:
        end = start + max(int(count or 1), 1) - 1
    if end < start:
        raise TLError("TL0102E", f"{first}-{last} is not a range: the last volume comes before the first.")
    if end >= 10 ** len(digits):
        raise TLError("TL0102E", f"The range goes past {prefix}{'9' * len(digits)}.")
    if end - start + 1 > 100000:
        raise TLError("TL0103E", "Insert at most 100000 volumes at a time.")
    return [f"{prefix}{n:0{len(digits)}d}" for n in range(start, end + 1)]


class Library:
    """The tape library, kept in the console's configuration ("tl")."""

    def __init__(self, config, data_dir: str, model: str | None = None):
        self.config = config
        self.data_dir = data_dir
        self.listeners = []         # fn(kind, ident) after volumes, drives and hosts change
        d = config.data.setdefault("tl", {})
        model = (model or "").lower() or None
        if model and model not in MODELS:
            raise ValueError(f"The model is one of {', '.join(MODELS)}.")
        if not d.get("serial"):
            self._factory(d, model or "ts7760")
        elif model and model != d.get("model", "ts7760"):
            if d.get("volumes") or d.get("hosts"):
                raise ValueError(f"This tape library is a {MODELS[d.get('model', 'ts7760')]['label']} with volumes or hosts: "
                                 "it keeps its model.")
            d["model"] = model
            d["name"] = f"{MODELS[model]['prefix']}-{d['serial'][2:]}"
            config.save()
        os.makedirs(self.cache_dir, exist_ok=True)
        from .physical import Back
        self.back = Back(self)      # the physical library behind the cluster (TS7700T)

    # ------------------------------------------------------------ factory

    def _factory(self, d: dict, model: str = "ts7760"):
        serial = "78" + "".join(secrets.choice("0123456789ABCDEF") for _ in range(5))
        seq = _h(serial, 5)
        d.update({
            "serial": serial, "name": f"{MODELS[model]['prefix']}-{serial[2:]}", "desc": "", "model": model,
            # the library sequence numbers (distributed and composite library IDs)
            "library_id": seq, "composite_id": _h(serial + "C", 5),
            "installed": time.time(), "cache": "", "cache_gib": 1024,
            "volumes": {}, "drives": {},
            "categories": {"0002": {"name": "SCRATCH", "scratch": True, "private": "000F"},
                           "000F": {"name": "PRIVATE", "scratch": False}},
            "constructs": {k: {} for k in CONSTRUCTS},
            "hosts": {},
            "users": {"admin": {"password": hash_password("admin"), "groups": ["admin"], "state": "active",
                                "must_change": True, "failed": 0}},
            "policy": {"min_length": 8, "max_failures": 15},
            "events": [], "login_message": "",
        })
        self.config.save()

    @property
    def d(self) -> dict:
        return self.config.data["tl"]

    @property
    def model(self) -> str:
        return self.d.get("model", "ts7760")

    @property
    def m(self) -> dict:
        return MODELS[self.model]

    @property
    def drives(self) -> int:
        return self.m["drives"]

    @property
    def cluster_id(self) -> int:
        return int(self.d.get("grid", {}).get("cluster_id", 0))

    def has(self, feature: str) -> bool:
        return feature in self.m["features"]

    def need(self, feature: str):
        if not self.has(feature):
            raise TLError("TL0013E", f"The {self.m['label']} has no {FEATURE_NAMES.get(feature, feature)}.")

    @property
    def cache_dir(self) -> str:
        return self.d.get("cache") or os.path.join(self.data_dir, "cache")

    def save(self):
        self.config.save()

    def notify(self, kind: str, ident: str = ""):
        for fn in list(self.listeners):
            try:
                fn(kind, ident)
            except Exception:       # noqa: BLE001 - a listener must not undo a change
                pass

    def event(self, severity: str, text: str, user: str = ""):
        ev = self.d.setdefault("events", [])
        ev.append({"time": time.time(), "severity": severity, "text": text, "user": user, "id": f"{len(ev) + 1:08d}"})
        del ev[:-1000]
        if severity == "error":     # the TSSC opens a service event for each error
            from .service import open_problem, ref_for
            open_problem(self, ref_for(text), text)

    # ------------------------------------------------------------ volumes

    def vol_file(self, volser: str) -> str:
        return os.path.join(self.cache_dir, f"{volser}.het")

    def _init_file(self, volser: str):
        """A new, standard-labelled volume (VOL1/HDR1 written by hetinit)."""
        path = self.vol_file(volser)
        try:
            tool = utility("hetinit")
        except RuntimeError:
            self.event("error", "TL0104E The Hercules utility hetinit is not installed on the tape library server")
            raise TLError("TL0104E", "The Hercules utility hetinit is not installed on the tape library server.")
        p = subprocess.run([tool, path, volser], capture_output=True, text=True, timeout=60)
        if p.returncode != 0 or not os.path.exists(path):
            self.event("error", f"TL0105E Volume {volser} could not be created in the tape volume cache")
            raise TLError("TL0105E", f"Volume {volser} could not be created: {(p.stdout + p.stderr).strip()[-200:]}")

    def insert(self, first: str, last: str = "", count: int = 0, category: str = INSERT, constructs=None,
               user: str = "") -> list:
        """Insert a range of virtual volumes (MI: Virtual Volumes > Insert)."""
        category = (category or INSERT).upper()
        self._category(category, "insert")
        vols = volser_range(first, last, count)
        exist = [v for v in vols if v in self.d["volumes"]]
        if exist:
            raise TLError("TL0106E", f"Volume {exist[0]} already exists" + (f" (and {len(exist) - 1} more)" if len(exist) > 1 else "") + ".")
        for v in vols:
            self._init_file(v)
            self.d["volumes"][v] = {"category": category, "media": self.m["media"], "created": time.time(), "mounts": 0,
                                    "last_mounted": None, "written": None, "host": None, "drive": None,
                                    **{k: (constructs or {}).get(k, "") for k in CONSTRUCTS}}
        self.event("info", f"Inserted {len(vols)} virtual volume(s) {vols[0]}" + (f"-{vols[-1]}" if len(vols) > 1 else "")
                   + f" in category {category}", user)
        self.save()
        self.notify("volume", vols[0])
        return vols

    def expire_tick(self) -> list:
        """The data of a volume in a scratch category with an expire time is
        deleted when that time has passed (a new, empty volume)."""
        out = []
        now = time.time()
        for v, r in self.d["volumes"].items():
            c = self.d["categories"].get(r["category"], {})
            if not c.get("expire_hours") or not r.get("scratched") or r.get("expired") or r.get("host"):
                continue
            if now >= r["scratched"] + c["expire_hours"] * 3600:
                try:
                    self.back.invalidate(v, r)
                    self._init_file(v)
                except TLError:
                    continue
                r.update(expired=now, worm=False, worm_id=None)
                out.append(v)
        if out:
            self.event("info", f"Expired {len(out)} scratch volume(s) ({out[0]}...): their data was deleted")
            self.save()
            self.notify("volume", out[0])
        return out

    def copy_export(self, volsers, user: str = "") -> tuple[str, bytes]:
        """Copy Export: the volumes, with their categories and constructs, as
        one archive (manifest.json and VOLSER.het each), to take to another
        library (copy_import there). The volumes stay here."""
        import io
        import json
        import tarfile
        self.need("copyexport")
        vols = self._vols(volsers, "Copy Export")
        files = [(v, self.export_file(v)) for v in vols]
        manifest = {"format": "HERC-SE copy export", "library": self.d["name"], "library_id": self.d["library_id"],
                    "created": time.time(), "by": user, "volumes": [
                        {"volser": v, **{k: self.d["volumes"][v].get(k) for k in ("category", "media", "created", "worm", *CONSTRUCTS)}}
                        for v in vols]}
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            data = json.dumps(manifest, indent=1).encode()
            ti = tarfile.TarInfo("manifest.json")
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
            for v, path in files:
                tar.add(path, arcname=f"{v}.het")
        self.event("info", f"Copy Export of {len(vols)} volume(s) ({vols[0]}...)", user)
        self.save()
        name = f"{self.d['name']}-export-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        return name, buf.getvalue()

    def copy_import(self, blob: bytes, user: str = "") -> dict:
        """The volumes of a Copy Export archive, inserted with their
        categories and constructs (a construct or category this library does
        not have is left out, or FF00); volumes it has already are skipped."""
        import io
        import json
        import tarfile
        self.need("copyexport")
        try:
            tar = tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")
            manifest = json.loads(tar.extractfile("manifest.json").read())
            assert manifest.get("format") == "HERC-SE copy export"
        except Exception:       # noqa: BLE001 - not an archive of ours
            raise TLError("TL0140E", "The file is not a Copy Export archive.")
        done, skipped = [], []
        with tar:
            for m in manifest.get("volumes", []):
                v = str(m.get("volser", "")).upper()
                if not VOLSER_RE.match(v) or v in self.d["volumes"]:
                    skipped.append(v)
                    continue
                try:
                    member = tar.getmember(f"{v}.het")
                except KeyError:
                    skipped.append(v)
                    continue
                if not member.isfile():
                    skipped.append(v)
                    continue
                tmp = self.vol_file(v) + ".import"
                with open(tmp, "wb") as f:
                    f.write(tar.extractfile(member).read())
                cat = m.get("category") if m.get("category") in self.d["categories"] or m.get("category") in SYSTEM_CATEGORIES else INSERT
                cons = {k: m.get(k) for k in CONSTRUCTS if m.get(k) and m.get(k) in self.d["constructs"][k]}
                try:
                    self.import_volume(tmp, v, cat, cons, user, source=f"Copy Export of {manifest.get('library', '?')}")
                    if m.get("worm"):
                        self.d["volumes"][v]["worm"] = True
                    done.append(v)
                except TLError:
                    skipped.append(v)
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
        self.save()
        return {"imported": done, "skipped": skipped, "from": manifest.get("library")}

    def import_volume(self, path: str, volser: str = "", category: str = INSERT, constructs=None,
                      user: str = "", source: str = "") -> str:
        """A virtual volume made of a tape file (AWS or HET), moved from path
        into the cache: its VOLSER is the one given or its VOL1 label's."""
        from .tapefile import describe
        try:
            t = describe(path)
        except (ValueError, OSError) as e:
            raise TLError("TL0120E", f"{source or 'The file'} is not a tape: {e}.")
        volser = (volser or t["volser"] or "").upper()
        if not volser:
            raise TLError("TL0121E", f"{source or 'The tape'} has no VOL1 label: give its VOLSER.")
        if not VOLSER_RE.match(volser):
            raise TLError("TL0101E", f"{volser} is not a VOLSER (six letters or digits).")
        if t["volser"] and t["volser"].upper() != volser:
            raise TLError("TL0122E", f"The tape's VOL1 label says {t['volser']}, not {volser}.")
        if volser in self.d["volumes"]:
            raise TLError("TL0106E", f"Volume {volser} already exists.")
        category = (category or INSERT).upper()
        self._category(category, "insert")
        os.replace(path, self.vol_file(volser))
        self.d["volumes"][volser] = {"category": category, "media": self.m["media"], "created": time.time(), "mounts": 0,
                                     "last_mounted": None, "written": time.time(), "host": None, "drive": None,
                                     "imported": source or True, **{k: (constructs or {}).get(k, "") for k in CONSTRUCTS}}
        self.event("info", f"Imported virtual volume {volser} ({t['blocks']} blocks"
                   + (f", from {source}" if source else "") + f") in category {category}", user)
        self.save()
        self.notify("volume", volser)
        return volser

    def export_file(self, volser: str, hid: str | None = None) -> str:
        """The file to copy a virtual volume out from: its cache copy, or its
        tape copy when it was migrated. Not while another host has it
        mounted (what that host writes is not back yet)."""
        volser = (volser or "").upper()
        r = self.d["volumes"].get(volser)
        if not r:
            raise TLError("TL0107E", f"There is no volume {volser}.")
        if r.get("host") and r["host"] != hid:
            raise TLError("TL0505E", f"Volume {volser} is mounted on {self.d['hosts'].get(r['host'], {}).get('name', '?')} "
                                     f"drive {drive_name(r['drive'])}: what it writes is not in the library yet.")
        if r.get("migrated"):
            c = (r.get("tape") or {}).get("cartridge", "")
            path = os.path.join(self.back.cart_dir(c), f"{volser}.het")
        else:
            path = self.vol_file(volser)
        if not os.path.isfile(path):
            raise TLError("TL0512E", f"Volume {volser} has no file in the tape volume cache.")
        return path

    def vol_row(self, volser: str) -> dict:
        v = self.d["volumes"][volser]
        try:
            size = os.path.getsize(self.vol_file(volser))
        except OSError:
            size = 0
        cat = v["category"]
        res = self.back.residency(v)
        return {"volser": volser, **v, "size": size or (v.get("tape") or {}).get("size", 0), "category_name": self.category_name(cat),
                "drive_name": drive_name(v["drive"]) if v.get("drive") is not None else None,
                "host_name": self.d["hosts"].get(v.get("host") or "", {}).get("name"),
                "storage": res, "pvol": (v.get("tape") or {}).get("cartridge"), "held_until": self.held(v) or None,
                "state": "Mounted" if v.get("host") else ("Damaged" if cat == DAMAGED else res)}

    def _vols(self, volsers, what: str) -> list:
        out = []
        for v in volsers:
            v = str(v).upper()
            if v not in self.d["volumes"]:
                raise TLError("TL0107E", f"{what}: there is no volume {v}.")
            out.append(v)
        if not out:
            raise TLError("TL0108E", f"{what}: give the volumes.")
        return out

    def held(self, r: dict) -> float:
        """Until when a volume is held (expire hold of its scratch category), or 0."""
        c = self.d["categories"].get(r["category"], {})
        if c.get("expire_hold") and r.get("scratched") and not r.get("expired"):
            until = r["scratched"] + c["expire_hours"] * 3600
            return until if until > time.time() else 0
        return 0

    def _not_held(self, v: str, what: str):
        until = self.held(self.d["volumes"][v])
        if until:
            raise TLError("TL0131E", f"{what}: volume {v} is held until {time.strftime('%Y-%m-%d %H:%M', time.localtime(until))} "
                                     f"(expire hold of category {self.d['volumes'][v]['category']}).")

    def set_category(self, volsers, category: str, user: str = "") -> list:
        category = category.upper()
        self._category(category, "modify")
        vols = self._vols(volsers, "Modify category")
        for v in vols:
            self._not_held(v, "Modify category")
        for v in vols:
            r = self.d["volumes"][v]
            if self.d["categories"].get(category, {}).get("scratch") and category != r["category"]:
                r["scratched"], r["expired"] = time.time(), None     # its expire time starts
            self.d["volumes"][v]["category"] = category
        self.event("info", f"Moved {len(vols)} volume(s) ({vols[0]}...) to category {category}", user)
        self.save()
        self.notify("volume", vols[0])
        return vols

    def set_constructs(self, volsers, constructs: dict, user: str = "") -> list:
        vols = self._vols(volsers, "Modify constructs")
        for k, name in (constructs or {}).items():
            if k not in CONSTRUCTS:
                raise TLError("TL0109E", f"{k} is not a construct (sg, mc, sc, dc).")
            if name and name not in self.d["constructs"][k]:
                raise TLError("TL0110E", f"There is no {CONSTRUCTS[k]} {name}.")
        for v in vols:
            self.d["volumes"][v].update({k: n for k, n in constructs.items()})
        self.save()
        self.notify("volume", vols[0])
        return vols

    def delete(self, volsers, user: str = "", force: bool = False) -> list:
        """Delete (eject) virtual volumes: only volumes of the insert category or
        a scratch category, unless forced, and never a mounted one."""
        vols = self._vols(volsers, "Delete")
        for v in vols:
            r = self.d["volumes"][v]
            if r.get("host"):
                raise TLError("TL0111E", f"Volume {v} is mounted on {self.d['hosts'].get(r['host'], {}).get('name', '?')} "
                                         f"drive {drive_name(r['drive'])}.")
            self._not_held(v, "Delete")
            if not force and r["category"] != INSERT and not self.d["categories"].get(r["category"], {}).get("scratch"):
                raise TLError("TL0112E", f"Volume {v} is in category {r['category']} ({self.category_name(r['category'])}), "
                                         "not insert or scratch: its data would be lost. Move it to a scratch category first.")
        for v in vols:
            self.back.invalidate(v, self.d["volumes"][v])
            del self.d["volumes"][v]
            try:
                os.remove(self.vol_file(v))
            except OSError:
                pass
        self.event("info", f"Deleted {len(vols)} virtual volume(s) ({vols[0]}...)", user)
        self.save()
        self.notify("volume", vols[0])
        return vols

    # --------------------------------------------------------- categories

    def category_name(self, cat: str) -> str:
        return SYSTEM_CATEGORIES.get(cat) or self.d["categories"].get(cat, {}).get("name") or "-"

    def _category(self, cat: str, what: str):
        if not CAT_RE.match(cat or ""):
            raise TLError("TL0201E", f"{cat} is not a category (four hexadecimal digits).")
        if cat not in SYSTEM_CATEGORIES and cat not in self.d["categories"]:
            raise TLError("TL0202E", f"Category {cat} is not defined (Virtual > Categories).")
        if what == "modify" and cat == INSERT:
            raise TLError("TL0203E", "Volumes cannot be moved back to the insert category.")

    def set_category_def(self, cat: str, name: str, scratch: bool, private: str = "", expire_hours=0,
                         expire_hold: bool = False) -> list:
        """expire_hours (a scratch category): a volume returned to it keeps
        its data that long, then the data is deleted; with expire_hold it is
        neither mounted as scratch nor moved nor deleted before."""
        cat = cat.upper()
        if not CAT_RE.match(cat) or not 0x0001 <= int(cat, 16) <= 0xEFFF:
            raise TLError("TL0204E", "A user category is 0001-EFFF.")
        if private and (not CAT_RE.match(private.upper()) or private.upper() == cat):
            raise TLError("TL0205E", "The private category of a scratch category is another category, four hexadecimal digits.")
        try:
            hours = float(expire_hours or 0)
            assert 0 <= hours <= 32767
        except (TypeError, ValueError, AssertionError):
            raise TLError("TL0207E", "The expire time is 0-32767 hours.")
        self.need("categories")
        if hours or expire_hold:
            self.need("expire")
        if (hours or expire_hold) and not scratch:
            raise TLError("TL0208E", "An expire time and expire hold are for a scratch category.")
        if expire_hold and not hours:
            raise TLError("TL0208E", "Expire hold needs an expire time.")
        self.d["categories"][cat] = {"name": (name or "")[:16].upper(), "scratch": bool(scratch),
                                     **({"private": private.upper()} if scratch and private else {}),
                                     **({"expire_hours": hours, "expire_hold": bool(expire_hold)} if hours else {})}
        self.save()
        self.notify("category", cat)
        return [cat]

    def rm_category(self, cat: str) -> list:
        cat = cat.upper()
        if cat not in self.d["categories"]:
            raise TLError("TL0202E", f"Category {cat} is not defined.")
        n = sum(1 for v in self.d["volumes"].values() if v["category"] == cat)
        if n:
            raise TLError("TL0206E", f"Category {cat} has {n} volume(s); move them first.")
        del self.d["categories"][cat]
        self.save()
        self.notify("category", cat)
        return [cat]

    # --------------------------------------------------------- constructs

    def set_construct(self, kind: str, name: str, desc: str = "", partition: str = "", worm: bool = False,
                      copy: str = "") -> list:
        """partition: of a storage class, the tape partition of its volumes
        (CP0: cache only; CP1-CP7: premigrated to the physical library)."""
        if kind not in CONSTRUCTS:
            raise TLError("TL0109E", f"{kind} is not a construct (sg, mc, sc, dc).")
        self.need("constructs")
        if worm:
            self.need("worm")
        name = (name or "").upper()
        if not NAME_RE.match(name):
            raise TLError("TL0301E", "A construct name is 1-8 letters, digits and _ . @ # $ -.")
        partition = (partition or "").upper()
        if partition and (kind != "sc" or not re.match(r"^CP[0-7]$", partition)):
            raise TLError("TL0303E", "A storage class's tape partition is CP0 (cache only) to CP7.")
        if worm and kind != "dc":
            raise TLError("TL0304E", "Logical WORM is an attribute of a data class.")
        copy = (copy or "").upper()
        if copy and (kind != "mc" or copy not in ("RUN", "DEFERRED", "NOCOPY")):
            raise TLError("TL0305E", "A management class's copy mode is RUN, DEFERRED or NOCOPY.")
        self.d["constructs"][kind][name] = {"desc": (desc or "")[:70], **({"partition": partition} if partition else {}),
                                            **({"worm": True} if worm else {}), **({"copy": copy} if copy else {})}
        self.save()
        self.notify("construct", name)
        return [name]

    def rm_construct(self, kind: str, name: str) -> list:
        name = (name or "").upper()
        if name not in self.d["constructs"].get(kind, {}):
            raise TLError("TL0110E", f"There is no {CONSTRUCTS.get(kind, kind)} {name}.")
        if any(v.get(kind) == name for v in self.d["volumes"].values()):
            raise TLError("TL0302E", f"Volumes use {CONSTRUCTS[kind]} {name}.")
        del self.d["constructs"][kind][name]
        self.save()
        self.notify("construct", name)
        return [name]

    # ------------------------------------------------------------- hosts

    def mkhost(self, name: str, desc: str = "") -> str:
        if not HOST_RE.match(name or ""):
            raise TLError("TL0401E", "A host name is 1-16 printable characters.")
        if any(h["name"].upper() == name.upper() for h in self.d["hosts"].values()):
            raise TLError("TL0402E", f"There is already a host {name}.")
        n = 0
        while str(n) in self.d["hosts"]:
            n += 1
        self.d["hosts"][str(n)] = {"name": name, "desc": (desc or "")[:64], "key": secrets.token_urlsafe(24),
                                   "created": time.time()}
        self.save()
        self.notify("host", str(n))
        return str(n)

    def rmhost(self, hid: str):
        if hid not in self.d["hosts"]:
            raise TLError("TL0403E", f"There is no host {hid}.")
        held = [v for v, r in self.d["volumes"].items() if r.get("host") == hid]
        if held:
            raise TLError("TL0404E", f"Host {self.d['hosts'][hid]['name']} has volume {held[0]} mounted; "
                                     "release its drives first (Virtual Tape Drives).")
        del self.d["hosts"][hid]
        self.save()
        self.notify("host", hid)

    def newkey(self, hid: str):
        if hid not in self.d["hosts"]:
            raise TLError("TL0403E", f"There is no host {hid}.")
        self.d["hosts"][hid]["key"] = secrets.token_urlsafe(24)
        self.save()
        self.notify("host", hid)

    def host_by_key(self, key: str):
        for k, h in self.d["hosts"].items():
            if key and secrets.compare_digest(h.get("key", ""), key):
                return k, h
        return None, None

    # ------------------------------------------------- mounts and demounts

    def drive_rows(self) -> list:
        out = []
        for i in range(self.drives):
            r = self.d["drives"].get(str(i)) or {}
            out.append({"id": i, "name": drive_name(i), "cuadd": f"{i >> 4:X}", "unitadd": f"{i & 15:02X}",
                        "devnum": self.d.get("devnums", {}).get(str(i), ""),
                        "volume": r.get("volume"), "host": r.get("host"),
                        "host_name": self.d["hosts"].get(r.get("host") or "", {}).get("name"),
                        "since": r.get("since"), "scratch": r.get("scratch", False),
                        "previous": self.d.get("drive_prev", {}).get(str(i)),
                        "state": "Mounted" if r.get("volume") else "Ready"})
        return out

    def _drive(self, drive) -> int:
        try:
            i = int(drive, 16) if isinstance(drive, str) and "/" not in drive else int(drive)
        except (TypeError, ValueError):
            i = -1
        if isinstance(drive, str) and drive.upper().startswith("VTD"):
            try:
                i = int(drive[3:], 16)
            except ValueError:
                i = -1
        elif isinstance(drive, str) and "/" in drive:
            cu, ua = drive.split("/", 1)
            try:
                i = int(cu, 16) * 16 + int(ua, 16)
            except ValueError:
                i = -1
        if not 0 <= i < self.drives:
            raise TLError("TL0501E", f"{drive} is not a drive of this library (VTD000-{drive_name(self.drives - 1)}, "
                                     f"00-{self.drives - 1:02X}, or CU/UA such as 0/03).")
        return i

    def set_cluster_state(self, state: str, user: str = "") -> str:
        """Cluster Summary > Actions > Cluster State: online, or service
        preparation (no new mounts; the ones there stay until demounted)."""
        if state not in ("online", "service"):
            raise TLError("TL0802E", "The cluster state is online or service.")
        self.d["cluster_state"] = state
        self.event("warning" if state == "service" else "info",
                   "Cluster placed in service preparation: no new mounts" if state == "service"
                   else "Cluster brought online from service", user)
        self.save()
        self.notify("cluster", state)
        return state

    def assign_devnums(self, drives, first: str) -> list:
        """Label drives with the host device numbers they are defined as
        (MI: Assign Host Device Numbers): first for the first drive, counting up."""
        first = (first or "").strip().upper()
        idx = sorted(self._drive(x) for x in drives)
        if not idx:
            raise TLError("TL0510E", "Select the drives.")
        labels = self.d.setdefault("devnums", {})
        if not first:
            for i in idx:
                labels.pop(str(i), None)
        else:
            if not re.match(r"^[0-9A-F]{1,4}$", first):
                raise TLError("TL0511E", "A device number is 1-4 hexadecimal digits.")
            n = int(first, 16)
            if n + len(idx) - 1 > 0xFFFF:
                raise TLError("TL0511E", "The device numbers go past FFFF.")
            for k, i in enumerate(idx):
                labels[str(i)] = f"{n + k:04X}"
        self.save()
        self.notify("drive", str(idx[0]))
        return [drive_name(i) for i in idx]

    # ----------------------------------------- manual library (3480): requests

    @property
    def requests(self) -> list:
        return self.d.setdefault("mount_requests", [])

    def mount_request(self, hid: str, drive, volser: str = "", scratch: str = "") -> dict:
        """A host's mount request on a manual tape subsystem: it waits for the
        operator, who mounts a cartridge on the drive at the console."""
        h = self.d["hosts"].get(hid)
        if not h:
            raise TLError("TL0403E", f"There is no host {hid}.")
        i = self._drive(drive)
        want = (volser or "").upper() or "SCRTCH"
        for r in self.requests:
            if r["drive"] == i and r["host"] == hid:
                r.update(volser=want, time=time.time())
                break
        else:
            self.requests.append({"id": secrets.token_hex(4), "host": hid, "drive": i, "volser": want, "time": time.time()})
        self.event("info", f"Mount request from {h['name']}: {want} on {drive_name(i)} (for the operator)")
        self.save()
        self.notify("request", str(i))
        return {"pending": True, "drive": drive_name(i), "volser": want}

    def request_rows(self) -> list:
        return [dict(r, drive_name=drive_name(r["drive"]), host_name=self.d["hosts"].get(r["host"], {}).get("name"))
                for r in self.requests]

    def cancel_request(self, rid: str, user: str = "") -> list:
        before = len(self.requests)
        self.d["mount_requests"] = [r for r in self.requests if r["id"] != rid]
        if len(self.requests) == before:
            raise TLError("TL0513E", f"There is no mount request {rid}.")
        self.event("info", "A mount request was cancelled by the operator", user)
        self.save()
        self.notify("request", "")
        return self.request_rows()

    def mount(self, hid: str, drive, volser: str = "", scratch: str = "", user: str = "") -> dict:
        """Mount a volume on a drive of a host: a specific VOLSER, or a scratch
        volume of a scratch category. Returns the volume's row."""
        h = self.d["hosts"].get(hid)
        if not h:
            raise TLError("TL0403E", f"There is no host {hid}.")
        if self.d.get("cluster_state", "online") != "online":
            raise TLError("TL0801E", "The cluster is in service preparation: it takes no new mounts.")
        i = self._drive(drive)
        cur = self.d["drives"].get(str(i)) or {}
        if cur.get("volume"):
            if cur.get("host") == hid and cur["volume"] == (volser or "").upper():
                return self.vol_row(cur["volume"])          # mounted already (a retry)
            raise TLError("TL0502E", f"Drive {drive_name(i)} has volume {cur['volume']} mounted "
                                     f"({self.d['hosts'].get(cur.get('host') or '', {}).get('name', '?')}).")
        fresh = False
        if scratch:
            cat = scratch.upper()
            c = self.d["categories"].get(cat)
            if not c or not c.get("scratch"):
                raise TLError("TL0503E", f"Category {cat} is not a scratch category.")
            me = self.cluster_id        # in a grid: a volume this cluster owns
            free = sorted((r.get("last_mounted") or 0, r["created"], v) for v, r in self.d["volumes"].items()
                          if r["category"] == cat and not r.get("host") and not self.held(r) and r.get("owner", me) == me)
            if not free:
                raise TLError("TL0504E", f"There is no scratch volume in category {cat}: insert volumes or return "
                                         "volumes to scratch.")
            volser = free[0][2]
            fresh = True
        else:
            volser = (volser or "").upper()
            if volser not in self.d["volumes"]:
                raise TLError("TL0107E", f"There is no volume {volser}.")
        r = self.d["volumes"][volser]
        if r.get("host"):
            raise TLError("TL0505E", f"Volume {volser} is mounted on {self.d['hosts'].get(r['host'], {}).get('name', '?')} "
                                     f"drive {drive_name(r['drive'])}.")
        if r["category"] == DAMAGED:
            raise TLError("TL0506E", f"Volume {volser} is in the damaged category (FF20).")
        if r.get("owner", self.cluster_id) != self.cluster_id:
            raise TLError("TL0601E", f"Volume {volser} is owned by cluster {r['owner']} of the grid.")
        if fresh:
            # a scratch mount gets an empty, newly labelled volume (as the TS7700
            # does not recall a scratch volume's old data), in the private category
            self.back.invalidate(volser, r)
            self._init_file(volser)
            # a data class with logical WORM makes the volume WORM from this mount on
            dc = self.d["constructs"]["dc"].get(r.get("dc") or "", {})
            r.update(worm=bool(dc.get("worm")), worm_id=secrets.token_hex(8) if dc.get("worm") else None,
                     scratched=None, expired=None, written=None)
            r["category"] = self.d["categories"][scratch.upper()].get("private") or "000F"
            if r["category"] not in self.d["categories"]:
                r["category"] = "000F" if "000F" in self.d["categories"] else scratch.upper()
        elif r.get("migrated"):
            try:
                self.back.recall(volser, user or h["name"])     # from its cartridge, before the host gets it
            except TLError:
                self.save()
                raise
        r.update(host=hid, drive=i, mounts=r.get("mounts", 0) + 1, last_mounted=time.time())
        self.d["drives"][str(i)] = {"volume": volser, "host": hid, "since": time.time(), "scratch": fresh}
        if self.d.get("mount_requests"):        # a manual subsystem: the operator answered the host's request
            self.d["mount_requests"] = [q for q in self.requests if not (q["drive"] == i and q["host"] == hid)]
        self.event("info", f"Volume {volser} mounted on drive {drive_name(i)} for {h['name']}"
                   + (" (scratch mount)" if fresh else ""), user or h["name"])
        self.save()
        self.notify("drive", str(i))
        return self.vol_row(volser)

    def demount(self, hid: str, drive, volser: str = "", user: str = "", forced: bool = False) -> str:
        i = self._drive(drive)
        cur = self.d["drives"].get(str(i)) or {}
        if not cur.get("volume"):
            return ""
        if hid is not None and cur.get("host") != hid:
            raise TLError("TL0507E", f"Drive {drive_name(i)} is not mounted for this host.")
        if volser and volser.upper() != cur["volume"]:
            raise TLError("TL0508E", f"Drive {drive_name(i)} has {cur['volume']}, not {volser.upper()}.")
        v = cur["volume"]
        r = self.d["volumes"].get(v)
        if r:
            r.update(host=None, drive=None)
        self.d.setdefault("drive_prev", {})[str(i)] = v
        hname = self.d["hosts"].get(cur.get("host") or "", {}).get("name", "?")
        del self.d["drives"][str(i)]
        self.event("warning" if forced else "info", f"Volume {v} demounted from drive {drive_name(i)} ({hname})"
                   + (" by the library operator: changes the host made since the mount are lost" if forced else ""),
                   user or hname)
        self.save()
        self.notify("drive", str(i))
        return v

    def written(self, hid: str, volser: str, data_path: str):
        """The host gives back a volume it wrote: replace the cache copy."""
        r = self.d["volumes"].get(volser)
        if not r or r.get("host") != hid:
            raise TLError("TL0509E", f"Volume {volser} is not mounted for this host.")
        if r.get("worm") and r.get("written"):
            # logical WORM: what was written stays; data may only be added after it
            old = self.vol_file(volser)
            from .tapefile import kept_end
            try:
                keep = kept_end(old)
            except (OSError, struct.error):
                keep = os.path.getsize(old)
            if not _starts_with(data_path, old, keep):
                os.remove(data_path)
                self.event("error", f"TL0130E Volume {volser} is WORM (logical WORM, data class {r.get('dc')}): what the host "
                                    "wrote over its data was refused; the volume keeps its data")
                self.save()
                return False
        os.replace(data_path, self.vol_file(volser))
        self.back.invalidate(volser, r)         # the tape copy is old now: premigrated again
        r["written"] = time.time()
        self.save()

    def release_host(self, hid: str, user: str = "") -> list:
        """Demount every volume a host holds (its SE started again, or asked)."""
        out = []
        for k, r in list(self.d["drives"].items()):
            if r.get("host") == hid:
                out.append(self.demount(hid, int(k), user=user))
        return out

    def host_view(self, hid: str) -> dict:
        h = self.d["hosts"][hid]
        mounted = [dict(drive=int(k), drive_name=drive_name(int(k)), **r) for k, r in sorted(self.d["drives"].items(),
                                                                                             key=lambda x: int(x[0]))
                   if r.get("host") == hid]
        cats = {c: {"name": x.get("name"), "scratch": x.get("scratch", False),
                    "free": sum(1 for v in self.d["volumes"].values() if v["category"] == c and not v.get("host"))}
                for c, x in self.d["categories"].items()}
        return {"cluster_state": self.d.get("cluster_state", "online"),
                "library": self.d["name"], "library_id": self.d["library_id"], "composite_id": self.d["composite_id"],
                "mtm": self.m["mtm"], "serial": self.d["serial"], "model": self.model, "product": self.m["product"],
                "device": self.m["device"], "automated": self.m["automated"],
                "host": {"id": hid, "name": h["name"]}, "drives": self.drives, "mounted": mounted, "categories": cats,
                "volumes": len(self.d["volumes"])}

    # ------------------------------------------------------------- users

    def login(self, user: str, password: str):
        u = self.d["users"].get(user)
        if not u:
            return None, "TL0001E The user name or password is not valid."
        if u["state"] == "locked":
            return None, "TL0002E The user account is locked; an administrator can unlock it."
        if not check_password(password, u["password"]):
            u["failed"] = u.get("failed", 0) + 1
            if u["failed"] >= self.d["policy"]["max_failures"]:
                u["state"] = "locked"
                self.event("warning", f"User {user} locked after {u['failed']} failed logins")
            self.save()
            return None, "TL0001E The user name or password is not valid."
        u["failed"] = 0
        u["last_login"] = time.time()
        self.save()
        return u, ""

    def check_new_password(self, pw: str, user: str):
        if len(pw) < self.d["policy"]["min_length"] or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
            raise TLError("TL0003E", f"A password has at least {self.d['policy']['min_length']} characters, "
                                     "with letters and at least one digit.")
        if pw == user:
            raise TLError("TL0003E", "A password cannot be the user name.")

    def chpass_self(self, name: str, old: str, new: str):
        u = self.d["users"].get(name)
        if not u or not check_password(old, u["password"]):
            raise TLError("TL0001E", "The current password is not correct.")
        if new == old:
            raise TLError("TL0003E", "The new password must differ from the current one.")
        self.check_new_password(new, name)
        u["password"] = hash_password(new)
        u["must_change"] = False
        self.save()

    def mkuser(self, name: str, pw: str, role: str):
        if not USER_RE.match(name or ""):
            raise TLError("TL0004E", "A user name is 1-16 letters, digits and _ . @ -, starting with a letter.")
        if name in self.d["users"]:
            raise TLError("TL0005E", f"User {name} already exists.")
        if role not in ROLES:
            raise TLError("TL0006E", f"The role is one of {', '.join(ROLES)}.")
        self.check_new_password(pw or "", name)
        self.d["users"][name] = {"password": hash_password(pw), "groups": [role], "state": "active",
                                 "must_change": True, "failed": 0}
        self.save()

    def chuser(self, name: str, pw: str = "", role: str = "", lock=None, by: str = ""):
        u = self.d["users"].get(name)
        if not u:
            raise TLError("TL0007E", f"User {name} does not exist.")
        if role:
            if role not in ROLES:
                raise TLError("TL0006E", f"The role is one of {', '.join(ROLES)}.")
            if name == by and role != "admin" and "admin" in u["groups"]:
                raise TLError("TL0008E", "You cannot take the Administrator role away from yourself.")
            u["groups"] = [role]
        if pw:
            self.check_new_password(pw, name)
            u["password"] = hash_password(pw)
            u["must_change"] = name != by
        if lock is not None:
            if name == by and lock:
                raise TLError("TL0008E", "You cannot lock yourself.")
            u["state"] = "locked" if lock else "active"
            u["failed"] = 0
        self.save()

    def rmuser(self, name: str, by: str):
        if name not in self.d["users"]:
            raise TLError("TL0007E", f"User {name} does not exist.")
        if name == by:
            raise TLError("TL0008E", "You cannot delete yourself.")
        if "admin" in self.d["users"][name]["groups"] and sum(
                1 for u in self.d["users"].values() if "admin" in u["groups"]) == 1:
            raise TLError("TL0008E", "The last Administrator cannot be deleted.")
        del self.d["users"][name]
        self.save()

    # ----------------------------------------------------------- summary

    def summary(self) -> dict:
        vols = self.d["volumes"]
        used = 0
        for v in vols:
            try:
                used += os.path.getsize(self.vol_file(v))
            except OSError:
                pass
        by_cat = {}
        for r in vols.values():
            by_cat[r["category"]] = by_cat.get(r["category"], 0) + 1
        return {"volumes": len(vols), "mounted": sum(1 for r in vols.values() if r.get("host")),
                "cache_used": used, "cache_size": self.d.get("cache_gib", 1024) << 30, "by_category": by_cat,
                "scratch": sum(n for c, n in by_cat.items() if self.d["categories"].get(c, {}).get("scratch")),
                "hosts": len(self.d["hosts"]), "drives_in_use": len(self.d["drives"]),
                "premigration_queue": len(self.back.queue()),
                "migrated": sum(1 for r in vols.values() if r.get("migrated")),
                "premigrated": sum(1 for r in vols.values() if r.get("tape") and not r.get("migrated"))}


# ------------------------------------------------------- host console request
#
# The LIBRARY REQUEST (LI REQ) host console command: a library name and 1-4
# keywords of up to 8 characters; the answer is the lines of a multiline
# CBR1280I message. The keywords and the layout of the answers here are
# HERC-SE's own, after the TS7700's.

REQUEST_HELP = [
    ("STATUS", "the cluster's state, drives, volumes and cache (STATUS,GRID: the same, for the grid of one cluster)"),
    ("LVOL", "LVOL,volser: one virtual volume"),
    ("CACHE", "the tape volume cache's use"),
    ("SETTING", "the cluster's settings"),
    ("DRIVES", "the virtual drives in use"),
    ("CATS", "the categories and their volumes"),
    ("PDRIVE", "the physical drives of the back-end tape library"),
    ("RECALLQ", "the recall queue and the recalls"),
    ("PVOL", "PVOL,volser: one physical volume (cartridge) of the back end"),
    ("HELP", "this list"),
]


def _request(lib: "Library", keywords: list, host: str | None = None) -> list:
    kw = [str(k).strip().upper() for k in keywords if str(k).strip()]
    if not 1 <= len(kw) <= 4 or any(len(k) > 8 for k in kw):
        raise TLError("TL0701E", "A library request has 1-4 keywords of up to 8 characters.")
    d, s = lib.d, lib.summary()
    head = [f"LIBRARY REQUEST {','.join(kw)} - {d['name']} (distributed library {d['library_id']}, composite "
            f"library {d['composite_id']})"]
    k = kw[0]
    if k == "STATUS":
        mounted = len(d["drives"])
        g = getattr(lib, "grid", None)
        gv = g.view() if g is not None and g.active else None
        grid_lines = [] if not gv or len(kw) < 2 or kw[1] != "GRID" else [
            f"CLUSTER {c['cluster_id']}: {c['name']:<16} {c.get('library_id') or '':<6} "
            + ("THIS CLUSTER" if c.get("self") else ("ONLINE" if c["reachable"] else "UNREACHABLE")
               + (f"  COPY QUEUE: {c['queue']}" if c.get("queue") is not None else "")
               + ("  OWNERSHIP TAKEOVER MODE" if c.get("takeover") else ""))
            + f"  OWNS {c['owned']} VOLUMES" for c in gv["clusters"]]
        return head + [
            f"CLUSTER STATE: {'ONLINE' if d.get('cluster_state', 'online') == 'online' else 'SERVICE PREP'}"
            + (("        GRID: ONE CLUSTER" if not gv else f"        GRID: {len(gv['clusters'])} CLUSTERS")
               if len(kw) > 1 and kw[1] == "GRID" else ""),
            *grid_lines,
            f"VIRTUAL DRIVES: {lib.drives:>4}  IN USE: {mounted:>4}  HOSTS ATTACHED: {s['hosts']:>3}",
            f"VIRTUAL VOLUMES: {s['volumes']:>7}  SCRATCH: {s['scratch']:>7}  MOUNTED: {s['mounted']:>4}",
            f"CACHE USED: {s['cache_used'] / (1 << 30):10.2f} GIB OF {s['cache_size'] / (1 << 30):10.2f} GIB",
            "COPY QUEUE: 0  RECALL QUEUE: 0  BACK-END TAPE: " + (f"{lib.back.d['name']} PREMIGRATION QUEUE: "
                                                                  f"{s['premigration_queue']}" if lib.back.on else "NONE")]
    if k == "LVOL":
        if len(kw) < 2:
            raise TLError("TL0702E", "LVOL needs a VOLSER: LVOL,volser.")
        v = kw[1]
        if v not in d["volumes"]:
            return head + [f"VOLUME {v} IS NOT IN THIS LIBRARY"]
        r = lib.vol_row(v)
        return head + [
            f"VOLSER: {v}   MEDIA: {r['media']}   CATEGORY: {r['category']} ({r['category_name']})",
            f"STATE: {r['state'].upper()}" + (f" ON {r['drive_name']} FOR {r['host_name']}" if r.get("host") else ""),
            f"SIZE: {r['size']} BYTES   RESIDENT IN CACHE: {'NO' if r.get('migrated') else 'YES'}   STORAGE: {r['storage'].upper()}",
            f"PHYSICAL VOLUME: {r['pvol'] or '-'}   TAPE PARTITION: {lib.back.partition(r) if lib.back.on else '-'}",
            f"MOUNTS: {r['mounts']}   LAST MOUNTED: {_ts(r['last_mounted'])}   LAST WRITTEN: {_ts(r['written'])}",
            "CONSTRUCTS: SG=" + (r.get("sg") or "-") + " MC=" + (r.get("mc") or "-") + " SC=" + (r.get("sc") or "-")
            + " DC=" + (r.get("dc") or "-")]
    if k == "CACHE":
        pct = 100 * s["cache_used"] / s["cache_size"] if s["cache_size"] else 0
        return head + [f"CACHE SIZE: {s['cache_size'] / (1 << 30):.2f} GIB   USED: {s['cache_used']} BYTES ({pct:.3f}%)",
                       f"VOLUMES IN CACHE: {s['volumes'] - s['migrated']}   PREMIGRATED: {s['premigrated']}   MIGRATED: {s['migrated']}",
                       f"PREMIGRATION QUEUE: {s['premigration_queue']}" + ("" if lib.back.on else " (NO BACK-END TAPE)")]
    if k == "SETTING":
        return head + [f"LOGOUT TIME: {d.get('logout_minutes', 30)} MIN   CACHE SIZE SETTING: {d.get('cache_gib', 1024)} GIB",
                       "SCRATCH CATEGORIES: " + (", ".join(f"{c}->{x.get('private', '000F')}" for c, x in sorted(
                           d["categories"].items()) if x.get("scratch")) or "NONE"),
                       f"HOST ATTACHMENTS: {len(d['hosts'])}"]
    if k == "DRIVES":
        rows = [f"{drive_name(int(i))} {r['volume']} {d['hosts'].get(r.get('host') or '', {}).get('name', '?')}"
                for i, r in sorted(d["drives"].items(), key=lambda x: int(x[0]))]
        return head + [f"DRIVES IN USE: {len(rows)}"] + rows[:50]
    if k == "CATS":
        return head + [f"{c} {lib.category_name(c):<16} {'SCRATCH' if (d['categories'].get(c) or {}).get('scratch') else '':<8} "
                       f"VOLUMES: {n}" for c, n in sorted(s["by_category"].items())]
    if k in ("PDRIVE", "RECALLQ", "PVOL") and not lib.back.on:
        return head + ["THIS CLUSTER HAS NO BACK-END TAPE: " + {"PDRIVE": "NO PHYSICAL DRIVES", "RECALLQ": "NO RECALLS",
                                                               "PVOL": "NO PHYSICAL VOLUMES"}[k]]
    if k == "PDRIVE":
        b = lib.back.rows()
        return head + [f"PHYSICAL LIBRARY {b['name']}   DRIVES: {len(b['drives'])}"] + [
            f"DRIVE {x['id'] + 1:<3} {x['serial']:<9} {x['state'].upper():<8} {x['cartridge'] or '-':<7} MOUNTS: {x['mounts']}"
            for x in b["drives"]]
    if k == "RECALLQ":
        return head + ["RECALL QUEUE: 0 (RECALLS ARE DONE AT MOUNT)",
                       f"RECALLS SINCE INSTALL: {lib.back.d.get('recalls', 0)}   MIGRATED VOLUMES: {s['migrated']}"]
    if k == "PVOL":
        if len(kw) < 2:
            raise TLError("TL0702E", "PVOL needs a VOLSER: PVOL,volser.")
        x = lib.back.d["cartridges"].get(kw[1])
        if not x:
            return head + [f"PHYSICAL VOLUME {kw[1]} IS NOT IN THIS LIBRARY"]
        c = next(r for r in lib.back.rows()["cartridges"] if r["volser"] == kw[1])
        return head + [f"PHYSICAL VOLUME: {kw[1]}   MEDIA: {c['media']}   POOL: {c['pool']}   STATE: {c['state'].upper()}",
                       f"LOCATION: {c['location']}   VIRTUAL VOLUMES: {c['volumes']}   ACTIVE DATA: {c['active']} BYTES",
                       f"USED: {c['used_pct']}%   ACTIVE: {c['active_pct']}%   MOUNTS: {c['mounts']}"] + (
            ["VOLUMES: " + " ".join(sorted(x["volumes"])[:40])] if x["volumes"] else [])
    if k == "HELP":
        return head + [f"{a:<8} {b}" for a, b in REQUEST_HELP]
    return head + [f"KEYWORD {k} IS NOT SUPPORTED BY THIS LIBRARY (KEYWORD HELP LISTS THE KEYWORDS)"]


def _starts_with(path: str, prefix_path: str, size: int) -> bool:
    """Whether the file at path begins with the first size bytes of the file
    at prefix_path (an append to a WORM volume)."""
    try:
        if os.path.getsize(path) < size:
            return False
        with open(path, "rb") as a, open(prefix_path, "rb") as b:
            left = size
            while left > 0:
                x = b.read(min(1 << 20, left))
                if not x or a.read(len(x)) != x:
                    return not x and left == 0
                left -= len(x)
            return True
    except OSError:
        return False


def _ts(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)) if t else "-"


Library.request = _request
