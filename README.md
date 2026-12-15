# Bluecloud M24FHD HDMI EDID Programmer

A Linux command-line utility for assigning unique, persistent HDMI EDID serial numbers to Bluecloud M24FHD monitors. It uses manufacturer-specific DDC/CI commands to store the modified EDID in the monitor itself, without opening the case, soldering, replacing firmware or using an OS-level EDID override.

> [!WARNING]
> **Use only a direct HDMI connection from the laptop or desktop computer's own HDMI port to the monitor's HDMI input. Never run this programmer through a docking station, adapter, hub, KVM or converter under any circumstances, even for the RAM-only test.** Disconnect the dock and other external monitors before programming. They may be reconnected after programming and verification are complete.
>
> This is experimental software that writes to SPI flash. It can permanently damage the monitor. Use entirely at your own risk; recovery is not guaranteed.

## Why this exists

My three identical M24FHD monitors reported the same EDID serial number, causing their desktop positions to get mixed up when reconnecting them. This utility changes both the numeric and ASCII HDMI EDID serial numbers and saves them in non-volatile memory. It accepts serial numbers 1–9; selecting 1 on an unmodified monitor makes no permanent change.

## Tested hardware

**Only the Bluecloud M24FHD has been tested.** Other models or firmware revisions may be incompatible.

| Item | Tested configuration |
| --- | --- |
| Monitor | Bluecloud M24FHD |
| EDID manufacturer / product | `WAM` / `0x2400` (9216) |
| Firmware | `MNT215`, `MTK9700`, `V001`, `DESIGN BY JRY` |
| Firmware date | **27 November 2023 (`20231127`)** |
| SPI flash | 1 MiB, JEDEC ID `C2 20 14` |
| Computer | Lenovo ThinkPad T480s, Linux |
| Dock (normal display use only) | Lenovo ThinkPad Ultra Dock 40AJ |
| Original HDMI / DP EDID | EDID 1.3 / 1.4, both 256 bytes |

The embedded firmware date was found at flash offset `0x065AE8` in both the original and post-programming dumps. It is not necessarily the public release or manufacturing date. A matching date and EDID do not guarantee identical hardware or firmware.

Permanent HDMI programming was verified on two physical monitors: serial 2 during development and serial 3 using the interactive programmer. Full EDID readback after a power cycle and SPI-flash readback were verified for serial 2. Three displays were subsequently observed in Linux with distinct serials 1, 3 and 2, all at 1920 × 1080, 60 Hz. Windows operation and automatic desktop layout persistence have not been verified.

## Installation

Download or clone this repository to any directory and open a terminal there. On Debian, Ubuntu and related distributions:

```bash
sudo apt update
sudo apt install python3 ddcutil i2c-tools edid-decode
sudo modprobe i2c-dev
mkdir -p edid-backup
```

The programmer is standalone; no flashrom installation, specific directory name or third-party Python packages are needed. On other distributions, install the equivalent packages.

Connect one unmodified M24FHD directly to the computer's built-in HDMI port. Keep the display awake, enable DDC/CI if available, close the on-screen/service menu and disable BurnIn mode if enabled. Use stable power and a known-good HDMI cable. A full SPI-flash backup is recommended before permanent programming, but this utility does not create one.

## 1. Save the original EDID

Find the connected HDMI connector:

```bash
for p in /sys/class/drm/card*-HDMI-A-*; do
    [ -r "$p/status" ] || continue
    [ "$(cat "$p/status")" = connected ] || continue
    echo "=== $(basename "$p") ==="
    edid-decode "$p/edid" | grep -Ei 'Manufacturer:|Model:|Serial Number:|Display Product Name:|Checksum:'
done
```

Replace `card1-HDMI-A-2` below with the actual connector name. Run from the directory containing the Python script:

```bash
CONNECTOR=/sys/class/drm/card1-HDMI-A-2
mkdir -p edid-backup
if [ ! -e edid-backup/HDMI-original.bin ]; then
    (set -o noclobber; cat "$CONNECTOR/edid" > edid-backup/HDMI-original.bin)
fi
wc -c edid-backup/HDMI-original.bin
sha256sum edid-backup/HDMI-original.bin
```

The file must contain exactly 256 bytes and match this SHA-256 fingerprint:

```text
f59557b3a8040c97adea491d250f51f6473340c710de326f9aea5fc8f366b419
```

If it differs, **stop**. Do not bypass the compatibility checks. The backup directory must be alongside the script, not in its parent directory.

## 2. Program the monitor

With the direct HDMI connection still in place:

```bash
sudo python3 mtk-edid-interactive-v1.1.py
```

Select the monitor and its desired serial number (2–9). The utility discovers monitors with `ddcutil`, verifies the live EDID against the reference, checks that the NVRAM record is empty, generates the new EDID and uploads it to a temporary RAM buffer.

For the first run, wait for `RAM VERIFICATION PASSED`, then press Enter at the confirmation prompt without typing anything. This tests the RAM upload without requesting a permanent write.

Run the utility again with the same selections. When the RAM test succeeds, type `PROGRAM` to confirm:

```text
Type PROGRAM to confirm permanent programming: PROGRAM
```

The script rechecks the live EDID and RAM buffer, sends the commit command once and reads back the stored EDID. A successful write ends with:

```text
NVRAM verification: 256/256 bytes identical
FLASH PROGRAMMING SUCCESSFUL
```

**Do not disconnect power or cables, or run other DDC/CI utilities, during programming.** If the commit fails or its acknowledgement is missing, do not immediately retry: the permanent write may already have occurred.

## 3. Verify after a power cycle

Disconnect the HDMI cable and monitor power supply, wait about 30 seconds, then reconnect power and HDMI. Verify the EDID using the correct connector and serial number:

```bash
CONNECTOR=/sys/class/drm/card1-HDMI-A-2
edid-decode "$CONNECTOR/edid" | grep -Ei 'serial|checksum'
sha256sum "$CONNECTOR/edid" edid-backup/HDMI-program-SN3.bin
```

For serial 3, the numeric serial should be `3`, the ASCII serial `0000000000003`, and the checksum bytes `0xAE` and `0x09`. Both SHA-256 values should match. Replace `SN3` with the actual programmed serial as needed.

Only after successful verification should the monitor be moved back to the dock or adapter for normal display use.

## DisplayPort workaround

I did not manage to change the native DisplayPort EDID in one evening of reverse-engineering. Instead, I connected one monitor using a DP-to-HDMI adapter cable, allowing it to use its programmable HDMI EDID. The adapter passed the modified EDID to Linux byte-for-byte, which was good enough to solve my problem.

The working arrangement **after programming directly through the computer's HDMI port**:

```text
Lenovo ThinkPad Ultra Dock (40AJ)
|
|-- DP 1 -------------------------> Monitor A (DP, SN 1)
|-- DP 2 --> DP-to-HDMI adapter ---> Monitor B (HDMI, SN 2)
`-- HDMI -------------------------> Monitor C (HDMI, SN 3)
```

Only monitors B and C need programming. The dock and adapter are for normal display use only, never programming.

## How it works

### EDID changes

The utility modifies the following offsets in the original 256-byte HDMI EDID:

| Offset | Field |
| --- | --- |
| `0x0C–0x0F` | 32-bit little-endian numeric serial |
| `0x71–0x7D` | 13 ASCII digits of the product serial descriptor |
| `0x7F` | Base EDID checksum |

```python
edid[12:16] = serial.to_bytes(4, 'little')
edid[113:126] = f'{serial:013d}'.encode('ascii')
edid[127] = (-sum(edid[:127])) & 0xFF
```

Both 128-byte blocks are checksum-verified; the CTA extension, timings and other capabilities remain unchanged. The expected base checksum for serials 1–9 is `B2`, `B0`, `AE`, `AC`, `AA`, `A8`, `A6`, `A4`, `A2`; the extension checksum remains `09`.

### Manufacturer-specific DDC/CI protocol

The reverse-engineered interface uses I²C address `0x37`, manufacturer-specific VCP code `0x7B`, and target `0x02` for the working HDMI record. It does not write directly to the EDID EEPROM address `0x50`.

| Subcommand | Operation | Purpose |
| --- | --- | --- |
| `0x14` | Get (`0x01`) | Load existing NVRAM record into RAM |
| `0x11` | Set (`0x03`) | Initialise RAM buffer |
| `0x12` | Set (`0x03`) | Upload 8-byte chunks |
| `0x15` | Get (`0x01`) | Read 16-byte chunks |
| `0x13` | Set (`0x03`) | Commit to non-volatile storage |

Requests use source byte `0x51`, a length byte, payload and XOR checksum seeded with `0x6E`. Replies are checked for length, source, checksum (seed `0x50`), subcommand and expected status/offset. The temporary buffer and stored record are compared byte-for-byte. The permanent commit is never automatically retried.

Target `0x03` also accepted a write during development, but did not change the native DP EDID. Target `0x01` was rejected.

### Firmware findings

Two original 1 MiB SPI reads matched. Firmware disassembly and a post-programming dump identified these offsets:

| Flash address | Description |
| --- | --- |
| `0x04DA7C–0x04DB7B` | Built-in HDMI EDID |
| `0x06A540–0x06A63F` | Built-in DP EDID |
| `0x0FF050` | First HDMI NVRAM record marker (`FF` → `22`) |
| `0x0FFE00–0x0FFEFF` | First programmed HDMI EDID |

After programming serial 2, 703 bytes had changed: 441 in sector `0x0FB000`, 12 in `0x0FC000`, and 250 in `0x0FF000`. The first two appear to contain settings and usage records; not all fields were decoded. The built-in EDIDs and program code remained unchanged. After a power cycle, the host EDID matched the new record at `0x0FFE00`.

## Troubleshooting and limitations

- If the monitor is not detected, check the direct HDMI connection, DDC/CI and `i2c-dev` using `sudo ddcutil detect --verbose` before starting the programmer.
- If the EDID hash differs, the existing NVRAM record is not empty or a RAM test fails, stop. Do not bypass the checks.
- Only previously unmodified HDMI EDIDs are supported. Changing an already programmed serial or restoring it to 1 is not supported. Selecting 1 is not a factory reset.
- The script does not identify the internal firmware version automatically or provide a recovery tool.
- The program discovers I²C buses dynamically; it does not enforce the physical direct-HDMI requirement. The user must ensure the dock and other intermediaries are disconnected.
- Unique EDIDs do not guarantee that every desktop environment will restore display positions correctly.

Offline tests (no monitor or root privileges required):

```bash
python3 -m unittest discover -s tests -v
```

The tests cover EDID generation, checksums, protocol framing, discovery, simulated RAM/NVRAM operations and commit failure handling. They do not establish hardware compatibility.

## Development and acknowledgements

This project was **vibe-coded with ChatGPT**. ChatGPT did most of the work, including firmware analysis, reverse-engineering the DDC/CI protocol, writing most of the Python code, troubleshooting and preparing the documentation.

My role was mostly to come up with ideas, type commands into the terminal, move cables around and report what happened. All hardware tests and programming operations were performed on real monitors. In short: ChatGPT did most of the heavy lifting; I was the hands on the keyboard and the cables.

I am sharing this project freely simply in the hope that it might help someone else struggling with the same problem.

Thanks also to the developers of [ddcutil](https://www.ddcutil.com/), [i2c-tools](https://git.kernel.org/pub/scm/utils/i2c-tools/i2c-tools.git/), [edid-decode](https://git.linuxtv.org/edid-decode.git/), [flashrom](https://github.com/flashrom/flashrom) and the [Dough ES07D03 firmware reverse-engineering tools](https://github.com/niklas389/dough_es07d03_firmware).

## License and disclaimer

Released under the [BSD Zero Clause License (0BSD)](LICENSE). Use, modify, redistribute or sell the project freely, including commercially, without attribution or any obligation to publish changes. Third-party materials remain under their own terms.

**Provided as is, without warranty. Use entirely at your own risk.** Tested only on the described Bluecloud M24FHD. Programming may corrupt the firmware, permanently damage the monitor or affect its manufacturer's warranty. No support, return, refund, replacement, recovery or repair service is offered. The author and contributors disclaim liability to the extent permitted by applicable law; mandatory rights and liabilities are unaffected. This independent project is not affiliated with or endorsed by the manufacturers.
