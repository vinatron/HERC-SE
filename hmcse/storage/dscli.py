"""The DS command-line interface (DSCLI) of the DS8884 storage system.

The commands, parameters, report columns and messages follow the IBM DS8000
Series Command-Line Interface User's Guide (GC27-4212): list commands (ls...)
print a table, show commands a property list, and the make, change and
remove commands CMUC messages; errors are CMUN messages.  Output formats:
-fmt default (columns, a header underlined with =), delim (-delim
character), stanza and xml; -hdr on|off; -bnr on|off (the Date/Time banner).

run() executes one command line for a session (the user's groups decide
what it may change) and returns (text, return code, confirmation question).
Return codes are DSCLI's: 0 success, 2 syntax error, 5 authentication
error, 6 application error.  A remove command asks for confirmation unless
-quiet is given; the caller asks the user and runs it again confirmed.

The storage console runs the commands for its embedded DSCLI, the DS GUI's
tasks and the dscli client program.
"""

import asyncio
import inspect
import re
import shlex
import time
from xml.sax.saxutils import escape

from .model import (MAINFRAME, FICON_ALL, GROUP_NAMES, GROUPS, IOPORTS, PROFILES, RAID_TYPES, VOLGRP_TYPES,
                    DSError, id_list, volid)

VERSION = "7.8.50.0"
LMC = "7.8.50.497"
BUNDLE = "88.50.191.0"

RC_OK, RC_SYNTAX, RC_AUTH, RC_APP = 0, 2, 5, 6

VIEW = set(GROUPS) - {"no_access"}
PHYS = {"admin", "op_storage"}
LOGIC = {"admin", "op_storage", "op_volume"}
USERS = {"admin", "secadmin"}
SYSTEM = {"admin"}
ANY = set(GROUPS)


class Session:
    """A DSCLI session's settings (setoutput, setenv) and its user."""

    def __init__(self, user: str, groups: list, storage):
        self.user = user
        self.groups = groups
        self.fmt = "default"
        self.delim = ","
        self.hdr = True
        self.bnr = True
        self.verbose = False
        self.devid = storage.image_id


class Usage(Exception):
    pass


class Args:
    def __init__(self, cmd: str, flags: dict, pos: list):
        self.cmd = cmd
        self.flags = flags
        self.pos = pos

    def get(self, name, default=None):
        return self.flags.get(name, default)

    def has(self, name) -> bool:
        return name in self.flags

    def need(self, name):
        if name not in self.flags:
            raise Usage(f"CMUN00011E {self.cmd}: The parameter -{name} is required.")
        return self.flags[name]

    def onoff(self, name, default=True) -> bool:
        v = self.flags.get(name)
        if v is None:
            return default
        if str(v).lower() not in ("on", "off"):
            raise Usage(f"CMUN00013E {self.cmd}: -{name} is on or off.")
        return str(v).lower() == "on"


# ------------------------------------------------------------- formatting

def _cell(v) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, bool):
        return "Enabled" if v else "Disabled"
    if isinstance(v, float):
        return f"{v:.1f}"
    return str(v)


def banner(storage) -> str:
    t = time.localtime()
    stamp = time.strftime("%B %d, %Y %I:%M:%S %p %Z", t).replace(" 0", " ", 1)
    return f"Date/Time: {stamp} IBM DSCLI Version: {VERSION} DS: {storage.image_id}"


def table(sess: Session, cls: str, cols: list, rows: list) -> str:
    rows = [[_cell(c) for c in r] for r in rows]
    if not rows:
        return ""
    if sess.fmt == "xml":
        out = ["<IRETURNVALUE>"]
        for r in rows:
            out.append(f'<INSTANCE CLASSNAME="{cls}">')
            for c, v in zip(cols, r):
                out.append(f'<PROPERTY NAME="{escape(c)}"><VALUE>{escape(v)}</VALUE></PROPERTY>')
            out.append("</INSTANCE>")
        out.append("</IRETURNVALUE>")
        return "\n".join(out)
    if sess.fmt == "stanza":
        w = max(len(c) for c in cols)
        return "\n\n".join("\n".join(f"{c.ljust(w)} {v}" for c, v in zip(cols, r)) for r in rows)
    if sess.fmt == "delim":
        out = [sess.delim.join(cols), "=" * len(sess.delim.join(cols))] if sess.hdr else []
        return "\n".join(out + [sess.delim.join(r) for r in rows])
    widths = [max(len(c), *(len(r[i]) for r in rows)) for i, c in enumerate(cols)]
    line = lambda r: " ".join(v.ljust(widths[i]) for i, v in enumerate(r)).rstrip()
    out = [line(cols), "=" * len(line(cols))] if sess.hdr else []
    return "\n".join(out + [line(r) for r in rows])


def props(sess: Session, cls: str, fields: list) -> str:
    """A show command's report: a property list (one row in delim/xml)."""
    if sess.fmt in ("delim", "xml"):
        return table(sess, cls, [f[0] for f in fields], [[f[1] for f in fields]])
    w = max(len(f[0]) for f in fields)
    return "\n".join(f"{f[0].ljust(w)} {_cell(f[1])}" for f in fields)


def gib(v) -> str:
    return f"{v:.1f}"


# ----------------------------------------------------------------- parsing

# Value flags of every command; any other -flag is a switch.
VALUE_FLAGS = {"dev", "fmt", "delim", "hdr", "bnr", "p", "r", "extpool", "cap", "datatype", "name", "sam", "volser",
               "base", "order", "qty", "type", "volgrp", "volume", "action", "wwname", "profile", "hosttype", "ioport",
               "topology", "pw", "group", "id", "ss", "lcutype", "rankgrp", "stgtype", "raidtype", "arsite", "array",
               "desc", "threshold", "lcu", "lss", "path", "state", "voltype", "host", "hostconnect", "eam", "nvs", "v",
               "addrgrp", "seqnum", "pmir", "remotedev", "remotewwnn", "srclss", "tgtlss", "remoteurl", "remotekey",
               "mode", "file", "session", "cginterval", "coordinate", "drain", "remotefingerprint"}


def parse(line: str):
    try:
        toks = shlex.split(line, posix=True)
    except ValueError as e:
        raise Usage(f"CMUN00001E The command line could not be read: {e}.")
    if not toks:
        return None
    cmd = toks[0].lower()
    flags, pos, i = {}, [], 1
    while i < len(toks):
        t = toks[i]
        if t.startswith("-") and len(t) > 1 and not t[1:2].isdigit() and not t.startswith("--"):
            name = t[1:].lower()
            if name in VALUE_FLAGS:
                if i + 1 >= len(toks):
                    raise Usage(f"CMUN00011E {cmd}: The parameter -{name} needs a value.")
                flags[name] = toks[i + 1]
                i += 2
                continue
            flags[name] = True
        elif t == "-":
            raise Usage(f"CMUN00010E {cmd}: The dash (-) cannot be used in interactive mode.")
        else:
            pos.append(t)
        i += 1
    return Args(cmd, flags, pos)


# ---------------------------------------------------------------- commands

COMMANDS = {}


def command(name, perm, usage, desc):
    def deco(fn):
        COMMANDS[name] = {"fn": fn, "perm": perm, "usage": usage, "desc": desc}
        return fn
    return deco


def _ids(a: Args, prefix="", what="ID", required=True, width=4):
    if not a.pos:
        if required:
            raise Usage(f"CMUN00011E {a.cmd}: Give the {what}.")
        return []
    return id_list(a.pos, prefix, what, width)


def _confirm(a: Args, what: str):
    if not a.has("quiet"):
        return f"Are you sure you want to delete {what}? [y/n]:"
    return None


# --- system

@command("ver", ANY, "ver [-s | -l] [-cli] [-stgmgr] [-lmc]", "Displays the versions of the DSCLI, the storage manager and the code.")
def c_ver(st, s, a):
    if a.has("l"):
        return "\n".join([f"DSCLI           {VERSION}", f"StorageManager  {LMC.rsplit('.', 1)[0]}.0",
                          f"HMC DSCLI       {VERSION}", "", table(s, "Version", ["Storage Image", "LMC", "Bundle Version"],
                                                                 [[st.image_id, LMC, BUNDLE]])])
    return f"DSCLI {VERSION}"


@command("lssi", VIEW, "lssi [-s | -l] [-state online|offline]", "Lists the storage images.")
def c_lssi(st, s, a):
    d = st.d
    if a.has("s"):
        return st.image_id
    cols = ["Name", "ID", "Storage Unit", "Model", "WWNN", "State", "ESSNet"]
    row = [d["name"], st.image_id, st.image_id[:-1] + "0", st.m["model"] or "-", d["wwnn"] or "-", "Online", "Enabled"]
    if a.has("l"):
        cols += ["Volume Group", "desc"]
        row += ["-", d["desc"]]
    return table(s, "StorageImage", cols, [row])


@command("showsi", VIEW, "showsi [storage_image_ID]", "Displays the properties of the storage image.")
def c_showsi(st, s, a):
    d = st.d
    return props(s, "StorageImage", [
        ("Name", d["name"]), ("desc", d["desc"]), ("ID", st.image_id), ("Storage Unit", st.image_id[:-1] + "0"),
        ("Model", st.m["model"] or "-"), ("WWNN", d["wwnn"] or "-"), ("Signature", d["signature"]), ("State", "Online"),
        ("ESSNet", "Enabled"), ("Volume Group", "-"), ("os400Serial", d["serial"][-3:]), ("NVS Memory", st.m["nvs"]),
        ("Cache Memory", st.m["cache"]), ("Processor Memory", "126.2 GB"), ("MTS", f"IBM.{st.m['mtm'][:4]}-{d['serial']}"),
        ("numegsupported", "1"), ("ETAutoMode", "tiered"), ("ETMonitor", "all"), ("IOPMmode", "Disabled"),
        ("ETCCMode", "-"), ("ETHMTMode", "Enabled"), ("ETSRMMode", "Disabled"), ("ETTierOrder", "High performance"),
        ("ETAutoModeAccel", "Disabled")])


@command("chsi", SYSTEM, "chsi [-name new_name] [-desc description] storage_image_ID",
         "Changes the name or description of the storage image.")
def c_chsi(st, s, a):
    if not a.has("name") and not a.has("desc"):
        raise Usage("CMUN00011E chsi: Give -name or -desc.")
    return "\n".join(st.chsi(a.get("name"), a.get("desc")))


@command("lsserver", VIEW, "lsserver [-s | -l] [server_ID ...]", "Lists the servers (central processor complexes).")
def c_lsserver(st, s, a):
    rows = [[f"{st.image_id}/{n:02d}", "1", f"{st.d['serial']}ESS{n}1", "0", "Online", LMC, "AIX 7.2", BUNDLE]
            for n in (0, 1)]
    if a.has("s"):
        return "\n".join(r[0] for r in rows)
    cols = ["ID", "Image ID", "Image Name", "Power Control", "State"]
    if a.has("l"):
        cols += ["LIC Version", "OS Version", "Bundle Version"]
    return table(s, "Server", cols, [r[:len(cols)] for r in rows])


@command("lsframe", VIEW, "lsframe [-s | -l]", "Lists the frames.")
def c_lsframe(st, s, a):
    return table(s, "Frame", ["ID", "frm#", "Frame", "loc"], [[f"{st.image_id}/R1", "R1", "1", f"U{st.m['mtm'].replace('-', '.')}.{st.d['serial']}"]])


@command("lskey", VIEW, "lskey [storage_image_ID]", "Lists the licensed functions activated.")
def c_lskey(st, s, a):
    rows = [[f, "-", "Activated", "All"] for f in st.d["licensed"]]
    return table(s, "LicensedFunction", ["Activation Key", "Authorization Level (TB)", "Scope", "Group"],
                 [[r[0], "Unlimited", "All", "-"] for r in rows])


# --- physical

@command("lsarraysite", VIEW, "lsarraysite [-s | -l] [-state assigned|unassigned] [site_ID ...]", "Lists the array sites.")
def c_lsarraysite(st, s, a):
    rows = st.arraysite_rows()
    if a.get("state"):
        rows = [r for r in rows if r["state"].lower() == str(a.get("state")).lower()]
    if a.pos:
        want = set(id_list(a.pos, "S", "array site ID"))
        rows = [r for r in rows if r["id"] in want]
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols = ["Arsite", "DA Pair", "Dkcap (10^9B)", "State", "Array"]
    out = [[r["id"], r["da"], f"{r['dkcap']:.1f}", r["state"], r["array"]] for r in rows]
    if a.has("l"):
        cols += ["Diskrpm", "Diskclass", "Encrypt", "Drives"]
        out = [o + [str(r["rpm"]), "ENT", "supported", "8"] for o, r in zip(out, rows)]
    return table(s, "ArraySite", cols, out)


@command("mkarray", PHYS, "mkarray [-raidtype 5|6|10] -arsite array_site", "Creates an array on an array site.")
def c_mkarray(st, s, a):
    return "\n".join(st.mkarray(a.get("raidtype", "5"), id_list([a.need("arsite")], "S", "array site ID")))


@command("rmarray", PHYS, "rmarray [-quiet] array_ID ...", "Deletes arrays.")
def c_rmarray(st, s, a):
    ids = _ids(a, "A", "array ID")
    q = _confirm(a, f"array {', '.join(ids)}")
    return q if q else "\n".join(st.rmarray(ids))


@command("lsarray", VIEW, "lsarray [-s | -l] [-state assigned|unassigned] [array_ID ...]", "Lists the arrays.")
def c_lsarray(st, s, a):
    ranks = {r["array"]: k for k, r in st.d["ranks"].items()}
    ids = sorted(st.d["arrays"], key=lambda k: int(k[1:]))
    if a.pos:
        want = set(id_list(a.pos, "A", "array ID"))
        ids = [i for i in ids if i in want]
    if a.has("s"):
        return "\n".join(ids)
    cols = ["Array", "State", "Data", "RAIDtype", "arsite", "Rank", "DA Pair", "DDMcap (10^9B)"]
    rows = []
    for i in ids:
        x = st.d["arrays"][i]
        state = "Assigned" if i in ranks else "Unassigned"
        if a.get("state") and state.lower() != str(a.get("state")).lower():
            continue
        rows.append([i, state, "Normal", st.raid_label(x), x["site"], ranks.get(i), st.d["arraysites"][x["site"]]["da"],
                     "1200.0"])
    if a.has("l"):
        cols += ["diskclass", "encrypt"]
        rows = [r + ["ENT", "supported"] for r in rows]
    return table(s, "Array", cols, rows)


@command("mkrank", PHYS, "mkrank -array array_ID -stgtype fb|ckd [-extpool extent_pool_ID]", "Creates a rank on an array.")
def c_mkrank(st, s, a):
    return "\n".join(st.mkrank(a.need("array"), a.need("stgtype"), a.get("extpool")))


@command("chrank", PHYS, "chrank [-extpool extent_pool_ID | -unassign] rank_ID ...", "Assigns ranks to an extent pool or unassigns them.")
def c_chrank(st, s, a):
    if not a.has("extpool") and not a.has("unassign"):
        raise Usage("CMUN00011E chrank: Give -extpool or -unassign.")
    return "\n".join(st.chrank(_ids(a, "R", "rank ID"), a.get("extpool"), a.has("unassign")))


@command("rmrank", PHYS, "rmrank [-quiet] rank_ID ...", "Deletes ranks.")
def c_rmrank(st, s, a):
    ids = _ids(a, "R", "rank ID")
    q = _confirm(a, f"rank {', '.join(ids)}")
    return q if q else "\n".join(st.rmrank(ids))


@command("lsrank", VIEW, "lsrank [-s | -l] [-extpool extent_pool_ID] [-stgtype fb|ckd] [rank_ID ...]", "Lists the ranks.")
def c_lsrank(st, s, a):
    ids = sorted(st.d["ranks"], key=lambda k: int(k[1:]))
    if a.pos:
        want = set(id_list(a.pos, "R", "rank ID"))
        ids = [i for i in ids if i in want]
    rows = []
    for i in ids:
        r = st.d["ranks"][i]
        if a.get("extpool") and r["pool"] != str(a.get("extpool")).upper():
            continue
        if a.get("stgtype") and r["stgtype"] != str(a.get("stgtype")).lower():
            continue
        pool = st.d["pools"].get(r["pool"] or "", {})
        used = 0
        if r["pool"]:      # spread a pool's used extents over its ranks
            ranks = st.pool_ranks(r["pool"])
            pu = st.pool_used(r["pool"])
            used = pu // len(ranks) + (1 if ranks.index(i) < pu % len(ranks) else 0)
        rows.append([i, pool.get("rankgrp", "-") if r["pool"] else "-", "Normal" if r["pool"] else "Unassigned", "Normal",
                     r["array"], st.raid_label(st.d["arrays"][r["array"]]).split("(")[0], r["pool"], pool.get("name"),
                     r["stgtype"], str(st.rank_extents(r)), str(used)])
    if a.has("s"):
        return "\n".join(r[0] for r in rows)
    cols = ["ID", "Group", "State", "datastate", "Array", "RAIDtype", "extpoolID", "stgtype"]
    out = [r[:7] + [r[8]] for r in rows]
    if a.has("l"):
        cols = ["ID", "Group", "State", "datastate", "Array", "RAIDtype", "extpoolID", "extpoolnam", "stgtype", "exts",
                "usedexts", "encryptgrp", "marray"]
        out = [r + ["-", f"MA{int(r[4][1:]) + 1}"] for r in rows]
    return table(s, "Rank", cols, out)


@command("showrank", VIEW, "showrank rank_ID", "Displays the properties of a rank.")
def c_showrank(st, s, a):
    rid = _ids(a, "R", "rank ID")[0]
    r = st.d["ranks"].get(rid)
    if not r:
        raise DSError("CMUN03029E", f"showrank: Rank {rid} does not exist.")
    arr = st.d["arrays"][r["array"]]
    return props(s, "Rank", [("ID", rid), ("SN", f"{st.d['serial']}{rid}"), ("Group", st.d["pools"][r["pool"]]["rankgrp"]
                              if r["pool"] else "-"), ("State", "Normal" if r["pool"] else "Unassigned"),
                             ("datastate", "Normal"), ("Array", r["array"]), ("RAIDtype", st.raid_label(arr)),
                             ("extpoolID", r["pool"]), ("volumes", ", ".join(v for v, x in st.d["volumes"].items()
                                                                            if x.get("pool") == r["pool"]) if r["pool"] else "-"),
                             ("stgtype", r["stgtype"]), ("exts", st.rank_extents(r)), ("encryptgrp", "-")])


# --- extent pools

def _pool_cols(st, s, a, rows):
    ckd = None
    cols = ["Name", "ID", "stgtype", "rankgrp", "status", "availstor (2^30B)", "%allocated", "available", "reserved",
            "numvols"]
    out = [[r["name"], r["id"], r["stgtype"], str(r["rankgrp"]), r["status"], gib(r["availgib"]), str(r["pct"]),
            str(r["avail"]), "0", str(r["numvols"])] for r in rows]
    if a.has("l"):
        cols += ["numranks", "encryptgrp", "numtiers", "etmanaged", "directory"]
        out = [o + [str(r["numranks"]), "-", "1", "yes", r["path"]] for o, r in zip(out, rows)]
    return cols, out


@command("mkextpool", PHYS, "mkextpool -rankgrp 0|1 -stgtype fb|ckd [-path directory] extent_pool_name",
         "Creates an extent pool: a directory on the storage server (-path: an existing one).")
def c_mkextpool(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E mkextpool: Give the extent pool name.")
    return "\n".join(st.mkextpool(a.pos[0], a.need("rankgrp"), a.need("stgtype"), a.get("path", "")))


@command("chextpool", PHYS, "chextpool [-name new_name] [-threshold percent] extent_pool_ID", "Changes an extent pool.")
def c_chextpool(st, s, a):
    pid = _ids(a, "P", "extent pool ID")[0]
    return "\n".join(st.chextpool(pid, a.get("name"), a.get("threshold")))


@command("rmextpool", PHYS, "rmextpool [-quiet] extent_pool_ID ...", "Deletes extent pools (their ranks are unassigned).")
def c_rmextpool(st, s, a):
    ids = _ids(a, "P", "extent pool ID")
    q = _confirm(a, f"extent pool {', '.join(ids)}")
    return q if q else "\n".join(st.rmextpool(ids))


@command("lsextpool", VIEW, "lsextpool [-s | -l] [-stgtype fb|ckd] [-rankgrp 0|1] [extent_pool_ID ...]", "Lists the extent pools.")
def c_lsextpool(st, s, a):
    ids = sorted(st.d["pools"], key=lambda k: int(k[1:]))
    if a.pos:
        want = set(id_list(a.pos, "P", "extent pool ID"))
        ids = [i for i in ids if i in want]
    rows = [st.pool_row(i) for i in ids]
    rows = [r for r in rows if (not a.get("stgtype") or r["stgtype"] == str(a.get("stgtype")).lower())
            and (not a.get("rankgrp") or str(r["rankgrp"]) == str(a.get("rankgrp")))]
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols, out = _pool_cols(st, s, a, rows)
    return table(s, "ExtentPool", cols, out)


@command("showextpool", VIEW, "showextpool extent_pool_ID", "Displays the properties of an extent pool.")
def c_showextpool(st, s, a):
    pid = _ids(a, "P", "extent pool ID")[0]
    st._pool(pid, None, "showextpool")
    r = st.pool_row(pid)
    return props(s, "ExtentPool", [
        ("Name", r["name"]), ("ID", pid), ("stgtype", r["stgtype"]), ("totlstor (2^30B)", gib(r["capgib"])),
        ("availstor (2^30B)", gib(r["availgib"])), ("resvdstor (2^30B)", "0"), ("rankgrp", r["rankgrp"]),
        ("numranks", r["numranks"]), ("numvols", r["numvols"]), ("status", r["status"]), ("%allocated", r["pct"]),
        ("%available", 100 - r["pct"]), ("configured", r["extents"]), ("allowed", r["extents"]),
        ("available", r["avail"]), ("allocated", r["used"]), ("reserved", "0"), ("%limit", "100"),
        ("%threshold", r["threshold"]), ("encryptgrp", "-"), ("directory", r["path"]),
        ("directory free (2^30B)", gib(r["fs_free"] / (1 << 30))), ("files (2^30B)", f"{r['file_bytes'] / (1 << 30):.3f}")])


# --- LCUs, LSSs, address groups

@command("mklcu", LOGIC, "mklcu -qty quantity -id lcu_ID -ss ss_ID [-lcutype 3990-3|3990-tpf|3990-6|bs2000]",
         "Creates logical control units (each with its own Hercules device server).")
def c_mklcu(st, s, a):
    return "\n".join(st.mklcu(a.get("qty", 1), a.need("id"), a.need("ss"), a.get("lcutype", "3990-6")))


@command("chlcu", LOGIC, "chlcu [-ss new_ss_ID] [-lcutype type] lcu_ID ...", "Changes logical control units.")
def c_chlcu(st, s, a):
    return "\n".join(st.chlcu(_ids(a, what="LCU ID", width=2), a.get("ss"), a.get("lcutype")))


@command("rmlcu", LOGIC, "rmlcu [-quiet] lcu_ID ...", "Deletes logical control units.")
def c_rmlcu(st, s, a):
    ids = _ids(a, what="LCU ID", width=2)
    q = _confirm(a, f"LCU {', '.join(ids)}")
    return q if q else "\n".join(st.rmlcu(ids))


@command("lslcu", VIEW, "lslcu [-s | -l] [-addrgrp address_group] [lcu_ID ...]", "Lists the logical control units.")
def c_lslcu(st, s, a):
    rows = st.lss_rows("ckd")
    if a.pos:
        want = set(id_list(a.pos, what="LCU ID", width=2))
        rows = [r for r in rows if r["id"] in want]
    if a.get("addrgrp"):
        rows = [r for r in rows if r["addrgrp"] == str(a.get("addrgrp")).upper()]
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols = ["ID", "Group", "addrgrp", "confgvols", "subsys", "conbasetype"]
    out = [[r["id"], str(r["group"]), r["addrgrp"], str(r["confgvols"]), r["ss"], r["type"]] for r in rows]
    if a.has("l"):
        cols.append("resgrp")
        out = [o + ["RG0"] for o in out]
    return table(s, "LogicalControlUnit", cols, out)


@command("showlcu", VIEW, "showlcu lcu_ID", "Displays the properties of a logical control unit.")
def c_showlcu(st, s, a):
    lcu = _ids(a, what="LCU ID", width=2)[0]
    r = next((x for x in st.lss_rows("ckd") if x["id"] == lcu), None)
    if not r:
        raise DSError("CMUN02105E", f"showlcu: LCU {lcu} does not exist.")
    return props(s, "LogicalControlUnit", [
        ("ID", lcu), ("Group", r["group"]), ("addrgrp", r["addrgrp"]), ("confgvols", r["confgvols"]),
        ("subsys", "0x" + r["ss"]), ("conbasetype", r["type"]), ("pprcconsistgrp", _consistgrp(st, r["id"])),
        ("xtndlbztimout", "60 secs"), ("ccsesstimout", "300 secs"), ("xrcsesstimout", "300 secs"),
        ("crithvmode", "Disabled"), ("resgrp", "RG0")])


@command("lslss", VIEW, "lslss [-s | -l] [lss_ID ...]", "Lists the logical subsystems of FB volumes.")
def c_lslss(st, s, a):
    rows = st.lss_rows("fb")
    if a.pos:
        want = set(id_list(a.pos, what="LSS ID", width=2))
        rows = [r for r in rows if r["id"] in want]
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols = ["ID", "Group", "addrgrp", "stgtype", "confgvols"]
    out = [[r["id"], str(r["group"]), r["addrgrp"], "fb", str(r["confgvols"])] for r in rows]
    if a.has("l"):
        cols += ["subsys", "resgrp"]
        out = [o + [r["ss"], "RG0"] for o, r in zip(out, rows)]
    return table(s, "LogicalSubsystem", cols, out)


def _consistgrp(st, lss: str) -> str:
    """Enabled when a remote mirror path from the LSS was made with -consistgrp."""
    return "Enabled" if any(p["srclss"] == lss and p.get("consistgrp") for p in st.d.get("pprc_paths", {}).values()) else "Disabled"


@command("showlss", VIEW, "showlss lss_ID", "Displays the properties of an FB logical subsystem.")
def c_showlss(st, s, a):
    lss = _ids(a, what="LSS ID", width=2)[0]
    r = next((x for x in st.lss_rows("fb") if x["id"] == lss), None)
    if not r:
        raise DSError("CMUN02107E", f"showlss: LSS {lss} does not exist.")
    return props(s, "LogicalSubsystem", [("ID", lss), ("Group", r["group"]), ("addrgrp", r["addrgrp"]),
                                         ("stgtype", "fb"), ("confgvols", r["confgvols"]), ("subsys", "0x" + r["ss"]),
                                         ("pprcconsistgrp", _consistgrp(st, lss)), ("xtndlbztimout", "60 secs"), ("resgrp", "RG0")])


@command("lsaddressgrp", VIEW, "lsaddressgrp [-s | -l] [-stgtype fb|ckd]", "Lists the address groups.")
def c_lsaddressgrp(st, s, a):
    rows = st.addrgrp_rows()
    if a.get("stgtype"):
        rows = [r for r in rows if r["stgtype"] == str(a.get("stgtype")).lower()]
    if a.has("s"):
        return "\n".join(f"{st.image_id}/{r['id']}" for r in rows)
    return table(s, "AddressGroup", ["ID", "Stgtype", "Basevolnum", "Vols", "LSSs", "Confgvols"],
                 [[f"{st.image_id}/{r['id']}", r["stgtype"], r["basevolnum"], str(r["vols"]), str(r["lsss"]),
                   str(r["confgvols"])] for r in rows])


# --- CKD volumes

def _vol_filter(st, a, kinds):
    vols = [st.d["volumes"][k] for k in sorted(st.d["volumes"]) if st.d["volumes"][k]["kind"] in kinds]
    if a.pos:
        want = set(volid(v) for v in id_list(a.pos))
        vols = [v for v in vols if v["id"] in want]
    if a.get("extpool"):
        p = str(a.get("extpool")).upper().split("/")[-1]
        vols = [v for v in vols if (v.get("pool") or st.d["volumes"].get(v.get("base"), {}).get("pool")) == p]
    if a.get("lcu") or a.get("lss"):
        l = str(a.get("lcu") or a.get("lss")).upper()
        vols = [v for v in vols if v["id"][:2] == l]
    if a.get("volgrp"):
        g = str(a.get("volgrp")).upper().split("/")[-1]
        if g not in st.d["volgrps"]:
            raise DSError("CMUN02301E", f"{a.cmd}: Volume group {g} does not exist.")
        inside = set(st.volgrp_vols(g))
        vols = [v for v in vols if v["id"] in inside]
    if a.get("datatype"):
        vols = [v for v in vols if v.get("datatype", st.d["volumes"].get(v.get("base"), {}).get("datatype")) ==
                str(a.get("datatype")).upper()]
    if a.get("voltype"):
        t = str(a.get("voltype")).lower()
        vols = [v for v in vols if (t == "alias") == (v["kind"] == "alias")]
    return [st.vol_row(v) for v in vols]


@command("mkckdvol", LOGIC, "mkckdvol -extpool extent_pool_ID -cap capacity [-datatype 3390|3390-A|3380] [-name name] "
         "[-volser volser] [-sam standard|ese] volume_ID ...",
         "Creates CKD base volumes (-cap in cylinders, or mod1 units like mod9; -volser writes a VOL1 label).")
def c_mkckdvol(st, s, a):
    cap = a.need("cap")
    if str(cap).lower().startswith("mod"):
        cap = int(cap[3:]) * 1113
    return "\n".join(st.mkckdvol(_ids(a), a.need("extpool"), cap, a.get("datatype", "3390"), a.get("name", ""),
                                 a.get("volser", ""), a.get("sam", "standard")))


@command("mkaliasvol", LOGIC, "mkaliasvol -base volume_ID[-volume_ID] [-order increment|decrement] [-qty quantity] volume_ID",
         "Creates PAV alias volumes for CKD base volumes.")
def c_mkaliasvol(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E mkaliasvol: Give the starting alias volume ID.")
    return "\n".join(st.mkaliasvol([a.need("base")], a.pos[0], a.get("qty", 1), a.get("order", "decrement")))


@command("chckdvol", LOGIC, "chckdvol [-name new_name] [-cap new_capacity] [-quiet] volume_ID ...",
         "Changes CKD volumes; -cap expands them.")
def c_chckdvol(st, s, a):
    ids = _ids(a)
    if a.has("cap") and not a.has("quiet"):
        return f"Are you sure that you want to expand volume {', '.join(ids)} to {a.get('cap')} cylinders? [y/n]:"
    return "\n".join(st.chckdvol(ids, a.get("name"), a.get("cap")))


@command("rmckdvol", LOGIC, "rmckdvol [-quiet] volume_ID ...", "Deletes CKD base and alias volumes (and their files).")
def c_rmckdvol(st, s, a):
    ids = _ids(a)
    q = _confirm(a, f"CKD volume {', '.join(ids)}")
    return q if q else "\n".join(st.rmvol(ids, "ckd", "rmckdvol"))


@command("lsckdvol", VIEW, "lsckdvol [-s | -l] [-datatype 3390|3390-A|3380] [-voltype base|alias] [-extpool extent_pool_ID] "
         "[-lcu lcu_ID] [volume_ID ...]", "Lists the CKD volumes.")
def c_lsckdvol(st, s, a):
    rows = _vol_filter(st, a, ("ckd", "alias"))
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols = ["Name", "ID", "accstate", "datastate", "configstate", "deviceMTM", "voltype", "orgbvols", "extpool", "cap (cyl)"]
    out = []
    for r in rows:
        base = st.d["volumes"].get(r.get("base") or "", {})
        out.append([r["name"], r["id"], "Online", "Normal", "Normal", r["mtm"],
                    "CKD Alias" if r["kind"] == "alias" else "CKD Base", r.get("base"),
                    r.get("pool") or base.get("pool"), str(r.get("cyl", "-")) if r["kind"] == "ckd" else "-"])
    if a.has("l"):
        cols = ["Name", "ID", "accstate", "datastate", "configstate", "deviceMTM", "volser", "datatype", "voltype",
                "orgbvols", "extpool", "sam", "cap (cyl)", "cap (10^9B)", "cap (Mod1)", "eam", "reqcap (cyl)", "perfgrp",
                "resgrp"]
        out = [[o[0], o[1], o[2], o[3], o[4], o[5], r.get("volser") or "-",
                r.get("datatype", "3390") if r["kind"] == "ckd" else "-", o[6], o[7], o[8],
                r.get("sam", "standard") if r["kind"] == "ckd" else "-", o[9],
                f"{r['gb']:.1f}" if r["kind"] == "ckd" else "-", f"{r['mod1']:.1f}" if r["kind"] == "ckd" else "-",
                "managed" if r["kind"] == "ckd" else "-", o[9], "PG0", "RG0"] for o, r in zip(out, rows)]
    return table(s, "CKDVolume", cols, out)


@command("showckdvol", VIEW, "showckdvol volume_ID", "Displays the properties of a CKD volume.")
def c_showckdvol(st, s, a):
    vid = volid(_ids(a)[0])
    v = st.d["volumes"].get(vid)
    if not v or v["kind"] == "fb":
        raise DSError("CMUN02214E", f"showckdvol: CKD volume {vid} does not exist.")
    r = st.vol_row(v)
    alias = v["kind"] == "alias"
    aliases = sorted(k for k, x in st.d["volumes"].items() if x.get("base") == vid)
    base = st.d["volumes"].get(v.get("base") or "", {})
    return props(s, "CKDVolume", [
        ("Name", r["name"]), ("ID", vid), ("accstate", "Online"), ("datastate", "Normal"), ("configstate", "Normal"),
        ("deviceMTM", r["mtm"]), ("volser", r.get("volser") or "-"),
        ("datatype", base.get("datatype") if alias else v["datatype"]), ("voltype", "CKD Alias" if alias else "CKD Base"),
        ("orgbvols", v.get("base") or "-"), ("addrgrp", vid[0]), ("extpool", base.get("pool") if alias else v["pool"]),
        ("exts", r["extents"]), ("cap (cyl)", "-" if alias else v["cyl"]),
        ("cap (10^9B)", "-" if alias else f"{r['gb']:.1f}"), ("cap (2^30B)", "-" if alias else f"{r['gib']:.1f}"),
        ("cap (Mod1)", "-" if alias else f"{r['mod1']:.1f}"), ("sam", v.get("sam", "standard")), ("eam", "managed"),
        ("reqcap (cyl)", "-" if alias else v["cyl"]), ("aliases", " ".join(aliases) or "-"), ("perfgrp", "PG0"),
        ("resgrp", "RG0"), ("file", r.get("file", "-")),
        ("file size (10^6B)", f"{r.get('file_bytes', 0) / 1e6:.2f}" if not alias else "-")])


# --- FB volumes

@command("mkfbvol", LOGIC, "mkfbvol -extpool extent_pool_ID -cap capacity [-type ds|ess|blocks] [-name name] "
         "[-volgrp volume_group_ID] [-sam standard|ese] volume_ID ...",
         "Creates FB volumes (-cap in GiB for ds, 10^9 bytes for ess, 512-byte blocks for blocks).")
def c_mkfbvol(st, s, a):
    return "\n".join(st.mkfbvol(_ids(a), a.need("extpool"), a.need("cap"), a.get("type", "ds"), a.get("name", ""),
                                a.get("volgrp", ""), a.get("sam", "standard")))


@command("initckdvol", LOGIC, "initckdvol -action releasespace [-quiet] volume_ID ...",
         "Releases the extents of space-efficient (ESE) CKD volumes; their data is erased.")
def c_initckdvol(st, s, a):
    ids = _ids(a)
    if (a.get("action") or "").lower() != "releasespace":
        raise Usage("CMUN00013E initckdvol: -action is releasespace.")
    if not a.has("quiet"):
        return f"Are you sure that you want to release the space of volume {', '.join(ids)}? Its data is erased. [y/n]:"
    return "\n".join(st.releasespace(ids, "ckd", "initckdvol"))


@command("initfbvol", LOGIC, "initfbvol -action releasespace [-quiet] volume_ID ...",
         "Releases the extents of space-efficient (ESE) FB volumes; their data is erased.")
def c_initfbvol(st, s, a):
    ids = _ids(a)
    if (a.get("action") or "").lower() != "releasespace":
        raise Usage("CMUN00013E initfbvol: -action is releasespace.")
    if not a.has("quiet"):
        return f"Are you sure that you want to release the space of volume {', '.join(ids)}? Its data is erased. [y/n]:"
    return "\n".join(st.releasespace(ids, "fb", "initfbvol"))


@command("lsimportfile", VIEW, "lsimportfile", "HERC-SE extension: the DASD images in the import directory, and what each holds.")
def c_lsimportfile(st, s, a):
    rows = [[f["file"], f.get("kind", "-").upper() if not f["error"] else "-", f.get("devtype", "-"),
             str(f.get("cyl", f.get("blocks", "-"))) if not f["error"] else "-", "yes" if f.get("compressed") else "no",
             str(f["size"]), f["error"] or "-"] for f in st.import_files()]
    return table(s, "ImportFile", ["name", "type", "devtype", "cyls/blocks", "compressed", "bytes", "error"], rows)


@command("importvol", LOGIC, "importvol -extpool extent_pool_ID -file file_name [-volser volser] [-name name] [-move] volume_ID",
         "HERC-SE extension: makes a volume of an existing DASD image (CKD, CCKD, FBA, CFBA) in the import directory.")
def c_importvol(st, s, a):
    ids = _ids(a)
    if len(ids) != 1:
        raise Usage("CMUN00011E importvol: Give one volume ID.")
    return "\n".join(st.importvol(ids[0], a.need("extpool"), a.need("file"), a.get("volser", ""), a.get("name", ""),
                                  a.has("move")))


@command("chfbvol", LOGIC, "chfbvol [-name new_name] [-cap new_capacity] [-quiet] volume_ID ...", "Changes FB volumes; -cap expands them.")
def c_chfbvol(st, s, a):
    ids = _ids(a)
    if a.has("cap") and not a.has("quiet"):
        return f"Are you sure that you want to expand volume {', '.join(ids)}? [y/n]:"
    return "\n".join(st.chfbvol(ids, a.get("name"), a.get("cap")))


@command("rmfbvol", LOGIC, "rmfbvol [-quiet] volume_ID ...", "Deletes FB volumes (and their files).")
def c_rmfbvol(st, s, a):
    ids = _ids(a)
    q = _confirm(a, f"FB volume {', '.join(ids)}")
    return q if q else "\n".join(st.rmvol(ids, "fb", "rmfbvol"))


@command("lsfbvol", VIEW, "lsfbvol [-s | -l] [-extpool extent_pool_ID] [-lss lss_ID] [-volgrp volume_group_ID] [volume_ID ...]",
         "Lists the FB volumes.")
def c_lsfbvol(st, s, a):
    rows = _vol_filter(st, a, ("fb",))
    if a.has("s"):
        return "\n".join(r["id"] for r in rows)
    cols = ["Name", "ID", "accstate", "datastate", "configstate", "deviceMTM", "datatype", "extpool", "cap (2^30B)",
            "cap (10^9B)", "cap (blocks)"]
    out = [[r["name"], r["id"], "Online", "Normal", "Normal", r["mtm"], "FB 512", r["pool"],
            f"{r['gib']:.1f}" if r["captype"] != "ess" else "-", f"{r['gb']:.1f}" if r["captype"] == "ess" else "-",
            str(r["blocks"])] for r in rows]
    if a.has("l"):
        cols = cols[:7] + ["extpool", "sam", "captype"] + cols[8:] + ["volgrp", "eam", "reqcap (blocks)", "perfgrp", "resgrp"]
        out = [o[:8] + [r.get("sam", "standard"), {"ds": "DS", "ess": "ESS", "blocks": "Blocks"}[r["captype"]]] + o[8:]
               + [",".join(g for g in r["volgrps"]) or "-", "managed", str(r["blocks"]), "PG0", "RG0"]
               for o, r in zip(out, rows)]
    return table(s, "FBVolume", cols, out)


@command("showfbvol", VIEW, "showfbvol volume_ID", "Displays the properties of an FB volume.")
def c_showfbvol(st, s, a):
    vid = volid(_ids(a)[0])
    v = st.d["volumes"].get(vid)
    if not v or v["kind"] != "fb":
        raise DSError("CMUN02214E", f"showfbvol: FB volume {vid} does not exist.")
    r = st.vol_row(v)
    return props(s, "FBVolume", [
        ("Name", r["name"]), ("ID", vid), ("accstate", "Online"), ("datastate", "Normal"), ("configstate", "Normal"),
        ("deviceMTM", r["mtm"]), ("datatype", "FB 512"), ("addrgrp", vid[0]), ("extpool", v["pool"]),
        ("exts", r["extents"]), ("captype", {"ds": "DS", "ess": "ESS", "blocks": "Blocks"}[v["captype"]]),
        ("cap (2^30B)", f"{r['gib']:.1f}"), ("cap (10^9B)", f"{r['gb']:.1f}"), ("cap (blocks)", v["blocks"]),
        ("volgrp", ",".join(r["volgrps"]) or "-"), ("sam", v.get("sam", "standard")), ("eam", "managed"),
        ("reqcap (blocks)", v["blocks"]), ("perfgrp", "PG0"), ("resgrp", "RG0"), ("file", r["file"]),
        ("file size (10^6B)", f"{r['file_bytes'] / 1e6:.2f}")])


# --- volume groups

@command("mkvolgrp", LOGIC, "mkvolgrp [-type scsimask|scsimap256|os400mask|os400map] [-volume volume_ID ...] volume_group_name",
         "Creates a volume group of FB volumes.")
def c_mkvolgrp(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E mkvolgrp: Give the volume group name.")
    return "\n".join(st.mkvolgrp(a.pos[0], a.get("type", "scsimask"), [a.get("volume")] if a.get("volume") else []))


@command("chvolgrp", LOGIC, "chvolgrp [-name new_name] [-action add|remove|replace -volume volume_ID ...] volume_group_ID",
         "Changes a volume group.")
def c_chvolgrp(st, s, a):
    gid = _ids(a, "V", "volume group ID")[0]
    if a.has("action") and not a.has("volume"):
        raise Usage("CMUN00011E chvolgrp: -action needs -volume.")
    return "\n".join(st.chvolgrp(gid, a.get("action"), [a.get("volume")] if a.get("volume") else [], a.get("name")))


@command("rmvolgrp", LOGIC, "rmvolgrp [-quiet] volume_group_ID ...", "Deletes volume groups.")
def c_rmvolgrp(st, s, a):
    ids = _ids(a, "V", "volume group ID")
    q = _confirm(a, f"volume group {', '.join(ids)}")
    return q if q else "\n".join(st.rmvolgrp(ids))


@command("lsvolgrp", VIEW, "lsvolgrp [-s | -l] [-type type] [-volume volume_ID] [volume_group_ID ...]", "Lists the volume groups.")
def c_lsvolgrp(st, s, a):
    ids = sorted(st.d["volgrps"], key=lambda k: int(k[1:]))
    if a.pos:
        want = set(id_list(a.pos, "V", "volume group ID"))
        ids = [i for i in ids if i in want]
    if a.get("type"):
        ids = [i for i in ids if st.d["volgrps"][i]["type"] == str(a.get("type")).lower()]
    if a.get("volume"):
        v = volid(a.get("volume"))
        ids = [i for i in ids if v in st.volgrp_vols(i)]
    if a.has("s"):
        return "\n".join(ids)
    tname = lambda t: VOLGRP_TYPES.get(t, "FICON/ESCON All")
    return table(s, "VolumeGroup", ["Name", "ID", "Type"], [[st.d["volgrps"][i]["name"], i, tname(st.d["volgrps"][i]["type"])]
                                                           for i in ids])


@command("showvolgrp", VIEW, "showvolgrp [-lunmap] volume_group_ID", "Displays a volume group and its volumes.")
def c_showvolgrp(st, s, a):
    gid = _ids(a, "V", "volume group ID")[0]
    vg = st._volgrp(gid, "showvolgrp")
    vols = st.volgrp_vols(gid)
    text = props(s, "VolumeGroup", [("Name", vg["name"]), ("ID", gid), ("Type", VOLGRP_TYPES.get(vg["type"], "FICON/ESCON All")),
                                    ("Vols", " ".join(vols) or "-")])
    if a.has("lunmap") and vg["type"] != "ficonall":
        text += "\n" + "=" * 28 + "LUN Mapping" + "=" * 27 + "\n" + table(s, "LunMap", ["vol", "lun"],
                                                                           [[v, f"{i:02X}"] for i, v in enumerate(vols)])
    return text


# --- host connections and ports

def _host_rows(st, hids):
    out = []
    for h in hids:
        x = st.d["hosts"][h]
        ports = "all" if x["ioports"] == "all" else ",".join(x["ioports"])
        ficon = PROFILES[x["profile"]] in MAINFRAME
        out.append([x["name"], h, x["wwpn"], PROFILES[x["profile"]], "-" if ficon else "512",
                    "-" if ficon else "reportLUN", x["profile"], "0",
                    x.get("volgrp"), "-", ports, "Unknown", "-", x.get("host")])
    return out


@command("mkhostconnect", LOGIC, "mkhostconnect -wwname wwpn | -profile \"IBM System z - FICON\" [-profile port_profile | "
         "-hosttype host_type] [-volgrp volume_group_ID] [-ioport port_ID ...|all] [-host host_name] host_connection_name",
         "Creates a host connection (its attachment key lets a Support Element reach the volumes).")
def c_mkhostconnect(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E mkhostconnect: Give the host connection name.")
    return "\n".join(st.mkhostconnect(a.pos[0], a.get("wwname", ""), a.get("profile", ""), a.get("hosttype", ""),
                                      a.get("volgrp", ""), a.get("ioport", "all"), a.get("host", "")))


@command("chhostconnect", LOGIC, "chhostconnect [-name new_name] [-volgrp volume_group_ID|none] [-ioport port_ID ...|all] "
         "[-profile port_profile] [-newkey] host_connection_ID", "Changes a host connection; -newkey gives it a new attachment key.")
def c_chhostconnect(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E chhostconnect: Give the host connection ID.")
    return "\n".join(st.chhostconnect(a.pos[0], a.get("name"), a.get("volgrp"), a.get("ioport"), a.get("profile"),
                                      a.has("newkey")))


@command("rmhostconnect", LOGIC, "rmhostconnect [-quiet] host_connection_ID ...", "Deletes host connections.")
def c_rmhostconnect(st, s, a):
    if not a.pos:
        raise Usage("CMUN00011E rmhostconnect: Give the host connection ID.")
    q = _confirm(a, f"host connection {', '.join(a.pos)}")
    return q if q else "\n".join(st.rmhostconnect(a.pos))


@command("lshostconnect", VIEW, "lshostconnect [-s | -l] [-volgrp volume_group_ID] [host_connection_ID ...]", "Lists the host connections.")
def c_lshostconnect(st, s, a):
    hids = sorted(st.d["hosts"], key=int)
    if a.pos:
        hids = [h for h in hids if h in {p.split("/")[-1] for p in a.pos}]
    if a.get("volgrp"):
        hids = [h for h in hids if st.d["hosts"][h].get("volgrp") == str(a.get("volgrp")).upper()]
    rows = _host_rows(st, hids)
    if a.has("s"):
        return "\n".join(r[1] for r in rows)
    cols = ["Name", "ID", "WWPN", "HostType", "Profile", "portgrp", "volgrpID", "ESSIOport"]
    out = [[r[0], r[1], r[2], r[3], r[6], r[7], r[8], r[10]] for r in rows]
    if a.has("l"):
        cols = ["Name", "ID", "WWPN", "HostType", "LBS", "Addrdiscovery", "Profile", "portgrp", "volgrpID", "atchtopo",
                "ESSIOport", "speed", "desc", "host"]
        out = rows
    return table(s, "HostConnection", cols, out)


@command("showhostconnect", VIEW, "showhostconnect host_connection_ID", "Displays a host connection.")
def c_showhostconnect(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E showhostconnect: Give the host connection ID.")
    hid = a.pos[0].split("/")[-1]
    if hid not in st.d["hosts"]:
        raise DSError("CMUN02404E", f"showhostconnect: Host connection {hid} does not exist.")
    r = _host_rows(st, [hid])[0]
    return props(s, "HostConnection", list(zip(["Name", "ID", "WWPN", "HostType", "LBS", "Addrdiscovery", "Profile",
                                                "portgrp", "volgrpID", "atchtopo", "ESSIOport", "speed", "desc", "host"], r))
                 + [("volumes", len(st.host_volumes(hid)))])


@command("lsportprof", VIEW, "lsportprof storage_image_ID", "Lists the host port profiles.")
def c_lsportprof(st, s, a):
    return table(s, "PortProfile", ["Name", "AddrDiscovery", "LBS"], [[p, "reportLUN" if v not in MAINFRAME else "-",
                                                                     "512" if v not in MAINFRAME else "-"]
                                                                    for p, v in PROFILES.items() if p in st.profiles()])


@command("lshosttype", VIEW, "lshosttype [-type volume_group_type]", "Lists the host types.")
def c_lshosttype(st, s, a):
    return table(s, "HostType", ["HostType", "Profile", "AddrDiscovery", "LBS"],
                 [[v, p, "reportLUN" if v not in MAINFRAME else "-", "512" if v not in MAINFRAME else "-"]
                  for p, v in PROFILES.items() if p in st.profiles()])


@command("lsioport", VIEW, "lsioport [-s | -l] [-topology ficon|scsi-fcp|fc-al] [port_ID ...]", "Lists the I/O ports.")
def c_lsioport(st, s, a):
    ids = IOPORTS
    if a.pos:
        want = {p.upper().split("/")[-1] for p in " ".join(a.pos).replace(",", " ").split()}
        ids = [i for i in ids if i in want]
    rows = []
    for p in ids:
        x = st.d["ioports"][p]
        if a.get("topology") and x["topo"].replace("-", "").lower() != str(a.get("topology")).lower().replace("-", ""):
            continue
        rows.append([p, st.wwpn(p), x["state"], "Fibre Channel-SW", x["topo"], "0", "16 Gb/s"])
    if a.has("s"):
        return "\n".join(r[0] for r in rows)
    cols = ["ID", "WWPN", "State", "Type", "topo", "portgrp"]
    out = [r[:6] for r in rows]
    if a.has("l"):
        cols += ["Speed", "Frame", "I/O Enclosure", "HA Card", "speed", "FEC"]
        out = [r + [f"R1", f"I/O {int(r[0][2]) + 1}", r[0][3], r[6], "Enabled"] for r in rows]
        cols = cols[:6] + cols[6:]
    return table(s, "IOPort", cols, out)


@command("showioport", VIEW, "showioport port_ID", "Displays an I/O port.")
def c_showioport(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E showioport: Give the I/O port ID.")
    p = a.pos[0].upper().split("/")[-1]
    if p not in st.d["ioports"]:
        raise DSError("CMUN02403E", f"showioport: I/O port {p} does not exist.")
    x = st.d["ioports"][p]
    hosts = [h for h, y in st.d["hosts"].items() if y["ioports"] == "all" or p in y["ioports"]]
    return props(s, "IOPort", [("ID", p), ("WWPN", st.wwpn(p)), ("State", x["state"]), ("loc", f"U2834.984.{st.d['serial']}-P1-C{p[3]}"),
                               ("Type", "Fibre Channel-SW"), ("Speed (Gb/s)", "16 Gb/s"), ("topo", x["topo"]),
                               ("portgrp", "0"), ("unkSCSIlog", "-"), ("hostconnect", ", ".join(hosts) or "-")])


@command("setioport", PHYS, "setioport -topology ficon|scsi-fcp|fc-al port_ID ...", "Sets the topology of I/O ports.")
def c_setioport(st, s, a):
    if not a.pos:
        raise Usage("CMUN00011E setioport: Give the I/O port IDs.")
    return "\n".join(st.setioport(" ".join(a.pos).replace(",", " ").split(), a.need("topology")))


# --- copy services: FlashCopy

def _pairs(a: Args) -> list:
    """source:target pairs; ranges pair up in order (0100-0103:0200-0203)."""
    if not a.pos:
        raise Usage(f"CMUN00011E {a.cmd}: Give the FlashCopy pairs, source_volume_ID:target_volume_ID.")
    out = []
    for arg in " ".join(a.pos).replace(",", " ").split():
        if ":" not in arg:
            raise Usage(f"CMUN00012E {a.cmd}: {arg} is not a volume pair source:target.")
        src, tgt = arg.split(":", 1)
        ss, ts = id_list([src]), id_list([tgt])
        if len(ss) != len(ts):
            raise Usage(f"CMUN00012E {a.cmd}: {arg}: the source and target ranges have different lengths.")
        out += [(volid(x), volid(y)) for x, y in zip(ss, ts)]
    return out


def _copy(st, cmd):
    if st.copy is None:
        raise DSError("CMUN03100E", f"{cmd}: Copy services need the storage console's device servers.")
    return st.copy


@command("mkflash", LOGIC, "mkflash [-persist] [-record] [-nocp | -cp] [-tgtinhibit] [-freeze] [-seqnum number] "
         "source_volume_ID:target_volume_ID ...",
         "Makes FlashCopy point-in-time copies; the sources are copied at one instant (a consistency group).")
def c_mkflash(st, s, a):
    opts = {k: a.has(k) for k in ("persist", "record", "nocp", "tgtinhibit", "freeze")}
    return _join(_copy(st, "mkflash").mkflash(_pairs(a), opts, str(a.get("seqnum") or "")))


@command("resyncflash", LOGIC, "resyncflash [-record] [-persist] [-seqnum number] source_volume_ID:target_volume_ID ...",
         "Copies a -record FlashCopy pair's source to its target again (a new point in time).")
def c_resyncflash(st, s, a):
    return _join(_copy(st, "resyncflash").resyncflash(_pairs(a), str(a.get("seqnum") or "")))


@command("reverseflash", LOGIC, "reverseflash [-record] [-persist] [-seqnum number] source_volume_ID:target_volume_ID ...",
         "Copies a -record FlashCopy pair's target back onto its source; the pair becomes target:source.")
def c_reverseflash(st, s, a):
    return _join(_copy(st, "reverseflash").reverseflash(_pairs(a), str(a.get("seqnum") or "")))


async def _join(coro):
    return "\n".join(await coro)


@command("unfreezeflash", LOGIC, "unfreezeflash LSS_ID ...",
         "Ends the FlashCopy consistency group of LSSs: the sources held by mkflash -freeze get their hosts' I/O again.")
def c_unfreezeflash(st, s, a):
    if not a.pos:
        raise Usage("CMUN00011E unfreezeflash: Give the LSS IDs.")
    return "\n".join(_copy(st, "unfreezeflash").unfreezeflash([x for p in a.pos for x in p.replace(",", " ").split()]))


@command("rmflash", LOGIC, "rmflash [-quiet] source_volume_ID:target_volume_ID ...", "Removes FlashCopy relationships.")
def c_rmflash(st, s, a):
    pairs = _pairs(a)
    q = _confirm(a, f"the FlashCopy pair {', '.join(f'{x}:{y}' for x, y in pairs)}")
    if q:
        return q.replace("delete the FlashCopy", "remove the FlashCopy")
    return "\n".join(_copy(st, "rmflash").rmflash(pairs))


@command("lsflash", VIEW, "lsflash [-s | -l] [-seqnum number] [volume_ID | source:target ...]", "Lists the FlashCopy relationships.")
def c_lsflash(st, s, a):
    rel = st.d.get("flash", {})
    keys = sorted(rel)
    if a.pos:
        want = set()
        for arg in " ".join(a.pos).replace(",", " ").split():
            if ":" in arg:
                want |= {f"{x}:{y}" for x, y in _pairs(Args(a.cmd, {}, [arg]))}
            else:
                want |= {k for k in keys for v in id_list([arg]) if k.split(":")[0] == v.upper() or k.split(":")[1] == v.upper()}
        keys = [k for k in keys if k in want]
    if a.get("seqnum"):
        keys = [k for k in keys if rel[k]["seq"] == str(a.get("seqnum"))]
    if a.has("s"):
        return "\n".join(keys)
    en = lambda b: "Enabled" if b else "Disabled"
    stamp = lambda t: time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(t))
    cols = ["ID", "SrcLSS", "SequenceNum", "Timeout", "ActiveCopy", "Recording", "Persistent", "Revertible",
            "SourceWriteEnabled", "TargetWriteEnabled", "BackgroundCopy"]
    rows = [[k, k[:2], rel[k]["seq"], "60", "Disabled", en(rel[k]["record"]), en(rel[k]["persist"]),
             en(rel[k]["revertible"]), "Enabled", en(not rel[k]["tgtinhibit"]), en(not rel[k]["nocp"])] for k in keys]
    if a.has("l"):
        cols += ["OutOfSyncTracks", "DateCreated", "DateSynced", "State", "isTgtSE", "Pmir"]
        rows = [r + ["0", stamp(rel[k]["created"]), stamp(rel[k]["synced"]), "Valid", "Standard", "No"]
                for r, k in zip(rows, keys)]
    return table(s, "FlashCopy", cols, rows)


# --- copy services: remote mirror and copy (Metro Mirror, Global Copy)

def _pprc(st, cmd):
    if st.pprc is None:
        raise DSError("CMUN03200E", f"{cmd}: Remote mirror and copy needs the storage console's device servers.")
    return st.pprc


@command("mkpprcpath", LOGIC, "mkpprcpath -remotedev storage_image_ID -remotewwnn wwnn -srclss source_LSS_ID "
         "-tgtlss target_LSS_ID -remoteurl console_address -remotekey attachment_key [-remotefingerprint fp] "
         "[-consistgrp] source_port:target_port ...",
         "Makes a remote mirror and copy path to an LSS of another storage system (-remoteurl, -remotekey: how to "
         "reach its storage console; -remotefingerprint: its https:// certificate), or of this one (-remotedev this "
         "storage image, no -remoteurl and -remotekey).")
def c_mkpprcpath(st, s, a):
    return _join(_pprc(st, "mkpprcpath").mkpprcpath(a.need("remotedev"), a.get("remotewwnn", ""), a.need("srclss"),
                                                    a.need("tgtlss"), [p.upper() for p in a.pos], a.get("remoteurl", ""),
                                                    a.get("remotekey", ""), a.get("remotefingerprint", ""),
                                                    a.has("consistgrp")))


@command("lspprcpath", VIEW, "lspprcpath [-s | -l] [-remotedev storage_image_ID] [source_LSS_ID ...]", "Lists the remote mirror and copy paths.")
def c_lspprcpath(st, s, a):
    paths = st.d.get("pprc_paths", {})
    keys = sorted(paths)
    if a.pos:
        keys = [k for k in keys if k[:2] in {p.upper() for p in a.pos}]
    if a.get("remotedev"):
        keys = [k for k in keys if paths[k]["remotedev"] == str(a.get("remotedev")).upper()]
    if a.has("s"):
        return "\n".join(f"{paths[k]['srclss']}:{paths[k]['tgtlss']}" for k in keys)
    rows = []
    for k in keys:
        x = paths[k]
        for port in x["ports"]:
            sp, _, tp = port.partition(":")
            rows.append([x["srclss"], x["tgtlss"], "Success", st.d["lcus"].get(x["srclss"], st.d["lss_fb"].get(x["srclss"], {})).get("ss", "-"),
                         sp, "Enabled", x["wwnn"], x["remotedev"], x["url"]])
    cols = ["Src", "Tgt", "State", "SS", "Port", "Attached Port", "Tgt WWNN"]
    if a.has("l"):
        return table(s, "PPRCPath", cols + ["Remote Dev", "Remote console"], rows)
    return table(s, "PPRCPath", cols, [r[:7] for r in rows])


@command("rmpprcpath", LOGIC, "rmpprcpath -remotedev storage_image_ID [-quiet] source_LSS_ID:target_LSS_ID ...", "Removes remote mirror and copy paths.")
def c_rmpprcpath(st, s, a):
    pairs = []
    for arg in a.pos:
        if ":" not in arg:
            raise Usage(f"CMUN00012E rmpprcpath: {arg} is not source_LSS:target_LSS.")
        pairs.append(tuple(x.upper() for x in arg.split(":", 1)))
    if not pairs:
        raise Usage("CMUN00011E rmpprcpath: Give the paths, source_LSS_ID:target_LSS_ID.")
    q = _confirm(a, f"the Remote Mirror and Copy path {', '.join(':'.join(p) for p in pairs)}")
    return q if q else "\n".join(_pprc(st, "rmpprcpath").rmpprcpath(a.need("remotedev"), pairs))


@command("mkpprc", LOGIC, "mkpprc -remotedev storage_image_ID -type mmir|gcp [-mode full] source_volume_ID:target_volume_ID ...",
         "Makes remote mirror and copy pairs: Metro Mirror (mmir, synchronous) or Global Copy (gcp).")
def c_mkpprc(st, s, a):
    return _join(_pprc(st, "mkpprc").mkpprc(a.need("remotedev"), a.get("type", "mmir"), _pairs(a)))


@command("lspprc", VIEW, "lspprc [-s | -l] [-remotedev storage_image_ID] [volume_ID | source:target ...]",
         "Lists the remote mirror and copy pairs of this storage system (as primary or as secondary).")
def c_lspprc(st, s, a):
    rows = []
    for k, r in sorted(st.d.get("pprc", {}).items()):
        rows.append([k, r["state"], r.get("reason", "-"), {"mmir": "Metro Mirror", "gcp": "Global Copy"}[r["type"]], k[:2],
                     "60", "Disabled", "Invalid", "True" if r["state"] == "Full Duplex" else "False",
                     str(r.get("outofsync", 0)), r["remotedev"]])
    for vid, r in sorted(st.d.get("pprc_secondary", {}).items()):
        src = str(r.get("primary", "?")).split("/")[-1]
        rows.append([f"{src}:{vid}", r["state"], "-", {"mmir": "Metro Mirror", "gcp": "Global Copy"}.get(r.get("type"), "-"),
                     src[:2], "-", "Disabled", "Invalid", "-", "-", str(r.get("primary", "?")).split("/")[0]])
    if a.pos:
        want = {p.upper() for p in " ".join(a.pos).replace(",", " ").split()}
        rows = [r for r in rows if r[0] in want or r[0].split(":")[0] in want or r[0].split(":")[1] in want]
    if a.get("remotedev"):
        rows = [r for r in rows if r[10] == str(a.get("remotedev")).upper()]
    if a.has("s"):
        return "\n".join(r[0] for r in rows)
    cols = ["ID", "State", "Reason", "Type", "SourceLSS", "Timeout (secs)", "Critical Mode", "First Pass Status"]
    if a.has("l"):
        return table(s, "PPRC", cols + ["Full Duplex", "OutOfSync", "Remote Dev"], [r[:7] + [r[7], r[8], r[9], r[10]] for r in rows])
    return table(s, "PPRC", cols, [r[:8] for r in rows])


@command("pausepprc", LOGIC, "pausepprc -remotedev storage_image_ID source_volume_ID:target_volume_ID ...", "Suspends remote mirror and copy pairs.")
def c_pausepprc(st, s, a):
    return _join(_pprc(st, "pausepprc").pausepprc(_pairs(a)))


@command("resumepprc", LOGIC, "resumepprc -remotedev storage_image_ID [-type mmir|gcp] source_volume_ID:target_volume_ID ...",
         "Resumes suspended remote mirror and copy pairs (the volumes are copied again).")
def c_resumepprc(st, s, a):
    return _join(_pprc(st, "resumepprc").resumepprc(_pairs(a), a.get("type", "")))


@command("rmpprc", LOGIC, "rmpprc -remotedev storage_image_ID [-quiet] source_volume_ID:target_volume_ID ...", "Removes remote mirror and copy pairs.")
def c_rmpprc(st, s, a):
    pairs = _pairs(a)
    q = _confirm(a, f"the Remote Mirror and Copy pair {', '.join(f'{x}:{y}' for x, y in pairs)}")
    if q:
        return q
    return _join(_pprc(st, "rmpprc").rmpprc(pairs))


def _lss_pairs(a: Args, cmd: str) -> list:
    out = []
    for arg in " ".join(a.pos).replace(",", " ").split():
        if ":" not in arg:
            raise Usage(f"CMUN00012E {cmd}: {arg} is not source_LSS:target_LSS.")
        out.append(tuple(x.upper() for x in arg.split(":", 1)))
    if not out:
        raise Usage(f"CMUN00011E {cmd}: Give the LSS pairs, source_LSS_ID:target_LSS_ID.")
    return out


@command("freezepprc", LOGIC, "freezepprc -remotedev storage_image_ID source_LSS_ID:target_LSS_ID ...",
         "Makes a consistency group: suspends the LSS pairs' remote mirror and copy pairs and holds their hosts' I/O "
         "until unfreezepprc (or 60 seconds).")
def c_freezepprc(st, s, a):
    return _join(_pprc(st, "freezepprc").freezepprc(a.need("remotedev"), _lss_pairs(a, "freezepprc")))


@command("unfreezepprc", LOGIC, "unfreezepprc -remotedev storage_image_ID source_LSS_ID:target_LSS_ID ...",
         "Ends a consistency group made by freezepprc: the hosts' I/O goes on (the pairs stay suspended).")
def c_unfreezepprc(st, s, a):
    return "\n".join(_pprc(st, "unfreezepprc").unfreezepprc(a.need("remotedev"), _lss_pairs(a, "unfreezepprc")))


@command("failbackpprc", LOGIC, "failbackpprc -remotedev storage_image_ID -type mmir|gcp volume_ID:remote_volume_ID ...",
         "Where a failover was made: makes the volumes primaries again and copies them to the other storage system.")
def c_failbackpprc(st, s, a):
    return _join(_pprc(st, "failbackpprc").failbackpprc(a.need("remotedev"), a.get("type", "mmir"), _pairs(a)))


@command("failoverpprc", LOGIC, "failoverpprc -remotedev storage_image_ID -type mmir|gcp target_volume_ID:source_volume_ID ...",
         "On the secondary storage system: makes remote mirror and copy targets usable by its hosts.")
def c_failoverpprc(st, s, a):
    return "\n".join(_pprc(st, "failoverpprc").failoverpprc(_pairs(a)))


# --- copy services: Global Mirror (sessions, Global Copy plus FlashCopy)

def _gmir(st, cmd):
    if st.gmir is None:
        raise DSError("CMUN03300E", f"{cmd}: Global Mirror needs the storage console's device servers.")
    return st.gmir


def _sid(a: Args, cmd: str) -> str:
    if a.get("session"):
        return str(a.get("session"))
    if len(a.pos) != 1:
        raise Usage(f"CMUN00011E {cmd}: Give the session ID.")
    return a.pos[0]


def _int(a: Args, name: str, default: int) -> int:
    v = a.get(name)
    if v is None:
        return default
    try:
        return int(v)
    except ValueError:
        raise Usage(f"CMUN00013E {a.cmd}: -{name} is a number.") from None


@command("mksession", LOGIC, "mksession -lss LSS_ID [-volume volume_ID[,...]] session_ID",
         "Opens a Global Mirror session (01-FF) of an LSS, with its volumes.")
def c_mksession(st, s, a):
    vols = id_list([a.get("volume")]) if a.get("volume") else []
    return "\n".join(_gmir(st, "mksession").mksession(a.need("lss"), _sid(a, "mksession"), vols))


@command("chsession", LOGIC, "chsession -lss LSS_ID -action add|remove -volume volume_ID[,...] session_ID",
         "Adds volumes to a Global Mirror session or removes them.")
def c_chsession(st, s, a):
    return "\n".join(_gmir(st, "chsession").chsession(a.need("lss"), _sid(a, "chsession"), a.need("action"),
                                                       id_list([a.need("volume")])))


@command("rmsession", LOGIC, "rmsession -lss LSS_ID [-quiet] session_ID", "Closes a Global Mirror session.")
def c_rmsession(st, s, a):
    sid = _sid(a, "rmsession")
    q = _confirm(a, f"session {sid}")
    return q.replace("delete session", "close session") if q else "\n".join(_gmir(st, "rmsession").rmsession(a.need("lss"), sid))


@command("lssession", VIEW, "lssession [-s | -l] [LSS_ID ...]", "Lists the Global Mirror sessions and their volumes.")
def c_lssession(st, s, a):
    rows = []
    lsss = [x for p in a.pos for x in p.replace(",", " ").split()] or [""]
    for lss in lsss:
        rows += _gmir(st, "lssession").session_rows(lss)
    if a.has("s"):
        return "\n".join(sorted({f"{r['lss']}/{r['session']}" for r in rows}))
    cols = ["LSSID", "Session", "Status", "Volume", "VolumeStatus", "PrimaryStatus", "SecondaryStatus", "FirstPassComplete",
            "AllowCascading"]
    return table(s, "Session", cols, [[r["lss"], r["session"], r["status"], r["volume"], r["volstatus"], r["primary"],
                                       r["secondary"], r["firstpass"], "Disabled"] for r in rows])


@command("mkgmir", LOGIC, "mkgmir -lss LSS_ID -session session_ID [-cginterval seconds] [-coordinate milliseconds] "
         "[-drain seconds]", "Starts Global Mirror for a session: consistency groups on the secondaries' FlashCopy journals.")
def c_mkgmir(st, s, a):
    return "\n".join(_gmir(st, "mkgmir").mkgmir(a.need("lss"), _sid(a, "mkgmir"), _int(a, "cginterval", 0),
                                                 _int(a, "drain", 30), _int(a, "coordinate", 50)))


@command("pausegmir", LOGIC, "pausegmir -lss LSS_ID -session session_ID", "Pauses Global Mirror (no more consistency groups).")
def c_pausegmir(st, s, a):
    return "\n".join(_gmir(st, "pausegmir").pausegmir(a.need("lss"), _sid(a, "pausegmir")))


@command("resumegmir", LOGIC, "resumegmir -lss LSS_ID -session session_ID", "Resumes a paused Global Mirror.")
def c_resumegmir(st, s, a):
    return "\n".join(_gmir(st, "resumegmir").resumegmir(a.need("lss"), _sid(a, "resumegmir")))


@command("rmgmir", LOGIC, "rmgmir -lss LSS_ID -session session_ID [-quiet]", "Stops Global Mirror for a session.")
def c_rmgmir(st, s, a):
    sid = _sid(a, "rmgmir")
    q = _confirm(a, f"Global Mirror for session {sid}")
    return q.replace("delete Global", "stop Global") if q else "\n".join(_gmir(st, "rmgmir").rmgmir(a.need("lss"), sid))


@command("showgmir", VIEW, "showgmir LSS_ID", "Displays the Global Mirror master of an LSS: its state and consistency groups.")
def c_showgmir(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E showgmir: Give the LSS ID.")
    g = _gmir(st, "showgmir").show(a.pos[0])
    stamp = lambda t: time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(t)) if t else "-"   # noqa: E731
    return props(s, "GlobalMirror", [
        ("ID", f"{st.image_id}/{g['lss']}"), ("Master Count", "1"), ("Master Session ID", "0x" + g["session"]),
        ("Copy State", g["state"]), ("Fatal Reason", g.get("fatal") or "-"),
        ("CG Interval Time (seconds)", str(g["cginterval"])), ("Coord. Time (milliseconds)", str(g["coordinate"])),
        ("Max CG Drain Time (seconds)", str(g["drain"])), ("Current Time", stamp(time.time())),
        ("CG Time", stamp(g["last_cg"])), ("Successful CG Percentage", str(g["percent"])),
        ("Successful CGs", str(g["cgs"])), ("Failed CG Count", str(g["failed"])),
        ("Last Failure Reason", g.get("last_error") or "-"), ("FlashCopy Sequence Number", str(g["seq"])),
        ("Master ID", st.image_id), ("Subordinate Count", "0"), ("Master/Subordinate Assoc", "-")])


# --- users

@command("mkuser", USERS, "mkuser -pw password -group group[,group...] user_name", "Creates a user (who changes the password at first login).")
def c_mkuser(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E mkuser: Give the user name.")
    return "\n".join(st.mkuser(a.pos[0], a.need("pw"), a.need("group")))


@command("chuser", USERS, "chuser [-pw new_password] [-group group[,group...]] [-lock | -unlock] user_name", "Changes a user.")
def c_chuser(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E chuser: Give the user name.")
    return "\n".join(st.chuser(a.pos[0], a.get("pw"), a.get("group"), a.has("lock"), a.has("unlock"), s.user))


@command("rmuser", USERS, "rmuser [-quiet] user_name", "Deletes a user.")
def c_rmuser(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E rmuser: Give the user name.")
    q = _confirm(a, f"User_Name {a.pos[0]}")
    return q if q else "\n".join(st.rmuser(a.pos[0], s.user))


@command("lsuser", USERS | {"monitor"}, "lsuser [-s | -l]", "Lists the users.")
def c_lsuser(st, s, a):
    names = sorted(st.d["users"])
    if a.has("s"):
        return "\n".join(names)
    cols = ["Name", "Group", "State"]
    out = [[n, ",".join(st.d["users"][n]["groups"]), st.d["users"][n]["state"]] for n in names]
    if a.has("l"):
        cols.append("Scope")
        out = [o + ["*"] for o in out]
    return table(s, "User", cols, out)


@command("showuser", USERS | {"monitor"}, "showuser user_name", "Displays a user.")
def c_showuser(st, s, a):
    if len(a.pos) != 1:
        raise Usage("CMUN00011E showuser: Give the user name.")
    u = st.d["users"].get(a.pos[0])
    if not u:
        raise DSError("CMUN00022E", f"showuser: User {a.pos[0]} does not exist.")
    last = u.get("last_login")
    return props(s, "User", [("Name", a.pos[0]), ("Group", ",".join(u["groups"])), ("State", u["state"]),
                             ("FailedLogin", u.get("failed", 0)), ("DaysToExpire", st.d["policy"]["expire_days"]),
                             ("Scope", "*"), ("LastLogin", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last)) if last else "-")])


@command("whoami", ANY, "whoami [-s | -l]", "Displays your user name and groups.")
def c_whoami(st, s, a):
    return table(s, "User", ["Name", "Group", "Scope"], [[s.user, ",".join(s.groups), "*"]])


@command("lsgroup", VIEW, "lsgroup", "Lists the user groups (roles).")
def c_lsgroup(st, s, a):
    return table(s, "Group", ["Group", "Role"], [[g, GROUP_NAMES[g]] for g in GROUPS])


# --- session

@command("setoutput", ANY, "setoutput [-fmt default|delim|xml|stanza] [-delim char] [-hdr on|off] [-bnr on|off] [-v on|off]",
         "Sets the output format of this session.")
def c_setoutput(st, s, a):
    if not a.flags:
        return props(s, "Output", [("Paging", "off"), ("Rows", "-"), ("Format", s.fmt), ("Delim", s.delim),
                                   ("Header", "on" if s.hdr else "off"), ("Verbose", "on" if s.verbose else "off"),
                                   ("Banner", "on" if s.bnr else "off")])
    _apply_output(s, a)
    return ""


def _apply_output(s: Session, a: Args):
    if a.get("fmt"):
        f = str(a.get("fmt")).lower()
        if f not in ("default", "delim", "xml", "stanza"):
            raise Usage(f"CMUN00013E {a.cmd}: -fmt is default, delim, xml or stanza.")
        s.fmt = f
    if a.get("delim"):
        s.delim = str(a.get("delim"))[:1]
    if a.get("hdr") is not None:
        s.hdr = a.onoff("hdr")
    if a.get("bnr") is not None:
        s.bnr = a.onoff("bnr")
    if isinstance(a.get("v"), str):
        s.verbose = a.onoff("v")


@command("setenv", ANY, "setenv [-dev storage_image_ID] [-banner on|off] [-header on|off] [-format format]",
         "Sets environment variables of this session.")
def c_setenv(st, s, a):
    if a.get("dev") and str(a.get("dev")).upper() != st.image_id.upper():
        raise DSError("CMUN00012E", f"setenv: {a.get('dev')} is not this storage image ({st.image_id}).")
    for k, v in (("banner", "bnr"), ("header", "hdr"), ("format", "fmt")):
        if a.has(k):
            a.flags[v] = a.flags[k]
    _apply_output(s, a)
    return "CMUC00043I setenv: Environment variable successfully set."


@command("echo", ANY, "echo text", "Displays text.")
def c_echo(st, s, a):
    return " ".join(a.pos)


@command("help", ANY, "help [-s | -l] [command_name]", "Displays the commands, or a command's syntax.")
def c_help(st, s, a):
    if a.pos:
        c = COMMANDS.get(a.pos[0].lower())
        if not c:
            raise DSError("CMUN00002E", f"help: {a.pos[0]} is not a DSCLI command.")
        return f"{a.pos[0].lower()}\n    {c['desc']}\n\nSyntax:\n    {c['usage']}"
    names = sorted(COMMANDS)
    if a.has("l"):
        return "\n".join(f"{n.ljust(16)} {COMMANDS[n]['desc']}" for n in names)
    cols = 6
    return "\n".join("".join(n.ljust(16) for n in names[i:i + cols]).rstrip() for i in range(0, len(names), cols))


SECRET_FLAGS = ("pw", "remotekey")


def redacted(line: str) -> str:
    """A command line as the event log keeps it: passwords and keys hidden."""
    return re.sub(r"(-(?:%s))\s+(\"[^\"]*\"|'[^']*'|\S+)" % "|".join(SECRET_FLAGS), r"\1 ********", line, flags=re.I)


NO_BANNER = {"help", "setoutput", "setenv", "echo", "ver"}


def run(storage, sess: Session, line: str, confirmed: bool = False):
    """run_async outside an event loop (scripts, tests)."""
    return asyncio.run(run_async(storage, sess, line, confirmed))


async def run_async(storage, sess: Session, line: str, confirmed: bool = False):
    """Run one command line: (text, return code, confirmation question).
    A command may be a coroutine (the copy services wait for the device
    servers); it is awaited here."""
    line = line.strip()
    if not line or line.startswith("#"):
        return "", RC_OK, None
    try:
        a = parse(line)
        if a is None:
            return "", RC_OK, None
        c = COMMANDS.get(a.cmd)
        if not c:
            return (f"CMUN00002E {a.cmd}: Unknown command. Enter help for the list of commands.", RC_SYNTAX, None)
        if not set(sess.groups) & c["perm"]:
            return (f"CMUN00062E {a.cmd}: You are not authorized to run this command (groups: "
                    f"{','.join(sess.groups)}).", RC_AUTH, None)
        if a.get("dev") and a.cmd != "setenv" and str(a.get("dev")).upper() != storage.image_id.upper():
            raise DSError("CMUN00012E", f"{a.cmd}: {a.get('dev')} is not this storage image ({storage.image_id}).")
        saved = (sess.fmt, sess.delim, sess.hdr, sess.bnr)
        if a.cmd not in ("setoutput", "setenv"):
            _apply_output(sess, a)
        if confirmed:
            a.flags["quiet"] = True
        try:
            text = c["fn"](storage, sess, a)
            if inspect.isawaitable(text):
                text = await text
        finally:
            if a.cmd not in ("setoutput", "setenv"):
                sess.fmt, sess.delim, sess.hdr, sess.bnr = saved
        if isinstance(text, str) and text.endswith("[y/n]:") and not confirmed:
            return "", RC_OK, text
        if a.cmd[:2] in ("mk", "ch", "rm", "se") and a.cmd not in ("setoutput", "setenv"):
            storage.event("info", f"DSCLI: {redacted(line)[:200]}", sess.user)
            storage.save()
        if sess.bnr and a.cmd not in NO_BANNER and text and not (a.has("bnr") and not a.onoff("bnr")):
            text = banner(storage) + "\n" + text
        return text, RC_OK, None
    except Usage as e:
        return str(e), RC_SYNTAX, None
    except DSError as e:
        return f"{e.code} {e.text}", RC_APP, None
