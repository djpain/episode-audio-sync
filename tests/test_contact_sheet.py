#!/usr/bin/env python3
"""Tests for contact_sheet.py (the sheet tests need ffmpeg)."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import contact_sheet as cs  # noqa: E402


class WindowTimesTest(unittest.TestCase):
    def test_basic_window(self):
        self.assertEqual(cs.window_times(0, 1, 0.5), [0.0, 0.5, 1.0])
        self.assertEqual(cs.window_times(0, 1, 0.25), [0.0, 0.25, 0.5, 0.75, 1.0])

    def test_single_point_and_rounding(self):
        self.assertEqual(cs.window_times(1.0, 1.0, 0.1), [1.0])
        self.assertEqual(cs.window_times(298.5, 298.7, 0.1), [298.5, 298.6, 298.7])

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            cs.window_times(2, 1, 0.1)
        with self.assertRaises(ValueError):
            cs.window_times(0, 1, 0)


class EdgeTimesTest(unittest.TestCase):
    def test_eleven_before_start_and_eleven_after_end(self):
        ts = cs.edge_times(420.75, 425.15)
        self.assertEqual(len(ts), 22)
        self.assertEqual(ts[0], 420.15)
        self.assertEqual(ts[10], 421.15)
        self.assertEqual(ts[11], 424.65)
        self.assertEqual(ts[21], 425.65)

    def test_spacing_is_point_one(self):
        ts = cs.edge_times(100.0, 105.0)
        self.assertTrue(all(abs((ts[i + 1] - ts[i]) - 0.1) < 1e-6 for i in range(10)))
        self.assertTrue(all(abs((ts[i + 1] - ts[i]) - 0.1) < 1e-6 for i in range(11, 21)))



@unittest.skipIf(not shutil.which('ffmpeg'), 'missing ffmpeg')
class MakeSheetTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.d = Path(td.name)
        self.video = self.d / 'v.mkv'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc=size=320x240:rate=25:duration=2', '-c:v', 'mpeg4',
                        str(self.video)], check=True)

    def test_times_past_the_last_frame_are_left_out(self):
        from PIL import Image
        out = self.d / 'o.png'
        n = cs.make_sheet(self.video, [1.0, 1.5, 3.0], out, cols=3, band=1.0, width=80)
        self.assertEqual(n, 2)
        im = Image.open(out).convert('L')
        self.assertGreater(im.crop((80, 20, 160, 60)).getextrema()[1], 0)
        self.assertEqual(im.crop((160, 0, 240, 60)).getextrema(), (0, 0))

    def test_no_frame_at_all_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'no frames'):
            cs.make_sheet(self.video, [3.0, 4.0], self.d / 'o.png')


if __name__ == '__main__':
    unittest.main()
