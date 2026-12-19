#!/usr/bin/env python3
"""The S/370 counterpart of mktapeprog.py: a tiny standalone S/370 program
(BC-mode PSWs, SIO / TIO and the CSW, as in the 1970s and 1980s) that does
tape I/O on one drive, for a partition in architecture mode S/370, for
example on a manual 3480 tape subsystem (tape.sh --model 3480).

  write  Rewind, Write (an 80-byte block), Write Tapemark, Rewind, then
         Rewind and Read the block back and compare it
  read   Rewind, Read (the first block, 80 bytes) and compare it with what
         the write program writes

It ends in a disabled wait (BC mode): PSW address 600D is success; 0BA3 SIO
failed (not operational, or busy), 0BA4 an I/O ended with unit check or a
channel error (also: no tape mounted), 0BA5 the data differs.

WRITE OVERWRITES THE BEGINNING OF THE TAPE, ITS LABELS INCLUDED.

    python3 mk370tapeprog.py OUTDIR write|read [DEVNUM [TEXT]]   (DEVNUM: default 0480)

The files are named write.ins / read.ins, or write-TAG.ins / read-TAG.ins
with a TAG given as write:TAG / read:TAG.
"""
import os
import sys

out, mode = sys.argv[1], sys.argv[2]
mode, _, tag = mode.partition(":")
devnum = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x0480
mem = bytearray(0x1000)


def put(addr, b):
    mem[addr:addr + len(b)] = b


def h(x, n):
    return x.to_bytes(n, "big")


MARK = (sys.argv[4].encode()[:80] if len(sys.argv) > 4 else
        b"HERC-SE S/370 tape: written by one partition, read by another").ljust(80, b".")
CCWS, DATA, BUF = 0xA00, 0xB28, 0xC00
OKPSW = 0xB90
FAILPSW = {3: 0xBB0, 4: 0xBB8, 5: 0xBC0}
CAW, CSW = 0x48, 0x40

# IPL PSW (BC mode, interrupts off): start at 0x200
put(0, h(0x00000000, 4) + h(0x00000200, 4))
put(OKPSW, h(0x00020000, 4) + h(0x0000600D, 4))            # BC mode, wait bit (bit 14)
for n, a in FAILPSW.items():
    put(a, h(0x00020000, 4) + h(0x00000BA0 + n, 4))
put(DATA, MARK)


def ccw(cmd, addr, flags, count):
    return bytes([cmd]) + h(addr, 3) + bytes([flags, 0]) + h(count, 2)


WRITE_CCWS, READ_CCWS = CCWS, CCWS + 0x40
put(WRITE_CCWS, b"".join([ccw(0x07, 0, 0x60, 1), ccw(0x01, DATA, 0x40, 80), ccw(0x1F, 0, 0x60, 1),
                          ccw(0x07, 0, 0x20, 1)]))
put(READ_CCWS, b"".join([ccw(0x07, 0, 0x60, 1), ccw(0x02, BUF, 0x20, 80)]))
put(0xB00, h(WRITE_CCWS, 4))                                # CAW values: key 0, the channel program
put(0xB04, h(READ_CCWS, 4))

code = bytearray()
labels, fixups = {}, []


def here():
    return 0x200 + len(code)


def emit(b):
    code.extend(b)


def bc(mask, label):
    fixups.append((len(code) + 2, label))
    emit(bytes([0x47, mask << 4, 0, 0]))


emit(bytes([0x41, 0x20]) + h(devnum, 2))                    # LA 2,devnum (the device address)


def io(caw_at, n):
    emit(bytes([0x58, 0x10]) + h(caw_at, 2))                # L 1,caw
    emit(bytes([0x50, 0x10]) + h(CAW, 2))                   # ST 1,CAW
    emit(bytes([0x9C, 0x00, 0x20, 0x00]))                   # SIO 0(2)
    bc(7, "f3")                                             # cc 1-3: refused
    labels[f"t{n}"] = here()
    emit(bytes([0x9D, 0x00, 0x20, 0x00]))                   # TIO 0(2)
    bc(2, f"t{n}")                                          # cc 2: busy, ask again
    bc(8, f"t{n}")                                          # cc 0: no status yet
    bc(1, "f3")                                             # cc 3: not operational
    emit(bytes([0x91, 0x02]) + h(CSW + 4, 2))               # TM unit status, unit check
    bc(1, "f4")
    emit(bytes([0x95, 0x00]) + h(CSW + 5, 2))               # CLI channel status, 0
    bc(7, "f4")


if mode == "write":
    io(0xB00, 1)
io(0xB04, 2)
emit(bytes([0xD5, 79]) + h(BUF, 2) + h(DATA, 2))           # CLC 80 bytes
bc(7, "f5")
emit(bytes([0x82, 0x00]) + h(OKPSW, 2))                    # LPSW: success
for n, a in FAILPSW.items():
    labels[f"f{n}"] = here()
    emit(bytes([0x82, 0x00]) + h(a, 2))
for off, label in fixups:
    code[off:off + 2] = h(labels[label], 2)
put(0x200, code)
assert 0x200 + len(code) < CCWS

os.makedirs(out, exist_ok=True)
name = f"{mode}-{tag}" if tag else mode
open(os.path.join(out, f"{name}.bin"), "wb").write(mem)
open(os.path.join(out, f"{name}.ins"), "w").write(f"{name}.bin 0x00000000\n")
print(f"{out}/{name}.ins: {len(code)} bytes of S/370 code")
