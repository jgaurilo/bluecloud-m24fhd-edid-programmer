# SPDX-License-Identifier: 0BSD
"""Offline tests only: no I2C device or monitor is accessed."""
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / 'mtk-edid-interactive-v1.1.py'
spec = importlib.util.spec_from_file_location('programmer', path)
p = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = p
spec.loader.exec_module(p)


def synthetic_edid():
    data = bytearray(256)
    data[:8] = bytes.fromhex('00 ff ff ff ff ff ff 00')
    data[8:12] = bytes.fromhex('5c 2d 00 24')
    data[12] = 1
    data[113:126] = b'0000000000001'
    data[126] = 1
    data[127] = -sum(data[:127]) & 255
    data[128] = 2
    data[255] = -sum(data[128:255]) & 255
    return bytes(data)


def response(payload):
    raw = bytes([0x6e, 0x80 | len(payload), *payload])
    return raw + bytes([p.reduce(p.xor, raw, 0x50)])


class FakeMonitor:
    def __init__(self):
        self.buffer = bytes(256)
        self.saved = None
        self.commits = 0
        self.reply = b''
        self.fail_commit_reply = False

    def write(self, fd, frame):
        assert p.reduce(p.xor, frame, 0x6e) == 0
        assert frame[3:5] == b'\x7b\x00' and frame[6] == 2
        command = frame[5]
        args = frame[7:-1]
        if command == 0x14:
            self.buffer = self.saved or bytes(256)
            payload = bytes([0, command, 0 if self.saved else 2, 1, 0])
        elif command == 0x11:
            self.buffer = bytes(256)
            payload = bytes([0, command, 0])
        elif command == 0x12:
            offset = int.from_bytes(args[:2], 'big')
            count = args[2]
            self.buffer = self.buffer[:offset] + args[3:] + self.buffer[offset+count:]
            payload = bytes([0, command, 0, *args[:3]])
        elif command == 0x15:
            offset = int.from_bytes(args[:2], 'big')
            payload = bytes([0, command, 0, *args]) + self.buffer[offset:offset+args[2]]
        elif command == 0x13:
            self.commits += 1
            self.saved = self.buffer
            payload = bytes([0, command, 0])
        else:
            raise AssertionError('Unexpected command')
        self.reply = response(payload)
        if command == 0x13 and self.fail_commit_reply:
            self.reply = bytes(len(self.reply))
        return len(frame)

    def read(self, fd, count):
        assert len(self.reply) == count
        return self.reply


class ProgrammerTests(unittest.TestCase):
    def test_all_serials(self):
        original = synthetic_edid()
        with patch.object(p, 'ORIGINAL_SHA', hashlib.sha256(original).hexdigest()):
            for serial in range(1, 10):
                data = p.make_edid(original, serial)
                self.assertEqual(int.from_bytes(data[12:16], 'little'), serial)
                self.assertEqual(data[113:126], f'{serial:013d}'.encode())
                self.assertEqual(data[128:], original[128:])
                p.validate_edid(data)
            for serial in (0, 10):
                with self.assertRaises(RuntimeError):
                    p.make_edid(original, serial)
        with self.assertRaises(RuntimeError):
            p.make_edid(original, 2)

    def test_packet_and_reply(self):
        self.assertEqual(p.packet((3, 0x7b, 0, 0x13, 2)).hex(), '5185037b001302d3')
        self.assertEqual(p.decode_reply(bytes.fromhex('6e83001300ae'), 6, 0x13), b'\x00\x13\x00')
        with self.assertRaises(RuntimeError):
            p.decode_reply(bytes.fromhex('6e83001300af'), 6, 0x13)

    def test_discovery(self):
        text = '''Invalid display
   I2C bus: /dev/i2c-6
   Mfg id: WAM - UNK
   Model: M24FHD
   Product code: 9216 (0x2400)
Display 1
   I2C bus: /dev/i2c-8
   DRM connector: card1-DP-6
   Mfg id: WAM - UNK
   Model: M24FHD
   Product code: 9216 (0x2400)
   Serial number: 0000000000001
Display 2
   I2C bus: /dev/i2c-10
   Mfg id: ABC - UNK
   Model: M24FHD
   Product code: 9216
'''
        self.assertEqual(p.parse_monitors(text), [p.Monitor(8, 'card1-DP-6', '0000000000001')])

    def test_stage_and_commit(self):
        fake = FakeMonitor()
        ddc = p.DDC(0)
        data = synthetic_edid()
        with patch.object(p.os, 'write', fake.write), patch.object(p.os, 'read', fake.read), patch.object(p.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            ddc.check_empty()
            ddc.stage(data)
            self.assertEqual(fake.commits, 0)
            with self.assertRaises(RuntimeError):
                ddc.request(3, 0x13)
            ddc.commit(data)
            self.assertEqual(fake.saved, data)
            self.assertEqual(fake.commits, 1)
            with self.assertRaises(RuntimeError):
                ddc.request(3, 0x13, confirmed=True)
            self.assertEqual(fake.commits, 1)
            with self.assertRaises(RuntimeError):
                ddc.check_empty()

    def test_commit_reply_failure_no_retry(self):
        fake = FakeMonitor()
        fake.fail_commit_reply = True
        ddc = p.DDC(0)
        data = synthetic_edid()
        with patch.object(p.os, 'write', fake.write), patch.object(p.os, 'read', fake.read), patch.object(p.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            ddc.stage(data)
            with self.assertRaises(RuntimeError):
                ddc.commit(data)
            self.assertEqual(fake.commits, 1)
            self.assertTrue(ddc.commit_sent)

    def test_changed_buffer_stops_commit(self):
        fake = FakeMonitor()
        ddc = p.DDC(0)
        data = synthetic_edid()
        with patch.object(p.os, 'write', fake.write), patch.object(p.os, 'read', fake.read), patch.object(p.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            ddc.stage(data)
            fake.buffer = bytes(256)
            with self.assertRaises(RuntimeError):
                ddc.commit(data)
            self.assertEqual(fake.commits, 0)


if __name__ == '__main__':
    unittest.main()
