#!/usr/bin/env python3
"""
Gigabyte AORUS RTX 30-Series LCD ("Edge View") Rescue & Custom Media Utility
Target: GV-N3070AORUS M-8GD (rev 1.0) / Holtek HT32F12365 LCD MCU @ I2C 0xC2 (DDC Port 1)

Bypasses Gigabyte Control Center's broken 400 kHz I2C hardcode by communicating
directly via GvDisplay.dll at 100 kHz, supporting built-in modes, power cutoff,
and reliable 320x170 Custom Image (Mode 4) & Custom GIF (Mode 6) uploads.
"""

import argparse
import ctypes
import os
import struct
import sys
import time

SLAVE_ADDR = 0xC2       # 8-bit I2C slave address (7-bit 0x61)
DDC_PORT = 1            # NVIDIA I2C portId for AORUS Edge View MCU
I2C_SPEED_KHZ = 100     # 100 kHz works reliably (GCC hardcodes 400 kHz and NACKs!)
PACKET_SIZE = 256       # AP firmware expects 256-byte packets
MAGIC = [0xCB, 0x55, 0xAC, 0x38]
LCD_W = 320
LCD_H = 170

MODE_NAMES = {
    0: "Carousel / Loop Mode (0)",
    1: "Enthusiast Mode 1 (GPU Stats)",
    2: "Enthusiast Mode 2 (GPU Stats)",
    3: "Enthusiast Mode 3 (GPU Stats)",
    4: "Custom Image (SPI Flash #1 @ 0x01F25800)",
    5: "Custom Text (SPI Flash #1 @ 0x01F00000)",
    6: "Custom GIF Animation (SPI Flash #2 Dual-Bank)",
    7: "Chibi Time (Built-in AORUS Mascot)",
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


def _require_pillow():
    try:
        from PIL import Image, ImageOps, ImageSequence
        return Image, ImageOps, ImageSequence
    except ImportError:
        sys.exit(
            "Custom image/GIF conversion requires Pillow.\n"
            "Install it with:  pip install Pillow"
        )


def _fit_frame_rgb(img, fit: str):
    Image, ImageOps, _ = _require_pillow()
    if fit == "stretch":
        return img.convert("RGB").resize((LCD_W, LCD_H), Image.Resampling.LANCZOS)
    if fit == "contain":
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        flat = Image.alpha_composite(bg, rgba).convert("RGB")
        return ImageOps.pad(flat, (LCD_W, LCD_H), method=Image.Resampling.LANCZOS, color=(0, 0, 0))
    # Default 'cover': center-crop to 320x170 without distortion or black bars
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    flat = Image.alpha_composite(bg, rgba).convert("RGB")
    return ImageOps.fit(flat, (LCD_W, LCD_H), method=Image.Resampling.LANCZOS)


def _rgb_to_rgb565_words(rgb_img) -> list[int]:
    raw = rgb_img.tobytes()
    words = [0] * (LCD_W * LCD_H)
    w_idx = 0
    for i in range(0, len(raw), 3):
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        words[w_idx] = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        w_idx += 1
    return words


def _encode_rle565(words: list[int]) -> bytes:
    """
    Encodes 320x170 RGB565 words using HT32 AP1 firmware's native 0x8b34 RLE format:
      - Repeat run (len >= 3): [0x8000 | count, pixel_word]
      - Literal run:           [count, word_0, ..., word_{count-1}]
    """
    out = bytearray()
    n = len(words)
    i = 0
    while i < n:
        run_val = words[i]
        run_len = 1
        while i + run_len < n and words[i + run_len] == run_val and run_len < 0x7FFF:
            run_len += 1
        if run_len >= 3:
            out += struct.pack("<HH", 0x8000 | run_len, run_val)
            i += run_len
        else:
            lit_start = i
            lit_len = 0
            while i < n and lit_len < 0x7FFF:
                if i + 2 < n and words[i] == words[i + 1] == words[i + 2]:
                    break
                i += 1
                lit_len += 1
            out += struct.pack("<H", lit_len)
            out += struct.pack(f"<{lit_len}H", *words[lit_start : lit_start + lit_len])
    return bytes(out)


def _sanitize_pages(padded: bytearray, page_count: int) -> None:
    """
    In Raw Upload Mode (0x5fae..0x5fca), AP1 drops any 256-byte chunk whose bytes [1..4]
    equal MAGIC (CB 55 AC 38). Flipping bit 0 of byte 1 (1 LSB of 1 pixel) prevents any drop.
    """
    magic_bytes = bytes(MAGIC)
    for p in range(page_count):
        off = p * 256
        if padded[off + 1 : off + 5] == magic_bytes:
            padded[off + 1] ^= 0x01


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

    def write_cmd(self, cmd: int, *args: int, retries: int = 3, post_sleep: float = 0.55) -> None:
        payload = [cmd, *MAGIC, *args]
        req = self._build_req(payload)
        last_rc = 0
        for _ in range(retries):
            rc = self.dll.GvWriteI2C(self.adapter, ctypes.byref(req))
            if rc == 0:
                if post_sleep > 0:
                    time.sleep(post_sleep)
                return
            last_rc = rc
            time.sleep(1.4)
        raise RuntimeError(f"GvWriteI2C(0x{cmd:02X}) failed: rc=0x{last_rc:08X}")

    def write_raw_page(self, chunk256: bytes, retries: int = 5) -> None:
        if len(chunk256) != PACKET_SIZE:
            raise ValueError(f"Raw page must be {PACKET_SIZE} bytes")
        req = GVDISP_I2C_REGADDR()
        req.addr = SLAVE_ADDR
        req.regUsed = 0
        req.dsize = PACKET_SIZE
        req.speed = I2C_SPEED_KHZ
        req.port = DDC_PORT
        req.large = 0
        ctypes.memmove(req.reg, chunk256, PACKET_SIZE)
        last_rc = 0
        for _ in range(retries):
            rc = self.dll.GvWriteI2C(self.adapter, ctypes.byref(req))
            if rc == 0:
                return
            last_rc = rc
            # Wait >1.2s so MCU resets any partial byte count before retrying the page
            time.sleep(1.35)
        raise RuntimeError(f"GvWriteI2C(raw page) failed: rc=0x{last_rc:08X}")

    def read_cmd(self, cmd: int, *args: int, read_len: int = 4, retries: int = 3) -> bytes:
        payload = [cmd, *MAGIC, *args]
        req = self._build_req(payload)
        buf = (ctypes.c_ubyte * max(16, read_len))()
        last_rc = 0
        for _ in range(retries):
            rc = self.dll.GvReadI2C(self.adapter, ctypes.byref(req), buf, read_len)
            if rc == 0:
                time.sleep(0.55)
                return bytes(buf[:read_len])
            last_rc = rc
            time.sleep(1.4)
        raise RuntimeError(f"GvReadI2C(0x{cmd:02X}) failed: rc=0x{last_rc:08X}")

    def get_status_report(self, cached_fw: bytes | None = None) -> dict:
        # Read 0xDE/0xDF/0xD7/0xD8 BEFORE 0xD6! On firmware F2.1, 0xD6 reloads flash.
        mode_resp = self.read_cmd(0xDE, read_len=4)
        disp_resp = self.read_cmd(0xDF, read_len=4)
        stat_resp = self.read_cmd(0xD7, read_len=4)
        gif_resp = self.read_cmd(0xD8, read_len=4)

        mcu_mode = mode_resp[1]
        power_raw = mode_resp[2]

        if cached_fw is not None:
            fw = cached_fw
        else:
            fw = self.read_cmd(0xD6, read_len=4)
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
            "gif_bank_raw": gif_resp.hex(" "),
        }

    def set_power(self, on: bool) -> None:
        self.write_cmd(0xE7, 0x01 if on else 0x02)

    def set_mcu_mode(self, mcu_mode: int, post_sleep: float = 0.55) -> None:
        upper_mode = (mcu_mode & 0x0F) << 4
        self.write_cmd(
            0xE6, upper_mode, mcu_mode & 0x0F, 0x05, 0x02, 0x01, 0xFF, 0xFF, 0xFF,
            post_sleep=post_sleep,
        )

    def save_to_flash(self) -> None:
        self.write_cmd(0xAA, 0x00)
        time.sleep(0.6)

    def cancel_stale_upload(self) -> None:
        """Exits Raw Upload Mode cleanly if a prior upload was interrupted."""
        req = self._build_req([0x66, *MAGIC, 0xAB, 0xCD, 0xEF])
        self.dll.GvWriteI2C(self.adapter, ctypes.byref(req))
        time.sleep(0.4)

    def upload_custom_image(self, image_path: str, fit: str = "cover") -> None:
        Image, ImageOps, _ = _require_pillow()
        if not os.path.isfile(image_path):
            raise FileNotFoundError(f"Image file not found: {image_path}")

        with Image.open(image_path) as im:
            im = ImageOps.exif_transpose(im)
            fitted = _fit_frame_rgb(im, fit=fit)

        words = _rgb_to_rgb565_words(fitted)
        pixels = struct.pack(f"<{len(words)}H", *words)
        last_off = 12 + len(pixels) - 1
        header = struct.pack("<HIHHBB", 1, last_off, LCD_W, LCD_H, 0, 0)
        payload = header + pixels

        # Pad to 432 pages (110,592 bytes) so firmware erases all 28 4KB sectors
        # covering 0x01F25800 .. 0x01F4010B (including final sector 0x01F40000!)
        page_count = 432
        padded = bytearray(payload) + bytearray(b"\xFF" * (page_count * PACKET_SIZE - len(payload)))
        _sanitize_pages(padded, page_count)

        self.cancel_stale_upload()
        self.set_power(True)
        # Disable stats text overlay on Custom Image (0xEA, nType=1, bEnable=0)
        self.write_cmd(0xEA, 0x01, 0xFF, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0, 0, 0, 0x00)
        self.set_mcu_mode(4)
        self.write_cmd(0xF2, 0x01)

        target_addr = 0x01F25800
        erase_sectors = ((page_count * PACKET_SIZE) // 4096) + 1
        wait_erase_s = erase_sectors * 0.35 + 1.0
        print(
            f"Erasing {erase_sectors} sectors at Chip #1 0x{target_addr:08X} ({wait_erase_s:.1f}s)...",
            flush=True,
        )
        self.write_cmd(
            0xF1,
            (target_addr >> 24) & 0xFF,
            (target_addr >> 16) & 0xFF,
            (target_addr >> 8) & 0xFF,
            target_addr & 0xFF,
            0x01,  # Chip #1
            (page_count >> 24) & 0xFF,
            (page_count >> 16) & 0xFF,
            (page_count >> 8) & 0xFF,
            page_count & 0xFF,
            0x00,
            0x01,
            100,
            0x01,  # 4 KB sector erase
            0x00,  # no stats template
        )
        time.sleep(wait_erase_s)

        print(f"Streaming {page_count} pages (320x170 RGB565) at 100 kHz...", flush=True)
        t0 = time.perf_counter()
        for p in range(page_count):
            self.write_raw_page(bytes(padded[p * PACKET_SIZE : (p + 1) * PACKET_SIZE]))
            time.sleep(0.012)
            if (p + 1) % 72 == 0 or p == page_count - 1:
                pct = (p + 1) * 100 // page_count
                print(f"  [{pct:3d}%] {p + 1}/{page_count} pages ({time.perf_counter() - t0:.1f}s)", flush=True)

        time.sleep(0.3)
        d7 = self.read_cmd(0xD7, read_len=4)
        if d7[1] != 0:
            raise RuntimeError(f"MCU upload state still busy after stream: {d7.hex(' ')}")

        self.write_cmd(0xF2, 0x02)
        self.set_mcu_mode(4)

    def upload_custom_gif(
        self,
        gif_path: str,
        fit: str = "cover",
        delay_ms: int | None = None,
        max_frames: int = 120,
    ) -> None:
        Image, _, ImageSequence = _require_pillow()
        if not os.path.isfile(gif_path):
            raise FileNotFoundError(f"GIF file not found: {gif_path}")

        raw_frames = []
        durations = []
        with Image.open(gif_path) as im:
            for frame in ImageSequence.Iterator(im):
                durations.append(int(frame.info.get("duration", im.info.get("duration", 80)) or 80))
                raw_frames.append(_fit_frame_rgb(frame.copy(), fit=fit))

        if not raw_frames:
            raise ValueError("No frames found in animation file.")

        avg_delay = sum(durations) // len(durations)
        if len(raw_frames) > max_frames:
            step = len(raw_frames) / max_frames
            raw_frames = [raw_frames[int(i * step)] for i in range(max_frames)]
            avg_delay = int(avg_delay * step)

        frame_delay = delay_ms if delay_ms is not None else avg_delay
        frame_delay = max(20, min(255, int(frame_delay)))

        # Build Chip #2 container: Entry[0] sentinel copy of frame 0 + Entry[1..F]
        all_frames = [raw_frames[0]] + raw_frames
        total_entries = len(all_frames)
        header_size = 2 + 10 * total_entries

        blobs = []
        comps = []
        for f_im in all_frames:
            words = _rgb_to_rgb565_words(f_im)
            rle = _encode_rle565(words)
            raw = struct.pack(f"<{len(words)}H", *words)
            if len(rle) < len(raw):
                blobs.append(rle)
                comps.append(3)
            else:
                blobs.append(raw)
                comps.append(0)

        header = bytearray(struct.pack("<H", total_entries))
        cur_offset = header_size
        for blob, comp in zip(blobs, comps):
            last_byte_offset = cur_offset + len(blob) - 1
            header += struct.pack("<IHHBB", last_byte_offset, LCD_W, LCD_H, comp, 0)
            cur_offset += len(blob)

        payload = bytes(header) + b"".join(blobs)
        if len(payload) > 15 * 1024 * 1024:
            raise ValueError(
                f"Encoded GIF ({len(payload) / (1024*1024):.1f} MB) exceeds 15 MB bank limit; "
                "pass a lower --max-frames value."
            )

        page_count = (len(payload) + PACKET_SIZE - 1) // PACKET_SIZE
        padded = bytearray(payload) + bytearray(b"\xFF" * (page_count * PACKET_SIZE - len(payload)))
        _sanitize_pages(padded, page_count)

        self.cancel_stale_upload()
        self.set_power(True)
        # Disable stats text overlay on Custom GIF (0xEA, nType=2, bEnable=0)
        self.write_cmd(0xEA, 0x02, 0xFF, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0, 0, 0, 0x00)

        # Set Mode 6 immediately followed by 0xF2 0x01 (30ms gap) so display rendering freezes
        # right away while latching saved_mode=6 (so 0xF2 0x02 flips the active GIF bank!)
        self.set_mcu_mode(6, post_sleep=0.03)
        self.write_cmd(0xF2, 0x01)

        erase_blocks = ((page_count * PACKET_SIZE) // 65536) + 1
        wait_erase_s = erase_blocks * 1.8 + 1.5
        print(
            f"Prepared {len(raw_frames)} frames ({len(payload) / 1024:.1f} KB RLE, {frame_delay} ms/frame).\n"
            f"Erasing {erase_blocks} x 64 KB blocks on Chip #2 ({wait_erase_s:.1f}s)...",
            flush=True,
        )
        self.write_cmd(
            0xF1,
            0x00, 0x00, 0x00, 0x00,  # Chip #2 base (auto-selects inactive 16 MB bank)
            0x02,                    # Chip #2
            (page_count >> 24) & 0xFF,
            (page_count >> 16) & 0xFF,
            (page_count >> 8) & 0xFF,
            page_count & 0xFF,
            (total_entries >> 8) & 0xFF,
            total_entries & 0xFF,
            frame_delay,
            0x02,                    # 64 KB block erase
            0x00,                    # no stats template
        )
        time.sleep(wait_erase_s)

        print(f"Streaming {page_count} pages to Chip #2 at 100 kHz...", flush=True)
        t0 = time.perf_counter()
        step_log = max(25, page_count // 10)
        for p in range(page_count):
            self.write_raw_page(bytes(padded[p * PACKET_SIZE : (p + 1) * PACKET_SIZE]))
            time.sleep(0.012)
            if (p + 1) % step_log == 0 or p == page_count - 1:
                pct = (p + 1) * 100 // page_count
                print(f"  [{pct:3d}%] {p + 1}/{page_count} pages ({time.perf_counter() - t0:.1f}s)", flush=True)

        time.sleep(0.3)
        d7 = self.read_cmd(0xD7, read_len=4)
        if d7[1] != 0:
            raise RuntimeError(f"MCU upload state still busy after GIF stream: {d7.hex(' ')}")

        # 0xF2 0x02 atomically switches active GIF bank to the newly written bank & resumes Mode 6
        self.write_cmd(0xF2, 0x02)


def print_status(lcd: AorusLcdController, cached_fw: bytes | None = None) -> None:
    info = lcd.get_status_report(cached_fw=cached_fw)
    print("=== AORUS RTX 3070 LCD Live Hardware Status ===")
    print(f"  Firmware Version : {info['fw_version']}  (raw: {info['fw_raw']})")
    print(f"  LCD Power/Light  : {info['power_state']}  (raw: {info['mode_raw']})")
    print(f"  Active Mode      : [{info['mcu_mode']}] {info['mode_name']}")
    print(f"  Display Mask     : {info['display_raw']}")
    print(f"  GIF Bank State   : {info['gif_bank_raw']}")
    print(f"  MCU Busy Status  : {info['status_raw']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Control, rescue, and upload custom images/GIFs to Gigabyte AORUS RTX 3070 Edge View LCD."
    )
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("status", help="Read live firmware version, mode, GIF bank, and power state")

    p_img = sub.add_parser("image", help="Upload any PNG/JPG/BMP/WEBP image (320x170) at safe 100 kHz")
    p_img.add_argument("file", help="Path to image file")
    p_img.add_argument("--fit", choices=["cover", "contain", "stretch"], default="cover",
                       help="Aspect-ratio fit mode for 320x170 LCD (default: cover)")
    p_img.add_argument("--save", action="store_true", help="Save permanently as boot mode in GPU flash")

    p_gif = sub.add_parser("gif", help="Upload any animated GIF (320x170) to Chip #2 at safe 100 kHz")
    p_gif.add_argument("file", help="Path to animated .gif / .webp file")
    p_gif.add_argument("--fit", choices=["cover", "contain", "stretch"], default="cover",
                       help="Aspect-ratio fit mode for 320x170 LCD (default: cover)")
    p_gif.add_argument("--fps", type=float, default=None, help="Override playback frame rate (e.g. 12)")
    p_gif.add_argument("--delay-ms", type=int, default=None, help="Override frame delay in ms (20-255)")
    p_gif.add_argument("--max-frames", type=int, default=120, help="Max frames before even subsampling (default: 120)")
    p_gif.add_argument("--save", action="store_true", help="Save permanently as boot mode in GPU flash")

    p_chibi = sub.add_parser("chibi", help="Switch LCD to built-in AORUS Chibi Egg animation")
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

    sub.add_parser("save", help="Save current volatile LCD state permanently to GPU MCU flash")

    args = parser.parse_args()
    lcd = AorusLcdController()

    if args.action == "status":
        print_status(lcd)
        return 0

    fw = lcd.read_cmd(0xD6, read_len=4)

    if args.action == "image":
        lcd.upload_custom_image(args.file, fit=args.fit)
        if args.save:
            print("Saving Custom Image mode permanently to GPU MCU flash...", flush=True)
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "gif":
        delay_ms = args.delay_ms
        if delay_ms is None and args.fps:
            delay_ms = int(round(1000.0 / args.fps))
        lcd.upload_custom_gif(args.file, fit=args.fit, delay_ms=delay_ms, max_frames=args.max_frames)
        if args.save:
            print("Saving Custom GIF mode permanently to GPU MCU flash...", flush=True)
            lcd.save_to_flash()
        print_status(lcd, cached_fw=fw)
        return 0

    if args.action == "chibi":
        print("Turning LCD power ON and switching to built-in Chibi Egg animation (MCU Mode 7)...")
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
        print("Switching out of Custom mode and cutting LCD GPIO power & backlight (0xE7 -> 0x02)...")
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
