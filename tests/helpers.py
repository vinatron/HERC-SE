"""Helpers for the tests: an HTTP client with a cookie jar, free ports, and
the consoles (tape library, storage system, SE, HMC) started as processes in
a test's own folder and set up as at their first logon."""
import http.cookiejar
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STUBS = os.path.join(ROOT, "tests", "stubs")
REAL_HERCULES = os.environ.get("HERC_TEST_HERCULES", "/opt/hercules/bin/hercules")
PASSWORD = "Passw0rd1"          # the admin password the tests give the tape and storage consoles


def real_hercules() -> bool:
    """Whether the tests run with a real Hercules (else the stand-ins)."""
    return os.environ.get("HERC_TEST_STUBS") != "1" and os.access(REAL_HERCULES, os.X_OK)


def hercules_bin() -> str:
    return REAL_HERCULES if real_hercules() else os.path.join(STUBS, "hercules")


def env() -> dict:
    hb = hercules_bin()
    return dict(os.environ, HERCULES_BIN=hb, PATH=os.path.dirname(hb) + os.pathsep + os.environ.get("PATH", ""),
                PYTHONUNBUFFERED="1")


class HTTPError(AssertionError):
    pass


class Client:
    """JSON requests with cookies (a logon session). call() returns the data;
    the status of the last request is in .status. A status not in ok raises,
    unless ok is None."""

    def __init__(self, base: str, token: str = ""):
        self.base = base.rstrip("/")
        self.token = token
        self.status = 0
        handlers = [urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())]
        if self.base.startswith("https://"):
            import ssl
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE      # the consoles' self-signed certificates
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.op = urllib.request.build_opener(*handlers)

    def __call__(self, method, path, body=None, ok=(200,), raw=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        h = {"Content-Type": "application/json"} if raw is None else {"Content-Type": "application/octet-stream"}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, method=method, headers=h, data=data)
        try:
            with self.op.open(req, timeout=120) as r:
                self.status, body_bytes, ctype = r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            self.status, body_bytes, ctype = e.code, e.read(), e.headers.get("Content-Type", "")
        if ctype.startswith("application/json") or body_bytes[:1] in (b"{", b"["):
            try:
                out = json.loads(body_bytes or b"{}")
            except ValueError:
                out = body_bytes
        else:
            out = body_bytes
        if ok and self.status not in ok:
            raise HTTPError(f"{method} {path}: HTTP {self.status}: {out!r}"[:600])
        return out

    def get(self, path, **kw):
        return self("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self("POST", path, {} if body is None else body, **kw)

    def put(self, path, body=None, **kw):
        return self("PUT", path, {} if body is None else body, **kw)

    def delete(self, path, **kw):
        return self("DELETE", path, **kw)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port: int, proc=None, secs: float = 20):
    end = time.time() + secs
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"the console ended at start (exit {proc.returncode})")
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"nothing listens on port {port}")


def setup_key(log: str, secs: float = 20) -> str:
    end = time.time() + secs
    while time.time() < end:
        m = re.findall(r"setup key\s+([0-9A-F]{8})", open(log).read())
        if m:
            return m[-1]
        time.sleep(0.1)
    raise RuntimeError(f"no setup key in {log}")


def processes_under(folder: str) -> list:
    """[(pid, command line)] of the processes whose command line names a path
    in folder."""
    out = []
    for p in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not p.isdigit() or int(p) == os.getpid():
            continue
        try:
            cmd = open(f"/proc/{p}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
            state = open(f"/proc/{p}/stat").read().split(") ")[-1][:1]
        except OSError:
            continue
        if folder in cmd and state != "Z":
            out.append((int(p), cmd))
    return out


def until(fn, secs: float = 20, step: float = 0.25):
    """fn() until it is true (or the time is up): its last value."""
    end = time.time() + secs
    while True:
        r = fn()
        if r or time.time() > end:
            return r
        time.sleep(step)


class Console:
    """A console process: kind tape, storage, se or hmc."""

    MODULES = {"tape": "hmcse.tape.server", "storage": "hmcse.storage.server", "se": "hmcse.se_server",
               "hmc": "hmcse.hmc_server"}

    def __init__(self, kind: str, folder: str, *args: str):
        self.kind, self.dir = kind, os.path.join(folder, f"{kind}-{free_port()}")
        os.makedirs(self.dir)
        self.port = free_port()
        self.url = f"{'https' if '--tls' in args else 'http'}://127.0.0.1:{self.port}"
        self.log = os.path.join(self.dir, "console.log")
        cmd = [sys.executable, "-m", self.MODULES[kind], "--port", str(self.port), "--config", os.path.join(self.dir, "c.json")]
        if kind != "hmc":
            cmd += ["--data", os.path.join(self.dir, "data")]
        self.cmd = cmd + list(args)
        self._start()

    def _start(self):
        self.proc = subprocess.Popen(self.cmd, cwd=ROOT, env=env(), start_new_session=True,
                                     stdout=open(self.log, "a"), stderr=subprocess.STDOUT)
        wait_port(self.port, self.proc)
        self.api = Client(self.url)

    def kill(self):
        """End the console at once, as a crash would (SIGKILL to its process
        group: an SE's Hercules processes end with it)."""
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait(15)
        time.sleep(0.5)

    def restart(self):
        """Start it again on the same configuration and data."""
        self._start()

    def stop(self) -> list:
        """Stop the console as a service manager would (SIGTERM, then SIGKILL
        after 70 seconds). Returns the processes it left running under its
        folder (its Hercules processes should not outlive it); they are ended."""
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(70)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        time.sleep(0.5)
        left = processes_under(self.dir)
        for pid, _ in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        return left

    def config(self) -> dict:
        return json.load(open(os.path.join(self.dir, "c.json")))

    # first-run setup, as each console asks for it at its first logon

    def setup_admin(self, password: str = PASSWORD):
        """Tape library and storage consoles: admin's new password with the setup key."""
        self.api.post("/api/login", {"user": "admin", "password": "admin"})
        self.api.post("/api/password", {"old": "admin", "new": password, "setup_key": setup_key(self.log)})
        return self.api

    def setup_se(self, serial: str, type_: str = "2818", model: str = "M05"):
        self.api.post("/api/setup", {"setup_key": setup_key(self.log), "password": "",
                                     "cpc": {"name": "", "type": type_, "model": model, "serial": serial}})
        self.api.post("/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
        self.cpc = serial
        return self.api

    def setup_hmc(self, name: str = "HMC1"):
        self.api.post("/api/setup", {"setup_key": setup_key(self.log), "console_name": name, "password": ""})
        self.api.post("/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
        return self.api

    def logon(self, user: str, password: str = "PASSWORD") -> Client:
        """Another session on the console (HMC or SE user IDs)."""
        c = Client(self.url)
        c.post("/api/logon", {"user": user, "password": password}, ok=None)
        return c
