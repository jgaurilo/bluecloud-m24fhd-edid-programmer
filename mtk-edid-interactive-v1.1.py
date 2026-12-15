#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Experimental Bluecloud M24FHD HDMI EDID programmer for Linux."""
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from functools import reduce
from operator import xor
from pathlib import Path

VERSION = "1.1"
TARGET = 2
ORIGINAL_SHA = "f59557b3a8040c97adea491d250f51f6473340c710de326f9aea5fc8f366b419"
BACKUP = Path(__file__).resolve().parent / "edid-backup"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_edid(data):
    require(len(data) == 256, "Expected a 256-byte EDID")
    require(data[:8] == bytes.fromhex("00 ff ff ff ff ff ff 00"), "Invalid EDID header")
    require(data[126] == 1, "Expected one EDID extension")
    require(all(sum(data[i:i+128]) % 256 == 0 for i in (0, 128)), "Invalid EDID checksum")


def make_edid(original, serial):
    require(type(serial) is int and 1 <= serial <= 9, "Serial must be 1-9")
    validate_edid(original)
    require(hashlib.sha256(original).hexdigest() == ORIGINAL_SHA, "Unsupported reference EDID fingerprint")
    data = bytearray(original)
    data[12:16] = serial.to_bytes(4, "little")
    data[113:126] = f"{serial:013d}".encode("ascii")
    data[127] = (-sum(data[:127])) & 0xff
    validate_edid(data)
    changes = [i for i in range(256) if original[i] != data[i]]
    require(changes == ([] if serial == 1 else [12, 125, 127]), "Unexpected EDID changes")
    return bytes(data)


def packet(payload):
    frame = bytes([0x51, 0x80 | len(payload), *payload])
    return frame + bytes([reduce(xor, frame, 0x6e)])


def decode_reply(raw, size, command):
    require(len(raw) == size, "Incorrect response length")
    require(raw[0] == 0x6e, "Invalid response header")
    require(raw[1] & 0x80 and (raw[1] & 0x7f) + 3 == size, "Invalid frame length")
    require(reduce(xor, raw, 0x50) == 0, "Invalid response checksum")
    reply = raw[2:-1]
    require(reply[:2] == bytes([0, command]), "Unexpected response command")
    return reply


def expect(reply, expected):
    require(reply == expected, f"Unexpected response: {reply.hex(' ')}; expected: {expected.hex(' ')}")


@dataclass(frozen=True)
class Monitor:
    bus: int
    connector: str
    serial: str


def parse_monitors(output):
    monitors = []
    for block in re.split(r"(?m)(?=^(?:Display [0-9]+|Invalid display)[ \t]*$)", output):
        if not re.match(r"^Display [0-9]+[ \t]*$", block.splitlines()[0] if block.splitlines() else ""):
            continue
        def field(pattern, default="Unknown"):
            match = re.search(pattern, block, re.M)
            return match.group(1).strip() if match else default
        bus = field(r"^[ \t]*I2C bus:[ \t]*/dev/i2c-(\d+)")
        if bus == "Unknown" or field(r"^[ \t]*Model:[ \t]*([^\n]+)") != "M24FHD":
            continue
        if not re.search(r"(?m)^[ \t]*Mfg id:[ \t]*WAM\b", block):
            continue
        if field(r"^[ \t]*Product code:[ \t]*(\d+)") != "9216":
            continue
        monitor = Monitor(int(bus), field(r"^[ \t]*DRM connector:[ \t]*([^\n]+)"),
                          field(r"^[ \t]*Serial number:[ \t]*([^\n]*)"))
        if not any(m.bus == monitor.bus for m in monitors):
            monitors.append(monitor)
    return monitors


def discover():
    result = subprocess.run(["ddcutil", "detect", "--verbose"], capture_output=True, text=True,
                            env={**os.environ, "LC_ALL": "C"}, timeout=120)
    monitors = parse_monitors(result.stdout)
    require(monitors, "No compatible M24FHD monitors found. Run ddcutil detect --verbose.")
    return monitors


def choose_monitor(monitors):
    print("\nAvailable monitors:\n")
    for i, monitor in enumerate(monitors, 1):
        print(f"[{i}] M24FHD\n    Connector: {monitor.connector}\n    I2C bus:   /dev/i2c-{monitor.bus}\n    Serial:    {monitor.serial}\n")
    print("[0] Exit\n")
    while True:
        choice = input("Select monitor: ").strip()
        if choice == "0":
            return None
        if choice.isascii() and choice.isdigit() and len(choice) <= 6:
            index = int(choice)
            if 1 <= index <= len(monitors):
                return monitors[index-1]
        print("Invalid selection.")


def read_live_edid(bus):
    data = bytearray()
    for offset in (0, 128):
        result = subprocess.run(["i2ctransfer", "-y", str(bus), "w1@0x50", f"0x{offset:02x}", "r128"],
                                capture_output=True, text=True, check=True, timeout=10)
        block = bytes(int(x, 16) for x in result.stdout.split())
        require(len(block) == 128 and sum(block) % 256 == 0, "Invalid live EDID block")
        data.extend(block)
    validate_edid(data)
    return bytes(data)


class DDC:
    def __init__(self, fd):
        self.fd = fd
        self.commit_sent = False

    def request(self, operation, command, *args, confirmed=False):
        # Only the five understood subcommands are exposed. A commit is never retried.
        expected_ops = {0x11: 3, 0x12: 3, 0x13: 3, 0x14: 1, 0x15: 1}
        require(expected_ops.get(command) == operation, "Unsupported command")
        sizes = {0x11: 6, 0x12: 9, 0x13: 6, 0x14: 8, 0x15: 9 + (args[-1] if args else 0)}
        if command == 0x13:
            require(confirmed and not self.commit_sent, "Commit not authorised or already attempted")
        frame = packet((operation, 0x7b, 0, command, TARGET, *args))
        attempts = 1 if command == 0x13 else 5
        for attempt in range(1, attempts+1):
            try:
                print("TX:", frame.hex(" "), flush=True)
                if command == 0x13:
                    self.commit_sent = True  # even a failed write may have reached the monitor
                require(os.write(self.fd, frame) == len(frame), "Incomplete I2C write")
                time.sleep(3.0 if command == 0x13 else 0.6)
                raw = os.read(self.fd, sizes[command])
                print("RX:", raw.hex(" "), flush=True)
                reply = decode_reply(raw, sizes[command], command)
                time.sleep(0.2)
                return reply
            except (OSError, RuntimeError) as error:
                print(f"Attempt {attempt}/{attempts}: {error}")
                if attempt == attempts:
                    raise
                time.sleep(1.5)

    def read_buffer(self):
        result = bytearray()
        for offset in range(0, 256, 16):
            reply = self.request(1, 0x15, offset >> 8, offset & 255, 16)
            expect(reply[:6], bytes([0, 0x15, 0, offset >> 8, offset & 255, 16]))
            require(len(reply) == 22, "Incorrect block length")
            result.extend(reply[6:])
        return bytes(result)

    def check_empty(self):
        expect(self.request(1, 0x14), bytes.fromhex("00 14 02 01 00"))
        require(self.read_buffer() == bytes(256), "Existing NVRAM buffer is not empty")

    def stage(self, data):
        expect(self.request(3, 0x11, 1, 0), bytes.fromhex("00 11 00"))
        for offset in range(0, 256, 8):
            block = data[offset:offset+8]
            expect(self.request(3, 0x12, offset >> 8, offset & 255, len(block), *block),
                   bytes([0, 0x12, 0, offset >> 8, offset & 255, len(block)]))
            print(f"Offset 0x{offset:04X}: OK")
        require(self.read_buffer() == data, "RAM verification FAILED")

    def commit(self, data):
        # Recheck the staged buffer after the interactive prompt before any persistent write.
        require(self.read_buffer() == data, "RAM changed while awaiting confirmation; no commit sent")
        print("\n=== COMMITTING TO SPI FLASH ===", flush=True)
        expect(self.request(3, 0x13, confirmed=True), bytes.fromhex("00 13 00"))
        print("Commit response: OK")
        time.sleep(2)
        expect(self.request(1, 0x14), bytes.fromhex("00 14 00 01 00"))
        require(self.read_buffer() == data, "NVRAM verification FAILED")
        print("NVRAM verification: 256/256 bytes identical")


def main():
    require(os.geteuid() == 0, "Run with sudo on Linux")
    print(f"Bluecloud M24FHD HDMI EDID Programmer v{VERSION}")
    print("Experimental software. Use at your own risk. No recovery guarantee.")
    print("Detecting connected monitors...", flush=True)
    selected = choose_monitor(discover())
    if selected is None:
        return 0
    original = (BACKUP / "HDMI-original.bin").read_bytes()
    make_edid(original, 1)  # validate reference even if no programming is requested
    device = Path(f"/dev/i2c-{selected.bus}")
    require(device.exists(), "I2C device not found")
    require(read_live_edid(selected.bus) == original,
            "Selected monitor does not report the original M24FHD HDMI EDID. Programming aborted.")
    print(f"Selected: {selected.connector}, {device}; original HDMI EDID verified")
    while True:
        choice = input("Enter desired serial number (1-9): ").strip()
        if choice in tuple("123456789"):
            serial = int(choice)
            break
        print("Invalid selection. Please enter a number from 1 to 9.")
    if serial == 1:
        print("The monitor already has the original serial number 1. No persistent programming is required.")
        return 0
    data = make_edid(original, serial)
    output = BACKUP / f"HDMI-program-SN{serial}.bin"
    if output.exists():
        require(output.read_bytes() == data, f"Refusing to overwrite different file: {output}")
    else:
        with output.open("xb") as file:
            file.write(data)
    require(read_live_edid(selected.bus) == original, "Live EDID changed; aborting")
    fd = os.open(device, os.O_RDWR)
    ddc = DDC(fd)
    try:
        fcntl.ioctl(fd, 0x0703, 0x37)
        print("\n=== Checking existing NVRAM EDID ===")
        ddc.check_empty()
        print("Existing NVRAM buffer: empty")
        print("\n=== Uploading EDID to RAM ===")
        ddc.stage(data)
        print("\nRAM VERIFICATION PASSED")
        print("RAM verification: 256/256 bytes identical")
        print("SHA256:", hashlib.sha256(data).hexdigest())
        print(f"Original serial number: {1:013d}\nNew serial number:      {serial:013d}")
        print(f"Base EDID checksum:     0x{data[127]:02X}\nCTA extension checksum: 0x{data[255]:02X}")
        print(f"EDID output file:       {output}")
        print("\nWARNING: The next step writes permanently to SPI flash. Do not disconnect power or the HDMI cable.")
        if input("Type PROGRAM to confirm permanent programming: ").strip() != "PROGRAM":
            print("Programming cancelled by user. No persistent EDID write requested.")
            return 0
        require(read_live_edid(selected.bus) == original, "Live EDID changed; no commit sent")
        ddc.commit(data)
        print("\nFLASH PROGRAMMING SUCCESSFUL")
        print(f"New serial number: {serial:013d}")
        print("Disconnect HDMI and monitor power, wait 30 seconds, reconnect and verify the host EDID.")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        if ddc.commit_sent:
            print("WARNING: A permanent write was attempted. Keep power stable; do not retry automatically.", file=sys.stderr)
        else:
            print("No permanent commit was sent by this run.", file=sys.stderr)
        raise
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as error:
        print(f"Stopped: {error or type(error).__name__}", file=sys.stderr)
        sys.exit(1)
