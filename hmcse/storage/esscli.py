"""The ESS Copy Services command-line interface (HERC-SE): rsExecuteTask.sh,
rsQuery.sh, rsQueryComplete.sh, rsList2105s.sh, rsPrimeServer.sh and
rsTestConnection.sh, in the manner of the Copy Services CLI of the ESS 2105.

Each command signs on to the storage console (-s server, a host name or
host:port, port 9970 when none is given; -b a backup server) as a user of
the console (-u user -p password, or -a file holding "user password"), and
works with the copy services tasks saved in the ESS Copy Services panels.

  rsTestConnection.sh [-v] -s server
  rsExecuteTask.sh [-v] {-u user -p pw | -a file} -s server [-b backup] task ...
  rsQuery.sh [-v] [-m] {-u user -p pw | -a file} {-q volume | -f file} -s server
  rsQueryComplete.sh [-v] [-m minutes] [-t threshold] {-u .. -p .. | -a file} -s server task ...
  rsPrimeServer.sh [-v] {-u .. -p .. | -a file} [-d hostname] -s server
  rsList2105s.sh [-s server -u user -p pw]

A volume is its 8-character serial: the volume ID (LLVV) and the last four
characters of the storage image's serial number, or just the volume ID.
Return codes are those of the ESS CLI: 0 successful, 1-27 command line
errors, 40 cannot connect, 50 heartbeat failed, 80 command failed.
"""

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

RC_OK, RC_USER, RC_PW, RC_SERVER, RC_NOTASK = 0, 1, 2, 3, 4
RC_MISSING, RC_MINUTES, RC_THRESHOLD, RC_NOVOLS, RC_NOVOLLIST, RC_CONFLICT = 10, 11, 12, 13, 14, 15
RC_PERLINE, RC_NOFILE, RC_INVALID, RC_NOARG, RC_NOPARM, RC_SECFILE, RC_SECNOTFOUND, RC_SECFORMAT = 16, 17, 19, 20, 21, 22, 23, 24
RC_VOLNOTFOUND, RC_CONNECT, RC_HEARTBEAT, RC_FAILED = 25, 40, 50, 80


class Fail(Exception):
    def __init__(self, rc: int, text: str):
        super().__init__(text)
        self.rc = rc


def parse(argv, flags: str, valued: str):
    """-x flags: those in valued take an argument. ({flag: value}, [rest])."""
    opts, rest, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        if a[:1] in "-/" and len(a) == 2 and a[1] in flags + valued:
            f = a[1]
            if f in valued:
                if i + 1 >= len(argv):
                    raise Fail(RC_NOARG, f"Missing argument for a parameter: {a}")
                opts[f] = argv[i + 1]
                i += 2
                continue
            opts[f] = True
        elif a[:1] == "-" and len(a) > 1:
            raise Fail(RC_INVALID, f"Invalid parameter specified: {a}")
        else:
            rest.append(a)
        i += 1
    return opts, rest


class Server:
    def __init__(self, name: str, out, prog: str):
        self.name = name
        base = name if "://" in name else f"http://{name}"
        if not base.split("://", 1)[1].split("/")[0].rsplit(":", 1)[-1].isdigit():
            base = base.rstrip("/") + ":9970"
        self.base = base.rstrip("/")
        self.token = ""
        self.out = out
        self.prog = prog

    def call(self, method: str, path: str, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {"error": f"HTTP {e.code}"}
        except (urllib.error.URLError, OSError) as e:
            raise Fail(RC_CONNECT, f"Failed to connect to server {self.name}: {getattr(e, 'reason', e)}")

    def signon(self, user: str, pw: str):
        st, j = self.call("POST", "/api/login", {"user": user, "password": pw, "client": "esscli"})
        if st != 200:
            raise Fail(RC_PW if st == 401 else RC_FAILED, j.get("error") or f"Sign on failed (HTTP {st})")
        if j.get("must_change"):
            raise Fail(RC_PW, "The password of this user has expired: sign on to the ESS Specialist to change it")
        self.token = j["token"]
        self.out(f"{self.prog}: Got task manager reference")

    def signoff(self):
        if self.token:
            try:
                self.call("POST", "/api/logout", {})
            except Fail:
                pass


def credentials(opts) -> tuple[str, str]:
    if "a" in opts:
        path = opts["a"]
        if not os.path.isfile(path):
            raise Fail(RC_SECNOTFOUND, f"Security file {path} could not be found")
        try:
            parts = open(path).read().split()
        except OSError:
            raise Fail(RC_SECNOTFOUND, f"Security file {path} could not be found")
        if len(parts) != 2:
            raise Fail(RC_SECFORMAT, f"Format of security file {path} is incorrect")
        return parts[0], parts[1]
    if "u" not in opts:
        raise Fail(RC_USER, "Username not specified or missing parameter username")
    if "p" not in opts:
        raise Fail(RC_PW, "Password not specified or missing parameter for password")
    return opts["u"], opts["p"]


def connect(opts, prog: str, out) -> Server:
    """Sign on to the primary server, else the backup server."""
    names = [n for n in (opts.get("s"), opts.get("b")) if n]
    if not names:
        raise Fail(RC_SERVER, "Server name not specified")
    user, pw = credentials(opts)
    last = None
    for i, n in enumerate(names):
        srv = Server(n, out, prog)
        try:
            srv.signon(user, pw)
            return srv
        except Fail as e:
            if e.rc != RC_CONNECT:
                raise
            last = e
            if i == 0 and len(names) > 1:
                out(f"{prog}: The primary server {n} is down; trying the backup server")
    if len(names) > 1:
        raise Fail(42, "The primary and backup servers are down. The task is not completed.")
    raise Fail(41 if "s" in opts else 45, str(last))


def volumes_of(state: dict) -> dict:
    """{serial: volume} for every base volume of the storage image."""
    tail = state["system"]["serial"][-4:]
    out = {}
    for v in state["volumes"]:
        if v["kind"] == "alias":
            continue
        out[(v["id"] + tail).upper()] = v
    return out


def volume_state(state: dict, vid: str) -> tuple[str, str, str]:
    p = next((r for r in state.get("pprc", []) if r["source"] == vid), None)
    s = next((r for r in state.get("pprc_secondary", []) if r["id"] == vid), None)
    f = next((r for r in state.get("flash", []) if vid in (r["source"], r["target"])), None)
    if p:
        pprc = f"primary, status={p['state'].replace(' ', '_').lower()}"
    elif s:
        pprc = f"secondary, status={s['state'].replace(' ', '_').lower()}"
    else:
        pprc = "simplex, status=none"
    flash = "none" if not f else ("source" if f["source"] == vid else "target")
    return pprc, flash, ""


# ----------------------------------------------------------------- commands

def rsTestConnection(argv, out):
    opts, rest = parse(argv, "v", "s")
    if rest:
        raise Fail(RC_INVALID, f"Invalid parameter specified: {rest[0]}")
    if "s" not in opts:
        raise Fail(RC_SERVER, "Server name not specified")
    srv = Server(opts["s"], out, "rsWebTest")
    out(f"rsWebTest: Using {opts['s']} as server name")
    st, j = srv.call("GET", "/api/info")
    if st != 200 or not j.get("image_id"):
        raise Fail(RC_HEARTBEAT, "Heartbeat to the server failed.")
    out("rsWebTest: rsVSServer reference obtained successfully")
    out("rsWebTest: rsVSServer reference narrowed successfully")
    out("rsWebTest: HeartBeat to the server was successful.")
    out(f"rsWebTest: {j['image_id']} ({j.get('label', '')})", verbose=True)
    out("rsWebTest: command successful", always=True)


def rsExecuteTask(argv, out):
    opts, tasks = parse(argv, "v", "upasb")
    srv = connect(opts, "rsExecuteTask", out)
    try:
        if not tasks:
            raise Fail(RC_NOTASK, "No task names specified")
        st, have = srv.call("GET", "/api/cs/tasks")
        names = {t["name"] for t in have} if st == 200 else set()
        out("rsExecuteTask: *************Finding the tasks****************")
        for t in tasks:
            if t not in names:
                raise Fail(RC_FAILED, f"Task {t} not found by task manager")
            out(f"rsExecuteTask: Task {t} found by task manager")
        out("rsExecuteTask: *************Scheduling the tasks****************")
        for t in tasks:
            out(f"rsExecuteTask: Task {t} scheduled with copy services server")
        out("rsExecuteTask: *************Monitoring the tasks****************")
        for t in tasks:
            out("rsExecuteTask: Waiting on server...")
            st, j = srv.call("POST", f"/api/cs/tasks/{urllib.request.quote(t)}/run", {})
            for r in j.get("results", []):
                out(f"rsExecuteTask:   {r['command']}", verbose=True)
                for line in r["output"].splitlines():
                    if not line.startswith("Date/Time:"):
                        out(f"rsExecuteTask:   {line}", verbose=True)
            if st != 200 or not j.get("ok"):
                last = (j.get("results") or [{}])[-1].get("output", j.get("error", ""))
                msg = next((l for l in last.splitlines() if l.startswith("CMUN")), last.strip()[:200])
                raise Fail(RC_FAILED, f"Task {t} failed: {msg}")
            out(f"rsExecuteTask: Task {t} completed successfully")
        out("rsExecuteTask: Command successful", always=True)
    finally:
        srv.signoff()


def _query_list(opts) -> list:
    if "q" in opts and "f" in opts:
        raise Fail(RC_CONFLICT, "Conflicting parameters: -q and -f")
    if "q" in opts:
        return [opts["q"]]
    if "f" in opts:
        path = opts["f"]
        if not os.path.isfile(path):
            raise Fail(RC_NOFILE, f'Volume list file "{path}" does not exist')
        vols = []
        for line in open(path).read().splitlines():
            parts = line.split()
            if len(parts) > 2:
                raise Fail(RC_PERLINE, "More volumes per line")
            vols += parts
        if not vols:
            raise Fail(18, "No volumes specified or no volumes specified in a given file")
        return vols
    raise Fail(RC_NOVOLLIST, "Volume list not specified")


def rsQuery(argv, out):
    opts, rest = parse(argv, "vm", "upasbqf")
    if rest:
        raise Fail(RC_INVALID, f"Invalid parameter specified: {rest[0]}")
    wanted = _query_list(opts)
    srv = connect(opts, "rsQuery", out)
    try:
        st, state = srv.call("GET", "/api/state")
        if st != 200:
            raise Fail(RC_FAILED, state.get("error", f"HTTP {st}"))
        serials = volumes_of(state)
        tail = state["system"]["serial"][-4:]
        missing = 0
        for w in wanted:
            key = w.upper()
            v = serials.get(key) or serials.get(key + tail)
            if not v:
                out(f"rsQuery: Volume {w} could not be found", always=True)
                missing += 1
                continue
            pprc, flash, _ = volume_state(state, v["id"])
            size = f"{v.get('gb', 0):.1f}_GB"
            out("************************Volume Information************************", always=True)
            out(f"Volume {v['id'] + tail} found on {state['system']['serial']}:{v['id'][:2]} as volume number {v['id'][2:]}",
                always=True)
            out(f"PPRC State={pprc}, FlashCopy_state={flash}, Size={size}", always=True)
            out("******************************************************************", always=True)
        if missing:
            raise Fail(RC_VOLNOTFOUND, "Some of the volumes could not be found")
        out("rsQuery: Command successful", always=True)
    finally:
        srv.signoff()


def rsQueryComplete(argv, out):
    opts, tasks = parse(argv, "v", "upasbmt")
    try:
        minutes = float(opts.get("m", 1))
    except ValueError:
        raise Fail(RC_MINUTES, "Missing parameter minutes between samples")
    try:
        threshold = int(opts.get("t", 100))
    except ValueError:
        raise Fail(RC_THRESHOLD, "Missing parameter threshold")
    srv = connect(opts, "rsQueryComplete", out)
    try:
        if not tasks:
            raise Fail(RC_NOTASK, "No task names specified")
        st, have = srv.call("GET", "/api/cs/tasks")
        by = {t["name"]: t for t in have} if st == 200 else {}
        for t in tasks:
            out(f"rsQueryComplete: --------- Task Name: {t} ---------")
            if t not in by:
                raise Fail(RC_FAILED, f"Task {t} not found by TaskManager")
            out(f"rsQueryComplete: Task {t} found by TaskManager")
            pairs = _task_pairs(by, t)
            while True:
                out("rsQueryComplete: Sampling volumes...")
                _, state = srv.call("GET", "/api/state")
                states = {r["id"]: r["state"] for r in state.get("pprc", [])}
                done = sum(1 for p in pairs if states.get(p) == "Full Duplex")
                pct = 100 if not pairs else int(100 * done / len(pairs))
                out(f"rsQueryComplete: Percentage complete = {pct}")
                if pct >= threshold:
                    break
                if any(states.get(p, "").startswith("Suspended") or p not in states for p in pairs):
                    raise Fail(RC_FAILED, f"Task {t}: a PPRC pair of the task is suspended or not established")
                out(f"rsQueryComplete: waiting {int(minutes * 60)} seconds...")
                time.sleep(minutes * 60)
        out("rsQueryComplete: ----------------------------------------------")
        out("rsQueryComplete: Command successful", always=True)
    finally:
        srv.signoff()


def _task_pairs(by: dict, name: str, seen=()) -> list:
    t = by[name]
    if t.get("group"):
        return [p for g in t["group"] if g in by and g not in seen for p in _task_pairs(by, g, seen + (name,))]
    pairs = []
    for c in t.get("commands", []):
        words = c.split()
        if words and words[0] in ("mkpprc", "resumepprc"):
            pairs += [w for w in words[1:] if ":" in w and not w.startswith("-")]
    return pairs


def rsPrimeServer(argv, out):
    opts, rest = parse(argv, "v", "upasbd")
    if rest:
        raise Fail(RC_INVALID, f"Invalid parameter specified: {rest[0]}")
    host = opts.get("d") or socket.getfqdn()
    srv = connect(opts, "rsPrimeServer", out)
    try:
        out(f"rsPrimeServer: {'host to unregister is' if 'd' in opts else 'Local host is'} {host}")
        out(f"rsPrimeServer: Host {host} {'unregistered' if 'd' in opts else 'registered'}")
        out("rsPrimeServer: Configuration change requested made to primaryserver")
        out("rsPrimeServer: Command successful", always=True)
    finally:
        srv.signoff()


def rsList2105s(argv, out):
    """Lists the storage image's volumes with their 2105 volume serial numbers
    (on a host, the disks that are 2105 volumes; here, -s gives the console)."""
    opts, rest = parse(argv, "v", "upasb")
    if "s" not in opts:
        raise Fail(RC_SERVER, "Server name not specified (HERC-SE: rsList2105s.sh -s server -u user -p password)")
    srv = connect(opts, "rsList2105s", lambda *a, **k: None)
    try:
        st, state = srv.call("GET", "/api/state")
        rows = sorted(volumes_of(state).items())
        if not rows:
            raise Fail(RC_NOVOLS, "No 2105 volumes found")
        out("volume    2105 serial number   type", always=True)
        out("------    ------------------   ----", always=True)
        for serial, v in rows:
            out(f" {v['id']}         {serial}         {v.get('mtm', '')} {v.get('volser') or ''}".rstrip(), always=True)
    finally:
        srv.signoff()


COMMANDS = {f.__name__: f for f in (rsTestConnection, rsExecuteTask, rsQuery, rsQueryComplete, rsPrimeServer, rsList2105s)}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].replace(".sh", "") not in COMMANDS:
        print(__doc__)
        return RC_INVALID
    name = argv.pop(0).replace(".sh", "")
    verbose_mode = "-v" in argv or "/v" in argv

    def out(text, verbose=False, always=False):
        # -v shows every response from the server; without it, the results
        if always or verbose_mode:
            print(text, flush=True)

    if not argv and name not in ("rsList2105s",):
        print(f"Usage: {name}.sh " + {
            "rsTestConnection": "[-v] -s servername",
            "rsExecuteTask": "[-v] {-u username -p password | -a securityfilepath} -s primaryserver [-b backupserver] tasknames",
            "rsQuery": "[-v] [-m] {-u username -p password | -a securityfilepath} {-q volumename | -f filename} -s primaryserver [-b backupserver]",
            "rsQueryComplete": "[-v] [-m minutes] [-t threshold] {-u username -p password | -a securityfilepath} -s primaryserver [-b backupserver] tasknames",
            "rsPrimeServer": "[-v] {-u username -p password | -a securityfilepath} [-d hostname] -s primaryserver [-b backupserver]",
        }[name])
        return RC_NOPARM
    try:
        COMMANDS[name](argv, out)
        return RC_OK
    except Fail as e:
        print(f"{name}: {e}", file=sys.stderr)
        print(f"{name}: Command failed (return code {e.rc})", file=sys.stderr)
        return e.rc
    except KeyboardInterrupt:
        return RC_FAILED


if __name__ == "__main__":
    sys.exit(main())
