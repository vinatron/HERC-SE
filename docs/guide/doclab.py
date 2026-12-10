#!/usr/bin/env python3
"""The documentation lab: a Support Element and an HMC set up with enough
configuration for every window of the user's guide to show something real.

    python3 docs/guide/doclab.py DIR          start, set up, and leave running
    python3 docs/guide/doclab.py DIR --stop   stop a lab started in DIR

DIR must be new (or empty): the consoles keep their configuration and data
there.  The SEs listen on 9950 (CPC 03E5DE, a 2818-M05) and 9951 (CPC 0714C7,
a 2828-H06), the HMC on 9960; all use the default user IDs and passwords.  The
HMC's Shared DASD Server gives volume SHR100 to LINUX01 (03E5DE) and PRODA
(0714C7).  CPC 0714C7 runs in IOCP Mode (examples/shared-osa.iocp): PRODA and
PRODB share OSA-ICC channel E0, on port 3272, and OSA-Express channels D0
(OSE) and D1 (OSD), whose shared ports are host bridges (this needs the
CAP_NET_ADMIN capability), and tape drives 0580-0581 on channel 06: PRODA has
the device map's tape, backup.aws, and PRODB's 0580 waits for it.  LINUX01 0E40 has a CTC
connection to TEST02 0E41 (the CTC page of the image profile), and the HMC
connects LINUX01 0E60 to PRODA 0E60 (CTC Connections).  Run it from the repository root,
with Hercules in /opt/hercules (or HERCULES_BIN set).  capture.js then takes
the screenshots.  The DS8884 storage console listens on 9970 (user admin,
password passw0rd): CKD and FB extent pools, LCUs 80 and 81, a FICON host
connection for each CPC, and storage system DS01 on both SEs; TEST02 has
volume 8000 as device 0B80.
"""
import http.cookiejar
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tarfile
import io
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SE_PORT, SE2_PORT, HMC_PORT = 9950, 9951, 9960
STORAGE_PORT = 9970
STORAGE_PASSWORD = "passw0rd"
CPC, CPC2 = "03E5DE", "0714C7"


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, method, path, body=None, ok=(200,)):
        req = urllib.request.Request(self.base + path, method=method, headers={"Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(req, timeout=120) as r:
                status, data = r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            status, data = e.code, json.loads(e.read() or b"{}")
        if ok and status not in ok:
            sys.exit(f"doclab: {method} {path}: {status} {data}")
        return data

    def logon(self, user, password="PASSWORD"):
        self("POST", "/api/logon", {"user": user, "password": password})
        return self


def wait_port(port):
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            time.sleep(0.2)
    sys.exit(f"doclab: nothing listens on port {port}")


def setup_key(log):
    for _ in range(100):
        keys = re.findall(r"setup key\s+([0-9A-F]{8})", open(log).read())
        if keys:
            return keys[-1]
        time.sleep(0.2)
    sys.exit(f"doclab: no setup key in {log}")


def start(d):
    for sub in ("se", "se2", "hmc", "storage"):
        os.makedirs(f"{d}/{sub}", exist_ok=True)
    env = dict(os.environ)
    if os.path.isdir("/opt/hercules/bin"):
        env["PATH"] = "/opt/hercules/bin:" + env["PATH"]
        env.setdefault("LD_LIBRARY_PATH", "/opt/hercules/lib")
    se = subprocess.Popen([sys.executable, "-m", "hmcse.se_server", "--port", str(SE_PORT), "--config", d + "/se/se_config.json",
                           "--data", d + "/se/data", "--background", "zseries"], cwd=ROOT, env=env, start_new_session=True,
                          stdout=open(d + "/se/console.log", "a"), stderr=subprocess.STDOUT)
    se2 = subprocess.Popen([sys.executable, "-m", "hmcse.se_server", "--port", str(SE2_PORT), "--config", d + "/se2/se_config.json",
                            "--data", d + "/se2/data", "--background", "zseries"], cwd=ROOT, env=env, start_new_session=True,
                           stdout=open(d + "/se2/console.log", "a"), stderr=subprocess.STDOUT)
    hmc = subprocess.Popen([sys.executable, "-m", "hmcse.hmc_server", "--port", str(HMC_PORT), "--config", d + "/hmc/hmc_config.json"],
                           cwd=ROOT, env=env, start_new_session=True, stdout=open(d + "/hmc/console.log", "a"), stderr=subprocess.STDOUT)
    storage = subprocess.Popen([sys.executable, "-m", "hmcse.storage.server", "--port", str(STORAGE_PORT), "--config",
                                d + "/storage/storage_config.json", "--data", d + "/storage/data"], cwd=ROOT, env=env,
                               start_new_session=True, stdout=open(d + "/storage/console.log", "a"), stderr=subprocess.STDOUT)
    with open(d + "/pids", "w") as f:
        f.write(f"{se.pid} {se2.pid} {hmc.pid} {storage.pid}\n")
    wait_port(SE_PORT)
    wait_port(SE2_PORT)
    wait_port(HMC_PORT)
    wait_port(STORAGE_PORT)


def stop(d):
    try:
        pids = open(d + "/pids").read().split()
    except OSError:
        return
    for p in pids:
        try:
            os.killpg(int(p), signal.SIGTERM)
        except (OSError, ValueError):
            pass


OSC = {"server": {"ports": {"0": {"name": "OSC_PORT_0", "host_ip": "127.0.0.1", "port": 3270, "subnet": "255.255.255.0",
                                  "frame": "DIX", "mtu": 1492}}, "gateway": "0.0.0.0"},
       "sessions": [{"index": 1, "css": 0, "iid": 1, "device": "0700", "lu": "LNXCONS", "type": 2, "dhd": 60},
                    {"index": 2, "css": 0, "iid": 1, "device": "0701", "lu": "LNXTERM", "type": 1},
                    {"index": 3, "css": 0, "iid": 1, "device": "0702", "lu": "LNXPRT", "type": 3}],
       "validate": True}


def storage_system(d) -> dict:
    """The DS8884 storage console: pools, LCUs, volumes and host connections.
    Returns the attachment key of each CPC's host connection."""
    ds = Client(f"http://127.0.0.1:{STORAGE_PORT}")
    ds("POST", "/api/login", {"user": "admin", "password": "admin"})
    ds("POST", "/api/password", {"old": "admin", "new": STORAGE_PASSWORD, "setup_key": setup_key(d + "/storage/console.log")})
    ds("POST", "/api/login", {"user": "admin", "password": STORAGE_PASSWORD})
    ds("PUT", "/api/settings", {"setup_done": True, "login_message": "DS8884 of the HERC-SE documentation lab."})
    for c in ["chsi -name DS8884-LAB -desc \"Documentation lab\" -", "mkextpool -rankgrp 0 -stgtype ckd zpool_0",
              "mkextpool -rankgrp 1 -stgtype ckd zpool_1", "mkextpool -rankgrp 0 -stgtype fb ospool_2",
              "mkextpool -rankgrp 1 -stgtype fb ospool_3"] + \
             [f"mkarray -raidtype 6 -arsite S{i}" for i in range(1, 7)] + \
             ["mkrank -array A0 -stgtype ckd -extpool P0", "mkrank -array A1 -stgtype ckd -extpool P1",
              "mkrank -array A2 -stgtype ckd -extpool P0", "mkrank -array A3 -stgtype ckd -extpool P1",
              "mkrank -array A4 -stgtype fb -extpool P2", "mkrank -array A5 -stgtype fb -extpool P3",
              "mklcu -qty 2 -id 80 -ss 8080 -lcutype 3990-6",
              "mkckdvol -extpool P0 -cap 10017 -name sys_#h -volser SY 8000-8007",
              "mkckdvol -extpool P1 -cap 3339 -name work_#h -volser WK 8100-8103",
              "mkaliasvol -base 8000-8003 -order decrement -qty 1 80FF",
              "mkfbvol -extpool P2 -cap 20 -name lnx_#h 1000-1001", "mkvolgrp -type scsimask -volume 1000-1001 linuxvg",
              f'mkhostconnect -profile "IBM System z - FICON" -host {CPC} {CPC}',
              f'mkhostconnect -profile "IBM System z - FICON" -host {CPC2} {CPC2}',
              'mkhostconnect -wwname C05076FFFE000001 -profile "IBM zSeries - zLinux" -volgrp V0 linux1',
              "mkuser -pw Oper1pass -group op_volume oper1", "mkuser -pw Watch1pass -group monitor watcher"]:
        if c.endswith(" -"):
            c = c[:-2] + " " + ds("GET", "/api/info")["image_id"]
        r = ds("POST", "/api/dscli", {"command": c, "confirmed": True})
        if r.get("rc"):
            sys.exit(f"doclab: storage: {c}: {r.get('output')}")
    hosts = {h["name"]: h["id"] for h in ds("GET", "/api/state")["hosts"]}
    return {cpc: ds("GET", f"/api/hosts/{hosts[cpc]}/key")["key"] for cpc in (CPC, CPC2)}


def configure(d):
    keys = storage_system(d)
    se = Client(f"http://127.0.0.1:{SE_PORT}")
    se("POST", "/api/setup", {"setup_key": setup_key(d + "/se/console.log"), "password": "",
                              "cpc": {"name": "", "type": "2818", "model": "M05", "serial": CPC}})
    se.logon("SYSPROG")
    C = f"/api/cpcs/{CPC}"
    se("PUT", C + "/storage-systems/DS01", {"url": f"http://127.0.0.1:{STORAGE_PORT}", "key": keys[CPC], "chpids": "0B"})
    media = d + "/se/data/media"
    for name, volser in (("lnxsys.cckd", "LNXSYS"), ("data01.cckd", "DATA01"), ("shared.cckd", "SHR001")):
        se("POST", C + "/media", {"type": "dasd", "name": name, "volser": volser, "devtype": "3390", "model": "1", "compressed": True})
    se("POST", C + "/media", {"type": "tape", "name": "scratch.aws", "volser": "SCR001", "labels": True})
    images = {
        "LINUX01": {"description": "Linux on z (development)", "lparnum": "01", "mainsize": 1024,
                    "processors": {"CP": [2, 1], "zIIP": [1, 0]}, "mode": "z/VM",
                    "devices": ["0009 3215", "0700.2 3270", "0702 3287", "0FFF SYSG", "0D00.2 3215",
                                f"0A80 3390 {media}/lnxsys.cckd", "0580 3490 *",
                                "0400.3 QETH chpid F0 ifname qeth0 ipaddr 192.168.200.1 netmask 255.255.255.0",
                                "0E20.2 LCS -n /dev/net/tun 192.168.201.2"],
                    "osc3215": ["0D"], "console_ascii": "0009",
                    "load": {"address": "0A80", "loadparm": "", "parm": "", "clear": True, "timeout": 300}},
        "TEST02": {"description": "Test system", "lparnum": "02", "mainsize": 512, "numcpu": 1,
                   "devices": ["0009 3215", "0FFF SYSG", f"0A81 3390 {media}/data01.cckd", "0B80 3390 ds8k:DS01/8000"]},
    }
    for name, prof in images.items():
        se("PUT", f"{C}/images/{name}/profile", dict({"archmode": "z/Arch"}, **prof))
    # A CTC connection between the two images (the CTC page of the profile)
    se("PUT", f"{C}/images/LINUX01/profile", {"ctc": [{"devnum": "0E40", "partner": "TEST02", "partner_devnum": "0E41", "ficon": True}]})
    se("PUT", C + "/profiles/reset/PRODRST", {
        "description": "Production: both partitions", "partitions": ["LINUX01", "TEST02"], "load_delay": 0, "iocds": None,
        "shared_io": {"port": 3990, "devices": [{"statement": f"0B00 3390 {media}/shared.cckd", "partitions": None}]}})
    se("POST", C + "/profiles/assign", {"name": "PRODRST"})
    se("PUT", C + "/iocds/A1/source", {"source": open(os.path.join(ROOT, "examples", "two-partitions.iocp")).read()})
    se("POST", C + "/iocds/A1/build")
    se("PUT", C + "/activity_profiles/LINUXONLY", {"description": "Linux partition, CPs listed", "partitions": ["LINUX01"],
                                                    "chpids": [], "cps": True, "proc_threshold": 60, "chan_threshold": 50})
    se("PUT", f"{C}/images/LINUX01/hao", {"rules": [
        {"description": "Answer the IPL prompt", "target": r"^IEE800D REPLY (\d+)", "action": "reply", "text": "R $1,U"},
        {"description": "List a device when it is initialized", "target": r"HHC02245I (\S+) device initialized",
         "action": "command", "text": "devlist $1"}]})
    # Activate the CPC: power-on reset with PRODRST (shared I/O controller), then both partitions.
    se("POST", C + "/actions/activate", {})
    for _ in range(60):
        imgs = {i["name"]: i for i in se("GET", "/api/cpcs")[0]["images"]}
        if all(i.get("state") not in ("not_activated", "activating") for i in imgs.values()):
            break
        time.sleep(1)
    for chp in ("07", "0D"):
        cfg = dict(OSC) if chp == "07" else {
            "server": {"name": "OSC3215", "host_ip": "127.0.0.1", "port": 3215, "gateway": "0.0.0.0", "subnet": "255.255.255.0",
                       "frame": "DIX", "mtu": 576, "reconnect": 180, "noop": 180},
            "sessions": [{"index": 1, "css": 0, "iid": 1, "device": "0D00", "name": "TPFCON", "attn": 3},
                         {"index": 2, "css": 0, "iid": 1, "device": "0D01", "name": "TPFCON2", "attn": 3}], "validate": True}
        r = se("PUT", f"{C}/images/LINUX01/osa/{chp}/config", cfg, ok=None)
        if r.get("ok"):
            se("POST", f"{C}/images/LINUX01/actions/osa_activate", {"chpid": chp}, ok=None)
    se("POST", C + "/backups", {})
    se("POST", C + "/profile_data/export", {})
    se("POST", C + "/schedule", {"operation": "activate", "date": time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * 3)),
                                 "time": "06:00", "tz": "UTC", "profile": "PRODRST",
                                 "repeat": {"weekdays": [1, 2, 3, 4, 5], "interval": 1, "unit": "weeks", "count": 10}}, ok=None)
    token = json.load(open(d + "/se/se_config.json"))["api_token"]

    # The second CPC: one partition, activated once the HMC gives it the shared volume.
    se2 = Client(f"http://127.0.0.1:{SE2_PORT}")
    se2("POST", "/api/setup", {"setup_key": setup_key(d + "/se2/console.log"), "password": "",
                               "cpc": {"name": "", "type": "2828", "model": "H06", "serial": CPC2}})
    se2.logon("SYSPROG")
    C2 = f"/api/cpcs/{CPC2}"
    se2("PUT", C2 + "/storage-systems/DS01", {"url": f"http://127.0.0.1:{STORAGE_PORT}", "key": keys[CPC2], "chpids": "40 41"})
    se2("PUT", f"{C2}/images/PRODA/profile", {"archmode": "z/Arch", "description": "Production A", "lparnum": "01",
                                              "mainsize": 512, "numcpu": 1, "devices": ["0009 3215", "0FFF SYSG"]})
    se2("PUT", f"{C2}/images/PRODB/profile", {"archmode": "z/Arch", "description": "Production B", "lparnum": "02",
                                              "mainsize": 256, "numcpu": 1, "devices": ["0009 3215", "0FFF SYSG"]})
    # IOCP Mode: the two partitions share OSA-ICC channel E0 and OSA-Express
    # channels D0 (OSE) and D1 (OSD).
    se2("PUT", C2 + "/iocds/A0/source", {"source": open(os.path.join(ROOT, "examples", "shared-osa.iocp")).read()})
    se2("POST", C2 + "/iocds/A0/build")
    # IOCDS A1: the same with two 2107 control units of storage system DS01
    # (Activate Dynamically would attach their devices to PRODA and PRODB).
    se2("PUT", C2 + "/iocds/A1/source", {"source": open(os.path.join(ROOT, "examples", "ds8884-storage.iocp")).read()})
    se2("POST", C2 + "/iocds/A1/build")
    # Tape drive 0580 on shared channel 06: one tape file, used by one partition at a time.
    se2("POST", C2 + "/media", {"type": "tape", "name": "backup.aws", "volser": "BKP001", "labels": True})
    se2("PUT", C2 + "/iocp-devmap", {"map": {"0580": {"file": d + "/se2/data/media/backup.aws", "options": ""},
                                            "0D00": {"file": "", "options": "-n /dev/net/tun"},
                                            "0D10": {"file": "", "options": "ipaddr 192.168.200.1 netmask 255.255.255.0"}}})
    se2("PUT", C2 + "/profiles/reset/SHRICC", {"description": "Both partitions, IOCDS A0", "partitions": ["PRODA", "PRODB"],
                                                  "load_delay": 0, "iocds": "A0"})
    se2("POST", C2 + "/profiles/assign", {"name": "SHRICC"})
    token2 = json.load(open(d + "/se2/se_config.json"))["api_token"]

    hmc = Client(f"http://127.0.0.1:{HMC_PORT}")
    hmc("POST", "/api/setup", {"setup_key": setup_key(d + "/hmc/console.log"), "console_name": "HMC1", "password": ""})
    hmc.logon("ACSADMIN")
    hmc("POST", "/api/se-definitions", {"url": f"http://127.0.0.1:{SE_PORT}", "token": token, "name": CPC})
    hmc("POST", "/api/se-definitions", {"url": f"http://127.0.0.1:{SE2_PORT}", "token": token2, "name": CPC2})
    hmc("PUT", "/api/welcome-text", {"text": "Authorized users only. Activity on this console is logged.",
                                     "label": "INTERNAL USE ONLY"}, ok=None)
    hmc.logon("SYSPROG")
    hmc("PUT", "/api/emulators", {"emulators": [{"host": "127.0.0.1", "port": 3270, "auto": False}]})
    # The Web Services API, for SYSPROG (Customize API Settings); it listens on 6794.
    hmc("PUT", "/api/ws-api-settings", {"enabled": True, "users": ["SYSPROG"], "addresses": []})
    # The HMC's Shared DASD Server: one volume for a partition of each CPC.
    for _ in range(50):
        if len([c for c in hmc("GET", "/api/cpcs") if c["se"]["reachable"]]) == 2:
            break
        time.sleep(0.2)
    hmc("POST", "/api/shared-dasd/volumes", {"name": "shr100.cckd", "devtype": "3390", "model": "1", "volser": "SHR100"})
    r = hmc("PUT", "/api/shared-dasd", {"port": 3995, "autostart": True, "devices": [
        {"devnum": "0C00", "type": "3390", "file": "shr100.cckd", "description": "Shared by both CPCs",
         "partitions": [f"{CPC}.LINUX01", f"{CPC2}.PRODA"]}]})
    if r.get("problems"):
        sys.exit(f"doclab: shared DASD: {r['problems']}")
    hmc("POST", "/api/shared-dasd/start")
    # A CTC connection between partitions of the two CPCs, through the HMC.
    r = hmc("PUT", "/api/ctc", {"pairs": [{"a": f"{CPC}.LINUX01.0E60", "b": f"{CPC2}.PRODA.0E60", "ficon": True,
                                           "description": "XCF path between the CPCs"}]})
    if r.get("problems"):
        sys.exit(f"doclab: CTC: {r['problems']}")
    # The partitions pick up the device when they are next activated.
    se("POST", f"{C}/images/LINUX01/actions/deactivate", {}, ok=None)
    se("POST", f"{C}/images/LINUX01/actions/activate", {}, ok=None)
    se2("POST", C2 + "/actions/activate", {})
    for _ in range(60):
        st = {i["name"]: i["state"] for c in (se, se2) for i in c("GET", "/api/cpcs")[0]["images"]}
        if st.get("LINUX01") == st.get("PRODA") == st.get("PRODB") == "active":
            break
        time.sleep(1)
    # The shared OSA-ICC channel: one session table, each session for the
    # partition its MIFID names (the configuration is the same from either).
    se2("PUT", f"{C2}/images/PRODA/osa/E0/config", {
        "server": {"ports": {"0": {"name": "SHAREDICC", "host_ip": "127.0.0.1", "port": 3272, "subnet": "255.255.255.0",
                                   "frame": "DIX", "mtu": 1492}}, "gateway": "0.0.0.0"},
        "sessions": [{"index": 1, "css": 0, "iid": 1, "device": "0700", "lu": "PRODACON", "type": 2, "dhd": 60},
                     {"index": 2, "css": 0, "iid": 1, "device": "0701", "lu": "PRODATRM", "type": 1},
                     {"index": 3, "css": 0, "iid": 2, "device": "0700", "lu": "PRODBCON", "type": 2, "dhd": 60},
                     {"index": 4, "css": 0, "iid": 2, "device": "0701", "lu": "PRODBTRM", "type": 1}], "validate": True})
    se2("POST", f"{C2}/images/PRODB/actions/osa_activate", {"chpid": "E0"})
    # The shared OSE port: one OAT for both partitions, the host's address on the port.
    se2("PUT", f"{C2}/images/PRODA/osa/D0/config", {"entries": [
        {"css": 0, "iid": 1, "ua": "00", "port": 0, "type": "TCPIP", "router": "PRIMARY", "ips": ["192.168.201.2"]},
        {"css": 0, "iid": 2, "ua": "00", "port": 0, "type": "TCPIP", "router": "SECONDARY", "ips": ["192.168.201.3"]}],
        "validate": True})
    se2("POST", f"{C2}/images/PRODA/actions/osa_activate", {"chpid": "D0"})
    se2("POST", f"{C2}/images/PRODA/actions/osa_shared", {"chpid": "D0", "ip": "192.168.201.1/24", "uplink": ""}, ok=None)
    se("POST", f"{C}/images/LINUX01/shadow/0A80/checkpoint")      # a DASD shadow file
    # Two "discs" of software in the media library, the first in LINUX01's
    # virtual DVD drive (Change Removable Media), as during an installation.
    for name, files in (("zvm-base.tar", {"cpbase.ins": b"CPBASE.IMG 0x00000000\n", "CPBASE.IMG": bytes(4096)}),
                        ("zvm-rsu.tar", {"rsu.ins": b"RSU.IMG 0x00000000\n", "RSU.IMG": bytes(4096)})):
        with tarfile.open(os.path.join(media, name), "w") as t:
            for fn, data in files.items():
                info = tarfile.TarInfo(fn)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    se("POST", f"{C}/images/LINUX01/actions/change_media", {"media": "zvm-base.tar"})
    print(f"doclab: SEs http://127.0.0.1:{SE_PORT}/ (CPC {CPC}) and http://127.0.0.1:{SE2_PORT}/ (CPC {CPC2}), HMC http://127.0.0.1:{HMC_PORT}/, "
          f"storage console http://127.0.0.1:{STORAGE_PORT}/; data in {d}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    d = os.path.abspath(sys.argv[1])
    if "--stop" in sys.argv:
        stop(d)
        sys.exit(0)
    if os.path.exists(d + "/se/se_config.json"):
        sys.exit(f"doclab: {d} already holds a lab; give a new directory")
    start(d)
    configure(d)
