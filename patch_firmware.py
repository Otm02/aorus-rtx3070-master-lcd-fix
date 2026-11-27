#!/usr/bin/env python3
"""
Builds the bootloop- & glitch-fixed LCD firmware from Gigabyte's official F2.3 package.

Input : AP1  (HT32F12365 application image shipped next to 30_LR_12345_12365_LCD_F2.3.exe)
Output: AP1_F2.3_patched.bin

Surgical Thumb-2 instruction patches:
  0x08C6  07 21 -> 08 21  Idle carousel fallback -> Mode 8 (Black) instead of Mode 7
  0x2E71  d1 -> d3        bne -> blo  (SPI frame streamer @ VMA 0x3e70: stop 4 GB wraparound)
  0x2EC0  24-byte block   Clamp 0xFFFFFFFF + 1 -> 1 via adc.w in 0x3ec0..0x3ed7 so erased
                          Chip #1 frame headers never trigger cbz 0x3ec0 infinite bootloops
  0x2F57  d1 -> d3        bne -> blo  (custom image/text streamer @ VMA 0x3f56: same bug)
  0x4D5C  02 70 -> 00 bf  strb -> nop (0xF2 0x02 @ VMA 0x5d5c: stop non-blocking 16 MB Chip #2
                                       background erase from colliding with Mode 6 GIF reads)
  0x5591  d3 -> e0        blo -> b    (Chibi @ VMA 0x6590: stay in Stage 1 frames 0..54)
  0x6FE4  02 -> 08        Default factory mode @ VMA 0x7fe4 -> Mode 8 (Solid Black, no SPI)
  0x7D1E  02 -> 01        Disable cold-boot 16 MB Chip #2 background erase trigger @ VMA 0x8d1e
  0x7EF8  f0 73 -> 00 bf  Preserve saved 0xF800 mode on cold boot (power-off path @ VMA 0x8ef8)
  0x7F04  0e -> 22        beq target  (skip SPI-flash sector-0 boot animation @ VMA 0x8f04)
  0x7F1C  6-byte call     Upload splash (0xF2 0x01 @ VMA 0x8f1c) -> bl 0x66a4(0) solid black
                          instead of reading corrupted Frame 237 from SPI flash
  0x7F62  f0 73 -> 00 bf  Preserve saved 0xF800 mode on cold boot (power-on path @ VMA 0x8f62)

Both input and output are verified by SHA-256 so this only ever produces the exact
image tested on real hardware.
"""

import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "AP1")
DST = os.path.join(HERE, "AP1_F2.3_patched.bin")

SRC_SHA256 = "60e113fc5f7cd2bec67e395f9d8b4f55e351ab77f28e1538e58a3b95cd0ab875"
DST_SHA256 = "40f9687b360bf9cd2b9699abda20c1846201c09f0de075d1ddb5633b0e6283c6"
SIZE = 41852

PATCH_SPANS = [  # (file offset, expected original hex, replacement hex)
    (0x08C6, "07 21", "08 21"),
    (0x2E70, "14 d1", "14 d3"),
    (
        0x2EC0,
        "ff e7 d4 f8 06 00 ba f1 00 0f 0a d0 c1 89 39 80 01 8a 31 80 01 68 49 1c",
        "82 45 d4 f8 06 00 0c d0 c1 89 39 80 01 8a 31 80 01 68 49 1c 41 f1 00 01",
    ),
    (0x2F56, "06 d1", "06 d3"),
    (0x4D5C, "02 70", "00 bf"),
    (0x5590, "01 d3", "01 e0"),
    (0x6FE4, "02 22", "08 22"),
    (0x7D1E, "02 20", "01 20"),
    (0x7EF8, "f0 73", "00 bf"),
    (0x7F04, "0e d0", "22 d0"),
    (0x7F1C, "ed 20 fd f7 7f fc", "00 20 fd f7 c1 fb"),
    (0x7F62, "f0 73", "00 bf"),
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

    for off, old_hex, new_hex in PATCH_SPANS:
        old_b = bytes.fromhex(old_hex)
        new_b = bytes.fromhex(new_hex)
        actual_b = bytes(data[off : off + len(old_b)])
        if actual_b != old_b:
            sys.exit(f"Unexpected bytes at 0x{off:04X}: {actual_b.hex(' ')} (expected {old_b.hex(' ')})")
        data[off : off + len(new_b)] = new_b

    actual = sha256(data)
    if DST_SHA256 and actual != DST_SHA256:
        sys.exit(f"Patched image hash mismatch: got {actual}, expected {DST_SHA256}")

    with open(DST, "wb") as f:
        f.write(data)
    print(f"OK: wrote {DST}\n    sha256 {actual}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
