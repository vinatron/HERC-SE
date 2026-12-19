"""The physical tape library behind the cluster (TS7700T back end), after a
TS4500: frames of cartridge slots, an I/O station, physical drives and
physical volumes (cartridges) in pools.

Virtual volumes whose storage class puts them in a tape partition (CP1, the
default; CP0 keeps them in the cache only) are premigrated: a physical drive
copies them to a cartridge, and they are then in the cache and on tape. When
the tape partition's cache holds more than its size, or on request, the
least recently used premigrated volumes are migrated: their cache copy is
removed. A mount of a migrated volume recalls it from its cartridge first.
Writing a volume again, a scratch mount or a delete makes its tape copy
invalid; a cartridge whose active data falls under the pool's reclaim
threshold is reclaimed (its active volumes copied to another cartridge) and
becomes scratch again.

A cartridge is a directory <data>/physical/<VOLSER> holding the copies.
All of this is kept in the library's configuration under "physical".
"""

import os
import secrets
import shutil
import time

from .model import TLError, VOLSER_RE, volser_range

MEDIA = {"JE": "3592 Extended Data (JE)", "JD": "3592 Advanced Data (JD)", "JC": "3592 Extended Data (JC)"}
DRIVE_TYPE = "3592 (TS1160-style)"


def slot_name(i: int, per_frame: int) -> str:
    """A storage slot as frame, column, row: F1C01R03."""
    f, k = divmod(i, per_frame)
    c, r = divmod(k, 10)
    return f"F{f + 1}C{c + 1:02d}R{r + 1:02d}"


class Back:
    def __init__(self, lib):
        self.lib = lib
        self.dir = os.path.join(lib.data_dir, "physical")

    # ------------------------------------------------------------- state

    @property
    def d(self) -> dict:
        p = self.lib.d.get("physical")
        if not p:
            serial = "78" + "".join(secrets.choice("0123456789ABCDEF") for _ in range(5))
            p = {"enabled": False, "name": f"TS4500-{serial[2:]}", "serial": serial, "frames": 2,
                 "slots_per_frame": 40, "io_slots": 16, "door": "closed",
                 "drives": {str(i): {"serial": f"{serial[2:]}{i:02d}", "state": "online", "cartridge": None,
                                     "mounts": 0, "last": None} for i in range(4)},
                 "cartridges": {}, "io": [],
                 "pools": {"01": {"name": "POOL01", "reclaim_pct": 10}},
                 "settings": {"capacity_mib": 1024, "partition_mib": 1 << 20, "premigrate_delay": 0},
                 "recalls": 0, "premigrations": 0}
            self.lib.d["physical"] = p
        return p

    @property
    def on(self) -> bool:
        return bool(self.lib.d.get("physical", {}).get("enabled"))

    def cart_dir(self, c: str) -> str:
        return os.path.join(self.dir, c)

    def capacity(self) -> int:
        return int(self.d["settings"]["capacity_mib"]) << 20

    def partition(self, r: dict) -> str:
        """The tape partition of a virtual volume: its storage class's, or CP1."""
        sc = self.lib.d["constructs"]["sc"].get(r.get("sc") or "")
        return (sc or {}).get("partition") or "CP1"

    def residency(self, r: dict) -> str:
        if not self.on and not r.get("tape"):
            return "Resident"
        if r.get("migrated"):
            return "Migrated"
        if r.get("tape"):
            return "Premigrated"
        return "Resident" if self.partition(r) == "CP0" else "Resident (premigration queued)"

    def queue(self) -> list:
        """Virtual volumes waiting for premigration."""
        if not self.on:
            return []
        delay = float(self.d["settings"].get("premigrate_delay", 0))
        now = time.time()
        out = []
        for v, r in self.lib.d["volumes"].items():
            if r.get("tape") or r.get("migrated") or r.get("host") or self.partition(r) == "CP0":
                continue
            if now - (r.get("written") or r.get("created") or 0) < delay:
                continue
            out.append(v)
        return sorted(out)

    def rows(self) -> dict:
        p, per = self.d, self.d["slots_per_frame"]
        carts = []
        for c, x in sorted(p["cartridges"].items()):
            active = sum(x["volumes"].values())
            carts.append({"volser": c, **{k: x[k] for k in ("media", "pool", "state", "used", "inserted", "mounts")},
                          "location": self._where(c, x), "volumes": len(x["volumes"]), "active": active,
                          "home": slot_name(x["slot"], per) if x.get("slot") is not None else None,
                          "active_pct": round(100 * active / self.capacity(), 3), "used_pct": round(100 * x["used"] / self.capacity(), 3)})
        drives = [{"id": int(i), "name": f"Drive {int(i) + 1}", "location": f"F1 drive {int(i) + 1}", "type": DRIVE_TYPE,
                   **dr} for i, dr in sorted(p["drives"].items(), key=lambda x: int(x[0]))]
        slots = p["frames"] * per
        return {"enabled": p["enabled"], "name": p["name"], "serial": p["serial"], "frames": p["frames"],
                "slots_per_frame": per, "slots": slots, "io_slots": p["io_slots"], "door": p["door"],
                "used_slots": sum(1 for x in p["cartridges"].values() if x.get("slot") is not None),
                "io": [{"volser": v, **({"state": p["cartridges"][v]["state"]} if v in p["cartridges"] else {"state": "new"})}
                       for v in p["io"]],
                "cartridges": carts, "drives": drives, "pools": [{"id": k, **v} for k, v in sorted(p["pools"].items())],
                "settings": p["settings"], "queue": len(self.queue()), "recalls": p.get("recalls", 0),
                "premigrations": p.get("premigrations", 0), "media": MEDIA,
                "cache_in_partition": self._partition_bytes()}

    def _where(self, c: str, x: dict) -> str:
        for i, dr in self.d["drives"].items():
            if dr.get("cartridge") == c:
                return f"Drive {int(i) + 1}"
        if c in self.d["io"]:
            return "I/O station"
        if x.get("slot") is not None:
            return slot_name(x["slot"], self.d["slots_per_frame"])
        return "-"

    # ------------------------------------------------------------ settings

    def set_settings(self, b: dict, user: str) -> dict:
        p = self.d
        s = dict(p["settings"])
        for k, lo, hi in (("capacity_mib", 1, 1 << 24), ("partition_mib", 1, 1 << 30), ("premigrate_delay", 0, 86400)):
            if k in b and b[k] not in ("", None):
                try:
                    val = int(b[k])
                except (TypeError, ValueError):
                    raise TLError("TL1010E", f"{k} is a number.")
                if not lo <= val <= hi:
                    raise TLError("TL1010E", f"{k} is {lo}-{hi}.")
                s[k] = val
        if "reclaim_pct" in b:
            val = int(b["reclaim_pct"])
            if not 0 <= val <= 95:
                raise TLError("TL1010E", "The reclaim threshold is 0-95%.")
            p["pools"]["01"]["reclaim_pct"] = val
        if "frames" in b:
            val = int(b["frames"])
            if not 1 <= val <= 18:
                raise TLError("TL1010E", "A library has 1-18 frames.")
            used = [x["slot"] for x in p["cartridges"].values() if x.get("slot") is not None]
            if used and max(used) >= val * p["slots_per_frame"]:
                raise TLError("TL1011E", "Cartridges are in the frames to be removed: eject them first.")
            p["frames"] = val
        if "enabled" in b:
            if b["enabled"]:
                self.lib.need("physical")
            if not b["enabled"] and any(r.get("migrated") for r in self.lib.d["volumes"].values()):
                raise TLError("TL1012E", "Virtual volumes are only on tape (migrated): recall them before the back end is turned off.")
            p["enabled"] = bool(b["enabled"])
        p["settings"] = s
        self.lib.event("info", f"Physical library {p['name']} settings changed (back end {'on' if p['enabled'] else 'off'})", user)
        self.lib.save()
        self.lib.notify("physical", "settings")
        return self.rows()

    # ----------------------------------------------------------- I/O station

    def io_insert(self, first: str, last: str, count: int, media: str, user: str) -> list:
        """Cartridges put in the I/O station (the door is opened and closed
        by the operator; closing it inventories them into storage slots)."""
        p = self.d
        media = (media or "JE").upper()
        if media not in MEDIA:
            raise TLError("TL1001E", f"The media is one of {', '.join(MEDIA)}.")
        vols = volser_range(first, last, count)
        for v in vols:
            if v in p["cartridges"] or v in p["io"]:
                raise TLError("TL1002E", f"Cartridge {v} is in the library already.")
            if v in self.lib.d["volumes"]:
                raise TLError("TL1002E", f"{v} is the VOLSER of a virtual volume: physical and virtual VOLSERs differ.")
        if len(p["io"]) + len(vols) > p["io_slots"]:
            raise TLError("TL1003E", f"The I/O station has {p['io_slots'] - len(p['io'])} free slot(s).")
        for v in vols:
            p["io"].append(v)
            p.setdefault("io_media", {})[v] = media
        self.lib.event("info", f"{len(vols)} cartridge(s) {vols[0]}" + (f"-{vols[-1]}" if len(vols) > 1 else "")
                       + f" placed in the I/O station of {p['name']}", user)
        self.lib.save()
        self.lib.notify("physical", "io")
        return vols

    def io_close(self, user: str) -> dict:
        """Close the I/O station door: new cartridges are inventoried into
        free storage slots as scratch cartridges; ejected ones stay."""
        p = self.d
        free = sorted(set(range(p["frames"] * p["slots_per_frame"]))
                      - {x["slot"] for x in p["cartridges"].values() if x.get("slot") is not None})
        new = [v for v in p["io"] if v not in p["cartridges"]]
        if len(new) > len(free):
            raise TLError("TL1004E", f"The library has {len(free)} free slot(s) for {len(new)} cartridge(s).")
        for v, slot in zip(new, free):
            p["cartridges"][v] = {"media": p.get("io_media", {}).pop(v, "JE"), "pool": "scratch", "state": "scratch",
                                  "slot": slot, "volumes": {}, "used": 0, "inserted": time.time(), "mounts": 0}
            os.makedirs(self.cart_dir(v), exist_ok=True)
            p["io"].remove(v)
        if new:
            self.lib.event("info", f"Inventory of {p['name']}: {len(new)} cartridge(s) added as scratch", user)
        if p.get("out_of_scratch") and new:
            p["out_of_scratch"] = False
        self.lib.save()
        self.lib.notify("physical", "io")
        return {"added": new, "ejected": [v for v in p["io"]]}

    def io_remove(self, user: str) -> list:
        """The operator takes the ejected cartridges out of the I/O station."""
        p = self.d
        gone = [v for v in p["io"] if v in p["cartridges"]]
        for v in gone:
            del p["cartridges"][v]
            p["io"].remove(v)
            shutil.rmtree(self.cart_dir(v), ignore_errors=True)
        left = [v for v in p["io"]]
        for v in left:          # new cartridges not inventoried are taken out too
            p["io"].remove(v)
            p.get("io_media", {}).pop(v, None)
        if gone or left:
            self.lib.event("info", f"{len(gone) + len(left)} cartridge(s) taken out of the I/O station", user)
        self.lib.save()
        self.lib.notify("physical", "io")
        return gone + left

    def eject(self, volsers, user: str) -> list:
        p = self.d
        vols = [str(v).upper() for v in volsers]
        if not vols:
            raise TLError("TL1005E", "Give the cartridges.")
        for v in vols:
            x = p["cartridges"].get(v)
            if not x:
                raise TLError("TL1005E", f"There is no cartridge {v}.")
            if x["volumes"]:
                raise TLError("TL1006E", f"Cartridge {v} holds {len(x['volumes'])} virtual volume(s): reclaim it first.")
            if v in p["io"]:
                raise TLError("TL1006E", f"Cartridge {v} is in the I/O station already.")
        if len(p["io"]) + len(vols) > p["io_slots"]:
            raise TLError("TL1003E", f"The I/O station has {p['io_slots'] - len(p['io'])} free slot(s).")
        for v in vols:
            self._unload(v)
            p["cartridges"][v]["slot"] = None
            p["cartridges"][v]["state"] = "ejected"
            p["io"].append(v)
        self.lib.event("info", f"{len(vols)} cartridge(s) moved to the I/O station for eject ({vols[0]}...)", user)
        self.lib.save()
        self.lib.notify("physical", "io")
        return vols

    # --------------------------------------------------------------- drives

    def set_drive(self, i: str, state: str, user: str) -> dict:
        p = self.d
        dr = p["drives"].get(str(i))
        if not dr:
            raise TLError("TL1007E", f"There is no physical drive {i}.")
        if state not in ("online", "offline"):
            raise TLError("TL1007E", "A drive is online or offline.")
        if state == "offline" and dr.get("cartridge"):
            self._unload(dr["cartridge"])
        dr["state"] = state
        self.lib.event("warning" if state == "offline" else "info", f"Physical drive {int(i) + 1} of {p['name']} varied {state}", user)
        self.lib.save()
        self.lib.notify("physical", "drive")
        return dr

    def _drive_for(self, cart: str):
        """A drive with the cartridge loaded, or an empty online drive (it
        loads the cartridge), or the online drive idle longest."""
        p = self.d
        online = [(i, dr) for i, dr in p["drives"].items() if dr["state"] == "online"]
        if not online:
            raise TLError("TL1008E", f"No physical drive of {p['name']} is online.")
        for i, dr in online:
            if dr.get("cartridge") == cart:
                dr["last"] = time.time()
                return dr
        i, dr = min(online, key=lambda x: (x[1].get("cartridge") is not None, x[1].get("last") or 0))
        if dr.get("cartridge"):
            self._unload(dr["cartridge"])
        dr.update(cartridge=cart, mounts=dr.get("mounts", 0) + 1, last=time.time())
        p["cartridges"][cart]["mounts"] = p["cartridges"][cart].get("mounts", 0) + 1
        return dr

    def _unload(self, cart: str):
        for dr in self.d["drives"].values():
            if dr.get("cartridge") == cart:
                dr["cartridge"] = None

    # ------------------------------------------------------- data movement

    def _target(self, size: int, avoid: str = "") -> str:
        """The cartridge to append to: a filling one of the pool with room,
        or a scratch cartridge taken into the pool."""
        p, cap = self.d, self.capacity()
        fill = [c for c, x in sorted(p["cartridges"].items())
                if x["state"] == "filling" and x.get("slot") is not None and c != avoid and x["used"] + size <= cap]
        if fill:
            return fill[0]
        scr = [c for c, x in sorted(p["cartridges"].items()) if x["state"] == "scratch" and x.get("slot") is not None]
        if not scr:
            if not p.get("out_of_scratch"):
                p["out_of_scratch"] = True
                self.lib.event("error", f"TL1009E {p['name']} has no scratch cartridges: premigration stops until "
                                        "cartridges are inserted or reclaimed")
            raise TLError("TL1009E", f"{p['name']} has no scratch cartridges.")
        c = scr[0]
        p["cartridges"][c].update(state="filling", pool="01")
        return c

    def premigrate(self, v: str) -> str:
        lib, p = self.lib, self.d
        r = lib.d["volumes"][v]
        src = lib.vol_file(v)
        size = os.path.getsize(src)
        c = self._target(size)
        self._drive_for(c)
        os.makedirs(self.cart_dir(c), exist_ok=True)
        shutil.copyfile(src, os.path.join(self.cart_dir(c), f"{v}.het"))
        x = p["cartridges"][c]
        x["volumes"][v] = size
        x["used"] += size
        if x["used"] >= self.capacity():
            x["state"] = "full"
        r["tape"] = {"cartridge": c, "time": time.time(), "size": size}
        p["premigrations"] = p.get("premigrations", 0) + 1
        return c

    def invalidate(self, v: str, r: dict):
        """The tape copy of a volume is no longer its data (written, scratch
        mounted or deleted)."""
        t = r.get("tape")
        if not t:
            return
        x = self.d["cartridges"].get(t["cartridge"])
        if x:
            x["volumes"].pop(v, None)
            try:
                os.remove(os.path.join(self.cart_dir(t["cartridge"]), f"{v}.het"))
            except OSError:
                pass
        r["tape"] = None
        r["migrated"] = False

    def recall(self, v: str, user: str = ""):
        """Before a mount: a migrated volume comes back from its cartridge."""
        lib, p = self.lib, self.d
        r = lib.d["volumes"][v]
        if not r.get("migrated"):
            return
        c = (r.get("tape") or {}).get("cartridge")
        x = p["cartridges"].get(c or "")
        src = os.path.join(self.cart_dir(c or "?"), f"{v}.het")
        if not x or x.get("slot") is None or not os.path.exists(src):
            lib.event("error", f"TL1013E Volume {v} cannot be recalled: its cartridge {c or '-'} is not in the library")
            raise TLError("TL1013E", f"Volume {v} cannot be recalled: its cartridge {c or '-'} is not in the library.")
        try:
            self._drive_for(c)
        except TLError as e:
            lib.event("error", f"TL1008E Volume {v} cannot be recalled: {e.text}")
            raise
        shutil.copyfile(src, lib.vol_file(v))
        r["migrated"] = False
        p["recalls"] = p.get("recalls", 0) + 1
        lib.event("info", f"Volume {v} recalled from cartridge {c}", user)

    def remove_from_cache(self, volsers, user: str) -> list:
        """Migrate premigrated volumes now (MI: Remove from Cache)."""
        lib = self.lib
        vols = lib._vols(volsers, "Remove from cache")
        for v in vols:
            r = lib.d["volumes"][v]
            if not r.get("tape"):
                raise TLError("TL1014E", f"Volume {v} has no copy on tape yet: it can only be removed from the cache when premigrated.")
            if r.get("host"):
                raise TLError("TL0111E", f"Volume {v} is mounted.")
            if r.get("migrated"):
                raise TLError("TL1017E", f"Volume {v} is no longer in the cache: it is on cartridge {r['tape']['cartridge']} only.")
        out = [v for v in vols if self._migrate(v)]
        lib.event("info", f"Removed {len(out)} volume(s) from the cache ({vols[0]}...): on tape only", user)
        lib.save()
        lib.notify("volume", vols[0])
        return out

    def _migrate(self, v: str) -> bool:
        r = self.lib.d["volumes"][v]
        if r.get("migrated"):
            return False
        try:
            os.remove(self.lib.vol_file(v))
        except OSError:
            pass
        r["migrated"] = True
        return True

    def _partition_bytes(self) -> int:
        lib, n = self.lib, 0
        for v, r in lib.d["volumes"].items():
            if r.get("migrated") or self.partition(r) == "CP0":
                continue
            try:
                n += os.path.getsize(lib.vol_file(v))
            except OSError:
                pass
        return n

    def reclaim(self, c: str, user: str = "") -> list:
        """Copy a cartridge's active volumes to other cartridges and make it
        scratch again."""
        lib, p = self.lib, self.d
        x = p["cartridges"].get(c)
        if not x:
            raise TLError("TL1005E", f"There is no cartridge {c}.")
        if x["state"] not in ("filling", "full"):
            raise TLError("TL1015E", f"Cartridge {c} is {x['state']}: only filling or full cartridges are reclaimed.")
        moved = []
        for v, size in list(x["volumes"].items()):
            t = self._target(size, avoid=c)
            self._drive_for(c)
            self._drive_for(t)
            shutil.copyfile(os.path.join(self.cart_dir(c), f"{v}.het"), os.path.join(self.cart_dir(t), f"{v}.het"))
            y = p["cartridges"][t]
            y["volumes"][v] = size
            y["used"] += size
            if y["used"] >= self.capacity():
                y["state"] = "full"
            lib.d["volumes"][v]["tape"]["cartridge"] = t
            x["volumes"].pop(v)
            moved.append(v)
        shutil.rmtree(self.cart_dir(c), ignore_errors=True)
        os.makedirs(self.cart_dir(c), exist_ok=True)
        x.update(volumes={}, used=0, state="scratch", pool="scratch")
        lib.event("info", f"Cartridge {c} reclaimed: {len(moved)} active volume(s) copied, the cartridge is scratch", user)
        lib.save()
        lib.notify("physical", c)
        return moved

    # ------------------------------------------------------------- the clock

    def tick(self) -> bool:
        """The back end's work: premigrate the queue, migrate when the tape
        partition is over its size, reclaim, unload idle drives. True when
        something changed."""
        if not self.on:
            return False
        lib, p, changed = self.lib, self.d, False
        for v in self.queue()[:8]:
            try:
                self.premigrate(v)
                changed = True
            except TLError:
                break
            except OSError as e:
                lib.event("error", f"TL1016E Volume {v} could not be premigrated: {e}")
                break
        limit = int(p["settings"]["partition_mib"]) << 20
        over = self._partition_bytes() - limit
        if over > 0:
            cands = sorted((r.get("last_mounted") or r.get("created") or 0, v) for v, r in lib.d["volumes"].items()
                           if r.get("tape") and not r.get("migrated") and not r.get("host"))
            for _, v in cands:
                if over <= 0:
                    break
                try:
                    size = os.path.getsize(lib.vol_file(v))
                except OSError:
                    size = 0
                if self._migrate(v):
                    lib.event("info", f"Volume {v} migrated (tape partition over {p['settings']['partition_mib']} MiB): on tape only")
                    over -= size
                    changed = True
        thr = p["pools"]["01"]["reclaim_pct"]
        for c, x in sorted(p["cartridges"].items()):
            if x["state"] == "full" and 100 * sum(x["volumes"].values()) / self.capacity() < thr:
                try:
                    self.reclaim(c)
                    changed = True
                except TLError:
                    pass
        for dr in p["drives"].values():
            if dr.get("cartridge") and time.time() - (dr.get("last") or 0) > 60:
                dr["cartridge"] = None
                changed = True
        if changed:
            lib.save()
            lib.notify("physical", "tick")
        return changed
