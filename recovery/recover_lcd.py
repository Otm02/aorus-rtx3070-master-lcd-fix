#!/usr/bin/env python3
"""
AORUS RTX 3070 MASTER (rev 1.0) Edge View LCD - one-shot recovery tool.

What it does:
  1. Checks whether the LCD MCU (Holtek HT32F12365 @ I2C 0xC2) is answering normally.
  2. If it is healthy  -> just switches the display back to a safe built-in mode and saves it.
  3. If it is stuck in the 2.5 s watchdog boot loop ("moving TV static")
       -> catches the ~1.3 ms window after each reset, forces the IAP bootloader,
          re-flashes the bootloop-fixed firmware (../AP1_F2.3_patched.bin),
          then switches to a safe built-in mode and saves it.

Usage (run from anywhere, Python 3.10+ x64, NVIDIA driver installed):
    python recover_lcd.py                  # normal recovery (Chibi mode)
    python recover_lcd.py --mode off       # recover, then keep the LCD powered off
    python recover_lcd.py --force-reflash  # re-flash even if the MCU looks healthy

The repo root must contain: lcd_rescue.py, GvDisplay.dll, GvLcdFwUpdate.dll and the
runtime DLLs from Gigabyte's official F2.3 package, plus AP1_F2.3_patched.bin
(built by patch_firmware.py).
"""

import argparse
import ctypes
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORK_DIR = os.path.dirname(HERE)
FW_PATH = os.path.join(WORK_DIR, "AP1_F2.3_patched.bin")
FW_SIZE = 41852
UPDATER_DLL = os.path.join(WORK_DIR, "GvLcdFwUpdate.dll")
UPDATER_DLL_SIZE = 2496752          # global offsets below are only valid for this exact DLL build
G_AP_BUF_OFF = 0x242108             # GvLcdFwUpdate.dll: g_pAPBuf
G_AP_SIZE_OFF = 0x242110            # GvLcdFwUpdate.dll: g_nAPSize
IAP_ADDR = 70                       # HT32F12365 IAP address (0x46)

IAP_PKT = [0x01, 0x81, 0xFE, 0x7E, 0x04, 0x00, 0x84, 0x08]   # I2CAPChangeToIAP
IAP_ACK = bytes([0x01, 0x5A, 0xFE, 0xA5])

sys.path.insert(0, WORK_DIR)


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------- checks
TARGET_PCI = "VEN_10DE&DEV_2484&SUBSYS_40691458"   # RTX 3070, Gigabyte AORUS MASTER rev 1.0


def check_card() -> None:
    """Refuse to flash anything unless the exact supported card is present in this PC."""
    import winreg
    found = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\PCI") as k:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            if name.upper().startswith("VEN_10DE&"):
                found.append(name)
    if not any(n.upper().startswith(TARGET_PCI) for n in found):
        sys.exit("This tool only supports the Gigabyte AORUS GeForce RTX 3070 MASTER 8G rev 1.0\n"
                 f"(PCI {TARGET_PCI}). NVIDIA devices found: {found or 'none'}\n"
                 "Flashing a different card's LCD controller could brick it. Aborting.\n"
                 "(If you are certain, re-run with --skip-card-check.)")


def check_files() -> None:
    if not os.path.isfile(FW_PATH):
        sys.exit(f"Missing {FW_PATH}\nRun 'python patch_firmware.py' first "
                 "(needs the 'AP1' file from Gigabyte's official F2.3 package).")
    missing = [p for p in (UPDATER_DLL, os.path.join(WORK_DIR, "lcd_rescue.py"),
                           os.path.join(WORK_DIR, "GvDisplay.dll")) if not os.path.isfile(p)]
    if missing:
        sys.exit("Missing required files (copy them from Gigabyte's official F2.3 package):\n  "
                 + "\n  ".join(missing))
    if os.path.getsize(FW_PATH) != FW_SIZE:
        sys.exit(f"{FW_PATH} has wrong size (expected {FW_SIZE} bytes).")
    if os.path.getsize(UPDATER_DLL) != UPDATER_DLL_SIZE:
        sys.exit(f"{UPDATER_DLL} is a different build than expected ({UPDATER_DLL_SIZE} bytes); "
                 "refusing to flash with mismatched internal offsets.")


def probe(lcd, seconds: float = 4.0) -> tuple[int, int]:
    """Poll 0xDE for `seconds`. A healthy MCU answers every time; a boot-looping one NACKs."""
    from lcd_rescue import MAGIC
    req = lcd._build_req([0xDE, *MAGIC])
    buf = (ctypes.c_ubyte * 16)()
    ok = fail = 0
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        if lcd.dll.GvReadI2C(lcd.adapter, ctypes.byref(req), buf, 4) == 0:
            ok += 1
        else:
            fail += 1
        time.sleep(0.08)
    return ok, fail


# --------------------------------------------------------------------------- IAP entry
def _iap_req(speed: int):
    from lcd_rescue import GVDISP_I2C_REGADDR
    r = GVDISP_I2C_REGADDR()
    r.addr, r.regUsed, r.dsize, r.speed, r.port = 0xC2, 0, len(IAP_PKT), speed, 1
    for i, b in enumerate(IAP_PKT):
        r.reg[i] = b
    return r


def _read_iap_ack(lcd) -> bool:
    from lcd_rescue import GVDISP_I2C_REGADDR
    buf = (ctypes.c_ubyte * 16)()
    for dsize in (0, 4):
        r = GVDISP_I2C_REGADDR()
        r.addr, r.regUsed, r.dsize, r.speed, r.port = 0xC2, 0, dsize, 100, 1
        for k in range(4):
            buf[k] = 0
        lcd.dll.GvReadI2C(lcd.adapter, ctypes.byref(r), buf, 4)
        if bytes(buf[:4]) == IAP_ACK:
            return True
    return False


def enter_iap_running(lcd) -> bool:
    """MCU is running normally: ask the application firmware to jump to the bootloader."""
    for speed in (100, 200):
        for _ in range(3):
            if lcd.dll.GvWriteI2C(lcd.adapter, ctypes.byref(_iap_req(speed))) == 0:
                time.sleep(0.05)
                if _read_iap_ack(lcd):
                    return True
            time.sleep(0.5)
    return False


def enter_iap_boot_edge(lcd, rounds: int = 8) -> bool:
    """MCU is boot-looping: sync to the reset NACK window and hammer the IAP packet."""
    from lcd_rescue import MAGIC
    req_de = lcd._build_req([0xDE, *MAGIC])
    buf = (ctypes.c_ubyte * 16)()
    for n in range(rounds):
        speed = (200, 100, 400)[n % 3]
        saw_ack = in_nack = False
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 4.0:
            rc = lcd.dll.GvReadI2C(lcd.adapter, ctypes.byref(req_de), buf, 4)
            if rc == 0:
                saw_ack = True
            elif saw_ack:
                in_nack = True
                break
            time.sleep(0.02)
        if not in_nack:
            log(f"  round {n + 1}: no reset edge seen")
            continue
        t_nack = time.perf_counter()
        time.sleep(0.35)
        r_iap = _iap_req(speed)
        acked = False
        while time.perf_counter() - t_nack < 0.75:
            if lcd.dll.GvWriteI2C(lcd.adapter, ctypes.byref(r_iap)) == 0:
                acked = True
                break
        if acked:
            time.sleep(0.01)
            if _read_iap_ack(lcd):
                log(f"  round {n + 1}: bootloader entered at {speed} kHz")
                return True
        log(f"  round {n + 1}: missed window at {speed} kHz, retrying")
        time.sleep(2.2)
    return False


# --------------------------------------------------------------------------- flashing
def flash_only() -> int:
    """Runs in a fresh process (same as the procedure that was verified on this card)."""
    os.chdir(WORK_DIR)
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(WORK_DIR)
    with open(FW_PATH, "rb") as f:
        fw = f.read()
    ap_buf = (ctypes.c_ubyte * len(fw)).from_buffer_copy(fw)

    dll = ctypes.CDLL(UPDATER_DLL)
    for name in ("I2CInitial", "I2CIAPChangeToErase12ByteMode", "I2CIAPSubmitCRCAP",
                 "I2CIAPFlashAP12ByteMode", "I2CIAPChangeToAP"):
        getattr(dll, name).argtypes = [ctypes.c_int]
        getattr(dll, name).restype = ctypes.c_uint32
    dll.I2CReadFWVersion.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_float)]
    dll.I2CReadFWVersion.restype = ctypes.c_uint32

    base = dll._handle
    p_buf = ctypes.c_uint64.from_address(base + G_AP_BUF_OFF)
    n_size = ctypes.c_uint32.from_address(base + G_AP_SIZE_OFF)

    steps = [
        ("I2CInitial", lambda: dll.I2CInitial(4096)),
        ("Erase", lambda: dll.I2CIAPChangeToErase12ByteMode(IAP_ADDR)),
        ("Submit CRC", lambda: dll.I2CIAPSubmitCRCAP(IAP_ADDR)),
        ("Flash (~2 min, do not interrupt)", lambda: dll.I2CIAPFlashAP12ByteMode(IAP_ADDR)),
        ("Boot firmware", lambda: dll.I2CIAPChangeToAP(IAP_ADDR)),
    ]
    t0 = time.perf_counter()
    for i, (label, fn) in enumerate(steps, 1):
        log(f"[{i}/5] {label}...")
        rc = fn()
        log(f"      rc=0x{rc:08X} ({time.perf_counter() - t0:.1f}s)")
        if rc != 0:
            return 10 + i
        if i == 1:
            p_buf.value = ctypes.addressof(ap_buf)
            n_size.value = len(fw)
        time.sleep(0.25)

    time.sleep(2.0)
    ver = ctypes.c_float(0.0)
    rc = dll.I2CReadFWVersion(194, 256, 100, ctypes.byref(ver))
    log(f"Firmware after flash: rc=0x{rc:08X}, version=F{ver.value:.1f}")
    return 0


def apply_mode(mode: str) -> int:
    cmd = [sys.executable, "-u", os.path.join(WORK_DIR, "lcd_rescue.py"), mode, "--save"]
    return subprocess.run(cmd).returncode


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="Recover the AORUS RTX 3070 Edge View LCD.")
    ap.add_argument("--mode", choices=["chibi", "black", "off"], default="chibi",
                    help="Display mode to save after recovery (default: chibi)")
    ap.add_argument("--force-reflash", action="store_true",
                    help="Re-flash the fixed firmware even if the MCU looks healthy")
    ap.add_argument("--skip-card-check", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_flash-only", dest="flash_only", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if not args.skip_card_check:
        check_card()
    check_files()
    if args.flash_only:
        return flash_only()

    from lcd_rescue import AorusLcdController
    lcd = AorusLcdController()

    log("Checking LCD controller health (4 s)...")
    ok, fail = probe(lcd)
    log(f"  replies ok={ok}, failed={fail}")

    if fail == 0 and ok > 0 and not args.force_reflash:
        log("Controller is healthy (no boot loop). Resetting display mode only.")
        return apply_mode(args.mode)

    if ok == 0:
        sys.exit("No response at all from the LCD controller. Check that the GPU driver is loaded,\n"
                 "close Gigabyte Control Center / RGB Fusion, and try again (run as Administrator).")

    if fail == 0:
        log("Forced re-flash: asking running firmware to enter the bootloader...")
        entered = enter_iap_running(lcd) or enter_iap_boot_edge(lcd)
    else:
        log("Boot loop detected. Catching the post-reset window to enter the bootloader...")
        entered = enter_iap_boot_edge(lcd)

    if not entered:
        sys.exit("Could not enter the bootloader. Close all GPU/RGB tools, reboot, and run again.")

    log("Bootloader active. Flashing bootloop-fixed firmware...")
    rc = subprocess.run([sys.executable, "-u", os.path.abspath(__file__), "--_flash-only",
                         "--skip-card-check"]).returncode
    if rc != 0:
        sys.exit(f"Flashing failed (code {rc}). The bootloader stays active; just run this script again.")

    log(f"Flash complete. Saving safe display mode '{args.mode}'...")
    time.sleep(1.0)
    return apply_mode(args.mode)


if __name__ == "__main__":
    sys.exit(main())
