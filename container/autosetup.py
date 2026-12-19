#!/usr/bin/env python3
"""One-shot setup of the test containers, run by the "setup" service.

For each SE in SES ("se1=NAME:TYPE:MODEL:SERIAL,..."; a blank name is the
serial number, as in setup): first-run setup with the key from
its console log (/setup/<name>/console.log), and a test image profile LINUX01
(created as SYSPROG).  Then the HMC: first-run setup, and an object definition
for each SE (added as ACSADMIN).  Setup creates the guides' default user IDs:
OPERATOR, ADVANCED, SYSPROG, ACSADMIN (PASSWORD) and SERVICE (SERVMODE), or
all with DEFAULT_PASSWORD when that is set.
Then the storage console (STORAGE, when its image has it; a DS8884, or the
model STORAGE_MODEL names): the admin password (STORAGE_PASSWORD) with its
setup key, a CKD pool pair with two LCUs (80 and 81 on a DS8884, 00 and 01 on
an ESS 2105 or a RAMAC 2) and volumes LL00-LL03 and, in the second LCU, MM00-MM01 (8000-8003
and 8100-8101 on a DS8884), a host connection for each CPC (FICON, ESCON or
S/370 channel), and storage system DS01 on each SE (LINUX01 has devices
0B80-0B81 on the first two volumes).
Then the tape library console (TAPE, when its image has it): the admin
password (TAPE_PASSWORD) with its setup key, scratch volumes L00000-L00019
(category 0002), its physical library on with cartridges JE0001-JE0008, a
host attachment for each CPC, and tape library TL01 on each SE (LINUX01 has
devices 0580-0581: drives VTD000-VTD001 on the first CPC, VTD010-VTD011 on
the second, and so on).
Consoles that are already set up are left as they are, so this can run again.
"""
import json
import os
import re
import socket
import sys
import ssl
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

PASSWORD = os.environ.get("DEFAULT_PASSWORD", "")      # blank: the guides' defaults


def pw(user):
    return PASSWORD or ("SERVMODE" if user == "SERVICE" else "PASSWORD")


def se_entry(x):
    """"se1=NAME:TYPE:MODEL:SERIAL" (the last three optional) as (host, cpc dict).
    Serials shorter than six hex digits are padded with leading zeros."""
    host, _, spec = x.partition("=")
    name, type_, model, serial = (spec.split(":") + ["", "", "", ""])[:4]
    return host.strip(), {"name": name.strip().upper(), "type": type_.strip() or "2964",
                          "model": model.strip() or "N30", "serial": serial.strip().upper().zfill(6) if serial.strip() else ""}


SES = [se_entry(x) for x in os.environ.get("SES", "se1=CPC1").split(",") if x.strip()]
HMC = os.environ.get("HMC_NAME", "hmc")
STORAGE = os.environ.get("STORAGE", "").strip()
STORAGE_PASSWORD = os.environ.get("STORAGE_PASSWORD", "") or "passw0rd"
STORAGE_MODEL = os.environ.get("STORAGE_MODEL", "").strip().lower() or "ds8884"
TAPE = os.environ.get("TAPE", "").strip()
TAPE_PASSWORD = os.environ.get("TAPE_PASSWORD", "") or "passw0rd"
TAPE_MODEL = os.environ.get("TAPE_MODEL", "").strip().lower() or "ts7760"
# TLS=1: the storage and tape library consoles serve HTTPS (self-signed
# certificates); the SEs pin them when the setup defines DS01 and TL01
SCHEME = "https" if os.environ.get("TLS", "").strip() in ("1", "yes", "true") else "http"
# what the setup makes on each storage system model: RAID type, two LCUs
# (pool pair), four lab volumes and two work volumes, the CPCs' host profile
LABS = {
    "ds8884": {"raid": "6", "lcu": "80", "ss": "8080", "lab_cyl": 10017, "host": "IBM System z - FICON"},
    "ess2105": {"raid": "5", "lcu": "00", "ss": "2100", "lab_cyl": 10017, "host": "IBM S/390 - ESCON"},
    "ramac2": {"raid": "5", "lcu": "00", "ss": "0100", "lab_cyl": 3339, "host": "IBM S/370 - Channel"},
}
LAB = LABS.get(STORAGE_MODEL, LABS["ds8884"])
GUEST = "/opt/guest/ubuntu/boot.ins"


def say(*a):
    print("autosetup:", *a, flush=True)


class Client:
    def __init__(self, base):
        self.base = base
        handlers = [urllib.request.HTTPCookieProcessor(CookieJar())]
        if base.startswith("https://"):
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE     # the consoles' self-signed certificates
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def wait(self):
        for _ in range(120):
            try:
                return self.call("GET", "/api/session")[1]
            except OSError:
                time.sleep(1)
        sys.exit(f"autosetup: {self.base} did not answer")


def setup_key(name):
    """The latest setup key printed in a console's log."""
    for _ in range(30):
        try:
            keys = re.findall(r"setup key\s+([0-9A-F]{8})", open(f"/setup/{name}/console.log").read())
            if keys:
                return keys[-1]
        except FileNotFoundError:
            pass
        time.sleep(1)
    sys.exit(f"autosetup: no setup key in /setup/{name}/console.log")


def osc(se, host, cpc):
    """An OSA-ICC configuration for LINUX01's channel 07: the SE listens for
    TN3270E clients on its container address, port 3270 (published by
    compose.yaml), with sessions for LU names LNXCONS (0700, operator
    console), LNXTERM (0701) and LNXPRT (0702, printer)."""
    path = f"/api/cpcs/{cpc}/images/LINUX01/osa/07"
    st, cfg = se.call("GET", path + "/config")
    if st != 200 or cfg.get("active"):
        return
    server = {"ports": {"0": {"name": "OSC_PORT_0", "host_ip": socket.gethostbyname(host), "port": 3270,
                              "subnet": "255.255.0.0", "frame": "DIX", "mtu": 1492}}, "gateway": "0.0.0.0"}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0700", "lu": "LNXCONS", "type": 2, "dhd": 60},
                {"index": 2, "css": 0, "iid": 1, "device": "0701", "lu": "LNXTERM", "type": 1},
                {"index": 3, "css": 0, "iid": 1, "device": "0702", "lu": "LNXPRT", "type": 3}]
    st, r = se.call("PUT", path + "/config", {"server": server, "sessions": sessions, "validate": True})
    if st == 200 and r.get("ok"):
        st, r = se.call("POST", "/api/cpcs/{}/images/LINUX01/actions/osa_activate".format(cpc), {"chpid": "07"})
    say(f"{host}: OSA-ICC configuration of LINUX01 channel 07", "activated" if st == 200 and "errors" in r
        else f"not activated: {r.get('messages') or r}")


def osc3215(se, host, cpc):
    """An OSA-ICC 3215 configuration for LINUX01's channel 0D (3215s 0D00 and
    0D01): the SE listens for telnet clients on port 3215 (published by
    compose.yaml), session names TPFCON (0D00) and TPFCON2 (0D01)."""
    path = f"/api/cpcs/{cpc}/images/LINUX01/osa/0D"
    st, cfg = se.call("GET", path + "/config")
    if st != 200 or cfg.get("active"):
        return
    server = {"name": "OSC3215", "host_ip": socket.gethostbyname(host), "port": 3215, "gateway": "0.0.0.0",
              "subnet": "255.255.0.0", "frame": "DIX", "mtu": 576, "reconnect": 180, "noop": 180}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0D00", "name": "TPFCON", "attn": 3},
                {"index": 2, "css": 0, "iid": 1, "device": "0D01", "name": "TPFCON2", "attn": 3}]
    st, r = se.call("PUT", path + "/config", {"server": server, "sessions": sessions, "validate": True})
    if st == 200 and r.get("ok"):
        st, r = se.call("POST", "/api/cpcs/{}/images/LINUX01/actions/osa_activate".format(cpc), {"chpid": "0D"})
    say(f"{host}: OSA-ICC 3215 configuration of LINUX01 channel 0D", "activated" if st == 200 and "errors" in r
        else f"not activated: {r.get('messages') or r}")


tokens, names = {}, {}
for n_se, (host, spec) in enumerate(SES):
    se = Client(f"http://{host}:9950")
    new = not se.wait()["configured"]
    if new:
        st, r = se.call("POST", "/api/setup", {"setup_key": setup_key(host), "cpc": spec, "password": PASSWORD})
        if st != 200:
            sys.exit(f"autosetup: {host}: {r}")
    saved = json.load(open(f"/setup/{host}/se_config.json"))
    tokens[host], cpc = saved["api_token"], saved["cpc"]["name"]
    names[host] = cpc
    if new:
        say(f"{host}: Support Element set up for CPC {cpc} ({saved['cpc']['type']}-{saved['cpc']['model']}, "
            f"serial {saved['cpc']['serial']})")
    st, r = se.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
    if st != 200:
        say(f"{host}: cannot log on as SYSPROG to create LINUX01: {r}")
    if st == 200 and se.call("GET", f"/api/cpcs/{cpc}/images/LINUX01/profile")[0] != 200:
        prof = {"description": "Ubuntu 20.04 installer (test)", "archmode": "z/Arch", "mainsize": 1024, "numcpu": 2,
                # two OSA channels: a QDIO one (QETH, channel type OSD) for the
                # installer's network, whose tap interface has 192.168.200.1 at
                # the container end, and a non-QDIO one (LCS, channel type OSE)
                # with guest address 192.168.201.2, for OSA/SF and its OAT; and
                # 3270 devices 0700-0701 and a 3287 printer 0702 on channel 07,
                # an OSC (OSA-ICC) channel; and 3215s 0D00-0D01 on channel 0D,
                # an OSC channel in 3215 mode (named in osc3215)
                "devices": ["0009 3215", "0700.2 3270", "0702 3287", "0FFF SYSG", "0D00.2 3215",
                            "0400.3 QETH chpid F0 ifname qeth0 ipaddr 192.168.200.1 netmask 255.255.255.0",
                            "0E20.2 LCS -n /dev/net/tun 192.168.201.2"]
                           # two volumes of the storage system (when there is one; else
                           # the SE leaves them out with a warning at activation)
                           + ([f"0B80 3390 ds8k:DS01/{LAB['lcu']}00", f"0B81 3390 ds8k:DS01/{LAB['lcu']}01"]
                              if STORAGE else [])
                           # two virtual drives of the tape library (the CPC's own pair; a
                           # manual 3480 subsystem has 8 3480 drives: pairs 0-1, 2-3, ...)
                           + ([f"0580 3490 tl:TL01/VTD{n_se:02X}0", f"0581 3490 tl:TL01/VTD{n_se:02X}1"]
                              if TAPE and TAPE_MODEL != "3480" else
                              [f"0580 3480 tl:TL01/VTD{2 * n_se:03X}", f"0581 3480 tl:TL01/VTD{2 * n_se + 1:03X}"]
                              if TAPE else []),
                "osc3215": ["0D"], "console_ascii": "0009",
                "load": {"address": GUEST if os.path.exists(GUEST) else "", "loadparm": "", "parm": "", "clear": True}}
        st, r = se.call("PUT", f"/api/cpcs/{cpc}/images/LINUX01/profile", prof)
        say(f"{host}: image profile LINUX01", "created" if st == 200 else f"not created: {r}")
    if st == 200:
        osc(se, host, cpc)
        osc3215(se, host, cpc)

hmc = Client(f"http://{HMC}:9960")
if not hmc.wait()["configured"]:
    st, r = hmc.call("POST", "/api/setup", {"setup_key": setup_key(HMC), "console_name": "HMC1", "password": PASSWORD})
    if st != 200:
        sys.exit(f"autosetup: hmc: {r}")
    say("hmc: Hardware Management Console set up")
st, r = hmc.call("POST", "/api/logon", {"user": "ACSADMIN", "password": pw("ACSADMIN")})
if st != 200:
    sys.exit(f"autosetup: cannot log on to the HMC as ACSADMIN: {r}")
defined = {d["url"] for d in hmc.call("GET", "/api/se-definitions")[1]}
for host, _ in SES:
    cpc = names[host]
    url = f"http://{host}:9950"
    if url in defined:
        continue
    st, r = hmc.call("POST", "/api/se-definitions", {"url": url, "token": tokens[host], "name": cpc})
    say(f"hmc: object definition for {cpc}", "added" if st == 200 else f"failed: {r}")

# The HMC's Shared DASD Server (Hercules extension): volume SHR100 as device
# 0C00 of LINUX01 on both CPCs, which get it when they are next activated.
st, r = hmc.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
if st == 200:
    for _ in range(50):
        cpcs = hmc.call("GET", "/api/cpcs")[1]
        if len([c for c in cpcs if c.get("se", {}).get("reachable")]) == len(SES):
            break
        time.sleep(0.3)
    st, r = hmc.call("GET", "/api/shared-dasd")
    if st == 200 and not r["devices"]:
        if not any(v["name"] == "shr100.cckd" for v in r["volumes"]):
            st, r = hmc.call("POST", "/api/shared-dasd/volumes", {"name": "shr100.cckd", "devtype": "3390", "model": "3", "volser": "SHR100"})
            say("hmc: shared volume SHR100", "created" if st == 200 else f"not created: {r}")
        st, r = hmc.call("PUT", "/api/shared-dasd", {"autostart": True, "devices": [
            {"devnum": "0C00", "type": "3390", "file": "shr100.cckd", "description": "Shared by both CPCs",
             "partitions": [f"{names[host]}.LINUX01" for host, _ in SES]}]})
        if st == 200:
            st, r = hmc.call("POST", "/api/shared-dasd/start")
        say("hmc: Shared DASD Server with device 0C00 for LINUX01 of each CPC", "started" if st == 200 else f"not started: {r}")


def storage():
    """The storage console (STORAGE_MODEL) and its attachment to each CPC."""
    ds = Client(f"{SCHEME}://{STORAGE}:9970")
    for _ in range(120):
        try:
            st, info = ds.call("GET", "/api/info")
            if st == 200:
                break
            if st == 404:
                return say(f"{STORAGE}: this image has no storage console (build it from docker-dev)")
        except OSError:
            pass
        try:
            if "has no storage console" in open(f"/setup/{STORAGE}/console.log").read():
                return say(f"{STORAGE}: this image has no storage console (build it from docker-dev)")
        except FileNotFoundError:
            pass
        time.sleep(1)
    else:
        return say(f"{STORAGE}: the storage console did not answer")
    if info.get("setup_key_needed"):
        st, r = ds.call("POST", "/api/login", {"user": "admin", "password": "admin"})
        if st != 200:
            return say(f"{STORAGE}: cannot log on as admin: {r}")
        st, r = ds.call("POST", "/api/password", {"old": "admin", "new": STORAGE_PASSWORD, "setup_key": setup_key(STORAGE)})
        if st != 200:
            return say(f"{STORAGE}: the admin password was not set: {r.get('error')}")
        say(f"{STORAGE}: storage console set up ({info.get('image_id')}); admin's password is STORAGE_PASSWORD")
    st, r = ds.call("POST", "/api/login", {"user": "admin", "password": STORAGE_PASSWORD})
    if st != 200:
        return say(f"{STORAGE}: cannot log on as admin with STORAGE_PASSWORD: {r.get('error')}")
    dscli = lambda c: ds.call("POST", "/api/dscli", {"command": c, "confirmed": True})[1]
    model = info.get("model", "ds8884")
    if model != STORAGE_MODEL:
        say(f"{STORAGE}: the storage system is a {model}, not STORAGE_MODEL {STORAGE_MODEL} (a configured one keeps "
            "its model: remove the storage volume to change it)")
    lab = LABS.get(model, LABS["ds8884"])
    l1, l2 = lab["lcu"], f"{int(lab['lcu'], 16) + 1:02X}"
    if not ds.call("GET", "/api/state")[1]["pools"]:
        for c in ["mkextpool -rankgrp 0 -stgtype ckd ckd_0", "mkextpool -rankgrp 1 -stgtype ckd ckd_1",
                  f"mkarray -raidtype {lab['raid']} -arsite S1", f"mkarray -raidtype {lab['raid']} -arsite S2",
                  "mkrank -array A0 -stgtype ckd -extpool P0", "mkrank -array A1 -stgtype ckd -extpool P1",
                  f"mklcu -qty 2 -id {l1} -ss {lab['ss']}",
                  f"mkckdvol -extpool P0 -cap {lab['lab_cyl']} -name lab_#h -volser LB {l1}00-{l1}03",
                  f"mkckdvol -extpool P1 -cap 3339 -name work_#h -volser WK {l2}00-{l2}01"]:
            r = dscli(c)
            if r.get("rc"):
                return say(f"{STORAGE}: {c}: {r.get('output')}")
        say(f"{STORAGE}: {info.get('label', model)}: CKD pools P0 and P1, LCUs {l1} and {l2}, volumes {l1}00-{l1}03 "
            f"({lab['lab_cyl']} cylinders) and {l2}00-{l2}01 (3390-3)")
    hosts = {h["name"]: h["id"] for h in ds.call("GET", "/api/state")[1]["hosts"]}
    for host, _ in SES:
        cpc = names[host]
        if cpc not in hosts:
            dscli(f'mkhostconnect -profile "{lab['host']}" -host {cpc} {cpc}')
            hosts = {h["name"]: h["id"] for h in ds.call("GET", "/api/state")[1]["hosts"]}
        key = ds.call("GET", f"/api/hosts/{hosts[cpc]}/key")[1].get("key")
        se = Client(f"http://{host}:9950")
        st, r = se.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
        if st != 200:
            say(f"{host}: cannot log on as SYSPROG to define DS01: {r}")
            continue
        if any(x["name"] == "DS01" for x in se.call("GET", f"/api/cpcs/{cpc}/storage-systems")[1]):
            continue
        st, r = se.call("PUT", f"/api/cpcs/{cpc}/storage-systems/DS01", {"url": f"{SCHEME}://{STORAGE}:9970", "key": key})
        say(f"{host}: storage system DS01", f"defined ({r.get('volumes')} volumes)" if st == 200 else f"not defined: {r}")


def tape():
    """The tape library console, its physical library and its attachment to each CPC."""
    tl = Client(f"{SCHEME}://{TAPE}:9980")
    for _ in range(120):
        try:
            info = tl.call("GET", "/api/info")[1]
            break
        except OSError:
            try:
                if "has no tape library console" in open(f"/setup/{TAPE}/console.log").read():
                    return say(f"{TAPE}: this image has no tape library console (build it from docker-dev)")
            except FileNotFoundError:
                pass
            time.sleep(1)
    else:
        return say(f"{TAPE}: the tape library console did not answer")
    if info.get("setup_key_needed"):
        st, r = tl.call("POST", "/api/login", {"user": "admin", "password": "admin"})
        if st != 200:
            return say(f"{TAPE}: cannot log on as admin: {r}")
        st, r = tl.call("POST", "/api/password", {"old": "admin", "new": TAPE_PASSWORD, "setup_key": setup_key(TAPE)})
        if st != 200:
            return say(f"{TAPE}: the admin password was not set: {r.get('error')}")
        say(f"{TAPE}: tape library console set up ({info.get('name')}); admin's password is TAPE_PASSWORD")
    st, r = tl.call("POST", "/api/login", {"user": "admin", "password": TAPE_PASSWORD})
    if st != 200:
        return say(f"{TAPE}: cannot log on as admin with TAPE_PASSWORD: {r.get('error')}")
    state = tl.call("GET", "/api/state")[1]
    if not state["volumes"]:
        st, r = tl.call("POST", "/api/volumes/insert", {"first": "L00000", "count": 20, "category": "0002"})
        say(f"{TAPE}: scratch volumes L00000-L00019", "inserted" if st == 200 else f"not inserted: {r.get('error')}")
    lib = tl.call("GET", "/api/library/state")[1]
    if "physical" in (info.get("features") or ["physical"]) and not lib.get("cartridges"):
        tl.call("PUT", "/api/library/settings", {"enabled": True})
        tl.call("POST", "/api/library/io/insert", {"first": "JE0001", "count": 8, "media": "JE"})
        st, r = tl.call("POST", "/api/library/io/close", {})
        say(f"{TAPE}: physical library {lib['name']} on, cartridges JE0001-JE0008", "inserted" if st == 200 else f"not inserted: {r.get('error')}")
    hosts = {h["name"]: h["id"] for h in tl.call("GET", "/api/state")[1]["hosts"]}
    for host, _ in SES:
        cpc = names[host]
        if cpc not in hosts:
            st, r = tl.call("POST", "/api/hosts", {"name": cpc, "desc": f"CPC {cpc} ({host})"})
            hosts = {h["name"]: h["id"] for h in tl.call("GET", "/api/state")[1]["hosts"]}
        key = tl.call("GET", f"/api/hosts/{hosts[cpc]}/key")[1].get("key")
        se = Client(f"http://{host}:9950")
        st, r = se.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
        if st != 200:
            say(f"{host}: cannot log on as SYSPROG to define TL01: {r}")
            continue
        if any(x["name"] == "TL01" for x in se.call("GET", f"/api/cpcs/{cpc}/tape-libraries")[1]):
            continue
        st, r = se.call("PUT", f"/api/cpcs/{cpc}/tape-libraries/TL01", {"url": f"{SCHEME}://{TAPE}:9980", "key": key})
        say(f"{host}: tape library TL01", "defined" if st == 200 else f"not defined: {r}")


if STORAGE:
    storage()
if TAPE:
    tape()
say("done. Log on as SYSPROG or OPERATOR to operate, ACSADMIN for users and definitions"
    + (f"; the storage console as admin (STORAGE_PASSWORD)" if STORAGE else "")
    + (f"; the tape library console as admin (TAPE_PASSWORD)" if TAPE else "") + ".")
