"""TSSC: the cluster's service console, after the TS3000 System Console.

The service representative's view of the cluster, apart from the
Management Interface: the attached system and its heartbeat, service
events (problems) with their reference codes, a health check, data
collection for problem determination, call home and remote support
settings, and the code levels.

HERC-SE makes no outbound connection: call home and remote support are
settings and records only; a test call home says so.
"""

import csv
import io
import json
import os
import shutil
import subprocess
import tarfile
import time

from .. import __version__
from ..media import utility
from .model import TLError

COUNTRY_RE = r"^[A-Z]{2}$"


def problems(lib) -> list:
    return lib.d.setdefault("problems", [])


def open_problem(lib, ref: str, text: str, severity: str = "error", source: str = "cluster") -> dict | None:
    """A new service event, unless the same one is open already."""
    pl = problems(lib)
    for p in pl:
        if p["status"] == "open" and p["ref"] == ref and p["text"] == text:
            p["count"] = p.get("count", 1) + 1
            p["last"] = time.time()
            return None
    n = max([int(p["id"]) for p in pl] or [0]) + 1
    p = {"id": f"{n:05d}", "time": time.time(), "last": time.time(), "ref": ref, "text": text, "severity": severity,
         "source": source, "status": "open", "count": 1, "called_home": None, "notes": []}
    pl.append(p)
    del pl[:-500]
    if lib.d.get("callhome", {}).get("enabled") and severity == "error":
        p["called_home"] = {"time": time.time(), "result": "recorded (HERC-SE makes no outbound call)"}
    return p


def ref_for(text: str) -> str:
    """The reference code of a problem from an event: its TLnnnnE message
    number, or TS9000 for an event without one."""
    import re
    m = re.search(r"\bTL(\d{4})E\b", text)
    return f"TS{m.group(1)}" if m else "TS9000"


class Service:
    def __init__(self, lib):
        self.lib = lib

    @property
    def d(self) -> dict:
        return self.lib.d

    # ------------------------------------------------------------- state

    def state(self) -> dict:
        d, sm = self.d, self.lib.summary()
        pl = problems(self.lib)
        return {
            "system": {"name": d["name"], "mtm": self.lib.m["mtm"], "label": self.lib.m["label"], "serial": d["serial"], "library_id": d["library_id"],
                       "composite_id": d["composite_id"], "state": d.get("cluster_state", "online"),
                       "heartbeat": time.time(), "installed": d.get("installed"), "drives": self.lib.drives,
                       "drives_in_use": sm["drives_in_use"], "volumes": sm["volumes"], "hosts": sm["hosts"],
                       "cache_used": sm["cache_used"], "cache_size": sm["cache_size"],
                       "open_problems": sum(1 for p in pl if p["status"] == "open")},
            "problems": list(reversed(pl)),
            "health": d.get("health_check"),
            "collections": list(reversed(d.get("collections", [])))[:50],
            "callhome": self.callhome(),
            "remote": d.get("remote", {"allowed": False, "log": []}),
            "levels": self.levels(),
            "events": d.get("events", [])[-300:],
        }

    def levels(self) -> list:
        rows = [("Cluster code", f"HERC-SE {__version__}"), ("Machine type-model", self.lib.m["mtm"]),
                ("Python", ".".join(map(str, __import__("sys").version_info[:3])))]
        for tool in ("hetinit", "hetmap"):
            try:
                out = subprocess.run([utility(tool)], capture_output=True, text=True, timeout=10).stdout
                ver = next((ln.split("version", 1)[1].strip() for ln in out.splitlines() if "version" in ln), "installed")
            except Exception as e:      # noqa: BLE001
                ver = f"not available ({e})"
            rows.append((f"Hercules {tool}", ver))
        return [{"component": a, "level": b} for a, b in rows]

    # ---------------------------------------------------------- problems

    def problem(self, pid: str, action: str, note: str, user: str) -> dict:
        p = next((x for x in problems(self.lib) if x["id"] == pid), None)
        if not p:
            raise TLError("TL0901E", f"There is no service event {pid}.")
        if action == "close":
            if p["status"] == "closed":
                raise TLError("TL0902E", f"Service event {pid} is closed already.")
            p["status"], p["closed"] = "closed", {"time": time.time(), "user": user}
        elif action == "reopen":
            if p["status"] == "open":
                raise TLError("TL0902E", f"Service event {pid} is open.")
            p["status"] = "open"
            p.pop("closed", None)
        elif action == "callhome":
            p["called_home"] = {"time": time.time(), "user": user, "result": "recorded (HERC-SE makes no outbound call)"}
        elif action != "note":
            raise TLError("TL0903E", "The action is close, reopen, callhome or note.")
        if note.strip():
            p["notes"].append({"time": time.time(), "user": user, "text": note.strip()[:500]})
        elif action == "note":
            raise TLError("TL0904E", "Type the note.")
        self.lib.event("info", f"Service event {pid} ({p['ref']}): {action}", user)
        self.lib.save()
        self.lib.notify("service", pid)
        return p

    # ------------------------------------------------------- health check

    def health_check(self, user: str) -> dict:
        """Checks the cluster as a service representative would before and
        after a repair; each failure opens a service event."""
        lib, d = self.lib, self.d
        res = []

        def add(check, result, detail, ref=None):
            res.append({"check": check, "result": result, "detail": detail})
            if result == "fail" and ref:
                open_problem(lib, ref, detail, "error", "health check")

        cache = lib.cache_dir
        ok = os.path.isdir(cache) and os.access(cache, os.W_OK)
        add("Tape volume cache directory", "ok" if ok else "fail",
            f"{cache} is {'writable' if ok else 'missing or not writable'}", "TS0101")
        try:
            du = shutil.disk_usage(cache)
            pct = 100 * du.free / du.total
            add("Cache file system free space", "ok" if pct >= 5 else "fail",
                f"{du.free >> 30} GiB free of {du.total >> 30} GiB ({pct:.0f}%)", "TS0102")
        except OSError as e:
            add("Cache file system free space", "fail", str(e), "TS0102")
        sm = lib.summary()
        use = 100 * sm["cache_used"] / sm["cache_size"] if sm["cache_size"] else 0
        add("Cache utilization", "ok" if use < 90 else "warn",
            f"{use:.1f}% of the configured cache size used", None)
        missing = [v for v, r in d["volumes"].items() if not r.get("migrated") and not os.path.exists(lib.vol_file(v))]
        for v in missing[:20]:
            open_problem(lib, "TS0301", f"Virtual volume {v} has no file in the tape volume cache", "error", "health check")
        add("Virtual volume files", "fail" if missing else "ok",
            f"{len(missing)} of {len(d['volumes'])} volumes have no file" + (f": {', '.join(missing[:8])}" if missing else ""), None)
        try:
            orphans = [f[:-4] for f in os.listdir(cache) if f.endswith(".het") and f[:-4] not in d["volumes"]]
        except OSError:
            orphans = []
        add("Files without a volume", "warn" if orphans else "ok",
            f"{len(orphans)} file(s) in the cache belong to no volume" + (f": {', '.join(orphans[:8])}" if orphans else ""), None)
        bad = [k for k, r in d["drives"].items() if r.get("volume") not in d["volumes"] or r.get("host") not in d["hosts"]]
        add("Virtual drive mounts", "fail" if bad else "ok",
            f"{len(bad)} drive(s) hold a volume or host that no longer exists" if bad else f"{len(d['drives'])} mount(s) consistent",
            "TS0401")
        if lib.back.on:
            b = lib.back
            lost = [v for v, r in d["volumes"].items() if r.get("tape") and not os.path.exists(
                os.path.join(b.cart_dir(r["tape"]["cartridge"]), f"{v}.het"))]
            for v in lost[:20]:
                open_problem(lib, "TS1101", f"The tape copy of virtual volume {v} is missing from cartridge "
                                            f"{d['volumes'][v]['tape']['cartridge']}", "error", "health check")
            add("Tape copies on cartridges", "fail" if lost else "ok",
                f"{len(lost)} tape copies missing" + (f": {', '.join(lost[:8])}" if lost else ""), None)
            online = sum(1 for x in b.d["drives"].values() if x["state"] == "online")
            add("Physical drives", "ok" if online == len(b.d["drives"]) else "warn" if online else "fail",
                f"{online} of {len(b.d['drives'])} online", "TS1102")
            scratch = sum(1 for x in b.d["cartridges"].values() if x["state"] == "scratch")
            add("Scratch cartridges", "ok" if scratch else "warn", f"{scratch} scratch cartridge(s) in {b.d['name']}", None)
            add("Premigration queue", "ok" if len(b.queue()) < 100 else "warn", f"{len(b.queue())} volume(s) waiting", None)
        for tool in ("hetinit", "hetmap"):
            try:
                utility(tool)
                add(f"Hercules utility {tool}", "ok", "installed", None)
            except RuntimeError as e:
                add(f"Hercules utility {tool}", "fail", str(e), "TS0501")
        add("Cluster state", "ok" if d.get("cluster_state", "online") == "online" else "warn",
            "Online" if d.get("cluster_state", "online") == "online" else "Service Prep: no new mounts", None)
        hc = {"time": time.time(), "user": user, "results": res,
              "summary": "fail" if any(r["result"] == "fail" for r in res) else
                         "warn" if any(r["result"] == "warn" for r in res) else "ok"}
        d["health_check"] = hc
        lib.event("warning" if hc["summary"] == "fail" else "info",
                  f"Health check: {sum(r['result'] == 'fail' for r in res)} failed, "
                  f"{sum(r['result'] == 'warn' for r in res)} warning(s)", user)
        lib.save()
        lib.notify("service", "health")
        return hc

    # -------------------------------------------------------- data collection

    def collect(self, user: str) -> tuple[str, bytes]:
        """The cluster's data for problem determination, as a .tar.gz:
        configuration without passwords or attachment keys, events, service
        events, volumes, drives and the last health check."""
        lib, d = self.lib, self.d
        conf = json.loads(json.dumps(d))
        for u in conf.get("users", {}).values():
            u.pop("password", None)
            u.pop("history", None)
        for h in conf.get("hosts", {}).values():
            h.pop("key", None)
        conf.pop("events", None)
        conf.pop("problems", None)
        conf.pop("collections", None)

        def table(rows, cols):
            s = io.StringIO()
            w = csv.writer(s)
            w.writerow(cols)
            for r in rows:
                w.writerow([r.get(c, "") for c in cols])
            return s.getvalue()

        files = {
            "cluster.json": json.dumps(conf, indent=1, sort_keys=True),
            "events.csv": table([{**e, "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["time"]))}
                                 for e in d.get("events", [])], ["time", "severity", "user", "text"]),
            "service-events.json": json.dumps(problems(lib), indent=1),
            "volumes.csv": table([lib.vol_row(v) for v in sorted(d["volumes"])],
                                 ["volser", "media", "category", "state", "drive_name", "host_name", "size", "mounts", "sg", "mc", "sc", "dc"]),
            "drives.csv": table(lib.drive_rows(), ["name", "cuadd", "unitadd", "devnum", "state", "volume", "host_name", "previous"]),
            "health-check.json": json.dumps(d.get("health_check"), indent=1),
            "levels.txt": "\n".join(f"{r['component']}: {r['level']}" for r in self.levels()) + "\n",
        }
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"{d['name']}-{stamp}"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for fn, text in files.items():
                data = text.encode()
                ti = tarfile.TarInfo(f"{name}/{fn}")
                ti.size, ti.mtime = len(data), int(time.time())
                tar.addfile(ti, io.BytesIO(data))
        blob = buf.getvalue()
        d.setdefault("collections", []).append({"time": time.time(), "user": user, "name": name + ".tar.gz", "size": len(blob)})
        del d["collections"][:-100]
        lib.event("info", f"Data collection {name}.tar.gz ({len(blob)} bytes)", user)
        lib.save()
        lib.notify("service", "collect")
        return name + ".tar.gz", blob

    # ---------------------------------------------------------- call home

    def callhome(self) -> dict:
        c = {"enabled": False, "company": "", "contact": "", "phone": "", "email": "", "country": "", "server": "", "tests": []}
        c.update(self.d.get("callhome", {}))
        return c

    def set_callhome(self, body: dict, user: str) -> dict:
        import re
        c = self.callhome()
        for k in ("company", "contact", "phone", "email", "server"):
            if k in body:
                c[k] = str(body[k]).strip()[:80]
        if "country" in body:
            cc = str(body["country"]).strip().upper()
            if cc and not re.match(COUNTRY_RE, cc):
                raise TLError("TL0911E", "The country is a two-letter code, for example US or DE.")
            c["country"] = cc
        if "enabled" in body:
            c["enabled"] = bool(body["enabled"])
        if c["enabled"] and not (c["company"] and c["contact"] and c["phone"]):
            raise TLError("TL0912E", "Call home needs the company, a contact and a phone number.")
        self.d["callhome"] = c
        self.lib.event("info", f"Call home {'enabled' if c['enabled'] else 'disabled'}; settings changed", user)
        self.lib.save()
        self.lib.notify("service", "callhome")
        return c

    def test_callhome(self, user: str) -> dict:
        c = self.callhome()
        if not c["enabled"]:
            raise TLError("TL0913E", "Enable call home first.")
        t = {"time": time.time(), "user": user,
             "result": "Test record made. HERC-SE makes no outbound connection: nothing was sent."}
        c["tests"] = (c.get("tests", []) + [t])[-20:]
        self.d["callhome"] = c
        self.lib.event("info", "Call home test: recorded, nothing sent", user)
        self.lib.save()
        self.lib.notify("service", "callhome")
        return t

    # ------------------------------------------------------ remote support

    def set_remote(self, allowed: bool, user: str) -> dict:
        r = self.d.setdefault("remote", {"allowed": False, "log": []})
        r["allowed"] = bool(allowed)
        r.setdefault("log", []).append({"time": time.time(), "user": user,
                                        "text": "Remote support allowed" if allowed else "Remote support not allowed"})
        del r["log"][:-50]
        self.lib.event("info", "Remote support " + ("allowed" if allowed else "not allowed"), user)
        self.lib.save()
        self.lib.notify("service", "remote")
        return r
