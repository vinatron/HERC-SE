"""Dynamic I/O (Hercules extension): changes to the I/O configuration of
partitions that are running, without reactivating them.

Hercules attaches and detaches devices of a running partition, and presents
a channel report for each, so the operating system sees the change (z/VM
and z/OS then VARY the device online or offline).  Two things use it:

  Storage volumes    when a storage system's volumes change (created,
                     deleted, taken offline to be expanded, back online),
                     each running partition whose I/O configuration names
                     such a volume (IOCP Mode: a 2107 control unit's CUADD +
                     UNITADD; a ds8k: device file) gets the device attached
                     or detached.
  Activate IOCDS     an IOCDS is made the active one while the CPC runs, as
  dynamically        HCD's ACTIVATE does: each running partition gets the
                     devices that are new in it attached, those gone
                     detached.  Changes that cannot be made this way (OSA,
                     OSA-ICC and CTC devices, the shared I/O controller's
                     devices, a running partition missing from the new
                     IOCDS) refuse the activation; they need a power-on
                     reset.

z/VM's DEFINE / DELETE IODEVICE commands cannot be served: they use the
dynamic I/O CHSC commands, which Hercules does not have and whose formats
are not published.
"""

import copy
import re

from aiohttp import web

STATIC_TYPES = {"QETH", "LCS", "CTCE", "CTCI", "3270", "3287", "OSA"}   # not changed while running


def key_of(line: str) -> str:
    return line.split()[0].upper()


def devnums(key: str) -> list:
    first, _, n = key.partition(".")
    base = int(first, 16)
    return [f"{base + i:04X}" for i in range(int(n or 1))]


def normalized(line: str) -> str:
    """A statement without what the SE adds at activation (shadow files)."""
    return " ".join(p for p in line.split() if not p.lower().startswith("sf="))


class DynamicIO:
    def __init__(self, se):
        self.se = se
        se.storage.listeners.append(self.storage_changed)

    # ------------------------------------------------------------ helpers

    def lines_map(self, name: str) -> tuple[dict, list]:
        lines, problems = self.se.device_lines(name)
        return {key_of(l): l for l in lines if l.strip()}, problems

    def running(self) -> list:
        return [img for img in self.se.images.values() if img.running and img.state != "activating"]

    async def _attach(self, img, line: str, why: str) -> bool:
        out = await img.query("attach " + line, limit=6)
        bad = [l for l in out if re.search(r"HHC\d{5}[ES]", l)]
        if bad:
            await img._hw("SE0086W", f"Dynamic I/O: device {key_of(line)} could not be attached ({why}): {bad[-1]}")
            return False
        await img._hw("SE0085I", f"Dynamic I/O: device {key_of(line)} attached ({why})")
        return True

    async def _detach(self, img, key: str, why: str):
        for dn in devnums(key):
            await img.query(f"detach {dn}", limit=3)
        await img._hw("SE0085I", f"Dynamic I/O: device {key} detached ({why})")

    # ---------------------------------------------------- storage volumes

    async def storage_changed(self, name: str, old: list, new: list):
        """A storage system's volumes changed: bring each running partition's
        storage devices in step.  A volume that was expanded is detached and
        attached again: Hercules reads a device's geometry when it is
        attached, and the operating system then sees the new size."""
        size = lambda v: (v.get("cyl"), v.get("blocks"))
        before = {v["id"]: size(v) for v in old}
        grown = {f"ds8k:{name}/{v['id']}" for v in new if v["id"] in before and size(v) != before[v["id"]]}
        for img in self.running():
            have = getattr(img, "dyn_lines", None) or {}
            for key, line in list(have.items()):
                label = self.se.storage.label(line.split()[2]) if len(line.split()) > 2 else ""
                if label in grown:
                    await self._detach(img, key, f"{label} was expanded")
                    del have[key]
            await self.sync_storage(img)

    async def sync_storage(self, img):
        have = getattr(img, "dyn_lines", None)
        if have is None:
            return
        want, _ = self.lines_map(img.name)
        is_storage = lambda l: bool(self.se.storage.label(l.split(None, 2)[2] if len(l.split()) > 2 else ""))
        changed = False
        for key in sorted(set(have) - set(want)):
            if is_storage(have[key]):
                await self._detach(img, key, f"{self.se.storage.label(have[key].split()[2])} is no longer available")
                del have[key]
                changed = True
        for key in sorted(set(want) - set(have)):
            line = want[key]
            if not is_storage(line):
                continue
            chpid = next((d["chpid"] for d in self.se.image_devices(img.name) if d["devnum"] == key.split(".")[0]), None)
            if chpid and chpid in img.offline_chpids:
                continue
            if await self._attach(img, line, f"volume {self.se.storage.label(line.split()[2])}"):
                have[key] = line
                changed = True
        if changed:
            await self.se._emit({"type": "inventory"})

    # ------------------------------------------------- activate an IOCDS

    def plan(self, slot: str) -> dict:
        """What activating IOCDS slot dynamically would do: for each running
        partition, the devices to attach and detach; and what prevents it."""
        se = self.se
        cfg_new = se.io_config.slots[slot].get("config")
        problems, parts = [], {}
        if not cfg_new:
            return {"problems": [f"IOCDS {slot} has no data set: build it first"], "partitions": {}}
        if not se.io_config.active():
            return {"problems": ["The CPC was not reset with an IOCDS (its partitions' I/O comes from their image "
                                 "profiles): activate an IOCDS with a power-on reset"], "partitions": {}}
        from .iocp import shared_io as iocds_shared
        port = (se.cpc.get("shared_io") or {}).get("port") or 3990
        old_shared = iocds_shared(se.io_config.active(), se.io_config.devmap, port)
        new_shared = iocds_shared(cfg_new, se.io_config.devmap, port)
        if (old_shared or {}).get("devices") != (new_shared or {}).get("devices"):
            problems.append("The DASD shared by several partitions through the shared I/O controller would change: "
                            "that needs a power-on reset")
        running = self.running()
        for img in running:
            if img.name not in cfg_new["partitions"]:
                problems.append(f"Partition {img.name} is active and is not defined in IOCDS {slot}")
        saved = (se.cpc.get("iocds_active"), se.cpc.get("iocp_config"))
        try:
            olds = {img.name: self.lines_map(img.name)[0] for img in running}
            se.cpc["iocds_active"], se.cpc["iocp_config"] = slot, cfg_new
            for img in running:
                if img.name not in cfg_new["partitions"]:
                    continue
                new, notes = self.lines_map(img.name)
                old = olds[img.name]
                attach, detach = [], []
                for key in sorted(set(old) | set(new)):
                    a, b = old.get(key), new.get(key)
                    same_type = a and b and a.split()[1].upper() == b.split()[1].upper()
                    if same_type and (normalized(a) == normalized(b) or self._removable(a)):
                        continue        # unchanged (tape and unit record files are the operator's)
                    static = [l.split()[1] for l in (a, b) if l and l.split()[1].upper() in STATIC_TYPES]
                    if static:
                        problems.append(f"Partition {img.name}: device {key} ({static[0]}) would "
                                        f"{'change' if a and b else 'be added' if b else 'be removed'}; "
                                        "OSA, OSA-ICC and CTC devices change only at a power-on reset")
                        continue
                    if a:
                        detach.append(key)
                    if b:
                        attach.append(b)
                parts[img.name] = {"attach": attach, "detach": detach, "notes": notes}
        finally:
            se.cpc["iocds_active"], se.cpc["iocp_config"] = saved
        return {"problems": sorted(set(problems)), "partitions": parts}

    @staticmethod
    def _removable(line: str) -> bool:
        return line.split()[1].upper() in {"3420", "3480", "3490", "3590", "8809", "9347", "3505", "3525", "1403",
                                           "3203", "3211", "3287"}

    async def activate(self, slot: str, user: str) -> dict:
        p = self.plan(slot)
        if p["problems"]:
            return {"ok": False, **p}
        se = self.se
        se.cpc["iocds_active"] = slot
        se.cpc["iocp_config"] = copy.deepcopy(se.io_config.slots[slot]["config"])
        se.config.save()
        done = {}
        for img in self.running():
            plan = p["partitions"].get(img.name)
            if not plan:
                continue
            have = getattr(img, "dyn_lines", None)
            if have is None:
                have = img.dyn_lines = {}
            ok = []
            for key in plan["detach"]:
                await self._detach(img, key, f"IOCDS {slot} activated dynamically")
                have.pop(key, None)
            for line in plan["attach"]:
                if await self._attach(img, line, f"IOCDS {slot} activated dynamically"):
                    have[key_of(line)] = line
                    ok.append(key_of(line))
            for text in plan["notes"]:
                await img._hw("SE0064W", f"I/O configuration: {text}")
            done[img.name] = {"attached": ok, "detached": plan["detach"]}
        se.console.log_event(user, f"I/O configuration: IOCDS {slot} activated dynamically ("
                                   + "; ".join(f"{n}: +{len(d['attached'])} -{len(d['detached'])}" for n, d in done.items())
                                   + ")")
        await se._emit({"type": "inventory"})
        return {"ok": True, "problems": [], "partitions": done}

    # ------------------------------------------------------------- routes

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/iocds/{slot}/dynamic", self.get_plan)
        r.add_post("/api/cpcs/{cpc}/iocds/{slot}/dynamic", self.post_activate)

    def _slot(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        slot = request.match_info["slot"].upper()
        if slot not in self.se.io_config.slots:
            raise web.HTTPNotFound(text='{"error":"No such IOCDS"}', content_type="application/json")
        return slot

    async def get_plan(self, request):
        self.se.console.require(request, "io_config")
        return web.json_response(self.plan(self._slot(request)))

    async def post_activate(self, request):
        user, _ = self.se.console.require(request, "io_config")
        r = await self.activate(self._slot(request), user)
        return web.json_response(r, status=200 if r["ok"] else 409)
