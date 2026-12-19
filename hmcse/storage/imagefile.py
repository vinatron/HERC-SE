"""What a DASD image file holds, from its header: for importing an existing
image as a storage system volume (importvol).

  CKD_P370 / CKD_P064   a CKD image (3390, 3380): heads, track size and
                        device type in its device header; its cylinders from
                        its size
  CKD_C370 / CKD_C064   a compressed CKD image (CCKD): the same, and its
                        cylinders in the compressed device header
  FBA_C370 / FBA_C064   a compressed FBA image (CFBA): its blocks
  (no header)           an FBA image: a multiple of 512 bytes, its blocks

The headers are those Hercules' dasdinit writes: a 512-byte device header
(identifier, heads and track size as little-endian words, the device type's
last byte), followed in a compressed image by the compressed device header,
whose number of cylinders (or of FBA blocks) is the word at byte 40."""

import os
import struct

DEVTYPES = {0x90: "3390", 0x80: "3380"}
CKD_IDS = {b"CKD_P370": False, b"CKD_P064": False, b"CKD_C370": True, b"CKD_C064": True}
CFBA_IDS = (b"FBA_C370", b"FBA_C064")
CCKD_BIGENDIAN = 0x02


def describe(path: str) -> dict:
    """{kind: ckd|fb, compressed, devtype, cyl | blocks, size}; ValueError
    says why it is not a DASD image this can import."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(512 + 64)
    ident = head[:8]
    if ident in CKD_IDS:
        if len(head) < 512 + 44:
            raise ValueError("The file is too short for a CKD image")
        heads, trksize = struct.unpack_from("<II", head, 8)
        dev = DEVTYPES.get(head[16])
        if not dev:
            raise ValueError(f"The image's device type (X'{head[16]:02X}') is not a 3390 or a 3380")
        if heads != 15:
            raise ValueError(f"The image has {heads} heads per cylinder; a {dev} has 15")
        if CKD_IDS[ident]:
            order = ">" if head[515] & CCKD_BIGENDIAN else "<"
            cyl = struct.unpack_from(order + "I", head, 512 + 40)[0]
        else:
            if trksize <= 0 or (size - 512) % (heads * trksize):
                raise ValueError("The image's size is not a whole number of cylinders")
            cyl = (size - 512) // (heads * trksize)
        if cyl <= 0:
            raise ValueError("The image has no cylinders")
        return {"kind": "ckd", "compressed": CKD_IDS[ident], "devtype": dev, "cyl": cyl, "size": size}
    if ident in CFBA_IDS:
        order = ">" if len(head) > 515 and head[515] & CCKD_BIGENDIAN else "<"
        blocks = struct.unpack_from(order + "I", head, 512 + 40)[0]
        if blocks <= 0:
            raise ValueError("The image has no blocks")
        return {"kind": "fb", "compressed": True, "devtype": "9336", "blocks": blocks, "size": size}
    if ident.startswith(b"CKD_") or ident.startswith(b"FBA_"):
        raise ValueError(f"{ident.decode(errors='replace')} images (shadow files and the like) cannot be imported")
    if size and size % 512 == 0:
        return {"kind": "fb", "compressed": False, "devtype": "9336", "blocks": size // 512, "size": size}
    raise ValueError("The file is not a DASD image (CKD, CCKD, FBA or CFBA)")
