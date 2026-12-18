#!/usr/bin/env python3
"""End-to-end check of a tape library with its physical library (TS7700T
back end) and two CPCs, run on one machine:

  CPC 1 (profile mode, 0580 = VTD000) answers a z/OS-style scratch mount
  request (IEF233A), its guest program writes the volume and unloads it; the
  library premigrates it to a cartridge and it is removed from the cache;
  CPC 2 (IOCP mode, CNTLUNIT UNIT=3490,CUADD=1: 0590 = VTD010) answers a
  specific mount request (IEC501A), which recalls the volume from its
  cartridge, and its guest program reads what CPC 1 wrote. A mount from CPC 1
  meanwhile is refused; LI REQ runs from CPC 2's console; deactivating the
  partition gives the volume back; the service console's health check passes.

    HERCULES_BIN=/opt/hercules/bin/hercules python3 examples/tape-library-test/e2e.py [WORKDIR]

Needs Hercules (with hetinit) and ports 39991, 39965 and 39966. Everything
is created under WORKDIR (default: a new temporary directory), which is left
there for a look at the logs. Exit status 0 when every check passes.
"""
import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
D = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="tape-e2e-")
PROG = os.path.join(D, "prog")
TL, SE1, SE2 = 39991, 39965, 39966
HB = os.environ.get("HERCULES_BIN", "/opt/hercules/bin/hercules")
env = dict(os.environ, HERCULES_BIN=HB, PATH=os.path.dirname(HB) + ":" + os.environ["PATH"])
print(f"working directory: {D}")
subprocess.run([sys.executable, os.path.join(HERE, "mktapeprog.py"), PROG, "write", "0580"], check=True)
subprocess.run([sys.executable, os.path.join(HERE, "mktapeprog.py"), PROG, "read:b", "0590"], check=True)


class Client:
    def __init__(self, base):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, method, path, body=None, ok=(200,)):
        req = urllib.request.Request(self.base + path, method=method, headers={"Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.op.open(req, timeout=120) as r:
                st, data = r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            st, data = e.code, json.loads(e.read() or b"{}")
        if ok and st not in ok:
            raise SystemExit(f"{method} {path}: {st} {data}")
        return data


def key_from(log):
    for _ in range(100):
        m = re.search(r"setup key\s+([0-9A-F]{8})", open(log).read())
        if m:
            return m.group(1)
        time.sleep(0.2)


def wait(port):
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            time.sleep(0.2)


def psw(se, C, img, since):
    """The disabled wait PSW the guest program ends with."""
    for _ in range(40):
        ms = se("GET", f"{C}/images/{img}/messages")
        ms = ms if isinstance(ms, list) else ms.get("messages", [])
        for m in ms:
            g = m.get("time", 0) >= since and re.search(r"disabled wait state ([0-9A-F]{8} [0-9A-F]{8})", m["text"])
            if g:
                return g.group(1)
        time.sleep(0.5)
    return None


IOCP = """         ID    MSG1='TAPE',SYSTEM=(2828,1)
         RESOURCE PARTITION=((CSS(0),(P1,1)))
         CHPID PATH=(CSS(0),50),SHARED,PART=((P1)),TYPE=FC
         CHPID PATH=(CSS(0),05),SHARED,PART=((P1)),TYPE=CNC
         CNTLUNIT CUNUMBR=0590,PATH=((CSS(0),50)),UNIT=3490,CUADD=1,UNITADD=((00,16))
         IODEVICE ADDRESS=(0590,16),CUNUMBR=0590,UNIT=3490,UNITADD=00
         CNTLUNIT CUNUMBR=000C,PATH=((CSS(0),05)),UNIT=3505
         IODEVICE ADDRESS=0009,CUNUMBR=000C,UNIT=3215
"""
for sub in ("tl", "se1", "se2"):
    os.makedirs(f"{D}/{sub}", exist_ok=True)
procs = [subprocess.Popen([sys.executable, "-m", "hmcse.tape.server", "--port", str(TL), "--config", f"{D}/tl/c.json",
                           "--data", f"{D}/tl/data"], cwd=REPO, env=env, start_new_session=True,
                          stdout=open(f"{D}/tl/log", "w"), stderr=subprocess.STDOUT)]
for sub, port in (("se1", SE1), ("se2", SE2)):
    procs.append(subprocess.Popen([sys.executable, "-m", "hmcse.se_server", "--port", str(port), "--config", f"{D}/{sub}/c.json",
                                   "--data", f"{D}/{sub}/data"], cwd=REPO, env=env, start_new_session=True,
                                  stdout=open(f"{D}/{sub}/log", "w"), stderr=subprocess.STDOUT))
for p in (TL, SE1, SE2):
    wait(p)
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def msgs(se, C, img, since, pat):
    ms = se("GET", f"{C}/images/{img}/messages")
    ms = ms if isinstance(ms, list) else ms.get("messages", [])
    return [m["text"] for m in ms if m.get("time", 0) >= since and re.search(pat, (m.get("id") or "") + " " + m["text"])]


def vol(v):
    return {x["volser"]: x for x in tl("GET", "/api/state")["volumes"]}[v]


def until(fn, secs=20):
    for _ in range(secs * 2):
        r = fn()
        if r:
            return r
        time.sleep(0.5)
    return fn()


try:
    tl = Client(f"http://127.0.0.1:{TL}")
    tl("POST", "/api/login", {"user": "admin", "password": "admin"})
    tl("POST", "/api/password", {"old": "admin", "new": "Passw0rd1", "setup_key": key_from(f"{D}/tl/log")})
    tl("POST", "/api/volumes/insert", {"first": "L00000", "count": 3, "category": "0002"})
    tl("PUT", "/api/library/settings", {"enabled": True, "capacity_mib": 64})
    tl("POST", "/api/library/io/insert", {"first": "JE0001", "count": 2, "media": "JE"})
    tl("POST", "/api/library/io/close", {})
    h1 = tl("POST", "/api/hosts", {"name": "0A0001"})["result"]; h2 = tl("POST", "/api/hosts", {"name": "0B0002"})["result"]
    k1 = tl("GET", f"/api/hosts/{h1}/key")["key"]; k2 = tl("GET", f"/api/hosts/{h2}/key")["key"]
    st = tl("GET", "/api/state")["system"]; LIB = st["library_id"]
    se1 = Client(f"http://127.0.0.1:{SE1}"); se2 = Client(f"http://127.0.0.1:{SE2}")
    se1("POST", "/api/setup", {"setup_key": key_from(f"{D}/se1/log"), "password": "", "cpc": {"name": "", "type": "2818", "model": "M05", "serial": "0A0001"}})
    se2("POST", "/api/setup", {"setup_key": key_from(f"{D}/se2/log"), "password": "", "cpc": {"name": "", "type": "2828", "model": "H06", "serial": "0B0002"}})
    for se in (se1, se2):
        se("POST", "/api/logon", {"user": "SYSPROG", "password": "PASSWORD"})
    C1, C2 = "/api/cpcs/0A0001", "/api/cpcs/0B0002"
    se1("PUT", C1 + "/tape-libraries/TL01", {"url": f"http://127.0.0.1:{TL}", "key": k1})
    se2("PUT", C2 + "/tape-libraries/TL01", {"url": f"http://127.0.0.1:{TL}", "key": k2, "chpids": "50"})
    se1("PUT", C1 + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                              "devices": ["0009 3215", "0580 3490 tl:TL01/VTD000"]})
    se2("PUT", C2 + "/images/P1/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1, "devices": ["0009 3215"]})
    se2("PUT", C2 + "/iocds/A0/source", {"source": IOCP})
    assert se2("POST", C2 + "/iocds/A0/build")["ok"]
    se2("PUT", C2 + "/profiles/reset/TAPERST", {"description": "IOCDS A0", "partitions": ["P1"], "load_delay": 0, "iocds": "A0"})
    se2("POST", C2 + "/profiles/assign", {"name": "TAPERST"})
    time.sleep(3)
    se1("POST", C1 + "/images/GUEST/actions/activate", {})
    se2("POST", C2 + "/actions/activate", {})
    until(lambda: {i["name"]: i for i in se2("GET", "/api/cpcs")[0]["images"]}.get("P1", {}).get("state") not in (None, "not_activated", "activating"), 60)
    time.sleep(3)
    hc1 = lambda c: se1("POST", C1 + "/images/GUEST/actions/hercules_command", {"command": c})
    hc2 = lambda c: se2("POST", C2 + "/images/P1/actions/hercules_command", {"command": c})

    # 1. CPC 1: a scratch mount request, answered by the SE; the guest writes the volume
    t = time.time(); hc1("msg * IEF233A M 0580,SCRTCH,SL,WRITEJOB,STEP1")
    m = until(lambda: msgs(se1, C1, "GUEST", t, r"SE009[01]"), 20)
    V = (re.search(r"[Vv]olume (\w+)", m[0]) or [None, None])[1] if m else None
    check("CPC 1 scratch mount request answered", V, m[0][:100] if m else "no message")
    t = time.time(); se1("POST", C1 + "/images/GUEST/actions/load", {"address": PROG + "/write.ins", "clear": True, "timeout": 60})
    r = psw(se1, C1, "GUEST", t); check("CPC 1 writes the volume (600D)", "600D" in str(r), str(r))
    se1("POST", C1 + "/images/GUEST/actions/mount", {"devnum": "0580"}, ok=None)            # unload
    w = until(lambda: vol(V)["written"] and not vol(V)["host"], 20)
    check("the written volume is given back to the library", w, f"{vol(V)['size']} bytes")
    # 2. the back end premigrates it; it is then removed from the cache
    p = until(lambda: vol(V)["pvol"], 20)
    check("premigrated to a cartridge", p, f"{vol(V)['state']} on {vol(V)['pvol']}")
    check("remove from cache", tl("POST", "/api/volumes/removecache", {"volsers": [V]}, ok=None).get("ok"))
    check("the cache copy is gone (migrated)", vol(V)["state"] == "Migrated" and not os.path.exists(f"{D}/tl/data/cache/{V}.het"), vol(V)["state"])
    # 3. CPC 2: a specific mount request recalls it; the guest reads it
    t = time.time(); hc2(f"msg * IEC501A M 0590,{V},SL,READJOB,STEP1")
    m = until(lambda: msgs(se2, C2, "P1", t, r"SE009[01]"), 30)
    check("CPC 2 specific mount request answered", m and "mounted" in m[0], m[0][:100] if m else "no message")
    ev = [e["text"] for e in tl("GET", "/api/state")["events"] if "recalled" in e["text"]]
    check("recalled from its cartridge", any(V in e for e in ev), ev[-1] if ev else "no recall event")
    t = time.time(); se2("POST", C2 + "/images/P1/actions/load", {"address": PROG + "/read-b.ins", "clear": True, "timeout": 60})
    r = psw(se2, C2, "P1", t); check("CPC 2 reads what CPC 1 wrote (600D)", "600D" in str(r), str(r))
    # 4. a second mount of the volume while CPC 2 holds it is refused
    r = se1("POST", C1 + "/tape-libraries-mount", {"image": "GUEST", "devnum": "0580", "volser": V}, ok=None)
    check("CPC 1 cannot mount it while CPC 2 has it", "error" in r and "TL0505E" in r["error"], r.get("error", str(r))[:100])
    # 5. LI REQ from CPC 2's console
    def console(seq):
        return [x["text"] for x in se2("GET", f"{C2}/images/P1/messages?kind=os&after={seq}")]
    last = max([x["seq"] for x in se2("GET", f"{C2}/images/P1/messages?kind=os")] or [0])
    hc2(f"msg * LI REQ,{LIB},LVOL,{V}")
    out = until(lambda: [l for l in console(last) if "CBR1280I" in l or "STORAGE" in l or "PHYSICAL" in l], 10)
    check("LI REQ LVOL on CPC 2's console", any("PHYSICAL VOLUME: JE" in l for l in console(last)), " / ".join(l.strip() for l in console(last) if "STORAGE" in l or "PHYSICAL" in l)[:160])
    last = max([x["seq"] for x in se2("GET", f"{C2}/images/P1/messages?kind=os")] or [0])
    hc2(f"msg * LI REQ,{LIB},RECALLQ")
    until(lambda: [l for l in console(last) if "RECALLS SINCE" in l], 10)
    check("LI REQ RECALLQ counts the recall", any("RECALLS SINCE INSTALL: 1" in l for l in console(last)), " ".join(l.strip() for l in console(last) if "RECALLS" in l)[:100])
    # 6. deactivation releases the drive; the volume stays premigrated (unchanged)
    se2("POST", C2 + "/images/P1/actions/deactivate", {})
    rel = until(lambda: not vol(V)["host"], 20)
    check("deactivating CPC 2's partition gives the volume back", rel, f"{vol(V)['state']}, drives in use: {[d['name'] for d in tl('GET', '/api/state')['drives'] if d['volume']]}")
    check("unchanged volume keeps its tape copy", vol(V)["state"] == "Premigrated" and vol(V)["pvol"], f"{vol(V)['state']} {vol(V)['pvol']}")
    # 7. the service console's health check passes
    hc = tl("POST", "/api/tssc/health", {})["result"]
    check("TSSC health check", hc["summary"] == "ok", [(x["check"], x["result"]) for x in hc["results"] if x["result"] != "ok"])
    se1("POST", C1 + "/images/GUEST/actions/deactivate", {})
    time.sleep(5)
    check("nothing left mounted", not [d for d in tl("GET", "/api/state")["drives"] if d["volume"]])
    print("library events:", [e["text"][:90] for e in tl("GET", "/api/state")["events"]][-14:])
finally:
    for p in procs:
        try:
            os.killpg(p.pid, 15)
        except ProcessLookupError:
            pass
    time.sleep(2)
print(f"\n{sum(ok for _, ok in RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if RESULTS and all(ok for _, ok in RESULTS) else 1)
