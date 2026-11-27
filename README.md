# AORUS RTX 3070 MASTER – Edge View LCD "TV static" fix & custom uploader

Fix and custom image/GIF tool for the **Gigabyte AORUS GeForce RTX 3070 MASTER 8G (rev 1.0)**
side LCD ("Edge View") when it gets stuck showing **moving TV static** or glitched frames
after a failed GIF/image upload from Gigabyte Control Center (GCC).

It isn't bricked. This repo unbricks the LCD controller without opening the card, permanently
fixes the firmware bugs that cause the crash, and lets you safely upload custom **320×170
images and animated GIFs** at 100 kHz I²C.

> [!WARNING]
> Unofficial, not affiliated with Gigabyte. Use at your own risk.
> Tested on the author's `GV-N3070AORUS M-8GD` rev 1.0. `recover_lcd.py` checks your PCI
> Subsystem ID and refuses to flash any other card.

## Is this your card / problem?

- **Card:** `GV-N3070AORUS M-8GD` **rev 1.0**
  Device Manager → Display adapters → your GPU → Details → *Hardware Ids* must contain
  `VEN_10DE&DEV_2484&SUBSYS_40691458`.
- **Symptoms:**
  - Constant animated TV static/noise from power-on, even with no Gigabyte software installed.
  - Gigabyte's official `30_LR_12345_12365_LCD_F2.3.exe` updater fails or hangs.
  - Old horizontally shifted GIF fragments resurface during/after GCC uploads, or Chibi mode
    glitches after ~40 seconds of uptime.

## Why it happens

1. **GCC hardcodes 400 kHz I²C (`ucVga.dll`) with 0.75 ms page delays.** The Holtek
   HT32F12365 MCU NACKs mid-upload (`SendData GvWriteI2C fail`), corrupting external SPI NOR
   flash and stranding partial frames.
2. **4 GB unsigned wraparound bug in stock firmware.** Both SPI flash streamers in `AP1`
   terminate with `!=` (`bne`) instead of `<` (`blo`). Corrupted frame headers wrap past
   `end_offset` and stream 4 GB of garbage until the ~2.5 s hardware watchdog resets the MCU
   in an endless boot loop.
3. **Non-blocking GIF bank-erase collision on Chip #2.** Ending a GIF upload (`0xF2 0x02`)
   starts a non-blocking 16 MB background erase (`0x7d7c`) on SPI Flash #2 without polling the
   flash `BUSY` bit, causing immediate `Mode 6` frame reads on the same chip to read `0xFF`
   and lock up into a watchdog reset.
4. **Corrupted upper Chip #1 sectors hit by Chibi Stage 3 & upload splash.** Failed GCC
   uploads can overwrite upper Chip #1 sectors (including Frame `237` upload splash and
   Adult Chibi frames `55..347`), while Stage 1 Chibi Egg (`frames 0..54`) remains intact.
5. **Gigabyte's updater misses the 1.3 ms boot window.** During a watchdog boot loop, the MCU
   only accepts the `I2CAPChangeToIAP` packet for ~1.3 ms after `LCD_Init()`.

`recover_lcd.py` catches that post-reset window, enters the HT32 IAP bootloader, and flashes
Gigabyte's F2.3 `AP1` firmware with surgical instruction patches:

| File offset | Change | Effect |
|---|---|---|
| `0x08C6` | `#0x7` → `#0x8` | Idle carousel fallback goes to solid black (`Mode 8`) instead of `Mode 7` |
| `0x2E71` | `bne` → `blo` | Prevents 4 GB wraparound in SPI frame streamer (`0x3e70`) |
| `0x2EC0` | `adc.w` clamp | Clamps `0xFFFFFFFF + 1` → `1` in `0x3ec0..0x3ed7` so erased Chip #1 frame headers never trigger an infinite boot loop |
| `0x2F57` | `bne` → `blo` | Prevents 4 GB wraparound in custom image/text streamer (`0x3f56`) |
| `0x4D5C` | `strb` → `nop` | Disables colliding background 16 MB Chip #2 erase on `0xF2 0x02` |
| `0x5591` | `blo` → `b` | Keeps Chibi mode in Stage 1 (`frames 0..54`) |
| `0x6FE4` | `#0x2` → `#0x8` | Factory default boot mode (`0x7fe0`) uses solid black (`Mode 8`) |
| `0x7D1E` | `#0x2` → `#0x1` | Disables cold-boot 16 MB Chip #2 background erase trigger |
| `0x7EF8`, `0x7F62` | `strb` → `nop` | Preserves saved `0x0000F800` mode on cold boot instead of overwriting with `Mode 7` |
| `0x7F04` | branch target | Skips SPI-flash Sector-0 startup animation (`0x8f04`) |
| `0x7F1C` | `bl 0x66a4` | Fills solid black instead of reading corrupted Frame `237` during uploads |

## Setup

Gigabyte's binaries aren't included in this repo (copyright), so supply them locally:

1. Download the official **LCD firmware F2.3** package for `GV-N3070AORUS M-8GD` rev 1.0 from
   Gigabyte's support page and extract:
   `AP1`, `GvDisplay.dll`, `GvLcdFwUpdate.dll`, `GvIntelI2C.dll`, `msvcp140.dll`,
   `vcruntime140.dll`, `vcruntime140_1.dll`.
2. Copy those files into the root of this repo (next to `lcd_rescue.py`).
3. Install **64-bit Python 3.10+** (and `pip install Pillow` if uploading custom images/GIFs).
4. Close Gigabyte Control Center / RGB Fusion, then build the patched firmware:
   ```powershell
   python patch_firmware.py
   ```

Expected SHA-256 hashes:

| File | SHA-256 |
|---|---|
| `AP1` (stock F2.3) | `60E113FC5F7CD2BEC67E395F9D8B4F55E351AB77F28E1538E58A3B95CD0AB875` |
| `AP1_F2.3_patched.bin` | `40F9687B360BF9CD2B9699ABDA20C1846201C09F0DE075D1DDB5633B0E6283C6` |
| `GvLcdFwUpdate.dll` | `DE23086EDFD6EEBEDB5E97562CEF25AE41D44531F215FF23CA434DFDD63ECB70` |

## Unbrick / Reflash Firmware

```powershell
python recovery\recover_lcd.py --force-reflash
```

- Enters the HT32 bootloader (whether running normally or stuck in the 2.5 s watchdog loop),
  flashes `AP1_F2.3_patched.bin` (~2 min — **do not interrupt**), and saves solid black mode (`--mode black`).
- Options: `--mode black` (default), `--mode off`, `--mode chibi`.

## Everyday Control & Custom Image / GIF Uploads (`lcd_rescue.py`)

Communicates directly at **100 kHz I²C** with safe SPI flash erase/page-program timing — no
Gigabyte Control Center needed:

| Command | What it does |
|---|---|
| `python lcd_rescue.py status` | Read live firmware version, active mode, GIF bank & power |
| `python lcd_rescue.py image pic.png --save` | Resize/crop any PNG/JPG/BMP/WEBP to 320×170 & upload (`Mode 4`) |
| `python lcd_rescue.py gif anim.gif --save` | RLE-compress & upload any animated GIF to Chip #2 (`Mode 6`) |
| `python lcd_rescue.py chibi --save` | Built-in animated Chibi Egg (`Mode 7`) |
| `python lcd_rescue.py stats 1 --save` | Built-in GPU stats layout `1–3` |
| `python lcd_rescue.py black --save` | Solid black GRAM fill, backlight on (`Mode 8`) |
| `python lcd_rescue.py off --save` | Cut hardware LCD GPIO power + backlight |
| `python lcd_rescue.py on --save` | Turn LCD power + backlight back on |

- Image/GIF aspect-ratio options: `--fit cover` (default center-crop), `--fit contain`
  (letterbox), or `--fit stretch`.
- GIF speed options: `--fps 12` or `--delay-ms 80`.
- `--save` persists your choice in MCU internal flash (`0x0000F800`) so it survives reboots
  and works on any PC without background software.

## Optional: Fix Gigabyte Control Center (`patch_gcc.py`)

If you still want to keep Gigabyte Control Center installed for RGB Fusion, fan curves, live
GPU stat overlays, or custom text, patch its `ucVga.dll` (as Administrator, with GCC closed)
so GCC itself uses **100 kHz I²C** and a safe **15 ms** SPI page delay:

```powershell
python patch_gcc.py
```

- Saves a backup at `ucVga.dll.bak` (restore anytime with `python patch_gcc.py --restore`).
- **Never install "LCD Firmware" updates offered inside GCC**, as that overwrites the patched
  MCU firmware with Gigabyte's unpatched image (re-run `patch_gcc.py` if GCC updates its VGA
  module).

## License

MIT for the scripts and documentation in this repo. Gigabyte's firmware and DLLs are not
included and remain Gigabyte's property.
