#!/usr/bin/env python3
"""
Optional Gigabyte Control Center (GCC) ucVga.dll 100 kHz I2C Fixer.

Why GCC breaks AORUS RTX 30-series LCDs:
  1. ucVga.Api.I2CApi.SendData and ReadData hardcode `nI2cSpeed = 400` (400 kHz),
     causing frequent I2C NACKs (`SendData GvWriteI2C fail`) on the HT32 MCU.
  2. ucVga.Api.GvLcdApi.SendImage only waits `0.75` ms between 256-byte SPI flash
     pages (while W25Q256 page program takes up to 3.0 ms), dropping pages mid-upload.

This script patches `ucVga.dll` in-place (after saving `ucVga.dll.bak`):
  - Lowers I2C speed in `I2CApi.SendData` and `I2CApi.ReadData` from 400 kHz -> 100 kHz.
  - Increases inter-page delay in `GvLcdApi.SendImage` from 0.75 -> 15.0.

Usage (run as Administrator with Gigabyte Control Center closed):
    python patch_gcc.py
    python patch_gcc.py --restore
"""

import argparse
import os
import re
import shutil
import sys

DEFAULT_DLL = r"C:\Program Files\GIGABYTE\Control Center\Lib\GBT_VGA\ucVga.dll"

# IL pattern in I2CApi.SendData & I2CApi.ReadData:
#   12 00                 ldloca.s 0
#   16                    ldc.i4.0
#   7D xx xx xx 04        stfld GVDISP_I2C_REGADDR::nRegAddrUsed
#   12 00                 ldloca.s 0
#   20 90 01 00 00        ldc.i4 400  (0x190)   <-- patch to 100 (0x64)
#   7D xx xx xx 04        stfld GVDISP_I2C_REGADDR::nI2cSpeed
RE_I2C_400 = re.compile(
    rb"(\x12\x00\x16\x7D...\x04\x12\x00\x20)\x90\x01\x00\x00(\x7D...\x04)",
    re.DOTALL,
)
RE_I2C_100 = re.compile(
    rb"(\x12\x00\x16\x7D...\x04\x12\x00\x20)\x64\x00\x00\x00(\x7D...\x04)",
    re.DOTALL,
)

# IL pattern in GvLcdApi.SendImage:
#   23 00 00 00 00 00 00 E8 3F   ldc.r8 0.75    <-- patch to 15.0 (00 00 00 00 00 00 2E 40)
#   28 xx xx xx 06               call ThreadSleep::DelayUs
#   11 0D 6C 23 00 00 00 00 00 00 54 40 5A
RE_DELAY_075 = re.compile(
    rb"\x23\x00\x00\x00\x00\x00\x00\xE8\x3F(\x28...\x06\x11\x0D\x6C\x23\x00\x00\x00\x00\x00\x00\x54\x40\x5A)",
    re.DOTALL,
)
RE_DELAY_150 = re.compile(
    rb"\x23\x00\x00\x00\x00\x00\x00\x2E\x40(\x28...\x06\x11\x0D\x6C\x23\x00\x00\x00\x00\x00\x00\x54\x40\x5A)",
    re.DOTALL,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Patch Gigabyte Control Center ucVga.dll to use safe 100 kHz I2C.")
    ap.add_argument("--dll", default=DEFAULT_DLL, help=f"Path to ucVga.dll (default: {DEFAULT_DLL})")
    ap.add_argument("--restore", action="store_true", help="Restore original ucVga.dll from ucVga.dll.bak")
    args = ap.parse_args()

    dll_path = args.dll
    bak_path = dll_path + ".bak"

    if args.restore:
        if not os.path.isfile(bak_path):
            sys.exit(f"Backup not found: {bak_path}")
        shutil.copy2(bak_path, dll_path)
        print(f"Restored original {dll_path} from {bak_path}")
        return 0

    if not os.path.isfile(dll_path):
        sys.exit(
            f"ucVga.dll not found at '{dll_path}'.\n"
            "Gigabyte Control Center (VGA module) does not appear to be installed.\n"
            "Note: You do NOT need GCC installed — 'python lcd_rescue.py image/gif' uploads directly!"
        )

    data = open(dll_path, "rb").read()

    if len(RE_I2C_100.findall(data)) == 2 and len(RE_DELAY_150.findall(data)) == 1:
        print(f"'{dll_path}' is already patched for 100 kHz I2C + 15.0 page delay.")
        return 0

    m_i2c = RE_I2C_400.findall(data)
    m_dly = RE_DELAY_075.findall(data)
    if len(m_i2c) != 2 or len(m_dly) != 1:
        sys.exit(
            f"Unexpected IL pattern count in '{dll_path}' "
            f"(found {len(m_i2c)} I2C-400kHz sites [expected 2], {len(m_dly)} SendImage delay sites [expected 1]).\n"
            "Refusing to modify an unrecognized ucVga.dll build."
        )

    patched = RE_I2C_400.sub(rb"\g<1>\x64\x00\x00\x00\g<2>", data)
    patched = RE_DELAY_075.sub(rb"\x23\x00\x00\x00\x00\x00\x00\x2E\x40\g<1>", patched)
    assert len(patched) == len(data)

    if not os.path.isfile(bak_path):
        try:
            shutil.copy2(dll_path, bak_path)
        except PermissionError:
            sys.exit("Permission denied creating backup. Close Gigabyte Control Center and run as Administrator.")

    try:
        with open(dll_path, "wb") as f:
            f.write(patched)
    except PermissionError:
        sys.exit("Permission denied writing ucVga.dll. Close Gigabyte Control Center and run as Administrator.")

    print(f"OK: Patched {dll_path}")
    print(f"    Backup saved at {bak_path}")
    print("    - I2CApi.SendData & ReadData: 400 kHz -> 100 kHz")
    print("    - GvLcdApi.SendImage page delay: 0.75 -> 15.0")
    print("    (Reminder: Never accept LCD firmware updates inside GCC, as that would overwrite patched MCU firmware.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
