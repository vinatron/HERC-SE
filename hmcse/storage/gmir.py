"""Global Mirror: Global Copy plus FlashCopy, for a consistent copy of a set
of volumes at a remote site, as on a DS8000.

  * The primaries (A) are Global Copy (mkpprc -type gcp) sources; their
    secondaries (B) on the remote storage system are written asynchronously,
    so B is never consistent by itself.
  * On the remote storage system each B has a FlashCopy journal C
    (mkflash -record -persist -nocp B:C, made there).
  * A session (mksession, chsession) names the primaries of an LSS that
    belong together; mkgmir starts Global Mirror for the session.

Every consistency group interval (mkgmir -cginterval; HERC-SE forms a group
at most every 10 seconds) the master forms a consistency group:

  1. The primaries' hosts' I/O is held (as DS8000 coordination does).
  2. The writes Global Copy has queued are sent to the secondaries, within
     the drain time (-drain, 30 seconds); then Global Copy stops sending,
     and the hosts' I/O is released: new writes wait in the queue.
  3. The remote storage console refreshes each secondary's FlashCopy
     journal (resyncflash B:C), one point in time for the whole session.
  4. Global Copy sends again.

C then holds the last consistency group.  After a disaster, on the remote
storage system: failoverpprc B:A makes B usable, and reverseflash B:C puts
the last consistency group back onto B.
"""

import asyncio
import time

from .model import DSError

MIN_INTERVAL = 10           # seconds between consistency groups
DEFAULT_DRAIN = 30          # seconds


class GlobalMirror:
    def __init__(self, storage, devices):
        self.storage = storage
        self.devices = devices
        self.tasks: dict[str, asyncio.Task] = {}
        storage.gmir = self

    @property
    def d(self):
        return self.storage.d

    @property
    def sessions(self) -> dict:
        return self.d.setdefault("gm_sessions", {})       # "LSS/ID" -> {"volumes": [...]}

    @property
    def masters(self) -> dict:
        return self.d.setdefault("gmir", {})              # "LSS/ID" -> Global Mirror state

    # ------------------------------------------------------------ sessions

    def _lss(self, lss: str, cmd: str) -> str:
        lss = lss.upper()
        if not (lss in self.d.get("lcus", {}) or lss in self.d.get("lss_fb", {})):
            raise DSError("CMUN03301E", f"{cmd}: LSS {lss} does not exist.")
        return lss

    @staticmethod
    def _sid(sid: str, cmd: str) -> str:
        try:
            n = int(sid, 16)
        except (TypeError, ValueError):
            n = 0
        if not 1 <= n <= 255:
            raise DSError("CMUN03302E", f"{cmd}: A session ID is 01-FF.")
        return f"{n:02X}"

    def _vols(self, lss: str, vols: list, cmd: str) -> list:
        out = []
        for v in vols:
            v = v.upper()
            x = self.d["volumes"].get(v)
            if not x or x["kind"] == "alias":
                raise DSError("CMUN03303E", f"{cmd}: Volume {v} does not exist or is an alias.")
            if v[:2] != lss:
                raise DSError("CMUN03304E", f"{cmd}: Volume {v} is not in LSS {lss}.")
            out.append(v)
        return out

    def mksession(self, lss: str, sid: str, vols: list) -> list:
        lss, sid = self._lss(lss, "mksession"), self._sid(sid, "mksession")
        if f"{lss}/{sid}" in self.sessions:
            raise DSError("CMUN03305E", f"mksession: Session {sid} of LSS {lss} already exists.")
        vols = self._vols(lss, vols, "mksession")
        self._not_in_other(vols, "", "mksession")
        self.sessions[f"{lss}/{sid}"] = {"volumes": sorted(set(vols)), "created": time.time()}
        self.storage.event("info", f"Global Mirror session {sid} of LSS {lss} opened")
        self.storage.save()
        return [f"CMUC00145I mksession: Session {sid} opened successfully."]

    def _not_in_other(self, vols: list, key: str, cmd: str):
        for k, sess in self.sessions.items():
            if k != key:
                both = sorted(set(vols) & set(sess["volumes"]))
                if both:
                    raise DSError("CMUN03306E", f"{cmd}: Volume {both[0]} is already in session {k.split('/')[1]} "
                                                f"of LSS {k.split('/')[0]}.")

    def _session(self, lss: str, sid: str, cmd: str) -> tuple[str, dict]:
        lss, sid = self._lss(lss, cmd), self._sid(sid, cmd)
        key = f"{lss}/{sid}"
        if key not in self.sessions:
            raise DSError("CMUN03307E", f"{cmd}: Session {sid} of LSS {lss} does not exist.")
        return key, self.sessions[key]

    def chsession(self, lss: str, sid: str, action: str, vols: list) -> list:
        key, sess = self._session(lss, sid, "chsession")
        action = (action or "").lower()
        if action not in ("add", "remove"):
            raise DSError("CMUN00013E", "chsession: -action is add or remove.")
        vols = self._vols(key[:2], vols, "chsession")
        if not vols:
            raise DSError("CMUN00011E", "chsession: Give the volumes (-volume).")
        if action == "add":
            self._not_in_other(vols, key, "chsession")
            sess["volumes"] = sorted(set(sess["volumes"]) | set(vols))
        else:
            sess["volumes"] = sorted(set(sess["volumes"]) - set(vols))
        self.storage.save()
        return [f"CMUC00147I chsession: Session {key[3:]} successfully modified."]

    def rmsession(self, lss: str, sid: str) -> list:
        key, _ = self._session(lss, sid, "rmsession")
        if key in self.masters:
            raise DSError("CMUN03308E", f"rmsession: Global Mirror is running for session {key[3:]}: rmgmir first.")
        del self.sessions[key]
        self.storage.event("info", f"Global Mirror session {key[3:]} of LSS {key[:2]} closed")
        self.storage.save()
        return [f"CMUC00146I rmsession: Session {key[3:]} closed successfully."]

    def session_rows(self, lss: str = "") -> list:
        rows = []
        for key, sess in sorted(self.sessions.items()):
            if lss and key[:2] != lss.upper():
                continue
            gm = self.masters.get(key)
            status = "CG In Progress" if gm and gm["state"] == "Running" else "Normal"
            for v in sess["volumes"] or [None]:
                pair = self._pair_of(v) if v else None
                rows.append({"lss": key[:2], "session": key[3:], "status": status, "volume": v or "-",
                             "volstatus": "Active" if pair and pair[1]["state"] == "Full Duplex" else "Join Pending" if v else "-",
                             "primary": ("Primary " + pair[1]["state"]) if pair else "-",
                             "secondary": "-", "firstpass": "True" if pair and pair[1]["state"] == "Full Duplex" else "False"})
        return rows

    def _pair_of(self, vid: str):
        for k, rec in self.storage.pprc.pairs.items():
            if k.split(":")[0] == vid:
                return k, rec
        return None

    # ------------------------------------------------------- Global Mirror

    def mkgmir(self, lss: str, sid: str, cginterval: int = 0, drain: int = DEFAULT_DRAIN, coordinate: int = 50) -> list:
        self.storage.need_copy("mkgmir")
        key, sess = self._session(lss, sid, "mkgmir")
        if self.masters:
            raise DSError("CMUN03309E", f"mkgmir: Global Mirror is already running for session "
                                        f"{next(iter(self.masters))[3:]}: one master per storage image.")
        if not sess["volumes"]:
            raise DSError("CMUN03310E", f"mkgmir: Session {key[3:]} has no volumes.")
        for v in sess["volumes"]:
            p = self._pair_of(v)
            if not p or p[1]["type"] != "gcp":
                raise DSError("CMUN03311E", f"mkgmir: Volume {v} is not the primary of a Global Copy pair.")
        if not 0 <= cginterval <= 65535 or not 1 <= drain <= 65535 or not 0 <= coordinate <= 65535:
            raise DSError("CMUN03312E", "mkgmir: -cginterval is 0-65535, -drain 1-65535 and -coordinate 0-65535.")
        self.masters[key] = {"state": "Running", "cginterval": cginterval, "drain": drain, "coordinate": coordinate,
                             "started": time.time(), "cgs": 0, "failed": 0, "last_cg": None, "seq": 0,
                             "fatal": "-", "last_error": None}
        self.storage.save()
        self._start(key)
        self.storage.event("info", f"Global Mirror started for session {key[3:]} of LSS {key[:2]}")
        return [f"CMUC00162I mkgmir: Global Mirror for session {key[3:]} successfully started."]

    def _master(self, lss: str, sid: str, cmd: str) -> tuple[str, dict]:
        key, _ = self._session(lss, sid, cmd)
        if key not in self.masters:
            raise DSError("CMUN03313E", f"{cmd}: Global Mirror is not running for session {key[3:]}.")
        return key, self.masters[key]

    def pausegmir(self, lss: str, sid: str) -> list:
        key, gm = self._master(lss, sid, "pausegmir")
        gm["state"] = "Paused"
        self._stop(key)
        self.storage.save()
        return [f"CMUC00163I pausegmir: Global Mirror for session {key[3:]} successfully paused."]

    def resumegmir(self, lss: str, sid: str) -> list:
        key, gm = self._master(lss, sid, "resumegmir")
        gm.update(state="Running", fatal="-")
        self.storage.save()
        self._start(key)
        return [f"CMUC00164I resumegmir: Global Mirror for session {key[3:]} successfully resumed."]

    def rmgmir(self, lss: str, sid: str) -> list:
        key, _ = self._master(lss, sid, "rmgmir")
        self._stop(key)
        del self.masters[key]
        self.storage.event("info", f"Global Mirror stopped for session {key[3:]} of LSS {key[:2]}")
        self.storage.save()
        return [f"CMUC00165I rmgmir: Global Mirror for session {key[3:]} successfully stopped."]

    def show(self, lss: str) -> dict:
        lss = self._lss(lss, "showgmir")
        key = next((k for k in self.masters if k[:2] == lss), None)
        if not key:
            raise DSError("CMUN03313E", f"showgmir: Global Mirror is not running on LSS {lss}.")
        gm = self.masters[key]
        tries = gm["cgs"] + gm["failed"]
        return {"lss": lss, "session": key[3:], **gm,
                "percent": 100 if not tries else round(100 * gm["cgs"] / tries)}

    # ------------------------------------------------------ the master

    def _start(self, key: str):
        if key not in self.tasks or self.tasks[key].done():
            try:
                self.tasks[key] = asyncio.get_running_loop().create_task(self._run(key))
            except RuntimeError:        # no event loop (the DSCLI tests): formed on demand
                pass

    def _stop(self, key: str):
        t = self.tasks.pop(key, None)
        if t:
            t.cancel()

    async def start(self):
        for key, gm in self.masters.items():
            if gm["state"] == "Running":
                self._start(key)

    async def stop(self):
        for key in list(self.tasks):
            self._stop(key)

    async def _run(self, key: str):
        while key in self.masters and self.masters[key]["state"] == "Running":
            await self.form(key)
            await asyncio.sleep(max(MIN_INTERVAL, self.masters.get(key, {}).get("cginterval", 0)))

    async def form(self, key: str) -> bool:
        """One consistency group; True if it was formed."""
        gm = self.masters[key]
        vols = list(self.sessions.get(key, {}).get("volumes", []))
        mirrors, why = [], None
        for v in vols:
            p = self._pair_of(v)
            m = self.storage.pprc.mirrors.get(p[0]) if p else None
            if not p or p[1]["type"] != "gcp" or not m or not m.live:
                why = f"the Global Copy pair of volume {v} is not active ({p[1]['state'] if p else 'no pair'})"
                break
            mirrors.append((p[0], p[1], m))
        if not mirrors and not why:
            why = "the session has no volumes"
        if not why:
            why = await self._form(gm, mirrors)
        if why:
            first = gm.get("last_error") is None
            gm.update(failed=gm["failed"] + 1, last_error=why, last_error_time=time.time())
            if first:
                self.storage.event("warning", f"Global Mirror session {key[3:]}: a consistency group was not formed: {why}")
        else:
            if gm.get("last_error"):
                self.storage.event("info", f"Global Mirror session {key[3:]}: consistency groups are formed again")
            gm.update(cgs=gm["cgs"] + 1, last_cg=time.time(), last_error=None)
        self.storage.save()
        return not why

    async def _form(self, gm: dict, mirrors: list) -> str | None:
        vols = [k.split(":")[0] for k, _, _ in mirrors]
        self.devices.hold(vols, "gmir", gm["drain"] + 5)
        stopped = []
        try:
            try:
                await asyncio.wait_for(asyncio.gather(*(m.drained() for _, _, m in mirrors)), gm["drain"])
            except asyncio.TimeoutError:
                return f"the writes were not sent to the secondaries within the drain time ({gm['drain']} s)"
            for _, _, m in mirrors:
                m.flowing.clear()
                stopped.append(m)
        finally:
            self.devices.release(vols, "gmir")
        try:
            seq = gm["seq"] + 1
            by_path = {}
            for k, rec, _ in mirrors:
                src, tgt = k.split(":")
                path = self.storage.pprc._path(src, tgt, rec["remotedev"])
                by_path.setdefault((path["url"], path["key"]), []).append(tgt)
            for (url, pkey), targets in by_path.items():
                await self.storage.pprc._remote(url, pkey, "POST", "/api/pprc-cg", json={"volumes": targets, "seq": str(seq)})
            gm["seq"] = seq
            return None
        except DSError as e:
            return e.text
        except Exception as e:      # noqa: BLE001 - the remote console cannot be reached
            return f"the remote storage system: {e}"
        finally:
            for m in stopped:
                m.flowing.set()
