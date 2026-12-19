#!/usr/bin/env python3
"""A check of a CTC connection between two partitions: tiny standalone
ESA/390 programs, loaded from .ins files with the Load task, that send an
80-byte block over a CTC device (Hercules CTCE) and receive it.

  write  Write the block on the CTC device
  read   Read a block from the CTC device and compare it with what write sends

Load write in one partition first (it waits about 3 seconds before it
writes), then read in the other: a load resets the partition's end of the
connection, which would end an I/O the other end had started. Each ends in a disabled wait: PSW address 600D is success; 0BA1
no subchannel for the device, 0BA2 MSCH failed, 0BA3 SSCH failed, 0BA4 an
I/O ended with an error, 0BA5 the data differs.

    python3 mkctcprog.py OUTDIR write|read [DEVNUM [TEXT]]   (DEVNUM: default 0E40)
"""
import os
import sys

out, mode = sys.argv[1], sys.argv[2]
mode, _, tag = mode.partition(":")
devnum = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x0E40
mem = bytearray(0x1000)


def put(addr, b):
    mem[addr:addr + len(b)] = b


def h(x, n):
    return x.to_bytes(n, "big")


MARK = (sys.argv[4].encode()[:80] if len(sys.argv) > 4 else
        b"HERC-SE CTC connection: sent by one partition, received by another").ljust(80, b".")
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


# channel programs: write one block; read one block
WRITE_CCWS, READ_CCWS = CCWS, CCWS + 0x40
put(WRITE_CCWS, ccw(0x01, DATA, 0x00, 80))                  # one block
put(READ_CCWS, ccw(0x02, BUF, 0x20, 80))                     # suppress incorrect length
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
    """SSCH with an ORB, wait for the status with TSCH, check it. A status
    the other end left pending (its attention) is cleared and SSCH retried;
    an attention while waiting is passed over."""
    o = str(orb)
    labels["s" + o] = here()
    s(0xB233, orb)                     # SSCH
    bc(4, "c" + o)                     # cc1: status pending
    bc(3, "f3")                        # cc2, cc3
    labels["w" + o] = here()
    s(0xB235, IRB)                     # TSCH
    fixups.append((len(code) + 2, "w" + o))
    emit(bytes([0x47, 4 << 4, 0, 0]))  # cc1: no status yet
    bc(1, "f4")                        # cc3
    emit(bytes([0x95, 0x80]) + h(IRB + 8, 2))    # CLI device status, attention only
    bc(8, "w" + o)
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
def clear(orb):
    """The pending status found by SSCH: TSCH it away, then SSCH again."""
    o = str(orb)
    labels["c" + o] = here()
    s(0xB235, IRB)                     # TSCH
    bc(15, "s" + o)


if mode == "write":
    # wait about 3 seconds first (TOD clock: bit 31 is about 1.05 s), so that
    # the reading partition can be loaded meanwhile: its load resets its end
    # of the connection, which would end an I/O already started here
    T0, T1 = 0xBD0, 0xBD8
    s(0xB205, T0)                          # STCK T0
    rx(0x58, 3, 0, T0)                     # L 3,T0 (the high word)
    emit(bytes([0xA7, 0x3A, 0x00, 0x03]))  # AHI 3,3
    labels["delay"] = here()
    s(0xB205, T1)                          # STCK T1
    rx(0x58, 4, 0, T1)                     # L 4,T1
    emit(bytes([0x15, 0x43]))              # CLR 4,3
    bc(4, "delay")                         # still lower: wait
    io(ORB)
    bc(15, "done")
    clear(ORB)
else:
    io(ORB + 0x40)
    emit(bytes([0xD5, 79]) + h(BUF, 2) + h(DATA, 2))   # CLC 80 bytes
    bc(7, "f5")
    bc(15, "done")
    clear(ORB + 0x40)
labels["done"] = here()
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
