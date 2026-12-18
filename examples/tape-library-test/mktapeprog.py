#!/usr/bin/env python3
"""A check that a tape library volume written by a partition of one CPC is
read by a partition of another: a tiny standalone ESA/390 program, loaded
from a .ins file with the Load task, that does tape I/O on one drive.

  write  Rewind, Write (an 80-byte block), Write Tapemark, Rewind, then
         Rewind and Read the block back and compare it
  read   Rewind, Read (the first block, 80 bytes) and compare it with what
         the write program writes

It ends in a disabled wait, shown in the image's hardware messages: PSW
address 600D is success; 0BA1 no subchannel for the device, 0BA2 MSCH
failed, 0BA3 SSCH failed, 0BA4 an I/O ended with an error (also: no tape
mounted), 0BA5 the data differs (for read: the tape
was not written by the write program, for example its VOL1 label).

WRITE OVERWRITES THE BEGINNING OF THE TAPE, ITS LABELS INCLUDED: use a
scratch volume.

    python3 mktapeprog.py OUTDIR write|read [DEVNUM [TEXT]]   (DEVNUM: default 0580)

TEXT (up to 80 characters) is what write writes and read expects. The files
are named write.ins / read.ins, or write-TAG.ins / read-TAG.ins with a TAG
given as  write:TAG / read:TAG.

Activate an image with architecture mode ESA/390 that has the drive, mount a
library volume on it (Tape Libraries, Mount Media), Load OUTDIR/write.ins,
unload the drive; on the other CPC mount the same volume and Load
OUTDIR/read.ins.

e2e.py next to this file runs the whole check on one machine: a library
with its physical library and two SEs.
"""
import os
import sys

out, mode = sys.argv[1], sys.argv[2]
mode, _, tag = mode.partition(":")
devnum = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x0580
mem = bytearray(0x1000)


def put(addr, b):
    mem[addr:addr + len(b)] = b


def h(x, n):
    return x.to_bytes(n, "big")


MARK = (sys.argv[4].encode()[:80] if len(sys.argv) > 4 else
        b"HERC-SE tape library volume: written by one CPC, read by another").ljust(80, b".")
SCHIB, ORB, IRB, CCWS, DATA, BUF = 0x800, 0x880, 0x900, 0xA00, 0xB28, 0xC00
SSID, DEVN, LIMIT, OKPSW = 0xB80, 0xB84, 0xB88, 0xB90
FAILPSW = {1: 0xBA0, 2: 0xBA8, 3: 0xBB0, 4: 0xBB8, 5: 0xBC0}

put(0, h(0x00080000, 4) + h(0x80000200, 4))                 # IPL PSW: ESA/390, 31-bit, at 0x200
put(SSID, h(0x00010000, 4))
put(DEVN, h(devnum, 2))
put(LIMIT, h(0x00010100, 4))
put(OKPSW, h(0x000A0000, 4) + h(0x0000600D, 4))
for n, a in FAILPSW.items():
    put(a, h(0x000A0000, 4) + h(0x00000BA0 + n, 4))
put(DATA, MARK)


def ccw(cmd, addr, flags, count):
    return bytes([cmd]) + h(addr, 3) + bytes([flags, 0]) + h(count, 2)


# channel programs: rewind, write the block and a tapemark, rewind; rewind and
# read the first block (suppress incorrect length: the block may be longer)
WRITE_CCWS, READ_CCWS = CCWS, CCWS + 0x40
put(WRITE_CCWS, b"".join([ccw(0x07, 0, 0x60, 1), ccw(0x01, DATA, 0x40, 80), ccw(0x1F, 0, 0x60, 1),
                          ccw(0x07, 0, 0x20, 1)]))
put(READ_CCWS, b"".join([ccw(0x07, 0, 0x60, 1), ccw(0x02, BUF, 0x20, 80)]))
put(ORB, h(0, 4) + h(0x0000FF00, 4) + h(WRITE_CCWS, 4) + bytes(20))
put(ORB + 0x40, h(0, 4) + h(0x0000FF00, 4) + h(READ_CCWS, 4) + bytes(20))

code = bytearray()
labels, fixups = {}, []


def emit(b):
    code.extend(b)


def here():
    return 0x200 + len(code)


def rx(op, r1, x2, addr):
    emit(bytes([op, (r1 << 4) | x2]) + h(addr, 2))


def bc(mask, label):
    fixups.append((len(code) + 2, label))
    emit(bytes([0x47, mask << 4, 0, 0]))


def s(op, addr):
    emit(h(op, 2) + h(addr, 2))


def io(orb):
    """SSCH with an ORB, wait for the status with TSCH, check it."""
    s(0xB233, orb)                     # SSCH
    bc(7, "f3")
    labels["w" + str(orb)] = here()
    s(0xB235, IRB)                     # TSCH
    fixups.append((len(code) + 2, "w" + str(orb)))
    emit(bytes([0x47, 4 << 4, 0, 0]))  # cc1: no status yet
    bc(1, "f4")                        # cc3
    emit(bytes([0x95, 0x0C]) + h(IRB + 8, 2))    # CLI device status, CE+DE
    bc(7, "f4")
    emit(bytes([0x95, 0x00]) + h(IRB + 9, 2))    # CLI channel status, 0
    bc(7, "f4")


rx(0x58, 1, 0, SSID)                   # L 1,SSID
labels["loop"] = here()
s(0xB234, SCHIB)                       # STSCH
bc(1, "f1")                            # cc3: no more subchannels
emit(bytes([0xD5, 0x01]) + h(SCHIB + 6, 2) + h(DEVN, 2))   # CLC devnum
bc(8, "found")
emit(bytes([0xA7, 0x1A, 0x00, 0x01]))  # AHI 1,1
rx(0x59, 1, 0, LIMIT)                  # C 1,LIMIT
bc(10, "f1")
bc(15, "loop")
labels["found"] = here()
emit(bytes([0x96, 0x80]) + h(SCHIB + 5, 2))   # OI: enable the subchannel
s(0xB232, SCHIB)                       # MSCH
bc(7, "f2")
if mode == "write":
    io(ORB)
io(ORB + 0x40)
emit(bytes([0xD5, 79]) + h(BUF, 2) + h(DATA, 2))   # CLC 80 bytes
bc(7, "f5")
emit(bytes([0x82, 0x00]) + h(OKPSW, 2))            # LPSW: success
for n, a in FAILPSW.items():
    labels[f"f{n}"] = here()
    emit(bytes([0x82, 0x00]) + h(a, 2))
for off, label in fixups:
    code[off:off + 2] = h(labels[label], 2)
put(0x200, code)
assert 0x200 + len(code) < SCHIB

os.makedirs(out, exist_ok=True)
name = f"{mode}-{tag}" if tag else mode
open(os.path.join(out, f"{name}.bin"), "wb").write(mem)
open(os.path.join(out, f"{name}.ins"), "w").write(f"{name}.bin 0x00000000\n")
print(f"{out}/{name}.ins: {len(code)} bytes of code")
