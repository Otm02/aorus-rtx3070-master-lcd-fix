#!/usr/bin/env python3
"""
Builds the bootloop-fixed LCD firmware from Gigabyte's official F2.3 package.

Input : AP1  (HT32F12365 application image shipped next to 30_LR_12345_12365_LCD_F2.3.exe)
Output: AP1_F2.3_patched.bin

Three single-byte Thumb-2 patches:
  0x2E71  d1 -> d3   bne -> blo  (SPI frame streamer @ VMA 0x3e70: stop 4 GB wraparound)
  0x2F57  d1 -> d3   bne -> blo  (custom image/text streamer @ VMA 0x3f56: same bug)
  0x7F04  0e -> 22   beq target  (skip SPI-flash sector-0 boot animation @ VMA 0x8f04)

Both the input and output are verified by SHA-256, so this only ever produces the exact
image that was tested on real hardware.
"""

import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "AP1")
DST = os.path.join(HERE, "AP1_F2.3_patched.bin")

SRC_SHA256 = "60e113fc5f7cd2bec67e395f9d8b4f55e351ab77f28e1538e58a3b95cd0ab875"
DST_SHA256 = "e01285255ae70d86de443cf42f01014d4d122862d14cfb30864f7491c8cdbc78"
SIZE = 41852

PATCHES = [  # (file offset, original byte, patched byte)
    (0x2E71, 0xD1, 0xD3),
    (0x2F57, 0xD1, 0xD3),
    (0x7F04, 0x0E, 0x22),
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    if not os.path.isfile(SRC):
        sys.exit(f"'{SRC}' not found.\nCopy the file named 'AP1' from Gigabyte's official "
                 "LCD F2.3 firmware package into this folder first.")
    data = bytearray(open(SRC, "rb").read())
    if len(data) != SIZE or sha256(data) != SRC_SHA256:
        sys.exit(f"'AP1' does not match the expected Gigabyte F2.3 image "
                 f"(size {len(data)}, sha256 {sha256(data)}). Refusing to patch.")

    for off, old, new in PATCHES:
        if data[off] != old:
            sys.exit(f"Unexpected byte at 0x{off:X}: 0x{data[off]:02X} (expected 0x{old:02X})")
        data[off] = new

    if sha256(data) != DST_SHA256:
        sys.exit("Patched image hash mismatch - aborting.")

    with open(DST, "wb") as f:
        f.write(data)
    print(f"OK: wrote {DST}\n    sha256 {DST_SHA256}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
