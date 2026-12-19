"""The storage system's device servers: one Hercules process for each LCU
(CKD) and each FB LSS, serving that LSS's volumes with Hercules' Shared
Device Server.

Each server owns the volume files of its LSS (in their extent pools'
directories) under device numbers equal to the volume IDs (LLVV) and listens
on a loopback port of its own.  Volumes created, expanded or deleted while it
runs are attached or detached at once (Hercules attach / detach commands).

Hosts reach a server only through an attachment tunnel (server.py), which
picks the server from the volume ID of the first request and checks every
request's volume against the host connection's volume group.  The tunnel also
counts the requests (I/O operations) and bytes of each volume for the
performance graphs.
"""

import asyncio
import hashlib
import collections
import os
import re
import signal
import socket
import time

from ..hercules import HERCULES_BIN, build_config
from ..shared_io import listen_addresses

# Hercules shared device protocol (shared.h): 8-byte header cmd, code,
# devnum, len, id; request commands
SHRD_READ, SHRD_WRITE, SHRD_START = 0xE8, 0xE9, 0xE2


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LssServer:
    """The Hercules process of one LSS."""

    def __init__(self, owner: "DeviceServers", lss: str):
        self.owner = owner
        self.lss = lss
        self.proc = None
        self.port = None
        self.started = None
        self.log = collections.deque(maxlen=200)
        self.attached: dict[str, str] = {}       # volume ID -> file
        self.stopping = False
        self.tasks = []
        self.lock = asyncio.Lock()
        self.waiters: set = set()        # queues that get each log line (command_wait)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def wanted(self) -> dict:
        st = self.owner.storage
        out = {}
        for vid, v in st.d["volumes"].items():
            if vid[:2] == self.lss and v["kind"] in ("ckd", "fb") and os.path.isfile(st.vol_file(v)):
                out[vid] = st.vol_file(v)
        return out

    def statement(self, vid: str, path: str) -> str:
        v = self.owner.storage.d["volumes"][vid]
        devtype = "9336" if v["kind"] == "fb" else v["datatype"].split("-")[0]
        # a shadow file name, so that copy services can freeze the volume's
        # file (sf+) without stopping its I/O; no shadow file exists until then
        shadow = os.path.join(os.path.dirname(path), ".shadow")
        os.makedirs(shadow, exist_ok=True)
        sf = os.path.join(shadow, f"{vid}_*{os.path.splitext(path)[1]}")
        cu = self.owner.storage.cu_option(v)
        return f"{vid} {devtype} {path} sf={sf}" + (f" cu={cu}" if cu else "")

    async def start(self):
        async with self.lock:
            if self.running:
                return
            st = self.owner.storage
            work = os.path.join(st.data_dir, "servers", f"LSS{self.lss}")
            os.makedirs(work, exist_ok=True)
            self.port = free_port()
            wanted = self.wanted()
            cfg = os.path.join(work, "hercules.cnf")
            with open(cfg, "w") as f:
                f.write(build_config({
                    "archmode": "z/Arch", "mainsize": 2, "numcpu": 0, "maxcpu": 0, "cpumodel": "2834",
                    "cpuserial": hashlib.sha1(st.d["serial"].encode()).hexdigest()[:6].upper(), "lparname": f"DSLSS{self.lss}",
                    "lparnum": "01", "statements": [f"SHRDPORT  {self.port}"],
                    "devices": [self.statement(v, p) for v, p in sorted(wanted.items())],
                }))
            self.stopping = False
            self.log.clear()
            self.proc = await asyncio.create_subprocess_exec(
                HERCULES_BIN, "-f", cfg, "EXTERNALGUI", cwd=work, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
            self.tasks = [asyncio.create_task(self._read(self.proc.stdout, True)),
                          asyncio.create_task(self._read(self.proc.stderr, False))]
            asyncio.create_task(self._watch(self.proc))
            for _ in range(100):
                if not self.running or listen_addresses(self.port):
                    break
                await asyncio.sleep(0.1)
            if not self.running or not listen_addresses(self.port):
                tail = [l for l in self.log if re.match(r"HHC\d+[ES]", l)][-3:]
                await self._stop()
                self.owner.storage.event("error", f"The device server of LSS {self.lss} did not start"
                                         + (": " + " ".join(tail) if tail else ""))
                return
            self.attached = wanted
            self.started = time.time()

    async def stop(self):
        async with self.lock:
            await self._stop()

    async def _stop(self):
        if not self.running:
            return
        self.stopping = True
        try:
            self.proc.stdin.write(b"quit\n")
            await self.proc.stdin.drain()
            await asyncio.wait_for(self.proc.wait(), 20)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            self.proc.kill()
            await self.proc.wait()

    async def _read(self, stream, keep: bool):
        while True:
            line = await stream.readline()
            if not line:
                return
            if keep:
                t = line.decode(errors="replace").rstrip()
                if t:
                    self.log.append(t)
                    for q in list(self.waiters):
                        q.put_nowait(t)

    async def _watch(self, proc):
        rc = await proc.wait()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        for t in self.tasks:
            t.cancel()
        if proc is not self.proc:
            return
        self.started = None
        self.attached = {}
        if not self.stopping:
            self.owner.storage.event("error", f"The device server of LSS {self.lss} ended unexpectedly (rc={rc}); "
                                              "it is restarted")
            self.owner.storage.save()
            await asyncio.sleep(2)
            if self.lss in self.owner.servers and self.owner.active:
                await self.start()

    async def command_wait(self, text: str, ok: str, bad: str, timeout: float = 60) -> tuple[bool, str]:
        """Run a Hercules command and wait for a log line matching ok (True)
        or bad (False); (False, why) when it does not come in time."""
        if not self.running:
            return False, f"the device server of LSS {self.lss} is not running"
        q = asyncio.Queue()
        self.waiters.add(q)
        try:
            await self.command(text)
            end = asyncio.get_running_loop().time() + timeout
            while True:
                left = end - asyncio.get_running_loop().time()
                if left <= 0:
                    return False, f"no answer to {text}"
                try:
                    line = await asyncio.wait_for(q.get(), left)
                except asyncio.TimeoutError:
                    return False, f"no answer to {text}"
                if re.search(bad, line):
                    return False, line
                if re.search(ok, line):
                    return True, line
        finally:
            self.waiters.discard(q)

    async def command(self, text: str):
        if self.running:
            self.proc.stdin.write(text.encode() + b"\n")
            await self.proc.stdin.drain()

    async def sync(self):
        """Attach the volumes created and detach those deleted since it started."""
        async with self.lock:
            if not self.running:
                return
            wanted = self.wanted()
            for vid in sorted(set(self.attached) - set(wanted)):
                await self.command(f"detach {vid}")
                self.attached.pop(vid, None)
            for vid in sorted(set(wanted) - set(self.attached)):
                await self.command("attach " + self.statement(vid, wanted[vid]))
                self.attached[vid] = wanted[vid]

    async def detach(self, vid: str):
        async with self.lock:
            if self.running and vid in self.attached:
                await self.command(f"detach {vid}")
                self.attached.pop(vid, None)


class DeviceServers:
    """All the LSS servers of the storage image, started with the console."""

    def __init__(self, storage):
        self.storage = storage
        self.servers: dict[str, LssServer] = {}
        self.active = False
        self.stats = collections.defaultdict(lambda: {"ops": 0, "read": 0, "write": 0, "bytes_in": 0, "bytes_out": 0})
        self.samples = collections.deque(maxlen=360)       # (time, ops, bytes) every 10 s
        self.connections: dict[str, dict] = {}
        # Copy services freeze volumes: the attachment tunnels hold their
        # hosts' requests for them until thawed (a consistency group).
        self.frozen: set = set()
        self.thawed = asyncio.Event()
        self.thawed.set()
        # Volumes held after a copy service ends (mkflash -freeze, Global
        # Mirror's consistency group formation): volume -> (owner, until).
        # Their hosts' requests wait until released or the time is up.
        self.held: dict[str, tuple] = {}
        self._wake = asyncio.Event()
        storage.listeners.append(self._changed)

    def lsss(self) -> list:
        return sorted(set(self.storage.d["lcus"]) | set(self.storage.d["lss_fb"]))

    async def start(self):
        self.active = True
        for lss in self.lsss():
            await self._ensure(lss)
        asyncio.create_task(self._sample())

    async def stop(self):
        self.active = False
        await asyncio.gather(*(s.stop() for s in self.servers.values()), return_exceptions=True)

    async def _ensure(self, lss: str):
        s = self.servers.get(lss)
        if not s:
            s = self.servers[lss] = LssServer(self, lss)
        if not s.running:
            await s.start()
        # volumes created while it was starting are attached now
        await s.sync()

    def _changed(self, kind: str, ident: str):
        if not self.active:
            return
        loop = asyncio.get_event_loop()
        if kind == "lss":
            if ident in self.lsss():
                loop.create_task(self._ensure(ident))
            else:
                s = self.servers.pop(ident, None)
                if s:
                    loop.create_task(s.stop())
        elif kind in ("volume", "volume-gone"):
            loop.create_task(self._ensure(ident[:2]))
        elif kind == "volume-offline":
            # the volume's file is copied and replaced right after this
            # returns: detach it now, so Hercules writes its cached tracks
            # and closes the file first
            s = self.servers.get(ident[:2])
            if s and s.running and ident in s.attached:
                s.proc.stdin.write(f"detach {ident}\n".encode())
                s.attached.pop(ident, None)
                time.sleep(1.5)

    def freeze(self, vids):
        self.frozen |= set(vids)
        self.thawed.clear()

    def thaw(self):
        self.frozen = set()
        self.thawed.set()
        self._notify()

    def _notify(self):
        self._wake.set()
        self._wake = asyncio.Event()

    def hold(self, vids, owner: str, seconds: float):
        until = time.time() + seconds
        for v in vids:
            self.held[v] = (owner, until)

    def release(self, vids=None, owner: str | None = None) -> list:
        """Release held volumes (all of the owner's, or those given): their ids."""
        out = [v for v, (o, _) in self.held.items() if (vids is None or v in vids) and (owner is None or o == owner)]
        for v in out:
            del self.held[v]
        if out:
            self._notify()
        return sorted(out)

    def expire_holds(self) -> list:
        """Holds whose time is up end (the volumes' extended long busy
        timeout): (volume, owner) of each."""
        now = time.time()
        out = [(v, o) for v, (o, until) in self.held.items() if now >= until]
        for v, o in out:
            del self.held[v]
        if out:
            self._notify()
            for o in sorted({o for _, o in out}):
                vols = sorted(v for v, x in out if x == o)
                self.storage.event("warning", f"The consistency group hold of volume(s) {', '.join(vols)} ({o}) timed out; "
                                              "their hosts' I/O goes on")
        return out

    def is_frozen(self, vid: str) -> bool:
        return vid in self.frozen or vid in self.held

    async def wait_thawed(self, vid: str):
        """Until no copy service freezes or holds vid."""
        while self.is_frozen(vid):
            ev = self._wake
            try:
                await asyncio.wait_for(ev.wait(), 1)
            except asyncio.TimeoutError:
                self.expire_holds()

    def server_of(self, vid: str):
        s = self.servers.get(vid[:2])
        return s if s and s.running and vid in s.attached else None

    def port_of(self, vid: str):
        s = self.servers.get(vid[:2])
        return s.port if s and s.running and vid in s.attached else None

    async def _sample(self):
        last = (0, 0)
        while self.active:
            await asyncio.sleep(10)
            ops = sum(x["ops"] for x in self.stats.values())
            b = sum(x["bytes_in"] + x["bytes_out"] for x in self.stats.values())
            self.samples.append({"t": time.time(), "iops": (ops - last[0]) / 10, "mbps": (b - last[1]) / 10 / 1e6,
                                 "conns": len(self.connections)})
            last = (ops, b)
            try:
                self.storage.check_pools()      # written space-efficient volumes take more extents
            except Exception:       # noqa: BLE001 - the sampler keeps going
                pass

    def status(self) -> list:
        return [{"lss": k, "running": s.running, "port": s.port if s.running else None, "started": s.started,
                 "volumes": sorted(s.attached), "log": list(s.log)[-30:]} for k, s in sorted(self.servers.items())]
