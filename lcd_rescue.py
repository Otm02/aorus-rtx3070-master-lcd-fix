#!/usr/bin/env python3
"""
Gigabyte AORUS RTX 30-Series LCD ("Edge View") Rescue & Control Utility
Target: GV-N3070AORUS M-8GD (rev 1.0) / Holtek HT32 LCD MCU @ I2C 0xC2 (DDC Port 1)

Bypasses Gigabyte Control Center's broken 400 kHz I2C hardcode by communicating
directly via GvDisplay.dll at 100 kHz (256-byte AP packets).
"""

import argparse
import ctypes
import os
import sys
import time

SLAVE_ADDR = 0xC2       # 8-bit I2C slave address (7-bit 0x61)
DDC_PORT = 1            # NVIDIA I2C portId for AORUS Edge View MCU
I2C_SPEED_KHZ = 100     # 100 kHz works reliably (GCC hardcodes 400 kHz and NACKs!)
PACKET_SIZE = 256       # AP firmware expects 256-byte packets
MAGIC = [0xCB, 0x55, 0xAC, 0x38]

MODE_NAMES = {
    0: "Idle (0)",
    1: "Enthusiast Mode 1 (GPU Stats)",
    2: "Enthusiast Mode 2 (GPU Stats)",
    3: "Enthusiast Mode 3 (GPU Stats)",
    4: "Custom Image (SPI Flash 0x01F25800)",
    5: "Custom Text (SPI Flash 0x01F00000)",
    6: "Custom GIF Animation (SPI Flash)",
    7: "Chibi Time (Built-in AORUS Falcon Mascot)",
    8: "Solid Black Screen (Direct GRAM Fill)",
}


class GVDISP_I2C_REGADDR(ctypes.Structure):
    _fields_ = [
        ("addr", ctypes.c_ubyte),          # +0x000
        ("_pad0", ctypes.c_ubyte * 3),     # +0x001
        ("regUsed", ctypes.c_uint32),      # +0x004
        ("reg", ctypes.c_ubyte * 256),     # +0x008
        ("dsize", ctypes.c_uint32),        # +0x108
        ("speed", ctypes.c_uint32),        # +0x10C
        ("port", ctypes.c_ubyte),         # +0x110
        ("large", ctypes.c_ubyte),        # +0x111
        ("_pad1", ctypes.c_ubyte * 2),     # +0x112
    ]


assert ctypes.sizeof(GVDISP_I2C_REGADDR) == 0x114, "Struct alignment mismatch"


class AorusLcdController:
    def __init__(self, adapter_index: int = 0):
        self.adapter = adapter_index
        self.dll = self._load_dll()
        rc = self.dll.GvInitDispLib()
        if rc != 0:
            raise RuntimeError(f"GvInitDispLib failed with status 0x{rc:08X}")
        # Let the MCU's 1.2s I2C idle watchdog reset any stale partial byte count
        time.sleep(1.4)

    @staticmethod
    def _load_dll() -> ctypes.CDLL:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        candidates = [
            os.path.join(script_dir, "GvDisplay.dll"),
            r"C:\Program Files\GIGABYTE\Control Center\Lib\GBT_VGA\GvDll\GvDisplay.dll",
        ]
        for path in candidates:
            if os.path.isfile(path):
                dll_dir = os.path.dirname(path)
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(dll_dir)
                orig_cwd = os.getcwd()
                try:
                    os.chdir(dll_dir)
                    dll = ctypes.CDLL(path)
                finally:
                    os.chdir(orig_cwd)
                dll.GvInitDispLib.argtypes = []
                dll.GvInitDispLib.restype = ctypes.c_uint32
                dll.GvWriteI2C.argtypes = [ctypes.c_int, ctypes.POINTER(GVDISP_I2C_REGADDR)]
                dll.GvWriteI2C.restype = ctypes.c_uint32
                dll.GvReadI2C.argtypes = [
                    ctypes.c_int,
                    ctypes.POINTER(GVDISP_I2C_REGADDR),
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                ]
                dll.GvReadI2C.restype = ctypes.c_uint32
                return dll
        raise FileNotFoundError(
            "Could not find GvDisplay.dll next to lcd_rescue.py or in Gigabyte Control Center."
        )

    @staticmethod
    def _build_req(payload: list[int]) -> GVDISP_I2C_REGADDR:
        if len(payload) > PACKET_SIZE:
            raise ValueError(f"Payload exceeds {PACKET_SIZE} bytes")
        req = GVDISP_I2C_REGADDR()
        req.addr = SLAVE_ADDR
        req.regUsed = 0
        req.dsize = PACKET_SIZE
        req.speed = I2C_SPEED_KHZ
        req.port = DDC_PORT
        req.large = 0
        for i, b in enumerate(payload):
            req.reg[i] = b & 0xFF
        return req

    def write_cmd(self, cmd: int, *args: int, retries: int = 3) -> None:
        payload = [cmd, *MAGIC, *args]
        req = self._build_req(payload)
        last_rc = 0
        for attempt in range(retries):
            rc = self.dll.GvWriteI2C(self.adapter, ctypes.byref(req))
            if rc == 0:
                time.sleep(0.55)
                return
            last_rc = rc
            time.sleep(1.4)
        raise RuntimeError(f"GvWriteI2C(0x{cmd:02X}) failed: rc=0x{last_rc:08X}")

    def read_cmd(self, cmd: int, *args: int, read_len: int = 4, retries: int = 3) -> bytes:
        payload = [cmd, *MAGIC, *args]
        req = self._build_req(payload)
        buf = (ctypes.c_ubyte * max(16, read_len))()
        last_rc = 0
        for attempt in range(retries):
            rc = self.dll.GvReadI2C(self.adapter, ctypes.byref(req), buf, read_len)
            if rc == 0:
                time.sleep(0.55)
                return bytes(buf[:read_len])
            last_rc = rc
            time.sleep(1.4)
        raise RuntimeError(f"GvReadI2C(0x{cmd:02X}) failed: rc=0x{last_rc:08X}")

    def get_status_report(self, cached_fw: bytes | None = None) -> dict:
        # Read 0xDE/0xDF/0xD7 BEFORE 0xD6! On firmware F2.1, 0xD6 (GetFWVersion) calls
        # flash-reload (0x376c) and resets any unsaved RAM mode/power back to saved flash.
        mode_resp = self.read_cmd(0xDE, read_len=4)
        disp_resp = self.read_cmd(0xDF, read_len=4)
        stat_resp = self.read_cmd(0xD7, read_len=4)

        mcu_mode = mode_resp[1]
        power_raw = mode_resp[2]

        if cached_fw is not None:
            fw = cached_fw
        else:
            fw = self.read_cmd(0xD6, read_len=4)
            # Check if F2.1's 0xD6 reloaded flash over an unsaved volatile state; restore if so
            check_mode = self.read_cmd(0xDE, read_len=4)
            if check_mode[1] != mcu_mode and mcu_mode != 0:
                self.set_mcu_mode(mcu_mode)
            if check_mode[2] != power_raw and power_raw in (1, 2):
                self.set_power(power_raw == 1)

        fw_bcd = fw[1]
        fw_str = f"F{(fw_bcd >> 4) & 0xF}.{fw_bcd & 0xF}"
        power_on = (power_raw == 1)

        return {
            "fw_raw": fw.hex(" "),
            "fw_version": fw_str,
            "mode_raw": mode_resp.hex(" "),
            "mcu_mode": mcu_mode,
            "mode_name": MODE_NAMES.get(mcu_mode, f"Unknown ({mcu_mode})"),
            "power_raw": power_raw,
            "power_state": "ON" if power_on else ("OFF (GPIO Power/Backlight Cut)" if power_raw == 2 else f"0x{power_raw:02X}"),
            "display_raw": disp_resp.hex(" "),
            "status_raw": stat_resp.hex(" "),
        }

    def set_power(self, on: bool) -> None:
        # 0xE7: 0x01 = LCD GPIO power & backlight ON, 0x02 = LCD GPIO power & backlight OFF
        self.write_cmd(0xE7, 0x01 if on else 0x02)

    def set_mcu_mode(self, mcu_mode: int) -> None:
        # Firmware F2.1 requires 0xE6 with mode in upper nibble (mcu_mode << 4);
        # F2.2/F2.3 accepts both 0xE6 (upper nibble) and 0xE5 (lower nibble).
        upper_mode = (mcu_mode & 0x0F) << 4
        self.write_cmd(0xE6, upper_mode, mcu_mode & 0x0F, 0x05, 0x02, 0x01, 0xFF, 0xFF, 0xFF)

    def save_to_flash(self) -> None:
        # 0xAA: persists current Mode & OpenLcd power state to MCU internal flash @ 0x0000F800
        self.write_cmd(0xAA, 0x00)
        # Allow time for internal flash page erase/program
        time.sleep(0.6)


def print_status(lcd: AorusLcdController, cached_fw: bytes | None = None) -> None:
    info = lcd.get_status_report(cached_fw=cached_fw)
    print("=== AORUS RTX 3070 LCD Live Hardware Status ===")
    print(f"  Firmware Version : {info['fw_version']}  (raw: {info['fw_raw']})")
    print(f"  LCD Power/Light  : {info['power_state']}  (raw: {info['mode_raw']})")
    print(f"  Active Mode      : [{info['mcu_mode']}] {info['mode_name']}")
    print(f"  Display Mask     : {info['display_raw']}")
    print(f"  MCU Busy Status  : {info['status_raw']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fix or permanently power off Gigabyte AORUS RTX 30-series Edge View LCD."
    )
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("status", help="Read live firmware version, mode, and power state")

    p_chibi = sub.add_parser("chibi", help="Switch LCD to built-in AORUS Chibi Falcon animation")
    p_chibi.add_argument("--save", action="store_true", help="Save permanently to GPU MCU flash")

    p_black = sub.add_parser("black", help="Keep backlight on but fill LCD with solid black (no SPI flash)")
    p_black.add_argument("--save", action="store_true", help="Save permanently to GPU MCU flash")

    p_stats = sub.add_parser("stats", help="Switch LCD to built-in Enthusiast GPU stats layout (1, 2, or 3)")
    p_stats.add_argument("style", type=int, nargs="?", default=1, choices=[1, 2, 3], help="Layout style 1-3")
    p_stats.add_argument("--save", action="store_true", help="Save permanently to GPU MCU flash")

    p_off = sub.add_parser("off", help="Cut hardware GPIO power & backlight to the LCD screen")
    p_off.add_argument("--save", action="store_true", help="Persist OFF state in GPU MCU flash (stays off on any PC)")

    p_on = sub.add_parser("on", help="Turn hardware GPIO power & backlight ON")
    p_on.add_argument("--save", action="store_true", help="Persist ON state in GPU MCU flash")

    p_save = sub.add_parser("save", help="Save current volatile LCD state permanently to GPU MCU flash")

    args = parser.parse_args()
    lcd = AorusLcdController()

    if args.action == "status":
        print_status(lcd)
        return 0

    # Read FW version BEFORE setting volatile state (since 0xD6 reloads flash on F2.1)
    fw = lcd.read_cmd(0xD6, read_len=4)

    if args.action == "chibi":
        print("Turning LCD power ON and switching to built-in Chibi Falcon animation (MCU Mode 7)...")
        lcd.set_power(True)
        lcd.set_mcu_mode(7)
        if args.save:
            print("Saving settings permanently to GPU MCU internal flash (0x0000F800)...")
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "black":
        print("Turning LCD power ON and filling GRAM with pure black (MCU Mode 8, bypasses SPI flash)...")
        lcd.set_power(True)
        lcd.set_mcu_mode(8)
        if args.save:
            print("Saving settings permanently to GPU MCU internal flash (0x0000F800)...")
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "stats":
        print(f"Turning LCD power ON and switching to Enthusiast Mode {args.style}...")
        lcd.set_power(True)
        lcd.write_cmd(0xE1, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x05)
        lcd.set_mcu_mode(args.style)
        if args.save:
            print("Saving settings permanently to GPU MCU internal flash (0x0000F800)...")
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "off":
        print("Switching out of Custom Image mode and cutting LCD GPIO power & backlight (0xE7 -> 0x02)...")
        lcd.set_mcu_mode(8)
        lcd.set_power(False)
        if args.save:
            print("Saving OFF state permanently to GPU MCU internal flash (stays off at boot on any PC)...")
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "on":
        print("Restoring LCD GPIO power & backlight (0xE7 -> 0x01)...")
        lcd.set_power(True)
        if args.save:
            print("Saving ON state permanently to GPU MCU internal flash...")
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "save":
        print("Saving current LCD state permanently to GPU MCU internal flash (0x0000F800)...")
        lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
