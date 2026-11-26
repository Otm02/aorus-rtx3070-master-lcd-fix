# AORUS RTX 3070 MASTER – Edge View LCD "TV static" fix

Fix for the **Gigabyte AORUS GeForce RTX 3070 MASTER 8G (rev 1.0)** side LCD
("Edge View") that shows **constant moving TV static**, usually after a failed
GIF/image upload from Gigabyte Control Center. Gigabyte's own firmware updater
can't fix it either.

It isn't bricked. This repo brings it back without opening the card.

> [!WARNING]
> Unofficial, not affiliated with Gigabyte. Use at your own risk.
> It's been tested on **one** card (the author's). The flashing tool refuses to run unless
> it detects the exact supported card.

## Is this your card / problem?

- Card: `GV-N3070AORUS M-8GD` **rev 1.0**.
  Device Manager → Display adapters → your GPU → Details → *Hardware Ids* must contain
  `VEN_10DE&DEV_2484&SUBSYS_40691458`.
- Symptom: the LCD shows animated noise/static all the time, from power-on, even with no
  Gigabyte software running. Reinstalling Control Center or running
  `30_LR_12345_12365_LCD_F2.3.exe` doesn't help, or the updater fails.

## Why it happens

1. **Control Center uploads at 400 kHz I²C.** The LCD's controller chip (Holtek
   HT32F12365) can't keep up reliably at that speed. A GIF/image upload fails partway,
   which corrupts the LCD's external SPI flash and leaves "custom image" saved as the
   startup mode.
2. **Firmware bug.** On startup the stock firmware streams frames from SPI flash, and
   its loop ends with `!=` instead of `<`. With corrupted flash, the end address wraps
   around and it streams up to 4 GB of garbage pixels (the "static").
3. **Watchdog loop.** The hardware watchdog resets the chip after about 2 s, and it starts
   over. The result is a reset every ~2.5 s, forever, and the chip never stays up long
   enough to accept normal commands.
4. **Gigabyte's updater can't get in.** The chip only accepts the "enter bootloader"
   command for about **1.3 ms** after each reset. The official updater waits 200 ms and
   sends it at 25 kHz, so it always misses.

`recover_lcd.py` syncs to the reset, sends the bootloader command at 200 kHz inside that
window, and reflashes Gigabyte's F2.3 firmware with a **3-byte fix**:

| File offset | Change | Effect |
|---|---|---|
| `0x2E71` | `bne` → `blo` | SPI frame streamer can no longer run away |
| `0x2F57` | `bne` → `blo` | Same fix in the custom image/text streamer |
| `0x7F04` | branch target | Skips the SPI-flash startup animation |

Then it switches the LCD to the built-in **Chibi** animation (stored in the firmware,
not in SPI flash) and saves that as the startup mode.

## Setup

Gigabyte's files aren't included in this repo (copyright), so you supply them:

1. Download the official **LCD firmware F2.3** for the GV-N3070AORUS M-8GD rev 1.0 from
   Gigabyte's support page and extract it. You need these files from it:
   `AP1`, `GvDisplay.dll`, `GvLcdFwUpdate.dll`, `GvIntelI2C.dll`, `msvcp140.dll`,
   `vcruntime140.dll`, `vcruntime140_1.dll`.
2. Copy them into the root of this repo (next to `lcd_rescue.py`).
3. Install **64-bit Python 3.10+**.
4. Close Gigabyte Control Center / RGB Fusion, then build the fixed firmware:
   ```
   python patch_firmware.py
   ```
   It checks the SHA-256 of both input and output, so you either get the exact tested
   image or an error.

Expected hashes:

| File | SHA-256 |
|---|---|
| `AP1` (stock F2.3) | `60E113FC5F7CD2BEC67E395F9D8B4F55E351AB77F28E1538E58A3B95CD0AB875` |
| `AP1_F2.3_patched.bin` | `E01285255AE70D86DE443CF42F01014D4D122862D14CFB30864F7491C8CDBC78` |
| `GvLcdFwUpdate.dll` | `DE23086EDFD6EEBEDB5E97562CEF25AE41D44531F215FF23CA434DFDD63ECB70` |

## Fix it

```
python recovery\recover_lcd.py
```

- If the chip is stuck in the reset loop, it enters the bootloader, flashes the fixed
  firmware (~2 min, **don't interrupt**) and saves Chibi mode.
- If the chip is already healthy, it just switches the display back to Chibi and saves.
- If something fails partway, run it again. The chip's bootloader is never erased.

Options: `--mode off` (screen permanently off), `--mode black`, `--force-reflash`.

## Everyday control (`lcd_rescue.py`)

| Command | What it does |
|---|---|
| `python lcd_rescue.py status` | Firmware version, mode, power |
| `python lcd_rescue.py chibi --save` | Built-in Chibi animation |
| `python lcd_rescue.py stats 1 --save` | Built-in GPU stats layout (1–3) |
| `python lcd_rescue.py black --save` | Solid black, backlight on |
| `python lcd_rescue.py off --save` | Cut LCD power + backlight |
| `python lcd_rescue.py on --save` | Turn it back on |

`--save` stores the setting on the card, so it keeps working on any PC with no software
installed.

## Avoid it happening again

- **Don't upload GIFs/images/text through Gigabyte Control Center.** Switching built-in
  modes is fine.
- **Don't run Gigabyte's LCD firmware updater or accept LCD firmware updates.** That
  replaces the fixed firmware with the original buggy one.

## Notes

- If the screen still shows corrupted pixels in Chibi mode after the fix, the SPI flash
  chip itself may be failing. Use `python lcd_rescue.py off --save`.
- Communication goes through Gigabyte's `GvDisplay.dll` (NVIDIA I²C, DDC port 1, address
  `0xC2`) at 100 kHz.
- Other AORUS 30-series cards use a similar setup but different chips and IAP addresses
  (e.g. HT32F12345 / `AP`). They are **not** supported or tested here.

## License

MIT for the code in this repo. Gigabyte's firmware and DLLs are not included and remain
Gigabyte's property.
