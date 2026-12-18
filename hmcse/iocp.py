"""IOCP Mode: the CPC's I/O configuration from IOCP statements.

After the Support Element Operations Guide's Input/Output (I/O)
Configuration task and the IOCP User's Guide (SB10-7037): the CPC's I/O
configuration (partitions, channel paths, control units and devices) is
written as IOCP statements, built into an input/output configuration data
set (IOCDS) in one of four slots (A0-A3), and the IOCDS chosen in the reset
profile defines the I/O of every partition at power-on reset.

Here each partition is its own Hercules process, so an IOCDS becomes the
device statements of each partition's Hercules configuration:

* RESOURCE PARTITION= names the partitions (image profiles of those names),
  with their channel subsystem (CSS) and MIF image ID.
* CHPID PATH= TYPE= PART= defines channel paths and their access and
  candidate lists; a device's channel path is the first path of its control
  unit that the partition can use.
* CNTLUNIT CUNUMBR= PATH= UNIT= defines control units.
* IODEVICE ADDRESS= UNIT= CUNUMBR= PART=/NOTPART= defines devices.

What IOCP does not say (the DASD or tape image file of a device, an OSA's
interface options) comes from the device map, kept on the SE.  A DASD device
that more than one partition can use is served by the shared I/O device
controller (shared_io.py).  Statements and keywords HERC-SE does not use
(SWITCH, PCHID placement, coupling links, HiperSockets) are reported as
informational messages, as the real IOCP's are, without failing the build.
"""

import re

from .media import DASD_TYPES, TAPE_TYPES

SLOTS = ("A0", "A1", "A2", "A3")
MAX_SOURCE = 512 * 1024
NAME_RE = re.compile(r"^[A-Z0-9@#$][A-Z0-9@#$_]{0,7}$")
VERBS = ("ID", "RESOURCE", "CHPID", "CNTLUNIT", "IODEVICE", "FUNCTION", "NODE", "SWITCH")

# IODEVICE UNIT= -> (Hercules device type, class)
UNIT_MAP = {
    "3390": ("3390", "dasd"), "3390B": ("3390", "dasd"), "3390D": ("3390", "dasd"), "3390S": ("3390", "dasd"),
    "3380": ("3380", "dasd"), "3380B": ("3380", "dasd"), "9345": ("9345", "dasd"),
    "3370": ("3370", "dasd"), "9336": ("9336", "dasd"), "0671": ("0671", "dasd"), "9332": ("9332", "dasd"),
    "3270": ("3270", "display"), "3277": ("3270", "display"), "3278": ("3270", "display"), "3279": ("3270", "display"),
    "3270-X": ("3270", "display"), "3287": ("3287", "display"), "3286": ("3287", "display"),
    "3215": ("3215", "console"), "1052": ("1052", "console"), "3215-C": ("3215", "console"),
    "2501": ("3505", "reader"), "3505": ("3505", "reader"), "2540R": ("3505", "reader"),
    "3525": ("3525", "punch"), "2540P": ("3525", "punch"),
    "1403": ("1403", "printer"), "3203": ("3203", "printer"), "3211": ("3211", "printer"), "4245": ("1403", "printer"),
    "SCTC": ("CTCE", "ctc"), "BCTC": ("CTCE", "ctc"), "FCTC": ("CTCE", "ctc"), "CTC": ("CTCE", "ctc"), "3088": ("CTCE", "ctc"),
    "OSA": ("OSA", "osa"),
}
for _t in TAPE_TYPES:
    UNIT_MAP.setdefault(_t, (_t, "tape"))
SKIP_UNITS = {"3390A": "a PAV alias", "3380A": "a PAV alias", "OSAD": "an OSA diagnostic device",
              "OSN": "an OSA for NCP device", "IQD": "a HiperSockets device", "CFP": "a coupling facility device",
              "9032": "a switch", "9033": "a switch", "2032": "a switch", "2042": "a switch", "2062": "a switch",
              "FCP": "an FCP device", "OSM": "an OSA for ensemble management", "OSX": "an OSA for zBX"}
CHPID_TYPES = {"CNC", "CVC", "CBY", "BL", "BY", "FC", "FCV", "FCP", "OSD", "OSE", "OSC", "OSN", "OSX", "OSM",
               "CTC", "FCTC", "IQD", "CFP", "CFS", "CFR", "ICP", "CIB", "CS5", "CL5", "EIO"}
SKIP_CHPIDS = {"FCP", "OSN", "OSX", "OSM", "IQD", "CFP", "CFS", "CFR", "ICP", "CIB", "CS5", "CL5"}


class IocpError(Exception):
    pass


# ------------------------------------------------------------------ parsing

def statements(source: str):
    """(line number, label, verb, operand text) of each statement.  Columns
    72 (continuation) and 73-80 (sequence numbers) are honoured; a free-form
    statement continues while its line ends with a comma."""
    out, cur, start = [], "", 0
    lines = source.replace("\r", "").split("\n")
    for n, raw in enumerate(lines, 1):
        raw = raw.replace("\t", " ").rstrip()
        if not cur and (not raw.strip() or raw.startswith("*")):
            continue
        nxt = lines[n].replace("\t", " ") if n < len(lines) else ""
        # fixed format: a character in column 72 continues the statement on
        # the next line, which starts in column 16
        cont = len(raw) >= 72 and raw[71] != " " and len(raw) <= 80 and nxt.startswith(" " * 15) and nxt.strip()
        text = raw[:71] if cont or (len(raw) > 72 and raw[71] == " ") else raw
        if cur:
            text = text.strip()
        else:
            start = n
        cur += text.rstrip() if not cur else text
        if cont or cur.rstrip().endswith(","):
            continue
        out.append((start, cur))
        cur = ""
    if cur:
        out.append((start, cur))
    result = []
    for n, text in out:
        label = ""
        if not text[:1].isspace():
            label, _, text = text.partition(" ")
        parts = text.strip().split(None, 1)
        if not parts:
            continue
        verb = parts[0].upper()
        operands = _strip_comment(parts[1]) if len(parts) > 1 else ""
        result.append((n, label.upper(), verb, operands))
    return result


def _strip_comment(text: str) -> str:
    """Operands end at the first blank outside quotes; the rest is a comment."""
    q = False
    for i, ch in enumerate(text):
        if ch == "'":
            q = not q
        elif ch == " " and not q:
            return text[:i]
    return text


def _split(text: str, sep=","):
    """Split at top-level separators (outside parentheses and quotes)."""
    out, depth, q, cur = [], 0, False, ""
    for ch in text:
        if ch == "'":
            q = not q
        if not q:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    raise IocpError("a right parenthesis has no left parenthesis")
            elif ch == sep and depth == 0:
                out.append(cur)
                cur = ""
                continue
        cur += ch
    if depth or q:
        raise IocpError("parentheses or quotes are not balanced")
    out.append(cur)
    return out


def value(text: str):
    """A keyword value: a string, or a list of values for (a,b,...)."""
    text = text.strip()
    if text.startswith("(") and text.endswith(")") and _closes_at_end(text):
        inner = text[1:-1]
        return [value(x) for x in _split(inner)] if inner.strip() else []
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1]
    return text.upper()


def _closes_at_end(text: str) -> bool:
    depth = 0
    for i, ch in enumerate(text):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0:
            return i == len(text) - 1
    return False


def operands(text: str) -> tuple[dict, set]:
    """Keyword=value operands and positional flags (SHARED, REC)."""
    kw, flags = {}, set()
    if not text.strip():
        return kw, flags
    for op in _split(text):
        op = op.strip()
        if not op:
            continue
        key, eq, val = op.partition("=")
        key = key.strip().upper()
        if not eq:
            flags.add(key)
            continue
        if key in kw:
            raise IocpError(f"the keyword {key} is given twice")
        kw[key] = value(val)
    return kw, flags


def _css_form(v):
    """('CSS', [ids]) for CSS(0) or CSS(0,1), else None."""
    if isinstance(v, str):
        m = re.match(r"^CSS\(([\d,\s]+)\)$", v)
        if m:
            return [int(x) for x in m.group(1).split(",") if x.strip()]
    return None


def _flat(v) -> list:
    if isinstance(v, list):
        return [y for x in v for y in _flat(x)]
    return [v]


def _hex(text, digits, what):
    t = str(text).upper()
    if not re.match(r"^[0-9A-F]{1,%d}$" % digits, t):
        raise IocpError(f"{what} {text} is not {digits} hexadecimal digits")
    return t.zfill(digits)


def _css_groups(v, default_css=(0,)):
    """Values that may be given per CSS, as [(css ids, rest)]:
    ((CSS(0),a,b),(CSS(1),c)) or (CSS(0),a,b) or (a,b) or a."""
    if isinstance(v, list) and v and isinstance(v[0], list) and _css_form(v[0][0] if v[0] else None) is not None:
        return [(_css_form(g[0]), g[1:]) for g in v]
    if isinstance(v, list) and v and _css_form(v[0]) is not None:
        return [(_css_form(v[0]), v[1:])]
    return [(list(default_css), v if isinstance(v, list) else [v])]


# ------------------------------------------------------------------ building

def build(source: str, images=()) -> dict:
    """Build an IOCDS from IOCP statements: {ok, messages, config}.  A
    message is {line, severity (I/W/E), text}; the build fails with any E."""
    msgs = []

    def msg(line, sev, text):
        msgs.append({"line": line, "severity": sev, "text": text})

    if len(source) > MAX_SOURCE:
        return {"ok": False, "messages": [{"line": 0, "severity": "E", "text": "The source file is larger than 512 KB"}], "config": None}
    cfg = {"id": {}, "partitions": {}, "chpids": {}, "cus": {}, "devices": []}
    try:
        stmts = statements(source)
    except IocpError as e:
        return {"ok": False, "messages": [{"line": 0, "severity": "E", "text": str(e)}], "config": None}
    seen_resource = False
    for line, label, verb, text in stmts:
        if verb not in VERBS:
            msg(line, "E", f"{verb} is not an IOCP statement")
            continue
        try:
            kw, flags = operands(text)
        except IocpError as e:
            msg(line, "E", f"{verb}: {e}")
            continue
        try:
            if verb == "ID":
                for k in ("MSG1", "MSG2"):
                    if k in kw:
                        cfg["id"][k.lower()] = str(kw[k])[:64]
                if "SYSTEM" in kw:
                    cfg["id"]["system"] = ",".join(_flat(kw["SYSTEM"]))
                for k in set(kw) - {"MSG1", "MSG2", "SYSTEM", "TOK", "LSYSTEM", "DYN"}:
                    msg(line, "I", f"ID: the keyword {k} is not used here")
            elif verb == "RESOURCE":
                if seen_resource:
                    raise IocpError("only one RESOURCE statement is allowed")
                seen_resource = True
                _resource(kw, cfg, line, msg)
            elif verb == "CHPID":
                _chpid(kw, flags, cfg, line, msg)
            elif verb == "CNTLUNIT":
                _cntlunit(kw, cfg, line, msg)
            elif verb == "IODEVICE":
                _iodevice(kw, cfg, line, msg)
            else:
                msg(line, "I", f"{verb} statements are not used here; ignored")
        except IocpError as e:
            msg(line, "E", f"{verb}: {e}")
    if not seen_resource:
        msg(0, "E", "There is no RESOURCE statement naming the partitions")
    for name in sorted(cfg["partitions"]):
        if images and name not in images:
            msg(0, "W", f"Partition {name} has no image profile; create one before activating it")
    _assign(cfg, msg)
    ok = not any(m["severity"] == "E" for m in msgs)
    return {"ok": ok, "messages": msgs, "config": cfg if ok else None}


def _resource(kw, cfg, line, msg):
    if "PARTITION" not in kw and "PART" not in kw:
        raise IocpError("PARTITION= is required")
    groups = _css_groups(kw.get("PARTITION", kw.get("PART")))
    for css_ids, parts in groups:
        if len(css_ids) != 1:
            raise IocpError("each partition group names one channel subsystem")
        for p in parts:
            p = p if isinstance(p, list) else [p]
            name = str(p[0]).upper()
            if name == "*":
                continue            # a reserved partition
            if not NAME_RE.match(name):
                raise IocpError(f"{name} is not a partition name")
            if name in cfg["partitions"]:
                raise IocpError(f"partition {name} is named twice")
            mif = str(p[1]).upper() if len(p) > 1 else ""
            if mif and not re.match(r"^[0-9A-F]{1,2}$", mif):
                raise IocpError(f"{mif} is not a MIF image ID")
            cfg["partitions"][name] = {"css": css_ids[0], "mif": mif}
    for k in set(kw) - {"PARTITION", "PART", "MAXDEV"}:
        msg(line, "I", f"RESOURCE: the keyword {k} is not used here")


def _parts_of_css(cfg, css):
    return sorted(n for n, p in cfg["partitions"].items() if p["css"] == css)


def _chpid(kw, flags, cfg, line, msg):
    if "PATH" not in kw:
        raise IocpError("PATH= is required")
    ctype = str(kw.get("TYPE", "")).upper()
    if not ctype:
        raise IocpError("TYPE= is required")
    if ctype not in CHPID_TYPES:
        msg(line, "W", f"CHPID: the channel path type {ctype} is not known; its devices are defined as given")
    for css_ids, rest in _css_groups(kw["PATH"]):
        if len(rest) != 1:
            raise IocpError("PATH= gives one channel path")
        chpid = _hex(rest[0], 2, "Channel path")
        for css in css_ids:
            if css not in {p["css"] for p in cfg["partitions"].values()}:
                raise IocpError(f"channel subsystem {css} has no partitions")
            key = f"{css}.{chpid}"
            if key in cfg["chpids"]:
                raise IocpError(f"channel path {key} is defined twice")
            access, cand = _part_lists(kw, cfg, css)
            unknown = [p for p in access + cand if p not in cfg["partitions"]]
            if unknown:
                raise IocpError(f"partition {unknown[0]} is not named in RESOURCE")
            if not access:
                access = _parts_of_css(cfg, css) if ("SHARED" in flags or "SPANNED" in flags or "PART" not in kw and "PARTITION" not in kw) else []
            cfg["chpids"][key] = {"css": css, "chpid": chpid, "type": ctype, "shared": "SHARED" in flags or len(access) > 1,
                                  "access": access, "candidate": sorted(set(access) | set(cand)),
                                  "pchid": str(kw.get("PCHID", "")), "line": line}
    if ctype in SKIP_CHPIDS:
        msg(line, "I", f"CHPID {kw['PATH'] if isinstance(kw['PATH'], str) else ','.join(_flat(kw['PATH']))}: "
                       f"type {ctype} channel paths are not emulated; their devices are not defined")
    for k in set(kw) - {"PATH", "TYPE", "PART", "PARTITION", "NOTPART", "PCHID", "CHPARM", "SWITCH", "AID", "PORT", "CSYSTEM", "CPATH"}:
        msg(line, "I", f"CHPID: the keyword {k} is not used here")
    if "SWITCH" in kw:
        msg(line, "I", "CHPID: SWITCH= is not used here (devices are reached directly)")


def _part_lists(kw, cfg, css):
    """(access list, candidate list) of PART=/PARTITION=, for one CSS."""
    v = kw.get("PART", kw.get("PARTITION"))
    if v is None:
        return [], []
    groups = _css_groups(v, (css,))
    for ids, rest in groups:
        if css in ids:
            v = rest
            break
    else:
        return [], []
    # ((acc...),(cand...)) or ((acc...),(=)) or (acc...) or acc
    if v and isinstance(v[0], list):
        access = [str(x).upper() for x in v[0]]
        cand = [str(x).upper() for x in (v[1] if len(v) > 1 else [])]
        if cand == ["="]:
            cand = list(access)
        if access == ["0"]:
            access = []
        return access, [c for c in cand if c != "0"]
    return [str(x).upper() for x in _flat(v)], []


def _cntlunit(kw, cfg, line, msg):
    for k in ("CUNUMBR", "PATH", "UNIT"):
        if k not in kw:
            raise IocpError(f"{k}= is required")
    cu = _hex(kw["CUNUMBR"], 4, "Control unit number")
    if cu in cfg["cus"]:
        raise IocpError(f"control unit {cu} is defined twice")
    paths = []
    for css_ids, rest in _css_groups(kw["PATH"]):
        for css in css_ids:
            for c in _flat(rest):
                key = f"{css}.{_hex(c, 2, 'Channel path')}"
                if key not in cfg["chpids"]:
                    raise IocpError(f"channel path {key} is not defined by a CHPID statement")
                paths.append(key)
    cuadd = None
    if "CUADD" in kw:
        cuadd = _hex(kw["CUADD"], 2, "Control unit address")
    cfg["cus"][cu] = {"unit": str(kw["UNIT"]).upper(), "paths": paths, "line": line, "cuadd": cuadd}
    for k in set(kw) - {"CUNUMBR", "PATH", "UNIT", "UNITADD", "CUADD", "LINK", "SHARED", "PROTOCL", "DESC"}:
        msg(line, "I", f"CNTLUNIT: the keyword {k} is not used here")


def _iodevice(kw, cfg, line, msg):
    for k in ("ADDRESS", "UNIT", "CUNUMBR"):
        if k not in kw:
            raise IocpError(f"{k}= is required")
    addr = kw["ADDRESS"]
    addr = addr if isinstance(addr, list) else [addr]
    first = int(_hex(addr[0], 4, "Device number"), 16)
    try:
        count = int(addr[1]) if len(addr) > 1 else 1
    except ValueError:
        raise IocpError(f"{addr[1]} is not a number of devices")
    if not 1 <= count <= 256 or first + count > 0x10000:
        raise IocpError("ADDRESS= gives 1-256 devices within 0000-FFFF")
    unit = str(kw["UNIT"]).upper()
    cus = [_hex(c, 4, "Control unit number") for c in _flat(kw["CUNUMBR"])]
    for c in cus:
        if c not in cfg["cus"]:
            raise IocpError(f"control unit {c} is not defined by a CNTLUNIT statement")
    part = kw.get("PART", kw.get("PARTITION"))
    notpart = kw.get("NOTPART")
    if part is not None and notpart is not None:
        raise IocpError("give PARTITION= or NOTPART=, not both")
    def names(v):
        out = [str(x).upper() for x in _flat(v) if _css_form(x) is None]
        for p in out:
            if p not in cfg["partitions"]:
                raise IocpError(f"partition {p} is not named in RESOURCE")
        return out
    only = names(part) if part is not None else None
    never = names(notpart) if notpart is not None else []
    if unit in SKIP_UNITS:
        msg(line, "I", f"IODEVICE {addr[0]}: {unit} is {SKIP_UNITS[unit]}; not defined here")
        return
    if unit not in UNIT_MAP:
        msg(line, "W", f"IODEVICE {addr[0]}: the device type {unit} is not emulated; the devices are not defined")
        return
    unitadd = None
    if "UNITADD" in kw:
        unitadd = int(_hex(kw["UNITADD"], 2, "Unit address"), 16)
        if unitadd + count > 0x100:
            raise IocpError("UNITADD= and the number of devices go past unit address FF")
    for i in range(count):
        cfg["devices"].append({"devnum": f"{first + i:04X}", "unit": unit, "cus": cus,
                               "unitadd": f"{unitadd + i:02X}" if unitadd is not None else f"{(first + i) & 0xFF:02X}",
                               "only": only, "never": never, "model": str(kw.get("MODEL", "")), "line": line})
    for k in set(kw) - {"ADDRESS", "UNIT", "CUNUMBR", "PART", "PARTITION", "NOTPART", "MODEL", "UNITADD", "STADET",
                        "TIMEOUT", "PATH", "SCHSET", "PREFERRED", "FEATURE", "DESC"}:
        msg(line, "I", f"IODEVICE: the keyword {k} is not used here")


def _assign(cfg, msg):
    """Give each device its partitions and, per partition, its channel path."""
    taken = {}
    for d in cfg["devices"]:
        d["partitions"] = {}
        for cu in d["cus"]:
            for key in cfg["cus"][cu]["paths"]:
                ch = cfg["chpids"][key]
                if ch["type"] in SKIP_CHPIDS:
                    continue
                for p in ch["candidate"]:
                    if d["only"] is not None and p not in d["only"]:
                        continue
                    if p in d["never"]:
                        continue
                    d["partitions"].setdefault(p, ch["chpid"])
        d["chpid_type"] = next((cfg["chpids"][k]["type"] for cu in d["cus"] for k in cfg["cus"][cu]["paths"]), "")
        for p in d["partitions"]:
            k = (p, d["devnum"])
            if k in taken:
                msg(d["line"], "E", f"IODEVICE {d['devnum']}: partition {p} already has device {d['devnum']} (line {taken[k]})")
            taken[k] = d["line"]
        if not d["partitions"]:
            msg(d["line"], "W", f"IODEVICE {d['devnum']}: no partition can use the device")


# ------------------------------------------------------------- partitions

def herc_class(d) -> str:
    return UNIT_MAP.get(d["unit"], ("", ""))[1]


def partition_devices(cfg: dict, name: str, devmap: dict, storage=None, tape=None) -> tuple[list, list]:
    """A partition's devices: ([{devnum, type, chpid, statement, shared}],
    [problems]).  A DASD device more than one partition can use is shared
    (its statement comes from the shared I/O controller), unless it is a
    volume of a storage system: storage(device, Hercules type) gives
    (statement, problem) for a DASD device on a storage control unit (2107),
    or None for any other device.  A device map file ds8k:NAME/LLVV is a
    storage system volume too (the SE resolves it)."""
    out, problems = [], []
    devs = sorted((d for d in cfg["devices"] if name in d["partitions"]), key=lambda d: d["devnum"])
    i = 0
    while i < len(devs):
        d = devs[i]
        htype, cls = UNIT_MAP[d["unit"]]
        chpid = d["partitions"][name]
        m = devmap.get(d["devnum"], {})
        f, opts = m.get("file", ""), m.get("options", "")
        if cls == "osa":
            # QETH (OSD) devices in groups of three, LCS (OSE) in pairs
            lcs = d.get("chpid_type") == "OSE"
            n = 2 if lcs else 3
            group = devs[i:i + n]
            if len(group) < n or any(int(g["devnum"], 16) != int(d["devnum"], 16) + j or g["unit"] != "OSA"
                                     for j, g in enumerate(group)):
                problems.append(f"OSA device {d['devnum']}: an {'LCS' if lcs else 'OSA-Express'} interface needs {n} consecutive devices")
                i += 1
                continue
            stmt = (f"{d['devnum']}.{n} LCS {opts}".rstrip() if lcs
                    else f"{d['devnum']}.3 QETH chpid {chpid} {opts}".rstrip())
            for j, g in enumerate(group):
                out.append({"devnum": g["devnum"], "type": "LCS" if lcs else "QETH", "chpid": chpid,
                            "statement": stmt if j == 0 else None, "shared": False})
            i += n
            continue
        if cls == "dasd" and storage is not None and not f:
            r = storage(d, htype)
            if r is not None:
                stmt, problem = r
                if problem:
                    problems.append(problem)
                if stmt:
                    out.append({"devnum": d["devnum"], "type": htype, "chpid": chpid, "statement": stmt,
                                "shared": False, "storage": True})
                i += 1
                continue
        if cls == "tape" and tape is not None and not f:
            r = tape(d, htype)          # a virtual drive of a tape library (3490 control unit)
            if r is not None:
                stmt, problem = r
                if problem:
                    problems.append(problem)
                if stmt:
                    out.append({"devnum": d["devnum"], "type": htype, "chpid": chpid, "statement": stmt,
                                "shared": False, "tape_library": True})
                i += 1
                continue
        shared = cls == "dasd" and len(d["partitions"]) > 1 and not f.startswith("ds8k:")
        if cls == "dasd" and not f:
            problems.append(f"Device {d['devnum']} ({d['unit']}) has no image file in the device map; not defined")
            i += 1
            continue
        if cls == "ctc" and not opts:
            # paired with a CTC device of another partition (ctc_partners);
            # the SE writes the statement, with the ports of the pair
            out.append({"devnum": d["devnum"], "type": "CTCE", "chpid": chpid, "statement": None,
                        "shared": False, "ctc": True})
            i += 1
            continue
        if cls == "tape":
            arg = f or "*"
        elif cls in ("reader", "punch", "printer"):
            arg = f or ("*" if cls == "reader" else f"{d['devnum']}.{'txt' if cls == 'printer' else 'pch'}")
        else:
            arg = f
        stmt = None if shared else " ".join(x for x in (d["devnum"], htype, arg, opts) if x)
        out.append({"devnum": d["devnum"], "type": htype, "chpid": chpid, "statement": stmt, "shared": shared})
        i += 1
    return out, problems


def ctc_partners(cfg: dict, name: str, mif_of, devmap: dict | None = None) -> tuple[dict, list]:
    """The CTC connections of a partition's CTC devices, as a FICON (or
    ESCON) CTC through a switch pairs them: the control unit's CUADD is the
    MIF image ID of the partition at the other end (two digits: its CSS,
    then its MIF image ID, for a partition of another CSS), and the device
    there has the same unit address on a control unit whose CUADD names this
    partition.  mif_of(partition) gives a partition's MIF image ID when
    RESOURCE does not.  Returns ({devnum: {partner, partner_devnum, ficon}},
    [problems]); a device the device map gives options keeps them instead."""
    devmap = devmap or {}

    def mif(p):
        m = cfg["partitions"][p].get("mif")
        return int(m, 16) if m else mif_of(p)

    def target(p, cuadd):
        """The partition a control unit of partition p addresses."""
        v = int(cuadd, 16)
        css = cfg["partitions"][p]["css"] if v <= 0xF else v >> 4
        return next((q for q in sorted(cfg["partitions"])
                     if cfg["partitions"][q]["css"] == css and mif(q) == v & 0xF), None)

    def cu_of(d):
        return cfg["cus"][d["cus"][0]]

    def ua(d):
        return d.get("unitadd") or d["devnum"][-2:]

    out, problems = {}, []
    for d in sorted(cfg["devices"], key=lambda d: d["devnum"]):
        if name not in d["partitions"] or herc_class(d) != "ctc" or devmap.get(d["devnum"], {}).get("options"):
            continue
        cuadd = cu_of(d).get("cuadd")
        if cuadd is None:
            problems.append(f"CTC device {d['devnum']}: its control unit {d['cus'][0]} has no CUADD= naming the "
                            "partition at the other end; not defined")
            continue
        q = target(name, cuadd)
        if q is None or q == name:
            problems.append(f"CTC device {d['devnum']}: CUADD={cuadd} of control unit {d['cus'][0]} "
                            + ("is this partition's own MIF image ID" if q == name else "names no partition of the IOCDS")
                            + "; not defined")
            continue
        partner = [e for e in cfg["devices"] if q in e["partitions"] and herc_class(e) == "ctc"
                   and ua(e) == ua(d) and cu_of(e).get("cuadd") is not None
                   and target(q, cu_of(e)["cuadd"]) == name]
        if not partner:
            problems.append(f"CTC device {d['devnum']}: partition {q} has no CTC device at unit address {ua(d)} "
                            f"on a control unit whose CUADD names {name}; not defined")
            continue
        e = partner[0]
        if devmap.get(e["devnum"], {}).get("options"):
            problems.append(f"CTC device {d['devnum']}: its partner {q} {e['devnum']} is given options in the device map; "
                            "not defined")
            continue
        ficon = "FCTC" in (d["unit"], cu_of(d)["unit"]) or d.get("chpid_type") in ("FC", "FCTC")
        out[d["devnum"]] = {"partner": q, "partner_devnum": e["devnum"], "ficon": ficon}
    return out, problems


def shared_io(cfg: dict, devmap: dict, port: int) -> dict | None:
    """The shared I/O of an IOCDS: its DASD that more than one partition can
    use, with their candidate lists."""
    devs = []
    for d in sorted(cfg["devices"], key=lambda d: d["devnum"]):
        if herc_class(d) != "dasd" or len(d["partitions"]) < 2:
            continue
        m = devmap.get(d["devnum"], {})
        if not m.get("file"):
            continue
        devs.append({"statement": " ".join(x for x in (d["devnum"], UNIT_MAP[d["unit"]][0], m["file"], m.get("options", "")) if x),
                     "partitions": sorted(d["partitions"])})
    return {"port": port, "devices": devs} if devs else None


def summary(cfg: dict) -> dict:
    """What the IOCDS defines, for the View menu."""
    return {
        "id": cfg["id"],
        "partitions": [{"name": n, "css": p["css"], "mif": p["mif"],
                        "devices": sum(1 for d in cfg["devices"] if n in d["partitions"])}
                       for n, p in sorted(cfg["partitions"].items(), key=lambda kv: (kv[1]["css"], kv[1]["mif"], kv[0]))],
        "chpids": [{"id": k, "type": c["type"], "shared": c["shared"], "access": c["access"], "candidate": c["candidate"],
                    "pchid": c["pchid"]} for k, c in sorted(cfg["chpids"].items())],
        "cus": [{"cu": k, "unit": c["unit"], "paths": c["paths"]} for k, c in sorted(cfg["cus"].items())],
        "devices": [{"devnum": d["devnum"], "unit": d["unit"], "class": herc_class(d), "cus": d["cus"],
                     "partitions": sorted(d["partitions"]), "chpid_type": d.get("chpid_type", "")}
                    for d in sorted(cfg["devices"], key=lambda d: d["devnum"])],
    }


# ------------------------------------------------------------ the SE task

def _now():
    import time
    return time.time()


class IOConfig:
    """The Input/Output (I/O) Configuration task: IOCDS slots A0-A3, their
    IOCP source files, and the device map."""

    def __init__(self, se):
        self.se = se

    @property
    def slots(self) -> dict:
        store = self.se.config.data.setdefault("iocds", {})
        for s in SLOTS:
            store.setdefault(s, {})
        return store

    @property
    def devmap(self) -> dict:
        return self.se.config.data.setdefault("iocp_devmap", {})

    def active(self) -> dict | None:
        """The built configuration of the IOCDS of the last power-on reset,
        or None when the image profiles define the I/O."""
        return self.se.cpc.get("iocp_config") if self.se.cpc.get("iocds_active") else None

    def slot_row(self, s: str) -> dict:
        d = self.slots[s]
        cfg = d.get("config")
        msg1 = (cfg or {}).get("id", {}).get("msg1", "") if cfg else ""
        return {"slot": s, "name": (msg1.split() or [f"IOCDS{s}"])[0][:8] if cfg else "",
                "description": (cfg or {}).get("id", {}).get("msg2", "") or " ".join(msg1.split()[1:]) if cfg else "",
                "type": "Partition" if cfg else "", "status": "Valid" if cfg else "Blank",
                "partitions": sorted(cfg["partitions"]) if cfg else [],
                "built": d.get("built_at"), "source": bool(d.get("source")), "source_at": d.get("source_at"),
                "source_newer": bool(cfg and d.get("source_at") and d.get("built_at") and d["source_at"] > d["built_at"]),
                "write_protected": bool(d.get("write_protected")), "active": self.se.cpc.get("iocds_active") == s}

    def routes(self, r):
        from aiohttp import web

        def bad(status, text):
            return web.json_response({"error": text}, status=status)

        def check(request, task="io_config"):
            user, _ = self.se.console.require(request, task)
            if request.match_info["cpc"] != self.se.cpc.get("name"):
                raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
            s = request.match_info.get("slot", "A0").upper()
            if s not in SLOTS:
                raise web.HTTPNotFound(text='{"error":"There is no such IOCDS (A0-A3)"}', content_type="application/json")
            return user, s

        async def listing(request):
            check(request)
            return web.json_response({"slots": [self.slot_row(s) for s in SLOTS], "active": self.se.cpc.get("iocds_active"),
                                      "images": sorted(self.se.config.data.get("images", {}))})

        async def get_slot(request):
            _, s = check(request)
            d = self.slots[s]
            return web.json_response(dict(self.slot_row(s), text=d.get("source", ""), messages=d.get("messages", []),
                                          summary=summary(d["config"]) if d.get("config") else None))

        async def put_source(request):
            user, s = check(request)
            body = await request.json()
            text = str(body.get("source", ""))
            if len(text) > MAX_SOURCE:
                return bad(400, "The source file is larger than 512 KB")
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
                return bad(400, "The source file has control characters")
            self.slots[s]["source"] = text
            self.slots[s]["source_at"] = _now()
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: source file of IOCDS {s} {'imported' if body.get('imported') else 'saved'}")
            return web.json_response(self.slot_row(s))

        async def delete_source(request):
            user, s = check(request)
            self.slots[s].pop("source", None)
            self.slots[s].pop("source_at", None)
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: source file of IOCDS {s} deleted")
            return web.json_response(self.slot_row(s))

        async def do_build(request):
            """Build Data Set: build the IOCDS from the slot's source file
            and write it to the slot."""
            user, s = check(request)
            d = self.slots[s]
            if not d.get("source"):
                return bad(409, f"IOCDS {s} has no source file. Open or import one first.")
            res = build(d["source"], self.se.config.data.get("images", {}))
            if res["ok"] and d.get("write_protected"):
                return web.json_response({"ok": False, "written": False, "messages": res["messages"] + [
                    {"line": 0, "severity": "E", "text": f"IOCDS {s} is write-protected; it was not written. Disable write protection first."}]})
            d["messages"] = res["messages"]
            if res["ok"]:
                d["config"] = res["config"]
                d["built_at"] = _now()
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: build of IOCDS {s} " + ("written" if res["ok"] else "failed"))
            return web.json_response({"ok": res["ok"], "written": res["ok"], "messages": res["messages"], "row": self.slot_row(s)})

        async def check_source(request):
            """Build the source given without writing it (the editor's Check)."""
            check(request)
            body = await request.json()
            res = build(str(body.get("source", "")), self.se.config.data.get("images", {}))
            return web.json_response({"ok": res["ok"], "messages": res["messages"],
                                      "summary": summary(res["config"]) if res["config"] else None})

        async def protect(request):
            user, s = check(request)
            on = bool((await request.json()).get("on"))
            self.slots[s]["write_protected"] = on
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: write protection of IOCDS {s} {'enabled' if on else 'disabled'}")
            return web.json_response(self.slot_row(s))

        async def copy(request):
            """Copy Configuration: the source and data set of one slot to another."""
            import copy as _copy
            user, s = check(request)
            to = str((await request.json()).get("to", "")).upper()
            if to not in SLOTS or to == s:
                return bad(400, "Choose another IOCDS to copy to")
            if self.slots[to].get("write_protected"):
                return bad(409, f"IOCDS {to} is write-protected")
            if self.se.cpc.get("iocds_active") == to:
                return bad(409, f"IOCDS {to} is the active IOCDS")
            self.slots[to] = _copy.deepcopy({k: v for k, v in self.slots[s].items() if k != "write_protected"})
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: IOCDS {s} copied to {to}")
            return web.json_response(self.slot_row(to))

        async def erase(request):
            user, s = check(request)
            if self.slots[s].get("write_protected"):
                return bad(409, f"IOCDS {s} is write-protected")
            if self.se.cpc.get("iocds_active") == s:
                return bad(409, f"IOCDS {s} is the active IOCDS")
            for k in ("config", "built_at", "messages"):
                self.slots[s].pop(k, None)
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: data set of IOCDS {s} erased")
            return web.json_response(self.slot_row(s))

        async def get_map(request):
            check(request)
            return web.json_response({"map": self.devmap})

        async def put_map(request):
            user, _ = check(request)
            body = await request.json()
            entries = body.get("map")
            if not isinstance(entries, dict):
                return bad(400, "The device map is a set of devices")
            out = {}
            for devnum, e in entries.items():
                try:
                    dn = _hex(devnum, 4, "Device number")
                except IocpError as err:
                    return bad(400, str(err))
                f = str((e or {}).get("file", "")).strip()
                o = " ".join(str((e or {}).get("options", "")).split())
                if f and not f.startswith("/"):
                    return bad(400, f"Device {dn}: give the file's full path")
                if re.search(r"[\x00-\x1f\x7f#]", f + o) or " " in f:
                    return bad(400, f"Device {dn}: the file or options have characters that are not allowed")
                if f or o:
                    out[dn] = {"file": f, "options": o}
            self.se.config.data["iocp_devmap"] = out
            self.se.config.save()
            self.se.console.log_event(user, f"I/O configuration: device map saved ({len(out)} devices)")
            return web.json_response({"map": out})

        async def make_images(request):
            """Image Profile Configuration: image profiles for the IOCDS's
            partitions that have none, copied from an existing profile."""
            import copy as _copy
            user, s = check(request, "customize_profiles")
            cfg = self.slots[s].get("config")
            if not cfg:
                return bad(409, f"IOCDS {s} has no data set")
            body = await request.json()
            images = self.se.config.data.setdefault("images", {})
            src = str(body.get("copy_from") or "")
            if src and src not in images:
                return bad(404, f"There is no image profile {src}")
            made = []
            used = {str(p.get("lparnum", "")).upper() for p in images.values()}
            for name, p in sorted(cfg["partitions"].items()):
                if name in images:
                    continue
                if name in self.se.reset.profiles():
                    return bad(409, f"{name} is the name of a reset profile")
                prof = _copy.deepcopy(images[src]) if src else {"description": "", "numcpu": 1, "mainsize": 1024,
                                                                 "archmode": "z/Arch", "devices": [], "load": {}}
                num = (p["mif"] or "1").zfill(2)
                n = int(num, 16)
                while num in used:
                    n += 1
                    num = f"{n:02X}"
                used.add(num)
                prof.update({"lparnum": num, "description": str(body.get("description") or prof.get("description", ""))[:64]})
                images[name] = prof
                self.se._make_image(name)
                made.append(name)
            self.se.config.save()
            if made:
                self.se.console.log_event(user, f"Image profiles created for IOCDS {s}: {', '.join(made)}")
                await self.se._emit({"type": "inventory"})
            return web.json_response({"created": made})

        P = "/api/cpcs/{cpc}/iocds"
        r.add_get(P, listing)
        r.add_get(P + "/{slot}", get_slot)
        r.add_put(P + "/{slot}/source", put_source)
        r.add_delete(P + "/{slot}/source", delete_source)
        r.add_post(P + "/{slot}/build", do_build)
        r.add_post(P + "/{slot}/check", check_source)
        r.add_post(P + "/{slot}/protect", protect)
        r.add_post(P + "/{slot}/copy", copy)
        r.add_post(P + "/{slot}/erase", erase)
        r.add_post(P + "/{slot}/images", make_images)
        r.add_get("/api/cpcs/{cpc}/iocp-devmap", get_map)
        r.add_put("/api/cpcs/{cpc}/iocp-devmap", put_map)
