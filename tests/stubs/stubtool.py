#!/usr/bin/env python3
"""Stand-ins for the Hercules utilities, for tests on a machine without
Hercules (CI): hetinit, dasdinit and dasdinit64 make a small file where the
real ones make a volume, dasdcopy and dasdcopy64 copy the file, hetmap and
hercules answer with a version. The links in this folder name the tool.

Only the tests' fast tier uses them: what a guest program reads from a volume
needs the real utilities (the hercules tier)."""
import os
import shutil
import sys

tool = os.path.basename(sys.argv[0])
args = [a for a in sys.argv[1:] if not a.startswith("-")]
VERSION = "Hercules utility %s - stand-in for tests - version 0.0.0-stub" % tool

if tool in ("hercules", "hetmap") or not args:
    print("HHC02499I " + VERSION)
    sys.exit(0)
if tool == "hetinit":
    path, volser = args[0], (args[1] if len(args) > 1 else "SCRTCH")
    with open(path, "wb") as f:
        f.write(b"STUB-HET " + volser.encode() + b"\n")
elif tool in ("dasdinit", "dasdinit64"):
    path = args[0]
    with open(path, "wb") as f:
        f.write(b"STUB-DASD " + " ".join(args[1:]).encode() + b"\n")
elif tool in ("dasdcopy", "dasdcopy64"):
    shutil.copyfile(args[-2], args[-1])     # after -cyls N or -blks N
else:
    sys.exit(f"stubtool: unknown tool {tool}")
print(f"HHC02499I {VERSION}: {' '.join(sys.argv[1:])}")
