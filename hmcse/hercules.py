"""Control of one Hercules process, which plays the part of one CPC image (LPAR).

Hercules is started with the EXTERNALGUI argument, which loads its dyngui
module.  In that mode:
  * commands are read from stdin,
  * log messages (HHCnnnnx hardware messages and SCLP console output from the
    guest operating system) are written to stdout,
  * machine status lines (STATUS=, SYS=, MIPS=, SIOS=, CPUPCTnn=) go to stderr.
"""

import asyncio
import os
import re
import signal
import time
from collections import deque
import ctypes

from . import processors

HERCULES_BIN = os.environ.get("HERCULES_BIN", "/opt/hercules/bin/hercules")


def end_orphans(root: str) -> list:
    """End the Hercules processes whose configuration file is under root and
    that this process did not start: those a console left running when it
    stopped without shutting down (a crash, a kill). They run on, but nothing
    controls them any more (their console pipes went with the console that
    started them), and they keep their ports and files. Returns
    [(pid, configuration file)]. Linux only (/proc); elsewhere nothing."""
    import signal
    import time as _time
    root = os.path.realpath(root) + os.sep
    found = []
    try:
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return []
    for pid in pids:
        if pid == os.getpid():
            continue
        try:
            argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
            argv = [a.decode(errors="replace") for a in argv if a]
            if not argv or not os.path.basename(argv[0]).startswith("hercules") or "-f" not in argv:
                continue
            cfg = argv[argv.index("-f") + 1]
            if not os.path.isabs(cfg):
                cfg = os.path.join(os.readlink(f"/proc/{pid}/cwd"), cfg)
            if os.path.realpath(cfg).startswith(root):
                found.append((pid, cfg))
        except (OSError, IndexError, ValueError):
            continue
    for pid, _ in found:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    end = _time.time() + 5
    for pid, _ in found:
        while _time.time() < end and os.path.exists(f"/proc/{pid}") and \
                not open(f"/proc/{pid}/stat").read().split(") ")[-1].startswith("Z"):
            _time.sleep(0.1)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return found

# Responses to the commands we send ourselves for polling are kept out of the
# hardware message log.
_QPROC_LINE = re.compile(r"^HHC17009I PROC (\w\w)(\w\w) (.) +(\d+)%")
_QPROC_HDR = re.compile(r"^HHC17007I NumCPU = (\d+).*MaxCPU = (\d+)")
_MSGID = re.compile(r"^(HHC\d{5}[A-Z])\s?(.*)$")
_ENGINE_SET = re.compile(r"^HHC00827I Processor \w\w([0-9A-F]{2}): engine [0-9A-F]+ type \d+ set: (\w\w)")
_BREAK = re.compile(r"^HHC02324I (\w+): PSW=(\w+) (\w+) INST=(\w+)\s+(.*?)\s*$")
_DISABLED_WAIT = re.compile(r"HHC00809I Processor (\w+): disabled wait state (\S+ \S+)")


def clock_offset(off) -> list:
    """TZOFFSET and YROFFSET statements for an image profile's Logical
    partition time offset: the guest's TOD clock is the CPC's time moved by it."""
    if not off:
        return []
    sign = "-" if off.get("direction") == "behind" else "+"
    out = []
    if off.get("hours") or off.get("minutes"):
        out.append(f"TZOFFSET  {sign}{int(off.get('hours', 0)):02d}{int(off.get('minutes', 0)):02d}")
    if off.get("years"):
        out.append(f"YROFFSET  {sign}{int(off['years'])}")
    return out


def build_config(profile: dict) -> str:
    """Turn an image activation profile into a Hercules configuration file."""
    lines = [
        "# Generated from the image activation profile; edit the profile, not this file.",
        f"ARCHMODE  {profile.get('archmode', 'z/Arch')}",
        f"MAINSIZE  {int(profile.get('mainsize', 1024))}",
        f"NUMCPU    {int(profile.get('numcpu', 1))}",
        f"MAXCPU    {max(int(profile.get('maxcpu', 0) or 0), int(profile.get('numcpu', 1)))}",
        ("ENGINES   " + processors.engines_text(processors.engines(processors.of_profile(profile))))
        if profile.get("processors") else "",
        f"CPUMODEL  {profile.get('cpumodel', '3906')}",
        f"CPUSERIAL {profile.get('cpuserial', '000001')}",
        f"LPARNAME  {profile.get('lparname', profile.get('name', 'IMAGE1'))[:8]}",
        f"LPARNUM   {profile.get('lparnum', '01')}",
        "PANOPT    RATE=500",
        # Console port for the HMC's integrated consoles; only the SE on this
        # machine connects to it.
        f"CNSLPORT  127.0.0.1:{int(profile['cnslport'])}" if profile.get("cnslport") else "",
        "OSTAILOR  " + profile.get("ostailor", "LINUX"),
        # Licensed mode (Hercules extension): RESTRICTED stops the CPs when a
        # licensed operating system (z/OS, z/VM, z/VSE, z/TPF) starts.
        "PGMPRDOS  " + ("LICENSED" if profile.get("pgmprdos") == "LICENSED" else "RESTRICTED"),
        *clock_offset(profile.get("time_offset")),
    ]
    lines = [l for l in lines if l]
    for extra in profile.get("statements", []):
        if extra.strip():
            lines.append(extra)
    lines.append("")
    lines.append("# I/O configuration")
    for dev in profile.get("devices", []):
        if dev.strip():
            lines.append(dev)
    return "\n".join(lines) + "\n"



_IFACE_OPENED = re.compile(r"HHC00901I \d:([0-9A-Fa-f]{4}) \S+: Interface (\S+), type \S+ opened")

def drop_ambient_caps():
    """In a Hercules process before it starts: drop any ambient capability
    the SE was given (CAP_NET_ADMIN, for the shared OSA ports), so Hercules
    runs with the user's own rights, as hercifc expects."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(47, 4, 0, 0, 0)     # PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL
    except (OSError, AttributeError):
        pass

class HerculesImage:
    """One image: a Hercules process plus its live state."""

    def __init__(self, name: str, workdir: str, emit):
        self.name = name
        self.workdir = workdir
        self.emit = emit  # async callable(event_dict)
        self.proc = None
        self.state = "not_activated"
        self.cpus = {}            # "CP00" -> {"state": "operating"|"stopped"|"stopping", "util": int}
        self.hao_index = []       # Automatic Operator: Hercules' rule index -> profile rule
        self.hao_hits = {}        # Hercules' rule index -> matches since the rules were given
        self.line_hooks = []      # fn(line) for each Hercules message line (tape libraries); not for queries
        self.os_hooks = []        # fn(text) for each operating system message (tape library mount requests)
        self.psw = ""
        self.target_cpu = ""
        self.wait = False
        self.checkstop = False
        self.loading = False
        self.disabled_wait = None
        self.instcount = 0
        self.run_numcpu = 0           # Hercules NUMCPU and MAXCPU now (qproc)
        self.run_maxcpu = 0
        self.engines = []             # Hercules engine type (CP, AP, IP, IL, CF) by CPU address
        self.ipl_at = None           # monotonic time Hercules echoed an ipl command
        self.ipl_error = None        # why the last ipl failed ("ipl failed: ...")
        self.ipl_ran = False         # a CP ran past the IPL PSW since the last ipl
        self.mips = 0.0
        self.sios = 0
        self.hw_messages = deque(maxlen=500)     # the message log keeps 500
        self.os_messages = deque(maxlen=5000)
        self._seq = 0
        self._tasks = []
        self._last_status_emit = 0.0
        self._os_partial = ""
        self.activated_at = None
        self.cnslport = None
        self.console_sessions = {}   # kind -> user holding the console
        self.mounted = {}            # devnum -> file mounted by Mount Media since activation
        self.removable = None        # the media library software assigned for the OS (sclproot), if any
        self.offline_chpids = set()  # channel paths configured off since activation
        self.osa_debug = set()       # OSA channel paths with the card trace on
        self.osa_disabled = set()    # OSA channel paths whose port is disabled
        self.ifaces = {}             # devnum -> host interface Hercules opened for it (HHC00901I)
        self.addr_match = None       # Stop on CP Address Match: {"from", "to", "set_by", "hit"}
        self._capture = None
        self._capture_last = 0.0
        self._capture_lock = asyncio.Lock()

    # ------------------------------------------------------------------ state

    def summary(self) -> dict:
        return {
            "name": self.name,
            "state": self.state,
            "status": self.status_text(),
            "cpus": self.cpus,
            "psw": self.psw,
            "target_cpu": self.target_cpu,
            "run_numcpu": self.run_numcpu,
            "run_maxcpu": self.run_maxcpu,
            "engines": self.engines,
            "mips": self.mips,
            "sios": self.sios,
            "disabled_wait": self.disabled_wait,
            "activated_at": self.activated_at,
            "address_match": self.addr_match,
            "removable_media": self.removable if self.running else None,
        }

    def status_text(self) -> str:
        if self.state == "not_activated":
            return "Not activated"
        if self.state == "activating":
            return "Activating"
        if self.state == "deactivating":
            return "Deactivating"
        if self.checkstop:
            return "Check stopped"
        if self.disabled_wait:
            return "Disabled wait"
        if self.loading:
            return "Loading"
        states = [c["state"] for c in self.cpus.values()]
        if states and all(s == "stopped" for s in states):
            return "Not operating"
        if states and any(s == "stopped" for s in states):
            return "Stopped CPs"
        return "Operating"

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    # ------------------------------------------------------------- lifecycle

    async def activate(self, profile: dict):
        if self.running:
            raise RuntimeError(f"Image {self.name} is already activated")
        await self._ended()     # the last process's ending must be handled first
        os.makedirs(self.workdir, exist_ok=True)
        self.cnslport = profile.get("cnslport")
        cfg_path = os.path.join(self.workdir, "hercules.cnf")
        with open(cfg_path, "w") as f:
            f.write(build_config(profile))
        self.state = "activating"
        self.engines = processors.engines(processors.of_profile(profile))
        self.cpus = {}
        self.hao_index, self.hao_hits = [], {}
        self.disabled_wait = None
        self.checkstop = False
        self.addr_match = None
        self.ifaces = {}
        await self._hw("SE0001I", f"Activation of image {self.name} started")
        self.proc = await asyncio.create_subprocess_exec(
            HERCULES_BIN, "-f", cfg_path, "EXTERNALGUI",
            cwd=self.workdir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            preexec_fn=drop_ambient_caps,
        )
        self.activated_at = time.time()
        self._tasks = [
            asyncio.create_task(self._read_log()),
            asyncio.create_task(self._read_status()),
            asyncio.create_task(self._poll()),
        ]
        self._exit_task = asyncio.create_task(self._watch_exit(self.proc, list(self._tasks)))
        await self.send("]CPUPCTALL=1")
        self.state = "active"
        await self._hw("SE0002I", f"Image {self.name} activated")
        await self._emit_status(force=True)

    async def deactivate(self):
        if not self.running:
            self.state = "not_activated"
            return
        self.state = "deactivating"
        await self._emit_status(force=True)
        await self.send("quit")
        try:
            await asyncio.wait_for(self.proc.wait(), timeout=20)
        except asyncio.TimeoutError:
            self.proc.kill()
            await self.proc.wait()
        await self._ended()

    async def _ended(self):
        """Wait until the ending of the last Hercules process is handled."""
        t = getattr(self, "_exit_task", None)
        if t and not t.done():
            await asyncio.shield(t)

    async def send(self, command: str):
        if not self.running:
            raise RuntimeError(f"Image {self.name} is not activated")
        self.proc.stdin.write((command + "\n").encode())
        await self.proc.stdin.drain()

    async def command(self, command: str):
        """A Hercules panel command entered by an operator."""
        await self._hw("SE0010I", f"Command: {command}")
        await self.send(command)

    async def query(self, command: str, quiet: float = 0.4, limit: float = 4.0) -> list[str]:
        """Run a display command and return its response lines instead of
        logging them as hardware messages."""
        async with self._capture_lock:
            self._capture = []
            self._capture_last = time.monotonic()
            start = self._capture_last
            try:
                await self.send(command)
                while True:
                    await asyncio.sleep(0.1)
                    now = time.monotonic()
                    if now - start > limit or (len(self._capture) > 1 and now - self._capture_last > quiet):
                        break
                return [l for l in self._capture if not l.startswith("HHC01603I")]
            finally:
                self._capture = None

    async def os_command(self, text: str, priority: bool = False):
        """Send text to the operating system through the SCLP console."""
        await self.send(("!" if priority else ".") + text)
        await self._os(("Priority message: " if priority else "> ") + text, echo=True)

    # --------------------------------------------------------- stream readers

    async def _read_log(self):
        stream = self.proc.stdout
        while True:
            raw = await stream.readline()
            if not raw:
                break
            line = raw.decode("latin-1").rstrip("\r\n")
            if line.startswith("HHC"):
                await self._handle_hhc(line)
            else:
                await self._os(line)

    async def _handle_hhc(self, line: str):
        for fn in list(self.line_hooks):
            try:
                fn(line)
            except Exception:       # noqa: BLE001 - a hook must not stop the log reader
                pass
        m = _IFACE_OPENED.match(line)
        if m:                                   # an OSA (LCS, QETH) or CTCI device's host interface
            self.ifaces[m.group(1).upper().zfill(4)] = m.group(2)
        if line.startswith("HHC00081I"):        # Automatic Operator: a rule matched
            m = re.match(r"HHC00081I Match at index (\d+)", line)
            if m:
                self.hao_hits[int(m.group(1))] = self.hao_hits.get(int(m.group(1)), 0) + 1
        m = _QPROC_HDR.match(line)
        if m:
            self.run_numcpu, self.run_maxcpu = int(m.group(1)), int(m.group(2))
            self._qproc_seen = set()
            return
        if line.startswith("HHC17008I"):
            return
        m = _QPROC_LINE.match(line)
        if m:
            cpu = m.group(1) + m.group(2)
            mark = m.group(3)
            state = {"-": "operating", ":": "stopping", "*": "stopped"}.get(mark, "unknown")
            self.cpus[cpu] = {"state": state, "util": int(m.group(4))}
            getattr(self, "_qproc_seen", set()).add(cpu)
            return
        if line.startswith("HHC17010I"):
            # end of qproc block: forget CPUs that were configured off
            seen = getattr(self, "_qproc_seen", None)
            if seen:
                for cpu in list(self.cpus):
                    if cpu not in seen:
                        del self.cpus[cpu]
            await self._emit_status(force=True)
            return
        if line.startswith("HHC01603I") and line[10:].strip() == "qproc":
            return
        if line.startswith("HHC01603I ipl") and line[10:13].lower() == "ipl":
            # A load starts: forget the last one's outcome.
            self.ipl_at = time.monotonic()
            self.ipl_error = None
            self.ipl_ran = False
            self.checkstop = False
            self.disabled_wait = None
        m = _ENGINE_SET.match(line)
        if m:
            a = int(m.group(1), 16)
            self.engines += ["CP"] * (a + 1 - len(self.engines))
            self.engines[a] = m.group(2)
        if "ipl failed" in line:
            self.ipl_error = line.split("ipl failed:", 1)[-1].strip()
        m = _BREAK.match(line)
        if m and self.addr_match:
            await self._address_matched(m)
        if self._capture is not None:
            self._capture.append(line)
            self._capture_last = time.monotonic()
            return
        m = _DISABLED_WAIT.search(line)
        if m:
            self.disabled_wait = m.group(2)
        if "HHC00811I" in line or "HHC01603I ipl" in line.lower():
            self.disabled_wait = None
        # (HHC00817I is "store status completed", not a check-stop.)
        if "check-stop" in line.lower() or "checkstop" in line.lower():
            self.checkstop = True
        mm = _MSGID.match(line)
        msgid, text = (mm.group(1), mm.group(2)) if mm else ("", line)
        await self._hw(msgid, text)

    # ------------------------------------------------- Stop on CP Address Match

    async def set_address_match(self, start: int, end: int, user: str):
        """Stop all CPs when a CP is about to run an instruction at an address
        from start to end (Hercules instruction break, "b")."""
        await self.send(f"b {start:X}-{end:X}")
        self.addr_match = {"from": f"{start:X}", "to": f"{end:X}", "set_by": user, "set_at": time.time(), "hit": None}
        where = f"{start:X}" if start == end else f"{start:X}-{end:X}"
        await self._hw("SE0050I", f"Stop on CP address match set for address {where}")
        await self._emit_status(force=True)

    async def reset_address_match(self):
        await self.send("s-")
        self.addr_match = None
        await self._hw("SE0051I", "Stop on CP address match reset")
        await self._emit_status(force=True)

    async def _address_matched(self, m):
        """A CP reached the address: Hercules stops only that CP, so stop the
        others, as the console stops all CPs on an address match."""
        cpu, addr = m.group(1), int(m.group(3), 16)
        am = self.addr_match
        if not int(am["from"], 16) <= addr <= int(am["to"], 16):
            return                      # instruction stepping entered as a Hercules command
        now = time.time()
        first = am["hit"] is None or now - am["hit"]["time"] > 2   # CPs reaching it together: one stop
        if first:
            am["hit"] = {"cpu": cpu, "psw": f"{m.group(2)} {m.group(3)}", "time": now,
                         "instruction": " ".join(f"{m.group(4)} {m.group(5)}".split()[:3])}
        am["hit"]["time"] = now
        await self.send("stopall")
        if first:
            await self._hw("SE0052I", f"Stop on CP address match: {cpu} reached address {addr:X}; all CPs stopped")
        await self.send("qproc")

    async def _read_status(self):
        stream = self.proc.stderr
        while True:
            raw = await stream.readline()
            if not raw:
                break
            line = raw.decode("latin-1").strip()
            if line.startswith("STATUS="):
                parts = line[7:].split()
                if len(parts) >= 6 and parts[1].startswith("PSW="):
                    self.target_cpu = parts[0]
                    self.psw = parts[1][4:] + " " + parts[2] + " " + parts[3]
                    flags = parts[4]
                    self.wait = flags[2] == "W"
                    self.loading = flags[3] == "L"
                    if flags[4] == "C":
                        self.checkstop = True
                    if not self.wait:
                        self.disabled_wait = None
                    m = re.search(r"instcount=(\d+)", line)
                    self.instcount = int(m.group(1)) if m else 0
                    # The load is done once a CP has run past the IPL PSW: a
                    # status line read after the ipl echo shows instructions
                    # executed and no wait.
                    if (self.ipl_at and not self.ipl_ran and time.monotonic() - self.ipl_at > 0.1
                            and self.instcount > 0 and not self.wait):
                        self.ipl_ran = True
            elif line.startswith("MIPS="):
                try:
                    self.mips = float(line[5:])
                except ValueError:
                    pass
            elif line.startswith("SIOS="):
                try:
                    self.sios = int(line[5:])
                except ValueError:
                    pass
            elif line.startswith("CPUPCT") and "=" in line:
                # CPUPCTnn: nn is the CPU address in decimal (dyngui's
                # "CPUPCT%02d"), whatever the engine type
                try:
                    addr = "%02X" % int(line[6:line.index("=")])
                    pct = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                for cpu in self.cpus:
                    if cpu[2:] == addr:
                        self.cpus[cpu]["util"] = pct
            await self._emit_status()

    async def _poll(self):
        await asyncio.sleep(1.0)
        while self.running:
            try:
                await self.send("qproc")
            except Exception:
                break
            await asyncio.sleep(2.0)

    async def _watch_exit(self, proc, tasks):
        rc = await proc.wait()
        # Hercules runs in its own process group (session).  A helper it
        # forked can outlive it (one forked for an LCS device's interface can
        # hang before it runs hercifc), so end the whole group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await asyncio.sleep(0.2)  # let the readers drain
        for t in tasks:
            t.cancel()
        self.state = "not_activated"
        self.cpus = {}
        self.run_numcpu = self.run_maxcpu = 0
        self.psw = ""
        self.mips = 0.0
        self.sios = 0
        self.activated_at = None
        await self._hw("SE0003I", f"Image {self.name} deactivated (Hercules ended, rc={rc})")
        await self._emit_status(force=True)

    # ---------------------------------------------------------------- events

    def _next(self):
        self._seq += 1
        return self._seq

    async def _hw(self, msgid: str, text: str):
        msg = {"seq": self._next(), "time": time.time(), "id": msgid, "text": text,
               "severity": (msgid[-1] if msgid else "I")}
        self.hw_messages.append(msg)
        await self.emit({"type": "hwmsg", "image": self.name, "msg": msg})

    async def _os(self, text: str, echo: bool = False):
        if not echo:
            for fn in list(self.os_hooks):
                try:
                    fn(text)
                except Exception:       # noqa: BLE001 - a hook must not stop the log reader
                    pass
        msg = {"seq": self._next(), "time": time.time(), "text": text, "echo": echo}
        self.os_messages.append(msg)
        await self.emit({"type": "osmsg", "image": self.name, "msg": msg})

    async def _emit_status(self, force: bool = False):
        now = time.monotonic()
        if not force and now - self._last_status_emit < 1.0:
            return
        self._last_status_emit = now
        await self.emit({"type": "status", "image": self.name, "summary": self.summary()})
