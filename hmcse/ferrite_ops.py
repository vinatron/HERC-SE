"""The tasks of the HMC for a Ferrite CPC that HERC-SE's SE has in its own way:
the I/O configuration (IOCDS slots), Stop on CP Address Match (an address
compare), altering storage, dumps, and Customize Scheduled Operations and
Automatic Activation.

The first four are the Ferrite SE's own (/api/v1: iocds, compares, storage,
dumps).  A Ferrite SE has no scheduler and no setting for automatic
activation, so the HMC keeps and runs both itself, in ferrite/<object
definition>/operations.json beside its configuration, as a real HMC schedules
operations of the CPCs it manages: they run while the HMC runs."""

import asyncio
import json
import os
import re
import time
from urllib.parse import quote

import aiohttp
from aiohttp import web

from . import backup, schedule
from .media import device_class
from .selink import Refused

try:
    import tomllib
except ImportError:         # Python 3.10: the IOCDS views are not available
    tomllib = None

CHANNEL_TYPE = {"BY": "BYTE", "BL": "BLOCK"}
ICP = re.compile(r"^(ICP\d+I) line (\d+): (?:error|warning|information): (.*)$", re.S)
COMPARE_KINDS = ("instruction", "store", "fetch", "any")
DUMP_PARTS = ("storage", "keys", "cpus", "trace")
TICK = 10           # seconds between checks of the scheduled operations


def iocp_message(m: dict) -> dict:
    """A message of a build (FE0815W, FE0815E) as HERC-SE's IOCP gives one."""
    text = str(m.get("text", ""))
    found = ICP.match(text)
    line = m.get("line")                # the SE's own (API 1.0.0-draft.13); older SEs: from the text
    if not isinstance(line, int) or line < 1:
        line = int(found[2]) if found else 0
    if found:
        return {"line": line, "severity": m.get("severity", "E"), "text": f"{found[1]} {found[3]}"}
    return {"line": line, "severity": m.get("severity", "I"), "text": f"{m.get('id', '')} {text}".strip()}


def iocds_summary(data: dict, image: str) -> dict:
    """The views of an IOCDS (its channel paths, devices, the image) from the
    IOCDS as the SE stores it.  An S/370 in basic mode has one image."""
    paths = {p["chpid"]: CHANNEL_TYPE.get(p.get("kind"), p.get("kind", "")) for p in data.get("paths", [])
             if isinstance(p.get("chpid"), int)}
    units = {c["number"]: c for c in data.get("control_units", []) if isinstance(c.get("number"), int)}
    devices = []
    for d in data.get("devices", []):
        cus = [units[n] for n in d.get("control_units", []) if n in units]
        types = sorted({paths.get(p, "") for c in cus for p in c.get("paths", [])} - {""})
        devices.append({"devnum": f"{d.get('number', 0):03X}", "unit": d.get("unit", ""),
                        "class": device_class(str(d.get("unit", ""))), "cus": [f"{c['number']:03X}" for c in cus],
                        "chpid_type": ", ".join(types), "partitions": [image]})
    return {"chpids": [{"id": f"{n:02X}", "type": t, "shared": False, "access": [image], "candidate": [image], "pchid": "-"}
                       for n, t in sorted(paths.items())],
            "devices": devices,
            "partitions": [{"name": image, "css": 0, "mif": "-", "devices": len(devices)}]}


def hex_text(text, what="The address", digits=8) -> str:
    text = str(text or "").strip().upper()
    if not re.match(r"^[0-9A-F]{1,%d}$" % digits, text):
        raise Refused(400, f"{what} is hexadecimal, at most {digits} digits")
    return text


class FerriteOperations:
    """The part of FerriteSELink with the tasks above."""

    @property
    def _image_name(self) -> str:
        """The CPC's image: named by its system (MVS1 on CPC MVSCE1) where
        the CPC was made from a template and a system, else as the CPC."""
        images = self.cpc.get("images") or []
        return images[0]["name"] if images else self.cpc["name"]

    # ------------------------------------------------------ I/O configuration

    async def _iocds(self, method, rest, user, body):
        parts = rest.split("/")
        if len(parts) == 1:
            if method != "GET":
                raise self._not_served()
            slots = await self.call("GET", self._cpc + "/iocds")
            return {"slots": [await self._iocds_row(s) for s in slots], "images": [self._image_name],
                    "active": next((s["slot"] for s in slots if s.get("active")), None)}
        slot = parts[1]
        if not re.match(r"^[A-Za-z0-9]{1,8}$", slot):
            raise Refused(404, "There is no such IOCDS")
        op = "/".join(parts[2:])
        base = f"{self._cpc}/iocds/{quote(slot, safe='')}"
        if (method, op) == ("GET", ""):
            s = await self.call("GET", base)
            text = await self._iocp_source(base)
            summary = None
            if s.get("built") and tomllib:
                data = await self.call("GET", base + "/data", optional=True, text=True)
                try:
                    summary = iocds_summary(tomllib.loads(data), self._image_name) if data else None
                except tomllib.TOMLDecodeError:
                    summary = None
            return dict(await self._iocds_row(s, text), text=text or "", messages=self.iocp_messages.get(s["slot"], []),
                        summary=summary)
        if (method, op) == ("PUT", "source"):
            text = str(body.get("source", ""))
            if not text.strip():
                raise Refused(400, "The source file is empty")
            await self._put_source(base, user, text)
            return await self._iocds_row(await self.call("GET", base))
        if (method, op) == ("DELETE", "source"):
            raise Refused(501, "The Support Element of a Ferrite CPC keeps a slot's source file: change it, or build "
                               "another slot. The file is iocds/<slot>.iocp in the CPC's directory.")
        if (method, op) == ("POST", "build"):
            s = await self.call("GET", base)
            if await self._iocp_source(base) is None:
                raise Refused(409, f"IOCDS {s['slot']} has no source file. Open or import one first.")
            if s.get("write_protected"):
                return {"ok": False, "written": False, "row": await self._iocds_row(s), "messages": [
                    {"line": 0, "severity": "E", "text": f"IOCDS {s['slot']} is write-protected; it was not written. "
                                                         "Disable write protection first."}]}
            ok, messages, _ = await self._iocp_build(base, user, check=False)
            self.iocp_messages[s["slot"]] = messages
            return {"ok": ok, "written": ok, "messages": messages, "row": await self._iocds_row(await self.call("GET", base))}
        if (method, op) == ("POST", "check"):
            stored = await self._iocp_source(base)
            if stored is None or stored != str(body.get("source", "")):
                raise Refused(409, "The Support Element of a Ferrite CPC checks the slot's saved source file: "
                                   "save the statements first, then Check")
            ok, messages, _ = await self._iocp_build(base, user, check=True)
            return {"ok": ok, "messages": messages, "summary": None}
        if (method, op) == ("POST", "protect"):
            _, etag = await self.exchange("GET", base)
            await self.call("PATCH", base, user, {"write_protected": bool(body.get("on"))}, headers={"If-Match": etag})
            return await self._iocds_row(await self.call("GET", base))
        if (method, op) == ("POST", "erase"):
            s, etag = await self.exchange("GET", base)
            if s.get("active"):
                raise Refused(409, f"IOCDS {s['slot']} is the active IOCDS")
            await self.call("DELETE", base, user, headers={"If-Match": etag})
            self.iocp_messages.pop(s["slot"], None)
            return await self._iocds_row(await self.call("GET", base))
        if (method, op) == ("POST", "copy"):
            return await self._iocds_copy(base, slot, str(body.get("to", "")), user)
        if op in ("images", "dynamic"):
            raise Refused(501, "A Ferrite CPC runs one S/370 image in basic mode: an IOCDS takes effect at the next "
                               "power-on reset, and has no partitions")
        raise self._not_served()

    async def _iocp_source(self, base):
        return await self.call("GET", base + "/source", optional=True, text=True)

    async def _put_source(self, base, user, text):
        _, etag = await self.exchange("GET", base + "/source", optional=True, text=True)
        await self.call("PUT", base + "/source", user, data=text.encode(), headers={
            "Content-Type": "text/plain; charset=utf-8", **({"If-Match": etag} if etag else {"If-None-Match": "*"})})

    async def _iocds_row(self, s: dict, text=False) -> dict:
        """A slot as HERC-SE's IOCDS list has it (text: its source, if read)."""
        if text is False:
            text = await self._iocp_source(f"{self._cpc}/iocds/{quote(s['slot'], safe='')}")
        built = bool(s.get("built"))
        return {"slot": s["slot"], "name": s.get("name", "")[:8] if built else "",
                "description": s.get("unusable") or (s.get("name", "") if built else ""),
                "type": "Basic" if built else "",
                "status": "Not usable" if s.get("unusable") else "Valid" if built else "Blank",
                "partitions": [self._image_name] if built else [],
                "built": self.epoch(s["built"]) if built else None, "source": text is not None, "source_at": None,
                "source_newer": s.get("current") is False, "write_protected": bool(s.get("write_protected")),
                "active": bool(s.get("active"))}

    async def _iocp_build(self, base, user, check: bool) -> tuple:
        """Build (or check) the slot's source: (ok, messages, report)."""
        job = await self.call("POST", base + "/build", user, {"check": check})
        final = {}
        async for final in self._job(job["id"], 600):
            pass
        messages = [iocp_message(m) for m in final.get("messages", []) if str(m.get("id", "")).startswith("FE0815")]
        ok = final.get("state") == "succeeded"
        if not ok and not messages:
            messages = [{"line": 0, "severity": "E", "text": self.problem_text(final.get("error"), 0)}]
        return ok, messages, (final.get("result") or {}).get("report", "")

    async def _iocds_copy(self, base, slot, to, user):
        """Copy Configuration: the source to another slot, built there."""
        if not re.match(r"^[A-Za-z0-9]{1,8}$", to) or to.upper() == slot.upper():
            raise Refused(400, "Choose another IOCDS to copy to")
        text = await self._iocp_source(base)
        if text is None:
            raise Refused(409, f"IOCDS {slot} has no source file to copy")
        target = f"{self._cpc}/iocds/{quote(to, safe='')}"
        s = await self.call("GET", target)
        if s.get("write_protected"):
            raise Refused(409, f"IOCDS {s['slot']} is write-protected")
        if s.get("active"):
            raise Refused(409, f"IOCDS {s['slot']} is the active IOCDS")
        await self._put_source(target, user, text)
        ok, messages, _ = await self._iocp_build(target, user, check=False)
        self.iocp_messages[s["slot"]] = messages
        if not ok:
            raise Refused(409, f"The source was copied to IOCDS {s['slot']}, but its build failed: "
                               + "; ".join(m["text"] for m in messages if m["severity"] == "E"))
        return await self._iocds_row(await self.call("GET", target))

    # ------------------------------------------------ Stop on CP Address Match

    async def _address_match(self, path, user, body):
        """An address compare that stops every CPU: the console's Stop on CP
        Address Match.  The SE keeps several compares, some set at the CPC's
        console or with ferritectl: the HMC deletes only its own, by the
        number the SE gave it, when it sets another one and on Reset."""
        if not any(i["state"] != "not-activated" for i in self.cpc.get("images", [])):
            raise Refused(409, f"Image {self._image_name} is not activated")
        if body.get("reset"):
            await self._drop_compare(path, user)
        else:
            address = hex_text(body.get("address"), "An address", 7)
            to = str(body.get("to") or "").strip().upper()
            if to and int(hex_text(to, "An address", 7), 16) != int(address, 16):
                raise Refused(400, "A Ferrite CPC compares one address: leave Last address blank")
            kind = str(body.get("kind") or "instruction")
            if kind not in COMPARE_KINDS:
                raise Refused(400, "The reference is instruction, store, fetch or any")
            if kind == "instruction" and int(address, 16) % 2:
                raise Refused(400, "An instruction address is even")
            await self._drop_compare(path, user)
            c = await self.call("POST", path + "/compares", user, {"kind": kind, "address": address,
                                                                   "space": "real" if body.get("real") else "logical",
                                                                   "action": "stop-all"})
            self.compare = {"from": f"{int(address, 16):X}", "to": f"{int(address, 16):X}", "set_by": user,
                            "set_at": time.time(), "hit": None, "kind": kind, "number": c.get("number"), "hits": 0}
            self._keep_compare()
        await self._publish_status()
        return {"ok": True, "address_match": self.compare}

    def _own_compare(self, rows):
        """The HMC's own compare among the SE's: its number, and the kind and
        address it was set with.  A number alone is not enough: the SE gives a
        new compare the first number free, so one set at the console after the
        HMC's was deleted there can have its number."""
        mine = self.compare or self.ops.get("compare") or {}
        if not mine.get("number"):
            return None
        return next((c for c in rows if c.get("number") == mine["number"] and c.get("action") == "stop-all"
                     and c.get("kind") == mine.get("kind") and int(str(c.get("address", "0")), 16) == int(mine["from"], 16)), None)

    async def _drop_compare(self, path, user):
        """Delete the HMC's own compare, if it is still set."""
        if self.compare or self.ops.get("compare"):
            c = self._own_compare(await self.call("GET", path + "/compares", user))
            if c:
                await self.call("DELETE", f"{path}/compares/{int(c['number'])}", user, optional=True)
        self.compare = None
        self._keep_compare()

    def _keep_compare(self):
        """Remember the HMC's own compare across its restart."""
        c = self.compare
        kept = {k: c[k] for k in ("number", "from", "kind", "set_by", "set_at")} if c else None
        if kept != self.ops.get("compare"):
            if kept:
                self.ops["compare"] = kept
            else:
                self.ops.pop("compare", None)
            self._save_ops()

    async def _read_compares(self, path):
        """The HMC's own compare, read again: after the HMC's start, and when
        the CPUs stop (has it matched?).  Compares set elsewhere are not its."""
        if not (self.compare or self.ops.get("compare")):
            return
        try:
            rows = await self.call("GET", path + "/compares")
        except (Refused, aiohttp.ClientError, asyncio.TimeoutError):
            return
        c = self._own_compare(rows)
        if not c:
            self.compare = None             # cleared at the CPC's console, or by a power-on reset
            self._keep_compare()
            return
        addr = f"{int(str(c['address']), 16):X}"
        if not self.compare:
            kept = self.ops.get("compare") or {}
            self.compare = {"from": addr, "to": addr, "set_by": kept.get("set_by", "-"), "set_at": kept.get("set_at"),
                            "hit": None, "kind": c.get("kind", "instruction"), "number": c["number"], "hits": 0}
        hits = int(c.get("hits") or 0)
        if hits > self.compare["hits"]:
            self.compare["hits"] = hits
            cpus = [x for i in self.cpc.get("images", []) for x in i.get("cpus", [])]
            first = next((x for x in cpus if x.get("state") == "stopped"), cpus[0] if cpus else {})
            self.compare["hit"] = {"cpu": f"CP{first.get('address', 0):02X}", "psw": first.get("psw", ""), "time": time.time(),
                                   "instruction": f"{self.compare['kind']} reference to {addr} ({hits} so far)"}

    # ---------------------------------------------------------------- storage

    async def _alter(self, path, user, body):
        """Alter storage: the bytes at an address, every CPU stopped."""
        address = hex_text(body.get("address"), "The address")
        data = re.sub(r"\s", "", str(body.get("data") or "")).upper()
        if not re.match(r"^([0-9A-F]{2}){1,4096}$", data):
            raise Refused(400, "The data is pairs of hexadecimal digits, 1 to 4096 bytes")
        order = {"space": "virtual" if body.get("virtual") else "real", "address": address, "data": data}
        if body.get("cpu"):
            order["cpu"] = self._cpu(body["cpu"])
        await self.call("PUT", path + "/storage", user, order)
        block = await self.call("GET", path + "/storage", user, params={
            "space": order["space"], "address": address, "length": str(len(data) // 2), "cpu": str(order.get("cpu", 0))})
        return {"ok": True, "lines": self.storage_lines(block)}

    async def _dumps(self, method, path, rest, user):
        if (method, rest) == ("GET", "dumps"):
            return {"dumps": [dict(d, time=self.epoch(d["time"]) if d.get("time") else None)
                              for d in await self.call("GET", path + "/dumps", user)],
                    "parts": list(DUMP_PARTS)}
        if (method, rest) == ("POST", "dumps"):
            job = await self.call("POST", path + "/dumps", user)
            final = {}
            async for final in self._job(job["id"], 600):
                pass
            if final.get("state") != "succeeded":
                raise Refused(409, self.problem_text(final.get("error"), 0))
            return {"ok": True, "dump": (final.get("result") or {}).get("dump", "")}
        raise self._not_served()

    async def dump_part(self, request, image: str, dump: str, part: str, user: str):
        """A part of a dump, as the SE gives it (large: streamed)."""
        try:
            if not self.cpc or image not in [i["name"] for i in self.cpc.get("images", [])]:
                raise Refused(404, "No such image")
            if part not in DUMP_PARTS or not re.match(r"^[A-Za-z0-9_.-]{1,64}$", dump):
                raise Refused(404, "There is no such part of a dump")
            url = f"{self.base}{self.V1}{self._cpc}/images/{quote(image, safe='')}/dumps/{quote(dump, safe='')}/{part}"
            async with self.hmc.http.get(url, headers=self.headers(user),
                                         timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600)) as r:
                await self.refused(r)
                name = f"{self.cpc['name']}-{dump}" + {"storage": ".bin", "keys": ".keys", "cpus": ".txt", "trace": ".trace"}[part]
                out = web.StreamResponse(headers={"Content-Type": r.headers.get("Content-Type", "application/octet-stream"),
                                                  "Content-Disposition": f'attachment; filename="{name}"'})
                if r.content_length is not None:
                    out.content_length = r.content_length
                await out.prepare(request)
                async for chunk in r.content.iter_chunked(1 << 18):
                    await out.write(chunk)
                await out.write_eof()
                return out
        except Refused as e:
            return web.json_response({"error": str(e)}, status=e.status)

    # --------------------------------- scheduled operations, automatic activation

    def _ops_path(self) -> str:
        return self._folder("operations.json")

    @property
    def ops(self) -> dict:
        if self._ops is None:
            try:
                with open(self._ops_path()) as f:
                    self._ops = json.load(f)
            except (OSError, ValueError):
                self._ops = {}
            self._ops.setdefault("scheduled", [])
        return self._ops

    def _save_ops(self):
        os.makedirs(os.path.dirname(self._ops_path()), exist_ok=True)
        tmp = self._ops_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.ops, f, indent=1)
        os.replace(tmp, self._ops_path())

    async def _reset_names(self) -> list:
        return [p["name"] for p in await self.call("GET", f"{self._cpc}/profiles/reset")]

    async def _schedule(self, method, rest, user, body):
        assigned = self.cpc.get("activation_profile", "")
        name = self.cpc["name"]
        if (method, rest) == ("GET", "schedule"):
            return {"object": name, "operations": [{"id": k, "label": v} for k, v in schedule.OPERATIONS.items()],
                    "profiles": await self._reset_names(), "assigned": assigned,
                    "scheduled": sorted((schedule.view(op, name, assigned) for op in self.ops["scheduled"]),
                                        key=lambda v: v["at"])}
        if (method, rest) == ("POST", "schedule"):
            try:
                entry = schedule.new_operation(body, await self._reset_names(), user, len(self.ops["scheduled"]))
            except schedule.Invalid as e:
                raise Refused(e.status, str(e))
            self.ops["scheduled"].append(entry)
            self._save_ops()
            self.hmc.console.log_event(user, f"Scheduled {schedule.OPERATIONS[entry['operation']]} of {name} at "
                                             f"{entry['next'].replace('T', ' ')} ({entry['tz']}): "
                                             f"{schedule.describe(entry['repeat'])}")
            await self._publish({"type": "schedule"})
            return schedule.view(entry, name, assigned)
        m = re.match(r"^schedule/([0-9a-f]{1,16})$", rest)
        if m and method == "DELETE":
            op = next((o for o in self.ops["scheduled"] if o["id"] == m[1]), None)
            if not op:
                raise Refused(404, "No such scheduled operation")
            self.ops["scheduled"].remove(op)
            self._save_ops()
            self.hmc.console.log_event(user, f"Deleted the scheduled {schedule.OPERATIONS[op['operation']]} of {name} "
                                             f"at {op['next'].replace('T', ' ')}")
            await self._publish({"type": "schedule"})
            return {"ok": True}
        raise self._not_served()

    def _auto_info(self) -> dict:
        return {"name": self.cpc["name"], "enabled": bool(self.ops.get("auto_activation")),
                "operating": self._activated(),
                "profile": self.cpc.get("last_reset", {}).get("reset_profile") or self.cpc.get("activation_profile", ""),
                "last": self.ops.get("last_auto_activation", "")}

    async def _auto_activation(self, method, user, body):
        if method == "GET":
            return self._auto_info()
        if method != "PUT":
            raise self._not_served()
        if not isinstance(body.get("enabled"), bool):
            raise Refused(400, "enabled must be true or false")
        if body["enabled"] != bool(self.ops.get("auto_activation")):
            self.ops.update(auto_activation=body["enabled"], instance=self.instance, operating=self._activated())
            self._save_ops()
            self.hmc.console.log_event(user, f"{'Enabled' if body['enabled'] else 'Disabled'} automatic activation "
                                             f"of CPC {self.cpc['name']}")
            self.cpcs = [self._cpc_info()]
            await self.hmc.publish_inventory()
        return self._auto_info()

    async def _instance_seen(self, instance: str):
        """The event stream is open to the SE's run `instance`.  A new run of
        the SE is its power restored: with Automatic Activation, the CPC is
        activated (with the reset profile it was last activated with) if it
        was operating when the SE stopped."""
        ops = self.ops
        before, was_operating = ops.get("instance"), ops.get("operating", False)
        ops["instance"] = instance
        if not ops.get("auto_activation"):
            if os.path.exists(self._ops_path()):
                self._save_ops()
            return
        self._save_ops()
        if not before or before == instance:
            return
        name = self.cpc["name"]
        if self._activated():
            return                              # the SE's own start activated it
        if not was_operating:
            self.hmc.console.log_event("AUTO", f"Automatic activation of CPC {name} not done: "
                                               "the CPC was not operating when its Support Element stopped")
            return
        profile = self.cpc.get("last_reset", {}).get("reset_profile") or self.cpc.get("activation_profile", "")
        ops["last_auto_activation"] = time.time()
        self._save_ops()
        await self.hmc.console.console_message("HMC0043I", f"Power restored: automatic activation of CPC {name}"
                                                           + (f" with reset profile {profile}" if profile else ""))
        self._follow(self._run_cpc_task("activate", profile, f"Automatic activation of CPC {name}", "AUTO"))

    def _note_operating(self):
        """Remember whether the CPC is operating, for Automatic Activation."""
        if self._ops is None and not os.path.exists(self._ops_path()):
            return
        now = self._activated()
        if self.ops.get("operating") != now:
            self.ops["operating"] = now
            self._save_ops()

    async def _run_cpc_task(self, action, profile, what, user="SCHEDULE"):
        try:
            job = await self._start_cpc_task(action, user, profile or None)
            ok, text = await self._outcome(job["id"], self.TASK_LABEL[action])
        except (Refused, aiohttp.ClientError, asyncio.TimeoutError) as e:
            ok, text = False, str(e) or type(e).__name__
        await self.hmc.console.console_message("HMC0040I" if ok else "HMC0041E", f"{what}: {text}")

    async def _scheduler(self):
        """Run the scheduled operations that are due, while the HMC runs."""
        while True:
            await asyncio.sleep(TICK)
            try:
                if self.reachable and self.cpc and self.ops["scheduled"]:
                    await self._check_schedule()
            except asyncio.CancelledError:
                raise
            except Exception as e:      # keep the scheduler alive
                self.hmc.console.log_event("SCHEDULE", f"Scheduler of {self.d['name']}: {e}")

    async def _check_schedule(self, now: float | None = None):
        now = now or time.time()
        name = self.cpc["name"]
        changed = False
        for op in list(self.ops["scheduled"]):
            when = schedule.due(op, now)
            if not when:
                continue
            what = f"{schedule.OPERATIONS[op['operation']]} of {name} scheduled for {op['next'].replace('T', ' ')}"
            if when == "missed":
                await self.hmc.console.console_message("HMC0042W", f"{what} was missed: the HMC was not running, "
                                                                   "or had no communication with the Support Element")
            else:
                self.hmc.console.log_event("SCHEDULE", f"Running {what}")
                op["last"] = what
                if op["operation"] == "backup":
                    await self._scheduled_backup(what)
                else:
                    self._follow(self._run_cpc_task(op["operation"], op.get("profile", ""), what))
            schedule.advance(self.ops["scheduled"], op)
            changed = True
        if changed:
            self._save_ops()
            await self._publish({"type": "schedule"})

    async def _scheduled_backup(self, what):
        try:
            blob, manifest = backup.make("ferrite", await self._critical_data(), None, {
                "by": "SCHEDULE", "console_name": self.hmc.config.data.get("console_name", "HMC"),
                "cpc": self.cpc["name"], "machine": self.cpc.get("model", "")})
            bid = backup.Store(self._folder("backups"), "ferrite").save(blob, manifest)
            await self.hmc.console.console_message("HMC0040I", f"{what}: backup {bid} made")
        except (Refused, OSError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            await self.hmc.console.console_message("HMC0041E", f"{what}: {e}")
