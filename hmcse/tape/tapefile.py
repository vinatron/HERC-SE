"""What a tape file (AWS or HET) holds, read from its block headers: for
moving tapes between an SE's Media Library and the tape library.

Each block (or segment of one) has a 6-byte header: its length and the
previous block's length (little-endian halfwords), and two flag bytes. The
first flag byte has BOR (0x80, a record begins), TAPEMARK (0x40) and EOR
(0x20, a record ends); in HET, its low bits say how the data is compressed
(0x01 zlib, 0x02 bzip2). A file is a tape when its headers chain from the
first byte to the last; a standard-labelled tape's first record is its VOL1
label (EBCDIC), which names its VOLSER."""

import bz2
import os
import struct
import zlib

BOR, TAPEMARK, EOR = 0x80, 0x40, 0x20
ZLIB, BZIP2 = 0x01, 0x02
MAX_HEADERS = 50_000_000


def describe(path: str) -> dict:
    """{blocks, tapemarks, compressed, volser (or None), size}; ValueError
    says why the file is not a tape."""
    size = os.path.getsize(path)
    if size < 6:
        raise ValueError("The file is too short to be a tape (AWS or HET)")
    blocks = marks = 0
    compressed = False
    volser = None
    first = b""
    with open(path, "rb") as f:
        pos, prev, n = 0, 0, 0
        while pos < size:
            hdr = f.read(6)
            if len(hdr) < 6:
                raise ValueError(f"The file ends inside a block header at byte {pos}: not a whole tape")
            cur, prv, f1, _f2 = struct.unpack("<HHBB", hdr)
            if prv != prev:
                raise ValueError(f"The block header at byte {pos} does not follow the one before: not an AWS or HET tape")
            if f1 & TAPEMARK:
                if cur:
                    raise ValueError(f"The tapemark at byte {pos} has data: not an AWS or HET tape")
                marks += 1
            else:
                if not f1 & (BOR | EOR) and not cur:
                    raise ValueError(f"The block header at byte {pos} is not one of a tape")
                if f1 & BOR:
                    blocks += 1
                data = f.read(cur)
                if len(data) < cur:
                    raise ValueError(f"The file ends inside the block at byte {pos}: not a whole tape")
                if f1 & (ZLIB | BZIP2):
                    compressed = True
                if blocks == 1 and f1 & BOR and not first:
                    try:
                        first = zlib.decompress(data) if f1 & ZLIB else bz2.decompress(data) if f1 & BZIP2 else data
                    except (zlib.error, OSError, ValueError):
                        first = b""
            pos += 6 + cur
            prev = cur
            n += 1
            if n > MAX_HEADERS:
                raise ValueError("The file has too many blocks")
    if not blocks and not marks:
        raise ValueError("The file holds no blocks")
    if len(first) >= 10 and first[:4] == "VOL1".encode("cp037"):
        volser = first[4:10].decode("cp037").strip() or None
    return {"blocks": blocks, "tapemarks": marks, "compressed": compressed, "volser": volser, "size": size}


def kept_end(path: str) -> int:
    """For logical WORM: how much of a written tape must stay as it is: up to
    the end of its last data block and the tapemark after it. An append
    writes over the tapemarks that follow (the second of a double tapemark
    and the like), and adds after them."""
    size = os.path.getsize(path)
    end = 0
    with open(path, "rb") as f:
        pos, after_data = 0, False
        while pos + 6 <= size:
            f.seek(pos)
            cur, _prv, f1, _f2 = struct.unpack("<HHBB", f.read(6))
            if f1 & TAPEMARK:
                if after_data:
                    end, after_data = pos + 6, False
            else:
                after_data = True
                end = pos + 6 + cur
            pos += 6 + cur
    return end
