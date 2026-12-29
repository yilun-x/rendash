"""Check the actual packaged artwork without requiring Blender or Windows."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import build


class IconTests(unittest.TestCase):
    def test_icon_archives(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(build, "DIST", Path(tmp)):
            build.main()
            with zipfile.ZipFile(build.DIST / f"rendash-addon-{build.VERSION}.zip") as addon:
                image = addon.read("rendash/rendash-mark.png")
                self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack_from(">IIBB", image, 16), (32, 32, 8, 6))
            with zipfile.ZipFile(build.DIST / f"rendash-node-{build.NODE_VERSION}.zip") as node:
                window = node.read("Rendash-Node/rendash_node/rendash.ico")
                tray = node.read("Rendash-Node/rendash_node/rendash-tray.ico")
                self.assertNotEqual(window, tray)
                self.check_frames(window)
                self.check_frames(tray)

    def check_frames(self, data):
        sizes = (16, 20, 24, 28, 32, 40, 48, 64, 128, 256)
        self.assertEqual(struct.unpack_from("<HHH", data), (0, 1, len(sizes)))
        cursor = 6 + 16 * len(sizes)
        for i, n in enumerate(sizes):
            w, h, _, _, planes, bits, length, offset = struct.unpack_from("<4BHHII", data, 6 + i * 16)
            self.assertEqual((w or 256, h or 256, planes, bits, offset), (n, n, 1, 32, cursor))
            frame = data[offset:offset + length]
            if frame.startswith(b"\x89PNG\r\n\x1a\n"):
                self.assertEqual(struct.unpack_from(">IIBB", frame, 16), (n, n, 8, 6))
            else:
                self.assertEqual(struct.unpack_from("<IIIHH", frame), (40, n, n * 2, 1, 32))
                self.assertEqual(len(frame), 40 + n * n * 4 + ((n + 31) // 32) * 4 * n)
                alpha = frame[43:40 + n * n * 4:4]
                self.assertIn(0, alpha)
                self.assertIn(255, alpha)
            cursor += length
        self.assertEqual(cursor, len(data))
