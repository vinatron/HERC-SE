"""FlashCopy: point-in-time copies of volumes, without stopping their I/O
and without copying a file that Hercules is writing.

Establishing FlashCopy pairs (mkflash, resyncflash, reverseflash):

  1. Freeze: the attachment tunnels hold the hosts' requests for the source
     volumes, so that every source is copied at the same instant (as a
     FlashCopy consistency group).
  2. Each source's LCU device server adds a shadow file to it (Hercules
     sf+): Hercules writes its cached tracks, then its base file no longer
     changes; new writes go to the shadow file.  The tunnels are thawed.
  3. Each frozen base file is copied to its target volume (dasdcopy, to the
     target's size), while the target is detached from its device server.
  4. Each source's shadow file is merged back into its base file (sf- merge).

The copy is complete when the command ends, so a FlashCopy without
-persist (or -record) ends then, as a real one does when its background
copy completes; with -persist or -record the relationship is kept until
rmflash, for resyncflash and reverseflash.  -nocp relationships are kept
too, as on a real DS8000.

mkflash -freeze makes a FlashCopy consistency group across commands: the
sources stay frozen after the copy (their hosts' I/O is held, as in a
DS8000's extended long busy) until unfreezeflash for their LSS, or until
the LSS's extended long busy timeout (60 seconds) ends it.  Several mkflash
-freeze commands, on any LSSs, then hold copies of one point in time.
"""

import asyncio
import os
import time

from .model import DSError

MAX_RELATIONSHIPS = 12          # per source volume
FREEZE_TIMEOUT = 60             # seconds: the LSS's extended long busy timeout (showlss xtndlbztimout)


class FlashCopy:
    def __init__(self, storage, devices):
        self.storage = storage
        self.devices = devices
        self.lock = asyncio.Lock()
        storage.copy = self

    @property
    def rel(self) -> dict:
        return self.storage.d.setdefault("flash", {})

    # ---------------------------------------------------------- checking

    def check(self, pairs: list, cmd: str, new: bool):
        st = self.storage
        seen_t = set()
        for s, t in pairs:
            for v in (s, t):
                x = st.d["volumes"].get(v)
                if not x:
                    raise DSError("CMUN03101E", f"{cmd}: Volume {v} does not exist.")
                if x["kind"] == "alias":
                    raise DSError("CMUN03102E", f"{cmd}: Volume {v} is an alias volume.")
            a, b = st.d["volumes"][s], st.d["volumes"][t]
            if s == t:
                raise DSError("CMUN03103E", f"{cmd}: The source and target of {s}:{t} are the same volume.")
            if a["kind"] != b["kind"] or a.get("datatype", "").split("-")[0] != b.get("datatype", "").split("-")[0]:
                raise DSError("CMUN03104E", f"{cmd}: Volumes {s} and {t} are not of the same type.")
            if (b.get("cyl") or b.get("blocks")) < (a.get("cyl") or a.get("blocks")):
                raise DSError("CMUN03105E", f"{cmd}: Target volume {t} is smaller than source volume {s}.")
            if not new:
                continue
            if f"{s}:{t}" in self.rel:
                raise DSError("CMUN03106E", f"{cmd}: FlashCopy pair {s}:{t} already exists.")
            if t in seen_t or any(k.split(":")[1] == t for k in self.rel):
                raise DSError("CMUN03107E", f"{cmd}: Volume {t} is already a FlashCopy target.")
            if any(k.split(":")[1] == s for k in self.rel):
                raise DSError("CMUN03108E", f"{cmd}: Volume {s} is a FlashCopy target; a cascaded relationship "
                                            "is not supported.")
            if sum(1 for k in self.rel if k.split(":")[0] == s) >= MAX_RELATIONSHIPS:
                raise DSError("CMUN03109E", f"{cmd}: Volume {s} is already the source of {MAX_RELATIONSHIPS} "
                                            "FlashCopy relationships.")
            seen_t.add(t)

    # ------------------------------------------------------------ copying

    async def _freeze_and_shadow(self, sources: list, hold: bool = False) -> tuple[list, list]:
        """Freeze the sources, add a shadow file to each attached one: (the
        volumes whose base files are frozen by a shadow file, problems).
        hold: they stay frozen after this (mkflash -freeze)."""
        shadowed, problems = [], []
        self.devices.freeze(sources)
        try:
            for vid in sources:
                s = self.devices.server_of(vid)
                if not s:
                    continue            # not attached: its file is not being written
                ok, why = await s.command_wait(f"sf+ {vid}", r"HHC00320I", r"HHC003(18|19)E|HHC00469E|HHC02200E")
                if ok:
                    shadowed.append(vid)
                else:
                    problems.append(f"volume {vid}: {why}")
                    break
            if hold and not problems:
                self.devices.hold(sources, "flash", FREEZE_TIMEOUT)
        finally:
            self.devices.thaw()
        return shadowed, problems

    async def _merge(self, shadowed: list) -> list:
        problems = []
        for vid in shadowed:
            s = self.devices.server_of(vid)
            if not s:
                continue
            ok, why = await s.command_wait(f"sf- {vid} merge", r"HHC00325I", r"HHC003(22|23|24|26|27)[EW]")
            if not ok:
                problems.append(f"volume {vid}: the shadow file was not merged ({why})")
        return problems

    async def _copy(self, s: str, t: str):
        """Copy the (frozen) file of volume s to volume t."""
        st = self.storage
        src, tgt = st.d["volumes"][s], st.d["volumes"][t]
        server = self.devices.servers.get(t[:2])
        if server:
            await server.detach(t)
        try:
            await asyncio.get_running_loop().run_in_executor(None, st.copy_volume_file, src, tgt)
        finally:
            st.notify("volume", t)          # attached again by its device server

    async def establish(self, pairs: list, cmd: str, hold: bool = False) -> list:
        """Copy each source to its target at one point in time; problems."""
        async with self.lock:
            sources = sorted({s for s, _ in pairs})
            shadowed, problems = await self._freeze_and_shadow(sources, hold)
            if not problems:
                for s, t in pairs:
                    try:
                        await self._copy(s, t)
                    except DSError as e:
                        problems.append(e.text)
                        break
            problems += await self._merge(shadowed)
            return problems

    # ------------------------------------------------------------ commands

    def _record(self, s, t, opts: dict, seq: str):
        now = time.time()
        self.rel[f"{s}:{t}"] = {"seq": seq or "0", "persist": bool(opts.get("persist") or opts.get("record")),
                                "record": bool(opts.get("record")), "nocp": bool(opts.get("nocp")),
                                "tgtinhibit": bool(opts.get("tgtinhibit")), "created": now, "synced": now,
                                "revertible": False}

    async def mkflash(self, pairs: list, opts: dict, seq: str = "") -> list:
        self.storage.need_copy("mkflash")
        self.check(pairs, "mkflash", True)
        problems = await self.establish(pairs, "mkflash", bool(opts.get("freeze")))
        if problems:
            self.devices.release(sorted({s for s, _ in pairs}), "flash")
            raise DSError("CMUN03110E", "mkflash: The FlashCopy was not made: " + "; ".join(problems))
        msgs = []
        for s, t in pairs:
            if opts.get("persist") or opts.get("record") or opts.get("nocp"):
                self._record(s, t, opts, seq)
            msgs.append(f"CMUC00137I mkflash: FlashCopy pair {s}:{t} successfully created.")
        self.storage.event("info", f"FlashCopy {', '.join(f'{s}:{t}' for s, t in pairs)}")
        self.storage.save()
        return msgs

    def _existing(self, pairs: list, cmd: str):
        for s, t in pairs:
            if f"{s}:{t}" not in self.rel:
                raise DSError("CMUN03111E", f"{cmd}: FlashCopy pair {s}:{t} does not exist.")

    async def resyncflash(self, pairs: list, seq: str = "") -> list:
        self._existing(pairs, "resyncflash")
        for s, t in pairs:
            if not self.rel[f"{s}:{t}"]["record"]:
                raise DSError("CMUN03112E", f"resyncflash: FlashCopy pair {s}:{t} was not made with -record.")
        self.check(pairs, "resyncflash", False)
        problems = await self.establish(pairs, "resyncflash")
        if problems:
            raise DSError("CMUN03110E", "resyncflash: " + "; ".join(problems))
        for s, t in pairs:
            r = self.rel[f"{s}:{t}"]
            r["synced"] = time.time()
            if seq:
                r["seq"] = seq
        self.storage.save()
        return [f"CMUC00168I resyncflash: FlashCopy volume pair {s}:{t} successfully resynchronized." for s, t in pairs]

    async def reverseflash(self, pairs: list, seq: str = "") -> list:
        """The target's point-in-time data back onto the source: the pair
        becomes target:source."""
        self._existing(pairs, "reverseflash")
        for s, t in pairs:
            if not self.rel[f"{s}:{t}"]["record"]:
                raise DSError("CMUN03112E", f"reverseflash: FlashCopy pair {s}:{t} was not made with -record.")
        rev = [(t, s) for s, t in pairs]
        self.check(rev, "reverseflash", False)
        problems = await self.establish(rev, "reverseflash")
        if problems:
            raise DSError("CMUN03110E", "reverseflash: " + "; ".join(problems))
        for s, t in pairs:
            r = self.rel.pop(f"{s}:{t}")
            r["synced"] = time.time()
            if seq:
                r["seq"] = seq
            self.rel[f"{t}:{s}"] = r
        self.storage.save()
        return [f"CMUC00169I reverseflash: FlashCopy volume pair {s}:{t} successfully reversed." for s, t in pairs]

    def unfreezeflash(self, lsss: list) -> list:
        """End the FlashCopy consistency group of each LSS: its volumes held
        by mkflash -freeze get their hosts' I/O again."""
        msgs = []
        for lss in lsss:
            lss = lss.upper()
            if not (lss in self.storage.d.get("lcus", {}) or lss in self.storage.d.get("lss_fb", {})):
                raise DSError("CMUN03114E", f"unfreezeflash: LSS {lss} does not exist.")
            vols = [v for v, (o, _) in self.devices.held.items() if o == "flash" and v[:2] == lss]
            self.devices.release(vols, "flash")
            msgs.append(f"CMUC00172I unfreezeflash: FlashCopy consistency group for logical subsystem {lss}: "
                        "successfully reset.")
        return msgs

    def rmflash(self, pairs: list) -> list:
        self._existing(pairs, "rmflash")
        for s, t in pairs:
            del self.rel[f"{s}:{t}"]
        self.storage.save()
        return [f"CMUC00140I rmflash: FlashCopy pair {s}:{t} successfully removed." for s, t in pairs]
